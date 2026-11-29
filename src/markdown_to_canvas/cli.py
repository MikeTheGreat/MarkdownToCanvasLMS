import contextvars
import os
import shlex
import subprocess
import sys
import tomllib
import traceback
from datetime import datetime
from functools import wraps
from pathlib import Path

import click
import pypandoc
import requests
from canvasapi.exceptions import InvalidAccessToken

# load_env_files() must run before the local package imports below, because .config
# (imported transitively by canvas_api/sync/etc.) reads CANVAS_API_TOKEN from the
# environment at import time. That is why those imports deliberately come after
# this call rather than at the top of the file — ruff's E402 is ignored for this
# file in pyproject.toml for exactly this reason.
from . import course_registry
from .course_registry import (  # noqa: E402  (safe: imports nothing that reads the token)
    RegistryError,
    ResolvedCourse,
    add_entry,
    check_key_free,
    complete_course,
    complete_term,
    current_term,
    load_env_files,
    resolve_config,
    resolve_course,
    resolve_courses,
    is_group,
    registry_path,
    resolve_term,
)

load_env_files()


from .canvas_api import get_course, read_tab_configuration
from . import manifest as manifest_lib
from . import repo_format
from .clean_manifest import (
    apply_clean,
    list_course,
    load_manifest,
    plan_clean,
    print_plan,
)
from . import config as config_lib
from .config import Config, find_repo_root
from .config import load as load_config
from .course_guard import CourseGuardError, check_course
from .cp import CpError, run_cp
from .generate_due_dates import (
    apply_plan, check_term_not_over, plan_generation, record_fingerprint, render_plan,
)
from .imscc_import import run_import
from .ignore import load_ignore_matcher
from .local_orphans import find_local_orphans
from .local_orphans import print_report as print_local_orphan_report
from .mv import run_mv
from .orphans import find_orphans, print_report
from . import pair_manifest
from .publish import run_publish
from .relative_dates import RelativeDueDatesError
from .repo_format import RepoFormatError, run_upgrade
from .sync import (
    check_virtual_due_dates, collect_title_items, load_due_dates,
    print_relative_due_dates_warning, run_prune, run_sync, run_targeted_sync,
)
from .unrecorded_moves import Commands


# all commands must use die() for user-facing errors — no tracebacks, no raw exceptions.
def die(msg: str) -> None:
    click.secho(f"Error: {msg}", fg="red", err=True)
    sys.exit(1)


class _ConfigParam(click.ParamType):
    """A --config value: a file path, or a registry key naming a canvas.toml.

    A file that exists at the path as typed wins; otherwise the value is looked
    up as a registry key. A value that is neither is kept as a path, so the
    command's usual "Config file not found" error still applies.
    """

    name = "path_or_key"

    def convert(self, value, param, ctx):
        if isinstance(value, Path):
            return value
        try:
            path = resolve_config(value)
        except RegistryError as e:
            self.fail(str(e), param, ctx)
        if path != Path(value) and not path.is_file():
            die(f"Config file not found: {path} (from registry key {value!r})")
        return path


_CONFIG_PARAM = _ConfigParam()


def _course_dir_argument(required: bool = False):
    """The COURSE_DIR argument every course-acting command shares.

    It is a plain string here, not a click.Path, because it may be a registry
    key; `_resolve_course` turns it into a directory.
    """
    # No default= for a required argument: Click 8.4 treats an explicit
    # default=None as satisfying `required`, which would let `prune` walk up.
    extra = {} if required else {"default": None}
    return click.argument(
        "course_dir",
        required=required,
        type=str,
        shell_complete=complete_course,
        **extra,
    )


def _resolve_course(course_dir: str | None, config: Path | None = None) -> tuple[Path, Path | None]:
    """Return (course directory, config to use) and print the directory.

    A given argument is tried as a path (used as typed, no walking up), then as a
    registry key. An omitted argument walks up from the current directory. The
    config is --config if given, else the registry entry's config, else None
    (meaning the command's own default).
    """
    member = _current_member.get()
    if course_dir is not None and member is not None:
        # Running one member of a group (see _for_each_course).
        resolved = member
        if not resolved.path.is_dir():
            what = f"Course {resolved.key!r}" if resolved.key else "Course"
            die(f"{what} is registered as {resolved.path}, which is not a directory.")
    elif course_dir is None:
        found = find_repo_root(Path.cwd())
        if found is None:
            die(
                "Not inside a course directory (no course_settings/course_settings.toml "
                "found in this directory or any parent). Pass COURSE_DIR (a path or a "
                "registered course key) explicitly."
            )
        resolved = ResolvedCourse(found.resolve())
    else:
        try:
            resolved = resolve_course(course_dir)
        except RegistryError as e:
            die(str(e))
    via = f"  (course {resolved.key})" if resolved.key else ""
    click.echo(f"Course dir: {resolved.path}{via}")
    return resolved.path, config if config is not None else resolved.config


#: The group member being run by `_for_each_course`, or None. `_resolve_course`
#: uses it in place of resolving its string argument, because a member can be a
#: path or an inline table, which has no key to look up.
_current_member: contextvars.ContextVar[ResolvedCourse | None] = contextvars.ContextVar(
    "current_member", default=None
)


def _url_label(course_dir: str | None, repo: Path, config: Path) -> tuple[str | None, str | None]:
    """The registry key that labels this run's Canvas URL comments.

    Returns (label, None), or (None, reason) when no single key fits. The key
    the run was started with wins when it matches; otherwise exactly one
    registered key must have this directory and config (see
    course_registry.keys_for).
    """
    member = _current_member.get()
    started = member.key if member is not None else course_dir
    keys = course_registry.keys_for(repo, config)
    if started is not None and started in keys:
        return started, None
    if len(keys) == 1:
        return keys[0], None
    if keys:
        return None, (
            f"several course-registry keys match this course ({', '.join(keys)}); "
            "run update with one of them as COURSE_DIR."
        )
    try:
        shown_config = config.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        shown_config = str(config)
    return None, (
        f"no entry in {course_registry.registry_path()} has the directory {repo} "
        f"and the config {shown_config}. Register the course (for example "
        f'KEY = {{path = "{repo}", config = "{shown_config}"}}) or set '
        "record_canvas_urls = false in course_settings.toml."
    )


def _member_name(member: ResolvedCourse) -> str:
    return member.key if member.key else str(member.path)


def _for_each_course(func):
    """Run a COURSE_DIR command once for each course a group key stands for.

    Goes between the command's options and `_handle_cli_errors`, so a member's
    `die()` has already happened inside `func` and arrives here as SystemExit.
    A COURSE_DIR that is a path, a plain key or omitted just calls `func`. For a
    group key each member is run in order with a heading, a failure does not
    stop the rest, and a summary follows; the exit status is 1 if any failed.
    Any other Exception also fails just that member. Ctrl-C and click.Abort are not
    caught, so they stop the whole command.
    """
    @wraps(func)
    def wrapper(*args, **kwargs):
        course_dir = kwargs.get("course_dir")
        if course_dir is None or not is_group(course_dir):
            return func(*args, **kwargs)
        if kwargs.get("config") is not None:
            die(
                f"--config cannot be used with {course_dir!r}, which is a group of "
                f"courses: each course uses its own config. Run the courses one "
                f"at a time to give --config."
            )
        try:
            members = resolve_courses(course_dir)
        except RegistryError as e:
            die(str(e))
        results: list[tuple[str, bool]] = []
        for i, member in enumerate(members, 1):
            name = _member_name(member)
            click.echo(f"=== {course_dir}: {name} ({i}/{len(members)}) ===")
            token = _current_member.set(member)
            try:
                func(*args, **{**kwargs, "course_dir": name})
                ok = True
            except SystemExit as e:
                ok = e.code in (0, None)
            except click.exceptions.Exit as e:
                ok = e.exit_code == 0
            except click.ClickException as e:
                e.show()
                ok = False
            except Exception as e:  # an unexpected error fails this member only
                click.secho(f"Error: {type(e).__name__}: {e}", fg="red", err=True)
                ok = False
            finally:
                _current_member.reset(token)
            results.append((name, ok))
            click.echo()
        summary = ", ".join(f"{n}: {'ok' if ok else 'failed'}" for n, ok in results)
        failed = any(not ok for _, ok in results)
        click.secho(summary, fg="red" if failed else "green")
        if failed:
            sys.exit(1)

    return wrapper


def _guard_course(
    repo: Path, cfg: Config, course, assume_yes: bool, noop: bool = False
) -> None:
    """Stop unless the manifest's Canvas IDs belong to the configured course."""
    manifest_path = manifest_lib.manifest_path_for(repo, cfg.config_path)
    try:
        check_course(manifest_path, cfg, course.name, assume_yes=assume_yes, noop=noop)
    except CourseGuardError as e:
        die(str(e))


_YES_HELP = (
    "Answer yes to the course confirmation prompt — recording the course on a "
    "first sync, or changing it (which clears the manifest's Canvas IDs). Needed "
    "when there is no terminal to ask."
)


def _ensure_pandoc() -> None:
    try:
        pypandoc.get_pandoc_version()
    except OSError:
        die("Pandoc not found. Run `markdown-to-canvas setup` to install it.")


def _handle_cli_errors(func):
    """Decorator that catches common CLI errors and formats them for the user."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except FileNotFoundError as e:
            die(f"Config file not found: {e.filename}")
        except tomllib.TOMLDecodeError as e:
            die(f"Invalid canvas.toml: {e}")
        except RepoFormatError as e:
            die(str(e))
        except (ValueError, KeyError) as e:
            die("KeyError or ValueError:" + str(e))
        except requests.exceptions.ConnectionError:
            die("could not connect to Canvas - are you offline?")
        except InvalidAccessToken as e:
            traceback.print_exc()
            die(_rejected_token_message(e))
    return wrapper


def _rejected_token_message(e: InvalidAccessToken) -> str:
    """Canvas's complaint plus the token that was sent and where it came from."""
    if config_lib.last_token is not None:
        token, source = config_lib.last_token
    else:
        # Commands that build Config straight from the environment (import).
        token = os.environ.get("CANVAS_API_TOKEN", "")
        source = "the CANVAS_API_TOKEN environment variable"
    if source.startswith("the CANVAS_API_TOKEN") and course_registry.token_source:
        source += f", set from {course_registry.token_source}"
    return (
        f"Canvas rejected the API token: {e}\n"
        f"  Token used: {token}\n"
        f"  Taken from: {source}\n"
        "  A .env in the current directory (or a parent) overrides the shell "
        "environment, including `env -f`."
    )


class _FullHelpGroup(click.Group):
    """Show full summary sentences in the command listing instead of truncating."""

    def format_commands(self, ctx, formatter):
        commands = []
        for subcommand in self.list_commands(ctx):
            cmd = self.get_command(ctx, subcommand)
            if cmd is None or cmd.hidden:
                continue
            help_text = cmd.get_short_help_str(limit=300)
            commands.append((subcommand, help_text))

        if commands:
            with formatter.section("Commands"):
                formatter.write_dl(commands)


@click.group(cls=_FullHelpGroup, context_settings={"help_option_names": ["-h", "--help"]})
def main() -> None:
    """Manage Canvas LMS course content from a Markdown repo."""


@main.command(name="setup")
def setup_cmd() -> None:
    """Download Pandoc into the current Python environment."""
    try:
        version = pypandoc.get_pandoc_version()
        path = pypandoc.get_pandoc_path()
        click.echo(f"Pandoc {version} already installed at {path}")
        return
    except OSError:
        pass

    bin_dir = Path(sys.executable).parent
    click.echo(f"Downloading Pandoc into {bin_dir} ...")
    try:
        pypandoc.download_pandoc(targetfolder=str(bin_dir))
        click.secho("Pandoc installed successfully.", fg="green")
    except Exception as e:
        die(f"Failed to download Pandoc: {e}")


def _detect_shell() -> str:
    shell_path = os.environ.get("SHELL", "")
    for name in ("zsh", "fish", "bash"):
        if name in shell_path:
            return name
    return "bash"


def _completion_path(shell: str, prog_name: str) -> Path:
    home = Path.home()
    if shell == "bash":
        return home / ".local/share/bash-completion/completions" / prog_name
    if shell == "zsh":
        return home / ".zfunc" / f"_{prog_name}"
    if shell == "fish":
        return home / ".config/fish/completions" / f"{prog_name}.fish"
    raise ValueError(f"Unsupported shell: {shell}")


@main.command(name="install-completion")
@click.option(
    "--shell",
    type=click.Choice(["bash", "zsh", "fish"]),
    default=None,
    help="Shell to install completion for (auto-detected from $SHELL if omitted).",
)
def install_completion(shell: str | None) -> None:
    """Install shell tab-completion for markdown-to-canvas."""
    from click.shell_completion import BashComplete, FishComplete, ZshComplete

    if shell is None:
        shell = _detect_shell()

    comp_cls = {"bash": BashComplete, "zsh": ZshComplete, "fish": FishComplete}[shell]

    prog_name = "markdown-to-canvas"
    complete_var = "_MARKDOWN_TO_CANVAS_COMPLETE"
    comp = comp_cls(cli=main, ctx_args={}, prog_name=prog_name, complete_var=complete_var)
    script = comp.source()

    if shell == "bash":
        # Click's bash template invokes the completion subprocess as "$1", which bash
        # sets to whatever word the user actually typed (e.g. a "gg" alias), not the
        # real executable — so it fails with "gg: No such file or directory" when
        # completion is registered against an alias. Hardcode the real prog_name so
        # completion works no matter what alias/function `complete -F` is bound to.
        script = script.replace(f"{complete_var}=bash_complete $1)", f"{complete_var}=bash_complete {prog_name})")

    dest = _completion_path(shell, prog_name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(script)

    click.secho(f"Completion script installed to {dest}", fg="green")
    if shell == "zsh":
        click.echo(
            "Make sure your .zshrc contains:\n"
            '  fpath+=~/.zfunc\n'
            '  autoload -Uz compinit && compinit'
        )
    click.echo("Restart your shell (or open a new tab) to activate.")


@main.command(name="mv", no_args_is_help=True)
@click.argument("src", type=click.Path(path_type=Path))
@click.argument("dest", type=click.Path(path_type=str))
@click.option(
    "--noop",
    "-n",
    is_flag=True,
    default=False,
    help="Show what would change without making any modifications.",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Print each individual change (moved file, updated link, etc.).",
)
@click.option(
    "--after",
    is_flag=True,
    default=False,
    help=(
        "Record a move already made on disk (with git, a file manager or an "
        "editor): SRC is gone and DEST exists. Updates everything mv does "
        "except moving the files."
    ),
)
def mv_cmd(src: Path, dest: str, noop: bool, verbose: bool, after: bool) -> None:
    """Move or rename a file/directory, updating the manifest and all references.

    SRC is the file or directory to move. DEST is the new path, or an
    existing directory to move SRC into (keeping its name), just like the
    normal mv command. A trailing slash on DEST requires it to be an
    existing directory. Both must be within the same course repo and the
    same content-type directory (e.g. both under pages/, or both under
    assets/).

    Updates every .manifest-*.toml, all Markdown cross-references,
    snippet references, and module_order.toml as needed.

    Uses git mv when inside a git repository.

    With --after, SRC is where the file used to be and DEST is where it is
    now. Use it when a file was moved without this command, so that update
    keeps using the existing Canvas item instead of creating a second one.
    """
    try:
        run_mv(src, dest, noop=noop, verbose=verbose, after=after)
    except ValueError as e:
        die(str(e))
    except subprocess.CalledProcessError as e:
        die(f"git mv failed: {e}")
    except Exception as e:
        die(str(e))


@main.command(name="cp", no_args_is_help=True)
@click.argument("srcs", nargs=-1, required=True, type=click.Path(path_type=Path), metavar="SRC...")
@_course_dir_argument(required=True)
@click.option(
    "--noop",
    "-n",
    is_flag=True,
    default=False,
    help="Show what would be copied without writing anything.",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="List every file, including ones already identical in the destination.",
)
@click.option(
    "--overwrite",
    is_flag=True,
    default=False,
    help="Replace destination files that differ from the source (snippets the "
    "destination already has are still kept).",
)
@_for_each_course
@_handle_cli_errors
def cp_cmd(srcs: tuple[Path, ...], course_dir: str, noop: bool, verbose: bool, overwrite: bool) -> None:
    """Copy content, with its assets, snippets and rubrics, into another course.

    SRC is one or more files or folders in a course repo (pages, assignments,
    discussions, announcements, quizzes, question banks, modules, assets or
    snippets). COURSE_DIR is the destination course: a path or a registered
    course key. Files keep their repo-relative paths. A module brings the items
    it lists; other links to pages/assignments/etc. are left as they are and
    listed. If any destination file differs, nothing is copied unless
    --overwrite is given.

    Purely local: run `update` on the destination afterwards.
    """
    dest, _ = _resolve_course(course_dir)
    _ensure_pandoc()
    try:
        ok = run_cp(list(srcs), dest, noop=noop, verbose=verbose, overwrite=overwrite)
    except (CpError, RepoFormatError) as e:
        die(str(e))
    except Exception as e:
        die(str(e))
    if not ok:
        sys.exit(1)


@main.command(name="import", no_args_is_help=True)
@click.argument("imscc_path", type=click.Path(exists=True, path_type=Path))
@click.argument("output_dir", type=click.Path(path_type=Path))
@click.option(
    "--register",
    "register_key",
    default=None,
    metavar="KEY",
    help=(
        "Add the new course to the course registry under KEY, so later commands can "
        "name it by KEY. Fails, before writing anything, if KEY is already registered."
    ),
)
def import_cmd(imscc_path: Path, output_dir: Path, register_key: str | None) -> None:
    """Import a Canvas course from a local .imscc file into a Markdown repo.

    IMSCC_PATH is the path to a .imscc zip file or an already-extracted directory.
    OUTPUT_DIR is where the course repo will be written (must be empty or new).
    """
    if register_key is not None:
        try:
            check_key_free(register_key)
        except RegistryError as e:
            die(str(e))
    try:
        run_import(imscc_path, output_dir)
    except ValueError as e:
        die(str(e))
    except Exception as e:
        die(str(e))
    if register_key is not None:
        try:
            registry = add_entry(register_key, output_dir)
        except (RegistryError, OSError) as e:
            die(f"The course was imported to {output_dir.resolve()}, but registering it failed: {e}")
        click.echo(f"Registered course {register_key}: {output_dir.resolve()}  ({registry})")


def _flags_config(repo: Path, config: Path | None) -> Config | None:
    """Load a canvas.toml for its [course_flags] table only.

    Used by the subcommands that never contact Canvas (`publish`,
    `list-titles`): an explicit --config must exist, while the default
    <COURSE_DIR>/course_settings/canvas.toml is optional — a repo that only
    publishes need not have one. No API token and no base_url/course_id
    required (see config.load's require_course).
    """
    if config is None:
        config = repo / "course_settings" / "canvas.toml"
        if not config.exists():
            return None
    elif not config.exists():
        die(f"Config file not found: {config}")
    return load_config(config, require_token=False, require_course=False)


@main.command(name="publish")
@_course_dir_argument()
@click.option(
    "--output-dir",
    default="site",
    type=click.Path(path_type=Path),
    help="Where `mkdocs build` writes the static HTML (default: site/).",
)
@click.option(
    "--config",
    "-c",
    default=None,
    type=_CONFIG_PARAM,
    help=(
        "Path to canvas.toml, read only for its [course_flags] table and "
        "course_id (default: <COURSE_DIR>/course_settings/canvas.toml, if present)."
    ),
)
@_for_each_course
@_handle_cli_errors
def publish(
    course_dir: str | None, output_dir: Path, config: Path | None
) -> None:
    """Generate a public MkDocs static site from the course repo.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory. --config selects which section's course flags the site
    is built with, and whose course_id completes the CANVAS_COURSE_REFERENCE
    snippet; Canvas is never contacted.
    """
    course_dir, config = _resolve_course(course_dir, config)
    cfg = _flags_config(course_dir, config)
    try:
        run_publish(course_dir, output_dir, cfg)
    except ValueError as e:
        die(str(e))
    except Exception as e:
        die(str(e))


@main.command(name="emit-workflow")
@_course_dir_argument()
@_for_each_course
@_handle_cli_errors
def emit_workflow_cmd(course_dir: str | None) -> None:
    """Write a GitHub Actions workflow for publishing to GitHub Pages.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory.
    """
    from .publish import emit_workflow

    course_dir, _ = _resolve_course(course_dir)
    try:
        emit_workflow(course_dir)
    except Exception as e:
        die(str(e))


@main.command(name="prune", no_args_is_help=True)
@_course_dir_argument(required=True)
@click.option(
    "--config",
    "-c",
    default=None,
    type=_CONFIG_PARAM,
    help="Path to canvas.toml, or a registered course key whose canvas.toml to use (default: <COURSE_DIR>/course_settings/canvas.toml)",
)
@click.option(
    "--delete",
    "mode",
    flag_value="delete",
    help="Delete the orphaned items from Canvas.",
)
@click.option(
    "--unpublish",
    "mode",
    flag_value="unpublish",
    help="Unpublish (set published=False) the orphaned items on Canvas.",
)
@click.option(
    "--manifest-only",
    "mode",
    flag_value="manifest",
    help="Remove orphaned entries from the local manifest only; never touch Canvas.",
)
@click.option("--yes", "-y", "assume_yes", is_flag=True, default=False, help=_YES_HELP)
@_for_each_course
@_handle_cli_errors
def prune(course_dir: str, config: Path | None, mode: str | None, assume_yes: bool) -> None:
    """Delete or unpublish Canvas items whose local source file no longer exists.

    COURSE_DIR is the course content directory: a path or a registered course
    key. It is required (never found by walking up), because prune changes
    Canvas. An item is pruned when its manifest entry's
    local file is gone (deleted or renamed). Exactly one of --delete / --unpublish /
    --manifest-only is required. --manifest-only just drops the stale manifest
    entries without contacting Canvas; the others apply changes immediately.
    """
    repo, config = _resolve_course(course_dir, config)
    if mode is None:
        die("Exactly one of --delete, --unpublish, or --manifest-only is required.")
    if config is None:
        config = repo / "course_settings" / "canvas.toml"
    cfg = load_config(config)

    click.echo(f"Course ID: {cfg.course_id}  ({cfg.base_url})")

    if mode != "manifest":
        course = get_course(cfg)
        click.echo(f"Course:    {course.name}")
        _guard_course(repo, cfg, course, assume_yes)

    had_errors = run_prune(cfg, repo, mode)

    if had_errors:
        click.secho(
            "Prune complete; please check warnings listed above.", fg="yellow"
        )
    else:
        click.secho("Prune successful", fg="green")


@main.command(name="find-canvas-orphans")
@_course_dir_argument()
@click.option(
    "--config",
    "-c",
    default=None,
    type=_CONFIG_PARAM,
    help="Path to canvas.toml, or a registered course key whose canvas.toml to use (default: <COURSE_DIR>/course_settings/canvas.toml)",
)
@_for_each_course
@_handle_cli_errors
def find_canvas_orphans_cmd(course_dir: str | None, config: Path | None) -> None:
    """Find Canvas resources not referenced by any other resource in the course.

    Queries the live Canvas course: scans all pages, assignments, discussions,
    and quizzes for internal links, checks module item membership, and
    identifies the front page. Resources with zero inbound references are
    reported. See find-local-orphans for the repo-side equivalent.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory.
    """
    repo, config = _resolve_course(course_dir, config)
    if config is None:
        config = repo / "course_settings" / "canvas.toml"
    cfg = load_config(config)
    # find_orphans() only reads Canvas, so the repo format is checked here.
    repo_format.check_repo_format(repo)

    click.echo(f"Course ID: {cfg.course_id}  ({cfg.base_url})")

    course = get_course(cfg)
    click.echo(f"Course:    {course.name}")
    click.echo()

    orphans = find_orphans(course)
    print_report(orphans, cfg.base_url)


@main.command(name="find-local-orphans")
@_course_dir_argument()
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Also list every referenced file and what refers to it, before the "
    "unreferenced ones.",
)
@_for_each_course
@_handle_cli_errors
def find_local_orphans_cmd(course_dir: str | None, verbose: bool) -> None:
    """Find files in the course repo that nothing else in the repo references.

    Reads the repo on disk only — no Canvas call, no API token needed. Scans
    content files, modules, snippets, quizzes, question banks, the syllabus and
    course_settings.toml for local links, then reports the assets and content
    files with zero inbound references.

    Deliberately conservative: snippets, modules, course settings, question
    banks, quizzes and announcements are never reported (quizzes and
    announcements are still scanned for links they contain), pinned resources count as referenced, and links
    inside inactive course-flag branches still count. See find-canvas-orphans
    for the live-course equivalent.

    With -v, the referenced files and their referrers are listed first, so the
    unreferenced ones end up at the bottom of the output.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory.
    """
    repo, _ = _resolve_course(course_dir)
    click.echo()
    _ensure_pandoc()

    print_local_orphan_report(find_local_orphans(repo), verbose=verbose)


@main.command(name="fix-markdown")
@_course_dir_argument()
@click.option(
    "--apply",
    is_flag=True,
    default=False,
    help="Rewrite the files. Without it, only show what would change.",
)
@_for_each_course
@_handle_cli_errors
def fix_markdown_cmd(course_dir: str | None, apply: bool) -> None:
    """Remove Word and import debris from the course's Markdown files.

    Reads the repo on disk only — no Canvas call, no API token needed. In every
    content, module, snippet, quiz and question-bank file and the syllabus
    (frontmatter and fenced code blocks are never touched), it:

    \b
    - removes Word Online attribute blocks ({.EOP .SCXW123 ccp-props=...}),
      keeping any id and style, and unwraps spans left with no attributes;
    - removes a white text colour from a style with no background, unless
      the text sits inside a span, heading or fenced div that has one (white
      text on Canvas's white page is invisible);
    - removes stray brackets in paragraphs showing the "][" seams earlier
      imports left ("C[heck out our ][Finding Data](url)[ and ]"); brackets
      in inline code, links, images, footnotes, task boxes, reference links
      and styled spans are kept;
    - repairs [Label][https://url]( text ) into [Label](https://url) text;
    - shortens horizontal rules written as long dash lines to ---;
    - flattens stacked list markers ("- - - text", "1.  1.  text");
    - turns Word's empty paragraphs (a line ending in \\ followed by a line
      holding only \\) into a paragraph break, or just removes them inside a
      list item;
    - removes a trailing-backslash line break that ends its paragraph, where
      it draws nothing;
    - moves spaces out of bold/italic markers ("**Scenario: **In" becomes
      "**Scenario:** In", "|** Developed**" becomes "| **Developed**");
    - replaces \\' and \\" with ' and " outside code, attribute blocks, link
      targets, HTML tags and $math$ (they then render as curly quotes);
    - converts every grid table (+----+ borders) to a pipe table, or to an
      HTML table when a cell holds several paragraphs, a list or a heading.
      Cells are found by their | separators, so a table whose columns no
      longer line up is repaired too. A table with merged cells or uneven
      rows is listed and left unchanged.

    import applies the same repairs to newly imported content (it writes
    pipe tables itself).

    It also lists styled text whose colour against its background is below
    WCAG AA contrast (4.5:1; 3:1 in headings), and bold or italic text with a
    word joined onto it ("**Tip:**If", which reads "Tip:If"), checked on the
    cleaned files. It does not change these.

    Without --apply this lists every changed line; --apply writes the files.
    Run update afterwards to upload the changes.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory.
    """
    from .markdown_cleanup import (
        apply_fix_markdown,
        collect_markdown_files,
        plan_fix_markdown,
    )

    repo, _ = _resolve_course(course_dir)
    click.echo()
    plan = plan_fix_markdown(collect_markdown_files(repo))

    for fix in plan.fixes:
        click.secho(str(fix.path.relative_to(repo)), bold=True)
        for line in fix.diff_lines():
            if line.startswith("-"):
                click.secho(f"  {line}", fg="red")
            elif line.startswith("+"):
                click.secho(f"  {line}", fg="green")
            else:
                click.echo(f"  {line}")
        click.echo()
    for path, err in plan.errors:
        click.secho(f"Could not read {path.relative_to(repo)}: {err}", fg="yellow")
    if plan.contrast:
        click.secho(
            f"Low-contrast text ({len(plan.contrast)}, below WCAG AA; not changed):",
            fg="yellow",
            bold=True,
        )
        for path, w in plan.contrast:
            click.echo(
                f"  {path.relative_to(repo)}:{w.line}  {w.ratio:.1f}:1, needs "
                f"{w.required:g}:1  {w.color} on {w.background}  \"{w.text}\""
            )
        click.echo()
    if plan.glued:
        click.secho(
            f"Bold or italic text joined to a word ({len(plan.glued)}; add the "
            "missing space by hand):",
            fg="yellow",
            bold=True,
        )
        for path, g in plan.glued:
            click.echo(f"  {path.relative_to(repo)}:{g.line}  {g.text}")
        click.echo()
    if plan.tables:
        click.secho(
            f"Grid tables not converted ({len(plan.tables)}; convert these by hand):",
            fg="yellow",
            bold=True,
        )
        for path, tw in plan.tables:
            click.echo(f"  {path.relative_to(repo)}:{tw.line}  {tw.reason}")
        click.echo()

    n = len(plan.fixes)
    if not n:
        click.echo(f"Scanned {plan.scanned} Markdown files; nothing to fix.")
        return
    if not apply:
        click.echo(
            f"Scanned {plan.scanned} Markdown files; {n} would change. "
            "Nothing changed. Re-run with --apply to rewrite them."
        )
        return
    apply_fix_markdown(plan)
    click.secho(
        f"Rewrote {n} of {plan.scanned} Markdown files. Run update to upload them.",
        fg="green",
    )


@main.command(name="fix-manifest")
@_course_dir_argument()
@click.option(
    "--config",
    "-c",
    default=None,
    type=_CONFIG_PARAM,
    help="Path to canvas.toml, or a registered course key whose canvas.toml to use (default: <COURSE_DIR>/course_settings/canvas.toml)",
)
@click.option(
    "--clean",
    is_flag=True,
    default=False,
    help="Remove entries whose Canvas item is not in the configured course.",
)
@click.option(
    "--pair-canvas-with-local",
    "pair_titles",
    is_flag=True,
    default=False,
    help=(
        "Add entries for local files that have none, pairing each with the "
        "Canvas item of the same type and title."
    ),
)
@click.option(
    "--force-pair",
    "force_pairs",
    multiple=True,
    metavar="LOCAL_PATH=CANVAS_ID",
    help=(
        "Pair this local file with this Canvas item (a page takes its page ID). "
        "Repeatable. Replaces an existing entry for the file."
    ),
)
@click.option(
    "--apply",
    is_flag=True,
    default=False,
    help="Make the changes. Without it, only report what would change.",
)
@click.option(
    "--yes",
    "-y",
    "assume_yes",
    is_flag=True,
    default=False,
    help="With --clean --apply, skip the confirmation when the manifest records a different course.",
)
@_for_each_course
@_handle_cli_errors
def fix_manifest_cmd(
    course_dir: str | None,
    config: Path | None,
    clean: bool,
    pair_titles: bool,
    force_pairs: tuple[str, ...],
    apply: bool,
    assume_yes: bool,
) -> None:
    """Check the manifest against the course and connect local files to Canvas items.

    --clean checks every manifest entry's Canvas ID against the live course (by
    type) and removes entries that point at something missing: deleted in
    Canvas, belonging to a different course (canvas.toml's course_id was
    changed), or recorded as the wrong type. Files that link to a removed entry
    are marked for re-sync so the next update re-renders their links.

    --pair-canvas-with-local adds an entry for each local file that has none,
    pairing it with the Canvas item of the same type whose title matches
    (ignoring case, whitespace, curly quotes and dashes). Use it after import or
    cp, when the course already holds the content, so update does not create
    duplicates. Files are matched by their path below assets/. Similar but
    unequal titles are listed as --force-pair arguments to copy.

    --force-pair LOCAL_PATH=CANVAS_ID pairs one file with one Canvas item.

    At least one of the three is required. With several, the clean runs first,
    then the forced pairs, then the title matching. Canvas is only read, never
    changed. Without --apply this is a report; --apply edits the manifest and
    records the configured course as the manifest's course.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory.
    """
    if not (clean or pair_titles or force_pairs):
        die("give at least one of --clean, --pair-canvas-with-local, --force-pair.")
    try:
        forced = pair_manifest.parse_force_pairs(force_pairs)
    except pair_manifest.PairError as e:
        die(str(e))
    config_given = config
    repo, config = _resolve_course(course_dir, config)
    if clean:
        _ensure_pandoc()
    if config is None:
        config = repo / "course_settings" / "canvas.toml"
    cfg = load_config(config)

    click.echo(f"Course ID: {cfg.course_id}  ({cfg.base_url})")
    course = get_course(cfg)
    click.echo(f"Course:    {course.name}")

    manifest, manifest_path = load_manifest(repo, cfg)
    stored = manifest_lib.get_course_identity(manifest)
    switching = stored is not None and not manifest_lib.same_course(
        stored, cfg.base_url, cfg.course_id
    )
    pairing = bool(pair_titles or forced)
    if switching and pairing and not clean:
        die(
            f"{manifest_path.name} records course {stored['course_id']} "
            f"('{stored.get('course_name', '')}'), so its Canvas IDs belong to that "
            f"course. Add --clean to remove them before pairing with course "
            f"{cfg.course_id}."
        )

    try:
        listing = list_course(course)
    except requests.exceptions.ConnectionError:
        raise
    except Exception as e:
        die(f"could not list the course's contents on Canvas ({e}); nothing was changed.")

    clean_plan = None
    working = manifest
    if clean:
        clean_plan = plan_clean(manifest, listing.ids, cfg, repo)
        # Pairing sees the manifest as it will be after the clean, in a dry run too.
        working = {k: v for k, v in manifest.items() if k not in clean_plan.removals}

    pair_plan = None
    if pairing:
        local_items, scan_errors = pair_manifest.collect_local_items(repo)
        try:
            pair_plan = pair_manifest.plan_pairing(
                working, listing, local_items, forced, match_titles=pair_titles
            )
        except pair_manifest.PairError as e:
            die(f"{e}\nNothing was changed.")
        pair_plan.scan_errors = scan_errors

    # The suggested command repeats this run's options, then adds the new pairs.
    command_prefix = ["markdown-to-canvas", "fix-manifest"]
    if course_dir is not None:
        command_prefix.append(shlex.quote(course_dir))
    if config_given is not None:
        command_prefix += ["--config", shlex.quote(str(config_given))]
    if clean:
        command_prefix.append("--clean")
    if pair_titles:
        command_prefix.append("--pair-canvas-with-local")
    command_prefix += [f"--force-pair {shlex.quote(v)}" for v in force_pairs]
    command_prefix.append("--apply")

    def report(applied: bool) -> None:
        if clean_plan is not None:
            print_plan(clean_plan, applied=applied)
        if pair_plan is not None:
            pair_manifest.print_plan(pair_plan, applied=applied, command_prefix=command_prefix)

    has_changes = bool(
        (clean_plan is not None and clean_plan.has_changes)
        or (pair_plan is not None and pair_plan.has_changes)
    )
    if not apply:
        report(applied=False)
        click.echo()
        if has_changes or switching or stored is None:
            click.echo(f"Nothing changed. Re-run with --apply to update {manifest_path.name}.")
        return

    if switching and not assume_yes:
        if not sys.stdin.isatty():
            die(
                f"{manifest_path.name} records course {stored['course_id']} "
                f"('{stored.get('course_name', '')}'); re-run with --yes to switch it "
                f"to {cfg.course_id} ('{course.name}')."
            )
        report(applied=False)
        click.echo()
        if not click.confirm(
            f"Switch {manifest_path.name} from course {stored['course_id']} "
            f"('{stored.get('course_name', '')}') to {cfg.course_id} ('{course.name}')?",
            default=False,
        ):
            die("Stopped; nothing was changed.")

    if clean_plan is not None:
        apply_clean(manifest, manifest_path, clean_plan, cfg, course.name)
    if pair_plan is not None:
        pair_manifest.apply_pairing(manifest, pair_plan)
        manifest_lib.set_course_identity(
            manifest, manifest_path, cfg.base_url, cfg.course_id, course.name
        )
    report(applied=True)
    click.echo()
    click.secho(
        f"{manifest_path.name} updated; it now records course {cfg.course_id} "
        f"('{course.name}'). Run update to upload the local files.",
        fg="green",
    )


def _parse_canvas_url(url: str) -> tuple[str, int]:
    """Extract (base_url, course_id) from a Canvas course URL.

    Accepts URLs like ``https://school.instructure.com/courses/12345`` or
    ``https://school.instructure.com/courses/12345/rubrics``.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        raise click.BadParameter(
            f"Not a valid Canvas URL: {url!r}\n"
            "Expected something like https://school.instructure.com/courses/12345"
        )
    parts = parsed.path.strip("/").split("/")
    try:
        idx = parts.index("courses")
        course_id = int(parts[idx + 1])
    except (ValueError, IndexError):
        raise click.BadParameter(
            f"Could not find /courses/<id> in URL: {url!r}\n"
            "Expected something like https://school.instructure.com/courses/12345"
        )
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    return base_url, course_id


def _format_tab_configuration(tab_config: list[dict]) -> str:
    """Format tab_configuration as an inline TOML array of inline tables."""
    lines = ["tab_configuration = ["]
    for entry in tab_config:
        parts = []
        if "label" in entry:
            parts.append(f'label = "{entry["label"]}"')
        parts.append(f'id = "{entry["id"]}"')
        if entry.get("hidden"):
            parts.append("hidden = true")
        lines.append(f"    {{ {', '.join(parts)} }},")
    lines.append("]")
    return "\n".join(lines) + "\n"


@main.command(name="create-tool-aliases", no_args_is_help=True)
@click.argument("course_url")
@_handle_cli_errors
def create_tool_aliases(course_url: str) -> None:
    """Read navigation tabs from a Canvas course and print a tab_configuration block.

    COURSE_URL is any Canvas URL containing /courses/<id>, e.g.
    https://school.instructure.com/courses/12345 or
    https://school.instructure.com/courses/12345/rubrics.

    The API token is read from the CANVAS_API_TOKEN environment variable.

    The output is a TOML tab_configuration block with external-tool labels
    filled in, ready to paste into course_settings/course_settings.toml.
    """
    base_url, course_id = _parse_canvas_url(course_url)
    api_token = os.environ.get("CANVAS_API_TOKEN", "")
    if not api_token:
        die("CANVAS_API_TOKEN environment variable is not set.")

    cfg = Config(base_url=base_url, course_id=course_id, api_token=api_token)

    click.echo(f"Course ID: {cfg.course_id}  ({cfg.base_url})", err=True)

    course = get_course(cfg)
    click.echo(f"Course:    {course.name}", err=True)

    tab_config = read_tab_configuration(course)
    click.echo(_format_tab_configuration(tab_config))


@main.command(name="upgrade")
@_course_dir_argument()
@click.option(
    "--noop",
    "-n",
    is_flag=True,
    default=False,
    help="Show what would change without writing any file.",
)
@_for_each_course
@_handle_cli_errors
def upgrade_cmd(course_dir: str | None, noop: bool) -> None:
    """Upgrade a course repo (and its manifests) to this tool's file format.

    Every other command refuses to run on a repo written for a different
    format version. upgrade applies each migration from the repo's version to
    the tool's, edits course_settings.toml in place (comments and layout are
    kept), records the run in `upgraded_by`, and moves a misplaced
    tab_configuration to the top level. It never contacts Canvas and runs
    whether or not the git working tree is clean.

    Manifests are local files, so run upgrade on every machine that holds one.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory. When the course has no course_settings.toml yet, pass
    its path explicitly.
    """
    repo, _ = _resolve_course(course_dir)
    try:
        run_upgrade(repo, noop=noop)
    except RepoFormatError as e:
        die(str(e))


def _stdin_is_terminal() -> bool:
    return sys.stdin.isatty()


@main.command(name="generate-due-dates")
@_course_dir_argument()
@click.option(
    "--term",
    "term_file",
    default=None,
    shell_complete=complete_term,
    help=(
        "The term file: a path, or a term name (a file in "
        "~/.config/markdown-to-canvas/terms/ without its .toml). Default: the "
        "current_term file named in the course registry."
    ),
)
@click.option(
    "--table",
    "table_name",
    default=None,
    help=(
        "Which table of [relative_due_dates.tables] to use. Default: the table "
        "named `default`."
    ),
)
@click.option(
    "--noop",
    "-n",
    is_flag=True,
    default=False,
    help="Show the changes that would be made, without writing any file.",
)
@click.option("--yes", "-y", "assume_yes", is_flag=True, default=False, help=(
    "Write the changes without asking. Needed when there is no terminal to ask."
))
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="List each item whose dates were kept by dont_reschedule_dates_before.",
)
@_for_each_course
@_handle_cli_errors
def generate_due_dates_cmd(
    course_dir: str | None, term_file: str | None, table_name: str | None, noop: bool,
    assume_yes: bool, verbose: bool,
) -> None:
    """Fill the due_dates table from the relative due dates in course_settings.toml.

    The term file is a TOML file with this term's first and last day, time zone,
    default due time and non-instructional days (`import` writes a commented
    example, course_settings/term_dates.toml). --term names it, as a path or as a
    term name. Without --term, the file named by current_term in the course
    registry (~/.config/markdown-to-canvas/course_registry.toml) is used, as long
    as that term's last day has not passed; otherwise the command stops with an
    error. Each item of the chosen table in
    [relative_due_dates] is turned into absolute unlock_at / due_at / lock_at
    values and written into the matching due_dates entry, or a new one. Other
    keys of an entry, such as only_if, are kept.

    When [relative_due_dates] sets dont_reschedule_dates_before ("YYYY-MM-DD",
    meaning the end of that day, or "YYYY-MM-DD HH:MM", in the term file's time
    zone), each date already in due_dates on or before it is left as it is. An
    entry that this would leave out of order (for example unlocking after it is
    due) is not changed at all, is reported as an error, and makes the command
    exit with status 1. --verbose lists the items whose dates were kept.

    A computed due date before the term's first day or after its last day is an
    error: the command lists every such item and writes nothing. Unlock and lock
    dates are not checked.

    An item with `virtual = true` names a date (for example the start of a week)
    that other items can be relative to. Its date is computed, checked against
    the term, and written to due_dates as a `virtual = true` entry, which date
    placeholders can quote and `update` never sends to Canvas.

    The changes are shown first (real changes in yellow) and nothing is written
    until you confirm; --noop shows them and stops. The command never contacts
    Canvas: run `update` afterwards to send the dates.

    A run that finishes without errors also records last_generated_hash, a
    fingerprint of [relative_due_dates], in that section; with nothing else to
    change it writes only that, without asking. `update` and `publish` warn
    when the section no longer matches it, or when it is missing.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory.
    """
    repo, _ = _resolve_course(course_dir)
    try:
        term_path = resolve_term(term_file) if term_file is not None else current_term()
    except RegistryError as e:
        die(str(e))
    if term_file is None:
        try:
            check_term_not_over(term_path, f"current_term in {registry_path()}")
        except RelativeDueDatesError as e:
            die(str(e))
        click.echo(f"Term file: {term_path}  (current_term in the course registry)")
    try:
        plan = plan_generation(repo, term_path, table_name)
    except (RepoFormatError, RelativeDueDatesError) as e:
        die(str(e))

    for line, is_change in render_plan(plan, verbose=verbose):
        click.secho(line, fg="yellow" if is_change else None)
    for error in [*plan.errors, *plan.placeholder_errors]:
        click.secho(f"  {error}", fg="red")
    for warning in plan.warnings:
        click.echo(f"  {warning}")

    _write_generated_dates(plan, noop, assume_yes)
    problems: list[str] = []
    if plan.errors:
        count = len(plan.errors)
        problems.append(
            f"{count} due_dates entr{'y was' if count == 1 else 'ies were'} left "
            f"unchanged because of the error{'' if count == 1 else 's'} above."
        )
    if plan.placeholder_errors:
        count = len(plan.placeholder_errors)
        problems.append(
            f"{count} date placeholder{' does' if count == 1 else 's do'} not resolve "
            f"against the generated due_dates (see above); `update` will not upload "
            f"the files that contain {'it' if count == 1 else 'them'}."
        )
    if problems:
        die(" ".join(problems))


def _write_generated_dates(plan, noop: bool, assume_yes: bool) -> None:
    """Confirm and write a generate-due-dates plan (the part after printing it)."""
    if not plan.has_changes:
        click.echo(
            "Nothing to change: every date already matches"
            + (" or was kept." if plan.not_rescheduled else ".")
        )
        # due_dates already matches the section: record that, without asking.
        if not noop and plan.clean and not plan.hash_current:
            try:
                record_fingerprint(plan)
            except RelativeDueDatesError as e:
                die(str(e))
            click.echo(
                "Recorded last_generated_hash in [relative_due_dates]; "
                "due_dates already matches."
            )
        return
    if noop:
        click.echo("--noop: no file was written.")
        return
    if not assume_yes:
        if not _stdin_is_terminal():
            die("There is no terminal to confirm on; re-run with --yes to write these changes.")
        if not click.confirm("Write these dates into due_dates?", default=False):
            click.echo("Stopped; nothing was changed.")
            return
    try:
        apply_plan(plan)
    except RelativeDueDatesError as e:
        die(str(e))
    click.secho(
        f"{plan.settings_path.name} updated. Run `update` to send the dates to Canvas.",
        fg="green",
    )


@main.command(name="list-titles")
@_course_dir_argument()
@click.option(
    "--config",
    "-c",
    default=None,
    type=_CONFIG_PARAM,
    help=(
        "Path to canvas.toml, read only for its [course_flags] table "
        "(default: <COURSE_DIR>/course_settings/canvas.toml, if present)."
    ),
)
@_for_each_course
@_handle_cli_errors
def list_titles(course_dir: str | None, config: Path | None) -> None:
    """List all assignments, discussions, and quizzes with their due dates and file paths.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory.
    Items are sorted by due date (earliest first), then items without
    a due date are listed alphabetically by title. --config selects which
    section's course flags apply to due_dates `only_if` entries.
    """
    repo, config = _resolve_course(course_dir, config)
    cfg = _flags_config(repo, config)
    try:
        items = collect_title_items(repo, cfg)  # (due_at, title, path)
    except (ValueError, RepoFormatError) as e:
        die(str(e))

    if not items:
        click.echo("No assignments, discussions, or quizzes found.")
        return

    # Sort: items with due dates first (by date), then items without (alphabetical by title)
    with_dates = [(d, t, p) for d, t, p in items if d]
    without_dates = [(d, t, p) for d, t, p in items if not d]
    with_dates.sort(key=lambda x: x[0])
    without_dates.sort(key=lambda x: x[1].lower())

    # Calculate column widths
    all_sorted = with_dates + without_dates
    max_title = max(len(t) for _, t, _ in all_sorted)
    max_date = 16  # "YYYY-MM-DD HH:MM"

    for due_at, title, path in all_sorted:
        if due_at:
            date_str = _format_concise_date(due_at)
        else:
            date_str = ""
        click.echo(f"{title:<{max_title}}  {date_str:<{max_date}}  {path}")


def _format_concise_date(iso_date: str) -> str:
    """Format an ISO 8601 date string as 'YYYY-MM-DD HH:MM'."""
    try:
        # Strip trailing timezone info for display
        clean = iso_date.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        return dt.strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return iso_date[:16] if len(iso_date) >= 16 else iso_date


def _move_check_commands(
    repo: Path, course_dir: str | None, config_given: Path | None
) -> Commands:
    """How the unrecorded-move check prints its `update`/`prune` commands: the
    course and --config as this run was given them, so they act on the same
    manifest. prune needs a course, so one is always included."""
    commands = Commands(repo)
    parts = [shlex.quote(course_dir) if course_dir is not None else commands.shown(".")]
    if config_given is not None:
        parts += ["--config", shlex.quote(str(config_given))]
    return Commands(repo, " ".join(parts))


@main.command()
@_course_dir_argument()
@click.option(
    "--config",
    "-c",
    default=None,
    type=_CONFIG_PARAM,
    help="Path to canvas.toml, or a registered course key whose canvas.toml to use (default: <COURSE_DIR>/course_settings/canvas.toml)",
)
@click.option(
    "--force-uploads",
    is_flag=True,
    default=False,
    help="Re-upload all files even if unchanged since last sync.",
)
@click.option(
    "--force-overwrite",
    is_flag=True,
    default=False,
    help=(
        "Upload even if Canvas has a newer version. Skips the Canvas timestamp check entirely "
        "(faster; avoids extra API calls)."
    ),
)
@click.option(
    "--target-recursively",
    "-t",
    default=None,
    metavar="FILE[,FILE...]",
    help=(
        "Comma-separated files to sync. Each file and all resources it transitively "
        "references are synced (BFS). Skips the full course sync."
    ),
)
@click.option(
    "--single-target",
    "-s",
    default=None,
    metavar="FILE[,FILE...]",
    help=(
        "Comma-separated files to sync without traversing their references. "
        "Runs after --target-recursively; manifest timestamps updated by -t prevent "
        "redundant re-uploads. Skips the full course sync."
    ),
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Print messages for items that are skipped (up-to-date or newer on Canvas).",
)
@click.option(
    "--check-as-new-course",
    "check_as_new_course",
    is_flag=True,
    default=False,
    help=(
        "Validate the whole repo as if uploading it for the first time to a "
        "brand-new empty Canvas course (broken links, missing rubrics, malformed "
        "frontmatter, ...). Contacts Canvas for nothing and writes nothing "
        "(no Canvas changes, no manifest changes); no API token "
        "needed. Exits nonzero if any problems are found."
    ),
)
@click.option(
    "--ignore-pinned-resources",
    "ignore_pinned_resources",
    is_flag=True,
    default=False,
    help=(
        "With --check-as-new-course: treat every pinned_resources entry as "
        "unpinned for this simulated run, so pinned content is checked too. "
        "Only works with --check-as-new-course."
    ),
)
@click.option(
    "--noop",
    "-n",
    is_flag=True,
    default=False,
    help=(
        "Show what this update would do to the course as it is now, without "
        "doing it: reads Canvas and the manifest, changes nothing in Canvas "
        "and writes no file. Works with -t, -s and the other options. Exits "
        "nonzero if any problems are found."
    ),
)
@click.option(
    "--new",
    "new_paths",
    multiple=True,
    metavar="PATH",
    help=(
        "PATH is a separate item, not a moved copy of the orphaned manifest "
        "entries it matches: forget those entries (their Canvas items stay in "
        "Canvas, untracked) and continue. Repeatable."
    ),
)
@click.option("--yes", "-y", "assume_yes", is_flag=True, default=False, help=_YES_HELP)
@_for_each_course
@_handle_cli_errors
def update(
    course_dir: str | None,
    config: Path | None,
    force_uploads: bool,
    force_overwrite: bool,
    target_recursively: str | None,
    single_target: str | None,
    verbose: bool,
    check_as_new_course: bool,
    ignore_pinned_resources: bool,
    noop: bool,
    new_paths: tuple[str, ...],
    assume_yes: bool,
) -> None:
    """Sync a Markdown course repo to Canvas LMS.

    COURSE_DIR is the course content directory: a path or a registered course
    key. If omitted, the enclosing course is found by walking up from the
    current directory.

    Before changing anything in Canvas, update stops if a file looks like it
    was moved or renamed without `markdown-to-canvas mv` (it has no manifest
    entry but matches an entry whose file is gone), since uploading it would
    create a second Canvas item. Record the move with `mv --after OLD NEW`, or
    pass --new NEW if the file really is a separate item.
    """
    config_given = config
    repo, config = _resolve_course(course_dir, config)
    _ensure_pandoc()
    if ignore_pinned_resources and not check_as_new_course:
        die("--ignore-pinned-resources only works with --check-as-new-course for now.")
    if noop and check_as_new_course:
        die("--noop and --check-as-new-course cannot be combined: --noop checks the course as it is now, --check-as-new-course an empty one.")
    if check_as_new_course and new_paths:
        die("--check-as-new-course ignores the manifest, so there are no orphaned entries for --new to forget; drop --new.")
    if check_as_new_course and (target_recursively or single_target):
        die("--check-as-new-course always checks the whole repo; it cannot be combined with -t/--target-recursively or -s/--single-target.")
    if check_as_new_course and (force_uploads or force_overwrite):
        die("--check-as-new-course already treats every file as new and never consults Canvas; drop --force-uploads/--force-overwrite.")
    if config is None:
        config = repo / "course_settings" / "canvas.toml"
    cfg = load_config(config, require_token=not check_as_new_course)
    # Before get_course(), so an invalid virtual due_dates entry stops the run
    # before any Canvas request. run_sync checks again for library callers.
    try:
        check_virtual_due_dates(load_due_dates(repo), repo, load_ignore_matcher(repo))
    except ValueError as e:
        die(str(e))

    click.echo(f"Course ID: {cfg.course_id}  ({cfg.base_url})")

    if check_as_new_course:
        had_errors = run_sync(
            cfg, repo, verbose=verbose, mode="new_course",
            ignore_pinned=ignore_pinned_resources,
        )
        if had_errors:
            click.secho(
                "Check complete; please fix the problems listed above.", fg="yellow"
            )
            print_relative_due_dates_warning(repo)
            sys.exit(1)
        click.secho("Check successful — no problems found (nothing uploaded)", fg="green")
        print_relative_due_dates_warning(repo)
        return

    course = get_course(cfg)
    click.echo(f"Course:    {course.name}")
    _guard_course(repo, cfg, course, assume_yes, noop=noop)
    commands = _move_check_commands(repo, course_dir, config_given)
    mode = "noop" if noop else "real"
    url_label, url_label_note = _url_label(course_dir, repo, config)

    if target_recursively or single_target:
        recursive_list = (
            [p.strip() for p in target_recursively.split(",") if p.strip()]
            if target_recursively
            else []
        )
        single_list = (
            [p.strip() for p in single_target.split(",") if p.strip()]
            if single_target
            else []
        )
        had_errors = run_targeted_sync(
            cfg, repo, recursive_list, single_list, force_uploads, force_overwrite,
            verbose=verbose, new_paths=new_paths, commands=commands, mode=mode,
            url_label=url_label, url_label_note=url_label_note,
        )
    else:
        had_errors = run_sync(
            cfg, repo, force_uploads=force_uploads, force_overwrite=force_overwrite,
            verbose=verbose, new_paths=new_paths, commands=commands, mode=mode,
            url_label=url_label, url_label_note=url_label_note,
        )

    if noop:
        if had_errors:
            click.secho(
                "Noop complete; please check the problems listed above. Nothing was changed.",
                fg="yellow",
            )
            print_relative_due_dates_warning(repo)
            sys.exit(1)
        click.secho("Noop complete; no problems found. Nothing was changed.", fg="green")
        print_relative_due_dates_warning(repo)
        return
    if had_errors:
        click.secho(
            "Update complete; please check errors listed above.", fg="yellow"
        )
    else:
        click.secho("Update successful", fg="green")
    print_relative_due_dates_warning(repo)
