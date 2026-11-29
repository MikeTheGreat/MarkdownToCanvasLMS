"""Canvas URL comment lines in frontmatter (url_comments.py)."""
import os

import pytest

from markdown_to_canvas.convert import parse_frontmatter
from markdown_to_canvas.url_comments import (
    URL_LINE_RE,
    format_url_line,
    label_sort_key,
    set_url_line,
    strip_url_lines,
    write_preserving_mtime,
)

U3 = "https://c.example.edu/courses/111/pages/week-1"
U4 = "https://c.example.edu/courses/222/pages/week-1"


def line(label, url):
    return format_url_line(label, url)


# ---------------------------------------------------------------------------
# Format and recognition
# ---------------------------------------------------------------------------


def test_line_format():
    assert line("OL3", U3) == f"    # URL for OL3: {U3}"


def test_url_line_recognized():
    m = URL_LINE_RE.match(f"    # URL for OL3: {U3}")
    assert m and m.group(1) == "OL3" and m.group(2) == U3


def test_url_line_recognized_with_any_spacing():
    assert URL_LINE_RE.match(f"#  URL for 142: {U3}")


@pytest.mark.parametrize(
    "text",
    [
        "    # delayed_post_at: 2026-01-05",
        "    # URL for OL3: not-a-url",
        "    # see URL for OL3",
        "title: URL for OL3: https://x",
    ],
)
def test_other_lines_not_recognized(text):
    assert not URL_LINE_RE.match(text)


def test_natural_sort():
    labels = ["OL10", "OL4", "142", "OL3", "ol5", "115"]
    assert sorted(labels, key=label_sort_key) == ["115", "142", "OL3", "OL4", "ol5", "OL10"]


# ---------------------------------------------------------------------------
# set_url_line
# ---------------------------------------------------------------------------


def test_added_after_title():
    text = "---\ntitle: Week 1\npublished: true\n---\nBody\n"
    assert set_url_line(text, "OL3", U3) == (
        f"---\ntitle: Week 1\n{line('OL3', U3)}\npublished: true\n---\nBody\n"
    )


def test_added_after_opening_delimiter_without_title():
    text = "---\npublished: true\n---\nBody\n"
    assert set_url_line(text, "OL3", U3) == f"---\n{line('OL3', U3)}\npublished: true\n---\nBody\n"


def test_title_moved_to_first_line_rest_keeps_its_order():
    text = "---\npublished: true\n    # a comment\ntitle: Week 1\npoints: 5\n---\nBody\n"
    assert set_url_line(text, "OL3", U3) == (
        f"---\ntitle: Week 1\n{line('OL3', U3)}\npublished: true\n    # a comment\n"
        "points: 5\n---\nBody\n"
    )


def test_lines_above_title_are_moved_below_it():
    """Files written before the title-first layout are reordered."""
    text = f"---\n{line('OL3', U3)}\ntitle: Week 1\npublished: true\n---\nBody\n"
    assert set_url_line(text, "OL3", U3) == (
        f"---\ntitle: Week 1\n{line('OL3', U3)}\npublished: true\n---\nBody\n"
    )


def test_second_section_added_in_sorted_position():
    text = f"---\ntitle: Week 1\n{line('OL4', U4)}\n---\nBody\n"
    assert set_url_line(text, "OL3", U3) == (
        f"---\ntitle: Week 1\n{line('OL3', U3)}\n{line('OL4', U4)}\n---\nBody\n"
    )


def test_added_after_last_line_of_group_when_it_sorts_last():
    text = f"---\ntitle: T\n{line('OL3', U3)}\n---\n"
    assert set_url_line(text, "OL4", U4) == (
        f"---\ntitle: T\n{line('OL3', U3)}\n{line('OL4', U4)}\n---\n"
    )


def test_old_and_new_positions_merge_into_one_group():
    text = f"---\n{line('OL4', U4)}\ntitle: T\n{line('OL3', U3)}\n---\n"
    assert set_url_line(text, "OL3", U3) == (
        f"---\ntitle: T\n{line('OL4', U4)}\n{line('OL3', U3)}\n---\n"
    )


def test_block_scalar_title_falls_back_to_top():
    """An indented comment right after a block scalar would join its text, so
    a `title: >` title is not followed by the URL lines."""
    text = "---\npublished: true\ntitle: >\n  Week\n  One\n---\n"
    out = set_url_line(text, "OL3", U3)
    assert out == f"---\n{line('OL3', U3)}\npublished: true\ntitle: >\n  Week\n  One\n---\n"
    assert parse_frontmatter(out) == parse_frontmatter(text)


def test_title_that_cannot_move_falls_back_to_top():
    text = "---\npublished: true\ntitle: \"Week\n  One\"\n---\n"
    out = set_url_line(text, "OL3", U3)
    assert out == f"---\n{line('OL3', U3)}\npublished: true\ntitle: \"Week\n  One\"\n---\n"
    assert parse_frontmatter(out) == parse_frontmatter(text)


def test_added_into_group_that_was_moved():
    text = f"---\ntitle: T\n{line('OL4', U4)}\npublished: true\n---\n"
    assert set_url_line(text, "OL3", U3) == (
        f"---\ntitle: T\n{line('OL3', U3)}\n{line('OL4', U4)}\npublished: true\n---\n"
    )


def test_moved_line_updated_in_place():
    old = f"#  URL for OL3: {U4}"
    text = f"---\ntitle: T\n{old}\n---\nBody\n"
    assert set_url_line(text, "OL3", U3) == f"---\ntitle: T\n#  URL for OL3: {U3}\n---\nBody\n"


def test_every_line_with_the_label_is_updated():
    text = f"---\ntitle: T\n{line('OL3', U4)}\npoints: 1\n#  URL for OL3: {U4}\n---\n"
    assert set_url_line(text, "OL3", U3) == (
        f"---\ntitle: T\n{line('OL3', U3)}\npoints: 1\n#  URL for OL3: {U3}\n---\n"
    )


def test_no_change_returns_same_text():
    text = f"---\ntitle: T\n{line('OL3', U3)}\n---\nBody\n"
    assert set_url_line(text, "OL3", U3) is text


def test_other_labels_kept():
    text = f"---\n    # URL for OL2: https://old/courses/9/pages/x\ntitle: T\n---\n"
    out = set_url_line(text, "OL3", U3)
    assert "    # URL for OL2: https://old/courses/9/pages/x" in out
    assert out.index("OL2") < out.index("OL3")


def test_file_without_frontmatter_gets_a_block():
    assert set_url_line("Some text\n", "OL3", U3) == f"---\n{line('OL3', U3)}\n---\nSome text\n"
    fm, body = parse_frontmatter(set_url_line("Some text\n", "OL3", U3))
    assert fm == {} and body == "Some text\n"


@pytest.mark.parametrize(
    "text",
    [
        "---\ntitle: T\n---",            # no newline after the closing ---
        "---\ntitle: T\nno close\n",     # no closing ---
        "---\r\ntitle: T\r\n---\r\n",    # Windows line endings
        "Body\r\nmore\r\n",
        "﻿---\ntitle: T\n---\n",    # byte-order mark
    ],
)
def test_unsafe_files_return_none(text):
    assert set_url_line(text, "OL3", U3) is None


def test_parsed_frontmatter_unchanged_with_block_scalar():
    text = "---\ndescription: |\n  line one\n  line two\ntitle: T\n---\nBody\n"
    out = set_url_line(text, "OL3", U3)
    assert parse_frontmatter(out) == parse_frontmatter(text)
    out2 = set_url_line(out, "OL4", U4)
    assert parse_frontmatter(out2) == parse_frontmatter(text)


# ---------------------------------------------------------------------------
# strip_url_lines
# ---------------------------------------------------------------------------


def test_strip_lines_at_top():
    text = f"---\n{line('OL3', U3)}\n{line('OL4', U4)}\ntitle: T\n---\nBody\n"
    assert strip_url_lines(text) == "---\ntitle: T\n---\nBody\n"


def test_strip_moved_lines():
    text = f"---\ntitle: T\n#  URL for OL3: {U3}\npublished: true\n---\nBody\n"
    assert strip_url_lines(text) == "---\ntitle: T\npublished: true\n---\nBody\n"


def test_strip_block_with_only_url_lines():
    text = f"---\n{line('OL3', U3)}\n---\nSome text\n"
    assert strip_url_lines(text) == "Some text\n"


def test_strip_without_url_lines_is_unchanged():
    text = "---\n    # delayed_post_at: x\ntitle: T\n---\nBody\n"
    assert strip_url_lines(text) is text
    assert strip_url_lines("Body only\n") == "Body only\n"


def test_set_then_strip_round_trips():
    for text in ("Body\n", "---\ntitle: T\n---\nBody\n"):
        assert strip_url_lines(set_url_line(text, "OL3", U3)) == text


# ---------------------------------------------------------------------------
# write_preserving_mtime
# ---------------------------------------------------------------------------


def test_write_restores_mtime(tmp_path):
    path = tmp_path / "a.md"
    path.write_text("old\n")
    os.utime(path, ns=(1_000_000_000, 1_500_000_000_000_000_000))
    before = path.stat().st_mtime_ns
    assert write_preserving_mtime(path, before, "new text\n")
    assert path.read_text() == "new text\n"
    assert path.stat().st_mtime_ns == before


def test_write_skipped_when_mtime_changed(tmp_path):
    path = tmp_path / "a.md"
    path.write_text("old\n")
    before = path.stat().st_mtime_ns
    assert not write_preserving_mtime(path, before - 1, "new\n")
    assert path.read_text() == "old\n"
