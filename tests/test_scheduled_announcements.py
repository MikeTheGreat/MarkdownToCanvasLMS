"""Scheduled announcements: relative posting dates, due_dates entries, and how
`update` applies them without posting early or late by accident."""
from __future__ import annotations

import tomllib
from datetime import date, time
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from canvasapi.exceptions import BadRequest

from markdown_to_canvas import canvas_api, date_placeholders, dryrun
from markdown_to_canvas import generate_due_dates as gd
from markdown_to_canvas import imscc_import
from markdown_to_canvas import manifest as manifest_lib
from markdown_to_canvas import publish
from markdown_to_canvas import relative_dates as rd
from markdown_to_canvas import repo_format as rf
from markdown_to_canvas import sync as sync_module
from markdown_to_canvas.config import Config
from markdown_to_canvas.cp import build_copy_plan
from markdown_to_canvas.mv import run_mv
from markdown_to_canvas.relative_dates import RelativeDueDatesError
from tests.conftest import make_current

TERM_TEXT = """\
first_day = 2026-09-30
last_day = 2026-12-18
time_zone = "America/Los_Angeles"
default_due_time = "23:59"
"""

KEY = "announcements/reminder.md"
FUTURE = "2099-11-03T08:00:00-08:00"
LATER = "2099-11-10T08:00:00-08:00"
PAST = "2000-01-01T08:00:00-08:00"


def _term() -> rd.Term:
    return rd.Term(
        date(2026, 9, 30), date(2026, 12, 18), ZoneInfo("America/Los_Angeles"), time(23, 59), {}
    )


def _item(name, anchor="START_OF_QUARTER", offsets=(), anchor_name=None, **extra) -> dict:
    row = {"name": name, "relative_to": {"type": anchor}, "offsets": list(offsets)}
    if anchor_name:
        row["relative_to"]["assignment_name"] = anchor_name
    row.update(extra)
    return row


def _ann(name, anchor="START_OF_QUARTER", offsets=(), anchor_name=None, **extra) -> dict:
    return _item(name, anchor, offsets, anchor_name, type="announcement", **extra)


def _table(items, **section) -> rd.RelativeTable:
    settings = {**section, "tables": {"default": {"items": items}}}
    return rd.load_tables({"relative_due_dates": settings})["default"]


def _calc(items, **section) -> dict[tuple[str, str | None], rd.ComputedDates]:
    result = rd.calculate(_table(items, **section), _term())
    return {(d.name, d.type): d for d in result.dates}


# --- relative tables ----------------------------------------------------------


def test_reminder_counts_from_another_item():
    dates = _calc([
        _item("Midterm") | {"relative_to": {"type": "ABSOLUTE_DATE", "date": "2026-11-10"}},
        _ann("Reminder", "ASSIGNMENT", ["-7 CALENDAR_DAY"], "Midterm"),
    ])
    reminder = dates[("Reminder", "announcement")]
    assert reminder.due_at == "2026-11-03T23:59:00-08:00"
    assert (reminder.unlock_at, reminder.lock_at) == ("", "KEEP")


@pytest.mark.parametrize("extra, word", [
    ({"unlock_offset": "NONE"}, "unlock_offset"),
    ({"reply_to_topic_offsets": ["-1 CALENDAR_DAY"]}, "reply_to_topic_offsets"),
    ({"virtual": True}, "virtual item"),
    ({"relative_to": {"type": "NO_DUE_DATE"}}, "NO_DUE_DATE"),
])
def test_keys_an_announcement_item_may_not_have(extra, word):
    with pytest.raises(RelativeDueDatesError, match=word) as exc:
        _table([_ann("Hello", **extra)])
    assert "Hello" in str(exc.value)


def test_shares_a_name_with_graded_item_and_anchor_prefers_the_graded_one():
    dates = _calc([
        _ann("Midterm", "ASSIGNMENT", ["-7 CALENDAR_DAY"], "Midterm"),
        _item("Midterm", offsets=["+20 CALENDAR_DAY"]),
        _item("After", "ASSIGNMENT", ["+1 CALENDAR_DAY"], "Midterm"),
    ])
    assert dates[("Midterm", "announcement")].due_at.startswith("2026-10-13")
    assert dates[("After", None)].due_at.startswith("2026-10-21")


def test_two_announcement_items_of_one_name_are_an_error():
    with pytest.raises(RelativeDueDatesError, match="more than one item"):
        _table([_ann("A"), _ann("A")])


@pytest.mark.parametrize("offsets, expected", [([], "T08:00"), (["17:00 ABS_TIME"], "T17:00")])
def test_posting_time(offsets, expected):
    dates = _calc([_ann("A", offsets=offsets), _item("G")], default_post_time="08:00")
    assert expected in dates[("A", "announcement")].due_at
    assert "T23:59" in dates[("G", None)].due_at


def test_table_post_time_wins():
    section = {
        "default_post_time": "08:00",
        "tables": {"default": {"default_post_time": "09:30", "items": [_ann("A")]}},
    }
    table = rd.load_tables({"relative_due_dates": section})["default"]
    assert "T09:30" in rd.calculate(table, _term()).dates[0].due_at


def test_lock_comes_only_from_its_own_rule():
    dates = _calc(
        [_ann("A"), _ann("B", lock_offset="+2 CALENDAR_DAY")],
        lock_relative_default="+7 CALENDAR_DAY",
        clamp_lock_at_to_last_day_of_term=True,
        default_lock_time="23:59",
        default_post_time="08:00",
    )
    assert dates[("A", "announcement")].lock_at == "KEEP"
    assert dates[("B", "announcement")].lock_at == "2026-10-02T23:59:00-07:00"


def test_lock_before_posting_is_an_error():
    with pytest.raises(RelativeDueDatesError, match="'A'"):
        _calc([_ann("A", lock_offset="-1 CALENDAR_DAY")])


def test_term_range():
    dates = _calc([_ann("Welcome", offsets=["-3 CALENDAR_DAY"])])
    assert dates[("Welcome", "announcement")].due_at.startswith("2026-09-27")
    with pytest.raises(RelativeDueDatesError, match="posts on 2027"):
        _calc([_ann("Late", offsets=["+100 CALENDAR_DAY"])])


# --- generate-due-dates -------------------------------------------------------

SETTINGS = """\
title = "Course"

due_dates = [
    { name = "Midterm", due_at = "NONE", unlock_at = "KEEP", lock_at = "KEEP" },
]

[relative_due_dates]
default_post_time = "08:00"

[relative_due_dates.tables.default]
items = [
    { name = "Midterm", relative_to = { type = "START_OF_QUARTER" }, offsets = ["+30 CALENDAR_DAY"] },
    { name = "Midterm", type = "announcement", relative_to = { type = "ASSIGNMENT", assignment_name = "Midterm" }, offsets = ["-7 CALENDAR_DAY"] },
]
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _announcement(root: Path, title="Reminder", published=True, extra="") -> None:
    _write(
        root / KEY,
        f"---\ntitle: {title}\npublished: {str(published).lower()}\n{extra}---\n\nSoon.\n",
    )


def _repo(tmp_path: Path, settings: str = "") -> Path:
    root = tmp_path / "course"
    _write(root / "course_settings" / "course_settings.toml", settings)
    make_current(root)
    return root


def _gen_repo(tmp_path: Path, settings: str = SETTINGS) -> tuple[Path, Path]:
    root = _repo(tmp_path, settings)
    _write(root / "assignments" / "m.md", "---\ntitle: Midterm\n---\n\nHi\n")
    _announcement(root, "Midterm")
    term = tmp_path / "term.toml"
    term.write_text(TERM_TEXT)
    return root, term


def _entries(root: Path) -> list[dict]:
    return tomllib.loads((root / "course_settings" / "course_settings.toml").read_text())[
        "due_dates"
    ]


def test_generate_writes_a_new_announcement_entry(tmp_path):
    root, term = _gen_repo(tmp_path)
    plan = gd.plan_generation(root, term)
    assert not plan.warnings
    gd.apply_plan(plan)
    graded, announcement = _entries(root)
    assert "delayed_post_at" not in graded
    assert announcement == {
        "name": "Midterm", "type": "announcement",
        "delayed_post_at": "2026-10-23T08:00:00-07:00", "lock_at": "KEEP",
    }
    assert [c.kind for c in gd.plan_generation(root, term).changes] == ["unchanged", "unchanged"]


def test_generate_cutoff_and_order_apply_to_announcement_fields(tmp_path):
    settings = SETTINGS.replace(
        'default_post_time = "08:00"',
        'default_post_time = "08:00"\ndont_reschedule_dates_before = "2026-10-10"',
    ).replace(
        "due_dates = [",
        'due_dates = [\n    { name = "Midterm", type = "announcement", '
        'delayed_post_at = "2026-10-05T08:00:00-07:00", lock_at = "KEEP" },',
    )
    root, term = _gen_repo(tmp_path, settings)
    plan = gd.plan_generation(root, term)
    change = next(c for c in plan.changes if c.type == "announcement")
    assert "delayed_post_at" in change.kept and change.kind == "unchanged"


def test_generate_warns_about_an_item_with_no_announcement(tmp_path):
    root, term = _gen_repo(tmp_path)
    (root / KEY).unlink()
    _write(root / "announcements" / "other.md", "---\ntitle: Other\n---\n\nHi\n")
    warnings = gd.plan_generation(root, term).warnings
    assert warnings == [
        "WARNING: 'Midterm' (type=announcement) is in relative table 'default' "
        "but matches no announcement"
    ]


# --- update -------------------------------------------------------------------


class FakeCanvas(dryrun.DryRunCanvas):
    """Records announcement calls; ``topics`` holds each topic's delayed_post_at.

    Stands in for the whole canvas_api module, so it needs its constant too.
    """

    ANNOUNCEMENT_SETTABLE_FIELDS = canvas_api.ANNOUNCEMENT_SETTABLE_FIELDS

    def __init__(self) -> None:
        super().__init__()
        self.uploads: list[dict] = []
        self.date_updates: list[dict] = []
        self.topics: dict[int, str | None] = {}

    def get_course(self, config):
        return dryrun.DryRunCourse()

    def create_or_update_announcement(self, course, canvas_id, title, body, **kwargs):
        result = super().create_or_update_announcement(course, canvas_id, title, body, **kwargs)
        self.uploads.append(kwargs)
        self.topics[result["canvas_id"]] = kwargs.get(
            "delayed_post_at", self.topics.get(result["canvas_id"])
        )
        return result

    def get_announcement_state(self, course, canvas_id):
        if canvas_id not in self.topics:
            return None
        return {"delayed_post_at": self.topics[canvas_id]}

    def update_dates(self, course, canvas_type, canvas_id, date_fields):
        assert canvas_type == "announcement"
        self.date_updates.append(date_fields)
        return {}


@pytest.fixture
def canvas(monkeypatch) -> FakeCanvas:
    fake = FakeCanvas()
    monkeypatch.setattr(sync_module, "capi", fake)
    return fake


def _config(root: Path) -> Config:
    return Config(
        base_url="https://school.instructure.com", course_id=999, api_token="t",
        config_path=root / "course_settings" / "canvas.toml",
    )


def _settings(root: Path, post: str | None, lock="KEEP", item=True) -> None:
    text = ""
    if post is not None:
        text += (
            'due_dates = [{ name = "Reminder", type = "announcement", '
            f'delayed_post_at = "{post}", lock_at = "{lock}" }}]\n'
        )
    if item:
        text += (
            "[relative_due_dates.tables.default]\nitems = [{ name = \"Reminder\", "
            'type = "announcement", relative_to = { type = "START_OF_QUARTER" } }]\n'
        )
    path = root / "course_settings" / "course_settings.toml"
    path.write_text(f"format_version = {rf.FORMAT_VERSION}\n{text}")


def _sync(root: Path, **kwargs) -> bool:
    return sync_module.run_sync(_config(root), root, **kwargs)


def _entry(root: Path) -> dict | None:
    path = manifest_lib.manifest_path_for(root, _config(root).config_path)
    return tomllib.loads(path.read_text()).get(KEY) if path.exists() else None


@pytest.fixture
def root(tmp_path) -> Path:
    course = _repo(tmp_path)
    _announcement(course)
    return course


def test_scheduled_upload_overrides_frontmatter(root, canvas):
    _announcement(root, extra=f"delayed_post_at: '{PAST}'\nlock_at: '{PAST}'\n")
    _settings(root, FUTURE, lock=LATER)
    assert _sync(root) is False
    assert canvas.uploads[0]["delayed_post_at"] == FUTURE
    assert canvas.uploads[0]["lock_at"] == LATER
    assert _entry(root)["resolved_dates"] == {"delayed_post_at": FUTURE, "lock_at": LATER}
    assert canvas.date_updates == []


def test_unpublished_is_still_not_sent(root, canvas):
    _announcement(root, published=False)
    _settings(root, FUTURE)
    assert _sync(root) is False
    assert canvas.uploads == []


@pytest.mark.parametrize("value", ["NONE", "KEEP", "2099-11-03T08:00:00"])
def test_posting_date_needs_an_offset(root, canvas, value, capsys):
    _settings(root, value)
    assert _sync(root) is True
    assert canvas.uploads == []
    assert "due_dates entry 'Reminder'" in capsys.readouterr().out


@pytest.mark.parametrize("force", [False, True])
def test_passed_time_is_not_first_posted(root, canvas, capsys, force):
    _settings(root, PAST)
    assert _sync(root, force_uploads=force) is False
    assert canvas.uploads == [] and _entry(root) is None
    out = capsys.readouterr().out
    assert f"WARNING: {KEY}: its posting time ({PAST}) has passed" in out


@pytest.mark.parametrize("post", [PAST, None])
def test_guards_apply_to_targeted_runs(root, canvas, post):
    _settings(root, post)
    sync_module.run_targeted_sync(_config(root), root, [], [str(root / KEY)])
    sync_module.run_targeted_sync(_config(root), root, [str(root / KEY)], [])
    assert canvas.uploads == []


def test_missing_entry_blocks_the_first_post(root, canvas, capsys):
    _settings(root, None)
    assert _sync(root) is True
    assert canvas.uploads == []
    assert "run generate-due-dates" in capsys.readouterr().out.replace("\n", " ")


def test_without_a_relative_item_behaviour_is_unchanged(root, canvas):
    _announcement(root, extra=f"delayed_post_at: '{PAST}'\n")
    _settings(root, None, item=False)
    assert _sync(root) is False
    assert canvas.uploads == [{"delayed_post_at": PAST}]


def test_noop_reports_the_same_decision(root, mocker, capsys):
    course = dryrun.DryRunCourse()
    mocker.patch.object(canvas_api, "get_course", return_value=course)
    mocker.patch.object(canvas_api, "get_assignment_group_ids", return_value={})
    mocker.patch.object(canvas_api, "get_rubric_ids", return_value={})
    mocker.patch.object(dryrun, "block_writes")
    _settings(root, PAST)
    sync_module.run_sync(_config(root), root, mode="noop")
    out = capsys.readouterr().out
    assert "has passed, so it is not posted" in out
    assert f"Would upload: {KEY}" not in out


def test_changed_entry_is_applied_by_the_dates_only_pass(root, canvas):
    _settings(root, FUTURE)
    _sync(root)
    _settings(root, LATER, lock="NONE")
    assert _sync(root) is False
    assert canvas.date_updates == [{"delayed_post_at": LATER, "lock_at": ""}]
    assert _entry(root)["resolved_dates"]["delayed_post_at"] == LATER
    _sync(root)
    assert len(canvas.date_updates) == 1


def test_posted_announcement_is_never_moved(root, canvas, capsys):
    _settings(root, FUTURE)
    _sync(root)
    canvas.topics = {k: PAST for k in canvas.topics}  # it has posted
    _settings(root, LATER, lock=LATER)
    capsys.readouterr()
    assert _sync(root) is False
    assert canvas.date_updates == [{"lock_at": LATER}]
    assert f"NOTICE: {KEY}: this announcement is already posted" in capsys.readouterr().out
    _sync(root, force_uploads=True)
    assert "delayed_post_at" not in canvas.uploads[-1]
    assert "already posted" not in capsys.readouterr().out


def test_posted_announcement_keeps_its_date_on_reupload(root, canvas):
    _announcement(root, extra=f"delayed_post_at: '{LATER}'\n")
    _settings(root, None, item=False)
    _sync(root)
    canvas.topics = {k: None for k in canvas.topics}  # posted by hand in Canvas
    _sync(root, force_uploads=True)
    assert "delayed_post_at" not in canvas.uploads[-1]


def test_deleted_on_canvas_is_guarded_like_a_new_one(root, canvas):
    _settings(root, FUTURE)
    _sync(root)
    canvas.topics.clear()
    _settings(root, PAST)
    _sync(root, force_uploads=True)
    assert len(canvas.uploads) == 1


def test_coverage_warns_only_about_unmatched_entries(root, canvas, capsys):
    _settings(root, FUTURE)
    _write(root / "announcements" / "free.md", "---\ntitle: Free\n---\n\nHi\n")
    _sync(root)
    out = capsys.readouterr().out
    assert "did not match any content file" not in out
    assert "no entry in the centralized" not in out
    (root / KEY).unlink()
    sync_module._check_due_dates_coverage(_entries(root), root)
    assert "'Reminder' (type=announcement) did not match" in capsys.readouterr().out


def test_untyped_entry_never_matches_an_announcement():
    entry = {"name": "A", "due_at": "NONE"}
    assert sync_module.find_due_date_override([entry], "A", "announcement") is None
    typed = {"name": "A", "type": "announcement"}
    assert sync_module.find_due_date_override([typed], "A", "assignment") is None


def test_rejected_create_is_not_retried_without_the_posting_date(capsys):
    course = MagicMock()
    course.create_discussion_topic.side_effect = BadRequest("invalid availability dates")
    with pytest.raises(BadRequest):
        canvas_api.create_or_update_announcement(course, None, "T", "b", delayed_post_at=FUTURE)
    for call in course.create_discussion_topic.call_args_list:
        assert call.kwargs["delayed_post_at"] == FUTURE


def test_update_dates_sends_top_level_fields():
    course = MagicMock()
    canvas_api.update_dates(course, "announcement", 5, {"delayed_post_at": FUTURE})
    course.get_discussion_topic.return_value.update.assert_called_once_with(delayed_post_at=FUTURE)


# --- other commands -----------------------------------------------------------


def test_placeholder_resolves_to_the_quiz_not_the_announcement():
    quiz = {"name": "Midterm", "type": "quiz"}
    announcement = {"name": "Midterm", "type": "announcement"}
    for kind in (None, "quiz"):
        assert date_placeholders.find_entry([announcement, quiz], "Midterm", kind) is quiz
    with pytest.raises(date_placeholders.PlaceholderError, match="no due_dates entry"):
        date_placeholders.find_entry([announcement], "Midterm", None)


def test_list_titles_lists_announcements_that_have_an_entry(root):
    _settings(root, FUTURE)
    _write(root / "announcements" / "free.md", "---\ntitle: Free\n---\n\nHi\n")
    assert sync_module.collect_title_items(root) == [(FUTURE, "Reminder", KEY)]


def test_cp_warns_that_dates_were_not_copied(root, tmp_path):
    _settings(root, FUTURE)
    dest = _repo(tmp_path / "other")
    warnings = build_copy_plan([root / KEY], dest).warnings
    assert any(
        "dates for 'Reminder'" in w and "due_dates and relative_due_dates" in w for w in warnings
    )


def test_publish_tolerates_announcement_entries(root, tmp_path, monkeypatch, capsys):
    # mkdocs may not be installed; the build itself is not under test.
    monkeypatch.setattr(publish.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(publish.subprocess, "run", lambda cmd, **kw: None)
    _settings(root, FUTURE, item=False)
    publish.run_publish(root, tmp_path / "site")
    out = capsys.readouterr().out
    assert "ERROR" not in out and "WARNING" not in out


def test_mv_keeps_the_announcements_dates_matched(root, canvas):
    _settings(root, FUTURE)
    _sync(root)
    settings = root / "course_settings" / "course_settings.toml"
    before = settings.read_bytes()
    run_mv(root / KEY, root / "announcements" / "renamed.md")
    assert settings.read_bytes() == before
    _settings(root, LATER)
    _sync(root)
    assert canvas.date_updates[-1] == {"delayed_post_at": LATER}


# --- format version and import ------------------------------------------------


def test_migration_16_to_17(tmp_path, capsys):
    path = tmp_path / "course_settings" / "course_settings.toml"
    _write(path, 'format_version = 16\n[relative_due_dates]\ndefault_lock_time = "23:59"\n')
    manifest = tmp_path / ".manifest-canvas.toml"
    manifest.write_text("[_repo_format]\nformat_version = 16\n")
    before = tomllib.loads(path.read_text())
    rf.run_upgrade(tmp_path, noop=True)
    assert tomllib.loads(path.read_text()) == before
    rf.run_upgrade(tmp_path)
    after = tomllib.loads(path.read_text())
    assert after["relative_due_dates"] == before["relative_due_dates"]
    assert after["format_version"] == 17
    assert '# default_post_time = "08:00"' in path.read_text()
    assert tomllib.loads(manifest.read_text())["_repo_format"] == {"format_version": 17}


def test_version_16_tool_refuses_a_version_17_repo(tmp_path, monkeypatch):
    _write(tmp_path / "course_settings" / "course_settings.toml", "format_version = 17\n")
    monkeypatch.setattr(rf, "FORMAT_VERSION", 16)
    with pytest.raises(rf.RepoFormatError, match="Update markdown-to-canvas"):
        rf.check_repo_format(tmp_path)


def test_import_scaffolding_mentions_announcements():
    import tomlkit

    doc = tomlkit.document()
    doc.add("relative_due_dates", imscc_import._relative_due_dates_section())
    text = tomlkit.dumps(doc)
    assert '# default_post_time = "08:00"' in text
    assert 'type = "announcement"' in text
    assert "default_post_time" not in tomllib.loads(text)["relative_due_dates"]
