"""Canvas URL comments written by `update` (record_canvas_urls).

A real run goes to dryrun.DryRunCanvas (an in-memory course), as in
test_update_noop._sync_for_real, so the manifest and the files change for
real while Canvas is never contacted.
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

from markdown_to_canvas import dryrun
from markdown_to_canvas import manifest as manifest_lib
from markdown_to_canvas import sync as sync_module
from markdown_to_canvas.config import Config
from markdown_to_canvas.ignore import load_ignore_matcher
from markdown_to_canvas.sync import compute_settings_section_hashes, run_sync, run_targeted_sync
from markdown_to_canvas.url_comments import entry_url, format_url_line, record_urls
from tests.conftest import make_current

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://school.instructure.com"
CID = 999


def _config(root: Path) -> Config:
    return Config(
        base_url=BASE, course_id=CID, api_token="t",
        config_path=root / "course_settings" / "canvas.toml",
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "course"
    shutil.copytree(FIXTURES, r, ignore=shutil.ignore_patterns(".manifest-canvas.toml"))
    make_current(r)
    # Every file older than any last_synced this test will write.
    past = time.time() - 3600
    for path in r.rglob("*"):
        if path.is_file():
            os.utime(path, (past, past))
    return r


@pytest.fixture
def fake(monkeypatch):
    canvas = dryrun.DryRunCanvas()
    canvas.get_course = lambda config: dryrun.DryRunCourse()
    monkeypatch.setattr(sync_module, "capi", canvas)
    return canvas


def _manifest(root: Path) -> dict:
    return manifest_lib.load(manifest_lib.manifest_path_for(root, _config(root).config_path))


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file() and not p.name.startswith(".manifest")
    }


def _url_line_for(root: Path, key: str, label: str = "OL3") -> str:
    entry = _manifest(root)[key]
    return format_url_line(label, entry_url(entry, BASE, CID))


# ---------------------------------------------------------------------------
# URLs per type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry, url",
    [
        ({"canvas_type": "page", "canvas_id": 5, "canvas_url": "week-1"}, "/pages/week-1"),
        ({"canvas_type": "assignment", "canvas_id": 5}, "/assignments/5"),
        ({"canvas_type": "discussion", "canvas_id": 5}, "/discussion_topics/5"),
        ({"canvas_type": "announcement", "canvas_id": 5}, "/discussion_topics/5"),
        ({"canvas_type": "quiz", "canvas_id": 5}, "/quizzes/5"),
        ({"canvas_type": "module", "canvas_id": 5}, "/modules#module_5"),
        ({"canvas_type": "syllabus", "canvas_id": CID}, "/assignments/syllabus"),
    ],
)
def test_entry_url_per_type(entry, url):
    assert entry_url(entry, BASE, CID) == f"{BASE}/courses/{CID}{url}"


@pytest.mark.parametrize(
    "entry",
    [
        {"canvas_type": "file", "canvas_id": 5, "canvas_url": "x"},
        {"canvas_type": "page", "canvas_id": 5},
        {"canvas_type": "assignment", "canvas_id": -3},
        {"canvas_type": "module_order", "canvas_id": 0},
    ],
)
def test_entry_url_none(entry):
    assert entry_url(entry, BASE, CID) is None


# ---------------------------------------------------------------------------
# Full update
# ---------------------------------------------------------------------------


def test_full_update_writes_lines_for_content_and_keeps_mtimes(root, fake, capsys):
    before = _snapshot(root)
    assert run_sync(_config(root), root, url_label="OL3") is False
    after = _snapshot(root)
    manifest = _manifest(root)

    for key in ("pages/syllabus.md", "assignments/week1.md",
                "discussions/week1-intro.md", "modules/week-1.md"):
        lines = after[key][0].decode().split("\n")
        assert lines[0] == "---" and lines[1].startswith("title:"), key
        assert lines[2] == _url_line_for(root, key), key
        # The write restored the mtime, so the file is not stale.
        assert after[key][1] == before[key][1], key
        assert not manifest_lib.needs_sync(manifest, key, root / key), key

    for key in after:
        if key.startswith(("assets/", "snippets/", "question_banks/")) or "/questions/" in key:
            assert after[key] == before[key], key
    assert "Recorded Canvas URLs for OL3 in" in capsys.readouterr().out


def test_second_full_update_uploads_nothing_and_writes_nothing(root, fake, monkeypatch):
    assert run_sync(_config(root), root, url_label="OL3") is False
    snap = _snapshot(root)
    calls = []
    for name in ("create_or_update_page", "create_or_update_assignment",
                 "create_or_update_discussion", "create_or_update_module"):
        if hasattr(fake, name):
            original = getattr(fake, name)
            monkeypatch.setattr(
                fake, name,
                lambda *a, _n=name, _o=original, **k: (calls.append(_n), _o(*a, **k))[1],
            )
    assert run_sync(_config(root), root, url_label="OL3") is False
    assert calls == []
    assert _snapshot(root) == snap


def test_second_section_line_added_in_sorted_order(root, fake):
    run_sync(_config(root), root, url_label="OL4")
    run_sync(_config(root), root, url_label="OL3")
    text = (root / "assignments/week1.md").read_text()
    lines = text.split("\n")
    assert lines[1].startswith("title:")
    assert lines[2].startswith("    # URL for OL3: ")
    assert lines[3].startswith("    # URL for OL4: ")


def test_no_label_writes_nothing_and_prints_the_note(root, fake, capsys):
    before = _snapshot(root)
    run_sync(_config(root), root, url_label=None, url_label_note="no entry matches")
    assert {k: v[0] for k, v in _snapshot(root).items()} == {k: v[0] for k, v in before.items()}
    assert "NOTICE: Canvas URL comments not recorded: no entry matches" in capsys.readouterr().out


def test_setting_false_writes_nothing(root, fake, capsys):
    settings = root / "course_settings" / "course_settings.toml"
    settings.write_text(settings.read_text() + "\nrecord_canvas_urls = false\n")
    before = _snapshot(root)
    run_sync(_config(root), root, url_label=None, url_label_note="no entry matches")
    after = _snapshot(root)
    assert {k: v[0] for k, v in after.items() if not k.startswith("course_settings/")} == {
        k: v[0] for k, v in before.items() if not k.startswith("course_settings/")
    }
    assert "NOTICE" not in capsys.readouterr().out


def test_bad_setting_stops_before_canvas(root, fake, monkeypatch):
    settings = root / "course_settings" / "course_settings.toml"
    settings.write_text(settings.read_text() + '\nrecord_canvas_urls = "yes"\n')
    monkeypatch.setattr(
        sync_module, "check_unrecorded_moves",
        lambda *a, **k: pytest.fail("reached the move check"),
    )
    with pytest.raises(ValueError, match="record_canvas_urls"):
        run_sync(_config(root), root, url_label="OL3")
    with pytest.raises(ValueError, match="record_canvas_urls"):
        run_targeted_sync(_config(root), root, [], ["pages/syllabus.md"], url_label="OL3")


def test_setting_is_not_course_metadata():
    a = compute_settings_section_hashes({"title": "X"})
    b = compute_settings_section_hashes({"title": "X", "record_canvas_urls": False})
    assert a["metadata"] == b["metadata"]


def test_new_course_mode_writes_nothing(root):
    before = _snapshot(root)
    run_sync(_config(root), root, mode="new_course", url_label="OL3")
    assert _snapshot(root) == before


def test_canvasignored_file_gets_no_line(root, fake):
    run_sync(_config(root), root, url_label="OL3")
    (root / ".canvasignore").write_text("discussions/\n")
    (root / "discussions/week1-intro.md").write_text("---\ntitle: T\n---\nx\n")
    os.utime(root / "discussions/week1-intro.md", (0, 0))
    run_sync(_config(root), root, url_label="OL4")
    assert "OL4" not in (root / "discussions/week1-intro.md").read_text()
    assert "OL4" in (root / "assignments/week1.md").read_text()


# ---------------------------------------------------------------------------
# Targeted update
# ---------------------------------------------------------------------------


def test_targeted_update_writes_only_its_targets(root, fake):
    run_sync(_config(root), root, url_label="OL3")
    run_targeted_sync(
        _config(root), root, [], [str(root / "pages/syllabus.md")], url_label="OL4"
    )
    assert "URL for OL4" in (root / "pages/syllabus.md").read_text()
    assert "URL for OL4" not in (root / "assignments/week1.md").read_text()


# ---------------------------------------------------------------------------
# Other sections' manifests (record_urls directly)
# ---------------------------------------------------------------------------


def _one_page_repo(tmp_path: Path, mtime: float) -> tuple[Path, dict]:
    repo = tmp_path / "r"
    (repo / "pages").mkdir(parents=True)
    page = repo / "pages" / "week-1.md"
    page.write_text("---\ntitle: Week 1\n---\nBody\n")
    os.utime(page, (mtime, mtime))
    manifest = {"pages/week-1.md": {"canvas_id": 1, "canvas_type": "page", "canvas_url": "week-1"}}
    return repo, manifest


def _stamp(when: float) -> dict:
    from datetime import datetime, timezone

    return {
        "pages/week-1.md": {
            "canvas_id": 2, "canvas_type": "page", "canvas_url": "week-1",
            "last_synced": datetime.fromtimestamp(when, tz=timezone.utc).isoformat(),
        }
    }


def test_other_section_stays_current(tmp_path):
    now = time.time()
    repo, manifest = _one_page_repo(tmp_path, now - 100)
    other = _stamp(now - 50)  # OL4 synced after the last edit
    record_urls(repo, manifest, BASE, CID, "OL3", None, load_ignore_matcher(repo))
    page = repo / "pages" / "week-1.md"
    assert "URL for OL3" in page.read_text()
    assert not manifest_lib.needs_sync(other, "pages/week-1.md", page)


def test_real_edit_stays_stale_for_other_section(tmp_path):
    now = time.time()
    repo, manifest = _one_page_repo(tmp_path, now - 10)
    other = _stamp(now - 50)  # OL4 synced before the last edit
    record_urls(repo, manifest, BASE, CID, "OL3", None, load_ignore_matcher(repo))
    page = repo / "pages" / "week-1.md"
    assert "URL for OL3" in page.read_text()
    assert manifest_lib.needs_sync(other, "pages/week-1.md", page)


def test_unsafe_file_is_skipped_with_a_warning(tmp_path, capsys):
    repo, manifest = _one_page_repo(tmp_path, time.time())
    page = repo / "pages" / "week-1.md"
    page.write_text("---\ntitle: T\nno close\n")
    assert record_urls(repo, manifest, BASE, CID, "OL3", None, None) == 0
    assert page.read_text() == "---\ntitle: T\nno close\n"
    assert "WARNING: pages/week-1.md" in capsys.readouterr().out


def test_quiz_questions_never_get_lines(tmp_path):
    repo = tmp_path / "r"
    q = repo / "quizzes" / "q1" / "questions" / "a.md"
    q.parent.mkdir(parents=True)
    q.write_text("Question\n")
    main = repo / "quizzes" / "q1" / "q1.md"
    main.write_text("---\ntitle: Q\n---\n")
    manifest = {
        "quizzes/q1/q1.md": {"canvas_id": 7, "canvas_type": "quiz"},
        "quizzes/q1/questions/a.md": {"canvas_id": 8, "canvas_type": "quiz"},
    }
    record_urls(repo, manifest, BASE, CID, "OL3", None, None)
    assert f"{BASE}/courses/{CID}/quizzes/7" in main.read_text()
    assert q.read_text() == "Question\n"
