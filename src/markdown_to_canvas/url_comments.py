"""Canvas URL comment lines in the frontmatter of Markdown source files.

`update` writes one line per course section into each tracked Markdown file::

    ---
        # URL for OL3: https://canvas.example.edu/courses/111/pages/week-1
        # URL for OL4: https://canvas.example.edu/courses/222/pages/week-1
    title: Week 1
    ---

The lines are YAML comments, so they never change a parsed value. The tool
never reads them back as data. `cp` removes them, because they point to the
source course. See ARCHITECTURE.md, "Canvas URL comments".
"""
from __future__ import annotations

import os
import re
from collections.abc import Collection
from pathlib import Path
from typing import Any

import yaml

from .ignore import IgnoreMatcher
from .link_rewrite import canvas_content_url
from .manifest import is_reserved_key
from .markdown_cleanup import FRONTMATTER_COMMENT_INDENT, split_frontmatter_raw

#: The course_settings.toml key that turns the feature off.
SETTING_KEY = "record_canvas_urls"

#: Manifest canvas_types whose Markdown source gets a URL line.
URL_TYPES = frozenset(
    {"page", "assignment", "discussion", "announcement", "quiz", "module", "syllabus"}
)

#: A frontmatter line that the tool owns. Group 1 is the label, group 2 the URL.
URL_LINE_RE = re.compile(r"^[ \t]*#[ \t]*URL for (.+?): (https?://\S+)[ \t]*$")


def format_url_line(label: str, url: str) -> str:
    """The text of one URL line, without the newline."""
    return f"{FRONTMATTER_COMMENT_INDENT}# URL for {label}: {url}"


def label_sort_key(label: str) -> tuple:
    """Natural sort: ``OL3 < OL4 < OL10``; a run of digits sorts before text."""
    parts = re.findall(r"\d+|\D+", label)
    return tuple(
        (0, int(p), "") if p.isdigit() else (1, 0, p.casefold()) for p in parts
    ) + ((2, 0, label),)


def _unsafe(text: str) -> bool:
    """True when the tool must not add lines to this text.

    Windows line endings and a byte-order mark would leave the file with mixed
    line endings or a block that is not at the start of the file.
    """
    return "\r\n" in text or text.startswith("﻿")


#: A top-level ``title:`` key (column 0).
_TITLE_RE = re.compile(r"^title[ \t]*:(.*)$")


def _is_url_line(line: str) -> bool:
    return URL_LINE_RE.match(line) is not None


def _update_line(line: str, label: str, url: str) -> str:
    """``line`` with its URL replaced when it is the URL line for ``label``."""
    m = URL_LINE_RE.match(line)
    if m and m.group(1) == label:
        return line[: m.start(2)] + url + line[m.end(2):]
    return line


def _insert_sorted(group: list[str], label: str, new_line: str) -> list[str]:
    """``group`` (URL lines) with ``new_line`` before the first later label."""
    key = label_sort_key(label)
    for j, line in enumerate(group):
        if label_sort_key(URL_LINE_RE.match(line).group(1)) > key:
            return group[:j] + [new_line] + group[j:]
    return group + [new_line]


def _title_block(inner: list[str]) -> tuple[int, int] | None:
    """(start, end) of the ``title:`` key's lines in ``inner``, or None.

    A title whose value is empty or a block scalar (``|``, ``>``) takes the
    indented and blank lines after it. A quoted value that runs over several
    lines is not followed; the parse check in ``set_url_line`` then rejects
    the move.
    """
    for i, line in enumerate(inner):
        m = _TITLE_RE.match(line)
        if not m:
            continue
        value = m.group(1).strip()
        end = i + 1
        if value == "" or value[0] in "|>":
            while end < len(inner) and not _is_url_line(inner[end]) and (
                inner[end].strip() == "" or inner[end][:1] in " \t"
            ):
                end += 1
        return i, end
    return None


def _same_data(old: list[str], new: list[str]) -> bool:
    try:
        return yaml.safe_load("\n".join(old)) == yaml.safe_load("\n".join(new))
    except yaml.YAMLError:
        return False


def _title_first_layout(inner: list[str], label: str, url: str) -> list[str] | None:
    """The frontmatter lines as ``title``, URL lines, everything else.

    The URL lines placed are those directly after the opening ``---`` or
    directly after the title (where this function puts them). Returns None
    when the frontmatter has URL lines only somewhere else: the user moved
    them, so they stay where they are.
    """
    title = _title_block(inner)
    placed: set[int] = set()
    i = 0
    while i < len(inner) and _is_url_line(inner[i]):
        placed.add(i)
        i += 1
    if title is not None:
        i = title[1]
        while i < len(inner) and _is_url_line(inner[i]):
            placed.add(i)
            i += 1
    if not placed and any(_is_url_line(line) for line in inner):
        return None
    title_rows = set(range(*title)) if title else set()
    head = [inner[i] for i in sorted(title_rows)]
    group = [_update_line(inner[i], label, url) for i in sorted(placed)]
    rest = [
        _update_line(line, label, url)
        for i, line in enumerate(inner)
        if i not in placed and i not in title_rows
    ]
    has_label = any(
        (m := URL_LINE_RE.match(line)) and m.group(1) == label for line in group + rest
    )
    if not has_label:
        group = _insert_sorted(group, label, format_url_line(label, url))
    return head + group + rest


def _in_place_layout(inner: list[str], label: str, url: str) -> list[str]:
    """Update lines for ``label`` where they are; otherwise insert the new line
    into the first group of URL lines, or directly after the opening ``---``."""
    lines = [_update_line(line, label, url) for line in inner]
    if lines != inner or any(
        (m := URL_LINE_RE.match(line)) and m.group(1) == label for line in inner
    ):
        return lines
    rows = [i for i, line in enumerate(lines) if _is_url_line(line)]
    if not rows:
        return [format_url_line(label, url)] + lines
    end = rows[0]
    while end + 1 < len(lines) and _is_url_line(lines[end + 1]):
        end += 1
    group = _insert_sorted(lines[rows[0] : end + 1], label, format_url_line(label, url))
    return lines[: rows[0]] + group + lines[end + 1 :]


def set_url_line(text: str, label: str, url: str) -> str | None:
    """Return ``text`` with the URL line for ``label`` set to ``url``.

    Returns ``text`` itself when nothing changes, and None when the file cannot
    be changed safely (it starts with ``---`` but its frontmatter cannot be
    split off, or it has Windows line endings or a byte-order mark).

    The frontmatter is laid out as the ``title`` key (moved to the first line
    when it is elsewhere), then the URL lines in natural-sort order, then the
    other lines in their original order; with no ``title``, the URL lines come
    first. URL lines that the user moved elsewhere stay where they are and are
    updated in place (a new label joins their group). When the layout would
    change the parsed frontmatter (a title that cannot be moved safely), the
    lines are placed in place instead. A file without frontmatter gets a new
    block.
    """
    if _unsafe(text):
        return None
    if not text.startswith("---"):
        return f"---\n{format_url_line(label, url)}\n---\n{text}"
    front, body = split_frontmatter_raw(text)
    if not front:
        return None
    # front is "---\n...\n---\n": lines[0] and lines[-2] are the delimiters,
    # lines[-1] is the empty string after the final newline.
    lines = front.split("\n")
    inner = lines[1:-2]
    new_inner = _title_first_layout(inner, label, url)
    if new_inner is None or not _same_data(inner, new_inner):
        new_inner = _in_place_layout(inner, label, url)
    new_text = "\n".join([lines[0], *new_inner, *lines[-2:]]) + body
    return text if new_text == text else new_text


def strip_url_lines(text: str) -> str:
    """Remove every URL line from the frontmatter of ``text``.

    A frontmatter block that held only URL lines is removed too. Text with no
    URL lines (or no frontmatter that can be split off) is returned unchanged.
    """
    front, body = split_frontmatter_raw(text)
    if not front:
        return text
    lines = front.split("\n")
    inner = lines[1:-2]
    kept = [line for line in inner if not URL_LINE_RE.match(line)]
    if len(kept) == len(inner):
        return text
    if not kept:
        return body
    return "\n".join([lines[0], *kept, *lines[-2:]]) + body


def write_preserving_mtime(path: Path, expected_mtime_ns: int, new_text: str) -> bool:
    """Write ``new_text`` to ``path`` and set its mtime back to the old value.

    Returns False (and writes nothing) when the file's mtime is no longer
    ``expected_mtime_ns``: the file changed after the caller read it.

    Restoring the mtime means the write does not make the file stale for any
    manifest: a file that was current stays current, and a file that was
    stale (edited after its last sync) stays stale.
    """
    st = path.stat()
    if st.st_mtime_ns != expected_mtime_ns:
        return False
    path.write_bytes(new_text.encode("utf-8"))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    return True


# ---------------------------------------------------------------------------
# The end-of-run pass of `update`
# ---------------------------------------------------------------------------


def load_setting(settings: dict[str, Any] | None) -> bool:
    """``record_canvas_urls`` from course_settings.toml: absent means True.

    A value that is not a boolean raises ValueError, which the CLI reports
    via die() before anything in Canvas changes.
    """
    value = (settings or {}).get(SETTING_KEY, True)
    if not isinstance(value, bool):
        raise ValueError(
            f"{SETTING_KEY} in course_settings.toml must be true or false, "
            f"not {value!r}"
        )
    return value


def entry_url(entry: dict[str, Any], base_url: str, course_id: int) -> str | None:
    """The browser URL of a manifest entry's Canvas item, or None when the
    entry does not name an item (no slug or no positive id)."""
    canvas_type = entry.get("canvas_type")
    if canvas_type not in URL_TYPES:
        return None
    if canvas_type == "syllabus":
        return f"{base_url}/courses/{course_id}/assignments/syllabus"
    if canvas_type == "page":
        if not entry.get("canvas_url"):
            return None
    else:
        cid = entry.get("canvas_id")
        if not isinstance(cid, int) or cid <= 0:
            return None
    return base_url + canvas_content_url(entry, course_id)


def _qualifies(key: str) -> bool:
    if not key.endswith(".md"):
        return False
    parts = key.split("/")
    # Quiz and question-bank question files are never Canvas items of their own.
    return not (parts[0] in ("quizzes", "question_banks") and "questions" in parts[1:-1])


def record_urls(
    repo_path: Path,
    manifest: dict[str, Any],
    base_url: str,
    course_id: int,
    label: str | None,
    label_note: str | None,
    matcher: IgnoreMatcher | None,
    only_keys: Collection[str] | None = None,
    verbose: bool = False,
) -> int:
    """Write the URL line for ``label`` into every qualifying tracked file.

    ``only_keys`` limits the pass to those manifest keys (targeted runs).
    With no label, nothing is written and ``label_note`` is printed. Files
    that cannot be changed safely are skipped with a warning that does not
    count as a run error. Returns the number of files written.
    """
    if label is None:
        # No note means a library caller that asked for no comments.
        if label_note:
            print(f"NOTICE: Canvas URL comments not recorded: {label_note}")
        return 0
    base_url = base_url.rstrip("/")
    written: list[str] = []
    for key, entry in sorted(manifest.items()):
        if not isinstance(entry, dict) or is_reserved_key(key, entry):
            continue
        if only_keys is not None and key not in only_keys:
            continue
        if not _qualifies(key):
            continue
        url = entry_url(entry, base_url, course_id)
        if url is None:
            continue
        path = repo_path / key
        if not path.is_file():
            continue
        if matcher is not None and matcher.is_excluded(path, repo_path):
            continue
        try:
            mtime_ns = path.stat().st_mtime_ns
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            print(f"  WARNING: {key}: not UTF-8 text; Canvas URL comment not recorded")
            continue
        except OSError as e:
            print(f"  WARNING: {key}: cannot read ({e}); Canvas URL comment not recorded")
            continue
        new_text = set_url_line(text, label, url)
        if new_text is None:
            print(
                f"  WARNING: {key}: frontmatter cannot be changed safely (no closing "
                f"'---' line, Windows line endings, or a byte-order mark); Canvas URL "
                f"comment not recorded"
            )
            continue
        if new_text is text:
            continue
        try:
            if not write_preserving_mtime(path, mtime_ns, new_text):
                print(f"  WARNING: {key}: changed while being read; Canvas URL comment not recorded")
                continue
        except OSError as e:
            print(f"  WARNING: {key}: cannot write ({e}); Canvas URL comment not recorded")
            continue
        written.append(key)
    if written:
        print(f"Recorded Canvas URLs for {label} in {len(written)} file(s)")
        if verbose:
            for key in written:
                print(f"  {key}")
    return len(written)
