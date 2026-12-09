"""Main sync pipeline."""
from __future__ import annotations

import json
import re
import tomllib
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import unquote
from typing import Any, Literal

import click
import yaml

from . import canvas_api as capi
from . import date_placeholders
from . import dryrun
from . import manifest as manifest_lib
from . import relative_dates
from . import repo_format
from . import url_comments
from .conditionals import (
    apply_conditionals,
    find_referenced_flags,
    find_referenced_flags_in_frontmatter,
    parse_condition,
    resolve_published_if,
)
from .config import Config, validate_course_flags
from .convert import (
    expand_frontmatter_snippets,
    find_referenced_snippets,
    iter_lines_with_fence_info,
    markdown_to_html,
    parse_frontmatter,
    preprocess_snippets,
    warn,
)
from .hashing import canonical_hash as _section_hash
from .ignore import IgnoreMatcher, load_ignore_matcher
from .link_rewrite import StubRefused, extract_local_refs, infer_canvas_type, rewrite_links
from .links import LINK_TEXT, split_suffix
from .orphans import ResourceKey, extract_canvas_refs
from . import checkpoints as checkpoints_lib
from .quiz import parse_question_file, parse_quiz_file
from .unrecorded_moves import Commands, check_unrecorded_moves, find_orphans

_DATE_KEYS = ("unlock_at", "due_at", "lock_at")

# "real" syncs to Canvas; "noop" (`update --noop`) reads the real course and
# manifest but simulates every write; "new_course" (`update
# --check-as-new-course`) simulates a first sync to an empty course offline.
SyncMode = Literal["real", "noop", "new_course"]


@dataclass
class SyncCounts:
    """What a run did (or, in a dry run, would do), for the --noop summary.

    created/updated count items sent to Canvas, split by whether the item
    already existed there; skipped counts content files that were up to date.
    """

    created: int = 0
    updated: int = 0
    skipped: int = 0


def _count_action(ctx: SyncContext, entry: dict[str, Any] | None) -> None:
    """Count one upload of an item whose manifest entry (before the upload) is
    ``entry``. No entry, no canvas_id, or a negative (noop fake) id means the
    item does not exist on Canvas yet."""
    canvas_id = (entry or {}).get("canvas_id")
    if canvas_id is None or (isinstance(canvas_id, int) and canvas_id < 0):
        ctx.counts.created += 1
    else:
        ctx.counts.updated += 1


@dataclass
class SyncContext:
    """Values threaded through every internal sync function.

    The public entry points (`run_sync`, `run_targeted_sync`) build one of these
    and pass it down instead of the previous 10-to-16 positional parameters. The
    mutable accumulators (`newer_on_canvas`, `errors`, `synced_keys`,
    `unpublishable_items`, `ignored_fields`) live here as
    plain lists/sets; the entry points read them back after the run to print the
    summaries.
    """

    course: Any
    repo_path: Path
    snippets_dir: Path
    manifest: manifest_lib.ManifestDict
    # None = never write the manifest to disk (--noop and
    # --check-as-new-course).
    manifest_path: Path | None
    course_id: int
    force_uploads: bool = False
    force_overwrite: bool = False
    verbose: bool = False
    # All Canvas traffic goes through this namespace: the real canvas_api
    # module, a dryrun.NoopCanvas during `update --noop`, or a
    # dryrun.DryRunCanvas during `update --check-as-new-course`.
    api: Any = capi
    # True in both dry runs: same pipeline, but nothing is uploaded and
    # progress lines read "Would upload" instead of "Uploading".
    check_only: bool = False
    counts: SyncCounts = field(default_factory=SyncCounts)
    matcher: IgnoreMatcher | None = None
    #: Names that some relative table schedules as announcements.
    announcement_items: frozenset[str] = frozenset()
    newer_on_canvas: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    due_dates: list[dict[str, Any]] = field(default_factory=list)
    # replace_date_with_format: the default for date placeholders.
    date_format: str = date_placeholders.DEFAULT_FORMAT
    # [course_flags] values driving #if/#elif/#else/#endif conditionals.
    flags: dict[str, bool] = field(default_factory=dict)
    # Normalized pinned_resources entries; matching resources are never
    # uploaded (see _skip_if_pinned). pinned_skips accumulates the local keys
    # skipped this run for the end-of-run summary.
    pinned: list[str] = field(default_factory=list)
    pinned_skips: list[str] = field(default_factory=list)
    assignment_group_ids: dict[str, int] = field(default_factory=dict)
    rubric_ids: dict[str, int] = field(default_factory=dict)
    # Titles that rubrics.toml lists but Canvas no longer had, so this run
    # re-created them under a NEW canvas id. Assignments referencing them are
    # still pointing at the old (soft-deleted) id and must be re-associated —
    # see _repair_rubric_associations.
    recreated_rubrics: set[str] = field(default_factory=set)
    synced_keys: set[str] = field(default_factory=set)
    unpublishable_items: list[tuple[str, str]] = field(default_factory=list)
    # (local_key, field_name) for announcement frontmatter fields that were
    # dropped because Canvas has no matching announcement setting.
    ignored_fields: list[tuple[str, str]] = field(default_factory=list)
    # Names from course_settings.toml's group_categories list; a
    # group_category_id name must be one of these.
    group_categories: list[str] = field(default_factory=list)
    # {name: [canvas id, ...]} of the course's group sets/group categories,
    # fetched once per run (None = not fetched yet); see _resolve_group_category_id.
    group_category_ids: dict[str, list[int]] | None = None
    # Listed names whose creation on Canvas failed this run (not retried).
    group_category_failures: set[str] = field(default_factory=set)
    # Whether the course's account has Discussion Checkpoints on: True/False,
    # None when it could not be read, _NOT_LOOKED_UP until the first
    # checkpointed discussion needs it (see _checkpoints_enabled).
    checkpoints_enabled: Any = None
    checkpoints_looked_up: bool = False

    @property
    def date_context(self) -> date_placeholders.DatePlaceholderContext:
        """What date placeholders resolve against: the flag-filtered due_dates
        and the default format (no file of its own; see for_file)."""
        return date_placeholders.DatePlaceholderContext(
            tuple(e for e in self.due_dates if isinstance(e, dict)), self.date_format
        )


def load_date_format(repo_path: Path, settings: dict | None = None) -> str:
    """The replace_date_with_format setting (default when absent). A
    non-string value raises ValueError, a whole-run configuration error."""
    if settings is None:
        settings_path = repo_path / "course_settings" / "course_settings.toml"
        if not settings_path.exists():
            return date_placeholders.DEFAULT_FORMAT
        with settings_path.open("rb") as fh:
            settings = tomllib.load(fh)
    return date_placeholders.load_default_format(settings)


def relative_due_dates_warning(repo_path: Path) -> str | None:
    """The warning about a missing or out-of-date ``last_generated_hash``, or None.

    See relative_dates.stale_warning. An absent or unreadable
    course_settings.toml gives None: other checks report that.
    """
    settings_path = repo_path / "course_settings" / "course_settings.toml"
    try:
        with settings_path.open("rb") as fh:
            settings = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return relative_dates.stale_warning(settings)


def print_relative_due_dates_warning(repo_path: Path) -> None:
    """Print relative_due_dates_warning() in yellow, when there is one."""
    warning = relative_due_dates_warning(repo_path)
    if warning:
        click.secho(warning, fg="yellow")


def load_due_dates(repo_path: Path, settings: dict | None = None) -> list[dict[str, Any]]:
    """Load centralized due_dates from course_settings/course_settings.toml.

    If settings dict is provided (pre-loaded), use it; otherwise read from disk.
    """
    if settings is None:
        settings_path = repo_path / "course_settings" / "course_settings.toml"
        if not settings_path.exists():
            return []
        with settings_path.open("rb") as fh:
            settings = tomllib.load(fh)
    return settings.get("due_dates", [])


def load_course_flags(
    repo_path: Path,
    settings: dict | None = None,
    config: Config | None = None,
) -> dict[str, bool]:
    """The course flags in effect for this run.

    Starts from the [course_flags] table in course_settings/course_settings.toml
    (shared by every config in the repo), then applies the [course_flags] table
    of the canvas.toml being synced with, if any: a flag present in both takes
    the canvas.toml value, and flags defined in only one of the two are kept as
    they are. That is what lets one repo drive several sections whose content,
    publish state and due dates differ (see `#if`, `published_if`, `only_if`)
    while sharing everything else in course_settings.toml.

    If settings dict is provided (pre-loaded), use it; otherwise read from
    disk. Both tables are optional (absent == no flags defined). An invalid
    flag name or a non-boolean value in either file is a whole-run config
    error: raises ValueError, which the CLI reports via die().
    """
    flags: dict[str, bool] = {}
    if settings is None:
        settings_path = repo_path / "course_settings" / "course_settings.toml"
        if settings_path.exists():
            with settings_path.open("rb") as fh:
                settings = tomllib.load(fh)
    if settings is not None:
        flags = validate_course_flags(
            settings.get("course_flags", {}), "course_settings.toml"
        )
    if config is not None:
        # Already validated by config.load(); a hand-built Config might not be.
        source = str(config.config_path) if config.config_path else "canvas.toml"
        overrides = validate_course_flags(config.course_flags, source)
        if overrides:
            name = Path(source).name
            shown = ", ".join(
                f"{k}={str(v).lower()}" for k, v in sorted(overrides.items())
            )
            print(f"Flags:     {shown}  (from {name})")
            shadowed = sorted(k for k in overrides if k in flags and flags[k] != overrides[k])
            if shadowed:
                print(
                    f"           overriding course_settings.toml: "
                    f"{', '.join(shadowed)}"
                )
        flags.update(overrides)
    return flags


def load_group_categories(repo_path: Path, settings: dict | None = None) -> list[str]:
    """Load the top-level ``group_categories`` array from course_settings.toml.

    Each entry names a group set/group category (Canvas's UI says group set, its
    API group category). Returns the trimmed names in file order. If settings
    dict is provided (pre-loaded), use it; otherwise read from disk. A non-array
    value, a non-string or empty entry, or a duplicate name is a whole-run
    config error: raises ValueError, which the CLI reports via die().
    """
    if settings is None:
        settings_path = repo_path / "course_settings" / "course_settings.toml"
        if not settings_path.exists():
            return []
        with settings_path.open("rb") as fh:
            settings = tomllib.load(fh)
    raw = settings.get("group_categories", [])
    if not isinstance(raw, list) or not all(isinstance(e, str) for e in raw):
        raise ValueError(
            "group_categories in course_settings.toml must be an array of group "
            'set/group category names, e.g. group_categories = ["Project Groups"]'
        )
    names: list[str] = []
    for entry in raw:
        name = entry.strip()
        if not name:
            raise ValueError("group_categories in course_settings.toml contains an empty name")
        if name in names:
            raise ValueError(
                f"group_categories in course_settings.toml lists {name!r} more than once"
            )
        names.append(name)
    return names


def load_pinned_resources(repo_path: Path, settings: dict | None = None) -> list[str]:
    """Load the top-level ``pinned_resources`` array from course_settings.toml.

    If settings dict is provided (pre-loaded), use it; otherwise read from
    disk. Entries are repo-relative paths naming a content file or a folder;
    a pinned resource is never uploaded to Canvas (the pin wins over
    --force-uploads and explicit -t/-s targeting). A non-string entry, an
    absolute path, or a path inside a quiz/question-bank folder (other than
    the folder itself or its main file — those sync as one unit, so a pin on
    an individual question would be silently ineffective while the question
    still gets deleted and re-created) is a whole-run config error: raises
    ValueError, which the CLI reports via die().
    """
    if settings is None:
        settings_path = repo_path / "course_settings" / "course_settings.toml"
        if not settings_path.exists():
            return []
        with settings_path.open("rb") as fh:
            settings = tomllib.load(fh)
    raw = settings.get("pinned_resources", [])
    if not isinstance(raw, list) or not all(isinstance(e, str) for e in raw):
        raise ValueError(
            "pinned_resources in course_settings.toml must be an array of "
            "repo-relative path strings"
        )
    pinned: list[str] = []
    for entry in raw:
        normalized = entry.strip().replace("\\", "/").rstrip("/")
        if not normalized:
            raise ValueError("pinned_resources contains an empty entry")
        if normalized.startswith("/") or re.match(r"[A-Za-z]:/", normalized):
            raise ValueError(
                f"pinned_resources entry {entry!r} is an absolute path — use "
                f'a path relative to the repo root, e.g. "quizzes/my-quiz" '
                f'or "quizzes/my-quiz/my-quiz.md"'
            )
        parts = normalized.split("/")
        if parts[0] in ("quizzes", "question_banks") and len(parts) >= 3:
            folder = "/".join(parts[:2])
            unit, main_suffix = (
                ("quiz", ".md") if parts[0] == "quizzes"
                else ("question bank", ".toml")
            )
            if normalized != f"{folder}/{parts[1]}{main_suffix}":
                raise ValueError(
                    f"pinned_resources entry {entry!r} points inside a {unit} "
                    f"folder — a {unit} syncs as a single unit, so files "
                    f"inside it cannot be pinned individually (the pin would "
                    f"be ignored and the questions still re-created). Pin "
                    f'the whole {unit} instead: "{folder}"'
                )
        pinned.append(normalized)
    return pinned


def find_pinned_match(pinned: list[str], local_key: str) -> str | None:
    """Return the pinned_resources entry covering local_key, or None.

    An entry matches the file it names exactly, or every file under it when
    it names a folder (so "quizzes/my-quiz" covers the quiz .md and all of
    its question files)."""
    for entry in pinned:
        if local_key == entry or local_key.startswith(entry + "/"):
            return entry
    return None


def _skip_if_pinned(ctx: SyncContext, local_key: str) -> bool:
    """Pin check, run only after the staleness check says an upload would
    happen — an up-to-date pinned resource stays silent.

    Soft warning by design: printed inline (and summarized at end of run via
    ctx.pinned_skips) but never added to ctx.errors, so a pinned-and-stale
    resource does not fail the run."""
    if find_pinned_match(ctx.pinned, local_key) is None:
        return False
    print(
        f"  WARNING: {local_key}: pinned (pinned_resources in "
        f"course_settings.toml); NOT uploaded"
    )
    ctx.pinned_skips.append(local_key)
    return True


def check_pinned_resources_coverage(pinned: list[str], repo_path: Path) -> None:
    """Warn (never error) about pinned_resources entries matching nothing on
    disk — usually a typo or a path gone stale after a rename, but a pin may
    also deliberately outlive its local file to keep `prune` away from the
    Canvas object."""
    for entry in pinned:
        if not (repo_path / entry).exists():
            print(
                f"WARNING: pinned_resources entry '{entry}' does not match "
                f"any file or folder in the repo"
            )


def filter_due_dates_by_flags(
    due_dates: list[dict[str, Any]], flags: dict[str, bool]
) -> list[dict[str, Any]]:
    """Drop due_dates entries whose ``only_if`` condition is not met.

    ``only_if = "flag_name"`` (or ``"not flag_name"``) is an optional
    per-entry key, evaluated against ``[course_flags]`` right after
    ``load_due_dates()`` — no TOML preprocessing, entries without the key are
    always kept. An undefined flag or malformed condition is a whole-run
    config error: raises ValueError, which the CLI reports via die() (same
    convention as ``load_course_flags``).
    """
    filtered: list[dict[str, Any]] = []
    for entry in due_dates:
        if "only_if" not in entry:
            filtered.append(entry)
            continue
        name_for_errors = entry.get("name", "?")
        value = entry["only_if"]
        if not isinstance(value, str):
            raise ValueError(
                f"due_dates entry {name_for_errors!r}: 'only_if' must be a "
                f"flag name string, optionally preceded by 'not', got {value!r}"
            )
        cond = parse_condition(value)
        if cond in ("missing", "malformed"):
            raise ValueError(
                f"due_dates entry {name_for_errors!r}: invalid 'only_if' "
                f"value {value!r} — expected a single flag name, optionally "
                f"preceded by 'not' (no and/or/parentheses)"
            )
        negate, name = cond
        if name not in flags:
            raise ValueError(
                f"due_dates entry {name_for_errors!r}: undefined course flag "
                f"'{name}' in 'only_if' — flags must be defined under "
                f"[course_flags] in course_settings.toml"
            )
        keep = (not flags[name]) if negate else flags[name]
        if keep:
            filtered.append(entry)
    return filtered


def is_virtual_entry(entry: Any) -> bool:
    """True for a ``due_dates`` entry with ``virtual = true``: a named date, not content."""
    return isinstance(entry, dict) and entry.get("virtual") is True


#: Keys a virtual due_dates entry may not have.
_NOT_FOR_VIRTUAL_ENTRY = ("type", "unlock_at", "lock_at", *checkpoints_lib.ENTRY_KEYS)


def _is_date_value(value: Any) -> bool:
    if isinstance(value, (datetime, date)):
        return True
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.strip())
    except ValueError:
        return False
    return True


def check_virtual_due_dates(
    due_dates: list[Any], repo_path: Path, matcher: IgnoreMatcher | None = None
) -> None:
    """Raise ValueError listing every problem with the virtual ``due_dates`` entries.

    Runs on the raw list, before ``only_if`` is applied, so an entry excluded
    from this run is still checked. A virtual entry may have only ``name``,
    ``virtual``, ``due_at`` (a date) and ``only_if``; its name may not be the
    title of an assignment, discussion or quiz, nor the name of an ordinary
    entry. Two virtual entries may share a name. The CLI reports the error via
    die(), like other due_dates configuration errors.
    """
    problems: list[str] = []
    virtual: list[dict[str, Any]] = []
    ordinary_names: set[Any] = set()
    for entry in due_dates:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name", "?")
        if "virtual" in entry and not isinstance(entry["virtual"], bool):
            problems.append(
                f"due_dates entry {name!r}: 'virtual' must be true or false, "
                f"got {entry['virtual']!r}"
            )
            continue
        if not is_virtual_entry(entry):
            if entry.get("type") != relative_dates.ANNOUNCEMENT:
                ordinary_names.add(entry.get("name"))
            continue
        virtual.append(entry)
        for key in _NOT_FOR_VIRTUAL_ENTRY:
            if key in entry:
                problems.append(
                    f"due_dates entry {name!r}: a virtual entry may not have '{key}' "
                    f"(it names a date, not content; only due_at is allowed)"
                )
        if not _is_date_value(entry.get("due_at")):
            problems.append(
                f"due_dates entry {name!r}: a virtual entry needs 'due_at' set to a date, "
                f"got {entry.get('due_at', '(absent)')!r}"
            )
    for entry in virtual:
        if entry.get("name") in ordinary_names:
            problems.append(
                f"due_dates entry {entry.get('name')!r}: a virtual entry may not have the "
                f"name of an ordinary due_dates entry"
            )
    if virtual:
        names = {e.get("name") for e in virtual}
        for local_key, md_path, _ctype in iter_gradeable_content(repo_path, matcher):
            try:
                fm, _ = parse_frontmatter(md_path.read_text())
            except Exception:
                fm = {}
            title = fm.get("title", md_path.stem)
            if title in names:
                problems.append(
                    f"due_dates entry {title!r}: a virtual entry may not have the title of "
                    f"{local_key}; rename the entry"
                )
    if problems:
        raise ValueError("Invalid virtual due_dates entries:\n" + "\n".join(
            f"  {p}" for p in problems
        ))


def _flags_used_for(
    paths: Iterable[Path], snippets_dir: Path, flags: dict[str, bool]
) -> dict[str, bool]:
    """Flag values to record in a manifest entry's ``flags_used`` sub-table.

    Unions every flag referenced by any of the given files' bodies (all
    branches, taken or not), by ``published_if`` in their (snippet-expanded)
    frontmatter, or by any snippet they reference — the same snippet
    enumeration the snippet-mtime staleness path uses — and maps each to its
    current value.
    """
    names: set[str] = set()
    snippet_paths: set[Path] = set()
    for path in paths:
        try:
            fm, body = parse_frontmatter(path.read_text())
        except yaml.YAMLError:
            continue
        fm, body = expand_frontmatter_snippets(fm, body, path, snippets_dir)
        names |= find_referenced_flags(body)
        names |= find_referenced_flags_in_frontmatter(fm)
        snippet_paths |= find_referenced_snippets(body, path, snippets_dir)
    for snippet_path in snippet_paths:
        names |= find_referenced_flags(snippet_path.read_text())
    return {name: flags[name] for name in sorted(names) if name in flags}


def _expand_dates(
    ctx: SyncContext,
    body: str,
    local_key: str,
    own: tuple[str | None, str | None] = (None, None),
    escape: bool = True,
) -> tuple[str, list[dict[str, str]]] | None:
    """Replace the date placeholders in ``body`` (after snippet expansion).

    Returns (body, dates_used records), or None when a placeholder did not
    resolve; the errors are already in ``ctx.errors`` and the caller skips the
    upload. ``escape`` is passed to ``date_placeholders.expand``.
    """
    before = len(ctx.errors)
    body, records = date_placeholders.expand(
        body, ctx.date_context.for_file(*own), local_key, ctx.errors, escape=escape
    )
    if len(ctx.errors) > before:
        return None
    return body, records


def _dates_stale(ctx: SyncContext) -> Callable[[dict[str, Any]], str | None]:
    """needs_sync's extra_stale check: a recorded date placeholder whose
    text would now be different (or that no longer resolves)."""
    date_ctx = ctx.date_context
    return lambda entry: date_placeholders.first_stale_reason(entry.get("dates_used"), date_ctx)


def _tracking(
    flags_used: dict[str, bool] | None, dates_used: list[dict[str, str]] | None
) -> dict[str, Any]:
    """The per-file manifest sub-tables that decide later staleness."""
    extra: dict[str, Any] = {}
    if flags_used:
        extra["flags_used"] = flags_used
    if dates_used:
        extra["dates_used"] = dates_used
    return extra


def check_course_flags_coverage(
    flags: dict[str, bool],
    repo_path: Path,
    matcher: IgnoreMatcher | None = None,
) -> None:
    """Warn (once per flag) about [course_flags] entries no content file uses.

    Scans every .md file in the repo (content, modules, quizzes, question
    banks, syllabus, snippets — a flag referenced only inside a snippet counts
    as used) and unions find_referenced_flags(). Warning only — never an error:
    defining a flag before writing the content that uses it is legitimate.
    """
    if not flags:
        return
    used: set[str] = set()
    for md_file in sorted(repo_path.rglob("*.md")):
        rel_parts = md_file.relative_to(repo_path).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        if matcher is not None and matcher.is_ignored(md_file, repo_path):
            continue
        try:
            text = md_file.read_text()
        except UnicodeDecodeError:
            continue
        try:
            fm, body = parse_frontmatter(text)
        except yaml.YAMLError:
            fm, body = {}, text  # malformed frontmatter — probe the raw text instead
        used |= find_referenced_flags(body)
        used |= find_referenced_flags_in_frontmatter(fm)
        if used >= flags.keys():
            return
    for name in flags:
        if name not in used:
            print(
                f"WARNING: course flag '{name}' is defined in "
                f"course_settings.toml but not used by any content file"
            )


def iter_gradeable_content(
    repo_path: Path, matcher: IgnoreMatcher | None = None
) -> Iterator[tuple[str, Path, str]]:
    """Yield ``(local_key, md_path, canvas_type)`` for every assignment,
    discussion, and quiz in the repo, honoring ``matcher`` when given.

    Assignments and discussions are found by recursive glob; a quiz is the
    ``<name>.md`` file inside each ``quizzes/<name>/`` folder. Callers parse
    frontmatter themselves — their malformed-YAML handling differs — and can use
    ``md_path.stem`` as the default title (for quizzes that equals the folder
    name)."""
    for folder, ctype in (("assignments", "assignment"), ("discussions", "discussion")):
        content_dir = repo_path / folder
        if not content_dir.exists():
            continue
        for md_file in sorted(content_dir.rglob("*.md")):
            if matcher is not None and matcher.is_ignored(md_file, repo_path):
                continue
            yield md_file.relative_to(repo_path).as_posix(), md_file, ctype

    quizzes_dir = repo_path / "quizzes"
    if quizzes_dir.exists():
        for quiz_folder in sorted(d for d in quizzes_dir.iterdir() if d.is_dir()):
            if matcher is not None and matcher.is_ignored(quiz_folder, repo_path):
                continue
            quiz_md = quiz_folder / f"{quiz_folder.name}.md"
            if not quiz_md.exists():
                continue
            yield quiz_md.relative_to(repo_path).as_posix(), quiz_md, "quiz"


def iter_announcements(
    repo_path: Path, matcher: IgnoreMatcher | None = None
) -> Iterator[tuple[str, Path, str]]:
    """Yield ``(local_key, md_path, "announcement")`` for every announcement.

    Kept apart from iter_gradeable_content, which quizzes, rubrics and
    checkpoints depend on.
    """
    content_dir = repo_path / "announcements"
    if not content_dir.exists():
        return
    for md_file in sorted(content_dir.rglob("*.md")):
        if matcher is not None and matcher.is_ignored(md_file, repo_path):
            continue
        yield md_file.relative_to(repo_path).as_posix(), md_file, relative_dates.ANNOUNCEMENT


def announcement_item_names(settings: dict[str, Any]) -> frozenset[str]:
    """Names of the announcement items of every relative table.

    Tolerates a malformed section; generate-due-dates reports that.
    """
    section = settings.get(relative_dates.SECTION_KEY)
    tables = section.get("tables") if isinstance(section, dict) else None
    names: set[str] = set()
    for table in tables.values() if isinstance(tables, dict) else ():
        items = table.get("items") if isinstance(table, dict) else None
        for item in items if isinstance(items, list) else ():
            if (
                isinstance(item, dict) and item.get("type") == relative_dates.ANNOUNCEMENT
                and isinstance(item.get("name"), str)
            ):
                names.add(item["name"].strip())
    return frozenset(names)


_ANNOUNCEMENT_DATE_KEYS = ("delayed_post_at", "lock_at")


def _aware_datetime(value: Any) -> datetime | None:
    """``value`` as a datetime with a UTC offset, else None."""
    if not isinstance(value, datetime):
        if not isinstance(value, str):
            return None
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return value if value.tzinfo is not None else None


def _announcement_entry_problems(entry: dict[str, Any]) -> list[str]:
    name = entry.get("name")
    problems = []
    if _aware_datetime(entry.get("delayed_post_at")) is None:
        problems.append(
            f"due_dates entry {name!r} (announcement): delayed_post_at must be a date with "
            f"a UTC offset (for example 2026-11-03T08:00:00-08:00), got "
            f"{entry.get('delayed_post_at', '(absent)')!r}"
        )
    lock = entry.get("lock_at", "")
    if not (
        lock == "" or _is_date_value(lock)
        or (isinstance(lock, str) and lock.strip().lower() in _DATE_SENTINELS)
    ):
        problems.append(
            f"due_dates entry {name!r} (announcement): lock_at must be a date, NONE, KEEP "
            f"or CREATE_NONE_THEN_KEEP, got {lock!r}"
        )
    return problems


def _date_text(value: Any) -> str:
    return value.isoformat() if isinstance(value, (datetime, date)) else str(value).strip()


def _resolved_announcement_dates(entry: dict[str, Any]) -> dict[str, str]:
    """resolve_dates_symbolic for an announcement's (validated) entry."""
    lock = entry.get("lock_at", "")
    if isinstance(lock, (datetime, date)):
        entry = {**entry, "lock_at": lock.isoformat()}
    resolved = resolve_dates_symbolic(entry, ("lock_at",))
    return {"delayed_post_at": _date_text(entry["delayed_post_at"]), **resolved}


def _announcement_date_fields(
    entry: dict[str, Any], canvas_id: int | None, local_key: str, errors: list[str] | None
) -> dict[str, Any]:
    """The Canvas parameters a (validated) announcement entry sends."""
    fields: dict[str, Any] = {"delayed_post_at": _date_text(entry["delayed_post_at"])}
    lock = entry.get("lock_at", "")
    if isinstance(lock, (datetime, date)):
        lock = lock.isoformat()
    if isinstance(lock, str) and lock.strip().lower() in _DATE_SENTINELS:
        sentinel = lock.strip().lower()
        if sentinel == "none" or (sentinel == "create_none_then_keep" and canvas_id is None):
            fields["lock_at"] = ""
    elif lock:
        fields["lock_at"] = lock
    else:
        warn(
            f"WARNING: {local_key}: due_dates entry has empty value for lock_at "
            f"— treating as KEEP",
            errors,
        )
    return fields


def _is_posted(delayed_post_at: Any) -> bool:
    """Whether an announcement that exists on Canvas has already posted.

    Canvas gives no state field and sets posted_at at creation even for a
    scheduled one, so only delayed_post_at tells (measured 2026-12-08).
    """
    when = _aware_datetime(delayed_post_at)
    return when is None or when <= datetime.now(timezone.utc)


def _hold_posted_date(
    fields: dict[str, Any], canvas_date: Any, cached: Any, from_entry: bool, local_key: str
) -> None:
    """Drop delayed_post_at for a posted announcement: a new future date would
    hide it from students again. Notes a date that changed and was not sent."""
    wanted = fields.pop("delayed_post_at", None)
    if wanted is None:
        return
    new, current = _aware_datetime(wanted), _aware_datetime(canvas_date)
    if new is not None and new == current:
        return
    if from_entry:
        old = cached.get("delayed_post_at") if isinstance(cached, dict) else None
        changed = old != _date_text(wanted)
    else:
        changed = new is not None and new > datetime.now(timezone.utc)
    if changed:
        print(
            f"  NOTICE: {local_key}: this announcement is already posted, so its posting "
            f"date on Canvas is not changed (wanted {_date_text(wanted)})"
        )


def _note_posts_now(fields: dict[str, Any], local_key: str, check_only: bool) -> None:
    """Say so when a scheduled announcement is about to get a passed date."""
    when = _aware_datetime(fields.get("delayed_post_at"))
    if when is not None and when <= datetime.now(timezone.utc):
        print(
            f"  NOTICE: {local_key}: the posting date {_date_text(fields['delayed_post_at'])} "
            f"has passed, so Canvas {'would post' if check_only else 'posts'} this "
            f"scheduled announcement now"
        )


def _apply_announcement_dates_only(ctx: SyncContext) -> None:
    """The dates-only pass for announcements (see _apply_due_dates_only)."""
    manifest = ctx.manifest
    for local_key, md_path, ctype in iter_announcements(ctx.repo_path, ctx.matcher):
        if local_key in ctx.synced_keys:
            continue
        existing = manifest.get(local_key)
        if not existing or "canvas_id" not in existing:
            continue
        try:
            fm, body = parse_frontmatter(md_path.read_text())
        except Exception:
            continue
        fm, _ = expand_frontmatter_snippets(fm, body, md_path, ctx.snippets_dir)
        title = fm.get("title", md_path.stem)
        # published: false means nothing is sent; published_if is not allowed here.
        if "published_if" in fm or not fm.get("published", False):
            continue
        override = find_due_date_override(ctx.due_dates, title, ctype)
        if override is None:
            if "resolved_dates" in existing:
                print(
                    f'  NOTICE: due_dates entry for "{title}" ({local_key}) was '
                    f"removed — leaving Canvas dates as-is"
                )
                del existing["resolved_dates"]
                manifest_lib.flush(ctx.manifest_path, manifest)
            continue
        problems = _announcement_entry_problems(override)
        if problems:
            for problem in problems:
                warn(f"ERROR: {local_key}: {problem}", ctx.errors)
            continue
        resolved = _resolved_announcement_dates(override)
        cached = existing.get("resolved_dates")
        if not ctx.force_uploads and cached == resolved:
            if ctx.verbose:
                print(f"  Skipping (dates unchanged): {local_key}")
            continue
        canvas_id = existing["canvas_id"]
        state = ctx.api.get_announcement_state(ctx.course, canvas_id)
        if state is None:
            print(
                f"  NOTICE: {local_key}: not found on Canvas; its dates were not sent "
                f"(--force-uploads posts it again)"
            )
            continue
        fields = _announcement_date_fields(override, canvas_id, local_key, ctx.errors)
        if _is_posted(state["delayed_post_at"]):
            _hold_posted_date(fields, state["delayed_post_at"], cached, True, local_key)
        else:
            _note_posts_now(fields, local_key, ctx.check_only)
        if fields:
            print(f"  {'Would update' if ctx.check_only else 'Updating'} dates: {local_key}")
            ctx.counts.updated += 1
            result = ctx.api.update_dates(ctx.course, ctype, canvas_id, fields)
            if result.get("date_warning"):
                warn(
                    f"ERROR: {local_key}: Canvas rejected the dates for \"{title}\": "
                    f"{result['date_warning']}",
                    ctx.errors,
                )
                continue
        existing["resolved_dates"] = resolved
        manifest_lib.flush(ctx.manifest_path, manifest)


def _apply_due_dates_only(ctx: SyncContext) -> None:
    """Apply due_dates overrides via dates-only API calls for items not already synced this run.

    Runs on every update. Each item's symbolic date resolution is cached in
    its manifest entry (``resolved_dates``); items whose resolution is
    unchanged are skipped without any API call, so the pass is O(changed
    entries) rather than O(all dated items).
    """
    course = ctx.course
    repo_path = ctx.repo_path
    manifest = ctx.manifest
    matcher = ctx.matcher
    errors = ctx.errors
    print("Applying due_dates...")
    for local_key, md_path, ctype in iter_gradeable_content(repo_path, matcher):
        if local_key in ctx.synced_keys:
            continue
        existing = manifest.get(local_key)
        if not existing or "canvas_id" not in existing:
            continue
        try:
            fm, _ = parse_frontmatter(md_path.read_text())
        except Exception:
            continue
        title = fm.get("title", md_path.stem)
        checkpoints = check_checkpoints(ctx.due_dates, fm, ctype, title, local_key, errors)
        if checkpoints is CHECKPOINTS_INVALID:
            print(f"  Not sending dates due to errors: {local_key}")
            continue
        override = find_due_date_override(ctx.due_dates, title, ctype)
        if override is None:
            if "resolved_dates" in existing:
                print(
                    f'  NOTICE: due_dates entry for "{title}" ({local_key}) was '
                    f"removed — leaving Canvas dates as-is"
                )
                del existing["resolved_dates"]
                manifest_lib.flush(ctx.manifest_path, manifest)
            continue
        keys = checkpoints_lib.SYMBOLIC_KEYS if checkpoints is not None else _DATE_KEYS
        resolved = resolve_dates_symbolic(override, keys)
        if not ctx.force_uploads and existing.get("resolved_dates") == resolved:
            if ctx.verbose:
                print(f"  Skipping (dates unchanged): {local_key}")
            continue
        canvas_id = existing["canvas_id"]
        if checkpoints is not None:
            # Checkpoint dates only go through GraphQL; REST's update_dates
            # would write them onto the parent (see capi.CHECKPOINT_PARENT_KEYS).
            if _checkpoints_enabled(ctx) is False:
                warn(checkpoints_lib.feature_off_message(local_key), errors)
                continue
            dates = checkpoints_lib.resolve_dates(fm, checkpoints, override, creating=False)
            _warn_empty_checkpoint_dates(dates, local_key, errors)
            print(f"  {'Would update' if ctx.check_only else 'Updating'} dates: {local_key}")
            ctx.counts.updated += 1
            if not _send_checkpoints(ctx, canvas_id, checkpoints, dates, local_key, converted=False):
                continue
            existing["resolved_dates"] = resolved
            manifest_lib.flush(ctx.manifest_path, manifest)
            continue
        date_fields = _resolve_date_overrides(override, canvas_id, local_key, errors)
        if date_fields:
            print(f"  {'Would update' if ctx.check_only else 'Updating'} dates: {local_key}")
            ctx.counts.updated += 1
            result = ctx.api.update_dates(course, ctype, canvas_id, date_fields)
            if result.get("date_warning"):
                msg = _date_rejection_message(
                    local_key, title, date_fields.get("due_at"), result.get("html_url")
                )
                warn(msg, errors)
                # Cache deliberately not updated: the next run retries (and
                # re-warns) until the dates are fixed in Canvas or the TOML.
                continue
        # Recorded even when there was nothing to send (everything resolved
        # KEEP) — the cache must advance or the entry re-triggers forever.
        existing["resolved_dates"] = resolved
        manifest_lib.flush(ctx.manifest_path, manifest)
    _apply_announcement_dates_only(ctx)


def _repair_rubric_associations(ctx: SyncContext) -> None:
    """Re-point assignments at rubrics this run had to re-create.

    Canvas soft-deletes a rubric as soon as its last association is destroyed,
    but leaves that rubric attached to whatever assignments referenced it, and
    re-creating the title mints a NEW canvas id instead of restoring the old
    rubric. So every assignment referencing a re-created title is still bound
    to a deleted rubric and has to be re-associated.

    This cannot ride on the normal upload path: an unchanged .md file returns
    from needs_sync before its frontmatter is ever parsed, so _apply_rubric
    never runs for it. Files already synced this run are skipped — they were
    associated with the new id on the way through.
    """
    if not ctx.recreated_rubrics:
        return
    print("Repairing rubric associations...")
    for local_key, md_path, ctype in iter_gradeable_content(
        ctx.repo_path, ctx.matcher
    ):
        # Assignments and graded discussions carry rubrics (see
        # _upload_assignment and _apply_discussion_rubric); quizzes don't.
        if ctype not in ("assignment", "discussion") or local_key in ctx.synced_keys:
            continue
        existing = ctx.manifest.get(local_key)
        if not existing or "canvas_id" not in existing:
            continue
        try:
            fm, body = parse_frontmatter(md_path.read_text())
        except Exception:
            continue
        # The upload path expands frontmatter snippets, so a shared
        # `rubric:` may live in one rather than in the file itself.
        fm, _ = expand_frontmatter_snippets(fm, body, md_path, ctx.snippets_dir)
        rubric_ref = fm.get("rubric")
        # Numeric references name a canvas id directly and are left alone: if
        # that id is the deleted rubric there is nothing to resolve it to.
        if not isinstance(rubric_ref, str) or rubric_ref not in ctx.recreated_rubrics:
            continue
        rubric_canvas_id = ctx.rubric_ids.get(rubric_ref)
        if rubric_canvas_id is None:
            continue
        if _skip_if_pinned(ctx, local_key):
            continue
        try:
            assignment_id = existing["canvas_id"]
            if ctype == "discussion":
                # The manifest holds the topic id; the rubric is on its
                # assignment. An ungraded one was already warned about on upload.
                assignment_id = ctx.api.get_discussion_assignment_id(
                    ctx.course, existing["canvas_id"]
                )
                if assignment_id is None:
                    continue
            ctx.api.associate_rubric_with_assignment(
                ctx.course,
                rubric_canvas_id,
                assignment_id,
                fm.get("use_for_grading", True),
            )
            print(f"  Re-associated rubric '{rubric_ref}': {local_key}")
        except Exception as exc:
            warn(
                f"WARNING: {local_key}: rubric re-association failed: {exc}",
                ctx.errors,
            )


def _check_due_dates_coverage(
    due_dates: list[dict[str, Any]],
    repo_path: Path,
    matcher: IgnoreMatcher | None = None,
    flags: dict[str, bool] | None = None,
) -> None:
    """Scan all content files and print warnings for due_dates mismatches.

    - A due_dates entry whose name doesn't match any content file.
    - A content file (assignment/discussion/quiz) with no due_dates entry —
      except one excluded from this offering by ``published_if`` (evaluates
      to False), which is expected to have no entry.
    """
    print("Checking due_dates coverage...")
    all_content: list[tuple[str, str]] = []  # (title, canvas_type)
    published_if_excluded: set[tuple[str, str]] = set()

    for local_key, md_path, ctype in iter_gradeable_content(repo_path, matcher):
        try:
            fm, _ = parse_frontmatter(md_path.read_text())
        except Exception:
            fm = {}
        title = fm.get("title", md_path.stem)
        all_content.append((title, ctype))
        if flags is not None and "published_if" in fm:
            if resolve_published_if(fm, flags, local_key, quiet=True) is not True:
                published_if_excluded.add((title, ctype))

    # Announcements can be matched by an entry, but need none.
    announcements: list[tuple[str, str]] = []
    for _key, md_path, ctype in iter_announcements(repo_path, matcher):
        try:
            fm, _ = parse_frontmatter(md_path.read_text())
        except Exception:
            fm = {}
        announcements.append((fm.get("title", md_path.stem), ctype))

    # Check each due_dates entry against all content (virtual entries name no content)
    for entry in due_dates:
        if is_virtual_entry(entry):
            continue
        name = entry.get("name", "")
        entry_type = entry.get("type", "")
        matched = any(
            title == name and relative_dates.types_match(entry_type, ctype)
            for title, ctype in (*all_content, *announcements)
        )
        if not matched:
            type_msg = f" (type={entry_type})" if entry_type else ""
            print(f"  WARNING: due_dates entry {name!r}{type_msg} did not match any content file")

    # Check each content file against due_dates
    without_entry: list[tuple[str, str]] = []
    for title, ctype in all_content:
        if (title, ctype) in published_if_excluded:
            continue
        if find_due_date_override(due_dates, title, ctype) is None:
            without_entry.append((title, ctype))
    if without_entry:
        print(
            "\nThe following content files have no entry in the centralized due_dates table:"
        )
        for title, canvas_type in without_entry:
            print(f"  {canvas_type}: {title}")


def find_due_date_override(
    due_dates: list[dict[str, Any]], title: str, canvas_type: str
) -> dict[str, Any] | None:
    """Find the matching centralized due_date entry for a content item.

    A virtual entry names a date, not content, so it never matches.
    """
    for entry in due_dates:
        if entry.get("name") != title or is_virtual_entry(entry):
            continue
        if not relative_dates.types_match(entry.get("type"), canvas_type):
            continue
        return entry
    return None


_DATE_SENTINELS = {"none", "keep", "create_none_then_keep"}

#: Returned by check_checkpoints when the file must not be uploaded.
CHECKPOINTS_INVALID = object()


def check_checkpoints(
    due_dates: list[dict[str, Any]] | None,
    frontmatter: dict[str, Any],
    canvas_type: str | None,
    title: str,
    local_key: str,
    errors: list[str] | None,
) -> Any:
    """Validate a file's ``checkpoints`` block and its due_dates entry.

    Returns the parsed Checkpoints, None for a file without the block, or
    CHECKPOINTS_INVALID after reporting each problem (the file is then neither
    uploaded nor has its dates sent).
    """
    problems: list[str] = []
    checkpoints = None
    try:
        checkpoints = checkpoints_lib.parse(frontmatter, canvas_type)
    except checkpoints_lib.CheckpointError as exc:
        problems.extend(exc.problems)
    if canvas_type in ("assignment", "discussion", "quiz") and not problems:
        entry = find_due_date_override(due_dates or [], title, canvas_type)
        problems.extend(checkpoints_lib.entry_problems(entry, checkpoints, canvas_type))
    if problems:
        for problem in problems:
            warn(f"ERROR: {local_key}: {problem}", errors)
        return CHECKPOINTS_INVALID
    return checkpoints


def _resolve_assignment_group_id(
    value: Any,
    assignment_group_ids: dict[str, int] | None,
    local_key: str,
    errors: list[str] | None,
) -> int | None:
    """Resolve an assignment_group_id frontmatter value (name or numeric ID) to a
    numeric Canvas ID. Prints and records a warning, returning None, if a name
    isn't found among the course's assignment groups."""
    if not isinstance(value, str):
        return value
    resolved = (assignment_group_ids or {}).get(value)
    if resolved is None:
        known = list(assignment_group_ids.keys()) if assignment_group_ids else []
        msg = (
            f"WARNING: {local_key}: assignment group '{value}' not found on Canvas "
            f"(known: {known}); skipping assignment_group_id"
        )
        warn(msg, errors)
        return None
    return resolved


def _resolve_assignment_group_in(
    params: dict[str, Any],
    assignment_group_ids: dict[str, int] | None,
    local_key: str,
    errors: list[str] | None,
) -> None:
    """Replace ``params["assignment_group_id"]`` (if present) with its numeric
    Canvas ID, or remove the key when the name is unknown (already warned)."""
    if "assignment_group_id" not in params:
        return
    resolved = _resolve_assignment_group_id(
        params["assignment_group_id"], assignment_group_ids, local_key, errors
    )
    if resolved is None:
        del params["assignment_group_id"]
    else:
        params["assignment_group_id"] = resolved


def _create_group_category(ctx: SyncContext, name: str) -> int | None:
    """Create the listed group set/group category ``name`` on Canvas.

    Records the new ID in ``ctx.group_category_ids``. On failure, warns into
    ``ctx.errors``, remembers the name so it is not retried, and returns None.
    """
    assert ctx.group_category_ids is not None
    try:
        new_id = ctx.api.create_group_category(ctx.course, name)
    except Exception as exc:
        warn(f"ERROR: could not create group set/group category {name!r}: {exc}", ctx.errors)
        ctx.group_category_failures.add(name)
        return None
    ctx.group_category_ids[name] = [new_id]
    ctx.counts.created += 1
    verb = "Would create" if ctx.check_only else "Created"
    print(f"  {verb} group set/group category: {name}")
    return new_id


def _load_group_category_ids(ctx: SyncContext) -> dict[str, list[int]]:
    """The course's group sets/group categories, fetched once per run."""
    if ctx.group_category_ids is None:
        ctx.group_category_ids = ctx.api.get_group_category_ids(ctx.course)
    return ctx.group_category_ids


def _ensure_group_categories(ctx: SyncContext) -> None:
    """Create every listed group set/group category that the course lacks.

    Only ever creates (empty ones); never renames, changes or deletes. Makes no
    request at all when the list is empty.
    """
    if not ctx.group_categories:
        return
    try:
        ids = _load_group_category_ids(ctx)
    except Exception as exc:
        warn(f"ERROR: could not list group sets/group categories: {exc}", ctx.errors)
        ctx.group_category_failures.update(ctx.group_categories)
        return
    for name in ctx.group_categories:
        if name not in ids:
            _create_group_category(ctx, name)


def _resolve_group_category_id(ctx: SyncContext, value: Any, local_key: str) -> int | None:
    """Resolve a group_category_id frontmatter value to a Canvas ID.

    An integer passes through unchanged. A string must be listed in
    course_settings.toml's group_categories (even when Canvas already has a
    group set/group category of that name); a listed name missing on Canvas is
    created. Anything unresolvable records an error and returns None: the
    caller must then not upload the file, so Canvas never gets a whole-class
    version of a group activity.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if not isinstance(value, str) or not value.strip():
        warn(
            f"ERROR: {local_key}: group_category_id must be a group set/group category "
            f"name or a numeric Canvas ID, got {value!r}; not uploaded",
            ctx.errors,
        )
        return None
    name = value.strip()
    if name not in ctx.group_categories:
        warn(
            f"ERROR: {local_key}: group set/group category {name!r} is not listed in "
            f"course_settings.toml; add it to group_categories "
            f"(group_categories = [..., {name!r}]). Not uploaded",
            ctx.errors,
        )
        return None
    if name in ctx.group_category_failures:
        warn(
            f"ERROR: {local_key}: group set/group category {name!r} could not be "
            f"created on Canvas; not uploaded",
            ctx.errors,
        )
        return None
    try:
        ids = _load_group_category_ids(ctx).get(name)
    except Exception as exc:
        warn(
            f"ERROR: {local_key}: could not list group sets/group categories: {exc}; "
            f"not uploaded",
            ctx.errors,
        )
        return None
    if not ids:
        new_id = _create_group_category(ctx, name)
        if new_id is None:
            print(f"  Not uploaded: {local_key}")
        return new_id
    if len(ids) > 1:
        warn(
            f"ERROR: {local_key}: Canvas has {len(ids)} group sets/group categories "
            f"named {name!r} (IDs {', '.join(map(str, ids))}); rename or delete the "
            f"extras in Canvas. Not uploaded",
            ctx.errors,
        )
        return None
    return ids[0]


def _resolve_date_overrides(
    override: dict[str, Any],
    canvas_id: int | None,
    local_key: str,
    errors: list[str] | None,
) -> dict[str, Any]:
    """Process date sentinel values from a due_dates override entry.

    Returns a dict of date keys to include in the Canvas API call.
    """
    result: dict[str, Any] = {}
    empty_fields: list[str] = []
    for dk in _DATE_KEYS:
        val = override.get(dk, "")
        if isinstance(val, str) and val.strip().lower() in _DATE_SENTINELS:
            sentinel = val.strip().lower()
            if sentinel == "none":
                result[dk] = ""
            elif sentinel == "keep":
                pass
            elif sentinel == "create_none_then_keep":
                if canvas_id is None:
                    result[dk] = ""
        elif val:
            result[dk] = val
        else:
            empty_fields.append(dk)
    if empty_fields:
        fields_str = ", ".join(empty_fields)
        msg = (
            f"WARNING: {local_key}: due_dates entry has empty value for {fields_str} "
            f"— treating as KEEP (use 'KEEP', 'NONE', 'CREATE_NONE_THEN_KEEP', or a date value to suppress this warning)"
        )
        warn(msg, errors)
    return result


def resolve_dates_symbolic(
    override: dict[str, Any], keys: tuple[str, ...] = _DATE_KEYS
) -> dict[str, str]:
    """Compute the symbolic date resolution of a due_dates entry, for caching.

    For each date key: a concrete date string (verbatim), "NONE" (clear the
    date on Canvas), or "KEEP" (leave Canvas alone). All three keys are always
    present so cached entries are self-describing. Sentinels stay symbolic —
    KEEP is the instruction *leave alone*, never a concrete date — and
    CREATE_NONE_THEN_KEEP resolves to KEEP because its clear-on-create meaning
    only applies while the item is first created (the full-sync path handles
    that; this resolution describes the steady state of an existing item).
    """
    resolved: dict[str, str] = {}
    for dk in keys:
        val = override.get(dk, "")
        if isinstance(val, str) and val.strip().lower() in _DATE_SENTINELS:
            resolved[dk] = "NONE" if val.strip().lower() == "none" else "KEEP"
        elif val:
            resolved[dk] = str(val)
        else:
            resolved[dk] = "KEEP"
    return resolved


def _date_rejection_message(
    local_key: str, title: str, due_at: str | None, html_url: str | None
) -> str:
    date_str = due_at or "(unknown)"
    parts = [
        f"ERROR: {local_key}: Could not set due date to {date_str} for \"{title}\"",
        " — it must fall between the Available From (unlock_at) and Available Until (lock_at)"
        " dates already set in Canvas.",
        " Content was synced without dates.",
    ]
    if html_url:
        parts.append(f" Check/fix in Canvas: {html_url}")
    parts.append(
        " (due date comes from the due_dates table in course_settings.toml,"
        " or from the file's frontmatter)"
    )
    return "".join(parts)


def _quiz_manual_save_message(local_key: str, title: str, html_url: str | None) -> str:
    where = html_url or "the quiz page in Canvas"
    return (
        f'WARNING: {local_key}: "{title}" is already published, so Canvas holds the'
        " question changes as a pending draft — students keep seeing the old questions"
        f' until the quiz is saved in the web UI. Open {where} and click "Save It Now".'
    )


def _file_referenced_snippets(path: Path, snippets_dir: Path) -> set[Path]:
    """Snippets referenced by a file's body, for staleness checks only.

    Swallows malformed frontmatter rather than raising — if the file does
    turn out to need a real sync, its own processing path reports the error.
    """
    try:
        _, body = parse_frontmatter(path.read_text())
    except (yaml.YAMLError, UnicodeDecodeError):
        return set()
    return find_referenced_snippets(body, path, snippets_dir)


def _question_files_referenced_snippets(questions_dir: Path, snippets_dir: Path) -> set[Path]:
    """Union of snippets referenced by every question file in questions_dir."""
    if not questions_dir.exists():
        return set()
    found: set[Path] = set()
    for q_path in questions_dir.glob("*.md"):
        found |= _file_referenced_snippets(q_path, snippets_dir)
    return found


def _module_file_title(module_md: Path, default: str) -> str:
    """The frontmatter ``title`` of a module file; ``default`` when the file
    has none or cannot be parsed (its own sync reports a parse error)."""
    try:
        frontmatter, _ = parse_frontmatter(module_md.read_text())
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return default
    title = frontmatter.get("title")
    return title if isinstance(title, str) and title.strip() else default


def _module_name_taken_reason(local_key: str, title: str, same_name: list[int]) -> str:
    """Why a module is not created for ``local_key``, and how to fix it."""
    ids = ", ".join(str(i) for i in same_name)
    which = "that module" if len(same_name) == 1 else "one of those modules"
    return (
        f"Canvas already has a module named "
        f"'{title}' (id {ids}) that the manifest does not link to this file. "
        "Rename the local or the Canvas module, or pair the file with "
        f"{which}: markdown-to-canvas fix-manifest --force-pair "
        f"{local_key}={same_name[0]} --apply (add the --config you used "
        "for this run; --pair-canvas-with-local instead pairs every "
        "unlinked file whose title matches exactly one Canvas item)"
    )


def _make_stub_creator(course, manifest, manifest_path, note: str, repo_root: Path, api=capi):
    """Build a stub-creator closure for rewrite_links.

    When a link references content that has not been synced yet, Canvas needs a
    placeholder object to point at; this records it in the manifest. ``note`` is
    the parenthetical shown in the "Stub-creating" line (it differs between the
    content and quiz call sites)."""

    def stub_creator(ref_local_path: str, ref_canvas_type: str) -> dict[str, Any]:
        is_file = ref_canvas_type == "file"
        if is_file:
            # Files are uploaded outright rather than stubbed: unlike a page or
            # assignment, a file's content is fully known here, so there is
            # nothing to fill in later and no stub type for it in the Canvas API.
            # The asset phase runs after the syllabus and content phases, so a
            # link to a not-yet-uploaded asset lands here; uploading now records
            # last_synced, and the later asset walk skips it as already synced.
            # canvas_type "file" only ever comes from an assets/ path
            # (link_rewrite._FOLDER_TO_TYPE), so assets/ is the right root.
            print(f"  Uploading referenced asset: {ref_local_path} ({note})")
            entry = api.upload_asset(
                course, repo_root / ref_local_path, repo_root / "assets"
            )
        else:
            title = Path(ref_local_path).stem.replace("-", " ").replace("_", " ").title()
            if ref_canvas_type == "module":
                # A module is matched to Canvas by name, so the stub gets the
                # module file's real title, and it must not be created beside
                # an unlinked Canvas module that already has that title (the
                # same guard as _sync_module).
                title = _module_file_title(repo_root / ref_local_path, title)
                same_name = api.find_module_ids_named(course, title)
                if same_name:
                    raise StubRefused(
                        _module_name_taken_reason(ref_local_path, title, same_name)
                    )
            print(f"  Stub-creating: {ref_local_path} ({note})")
            entry = api.create_stub(course, ref_canvas_type, title)
        extra = {
            k: v for k, v in entry.items() if k not in ("canvas_id", "canvas_type")
        }
        manifest_lib.record(
            manifest,
            manifest_path,
            ref_local_path,
            entry["canvas_id"],
            ref_canvas_type,
            extra=extra or None,
        )
        # Files are fully synced by this upload, so the recorded last_synced must
        # survive (the caller stores our return value back into the manifest,
        # clobbering what record() just wrote) — the later asset walk depends on
        # it to avoid re-checking Canvas. A stub, by contrast, still needs its
        # real content uploaded later, so its returned entry must stay without
        # last_synced or the content phase would wrongly treat the stub as done.
        return manifest[ref_local_path] if is_file else entry

    return stub_creator


def _leave_stale_for_deferred_links(
    manifest, manifest_path, local_key: str, deferred: list[str]
) -> None:
    """Drop ``last_synced`` from a file uploaded with unresolved announcement links.

    rewrite_links() cannot stub an announcement (Canvas would post it), so a
    link to one that has not been posted yet is uploaded without an href. The
    entry keeps its canvas_id, so the next run updates the same Canvas item,
    but stays stale so every update retries it until the link resolves. A
    file whose upload never recorded an entry is already stale."""
    if not deferred:
        return
    _leave_stale(manifest, manifest_path, local_key)
    print(
        f"  {local_key} will be retried on the next update, once the linked "
        f"announcement is posted: {', '.join(deferred)}"
    )


def _effective_mtime(paths: Iterable[Path], snippets_dir: Path) -> datetime:
    """Latest mtime among the given files and every snippet they reference.

    Editing an included snippet counts as changing each file that includes it,
    so the "is Canvas newer than local?" comparison uses this combined mtime."""
    result: datetime | None = None
    for path in paths:
        for p in (path, *_file_referenced_snippets(path, snippets_dir)):
            mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
            if result is None or mtime > result:
                result = mtime
    assert result is not None  # callers always pass at least one path
    return result


def _parse_frontmatter_or_warn(
    md_file: Path, local_key: str, errors: list[str] | None
) -> tuple[dict[str, Any], str] | None:
    """Parse a file's frontmatter, or warn and return None on malformed YAML."""
    try:
        return parse_frontmatter(md_file.read_text())
    except yaml.YAMLError as exc:
        _warn_malformed_frontmatter(local_key, exc, errors)
        return None
    except UnicodeDecodeError as exc:
        warn(f"ERROR: {local_key}: the file is not valid UTF-8 text: {exc}", errors)
        return None


def _warn_malformed_frontmatter(
    local_key: str, exc: yaml.YAMLError, errors: list[str] | None
) -> None:
    hint = ""
    if "mapping values are not allowed here" in str(exc):
        hint = " (hint: values containing colons must be quoted, e.g. title: \"Unit 01: Intro\")"
    warn(f"WARNING: {local_key}: malformed frontmatter{hint}: {exc}", errors)


_MODULE_LINK_RE = re.compile(rf"^(\s*)-\s+\[({LINK_TEXT}+)\]\(([^)]+)\)")
# A list line that looks like a link but that _MODULE_LINK_RE rejected (deeper
# bracket nesting, a ")" in the path) would otherwise become a text SubHeader
# showing the raw Markdown.
_MODULE_LINKLIKE_RE = re.compile(r"^\[.*\]\(.*\)")
_MODULE_LINK_TITLE_RE = re.compile(r'''^(.*?)\s+["'].*["']\s*$''')
_MODULE_HEADER_RE = re.compile(r"^#{1,6}\s+(.+)")
_MODULE_PLAIN_LIST_RE = re.compile(r"^(\s*)(?:[-*+]|\d+[.])\s+(.+)")
_INDENT_SPACES_PER_LEVEL = 2
MAX_CANVAS_INDENT = 5
_ITEM_ATTRS_RE = re.compile(r"<!--(.*?)-->")
_ITEM_ATTR_KV_RE = re.compile(r'(\w+)=["\']([^"\']*)["\']')
def _parse_item_attrs(comment_text: str) -> dict[str, str]:
    """Parse key="value" pairs from an HTML comment string."""
    return {m.group(1): m.group(2) for m in _ITEM_ATTR_KV_RE.finditer(comment_text)}


def _resolve_item_href(href: str, module_file: Path) -> Path:
    """The file a module item's link names.

    The path as written wins when that file exists. Otherwise the forms that
    Pandoc needs in page bodies are accepted too: ``<path with spaces>``,
    percent-encoding (``My%20Page.md``) and a ``#fragment``/``?query`` suffix.
    """
    href = href.strip()
    as_written = (module_file.parent / href).resolve()
    if as_written.exists():
        return as_written
    if href.startswith("<") and href.endswith(">"):
        href = href[1:-1]
        as_written = (module_file.parent / href).resolve()
        if as_written.exists():
            return as_written
    path_part, _suffix = split_suffix(href)
    return (module_file.parent / unquote(path_part)).resolve()


def parse_module_body(
    body: str, module_file: Path, course_root: Path,
    outside: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Parse a module body into an ordered list of item dicts.

    An item whose link resolves outside the course repo is left out. Its
    message is appended to ``outside`` when the caller gives a list (the
    caller then reports it, or ignores it in a passive probe); otherwise it
    is printed as a warning.
    """
    items: list[dict[str, Any]] = []
    for line, is_fenced in iter_lines_with_fence_info(body):
        if is_fenced:
            # Links/headings inside a code fence are literal text, not items.
            continue
        link_m = _MODULE_LINK_RE.match(line)
        if link_m:
            leading_spaces = len(link_m.group(1))
            indent = leading_spaces // _INDENT_SPACES_PER_LEVEL
            title, href = link_m.group(2), link_m.group(3)
            title_m = _MODULE_LINK_TITLE_RE.match(href)
            if title_m:
                href = title_m.group(1)
            if indent > MAX_CANVAS_INDENT:
                print(
                    f"  WARNING: indent level {indent} exceeds Canvas maximum"
                    f" ({MAX_CANVAS_INDENT}); clamping: {title}"
                )
                indent = MAX_CANVAS_INDENT
            attrs_m = _ITEM_ATTRS_RE.search(line)
            attrs = _parse_item_attrs(attrs_m.group(1)) if attrs_m else {}
            published_explicit = "published" in attrs
            published = attrs.get("published", "true").lower() != "false"

            # Detect absolute URLs → ExternalUrl item
            if href.startswith("http://") or href.startswith("https://"):
                target = attrs.get("target", "")
                new_tab = target != "_self"
                items.append(
                    {
                        "type": "ExternalUrl",
                        "title": title,
                        "url": href,
                        "new_tab": new_tab,
                        "indent": indent,
                        "published": published,
                    }
                )
            else:
                resolved = _resolve_item_href(href, module_file)
                try:
                    local_path = resolved.relative_to(course_root.resolve()).as_posix()
                except ValueError:
                    msg = (
                        f"{module_file.name}: item '{title}' links to {href}, "
                        f"which is outside the course repo (check the number "
                        f"of ../ segments); the item is skipped"
                    )
                    if outside is None:
                        print(f"  WARNING: {msg}")
                    else:
                        outside.append(msg)
                    continue
                items.append(
                    {
                        "type": "content", "title": title, "local_path": local_path,
                        "indent": indent,
                        # None (not explicit) is resolved in _sync_module from the
                        # referenced content file's own `published` frontmatter —
                        # Canvas republishes an item's content when a module item
                        # pointing at it is (re-)created with published=true, so
                        # defaulting to True here would silently re-publish content
                        # whose own frontmatter says published: false.
                        "published": published if published_explicit else None,
                    }
                )
            continue
        header_m = _MODULE_HEADER_RE.match(line)
        if header_m:
            items.append({"type": "SubHeader", "title": header_m.group(1),
                         "indent": 0})
            continue
        plain_m = _MODULE_PLAIN_LIST_RE.match(line)
        if plain_m:
            leading_spaces = len(plain_m.group(1))
            indent = leading_spaces // _INDENT_SPACES_PER_LEVEL + 1
            if indent > MAX_CANVAS_INDENT:
                print(
                    f"  WARNING: indent level {indent} exceeds Canvas maximum"
                    f" ({MAX_CANVAS_INDENT}); clamping: {plain_m.group(2).strip()}"
                )
                indent = MAX_CANVAS_INDENT
            text = plain_m.group(2).strip()
            if _MODULE_LINKLIKE_RE.match(text):
                print(
                    f"  WARNING: {module_file.name}: could not read this line as a "
                    f"link, so it becomes a text header: {text}"
                )
            items.append({"type": "SubHeader", "title": text, "indent": indent})
    return items


def _content_default_published(
    repo_root: Path,
    local_path: str,
    snippets_dir: Path,
    flags: dict[str, bool] | None = None,
) -> bool:
    """Published default for a module item with no explicit override.

    Mirrors content files' own `published` (or `published_if`) frontmatter so
    that re-syncing a module doesn't republish content the user explicitly
    unpublished.  Assets (non-.md targets, e.g. File items) have no such
    frontmatter, so they keep the historical default of True. A
    `published_if` problem (undefined flag, ambiguous with `published`) is
    resolved quietly — it is loudly reported when the referenced file syncs
    on its own — and defaults to not-published.
    """
    ref_path = repo_root / local_path
    if ref_path.suffix != ".md" or not ref_path.exists():
        return True
    try:
        ref_frontmatter, ref_body = parse_frontmatter(ref_path.read_text())
        ref_frontmatter, _ = expand_frontmatter_snippets(
            ref_frontmatter, ref_body, ref_path, snippets_dir
        )
    except yaml.YAMLError:
        return True
    return bool(
        resolve_published_if(ref_frontmatter, flags or {}, local_path, quiet=True)
    )


def check_title_collisions(
    md_files: list[Path],
    repo_root: Path,
) -> list[str]:
    """Detect content files that would collide in Canvas's flat namespace.

    Canvas identifies pages by title (slug) and assignments/discussions by title,
    so two files with the same title (from frontmatter, or filename stem as
    fallback) would overwrite each other.  Returns a list of error strings,
    one per collision group.
    """
    title_to_paths: dict[str, list[str]] = defaultdict(list)
    for md_file in md_files:
        try:
            fm, _ = parse_frontmatter(md_file.read_text())
        except Exception:
            fm = {}
        title = fm.get("title", md_file.stem)
        folder = md_file.relative_to(repo_root).parts[0]
        key = f"{folder}::{title}"
        title_to_paths[key].append(
            md_file.relative_to(repo_root).as_posix()
        )

    errors: list[str] = []
    for key, paths in title_to_paths.items():
        if len(paths) > 1:
            folder, title = key.split("::", 1)
            errors.append(
                f"ERROR: title collision in {folder}/: {len(paths)} files "
                f"share title \"{title}\": {', '.join(paths)}"
            )
    return errors


def _canvas_is_newer(
    course,
    local_key: str,
    local_mtime: datetime,
    manifest: manifest_lib.ManifestDict,
    newer_on_canvas: list[str],
    api=capi,
) -> bool:
    """Check if the Canvas version of an existing item is newer than the local file.

    Returns True (and appends to newer_on_canvas) if Canvas should be preserved.
    Only called when force_overwrite is False and the item already exists in the manifest.
    """
    entry = manifest.get(local_key)
    # No last_synced means the Canvas object holds only what this tool wrote
    # (a link stub, or a partially failed upload), never a finished upload, so
    # there is no Canvas-side edit to protect. A stub is always newer than the
    # local file, so without this check it would never be filled in.
    if entry is None or "last_synced" not in entry:
        return False
    canvas_type = entry.get("canvas_type")
    identifier = (
        entry.get("canvas_url") if canvas_type == "page" else entry.get("canvas_id")
    )
    if identifier is None:
        return False
    # Compare with the later of the local mtime and the last upload: a re-sync
    # caused by something other than a local edit (a course flag flip, a
    # changed due date quoted by a date placeholder) has a local file older
    # than Canvas's updated_at, which our own last upload set. The question
    # is whether Canvas was edited since that upload.
    since = max(local_mtime, datetime.fromisoformat(entry["last_synced"]))
    canvas_ts = api.get_canvas_updated_at(course, canvas_type, identifier)
    if canvas_ts is not None and canvas_ts > since:
        print(f"Skipping (Canvas is newer): {local_key}")
        newer_on_canvas.append(local_key)
        return True
    return False


def sync_syllabus(ctx: SyncContext) -> None:
    """Upload course_settings/syllabus.md as the Canvas course syllabus body."""
    repo_path = ctx.repo_path
    manifest = ctx.manifest
    errors = ctx.errors
    course_id = ctx.course_id
    syllabus_md = repo_path / "course_settings" / "syllabus.md"
    if not syllabus_md.exists():
        return
    local_key = "course_settings/syllabus.md"
    if not manifest_lib.needs_sync(
        manifest, local_key, syllabus_md, ctx.force_uploads,
        extra_mtime_paths=lambda: _file_referenced_snippets(syllabus_md, ctx.snippets_dir),
        current_flags=ctx.flags, verbose=ctx.verbose, extra_stale=_dates_stale(ctx),
    ):
        ctx.counts.skipped += 1
        if ctx.verbose:
            print(f"Skipping (up-to-date): {local_key}")
        return
    if _skip_if_pinned(ctx, local_key):
        return
    print("Would sync syllabus..." if ctx.check_only else "Syncing syllabus...")
    ctx.counts.updated += 1
    try:
        frontmatter, body = parse_frontmatter(syllabus_md.read_text())
    except yaml.YAMLError as exc:
        msg = f"WARNING: course_settings/syllabus.md: malformed frontmatter: {exc}"
        warn(msg, errors)
        return
    body = apply_conditionals(body, ctx.flags, local_key, errors)
    if body is None:
        print(f"  Skipping upload due to errors: {local_key}")
        return
    body = preprocess_snippets(
        body, syllabus_md, ctx.snippets_dir, errors, flags=ctx.flags, course_id=ctx.course_id
    )
    expanded = _expand_dates(ctx, body, local_key)
    if expanded is None:
        print(f"  Skipping upload due to errors: {local_key}")
        return
    body, dates_used = expanded
    html = markdown_to_html(body.strip()) if body.strip() else ""
    if date_placeholders.check_leftovers_html(html, local_key, errors):
        print(f"  Skipping upload due to errors: {local_key}")
        return
    error_count_before = len(errors)
    # A real stub creator, not a no-op: the syllabus syncs before the content
    # phases, so on a fresh course a syllabus link to a not-yet-synced page
    # needs a stub to point at (a {} entry would crash canvas_content_url).
    stub_creator = _make_stub_creator(
        ctx.course, manifest, ctx.manifest_path, "referenced from syllabus",
        repo_root=repo_path, api=ctx.api,
    )
    deferred: list[str] = []
    html = rewrite_links(
        html, syllabus_md, repo_path, manifest, course_id, stub_creator, errors,
        deferred=deferred, matcher=ctx.matcher,
    )
    if len(errors) > error_count_before:
        print(f"  Skipping upload due to errors: {local_key}")
        return
    ctx.api.update_syllabus_body(ctx.course, html)
    tracking = _tracking(_flags_used_for([syllabus_md], ctx.snippets_dir, ctx.flags), dates_used)
    manifest_lib.record(
        manifest, ctx.manifest_path, local_key, course_id, "syllabus",
        extra=tracking or None,
    )
    _leave_stale_for_deferred_links(manifest, ctx.manifest_path, local_key, deferred)


# course_settings.toml keys with a section of their own for change detection.
_SETTINGS_SECTION_KEYS = (
    "grading_standards",
    "dashboard_image",
    "assignment_groups",
    "late_policy",
    "default_post_policy",
    "tab_configuration",
    "front_page",
)
# Excluded from the metadata section but with no section of their own:
# due_dates changes are handled per-item by the dates pass (which runs every
# update), course_flags changes are handled per-file via flags_used,
# pinned_resources only gates uploads locally (nothing on Canvas to update), and
# relative_due_dates is only read by `generate-due-dates`.
_NON_METADATA_SETTINGS_KEYS = _SETTINGS_SECTION_KEYS + (
    "due_dates",
    "relative_due_dates",
    "course_flags",
    "pinned_resources",
    # Only decides whether update writes Canvas URL comments into local files.
    "record_canvas_urls",
    # Group sets/group categories are created by _ensure_group_categories every
    # full run, not by the course-settings phase.
    "group_categories",
    # The date-placeholder format only affects bodies, which re-sync through
    # their dates_used records.
    "replace_date_with_format",
    # Repo-format bookkeeping written by import/upgrade; never Canvas metadata.
    "format_version",
    "created_by",
    "upgraded_by",
)


def compute_settings_section_hashes(settings: dict[str, Any]) -> dict[str, str]:
    """Hash each course_settings.toml section for change detection.

    "metadata" covers every top-level key not claimed by another section, so
    unknown keys conservatively count as metadata (update_course_metadata
    reads the whole dict). A section absent from the file hashes a fixed
    marker rather than being omitted, so adding/removing it is a change like
    any other.
    """
    hashes = {
        key: _section_hash(settings.get(key, "<absent>"))
        for key in _SETTINGS_SECTION_KEYS
    }
    metadata = {
        k: v for k, v in settings.items() if k not in _NON_METADATA_SETTINGS_KEYS
    }
    hashes["metadata"] = _section_hash(metadata)
    return hashes


_SETTINGS_KEY = "course_settings/course_settings.toml"


@dataclass
class DeferredAgRules:
    """Assignment-group drop rules that Canvas rejected during the settings
    sync (the groups had too few assignments) and that must be re-applied
    after the content phase.

    The assignment_groups section hash is not recorded while rules are
    deferred: ``finish_deferred_ag_rules`` records it only when every rule is
    accepted. If the re-apply fails, or the run stops before it, the section
    stays stale and the next run sends the groups again.
    """

    names: list[str] = field(default_factory=list)
    #: The assignment_groups section hash to record once the rules are applied.
    section_hash: str = ""
    #: True when no other settings section failed, so the entry may be marked
    #: synced once the rules are applied.
    others_ok: bool = True

    def __bool__(self) -> bool:
        return bool(self.names)


def finish_deferred_ag_rules(
    course,
    deferred: DeferredAgRules,
    groups: list[dict[str, Any]],
    manifest: dict,
    manifest_path: Path | None,
    api=capi,
) -> None:
    """Re-apply deferred drop rules; record the assignment_groups section as
    synced only if Canvas accepted all of them."""
    if not deferred:
        return
    failed = api.apply_assignment_group_rules(course, groups, deferred.names)
    if failed:
        return
    entry = manifest.get(_SETTINGS_KEY)
    if entry is None:
        return
    hashes = dict(entry.get("section_hashes") or {})
    hashes["assignment_groups"] = deferred.section_hash
    manifest_lib.record(
        manifest, manifest_path, _SETTINGS_KEY,
        entry.get("canvas_id", 0), entry.get("canvas_type", "course_settings"),
        extra={"section_hashes": hashes},
        mark_synced=deferred.others_ok,
    )


def sync_course_settings(
    course,
    repo_path: Path,
    manifest: dict,
    manifest_path: Path | None,
    force_uploads: bool = False,
    verbose: bool = False,
    settings: dict | None = None,
    errors: list[str] | None = None,
    api=capi,
    check_only: bool = False,
    counts: SyncCounts | None = None,
) -> tuple[dict[str, int], set[str], DeferredAgRules, set[str]]:
    """Sync course_settings.toml: metadata, grading standards, assignment groups, policies, rubrics.

    ``check_only`` (a dry run) changes the progress wording to "Would ...";
    ``counts`` receives one update for the settings file when any section is
    stale, and one create or update per rubric sent.

    Sections of the settings file are change-detected individually via hashes
    cached in the manifest entry's ``section_hashes`` sub-table, so editing
    one section (or [course_flags], or due_dates) re-runs only the affected
    actions. Rubrics in rubrics.toml are likewise change-detected per rubric
    via the ``rubric_hashes`` sub-table (keyed by title). If ``settings`` is
    provided (pre-loaded), the file is not re-read.

    Returns ({rubric_title: canvas_id}, changed_sections, deferred_ag_rules,
    recreated_rubrics): changed_sections is the set of section names actually
    (re)applied this run (run_sync's front-page phase keys off "front_page"),
    deferred_ag_rules names the assignment groups whose drop rules Canvas
    rejected (too few assignments); the caller must pass it to
    finish_deferred_ag_rules after the content phase. Until then the
    assignment_groups section is not recorded as synced. And
    recreated_rubrics holds titles that had to be re-created because Canvas no
    longer listed them (see _repair_rubric_associations).
    """
    settings_path = repo_path / "course_settings" / "course_settings.toml"
    rubrics_path = repo_path / "course_settings" / "rubrics.toml"
    settings_key = _SETTINGS_KEY
    rubrics_key = "course_settings/rubrics.toml"
    deferred_ag_rules = DeferredAgRules()
    changed_sections: set[str] = set()

    if settings is None and settings_path.exists():
        with settings_path.open("rb") as fh:
            settings = tomllib.load(fh)

    # The dashboard image file's own mtime joins the staleness check: editing
    # the image alone must re-upload it, not just editing the TOML.
    image_rel = (settings or {}).get("dashboard_image")
    image_path = repo_path / image_rel if image_rel else None

    def _image_paths() -> list[Path]:
        return [image_path] if image_path is not None and image_path.exists() else []

    settings_stale = settings_path.exists() and manifest_lib.needs_sync(
        manifest, settings_key, settings_path, force_uploads,
        extra_mtime_paths=_image_paths,
    )
    rubrics_stale = rubrics_path.exists() and manifest_lib.needs_sync(
        manifest, rubrics_key, rubrics_path, force_uploads
    )

    # A rubric can disappear from Canvas while rubrics.toml is untouched:
    # Canvas soft-deletes a rubric the moment its last association is
    # destroyed, and a soft-deleted rubric drops out of the course rubric list
    # even though assignments still point at it (the Canvas UI's Rubrics page
    # keeps showing it, which makes this look like a lookup bug rather than a
    # missing rubric). Detect it here, before any content phase, so the rubric
    # is re-created and rubric_ids is right for the rest of the run — the
    # per-rubric hash cache would otherwise skip it forever.
    live_rubric_ids: dict[str, int] | None = None
    local_rubrics: list[dict[str, Any]] = []
    missing_on_canvas: set[str] = set()
    if rubrics_path.exists():
        with rubrics_path.open("rb") as fh:
            local_rubrics = tomllib.load(fh).get("rubrics", [])
        if local_rubrics:
            try:
                live_rubric_ids = api.get_rubric_ids(course)
            except Exception:
                live_rubric_ids = None
            if live_rubric_ids is not None:
                # Only a title this repo has synced before can have gone
                # missing; one Canvas has never seen is simply new (first sync,
                # or --check-as-new-course against its simulated empty course), and the
                # hash cache already treats it as stale.
                synced_before = (manifest.get(rubrics_key) or {}).get(
                    "rubric_hashes"
                ) or {}
                missing_on_canvas = {
                    title
                    for title in (r.get("title", "") for r in local_rubrics)
                    if title and title in synced_before and title not in live_rubric_ids
                }
                for title in sorted(missing_on_canvas):
                    print(
                        f"  NOTICE: rubric '{title}' is in rubrics.toml but no "
                        f"longer on Canvas (deleted there); re-creating it"
                    )

    if not settings_stale and not rubrics_stale and not missing_on_canvas:
        if verbose and settings_path.exists():
            print(f"Skipping (up-to-date): {settings_key}")
        if live_rubric_ids is not None:
            return live_rubric_ids, changed_sections, deferred_ag_rules, set()
        try:
            return (
                api.get_rubric_ids(course), changed_sections, deferred_ag_rules, set()
            )
        except Exception:
            return {}, changed_sections, deferred_ag_rules, set()

    if settings_stale:
        assert settings is not None  # settings_path exists when settings_stale
        entry = manifest.get(settings_key) or {}
        recorded_hashes = entry.get("section_hashes")
        current_hashes = compute_settings_section_hashes(settings)
        if force_uploads or recorded_hashes is None:
            stale_sections = set(current_hashes)
        else:
            stale_sections = {
                name
                for name, digest in current_hashes.items()
                if recorded_hashes.get(name) != digest
            }
            # Image file newer than the last sync: the path string (and its
            # hash) is unchanged, but the upload must re-run.
            if image_path is not None and image_path.exists() and manifest_lib.needs_sync(
                manifest, settings_key, image_path, False
            ):
                stale_sections.add("dashboard_image")
        # update_course_metadata's output also depends on grading standards
        # (grading_standard_id) and assignment groups (group_weight inference).
        if stale_sections & {"grading_standards", "assignment_groups"}:
            stale_sections.add("metadata")

        if stale_sections:
            print("Would sync course settings..." if check_only else "Syncing course settings...")
            if counts is not None:
                counts.updated += 1
        elif verbose:
            print(f"Skipping (no section changed): {settings_key}")
        if verbose:
            for name in sorted(set(current_hashes) - stale_sections):
                print(f"  Skipping section (unchanged): {name}")

        # Hashes for sections that succeeded this run; a failed section keeps
        # its old hash (or none), so the next run retries exactly that section.
        new_hashes = dict(recorded_hashes or {})
        section_failures: list[str] = []

        def _section_done(name: str) -> None:
            changed_sections.add(name)
            new_hashes[name] = current_hashes[name]

        def _section_failed(name: str, exc: Exception, detail: str = "") -> None:
            warn(
                f"WARNING: course_settings section '{name}' failed{detail}: {exc}",
                errors,
            )
            section_failures.append(name)

        grading_standards = settings.get("grading_standards", [])
        assignment_groups = settings.get("assignment_groups", [])
        late_policy = settings.get("late_policy", {})
        default_post_policy = settings.get("default_post_policy", {})

        # §1c: grading standards (needed before §1a so we can set grading_standard_id)
        gs_id = None
        if "grading_standards" in stale_sections:
            gs_result = api.sync_grading_standards(course, grading_standards)
            gs_id = gs_result.standard_id
            if gs_result.mismatches:
                # Deliberately NOT marked done, and pushed onto section_failures
                # so the manifest entry is written without last_synced. Both are
                # needed for the error to persist: the missing hash re-runs this
                # section, and the missing last_synced is what makes needs_sync()
                # look at the file again at all when its mtime hasn't changed.
                # Grades matter too much to report a scheme conflict once and
                # then fall silent.
                for message in gs_result.mismatches:
                    warn(message, errors)
                section_failures.append("grading_standards")
            else:
                _section_done("grading_standards")

        # §1a: core course metadata. When only metadata changed, gs_id is None
        # and update_course_metadata leaves the course's grading standard alone.
        if "metadata" in stale_sections:
            try:
                refused = api.update_course_metadata(
                    course, settings, grading_standard_id=gs_id
                )
            except Exception as exc:
                _section_failed("metadata", exc)
            else:
                if refused:
                    # The rest of the section was applied; these fields are
                    # gated by the account's role permissions and will keep
                    # being refused, so the section is still marked done rather
                    # than re-probed on every run.
                    warn(
                        "WARNING: Canvas refused these course_settings fields "
                        f"({', '.join(refused)}) — your Canvas account lacks "
                        "permission to change them on this course. Comment them "
                        "out in course_settings.toml, or ask a Canvas admin.",
                        errors,
                    )
                _section_done("metadata")

        # Dashboard image
        if "dashboard_image" in stale_sections:
            image_ok = True
            if image_rel:
                if image_path is not None and image_path.exists():
                    verb = "Would upload" if check_only else "Uploading"
                    print(f"  {verb} dashboard image: {image_rel}")
                    try:
                        api.upload_course_image(course, image_path)
                    except Exception as exc:
                        _section_failed("dashboard_image", exc)
                        image_ok = False
                else:
                    print(f"  WARNING: dashboard_image file not found: {image_rel}")
            if image_ok:
                _section_done("dashboard_image")

        # §1d: assignment groups. Drop rules that Canvas rejects because the
        # group has no assignments yet (always so on a fresh course) are deferred
        # and re-applied after the content phase by run_sync.
        if "assignment_groups" in stale_sections:
            deferred_ag_rules.names = api.sync_assignment_groups(course, assignment_groups)
            if deferred_ag_rules:
                # The groups were sent but their drop rules were not: keep the
                # section stale (no hash) until finish_deferred_ag_rules sees
                # Canvas accept the rules, so a failed or skipped re-apply is
                # retried on the next run instead of being forgotten.
                changed_sections.add("assignment_groups")
                new_hashes.pop("assignment_groups", None)
                deferred_ag_rules.section_hash = current_hashes["assignment_groups"]
            else:
                _section_done("assignment_groups")

        # §1e: late policy
        if "late_policy" in stale_sections:
            late_ok = True
            if late_policy:
                try:
                    api.update_late_policy(course, late_policy)
                except Exception as exc:
                    _section_failed(
                        "late_policy", exc, f" (late_policy={late_policy!r})"
                    )
                    late_ok = False
            if late_ok:
                _section_done("late_policy")

        # §1b: default post policy
        if "default_post_policy" in stale_sections:
            post_ok = True
            if "post_manually" in default_post_policy:
                post_manually = default_post_policy["post_manually"]
                try:
                    api.update_post_policy(course, post_manually)
                except Exception as exc:
                    _section_failed(
                        "default_post_policy",
                        exc,
                        f" (post_manually={post_manually!r})",
                    )
                    post_ok = False
            if post_ok:
                _section_done("default_post_policy")

        # Course-navigation (left sidebar) order/visibility. A nested
        # tab_configuration never gets here: repo_format.check_repo_format moves
        # it to the top level (or reports it, in a dry run) before any sync.
        tab_config_raw = settings.get("tab_configuration")
        if tab_config_raw is None:
            if "tab_configuration" in stale_sections:
                _section_done("tab_configuration")
        elif "tab_configuration" in stale_sections:
            tabs_ok = True
            if tab_config_raw:
                try:
                    tab_config = (
                        json.loads(tab_config_raw)
                        if isinstance(tab_config_raw, str)
                        else tab_config_raw
                    )
                except (json.JSONDecodeError, TypeError) as exc:
                    print(f"  WARNING: tab_configuration is not valid JSON; skipping: {exc}")
                    tab_config = None
                if tab_config:
                    try:
                        api.sync_tab_configuration(course, tab_config)
                    except Exception as exc:
                        _section_failed("tab_configuration", exc)
                        tabs_ok = False
            if tabs_ok:
                _section_done("tab_configuration")

        # front_page has no action here; run_sync's front-page phase keys off
        # its presence in changed_sections.
        if "front_page" in stale_sections:
            _section_done("front_page")

        # mark_synced=False on any section failure leaves the entry stale, so
        # the next run re-checks hashes and retries exactly the failed sections.
        # Deferred drop rules do the same until finish_deferred_ag_rules
        # records them.
        deferred_ag_rules.others_ok = not section_failures
        manifest_lib.record(
            manifest,
            manifest_path,
            settings_key,
            0,
            "course_settings",
            extra={"section_hashes": new_hashes},
            mark_synced=not section_failures and not deferred_ag_rules,
        )

    # §15: rubrics (tracked independently from course_settings.toml).
    # Each rubric's canonical-JSON hash is cached in the manifest entry's
    # rubric_hashes sub-table, so when the file's mtime is stale only rubrics
    # whose content actually changed are re-sent.
    rubric_ids: dict[str, int] = {}
    recreated_rubrics: set[str] = set()
    if rubrics_stale or missing_on_canvas:
        rubrics = local_rubrics
        entry = manifest.get(rubrics_key) or {}
        recorded_rubric_hashes = entry.get("rubric_hashes")
        current_rubric_hashes = {
            r.get("title", ""): _section_hash(r) for r in rubrics
        }
        if force_uploads or recorded_rubric_hashes is None:
            stale_rubrics = list(rubrics)
        else:
            # A title missing from Canvas is stale no matter what the cached
            # hash says — that cache is what would otherwise pin the broken
            # state in place run after run.
            stale_rubrics = [
                r
                for r in rubrics
                if r.get("title", "") in missing_on_canvas
                or recorded_rubric_hashes.get(r.get("title", ""))
                != current_rubric_hashes[r.get("title", "")]
            ]
        if stale_rubrics:
            print("Would sync rubrics..." if check_only else "Syncing rubrics...")
        elif verbose and rubrics:
            print(f"Skipping (no rubric changed): {rubrics_key}")
        if verbose:
            stale_titles = {r.get("title", "") for r in stale_rubrics}
            for t in sorted(set(current_rubric_hashes) - stale_titles):
                print(f"  Skipping rubric (unchanged): {t}")
        # Titles removed from the file drop out of the cache; successes below
        # overwrite their old hash, failures keep it so the next run retries
        # exactly the failed rubrics.
        new_rubric_hashes = {
            t: h
            for t, h in (recorded_rubric_hashes or {}).items()
            if t in current_rubric_hashes
        }
        rubrics_failed = False
        if stale_rubrics:
            try:
                rubric_ids, created, updated, failed = api.sync_rubrics(
                    course, stale_rubrics
                )
            except Exception as exc:
                print(f"  WARNING: rubrics sync failed: {exc}")
                rubrics_failed = True
            else:
                for t in updated:
                    print(f"  {'Would update' if check_only else 'Updated'} rubric: {t}")
                for t in created:
                    print(f"  {'Would create' if check_only else 'Created'} rubric: {t}")
                if counts is not None:
                    counts.updated += len(updated)
                    counts.created += len(created)
                # Canvas mints a new id rather than restoring the deleted
                # rubric, so assignments still referencing the old id get
                # re-pointed after the content phase.
                recreated_rubrics = set(created) & missing_on_canvas
                for t, err in failed:
                    print(f"  WARNING: rubric '{t}' sync failed: {err}")
                    rubrics_failed = True
                for t in created + updated:
                    if t in current_rubric_hashes:
                        new_rubric_hashes[t] = current_rubric_hashes[t]
        manifest_lib.record(
            manifest, manifest_path, rubrics_key, 0, "rubrics",
            extra={"rubric_hashes": new_rubric_hashes},
            mark_synced=not rubrics_failed,
        )
    if not rubric_ids:
        if live_rubric_ids is not None:
            rubric_ids = live_rubric_ids
        else:
            try:
                rubric_ids = api.get_rubric_ids(course)
            except Exception:
                pass

    return rubric_ids, changed_sections, deferred_ag_rules, recreated_rubrics


def _phase_assets(ctx: SyncContext) -> None:
    """Phase 1: Upload assets (depth-first, files before subdirs, alphabetical)."""
    assets_dir = ctx.repo_path / "assets"
    if assets_dir.exists():
        _walk_assets(ctx, assets_dir, assets_dir)


def _phase_content(ctx: SyncContext) -> bool:
    """Phase 2: Upload content (announcements first, then the other folders).

    Returns False if collision check passes; True if aborted due to collisions.
    """
    repo_path = ctx.repo_path
    matcher = ctx.matcher
    errors = ctx.errors
    verbose = ctx.verbose
    skip = {
        "assets",
        "modules",
        "quizzes",
        "snippets",
        "course_settings",
        "question_banks",
    }
    # announcements/ goes first so an announcement being posted this run has a
    # manifest entry before any page/assignment/discussion that links to it is
    # rewritten; otherwise that link would be left unresolved for one more run.
    content_dirs = sorted(
        (
            d
            for d in repo_path.iterdir()
            if d.is_dir()
            and not d.name.startswith(".")
            and d.name not in skip
            and not matcher.is_ignored(d, repo_path)
        ),
        key=lambda d: (d.name != "announcements", d.name),
    )
    all_content_files: list[Path] = []
    for content_dir in content_dirs:
        for md_file in sorted(content_dir.rglob("*.md")):
            if not md_file.is_file():
                continue  # a folder whose name ends in .md
            if matcher.is_ignored(md_file, repo_path):
                if verbose:
                    print(f"Ignoring: {md_file.relative_to(repo_path).as_posix()}")
                continue
            all_content_files.append(md_file)

    collision_errors = check_title_collisions(all_content_files, repo_path)
    if collision_errors:
        for msg in collision_errors:
            warn(msg, errors)
        print("\nAborting: resolve title collisions before syncing.")
        return True

    for md_file in all_content_files:
        _sync_content_file(ctx, md_file)
    return False


def _phase_quizzes(ctx: SyncContext) -> None:
    """Phase 2.5: Upload quizzes (each quiz lives in its own sub-folder)."""
    repo_path = ctx.repo_path
    matcher = ctx.matcher
    verbose = ctx.verbose
    quizzes_dir = repo_path / "quizzes"
    if quizzes_dir.exists():
        for quiz_folder in sorted(d for d in quizzes_dir.iterdir() if d.is_dir()):
            if matcher.is_ignored(quiz_folder, repo_path):
                if verbose:
                    print(f"Ignoring: {quiz_folder.relative_to(repo_path).as_posix()}")
                continue
            quiz_md = quiz_folder / f"{quiz_folder.name}.md"
            if quiz_md.exists():
                _sync_quiz(ctx, quiz_folder, quiz_md)


def _phase_question_banks(ctx: SyncContext) -> None:
    """Phase 2.6: Sync question banks."""
    _sync_question_banks(ctx)


def _phase_front_page(
    ctx: SyncContext, front_page_path: str | None, front_page_changed: bool
) -> None:
    """Phase 2.7: Set front page (only when the front_page setting or the target page was re-synced)."""
    course = ctx.course
    manifest = ctx.manifest
    errors = ctx.errors
    synced_keys = ctx.synced_keys
    if front_page_path and (front_page_changed or front_page_path in synced_keys):
        entry = manifest.get(front_page_path)
        if entry and "canvas_url" in entry:
            verb = "Would set" if ctx.check_only else "Setting"
            print(f"{verb} front page: {front_page_path}")
            try:
                ctx.api.set_front_page(course, entry["canvas_url"])
            except Exception as exc:
                if "unpublished" in str(exc).lower():
                    msg = (
                        f"front_page '{front_page_path}' must be published before it can be set "
                        f"as the front page. Add the following to its frontmatter and re-run:\n"
                        f"    published: true"
                    )
                else:
                    msg = f"set front page failed for '{front_page_path}': {exc}"
                print(f"  WARNING: {msg}")
                errors.append(msg)
                _forget_front_page_section(ctx)
        else:
            msg = f"front_page '{front_page_path}' not found in manifest — sync the page first"
            print(f"  WARNING: {msg}")
            errors.append(msg)
            _forget_front_page_section(ctx)


def _forget_front_page_section(ctx: SyncContext) -> None:
    """Make the next update set the front page again, after it failed.

    sync_course_settings already recorded the front_page section as applied.
    Dropping that section's hash (and last_synced, so the settings file is
    looked at again) makes it a changed section on the next run."""
    entry = ctx.manifest.get("course_settings/course_settings.toml")
    if not isinstance(entry, dict):
        return
    hashes = entry.get("section_hashes")
    if isinstance(hashes, dict):
        hashes.pop("front_page", None)
    entry.pop("last_synced", None)
    manifest_lib.flush(ctx.manifest_path, ctx.manifest)


def _phase_modules(ctx: SyncContext, force_uploads: bool) -> None:
    """Phase 3: Sync modules (alphabetical, with optional explicit position from module_order.toml)."""
    repo_path = ctx.repo_path
    manifest = ctx.manifest
    manifest_path = ctx.manifest_path
    matcher = ctx.matcher
    errors = ctx.errors
    verbose = ctx.verbose
    course = ctx.course
    snippets_dir = ctx.snippets_dir
    synced_keys = ctx.synced_keys
    _order_key = "course_settings/module_order.toml"
    _order_path = repo_path / _order_key
    order_entries = _load_module_order(repo_path)
    position_map = _local_module_positions(order_entries)
    order_changed = _order_path.exists() and manifest_lib.needs_sync(
        manifest, _order_key, _order_path, force_uploads
    )
    modules_dir = repo_path / "modules"
    if modules_dir.exists():
        modules_with_updated_refs: set[Path] = set()
        if synced_keys:
            for md_file in modules_dir.glob("*.md"):
                if matcher.is_ignored(md_file, repo_path):
                    continue
                try:
                    _, body = parse_frontmatter(md_file.read_text())
                except yaml.YAMLError:
                    continue
                # Passive probe: conditionals are NOT applied here, so refs in
                # false branches still count — a conservative superset that at
                # worst re-syncs a module unnecessarily. The real _sync_module
                # pass applies (and reports errors for) the directives.
                body = preprocess_snippets(body, md_file, snippets_dir)
                items = parse_module_body(body, md_file, repo_path, outside=[])
                refs = {i["local_path"] for i in items if i["type"] == "content"}
                if refs & synced_keys:
                    modules_with_updated_refs.add(md_file)

        for md_file in sorted(modules_dir.glob("*.md")):
            if matcher.is_ignored(md_file, repo_path):
                if verbose:
                    print(f"Ignoring: {md_file.relative_to(repo_path).as_posix()}")
                continue
            position = position_map.get(md_file.name)
            force_this = force_uploads or md_file in modules_with_updated_refs
            had_module_warnings = _sync_module(
                ctx, md_file, position=position, force_this=force_this
            )
            if had_module_warnings:
                errors.append(f"module {md_file.name}: some items could not be added")
    if order_changed:
        ctx.counts.updated += 1
        all_positioned = _reorder_modules(
            course, order_entries, repo_path, manifest, errors,
            api=ctx.api, manifest_path=manifest_path, check_only=ctx.check_only,
        )
        # Left stale when a module could not be positioned, so the next
        # update tries the order again.
        manifest_lib.record(
            manifest, manifest_path, _order_key, 0, "module_order",
            mark_synced=all_positioned,
        )


def _phase_due_dates(ctx: SyncContext, due_dates: list) -> None:
    """Phase 4: Apply and check due dates.

    Runs on every update; the per-item resolved_dates cache keeps unchanged
    items API-free. Also runs when the due_dates table is empty but cached
    resolutions remain, so entry removals still get their one-time notice.
    """
    have_cached = any(
        isinstance(e, dict) and "resolved_dates" in e for e in ctx.manifest.values()
    )
    if due_dates or have_cached:
        _apply_due_dates_only(ctx)
    if due_dates:
        _check_due_dates_coverage(due_dates, ctx.repo_path, ctx.matcher, ctx.flags)


def _setup_mode(
    config: Config, repo_path: Path, mode: SyncMode
) -> tuple[Any, Any, manifest_lib.ManifestDict, Path | None]:
    """(api, course, manifest, manifest_path) for a run in ``mode``.

    Prints the dry-run banner. In noop mode the course's requester is wrapped
    so that a non-GET request raises (dryrun.block_writes), as a backstop to
    NoopCanvas simulating every write.
    """
    manifest_name = manifest_lib.manifest_name_for(config.config_path)
    if mode == "new_course":
        print(
            "CHECK MODE: simulating a first sync to a brand-new empty Canvas "
            f"course.\nNothing will be uploaded and {manifest_name} will "
            "not be modified.\n"
        )
        return dryrun.DryRunCanvas(), dryrun.DryRunCourse(), {}, None
    manifest_path = manifest_lib.manifest_path_for(repo_path, config.config_path)
    manifest = manifest_lib.load(manifest_path)
    course = capi.get_course(config)
    if mode == "noop":
        print(
            "NOOP MODE: showing what update would do to this course.\n"
            f"Nothing will be changed in Canvas and {manifest_name} will not "
            "be modified.\n"
        )
        dryrun.block_writes(course)
        return dryrun.NoopCanvas(), course, manifest, None
    return capi, course, manifest, manifest_path


def _print_check_pins_note(
    pinned: list[str], ignore_pinned: bool, verbose: bool
) -> None:
    """The --check-as-new-course note about pinned_resources (none without pins)."""
    if not pinned:
        return
    n = len(pinned)
    entries = "entry" if n == 1 else "entries"
    if ignore_pinned:
        print(
            f"Note: {n} pinned_resources {entries} temporarily \"unpinned\" for "
            "this simulated run (--ignore-pinned-resources), so pinned content "
            "is checked like everything else."
        )
        if verbose:
            for entry in pinned:
                print(f"  {entry}")
    else:
        print(
            f"Note: {n} pinned_resources {entries} will be skipped; add "
            "--ignore-pinned-resources to check them too."
        )
    print()


def _print_noop_summary(ctx: SyncContext) -> None:
    counts = ctx.counts
    rows = [
        ("Would create", counts.created),
        ("Would update", counts.updated),
        ("Up to date (skipped)", counts.skipped),
        ("Newer on Canvas", len(ctx.newer_on_canvas)),
        ("Problems", len(ctx.errors)),
    ]
    width = max(len(label) for label, _ in rows) + 1
    print("\nNOOP SUMMARY (nothing was changed)")
    for label, value in rows:
        print(f"  {label + ':':<{width}} {value:>4}")


def _finish_run(ctx: SyncContext, mode: SyncMode) -> bool:
    """Print the end-of-run summaries and return True if any errors occurred."""
    _print_newer_on_canvas_summary(ctx.newer_on_canvas)
    _print_pinned_summary(ctx.pinned_skips)
    _print_unpublishable_summary(ctx.unpublishable_items)
    _print_ignored_fields_summary(ctx.ignored_fields)
    _print_errors_summary(ctx.errors)
    if mode == "noop":
        _print_noop_summary(ctx)
    return bool(ctx.errors)


def run_sync(
    config: Config,
    repo_path: Path,
    force_uploads: bool = False,
    force_overwrite: bool = False,
    verbose: bool = False,
    mode: SyncMode = "real",
    new_paths: Iterable[str] = (),
    commands: Commands | None = None,
    ignore_pinned: bool = False,
    url_label: str | None = None,
    url_label_note: str | None = None,
) -> bool:
    """Main sync pipeline: assets → content → modules. Returns True if any errors occurred.

    mode="new_course" runs the same pipeline as a dry run simulating a first
    sync to a brand-new empty Canvas course: the on-disk manifest is ignored
    (every file takes the full processing path), all Canvas traffic goes to an
    in-memory DryRunCanvas, and nothing is written (no Canvas changes, no
    manifest changes — see manifest_path=None).

    mode="noop" is a dry run against the real course: the manifest is loaded
    from disk but never written, reads go to Canvas, and every write is
    simulated by a dryrun.NoopCanvas (see _setup_mode).

    The manifest file is the one belonging to ``config`` (see
    ``manifest.manifest_name_for``), so two canvas.toml files in one repo keep
    two independent sets of Canvas IDs.

    ``new_paths`` (``update --new``) and ``commands`` go to the unrecorded-move
    check, which runs before any Canvas change and is skipped in
    new-course mode.

    ``ignore_pinned`` (``update --check-as-new-course
    --ignore-pinned-resources``; new-course mode only) treats every
    pinned_resources entry as unpinned for the run. The entries are still
    validated, and the coverage warning still uses them.

    ``url_label`` is the course-registry key that labels this run's Canvas URL
    comments (see url_comments.py); with None, ``url_label_note`` says why no
    comments are written. Real mode only.
    """
    repo_format.check_repo_format(repo_path)
    matcher = load_ignore_matcher(repo_path)
    # Before any Canvas request: an invalid virtual due_dates entry stops the run.
    check_virtual_due_dates(load_due_dates(repo_path), repo_path, matcher)
    api, course, manifest, manifest_path = _setup_mode(config, repo_path, mode)
    snippets_dir = repo_path / "snippets"
    newer_on_canvas: list[str] = []
    errors: list[str] = []
    synced_content_keys: set[str] = set()
    unpublishable_items: list[tuple[str, str]] = []
    ignored_fields: list[tuple[str, str]] = []

    _cs_path = repo_path / "course_settings" / "course_settings.toml"
    _front_page_path: str | None = None
    _settings_dict: dict | None = None
    if _cs_path.exists():
        with _cs_path.open("rb") as _fh:
            _settings_dict = tomllib.load(_fh)
            _front_page_path = _settings_dict.get("front_page")

    # An invalid pinned_resources or group_categories entry is a hard config
    # error; validate them before phase 0 so nothing is applied to Canvas first.
    pinned = load_pinned_resources(repo_path, _settings_dict)
    group_categories = load_group_categories(repo_path, _settings_dict)
    record_canvas_urls = url_comments.load_setting(_settings_dict)
    # Loaded here, not after phase 0, so its "Flags:" line prints with the
    # course header rather than in the middle of the rubric output.
    course_flags = load_course_flags(repo_path, _settings_dict, config)
    # Right under the header so it is seen before the run's own output; the
    # CLI repeats it after the final status line.
    print_relative_due_dates_warning(repo_path)
    if mode == "new_course":
        _print_check_pins_note(pinned, ignore_pinned, verbose)

    # Files moved without `mv` would be created as second Canvas items; stop
    # before anything in Canvas changes (new-course mode has no manifest to
    # compare). Under --noop manifest_path is None, so --new forgets entries in
    # memory only.
    if mode != "new_course" and check_unrecorded_moves(
        repo_path, manifest, manifest_path,
        lambda canvas_type, entry: api.get_orphan_item(course, canvas_type, entry),
        errors, new_paths=new_paths, commands=commands, verbose=verbose,
    ):
        _print_errors_summary(errors)
        return True

    check_only = mode != "real"
    counts = SyncCounts()

    # 0. Course settings (metadata, grading standards, assignment groups, policies, rubrics)
    rubric_ids, changed_sections, deferred_ag_rules, recreated_rubrics = (
        sync_course_settings(
            course, repo_path, manifest, manifest_path, force_uploads,
            verbose=verbose, settings=_settings_dict, errors=errors, api=api,
            check_only=check_only, counts=counts,
        )
    )

    assignment_group_ids = api.get_assignment_group_ids(course)

    due_dates = filter_due_dates_by_flags(load_due_dates(repo_path, _settings_dict), course_flags)
    date_format = load_date_format(repo_path, _settings_dict)

    ctx = SyncContext(
        course=course,
        repo_path=repo_path,
        snippets_dir=snippets_dir,
        manifest=manifest,
        manifest_path=manifest_path,
        course_id=config.course_id,
        force_uploads=force_uploads,
        force_overwrite=force_overwrite,
        verbose=verbose,
        matcher=matcher,
        announcement_items=announcement_item_names(_settings_dict or {}),
        newer_on_canvas=newer_on_canvas,
        errors=errors,
        due_dates=due_dates,
        date_format=date_format,
        flags=course_flags,
        pinned=[] if ignore_pinned else pinned,
        assignment_group_ids=assignment_group_ids,
        rubric_ids=rubric_ids,
        recreated_rubrics=recreated_rubrics,
        synced_keys=synced_content_keys,
        unpublishable_items=unpublishable_items,
        ignored_fields=ignored_fields,
        api=api,
        check_only=check_only,
        counts=counts,
        group_categories=group_categories,
    )

    # 0.2. Group sets/group categories listed in course_settings.toml
    _ensure_group_categories(ctx)

    # 0.5. Syllabus
    sync_syllabus(ctx)

    # 1. Assets
    _phase_assets(ctx)

    def record_urls() -> None:
        if mode == "real" and record_canvas_urls:
            url_comments.record_urls(
                repo_path, manifest, config.base_url, config.course_id,
                url_label, url_label_note, matcher, verbose=verbose,
            )

    # 2. Content
    if _phase_content(ctx):
        record_urls()
        _print_errors_summary(errors)
        if mode == "noop":
            _print_noop_summary(ctx)
        return True

    # 2.2. Rubrics re-created in phase 0 have new canvas ids; assignments whose
    # files were not stale never reached _apply_rubric and still point at the
    # deleted rubric. Runs after content so newly created assignments already
    # have a canvas_id in the manifest.
    _repair_rubric_associations(ctx)

    # 2.5. Quizzes
    _phase_quizzes(ctx)

    # 2.6. Question banks
    _phase_question_banks(ctx)

    # 2.65. Assignment-group drop rules deferred from course-settings sync
    # (the groups now have their assignments, so Canvas accepts the rules).
    if deferred_ag_rules and _settings_dict:
        finish_deferred_ag_rules(
            course, deferred_ag_rules, _settings_dict.get("assignment_groups", []),
            manifest, manifest_path, api=api,
        )

    # 2.7. Front page
    _phase_front_page(ctx, _front_page_path, "front_page" in changed_sections)

    # 3. Modules
    _phase_modules(ctx, force_uploads)

    # 4. Due dates
    _phase_due_dates(ctx, due_dates)

    # 5. Unused course flags (warning only, once per flag)
    check_course_flags_coverage(course_flags, repo_path, matcher)

    # 5.5. Pinned entries that match nothing on disk (warning only)
    check_pinned_resources_coverage(pinned, repo_path)

    # 6. Canvas URL comments in the source files (mtime kept; see url_comments.py)
    record_urls()

    return _finish_run(ctx, mode)


def _entry_resource_key(canvas_type: str, entry: dict[str, Any]) -> ResourceKey | None:
    """Map a manifest entry to the ResourceKey used for in-use detection.

    Pages are keyed by URL slug; everything else by integer Canvas id. Returns
    None for entries with no addressable Canvas object (or missing fields).
    """
    if canvas_type == "page":
        url = entry.get("canvas_url")
        return ResourceKey("page", url) if url else None
    if canvas_type in ("assignment", "discussion", "announcement", "quiz", "file", "module"):
        cid = entry.get("canvas_id")
        if cid is None:
            return None
        # Announcements are discussion topics in Canvas; a syllabus/front-page
        # link to one is a /discussion_topics/:id URL, so key it as "discussion"
        # to match the refs extracted from those bodies.
        key_type = "discussion" if canvas_type == "announcement" else canvas_type
        return ResourceKey(key_type, int(cid))
    return None


def _in_use_resources(course) -> dict[ResourceKey, str]:
    """Resources Canvas is actively using outside of modules, mapped to a reason.

    Covers the course front page and anything linked from the syllabus body.
    Prune must not delete/unpublish these even when their local source file is
    gone. Front page wins over syllabus when a page is both.
    """
    in_use: dict[ResourceKey, str] = {}

    # Syllabus first so the front page reason takes precedence on overlap.
    try:
        syllabus_body = capi.get_syllabus_body(course)
        for ref in extract_canvas_refs(syllabus_body):
            in_use[ref] = "syllabus"
    except Exception:
        pass

    try:
        front_page = course.show_front_page()
        url = getattr(front_page, "url", None) if front_page else None
        if isinstance(url, str) and url:
            in_use[ResourceKey("page", url)] = "front page"
    except Exception:
        pass

    return in_use


def collect_title_items(
    repo_path: Path, config: Config | None = None
) -> list[tuple[str | None, str, str]]:
    """(due_at, title, local_key) for every assignment, discussion and quiz, and
    every announcement with a due_dates entry (listed under its posting date).

    The library side of `list-titles`. ``config`` supplies the [course_flags]
    overrides that decide which due_dates ``only_if`` entries apply. The ignore
    matcher is deliberately not applied.
    """
    repo_format.check_repo_format(repo_path)
    raw_due_dates = load_due_dates(repo_path)
    check_virtual_due_dates(raw_due_dates, repo_path, load_ignore_matcher(repo_path))
    due_dates = filter_due_dates_by_flags(
        raw_due_dates, load_course_flags(repo_path, config=config)
    )
    items: list[tuple[str | None, str, str]] = []
    for local_key, md_path, ctype in iter_gradeable_content(repo_path, matcher=None):
        fm, _ = parse_frontmatter(md_path.read_text())
        title = fm.get("title", md_path.stem)
        override = find_due_date_override(due_dates, title, ctype) or {}
        # A checkpointed discussion is listed under its overall due date, the
        # reply-to-others one.
        block = fm.get(checkpoints_lib.KEY)
        others = block.get(checkpoints_lib.REPLY_TO_OTHERS) if isinstance(block, dict) else None
        due_at = (
            override.get("due_at")
            or override.get(checkpoints_lib.REPLY_TO_OTHERS_DUE)
            or fm.get("due_at")
            or (others.get("due_at") if isinstance(others, dict) else None)
            or None
        )
        items.append((due_at if due_at else None, title, local_key))
    for local_key, md_path, ctype in iter_announcements(repo_path, matcher=None):
        fm, _ = parse_frontmatter(md_path.read_text())
        title = fm.get("title", md_path.stem)
        override = find_due_date_override(due_dates, title, ctype)
        if override is not None:
            when = override.get("delayed_post_at")
            items.append((_date_text(when) if when else None, title, local_key))
    return items


def run_prune(config: Config, repo_path: Path, mode: str) -> bool:
    """Delete or unpublish Canvas items whose local source file no longer exists.

    An entry is orphaned when its local file (repo_path / local_key) is gone — which
    happens on both delete and rename. `mode` is "delete", "unpublish", or "manifest".

    In "manifest" mode, orphaned entries are simply removed from the local manifest
    and Canvas is never contacted — an escape hatch for entries left stranded by a
    manual Canvas cleanup, an unsupported type, or an in-use protection.

    For "delete"/"unpublish", types with no standalone deletable/unpublishable Canvas
    object (and question banks, which have no unpublish concept) are skipped with a
    warning and keep their manifest entry. Returns True if any errors occurred.
    """
    repo_format.check_repo_format(repo_path)
    manifest_path = manifest_lib.manifest_path_for(repo_path, config.config_path)
    manifest = manifest_lib.load(manifest_path)

    # Canvas-only modules are never orphans, so prune never offers to delete
    # the college's module (see unrecorded_moves.find_orphans).
    orphans = find_orphans(manifest, repo_path)
    if not orphans:
        print("No orphaned manifest entries found; nothing to prune.")
        return False

    if mode == "manifest":
        for key, _entry in orphans:
            del manifest[key]
            print(f"  Removed manifest entry: {key}")
        manifest_lib.flush(manifest_path, manifest)
        noun = "entry" if len(orphans) == 1 else "entries"
        print(
            f"\nPrune complete: {len(orphans)} manifest {noun} removed "
            f"(Canvas untouched)."
        )
        return False

    past = "deleted" if mode == "delete" else "unpublished"
    action = capi.delete_content if mode == "delete" else capi.unpublish_content
    supported_types = (
        capi.DELETABLE_TYPES if mode == "delete" else capi.UNPUBLISHABLE_TYPES
    )

    course = capi.get_course(config)
    in_use = _in_use_resources(course)
    # "manifest" mode is exempt on purpose: it never contacts Canvas, and it
    # is the documented escape hatch for stranded entries.
    pinned = load_pinned_resources(repo_path)

    pruned: list[str] = []
    skipped: list[str] = []
    protected: list[str] = []
    errors: list[str] = []

    for key, entry in orphans:
        if find_pinned_match(pinned, key) is not None:
            print(f"  Skipping (pinned via pinned_resources): {key}")
            protected.append(key)
            continue
        canvas_type = entry.get("canvas_type", "")
        resource_key = _entry_resource_key(canvas_type, entry)
        reason = in_use.get(resource_key) if resource_key is not None else None
        if reason is not None:
            print(f"  Skipping (in use as {reason}): {key}")
            protected.append(key)
            continue
        if canvas_type not in supported_types:
            print(f"  Skipping (cannot {mode} type '{canvas_type}'): {key}")
            skipped.append(key)
            continue
        try:
            existed = action(course, canvas_type, entry)
        except Exception as exc:
            msg = f"failed to {mode} {key}: {exc}"
            print(f"  WARNING: {msg}")
            errors.append(msg)
            continue
        if existed:
            print(f"  {past.capitalize()} on Canvas: {key}")
        else:
            print(f"  Does not exist on Canvas: {key}")
        del manifest[key]
        manifest_lib.flush(manifest_path, manifest)
        pruned.append(key)

    print(
        f"\nPrune complete: {len(pruned)} {past}, "
        f"{len(protected)} kept (in use or pinned), "
        f"{len(skipped)} skipped, {len(errors)} errors."
    )
    _print_errors_summary(errors)
    return bool(errors)


def _walk_assets(ctx: SyncContext, dir_path: Path, assets_root: Path) -> None:
    course = ctx.course
    repo_root = ctx.repo_path
    manifest = ctx.manifest
    matcher = ctx.matcher
    entries = sorted(dir_path.iterdir(), key=lambda p: (p.is_dir(), p.name))
    for entry in entries:
        if matcher is not None and matcher.is_ignored(entry, repo_root):
            if ctx.verbose:
                print(f"Ignoring: {entry.relative_to(repo_root).as_posix()}")
            continue
        if entry.is_file():
            local_key = entry.relative_to(repo_root).as_posix()
            if not manifest_lib.needs_sync(manifest, local_key, entry, ctx.force_uploads):
                ctx.counts.skipped += 1
                continue
            if _skip_if_pinned(ctx, local_key):
                continue
            if not ctx.force_overwrite:
                local_mtime = datetime.fromtimestamp(
                    entry.stat().st_mtime, tz=timezone.utc
                )
                if _canvas_is_newer(
                    course, local_key, local_mtime, manifest, ctx.newer_on_canvas,
                    api=ctx.api,
                ):
                    continue
            _count_action(ctx, manifest.get(local_key))
            verb = "Would upload" if ctx.check_only else "Uploading"
            print(f"{verb} asset: {local_key}")
            canvas_entry = ctx.api.upload_asset(course, entry, assets_root)
            manifest_lib.record(
                manifest,
                ctx.manifest_path,
                local_key,
                canvas_entry["canvas_id"],
                "file",
                extra={"canvas_url": canvas_entry["canvas_url"]},
            )
        elif entry.is_dir():
            _walk_assets(ctx, entry, assets_root)


def _validate_annotatable_attachment(
    ctx: SyncContext, frontmatter: dict, local_key: str, extra: dict
) -> None:
    """Check annotatable attachment consistency and add id to extra dict."""
    repo_root = ctx.repo_path
    manifest = ctx.manifest
    errors = ctx.errors
    uses_student_annotation = "student_annotation" in (
        frontmatter.get("submission_types") or []
    )
    if uses_student_annotation and "annotatable_attachment" not in frontmatter:
        msg = (
            f"WARNING: {local_key}: submission_types includes student_annotation "
            f"but annotatable_attachment is not set"
        )
        warn(msg, errors)
    elif "annotatable_attachment" in frontmatter:
        asset_path = frontmatter["annotatable_attachment"]
        if not (repo_root / asset_path).exists():
            msg = (
                f"WARNING: {local_key}: annotatable_attachment '{asset_path}' "
                f"does not exist on disk"
            )
            warn(msg, errors)
        else:
            asset_entry = manifest.get(asset_path)
            if asset_entry is None or asset_entry.get("canvas_type") != "file":
                msg = (
                    f"WARNING: {local_key}: annotatable_attachment '{asset_path}' not found "
                    f"in manifest — sync assets/ first, then re-run"
                )
                warn(msg, errors)
            else:
                extra["annotatable_attachment_id"] = asset_entry["canvas_id"]


def _apply_rubric(
    ctx: SyncContext, entry: dict, frontmatter: dict, local_key: str,
    assignment_id: int | None = None,
) -> bool:
    """Handle rubric association or removal.

    ``assignment_id`` is the Canvas assignment the rubric goes on; it defaults
    to ``entry["canvas_id"]`` (an assignment's own id). Discussions pass their
    underlying assignment's id.

    Returns False when the rubric could not be attached or removed (reported
    via ``ctx.errors``); the caller then leaves the file stale so the next
    update tries again.
    """
    course = ctx.course
    errors = ctx.errors
    rubric_ids = ctx.rubric_ids
    target_id = entry["canvas_id"] if assignment_id is None else assignment_id
    rubric_ref = frontmatter.get("rubric")
    if rubric_ref is not None:
        rubric_canvas_id: int | None = None
        if isinstance(rubric_ref, str):
            resolved = (rubric_ids or {}).get(rubric_ref)
            if resolved is None:
                known = list(rubric_ids.keys()) if rubric_ids else []
                msg = (
                    f"WARNING: {local_key}: rubric '{rubric_ref}' not found on Canvas "
                    f"(known: {known}); skipping rubric association"
                )
                warn(msg, errors)
                return False
            else:
                rubric_canvas_id = resolved
        else:
            rubric_canvas_id = int(rubric_ref)
        if rubric_canvas_id is not None:
            use_for_grading = frontmatter.get("use_for_grading", True)
            try:
                ctx.api.associate_rubric_with_assignment(
                    course, rubric_canvas_id, target_id, use_for_grading
                )
            except Exception as exc:
                msg = f"WARNING: {local_key}: rubric association failed: {exc}"
                warn(msg, errors)
                return False
    elif entry.get("rubric_settings") is not None:
        rubric_settings = entry["rubric_settings"]
        rubric_id = (
            rubric_settings["id"]
            if isinstance(rubric_settings, dict)
            else rubric_settings.id
        )
        try:
            removed = ctx.api.remove_rubric_from_assignment(
                course, target_id, rubric_id
            )
            if removed:
                print(f"  Removed rubric association: {local_key}")
        except Exception as exc:
            msg = f"WARNING: {local_key}: rubric removal failed: {exc}"
            warn(msg, errors)
            return False
    return True


def _leave_stale(manifest, manifest_path, local_key: str) -> None:
    """Drop ``last_synced`` from an entry whose upload was not completed.

    The entry keeps its canvas_id, so the next run updates the same Canvas
    item, but needs_sync() sees it as stale and retries it."""
    entry = manifest.get(local_key)
    if entry is not None and entry.pop("last_synced", None) is not None:
        manifest_lib.flush(manifest_path, manifest)


def _apply_discussion_rubric(
    ctx: SyncContext, entry: dict, frontmatter: dict, local_key: str
) -> bool:
    """Attach or remove a discussion's rubric via its underlying assignment.

    Only a graded discussion has an assignment, so a ``rubric:`` key on an
    ungraded one cannot be honored and is reported instead of dropped.
    Returns False when _apply_rubric does (see there).
    """
    assignment_id = entry.get("assignment_id")
    if assignment_id is None:
        rubric_ref = frontmatter.get("rubric")
        if rubric_ref is not None:
            warn(
                f"WARNING: {local_key}: rubric '{rubric_ref}' not attached: this "
                f"discussion is not graded on Canvas, and only a graded discussion "
                f"can have a rubric. Add points_possible to make it graded",
                ctx.errors,
            )
        return True
    return _apply_rubric(ctx, entry, frontmatter, local_key, assignment_id=assignment_id)


def _upload_page(
    ctx: SyncContext, existing: dict | None, frontmatter: dict, html: str, title: str,
    published: bool, local_key: str, tracking: dict[str, Any] | None = None
) -> None:
    """Upload a page to Canvas."""
    course = ctx.course
    manifest = ctx.manifest
    manifest_path = ctx.manifest_path
    synced_keys = ctx.synced_keys
    canvas_url = existing.get("canvas_url") if existing else None
    entry = ctx.api.create_or_update_page(
        course,
        canvas_url,
        title,
        html,
        published=published,
        editing_roles=frontmatter.get("editing_roles", "teachers"),
    )
    if not ctx.check_only:
        print(f"  Link: {entry['html_url']}")
    extra: dict[str, Any] = {"canvas_url": entry["canvas_url"]}
    extra.update(tracking or {})
    manifest_lib.record(
        manifest,
        manifest_path,
        local_key,
        entry["canvas_id"],
        "page",
        extra=extra,
    )
    if synced_keys is not None:
        synced_keys.add(local_key)


def _group_category_label(ctx: SyncContext, canvas_id: Any) -> str:
    """'"Project Groups" (ID 286609)' when the name is known, else 'ID 286609'."""
    for name, ids in (ctx.group_category_ids or {}).items():
        if canvas_id in ids:
            return f'"{name}" (ID {canvas_id})'
    return f"ID {canvas_id}"


def _group_category_refusal_message(
    ctx: SyncContext, exc: capi.GroupCategoryChangeRefused, local_key: str
) -> str:
    """The error for an update the change safeguard refused, with what to do."""
    what = exc.what
    wanted = _group_category_label(ctx, exc.wanted)
    if what == "discussion":
        where = (
            'edit the discussion in Canvas, and under Options tick "This is a Group '
            'Discussion" and choose the group set there'
        )
    else:
        where = (
            'edit the assignment in Canvas, and under Group Assignment tick "This is '
            'a Group Assignment" and choose the Group Set there'
        )
    if exc.reason == "switch":
        current = _group_category_label(ctx, exc.current)
        return (
            f"ERROR: {local_key}: not uploaded. On Canvas this {what} uses group "
            f"set/group category {current}, but group_category_id in the file asks "
            f"for {wanted}. The tool never moves a {what} from one group set/group "
            f"category to another, because students' existing work belongs to the "
            f"old groups. Either change group_category_id in the file back to the "
            f"current one, or make the switch yourself: {where}, then run update "
            f"again. (Canvas itself may not allow the switch once students have "
            f"work there; in that case make a new {what} instead.)"
        )
    work = "replies" if what == "discussion" else "submissions"
    return (
        f"ERROR: {local_key}: not uploaded. On Canvas this {what} is not a group "
        f"{what} and already has student {work}, but group_category_id in the file "
        f"asks for {wanted}. The tool does not turn a {what} that has student "
        f"{work} into a group {what}, because that work was made outside any group. "
        f"Either remove group_category_id from the file to keep it as it is, or "
        f"make the change yourself: {where}, then run update again."
    )


def _warn_unpublish_refused(
    entry: dict[str, Any], local_key: str, what: str, errors: list[str] | None
) -> bool:
    """Report an item Canvas would not unpublish (``published: false`` while
    students have submitted or posted). The other changes were uploaded and it
    stays published. Returns True when it happened, so the caller leaves the
    manifest entry stale and the error repeats every run until it is resolved.
    """
    if not entry.get("unpublish_refused"):
        return False
    work = "submissions" if what == "assignment" else "replies"
    warn(
        f"ERROR: {local_key}: published is false, but Canvas will not unpublish "
        f"this {what} because it has student {work}. Uploaded the other changes "
        f"and left it published. Set 'published: true', or remove the {work} in "
        f"Canvas and run update again",
        errors,
    )
    return True


def _upload_assignment(
    ctx: SyncContext, existing: dict | None, frontmatter: dict, html: str, title: str,
    published: bool, local_key: str, tracking: dict[str, Any] | None = None
) -> None:
    """Upload an assignment to Canvas."""
    course = ctx.course
    manifest = ctx.manifest
    manifest_path = ctx.manifest_path
    due_dates = ctx.due_dates
    errors = ctx.errors
    assignment_group_ids = ctx.assignment_group_ids
    synced_keys = ctx.synced_keys
    canvas_id = existing["canvas_id"] if existing else None
    extra: dict[str, Any] = {}
    for key in (
        "points_possible",
        "due_at",
        "lock_at",
        "unlock_at",
        "submission_types",
        "allowed_extensions",
        "allowed_attempts",
        "grading_type",
        "omit_from_final_grade",
        # Assignment group (grading category)
        "assignment_group_id",
        # Group assignment
        "group_category_id",
        "grade_group_students_individually",
        # Anonymous grading
        "anonymous_grading",
        # Moderated grading
        "moderated_grading",
        "grader_count",
        "final_grader_id",
        "grader_comments_visible_to_graders",
        "graders_anonymous_to_graders",
        "grader_names_visible_to_final_grader",
        # Peer reviews
        "peer_reviews",
        "automatic_peer_reviews",
        "peer_review_count",
        "peer_reviews_assign_at",
        "anonymous_peer_reviews",
        "intra_group_peer_reviews",
    ):
        if key in frontmatter:
            extra[key] = frontmatter[key]
    override = find_due_date_override(due_dates or [], title, "assignment")
    if override is not None:
        extra.update(
            _resolve_date_overrides(override, canvas_id, local_key, errors)
        )
    _resolve_assignment_group_in(extra, assignment_group_ids, local_key, errors)
    _validate_annotatable_attachment(ctx, frontmatter, local_key, extra)
    if "group_category_id" in extra:
        resolved_gc = _resolve_group_category_id(ctx, extra["group_category_id"], local_key)
        if resolved_gc is None:
            return
        extra["group_category_id"] = resolved_gc
    try:
        entry = ctx.api.create_or_update_assignment(
            course, canvas_id, title, html, published=published, **extra
        )
    except capi.GroupCategoryChangeRefused as exc:
        warn(_group_category_refusal_message(ctx, exc, local_key), errors)
        return
    if entry.get("date_warning"):
        msg = _date_rejection_message(
            local_key, title, extra.get("due_at"), entry.get("html_url")
        )
        warn(msg, errors)
    if not ctx.check_only:
        print(f"  Link: {entry['html_url']}")
    unpublish_refused = _warn_unpublish_refused(entry, local_key, "assignment", errors)
    extra_record: dict[str, Any] = dict(tracking or {})
    # record() rebuilds the entry wholesale, so the resolved-dates cache must
    # be re-supplied here or it is silently dropped. Skipped on date_warning
    # so the dates-only pass retries on the next run.
    if override is not None and not entry.get("date_warning"):
        extra_record["resolved_dates"] = resolve_dates_symbolic(override)
    manifest_lib.record(
        manifest, manifest_path, local_key, entry["canvas_id"], "assignment",
        extra=extra_record or None, mark_synced=not unpublish_refused,
    )
    if not _apply_rubric(ctx, entry, frontmatter, local_key):
        _leave_stale(manifest, manifest_path, local_key)
    if synced_keys is not None:
        synced_keys.add(local_key)


def _checkpoints_enabled(ctx: SyncContext) -> bool | None:
    """The course's Discussion Checkpoints feature state, looked up once per run."""
    if not ctx.checkpoints_looked_up:
        ctx.checkpoints_enabled = ctx.api.discussion_checkpoints_enabled(ctx.course)
        ctx.checkpoints_looked_up = True
    return ctx.checkpoints_enabled


def _rest_value(value: Any) -> Any:
    """A resolved checkpoint date for the REST parent params: a date, "" (clear)
    or OMIT."""
    if value is checkpoints_lib.OMIT:
        return value
    return "" if value is None else value


def _warn_empty_checkpoint_dates(
    dates: checkpoints_lib.ResolvedDates, local_key: str, errors: list[str] | None
) -> None:
    if dates.empty_keys:
        warn(
            f"WARNING: {local_key}: due_dates entry has empty value for "
            f"{', '.join(dates.empty_keys)} — treating as KEEP (use 'KEEP', 'NONE', "
            f"'CREATE_NONE_THEN_KEEP', or a date value to suppress this warning)",
            errors,
        )


def _upload_discussion(
    ctx: SyncContext, existing: dict | None, frontmatter: dict, html: str, title: str,
    published: bool, local_key: str, tracking: dict[str, Any] | None = None,
    checkpoints: checkpoints_lib.Checkpoints | None = None,
) -> None:
    """Upload a discussion to Canvas.

    A checkpointed discussion (``checkpoints`` given) goes up in two steps:
    the REST create/update (body, settings, assignment group, group set/group
    category), then the GraphQL mutation that sets the checkpoints. REST
    never sends parent points or dates to a topic that is already
    checkpointed (capi strips them), and a topic whose file dropped its
    checkpoints has them turned off before the REST update.
    """
    course = ctx.course
    manifest = ctx.manifest
    manifest_path = ctx.manifest_path
    due_dates = ctx.due_dates
    errors = ctx.errors
    assignment_group_ids = ctx.assignment_group_ids
    synced_keys = ctx.synced_keys
    canvas_id = existing["canvas_id"] if existing else None
    if checkpoints is not None and _checkpoints_enabled(ctx) is False:
        warn(checkpoints_lib.feature_off_message(local_key), errors)
        return
    extra = {}
    if "require_initial_post" in frontmatter:
        extra["require_initial_post"] = frontmatter["require_initial_post"]
    grading_keys = (
        "points_possible",
        "due_at",
        "lock_at",
        "unlock_at",
        "omit_from_final_grade",
        # Assignment group (grading category)
        "assignment_group_id",
    )
    grading_params = {k: frontmatter[k] for k in grading_keys if k in frontmatter}
    override = find_due_date_override(due_dates or [], title, "discussion")
    if checkpoints is not None:
        # Parent params for a new or still-plain topic: graded, worth the sum,
        # due on the reply-to-others date. The GraphQL step then converts it
        # and clears the parent due date. (Validation already rejected a
        # top-level points_possible/due_at and a due_at in the entry.)
        rest_dates = checkpoints_lib.resolve_dates(frontmatter, checkpoints, override, creating=True)
        grading_params["points_possible"] = checkpoints.total_points
        for key, value in (
            ("due_at", rest_dates.reply_to_others_due_at),
            ("unlock_at", rest_dates.unlock_at),
            ("lock_at", rest_dates.lock_at),
        ):
            value = _rest_value(value)
            if value is checkpoints_lib.OMIT:
                grading_params.pop(key, None)
            else:
                grading_params[key] = value
    elif override is not None:
        grading_params.update(
            _resolve_date_overrides(override, canvas_id, local_key, errors)
        )
    _resolve_assignment_group_in(grading_params, assignment_group_ids, local_key, errors)
    if grading_params:
        extra["assignment"] = grading_params
    if "group_category_id" in frontmatter:
        resolved_gc = _resolve_group_category_id(ctx, frontmatter["group_category_id"], local_key)
        if resolved_gc is None:
            return
        extra["group_category_id"] = resolved_gc
    try:
        entry = ctx.api.create_or_update_discussion(
            course, canvas_id, title, html, published=published,
            checkpoints_wanted=checkpoints is not None, **extra
        )
    except capi.GroupCategoryChangeRefused as exc:
        warn(_group_category_refusal_message(ctx, exc, local_key), errors)
        return
    except capi.CheckpointChangeRefused as exc:
        warn(f"ERROR: {local_key}: {exc}; the discussion was left unchanged in Canvas", errors)
        return
    if entry.get("checkpoints_removed") and not ctx.check_only:
        print("  Turned off checkpoints")
    if entry.get("date_warning"):
        msg = _date_rejection_message(
            local_key, title, grading_params.get("due_at"), entry.get("html_url")
        )
        warn(msg, errors)
    if not ctx.check_only:
        print(f"  Link: {entry['html_url']}")
    unpublish_refused = _warn_unpublish_refused(entry, local_key, "discussion", errors)
    extra_record: dict[str, Any] = dict(tracking or {})
    checkpoints_failed = False
    if checkpoints is not None:
        creating = not entry.get("was_checkpointed", False)
        dates = checkpoints_lib.resolve_dates(frontmatter, checkpoints, override, creating=creating)
        _warn_empty_checkpoint_dates(dates, local_key, errors)
        checkpoints_failed = not _send_checkpoints(
            ctx, entry["canvas_id"], checkpoints, dates, local_key, converted=creating
        )
    if override is not None and not entry.get("date_warning") and not checkpoints_failed:
        keys = checkpoints_lib.SYMBOLIC_KEYS if checkpoints is not None else _DATE_KEYS
        extra_record["resolved_dates"] = resolve_dates_symbolic(override, keys)
    manifest_lib.record(
        manifest, manifest_path, local_key, entry["canvas_id"], "discussion",
        extra=extra_record or None,
        mark_synced=not unpublish_refused and not checkpoints_failed,
    )
    if not _apply_discussion_rubric(ctx, entry, frontmatter, local_key):
        _leave_stale(manifest, manifest_path, local_key)
    if synced_keys is not None:
        synced_keys.add(local_key)


def _send_checkpoints(
    ctx: SyncContext, topic_id: int, checkpoints: checkpoints_lib.Checkpoints,
    dates: checkpoints_lib.ResolvedDates, local_key: str, converted: bool,
) -> bool:
    """Set the topic's checkpoints with GraphQL. Returns False (after reporting)
    when Canvas refused; the topic then keeps whatever REST left it as."""
    plain_note = (
        " The discussion is currently a plain graded discussion in Canvas; the next "
        "update will try again." if converted else ""
    )
    try:
        ctx.api.set_discussion_checkpoints(
            ctx.course, topic_id, checkpoints_lib.graphql_checkpoints(checkpoints, dates)
        )
    except capi.CheckpointsDisabled:
        ctx.checkpoints_enabled = False
        ctx.checkpoints_looked_up = True
        warn(checkpoints_lib.feature_off_message(local_key) + plain_note, ctx.errors)
        return False
    except capi.CheckpointChangeRefused as exc:
        warn(f"ERROR: {local_key}: {exc}.{plain_note}", ctx.errors)
        return False
    except Exception as exc:  # noqa: BLE001 - report and carry on with other files
        warn(f"ERROR: {local_key}: setting checkpoints failed: {exc}.{plain_note}", ctx.errors)
        return False
    return True


# Announcement frontmatter keys handled outside the Canvas-settings pass-through:
# title/published drive the create call, canvas_type is the directory override.
# Anything not here and not in capi.ANNOUNCEMENT_SETTABLE_FIELDS is dropped with
# a warning (see _upload_announcement).
_ANNOUNCEMENT_HANDLED_KEYS = frozenset({"title", "published", "canvas_type"})


def _upload_announcement(
    ctx: SyncContext, existing: dict | None, frontmatter: dict, html: str, title: str,
    published: bool, local_key: str, tracking: dict[str, Any] | None = None
) -> None:
    """Upload (post) an announcement to Canvas.

    An announcement is a discussion topic created with ``is_announcement=True``.
    Canvas has **no** unpublished/draft state for announcements — creating one
    posts it — so this is only ever reached for ``published: true`` files
    (unpublished ones are skipped upstream in ``_sync_content_file``). ``published``
    is therefore not sent to Canvas: posting is implicit. Announcements cannot be
    graded, so (unlike discussions) there are no due-date or assignment-group
    parameters; any supported discussion-topic settings present in the frontmatter
    (``capi.ANNOUNCEMENT_SETTABLE_FIELDS`` — e.g. ``delayed_post_at``, ``locked``,
    ``discussion_type``) are forwarded as-is. A ``delayed_post_at`` in the future
    schedules the post rather than publishing immediately.
    """
    course = ctx.course
    manifest = ctx.manifest
    manifest_path = ctx.manifest_path
    synced_keys = ctx.synced_keys
    canvas_id = existing["canvas_id"] if existing else None
    extra = {
        k: frontmatter[k]
        for k in capi.ANNOUNCEMENT_SETTABLE_FIELDS
        if k in frontmatter
    }
    override = find_due_date_override(ctx.due_dates or [], title, relative_dates.ANNOUNCEMENT)
    if override is not None:  # validated by _announcement_blocked
        extra.update(_announcement_date_fields(override, canvas_id, local_key, ctx.errors))
    if canvas_id is not None and "delayed_post_at" in extra:
        state = ctx.api.get_announcement_state(course, canvas_id)
        if state is not None and _is_posted(state["delayed_post_at"]):
            _hold_posted_date(
                extra, state["delayed_post_at"], (existing or {}).get("resolved_dates"),
                override is not None, local_key,
            )
        elif state is not None:
            _note_posts_now(extra, local_key, ctx.check_only)
    # Warn (now and in the end-of-run summary) about any frontmatter field that
    # is neither handled here nor a supported Canvas announcement setting, so a
    # typo or an unsupported field is never dropped silently.
    for key in frontmatter:
        if key in _ANNOUNCEMENT_HANDLED_KEYS or key in capi.ANNOUNCEMENT_SETTABLE_FIELDS:
            continue
        print(
            f"  WARNING: {local_key}: ignoring frontmatter field '{key}' — "
            "not a supported announcement setting, so it was not sent to Canvas"
        )
        ctx.ignored_fields.append((local_key, key))
    entry = ctx.api.create_or_update_announcement(
        course, canvas_id, title, html, **extra
    )
    if not ctx.check_only:
        print(f"  Link: {entry['html_url']}")
    extra_record: dict[str, Any] = dict(tracking or {})
    if override is not None:
        extra_record["resolved_dates"] = _resolved_announcement_dates(override)
    manifest_lib.record(
        manifest, manifest_path, local_key, entry["canvas_id"], "announcement",
        extra=extra_record or None,
    )
    if synced_keys is not None:
        synced_keys.add(local_key)


def _announcement_blocked(ctx: SyncContext, title: str, local_key: str) -> bool:
    """Why a published announcement must not be uploaded; True after saying so.

    Announcements cannot be un-posted, so one that is not on Canvas yet is not
    created when its scheduled time has passed, or when a relative table
    schedules it but due_dates has no entry.
    """
    override = find_due_date_override(ctx.due_dates or [], title, relative_dates.ANNOUNCEMENT)
    if override is not None:
        problems = _announcement_entry_problems(override)
        if problems:
            for problem in problems:
                warn(f"ERROR: {local_key}: {problem}", ctx.errors)
            print(f"  Skipping upload due to errors: {local_key}")
            return True
    elif title not in ctx.announcement_items:
        return False

    existing = ctx.manifest.get(local_key)
    canvas_id = existing.get("canvas_id") if existing else None
    if canvas_id is not None and ctx.api.get_announcement_state(ctx.course, canvas_id) is not None:
        return False
    if override is None:
        warn(
            f"ERROR: {local_key}: [relative_due_dates] schedules this announcement, but "
            f"due_dates has no announcement entry for {title!r}. Not posted; run "
            f"generate-due-dates",
            ctx.errors,
        )
        return True
    if _aware_datetime(override["delayed_post_at"]) <= datetime.now(timezone.utc):
        print(
            f"  WARNING: {local_key}: its posting time "
            f"({_date_text(override['delayed_post_at'])}) has passed, so it is not posted. "
            f"To post it, give its due_dates entry a future date"
        )
        return True
    return False


def _unposted_announcement_note(md_file: Path, canvas_type: str) -> str:
    """Suffix for the "Processing:" line of an announcement that will be skipped.

    Announcements with a literal ``published: false`` (or no ``published`` key)
    are never sent to Canvas (see _sync_content_file). Peeks at the frontmatter
    quietly; anything unparseable or using ``published_if`` gets no note, since
    the normal path reports those problems itself.
    """
    if canvas_type != "announcement":
        return ""
    try:
        frontmatter, _ = parse_frontmatter(md_file.read_text())
    except yaml.YAMLError:
        return ""
    if "published_if" in frontmatter or frontmatter.get("published", False):
        return ""
    return " (skipped because published: false)"


def _sync_content_file(ctx: SyncContext, md_file: Path) -> None:
    course = ctx.course
    repo_root = ctx.repo_path
    snippets_dir = ctx.snippets_dir
    manifest = ctx.manifest
    manifest_path = ctx.manifest_path
    course_id = ctx.course_id
    force_uploads = ctx.force_uploads
    force_overwrite = ctx.force_overwrite
    newer_on_canvas = ctx.newer_on_canvas
    errors = ctx.errors
    verbose = ctx.verbose
    local_key = md_file.relative_to(repo_root).as_posix()

    if not manifest_lib.needs_sync(
        manifest, local_key, md_file, force_uploads,
        extra_mtime_paths=lambda: _file_referenced_snippets(md_file, snippets_dir),
        current_flags=ctx.flags, verbose=verbose, extra_stale=_dates_stale(ctx),
    ):
        ctx.counts.skipped += 1
        if verbose:
            print(f"Skipping (up-to-date): {local_key}")
        return

    if _skip_if_pinned(ctx, local_key):
        return

    if not force_overwrite:
        local_mtime = _effective_mtime([md_file], snippets_dir)
        if _canvas_is_newer(
            course, local_key, local_mtime, manifest, newer_on_canvas, api=ctx.api
        ):
            return

    canvas_type = infer_canvas_type(local_key)
    print(f"Processing: {local_key}{_unposted_announcement_note(md_file, canvas_type)}")

    parsed = _parse_frontmatter_or_warn(md_file, local_key, errors)
    if parsed is None:
        return
    frontmatter, body = parsed
    error_count_before_frontmatter_snippets = len(errors) if errors is not None else 0
    frontmatter, body = expand_frontmatter_snippets(frontmatter, body, md_file, snippets_dir, errors)
    if errors is not None and len(errors) > error_count_before_frontmatter_snippets:
        print(f"  Skipping upload due to errors: {local_key}")
        return

    checkpoints = check_checkpoints(
        ctx.due_dates, frontmatter, canvas_type, frontmatter.get("title", md_file.stem),
        local_key, errors,
    )
    if checkpoints is CHECKPOINTS_INVALID:
        print(f"  Skipping upload due to errors: {local_key}")
        return

    # Canvas has no unpublished/draft state for announcements — an announcement
    # is posted the moment it is created and can never be un-posted via the
    # API, so `published_if` (which implies flipping publish state on a later
    # sync) is disallowed there; use a literal `published:` instead.
    published = resolve_published_if(
        frontmatter, ctx.flags, local_key, errors,
        forbid=(canvas_type == "announcement"),
        forbid_reason="announcements (Canvas cannot un-post one once created)",
    )
    if published is None:
        print(f"  Skipping upload due to errors: {local_key}")
        return

    body = apply_conditionals(body, ctx.flags, local_key, errors)
    if body is None:
        print(f"  Skipping upload due to errors: {local_key}")
        return
    error_count_before_snippets = len(errors) if errors is not None else 0
    body = preprocess_snippets(
        body, md_file, snippets_dir, errors, flags=ctx.flags, course_id=ctx.course_id
    )
    if errors is not None and len(errors) > error_count_before_snippets:
        print(f"  Skipping upload due to errors: {local_key}")
        return
    expanded = _expand_dates(
        ctx, body, local_key, date_placeholders.own_entry(canvas_type, frontmatter.get("title", md_file.stem))
    )
    if expanded is None:
        print(f"  Skipping upload due to errors: {local_key}")
        return
    body, dates_used = expanded
    html = markdown_to_html(body)
    if date_placeholders.check_leftovers_html(html, local_key, errors):
        print(f"  Skipping upload due to errors: {local_key}")
        return

    if re.search(r"<h1[\s>]", html, re.IGNORECASE):
        msg = (
            f"ERROR: {local_key}: contains <h1> heading — "
            f"Canvas silently converts H1 to a styled paragraph; "
            f"use H2 or deeper instead"
        )
        warn(msg, errors)
        return

    # Canvas has no unpublished/draft state for announcements — an announcement
    # is posted the moment it is created. So an announcement marked
    # `published: false` is intentionally NOT sent to Canvas: it stays staged in
    # the repo until you set `published: true` (then it posts). Skip it here,
    # before link rewriting could stub-create content it merely references.
    if canvas_type == "announcement" and not published:
        if verbose:
            if manifest.get(local_key) is not None:
                print(
                    f"  WARNING: {local_key}: published is false, but this announcement "
                    "is already posted on Canvas from an earlier run. Canvas cannot "
                    "un-post an announcement, so it is left as-is — delete it manually "
                    "in Canvas if you want it removed."
                )
            else:
                print(
                    f"  Skipping (unpublished announcement, not sent to Canvas): {local_key}\n"
                    "    Canvas has no draft state for announcements; set 'published: true' "
                    "to post it (optionally with a 'delayed_post_at' date to schedule it)."
                )
        return

    if canvas_type == "announcement" and _announcement_blocked(
        ctx, frontmatter.get("title", md_file.stem), local_key
    ):
        return

    stub_creator = _make_stub_creator(
        course, manifest, manifest_path, "referenced but not yet synced",
        repo_root=repo_root, api=ctx.api,
    )

    error_count_before = len(errors) if errors is not None else 0
    deferred: list[str] = []
    html = rewrite_links(
        html, md_file, repo_root, manifest, course_id, stub_creator, errors,
        deferred=deferred, matcher=ctx.matcher,
    )
    if errors is not None and len(errors) > error_count_before:
        print(f"  Skipping upload due to errors: {local_key}")
        return

    existing = manifest.get(local_key)
    title = frontmatter.get("title", md_file.stem)
    tracking = _tracking(_flags_used_for([md_file], snippets_dir, ctx.flags), dates_used)

    _count_action(ctx, existing)
    verb = "Would upload" if ctx.check_only else "Uploading"
    print(f"  {verb}: {local_key}")
    if canvas_type == "page":
        _upload_page(ctx, existing, frontmatter, html, title, published, local_key, tracking)
    elif canvas_type == "assignment":
        _upload_assignment(ctx, existing, frontmatter, html, title, published, local_key, tracking)
    elif canvas_type == "discussion":
        _upload_discussion(
            ctx, existing, frontmatter, html, title, published, local_key, tracking,
            checkpoints=checkpoints,
        )
    elif canvas_type == "announcement":
        _upload_announcement(ctx, existing, frontmatter, html, title, published, local_key, tracking)
    _leave_stale_for_deferred_links(manifest, manifest_path, local_key, deferred)


# Defined in manifest.py (see there); kept here under their original names.
EXTERNAL_MODULE_PREFIX = manifest_lib.EXTERNAL_MODULE_PREFIX
EXTERNAL_MODULE_TYPE = manifest_lib.EXTERNAL_MODULE_TYPE


def external_module_key(name: str) -> str:
    """Manifest key caching the Canvas id of an unmanaged module."""
    return f"{EXTERNAL_MODULE_PREFIX}{name}"


def _load_module_order(repo_path: Path) -> list[tuple[str, bool]]:
    """Return the module_order.toml entries as (value, is_local_file) pairs.

    Position is the 1-based index in the returned list. An entry ending in
    ``.md`` names a file in ``modules/``; anything else is the name of a module
    that lives only on Canvas (see EXTERNAL_MODULE_PREFIX). An empty or
    non-string entry is a whole-run config error: raises ValueError, which the
    CLI reports via die().
    """
    order_path = repo_path / "course_settings" / "module_order.toml"
    if not order_path.exists():
        return []
    with order_path.open("rb") as fh:
        data = tomllib.load(fh)
    entries: list[tuple[str, bool]] = []
    for raw in data.get("order", []):
        if not isinstance(raw, str):
            raise ValueError(
                f"module_order.toml: order entry {raw!r} is not a string — "
                "each entry must be a module filename ending in .md or the "
                "name of a module that exists only on Canvas"
            )
        value = raw.strip()
        if not value:
            raise ValueError(
                "module_order.toml: order contains an empty entry — name the "
                "module instead (a module filename ending in .md, or the "
                "Canvas name of a module that exists only on Canvas)"
            )
        entries.append((value, value.endswith(".md")))
    return entries


def _local_module_positions(entries: list[tuple[str, bool]]) -> dict[str, int]:
    """filename→1-based position, for the local-file entries only."""
    return {
        value: i
        for i, (value, is_local) in enumerate(entries, start=1)
        if is_local
    }


def _resolve_external_module_id(
    course,
    name: str,
    manifest: dict,
    manifest_path: Path | None,
    name_index: dict[str, list[int]] | None,
    api=capi,
) -> tuple[int | None, dict[str, list[int]] | None, str | None]:
    """Canvas id of the module named ``name``, looked up by name and cached.

    ``name_index`` is the (lazily fetched) casefolded-name→ids map for the
    course, passed in and returned so one reorder pass costs at most one
    get_modules() call. Returns (canvas_id, name_index, error_message); on
    failure canvas_id is None and error_message says why.
    """
    key = external_module_key(name)
    if name_index is None:
        name_index = api.get_module_ids_by_name(course)
    ids = name_index.get(name.strip().casefold(), [])
    if not ids:
        return (
            None,
            name_index,
            f"module_order.toml lists '{name}' but no module with that name "
            "was found on Canvas (and it is not a module file — filenames "
            "must end in .md)",
        )
    if len(ids) > 1:
        return (
            None,
            name_index,
            f"module_order.toml lists '{name}' but {len(ids)} modules on "
            "Canvas have that name — rename one of them, or give the module "
            "a local file in modules/",
        )
    manifest_lib.record(manifest, manifest_path, key, ids[0], EXTERNAL_MODULE_TYPE)
    return ids[0], name_index, None


def _reorder_modules(
    course,
    entries: list[tuple[str, bool]],
    repo_path: Path,
    manifest: dict,
    errors: list[str] | None,
    api=capi,
    manifest_path: Path | None = None,
    check_only: bool = False,
) -> bool:
    """Set module positions on Canvas without re-syncing content.

    Entries naming a local file resolve through the manifest as usual; entries
    naming a Canvas-only module resolve by name (cached in the manifest under
    EXTERNAL_MODULE_PREFIX, so the name lookup is skipped on later runs).

    Returns True when every entry was positioned. False (each problem is
    reported) tells the caller to leave module_order.toml stale, so the next
    update tries again.
    """
    all_positioned = True
    verb = "Would reorder" if check_only else "Reordering"
    modules_dir = repo_path / "modules"
    name_index: dict[str, list[int]] | None = None
    for position, (value, is_local) in enumerate(entries, start=1):
        if is_local:
            local_key = f"modules/{value}"
            local_path = modules_dir / value
            if not local_path.exists():
                msg = f"module_order.toml lists '{value}' but it was not found locally"
                all_positioned = False
                print(f"  WARNING: {msg}")
                if errors is not None:
                    errors.append(msg)
                continue
            entry = manifest.get(local_key)
            if (
                entry is None
                or "canvas_id" not in entry
                or entry.get("canvas_type") != "module"
            ):
                msg = f"module_order.toml lists '{value}' but it has not been synced to Canvas yet"
                all_positioned = False
                print(f"  WARNING: {msg}")
                if errors is not None:
                    errors.append(msg)
                continue
            print(f"{verb} module: {local_key} → position {position}")
            try:
                api.reposition_module(course, entry["canvas_id"], position)
            except Exception as exc:
                msg = f"failed to reposition module {local_key}: {exc}"
                all_positioned = False
                print(f"  WARNING: {msg}")
                if errors is not None:
                    errors.append(msg)
            continue

        # Canvas-only module: try the cached id first, and fall back to a name
        # lookup if the reposition fails (the module was deleted or its id
        # changed since the id was cached).
        cached = manifest.get(external_module_key(value)) or {}
        canvas_id = cached.get("canvas_id")
        error: str | None = None
        if canvas_id is not None:
            print(f"{verb} Canvas-only module: '{value}' → position {position}")
            try:
                api.reposition_module(course, canvas_id, position)
                continue
            except Exception:
                print(
                    f"  cached Canvas id {canvas_id} for '{value}' no longer "
                    "works — looking the module up by name again"
                )
                canvas_id = None
        canvas_id, name_index, error = _resolve_external_module_id(
            course, value, manifest, manifest_path, name_index, api=api
        )
        if canvas_id is None:
            all_positioned = False
            print(f"  WARNING: {error}")
            if errors is not None:
                errors.append(error or f"could not resolve module '{value}'")
            continue
        print(f"{verb} Canvas-only module: '{value}' → position {position}")
        try:
            api.reposition_module(course, canvas_id, position)
        except Exception as exc:
            msg = f"failed to reposition Canvas module '{value}': {exc}"
            all_positioned = False
            print(f"  WARNING: {msg}")
            if errors is not None:
                errors.append(msg)
    return all_positioned


def _sync_module(
    ctx: SyncContext,
    md_file: Path,
    position: int | None = None,
    force_this: bool = False,
) -> bool:
    # `force_this` (not ctx.force_uploads) drives the staleness check: run_sync
    # additionally forces a re-sync when a module references content synced this
    # run, so it varies per call.
    course = ctx.course
    repo_root = ctx.repo_path
    manifest = ctx.manifest
    manifest_path = ctx.manifest_path
    snippets_dir = ctx.snippets_dir
    force_overwrite = ctx.force_overwrite
    newer_on_canvas = ctx.newer_on_canvas
    verbose = ctx.verbose
    unpublishable_items = ctx.unpublishable_items
    errors = ctx.errors
    local_key = md_file.relative_to(repo_root).as_posix()

    if not manifest_lib.needs_sync(
        manifest, local_key, md_file, force_this,
        extra_mtime_paths=lambda: _file_referenced_snippets(md_file, snippets_dir),
        current_flags=ctx.flags, verbose=verbose, extra_stale=_dates_stale(ctx),
    ):
        ctx.counts.skipped += 1
        if verbose:
            print(f"Skipping (up-to-date): {local_key}")
        return False

    if _skip_if_pinned(ctx, local_key):
        return False

    if not force_overwrite:
        local_mtime = _effective_mtime([md_file], snippets_dir)
        if _canvas_is_newer(
            course, local_key, local_mtime, manifest, newer_on_canvas, api=ctx.api
        ):
            return False

    _count_action(ctx, manifest.get(local_key))
    verb = "Would sync" if ctx.check_only else "Syncing"
    print(f"{verb} module: {local_key}")

    parsed = _parse_frontmatter_or_warn(md_file, local_key, errors)
    if parsed is None:
        return False
    frontmatter, body = parsed
    frontmatter, body = expand_frontmatter_snippets(frontmatter, body, md_file, snippets_dir, errors)
    body = apply_conditionals(body, ctx.flags, local_key, errors)
    if body is None:
        print(f"  Skipping upload due to errors: {local_key}")
        return False
    body = preprocess_snippets(
        body, md_file, snippets_dir, flags=ctx.flags, course_id=ctx.course_id
    )
    # Item titles reach Canvas as plain text, so the dates are not escaped.
    expanded = _expand_dates(ctx, body, local_key, escape=False)
    if expanded is None:
        print(f"  Skipping upload due to errors: {local_key}")
        return False
    body, dates_used = expanded
    outside_items: list[str] = []
    items = parse_module_body(body, md_file, repo_root, outside=outside_items)
    for msg in outside_items:
        print(f"  WARNING: {msg}")
    for item in items:
        if item.get("type") == "content" and item.get("published") is None:
            item["published"] = _content_default_published(
                repo_root, item["local_path"], snippets_dir, ctx.flags
            )

    existing = manifest.get(local_key)
    if existing is not None and existing.get("canvas_type") != "module":
        # Older versions stub-created a *page* for links to modules/*.md, which
        # left a page entry under a module's key. Its id is not a module id.
        print(
            f"  WARNING: manifest recorded {local_key} as a Canvas "
            f"{existing.get('canvas_type')} (id {existing.get('canvas_id')}); "
            "creating a module instead. Delete that stray item in Canvas."
        )
        existing = None
    title = frontmatter.get("title", md_file.stem)

    if existing is None:
        # Creating a second module with the same name leaves the course with two
        # copies; which one this file should own is the user's decision.
        same_name = ctx.api.find_module_ids_named(course, title)
        if same_name:
            msg = (
                f"module {local_key} not synced: "
                + _module_name_taken_reason(local_key, title, same_name)
            )
            print(f"  ERROR: {msg}")
            errors.append(msg)
            return False

    module_kwargs: dict[str, Any] = {}
    for key in ("published", "unlock_at", "require_sequential_progress"):
        if key in frontmatter:
            module_kwargs[key] = frontmatter[key]
    if position is not None:
        module_kwargs["position"] = position

    try:
        module = ctx.api.create_or_update_module(
            course, existing["canvas_id"] if existing else None, title, **module_kwargs
        )
    except capi.ModuleNameTaken as exc:
        # The module the manifest links was deleted on Canvas, and re-creating
        # it would duplicate another module that has its name.
        msg = (
            f"module {local_key} not synced: Canvas module "
            f"{existing['canvas_id'] if existing else '?'} (the one the manifest "
            "links to this file) no longer exists, and "
            + _module_name_taken_reason(local_key, title, exc.ids)
        )
        print(f"  ERROR: {msg}")
        errors.append(msg)
        return False
    if existing is None or existing.get("canvas_id") != module.id:
        # A new Canvas module: record its id now, unstamped. If adding an item
        # below fails, the next run updates this module; without the entry the
        # same-name guard above would refuse it.
        manifest_lib.record(manifest, manifest_path, local_key, module.id, "module", mark_synced=False)
    ctx.api.clear_module_items(module)

    # An item left out because it points outside the repo counts like an item
    # Canvas refused: the module is reported and retried.
    had_warnings = bool(outside_items)
    canvas_item_ids: dict[str, int] = {}
    for item in items:
        item_id, unpub_warn = ctx.api.add_module_item(module, item, manifest)
        if unpub_warn is not None and unpublishable_items is not None:
            unpublishable_items.append((title, unpub_warn))
        if item["type"] == "content":
            if item_id is not None:
                canvas_item_ids[item["local_path"]] = item_id
            else:
                had_warnings = True

    extra: dict[str, Any] = {"canvas_item_ids": canvas_item_ids}
    extra.update(_tracking(_flags_used_for([md_file], snippets_dir, ctx.flags), dates_used))
    # On item failures, still record the module's canvas_id (so the next run
    # updates this module rather than creating a duplicate) but leave the
    # entry unstamped so it is retried.
    manifest_lib.record(
        manifest,
        manifest_path,
        local_key,
        module.id,
        "module",
        extra=extra,
        mark_synced=not had_warnings,
    )
    if had_warnings:
        print(f"  Module will be retried on the next update: {local_key}")
    return had_warnings


def _quiz_files(quiz_md: Path, questions_dir: Path) -> list[Path]:
    """The quiz file and every question file in its questions/ folder (all of
    them, not only the ones the quiz lists): a quiz syncs as one unit."""
    files: list[Path] = [quiz_md]
    if questions_dir.exists():
        files.extend(questions_dir.glob("*.md"))
    return files


def _quiz_needs_sync(
    quiz_md: Path,
    questions_dir: Path,
    local_key: str,
    manifest: manifest_lib.ManifestDict,
    force_uploads: bool,
    snippets_dir: Path,
    current_flags: dict[str, bool] | None = None,
    verbose: bool = False,
    extra_stale: Callable[[dict[str, Any]], str | None] | None = None,
) -> bool:
    """Return True if the quiz .md, any question file, or any snippet they
    reference is newer than last_synced, or if any course flag recorded in
    the quiz entry's flags_used table changed (the quiz and its questions
    sync as one unit, so flags_used covers all of them), or if
    ``extra_stale`` gives a reason (the dates_used records, which also cover
    the description and every question file)."""
    if force_uploads:
        return True
    entry = manifest.get(local_key)
    if entry is None or "last_synced" not in entry:
        return True
    last_synced = datetime.fromisoformat(entry["last_synced"])
    all_files = _quiz_files(quiz_md, questions_dir)
    for f in all_files:
        mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)
        if mtime > last_synced:
            return True
    for f in all_files:
        for snippet_path in _file_referenced_snippets(f, snippets_dir):
            snippet_mtime = datetime.fromtimestamp(snippet_path.stat().st_mtime, tz=timezone.utc)
            if snippet_mtime > last_synced:
                return True
    if current_flags is not None:
        change = manifest_lib.flag_change(entry, current_flags)
        if change is not None:
            if verbose:
                manifest_lib.print_flag_change_reason(change)
            return True
    if extra_stale is not None:
        reason = extra_stale(entry)
        if reason is not None:
            if verbose:
                print(f"  re-syncing: {reason}")
            return True
    return False


def _sync_quiz(ctx: SyncContext, quiz_folder: Path, quiz_md: Path) -> None:
    course = ctx.course
    repo_root = ctx.repo_path
    manifest = ctx.manifest
    manifest_path = ctx.manifest_path
    config_course_id = ctx.course_id
    force_uploads = ctx.force_uploads
    force_overwrite = ctx.force_overwrite
    newer_on_canvas = ctx.newer_on_canvas
    errors = ctx.errors
    synced_keys = ctx.synced_keys
    verbose = ctx.verbose
    due_dates = ctx.due_dates
    assignment_group_ids = ctx.assignment_group_ids
    snippets_dir = ctx.snippets_dir
    local_key = quiz_md.relative_to(repo_root).as_posix()
    questions_dir = quiz_folder / "questions"

    if not _quiz_needs_sync(
        quiz_md, questions_dir, local_key, manifest, force_uploads, snippets_dir,
        current_flags=ctx.flags, verbose=verbose, extra_stale=_dates_stale(ctx),
    ):
        ctx.counts.skipped += 1
        if verbose:
            print(f"Skipping (up-to-date): {local_key}")
        return

    if _skip_if_pinned(ctx, local_key):
        return

    if not force_overwrite:
        all_files = _quiz_files(quiz_md, questions_dir)
        local_max_mtime = _effective_mtime(all_files, snippets_dir)
        if _canvas_is_newer(
            course, local_key, local_max_mtime, manifest, newer_on_canvas,
            api=ctx.api,
        ):
            return

    print(f"Processing quiz: {local_key}")

    error_count_before_parse = len(errors) if errors is not None else 0
    dates_used: list[dict[str, str]] = []
    try:
        frontmatter, desc_html, question_paths = parse_quiz_file(
            quiz_md, snippets_dir, flags=ctx.flags, source_desc=local_key, errors=errors,
            course_id=ctx.course_id, dates=ctx.date_context, dates_used=dates_used,
        )
    except yaml.YAMLError as exc:
        _warn_malformed_frontmatter(local_key, exc, errors)
        print(f"  Skipping upload due to errors: {local_key}")
        return
    if errors is not None and len(errors) > error_count_before_parse:
        print(f"  Skipping upload due to errors: {local_key}")
        return
    title = frontmatter.get("title", quiz_folder.name)
    if check_checkpoints(
        ctx.due_dates, frontmatter, "quiz", title, local_key, errors
    ) is CHECKPOINTS_INVALID:
        print(f"  Skipping upload due to errors: {local_key}")
        return
    question_dates = ctx.date_context.for_file(title, "quiz")
    published = resolve_published_if(frontmatter, ctx.flags, local_key, errors)
    if published is None:
        print(f"  Skipping upload due to errors: {local_key}")
        return

    quiz_kwargs: dict[str, Any] = {}
    for key in (
        "quiz_type",
        "time_limit",
        "allowed_attempts",
        "shuffle_answers",
        "show_correct_answers",
        "points_possible",
        "due_at",
        "lock_at",
        "unlock_at",
        # Lives on the quiz's underlying assignment; see capi._do_quiz
        "omit_from_final_grade",
        # Assignment group (grading category)
        "assignment_group_id",
    ):
        if key in frontmatter:
            quiz_kwargs[key] = frontmatter[key]
    _resolve_assignment_group_in(quiz_kwargs, assignment_group_ids, local_key, errors)
    _stub_creator = _make_stub_creator(
        course, manifest, manifest_path, "referenced from quiz",
        repo_root=repo_root, api=ctx.api,
    )

    error_count_before = len(errors) if errors is not None else 0
    deferred: list[str] = []

    # §7: rewrite links in quiz description
    if desc_html:
        desc_html = rewrite_links(
            desc_html,
            quiz_md,
            repo_root,
            manifest,
            config_course_id,
            _stub_creator,
            errors,
            deferred=deferred,
            matcher=ctx.matcher,
        )

    questions: list[dict[str, Any]] = []
    for q_path in question_paths:
        if not q_path.exists():
            warn(f"ERROR: {local_key}: question file not found: {q_path}", errors)
            continue
        rel_path = q_path.relative_to(quiz_folder.resolve()).as_posix()
        question_desc = f"{local_key.rsplit('/', 1)[0]}/{rel_path}"
        try:
            q_data = parse_question_file(
                q_path, snippets_dir,
                flags=ctx.flags,
                source_desc=question_desc,
                errors=errors,
                course_id=ctx.course_id,
                dates=question_dates,
                dates_used=dates_used,
            )
        except yaml.YAMLError as exc:
            # Reported; the error count below then skips the whole quiz.
            _warn_malformed_frontmatter(question_desc, exc, errors)
            continue
        # §7: rewrite links in question text
        if q_data.get("question_text"):
            q_data["question_text"] = rewrite_links(
                q_data["question_text"],
                q_path,
                repo_root,
                manifest,
                config_course_id,
                _stub_creator,
                errors,
                deferred=deferred,
                matcher=ctx.matcher,
            )
        q_data["rel_path"] = rel_path
        questions.append(q_data)

    if errors is not None and len(errors) > error_count_before:
        print(f"  Skipping upload due to errors: {local_key}")
        return

    existing = manifest.get(local_key)
    canvas_id = existing["canvas_id"] if existing else None

    override = find_due_date_override(due_dates or [], title, "quiz")
    if override is not None:
        quiz_kwargs.update(
            _resolve_date_overrides(override, canvas_id, local_key, errors)
        )

    _count_action(ctx, existing)
    verb = "Would upload" if ctx.check_only else "Uploading"
    print(f"  {verb}: {local_key}")
    # The publish state is applied after the questions are synced (see
    # finalize_quiz_publish_state) so a quiz being published this sync
    # includes its new questions without a manual save in the web UI.
    result = ctx.api.create_or_update_quiz(
        course, canvas_id, title, desc_html, **quiz_kwargs
    )
    if result.get("date_warning"):
        msg = _date_rejection_message(
            local_key, title, quiz_kwargs.get("due_at"), result.get("html_url")
        )
        warn(msg, errors)
    if not ctx.check_only:
        print(f"  Link: {result['html_url']}")
    if existing is None or existing.get("canvas_id") != result["canvas_id"]:
        # A new Canvas quiz: record its id now, unstamped. If a question
        # upload below fails, the next run finishes this quiz instead of
        # creating a second one.
        manifest_lib.record(
            manifest, manifest_path, local_key, result["canvas_id"], "quiz",
            mark_synced=False,
        )
    quiz_obj = ctx.api.get_quiz(course, result["canvas_id"])
    q_id_map = ctx.api.sync_quiz_questions(course, quiz_obj, questions)
    if ctx.api.finalize_quiz_publish_state(quiz_obj, published):
        warn(_quiz_manual_save_message(local_key, title, result.get("html_url")), errors)

    extra: dict[str, Any] = {"canvas_question_ids": q_id_map}
    # flags_used spans the quiz .md and every question file (globbed, not just
    # the ones currently listed) — the quiz syncs as one unit, and a question
    # excluded by a false flag must still make the quiz stale when it flips.
    quiz_files = _quiz_files(quiz_md, questions_dir)
    extra.update(_tracking(_flags_used_for(quiz_files, snippets_dir, ctx.flags), dates_used))
    if override is not None and not result.get("date_warning"):
        extra["resolved_dates"] = resolve_dates_symbolic(override)
    manifest_lib.record(
        manifest,
        manifest_path,
        local_key,
        result["canvas_id"],
        "quiz",
        extra=extra,
    )
    _leave_stale_for_deferred_links(manifest, manifest_path, local_key, deferred)
    if synced_keys is not None:
        synced_keys.add(local_key)


def _sync_question_banks(ctx: SyncContext) -> None:
    """Validate question banks in question_banks/ and warn that they can't be uploaded."""
    repo_root = ctx.repo_path
    manifest = ctx.manifest
    force_uploads = ctx.force_uploads
    matcher = ctx.matcher
    verbose = ctx.verbose
    snippets_dir = ctx.snippets_dir
    banks_dir = repo_root / "question_banks"
    if not banks_dir.exists():
        return
    for bank_folder in sorted(d for d in banks_dir.iterdir() if d.is_dir()):
        if matcher is not None and matcher.is_ignored(bank_folder, repo_root):
            if verbose:
                print(f"Ignoring: {bank_folder.relative_to(repo_root).as_posix()}")
            continue
        toml_path = bank_folder / f"{bank_folder.name}.toml"
        if not toml_path.exists():
            continue
        local_key = toml_path.relative_to(repo_root).as_posix()
        questions_dir = bank_folder / "questions"
        if not force_uploads and not manifest_lib.needs_sync(
            manifest, local_key, toml_path, False,
            extra_mtime_paths=lambda qd=questions_dir, sd=snippets_dir: _question_files_referenced_snippets(qd, sd),
        ):
            if verbose:
                print(f"Skipping (up-to-date): {local_key}")
            continue
        if _skip_if_pinned(ctx, local_key):
            continue
        with toml_path.open("rb") as fh:
            bank_meta = tomllib.load(fh)
        bank_title = bank_meta.get("bank_title", bank_folder.name)
        error_count_before = len(ctx.errors)
        questions: list[dict[str, Any]] = []
        if questions_dir.exists():
            for q_path in sorted(questions_dir.glob("*.md")):
                question_desc = q_path.relative_to(repo_root).as_posix()
                try:
                    q_data = parse_question_file(
                        q_path, snippets_dir,
                        flags=ctx.flags,
                        source_desc=question_desc,
                        errors=ctx.errors,
                        course_id=ctx.course_id,
                        # Banks are only validated (never uploaded), so no record.
                        dates=ctx.date_context,
                    )
                except yaml.YAMLError as exc:
                    _warn_malformed_frontmatter(question_desc, exc, ctx.errors)
                    continue
                q_data["rel_path"] = q_path.relative_to(bank_folder).as_posix()
                questions.append(q_data)
        if len(ctx.errors) > error_count_before:
            print(f"  Skipping upload due to errors: {local_key}")
            continue
        # Canvas's public API has no write endpoints for question banks (and
        # canvasapi has no methods for them), so a bank can only be validated,
        # never uploaded. Warn and skip rather than crash; nothing is recorded
        # in the manifest. See TODO.md "Question banks cannot be uploaded".
        print(
            f"  WARNING: Skipping question bank {bank_title!r} ({local_key}): "
            "Canvas's API does not support creating or updating question banks. "
            "Add question_banks/** to .canvasignore to silence this warning."
        )


def _get_file_refs(
    local_key: str, file_path: Path, repo_root: Path, snippets_dir: Path
) -> set[str]:
    """Return the set of locally-referenced file keys from any file type, without uploading.

    Passive probe: course-flag conditionals are NOT applied, so refs in false
    branches still count (a conservative superset — at worst the BFS visits a
    file that active content no longer links). The actual per-file sync applies
    and reports the directives.
    """
    folder = local_key.split("/")[0]
    if folder == "modules":
        try:
            _, body = parse_frontmatter(file_path.read_text())
        except yaml.YAMLError:
            return set()
        body = preprocess_snippets(body, file_path, snippets_dir)
        items = parse_module_body(body, file_path, repo_root, outside=[])
        return {item["local_path"] for item in items if item["type"] == "content"}
    if folder in ("assets", "snippets", "course_settings"):
        return set()
    if folder == "quizzes":
        # TODO: quiz description HTML and question text can contain links to other Canvas
        # content (pages, assignments, etc.).  Currently BFS never follows those links and
        # _sync_quiz never rewrites them to Canvas URLs.  Investigate whether
        # _get_file_refs should parse the quiz .md + question files for local <a>/<img>
        # refs and return them here, and whether rewrite_links() should be called on the
        # converted quiz description / question HTML before upload.
        return set()
    try:
        _, body = parse_frontmatter(file_path.read_text())
    except yaml.YAMLError:
        return set()
    body = preprocess_snippets(body, file_path, snippets_dir)
    html = markdown_to_html(body)
    return extract_local_refs(html, file_path, repo_root)


def _resolve_target(target: str, repo_path: Path) -> str | None:
    """Resolve a user-supplied path to a repo-root-relative key, or None if outside repo."""
    p = Path(target)
    if not p.is_absolute():
        p = Path.cwd() / p
    try:
        return p.resolve().relative_to(repo_path.resolve()).as_posix()
    except ValueError:
        return None


def _print_newer_on_canvas_summary(newer_on_canvas: list[str]) -> None:
    if not newer_on_canvas:
        return
    print(
        "\nThe following resources were NOT uploaded because Canvas has a newer version.\n"
        "Review these files and re-upload manually if needed (use --force-overwrite to skip this check):"
    )
    for key in newer_on_canvas:
        print(f"  {key}")


def _print_pinned_summary(pinned_skips: list[str]) -> None:
    if not pinned_skips:
        return
    print(
        "\nThe following resources were NOT uploaded because they are pinned"
        " (pinned_resources in course_settings.toml).\n"
        "Remove them from pinned_resources to sync them again:"
    )
    for key in pinned_skips:
        print(f"  {key}")


def _print_unpublishable_summary(items: list[tuple[str, str]]) -> None:
    if not items:
        return
    print(
        "\nThe following module items could not be unpublished because of an"
        " internal Canvas bug.\nYou will need to unpublish them in the Canvas"
        " web UI yourself, manually:"
    )
    for module_title, item_title in items:
        print(f"  In module \"{module_title}\": \"{item_title}\"")


def _print_ignored_fields_summary(items: list[tuple[str, str]]) -> None:
    if not items:
        return
    print(
        "\nThe following announcement frontmatter fields were ignored (not a"
        " supported Canvas announcement setting, so not sent):"
    )
    for local_key, field_name in items:
        print(f"  {local_key}: {field_name}")


def _print_errors_summary(errors: list[str]) -> None:
    if not errors:
        return
    print(f"\nThe following errors occurred during the update ({len(errors)} total):")
    for msg in errors:
        print(f"  {msg.strip()}")


def run_targeted_sync(
    config: Config,
    repo_path: Path,
    recursive_targets: list[str],
    single_targets: list[str],
    force_uploads: bool = False,
    force_overwrite: bool = False,
    verbose: bool = False,
    new_paths: Iterable[str] = (),
    commands: Commands | None = None,
    mode: SyncMode = "real",
    url_label: str | None = None,
    url_label_note: str | None = None,
) -> bool:
    """Sync only the specified targets. Returns True if any errors occurred.

    -t (recursive_targets) runs first: BFS each target plus all transitively referenced files.
    -s (single_targets) runs second, independently: no BFS, no dependency on -t's visited set.
    If -t already uploaded a file and updated its manifest timestamp, -s will skip it via needs_sync.

    ``mode`` is "real" or "noop" (see run_sync); new-course mode always
    checks the whole repo, so it has no targeted form.

    ``url_label``/``url_label_note`` as in run_sync; Canvas URL comments are
    written only for the files this run processed.
    """
    if mode == "new_course":
        raise ValueError("run_targeted_sync does not support new-course mode")
    repo_format.check_repo_format(repo_path)
    check_virtual_due_dates(load_due_dates(repo_path), repo_path, load_ignore_matcher(repo_path))
    _cs_path = repo_path / "course_settings" / "course_settings.toml"
    record_canvas_urls = True
    _settings_dict: dict[str, Any] = {}
    if _cs_path.exists():
        with _cs_path.open("rb") as _fh:
            _settings_dict = tomllib.load(_fh)
            record_canvas_urls = url_comments.load_setting(_settings_dict)
    api, course, manifest, manifest_path = _setup_mode(config, repo_path, mode)
    check_only = mode != "real"
    snippets_dir = repo_path / "snippets"
    assets_root = repo_path / "assets"
    newer_on_canvas: list[str] = []
    errors: list[str] = []
    # The whole repo is checked, not just the targets: link stubbing can create
    # any file's Canvas item.
    if check_unrecorded_moves(
        repo_path, manifest, manifest_path,
        lambda canvas_type, entry: api.get_orphan_item(course, canvas_type, entry),
        errors, new_paths=new_paths, commands=commands, verbose=verbose,
    ):
        _print_errors_summary(errors)
        return True
    unpublishable_items: list[tuple[str, str]] = []
    ignored_fields: list[tuple[str, str]] = []
    assignment_group_ids = api.get_assignment_group_ids(course)
    rubric_ids = api.get_rubric_ids(course)
    _targeted_order_entries = _load_module_order(repo_path)
    _targeted_position_map = _local_module_positions(_targeted_order_entries)
    course_flags = load_course_flags(repo_path, config=config)
    print_relative_due_dates_warning(repo_path)
    due_dates = filter_due_dates_by_flags(load_due_dates(repo_path), course_flags)
    date_format = load_date_format(repo_path)
    pinned = load_pinned_resources(repo_path)
    group_categories = load_group_categories(repo_path)
    matcher = load_ignore_matcher(repo_path)

    ctx = SyncContext(
        course=course,
        repo_path=repo_path,
        snippets_dir=snippets_dir,
        manifest=manifest,
        manifest_path=manifest_path,
        course_id=config.course_id,
        force_uploads=force_uploads,
        force_overwrite=force_overwrite,
        verbose=verbose,
        newer_on_canvas=newer_on_canvas,
        errors=errors,
        due_dates=due_dates,
        date_format=date_format,
        flags=course_flags,
        pinned=pinned,
        matcher=matcher,
        announcement_items=announcement_item_names(_settings_dict),
        assignment_group_ids=assignment_group_ids,
        rubric_ids=rubric_ids,
        unpublishable_items=unpublishable_items,
        ignored_fields=ignored_fields,
        group_categories=group_categories,
        api=api,
        check_only=check_only,
    )

    visited: set[str] = set()
    # Manifest keys of the files this run processed: the Canvas URL comment
    # pass is limited to them.
    processed: set[str] = set()

    # course_settings.toml and rubrics.toml sync as one unit (with per-file
    # staleness checks inside sync_course_settings), so targeting either runs
    # the settings pass at most once per invocation.
    _settings_state: dict[str, Any] = {
        "ran": False, "deferred_ag_rules": DeferredAgRules(),
    }

    def _sync_settings_once() -> None:
        if _settings_state["ran"]:
            return
        _settings_state["ran"] = True
        new_rubric_ids, _, deferred, recreated = sync_course_settings(
            course, repo_path, manifest, manifest_path, force_uploads,
            verbose=verbose, errors=errors, api=api,
            check_only=check_only, counts=ctx.counts,
        )
        _settings_state["deferred_ag_rules"] = deferred
        ctx.rubric_ids.update(new_rubric_ids)
        # Repair is repo-wide even in a targeted run: a re-created rubric
        # leaves every assignment referencing it bound to the deleted one, and
        # those files are usually outside the target set.
        ctx.recreated_rubrics.update(recreated)

    def _process(local_key: str) -> None:
        file_path = repo_path / local_key
        folder = local_key.split("/")[0]
        processed.add(local_key)
        if file_path.is_dir():
            print(
                f"  WARNING: {local_key}: is a folder; -t/-s take files. Name "
                "the files in it, or run a full update"
            )
            return
        if folder == "course_settings":
            if file_path.name in ("course_settings.toml", "rubrics.toml"):
                _sync_settings_once()
            elif file_path.name == "syllabus.md":
                sync_syllabus(ctx)
            elif file_path.name == "module_order.toml":
                if manifest_lib.needs_sync(
                    manifest, local_key, file_path, force_uploads
                ):
                    ctx.counts.updated += 1
                    all_positioned = _reorder_modules(
                        course, _targeted_order_entries, repo_path, manifest,
                        errors, api=api, manifest_path=manifest_path,
                        check_only=check_only,
                    )
                    manifest_lib.record(
                        manifest, manifest_path, local_key, 0, "module_order",
                        mark_synced=all_positioned,
                    )
                elif verbose:
                    print(f"Skipping (up-to-date): {local_key}")
            else:
                print(
                    f"  WARNING: {local_key}: cannot be targeted with -t/-s; "
                    "this file is applied during a full update"
                )
        elif folder == "assets":
            if manifest_lib.needs_sync(manifest, local_key, file_path, force_uploads):
                if _skip_if_pinned(ctx, local_key):
                    return
                if not force_overwrite:
                    local_mtime = datetime.fromtimestamp(
                        file_path.stat().st_mtime, tz=timezone.utc
                    )
                    if _canvas_is_newer(
                        course, local_key, local_mtime, manifest, newer_on_canvas,
                        api=api,
                    ):
                        return
                _count_action(ctx, manifest.get(local_key))
                print(f"{'Would upload' if check_only else 'Uploading'} asset: {local_key}")
                canvas_entry = api.upload_asset(course, file_path, assets_root)
                manifest_lib.record(
                    manifest,
                    manifest_path,
                    local_key,
                    canvas_entry["canvas_id"],
                    "file",
                    extra={"canvas_url": canvas_entry["canvas_url"]},
                )
            else:
                ctx.counts.skipped += 1
                if verbose:
                    print(f"Skipping (up-to-date): {local_key}")
        elif folder == "modules":
            had_module_warnings = _sync_module(
                ctx,
                file_path,
                position=_targeted_position_map.get(file_path.name),
                force_this=force_uploads,
            )
            if had_module_warnings:
                errors.append(f"module {file_path.name}: some items could not be added")
        elif folder == "quizzes":
            # A quiz syncs as one unit: any file in quizzes/<name>/ (a question
            # file, for example) stands for the quiz file <name>/<name>.md.
            parts = local_key.split("/")
            quiz_folder = repo_path / "quizzes" / parts[1]
            quiz_md = quiz_folder / f"{parts[1]}.md"
            if len(parts) < 3 or not quiz_md.is_file():
                print(
                    f"  WARNING: {local_key}: cannot be targeted with -t/-s; it "
                    "is not in a quiz folder that has a quiz file "
                    "(quizzes/<name>/<name>.md)"
                )
                return
            processed.add(quiz_md.relative_to(repo_path).as_posix())
            _sync_quiz(ctx, quiz_folder, quiz_md)
        elif folder in ("snippets", "question_banks") or file_path.suffix != ".md":
            # Not a Canvas item of its own. Without this check the file would
            # be uploaded as a page.
            if folder == "snippets":
                why = "a snippet is uploaded only as part of a file that includes it"
            elif folder == "question_banks":
                why = "question banks are checked during a full update"
            else:
                why = "only .md files in a content folder are uploaded"
            print(f"  WARNING: {local_key}: cannot be targeted with -t/-s; {why}")
        else:
            _sync_content_file(ctx, file_path)

    def _warn_missing(target: str) -> None:
        print(f"  WARNING: target not found or outside repo: {target}")

    def _is_ignored(local_key: str, named: bool) -> bool:
        """True if .canvasignore excludes local_key, as a full update would.

        course_settings/ is exempt: a full update applies it without walking
        it. A target named on the command line is reported; a file reached by
        following a link is reported only with --verbose, like a full update.
        """
        if local_key.split("/")[0] == "course_settings":
            return False
        if not matcher.is_excluded(repo_path / local_key, repo_path):
            return False
        if named:
            print(f"  Skipping (matched by .canvasignore): {local_key}")
        elif verbose:
            print(f"Ignoring: {local_key}")
        return True

    # -t first: BFS over all transitively referenced local files.
    # Modules are deferred until after all content in the BFS is processed,
    # because modules require their referenced content to already have manifest entries.
    queue: deque[str] = deque()
    for target in recursive_targets:
        local_key = _resolve_target(target, repo_path)
        if local_key is None or not (repo_path / local_key).exists():
            _warn_missing(target)
            continue
        if _is_ignored(local_key, named=True):
            continue
        if local_key not in visited:
            queue.append(local_key)

    deferred_modules: list[str] = []

    while queue:
        local_key = queue.popleft()
        if local_key in visited:
            continue
        visited.add(local_key)
        file_path = repo_path / local_key
        if not file_path.exists():
            continue
        refs = _get_file_refs(local_key, file_path, repo_path, snippets_dir)
        if local_key.split("/")[0] == "modules":
            deferred_modules.append(local_key)
        else:
            _process(local_key)
        for ref in refs:
            if ref not in visited and not _is_ignored(ref, named=False):
                queue.append(ref)

    for local_key in deferred_modules:
        _process(local_key)

    # -s second: each target processed independently, no BFS.
    # needs_sync prevents re-uploading anything -t just uploaded.
    for target in single_targets:
        local_key = _resolve_target(target, repo_path)
        if local_key is None or not (repo_path / local_key).exists():
            _warn_missing(target)
            continue
        if _is_ignored(local_key, named=True):
            continue
        _process(local_key)

    # Mirrors run_sync step 2.2.
    _repair_rubric_associations(ctx)

    # Assignment-group drop rules deferred from the course-settings sync
    # (mirrors run_sync step 2.65: the groups may have gained their
    # assignments this run, so Canvas may accept the rules now).
    if _settings_state["deferred_ag_rules"]:
        settings_path = repo_path / "course_settings" / "course_settings.toml"
        if settings_path.exists():
            with settings_path.open("rb") as fh:
                _settings = tomllib.load(fh)
            finish_deferred_ag_rules(
                course,
                _settings_state["deferred_ag_rules"],
                _settings.get("assignment_groups", []),
                manifest, manifest_path, api=api,
            )

    if due_dates:
        _check_due_dates_coverage(due_dates, repo_path, matcher, course_flags)

    check_course_flags_coverage(course_flags, repo_path, matcher)
    check_pinned_resources_coverage(pinned, repo_path)

    if mode == "real" and record_canvas_urls:
        url_comments.record_urls(
            repo_path, manifest, config.base_url, config.course_id,
            url_label, url_label_note, matcher, only_keys=processed, verbose=verbose,
        )

    return _finish_run(ctx, mode)
