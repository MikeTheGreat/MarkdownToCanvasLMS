"""Tests for the mv (move/rename) command."""
from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

import pytest
import tomli_w

from markdown_to_canvas.repo_format import FORMAT_VERSION
from tests.conftest import make_current

from markdown_to_canvas.mv import (
    build_path_map,
    has_trailing_slash,
    compute_course_settings_updates,
    compute_file_updates,
    compute_manifest_updates,
    compute_module_order_updates,
    compute_pinned_resources_updates,
    find_repo_root,
    resolve_dest,
    run_mv,
    transform_links,
    validate_move,
)


def _make_repo(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    """Create a minimal course repo with course_settings.toml."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "course_settings").mkdir()
    (repo / "course_settings" / "course_settings.toml").write_text(
        f"format_version = {FORMAT_VERSION}\n"
    )
    if files:
        for rel_path, content in files.items():
            p = repo / rel_path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
    return repo


def _make_manifest(repo: Path, entries: dict) -> Path:
    manifest_path = repo / ".manifest-canvas.toml"
    with manifest_path.open("wb") as f:
        tomli_w.dump({"_repo_format": {"format_version": FORMAT_VERSION}, **entries}, f)
    return manifest_path


# ---------------------------------------------------------------------------
# find_repo_root
# ---------------------------------------------------------------------------


class TestFindRepoRoot:
    def test_finds_root_from_subdir(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / "pages").mkdir()
        assert find_repo_root(repo / "pages") == repo

    def test_finds_root_from_deep_subdir(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        deep = repo / "assets" / "images" / "sub"
        deep.mkdir(parents=True)
        assert find_repo_root(deep) == repo

    def test_finds_root_from_file(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/foo.md": "# Foo"})
        assert find_repo_root(repo / "pages" / "foo.md") == repo

    def test_returns_none_when_no_repo(self, tmp_path: Path) -> None:
        assert find_repo_root(tmp_path) is None


# ---------------------------------------------------------------------------
# resolve_dest
# ---------------------------------------------------------------------------


class TestResolveDest:
    def test_expands_existing_directory_dest(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        (repo / "pages" / "sub").mkdir()
        assert resolve_dest(repo / "pages/a.md", repo / "pages/sub") == (
            repo / "pages" / "sub" / "a.md"
        )

    def test_expands_for_directory_source(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"assets/unit-01/img.png": "PNG"})
        (repo / "assets" / "units").mkdir()
        assert resolve_dest(repo / "assets/unit-01", repo / "assets/units") == (
            repo / "assets" / "units" / "unit-01"
        )

    def test_leaves_nonexistent_dest_alone(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        assert resolve_dest(repo / "pages/a.md", repo / "pages/b.md") == (
            repo / "pages" / "b.md"
        )

    def test_leaves_existing_file_dest_alone(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A", "pages/b.md": "# B"})
        assert resolve_dest(repo / "pages/a.md", repo / "pages/b.md") == (
            repo / "pages" / "b.md"
        )

    def test_must_be_dir_rejects_missing_dest(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        with pytest.raises(ValueError, match="Destination directory does not exist"):
            resolve_dest(
                repo / "pages/a.md", repo / "pages/nope", must_be_dir=True
            )

    def test_must_be_dir_rejects_file_dest(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A", "pages/b.md": "# B"})
        with pytest.raises(
            ValueError, match="Destination directory is a file, not a directory"
        ):
            resolve_dest(repo / "pages/a.md", repo / "pages/b.md", must_be_dir=True)

    def test_must_be_dir_accepts_existing_dir(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        (repo / "pages" / "sub").mkdir()
        assert resolve_dest(
            repo / "pages/a.md", repo / "pages/sub", must_be_dir=True
        ) == (repo / "pages" / "sub" / "a.md")


class TestHasTrailingSlash:
    def test_detects_trailing_slash_on_str(self) -> None:
        assert has_trailing_slash("pages/summer/")

    def test_false_without_trailing_slash(self) -> None:
        assert not has_trailing_slash("pages/summer")

    def test_false_for_path_objects(self) -> None:
        # Path() discards the separator, so a Path can never carry the intent.
        assert not has_trailing_slash(Path("pages/summer"))


# ---------------------------------------------------------------------------
# validate_move
# ---------------------------------------------------------------------------


class TestValidateMove:
    def test_rejects_missing_source(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        with pytest.raises(ValueError, match="Source does not exist"):
            validate_move(repo / "pages/nope.md", repo / "pages/dest.md", repo)

    def test_rejects_existing_destination(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/a.md": "# A",
            "pages/b.md": "# B",
        })
        with pytest.raises(ValueError, match="Destination already exists"):
            validate_move(repo / "pages/a.md", repo / "pages/b.md", repo)

    def test_rejects_cross_type_move(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        (repo / "assignments").mkdir()
        with pytest.raises(ValueError, match="Cannot move across content types"):
            validate_move(repo / "pages/a.md", repo / "assignments/a.md", repo)

    def test_rejects_source_outside_repo(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        outside = tmp_path / "outside.md"
        outside.write_text("x")
        with pytest.raises(ValueError, match="outside the course repo"):
            validate_move(outside, repo / "pages/dest.md", repo)

    def test_rejects_nonexistent_dest_parent(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        with pytest.raises(ValueError, match="Destination parent directory does not exist"):
            validate_move(repo / "pages/a.md", repo / "pages/no-such-dir/a.md", repo)

    def test_accepts_valid_move(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        validate_move(repo / "pages/a.md", repo / "pages/b.md", repo)

    def test_accepts_move_to_existing_subdir(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        (repo / "pages" / "sub").mkdir()
        validate_move(repo / "pages/a.md", repo / "pages/sub/a.md", repo)


# ---------------------------------------------------------------------------
# build_path_map
# ---------------------------------------------------------------------------


class TestBuildPathMap:
    def test_single_file_rename(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/old.md": "# Old"})
        pm = build_path_map(repo / "pages/old.md", repo / "pages/new.md", repo)
        assert pm == {"pages/old.md": "pages/new.md"}

    def test_directory_rename(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "assets/Old/a.png": "img-a",
            "assets/Old/b.png": "img-b",
            "assets/Old/sub/c.png": "img-c",
        })
        pm = build_path_map(repo / "assets/Old", repo / "assets/new", repo)
        assert pm == {
            "assets/Old/a.png": "assets/new/a.png",
            "assets/Old/b.png": "assets/new/b.png",
            "assets/Old/sub/c.png": "assets/new/sub/c.png",
        }

    def test_quiz_folder_rename_renames_inner_md(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "quizzes/old-quiz/old-quiz.md": "---\ntitle: Old Quiz\n---",
            "quizzes/old-quiz/questions/q1.md": "Q1",
        })
        pm = build_path_map(
            repo / "quizzes/old-quiz", repo / "quizzes/new-quiz", repo,
        )
        assert pm["quizzes/old-quiz/old-quiz.md"] == "quizzes/new-quiz/new-quiz.md"
        assert pm["quizzes/old-quiz/questions/q1.md"] == "quizzes/new-quiz/questions/q1.md"

    def test_question_bank_folder_rename_renames_inner_toml(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "question_banks/old-bank/old-bank.toml": 'bank_title = "Old"',
            "question_banks/old-bank/questions/q1.md": "Q1",
        })
        pm = build_path_map(
            repo / "question_banks/old-bank", repo / "question_banks/new-bank", repo,
        )
        assert pm["question_banks/old-bank/old-bank.toml"] == "question_banks/new-bank/new-bank.toml"

    def test_move_file_to_subdirectory(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        (repo / "pages" / "sub").mkdir()
        pm = build_path_map(repo / "pages/a.md", repo / "pages/sub/a.md", repo)
        assert pm == {"pages/a.md": "pages/sub/a.md"}


# ---------------------------------------------------------------------------
# transform_links
# ---------------------------------------------------------------------------


class TestTransformLinks:
    def test_updates_link_to_moved_file(self) -> None:
        content = "See [page](../pages/old.md) for details."
        path_map = {"pages/old.md": "pages/new.md"}
        result = transform_links(content, "modules", "modules", path_map)
        assert "../pages/new.md" in result
        assert "../pages/old.md" not in result

    def test_updates_image_ref_to_moved_asset(self) -> None:
        content = "![fig](../assets/Old/img.png)"
        path_map = {"assets/Old/img.png": "assets/new/img.png"}
        result = transform_links(content, "pages", "pages", path_map)
        assert "../assets/new/img.png" in result

    def test_adjusts_outbound_links_when_file_moves(self) -> None:
        content = "Link to [hw](../assignments/hw1.md)"
        result = transform_links(content, "pages", "pages/sub", {})
        assert "../../assignments/hw1.md" in result

    def test_leaves_external_urls_alone(self) -> None:
        content = "[link](https://example.com/pages/old.md)"
        path_map = {"pages/old.md": "pages/new.md"}
        result = transform_links(content, "pages", "pages", path_map)
        assert result == content

    def test_leaves_anchors_alone(self) -> None:
        content = "[section](#heading)"
        result = transform_links(content, "pages", "pages", {})
        assert result == content

    def test_updates_snippet_ref(self) -> None:
        content = "url is $../snippets/inline/COURSE_ID.md$/modules"
        path_map = {"snippets/inline/COURSE_ID.md": "snippets/inline/COURSE_REF.md"}
        result = transform_links(content, "pages", "pages", path_map)
        assert "$../snippets/inline/COURSE_REF.md$" in result

    def test_preserves_url_encoding(self) -> None:
        content = "![img](../assets/My%20Image.png)"
        path_map = {"assets/My Image.png": "assets/renamed-image.png"}
        result = transform_links(content, "pages", "pages", path_map)
        assert "../assets/renamed-image.png" in result

    def test_handles_link_with_title(self) -> None:
        content = '[Syllabus](../assets/syl.docx "Syllabus File")'
        path_map = {"assets/syl.docx": "assets/syllabus.docx"}
        result = transform_links(content, "pages", "pages", path_map)
        assert "../assets/syllabus.docx" in result
        assert '"Syllabus File"' in result

    def test_handles_angle_bracket_url(self) -> None:
        content = "[Course Syllabus](<../assets/syllabus/file.docx>)"
        path_map = {"assets/syllabus/file.docx": "assets/syllabus/file-v2.docx"}
        result = transform_links(content, "course_settings", "course_settings", path_map)
        assert "<../assets/syllabus/file-v2.docx>" in result
        assert "file.docx>" not in result.replace("file-v2.docx>", "")

    def test_url_with_balanced_parens_in_folder_name(self) -> None:
        content = '[x](../assets/Starter%20(Loose%20Files)/A/x.java "x.java")'
        path_map = {"assets/Starter (Loose Files)/A/x.java": "assets/Starter/A/x.java"}
        result = transform_links(content, "assignments", "assignments", path_map)
        assert result == '[x](../assets/Starter/A/x.java "x.java")'

    def test_link_text_with_nested_brackets(self) -> None:
        content = '- [[**[x.java]**]{style="c"}](../assets/old/x.java "x.java")'
        path_map = {"assets/old/x.java": "assets/new/x.java"}
        result = transform_links(content, "assignments", "assignments", path_map)
        assert result == '- [[**[x.java]**]{style="c"}](../assets/new/x.java "x.java")'

    def test_link_nested_inside_styled_span(self) -> None:
        content = '- [**[x](../assets/F%20(L)/x.java "x"){s=1}**]{s=1}'
        path_map = {"assets/F (L)/x.java": "assets/F/x.java"}
        result = transform_links(content, "assignments", "assignments", path_map)
        assert result == '- [**[x](../assets/F/x.java "x"){s=1}**]{s=1}'

    def test_no_change_when_nothing_moved(self) -> None:
        content = "See [page](../pages/foo.md)"
        result = transform_links(content, "modules", "modules", {})
        assert result == content

    def test_does_not_normalize_unrelated_links(self) -> None:
        """Links with ./ prefix or non-canonical paths should not be 'cleaned up'."""
        content = "See [notes](./01-class-notes.md) and [zoom](../pages/course_info/zoom.md)"
        path_map = {"assets/old.png": "assets/new.png"}
        result = transform_links(content, "assignments/sub", "assignments/sub", path_map)
        assert result == content

    def test_both_file_moved_and_target_moved(self) -> None:
        content = "Link to [hw](../assignments/old.md)"
        path_map = {
            "pages/origin.md": "pages/sub/origin.md",
            "assignments/old.md": "assignments/new.md",
        }
        result = transform_links(content, "pages", "pages/sub", path_map)
        assert "../../assignments/new.md" in result

    def test_updates_html_href_link(self) -> None:
        content = '<a href="../assets/syllabus/file.docx">Download</a>'
        path_map = {"assets/syllabus/file.docx": "assets/docs/file.docx"}
        result = transform_links(content, "course_settings", "course_settings", path_map)
        assert "../assets/docs/file.docx" in result
        assert "../assets/syllabus/file.docx" not in result

    def test_updates_html_img_src(self) -> None:
        content = '<img src="../assets/img.png" alt="logo"/>'
        path_map = {"assets/img.png": "assets/images/img.png"}
        result = transform_links(content, "course_settings", "course_settings", path_map)
        assert "../assets/images/img.png" in result
        assert "../assets/img.png" not in result

    def test_leaves_external_html_href_alone(self) -> None:
        content = '<a href="https://example.com">External</a>'
        path_map = {"assets/x.pdf": "assets/y.pdf"}
        result = transform_links(content, "course_settings", "course_settings", path_map)
        assert result == content

    def test_handles_title_containing_parenthesis(self) -> None:
        """A title like 'File(s)' has a ')' that isn't the link's closing paren."""
        content = (
            '[How To Make Sure That You Submitted The Correct File(s) For Your Homework]'
            '(../pages/old.md "How To Make Sure That You Submitted The Correct File(s) For Your Homework")'
        )
        path_map = {"pages/old.md": "pages/new.md"}
        result = transform_links(content, "pages", "pages", path_map)
        assert "(new.md " in result
        assert "old.md" not in result
        assert '"How To Make Sure That You Submitted The Correct File(s) For Your Homework"' in result

    def test_handles_nested_bracket_with_parenthesized_title(self) -> None:
        """Reproduces the real-world case: a highlighted span wrapping a link
        whose own link text and title both contain parentheses."""
        content = (
            '[**See [How To Submit The Correct File(s)]'
            '(../pages/old.md "How To Submit The Correct File(s)"){style="color:red;"}**]'
            '{style="color:red;"}'
        )
        path_map = {"pages/old.md": "pages/new.md"}
        result = transform_links(content, "pages", "pages", path_map)
        assert "(new.md " in result
        assert "old.md" not in result

    @pytest.mark.parametrize(
        "url",
        [
            "data:image/png;base64,iVBORw0KGgo=",
            "tel:+15555550100",
            "HTTPS://example.edu/x",
            "ftp://example.edu/x",
            "/absolute/path.png",
            "#section",
        ],
    )
    def test_urls_with_scheme_or_root_are_unchanged_when_file_moves(self, url: str) -> None:
        content = f"![x]({url}) and <img src=\"{url}\">"
        assert transform_links(content, "pages", "pages/sub", {}) == content

    def test_fragment_kept_when_target_moves(self) -> None:
        content = "[FAQ](faq.md#late-work)"
        path_map = {"pages/faq.md": "pages/help/faq.md"}
        result = transform_links(content, "pages", "pages", path_map)
        assert result == "[FAQ](help/faq.md#late-work)"

    def test_fragment_kept_with_percent_encoding(self) -> None:
        content = "[FAQ](My%20FAQ.md#late-work)"
        result = transform_links(content, "pages", "pages/sub", {})
        assert result == "[FAQ](../My%20FAQ.md#late-work)"

    def test_on_escape_called_for_link_outside_repo(self) -> None:
        escaped: list[str] = []
        content = "![x](../../x.png) ![y](../assets/y.png)"
        result = transform_links(
            content, "snippets", "pages/week1", {}, on_escape=escaped.append
        )
        assert escaped == ["../../x.png"]
        assert "![x](../../x.png)" in result
        assert "![y](../../assets/y.png)" in result

    def test_escaping_link_unchanged_without_callback(self) -> None:
        content = "![x](../../x.png)"
        assert transform_links(content, "snippets", "pages/week1", {}) == content

    def test_inline_snippet_refs_can_be_left_alone(self) -> None:
        content = "$inline/C.md$"
        assert transform_links(
            content, "snippets", "pages", {}, rewrite_inline_snippets=False
        ) == content
        assert transform_links(content, "snippets", "pages", {}) == "$../snippets/inline/C.md$"


# ---------------------------------------------------------------------------
# compute_manifest_updates
# ---------------------------------------------------------------------------


class TestComputeManifestUpdates:
    def test_renames_top_level_key(self) -> None:
        manifest = {
            "pages/old.md": {"canvas_id": 123, "canvas_type": "page", "last_synced": "2025-01-01T00:00:00+00:00"},
        }
        path_map = {"pages/old.md": "pages/new.md"}
        result = compute_manifest_updates(manifest, path_map)
        assert "pages/new.md" in result
        assert "pages/old.md" not in result
        assert result["pages/new.md"]["canvas_id"] == 123

    def test_updates_canvas_item_ids_in_modules(self) -> None:
        manifest = {
            "modules/week1.md": {
                "canvas_id": 999,
                "canvas_type": "module",
                "last_synced": "2025-01-01T00:00:00+00:00",
                "canvas_item_ids": {
                    "pages/old.md": 101,
                    "assignments/hw1.md": 202,
                },
            },
            "pages/old.md": {"canvas_id": 101, "canvas_type": "page", "last_synced": "2025-01-01T00:00:00+00:00"},
        }
        path_map = {"pages/old.md": "pages/new.md"}
        result = compute_manifest_updates(manifest, path_map)
        item_ids = result["modules/week1.md"]["canvas_item_ids"]
        assert "pages/new.md" in item_ids
        assert "pages/old.md" not in item_ids
        assert item_ids["pages/new.md"] == 101
        assert item_ids["assignments/hw1.md"] == 202

    def test_leaves_unrelated_entries_alone(self) -> None:
        manifest = {
            "pages/other.md": {"canvas_id": 456, "canvas_type": "page", "last_synced": "2025-01-01T00:00:00+00:00"},
        }
        path_map = {"pages/old.md": "pages/new.md"}
        result = compute_manifest_updates(manifest, path_map)
        assert result == manifest


# ---------------------------------------------------------------------------
# compute_module_order_updates
# ---------------------------------------------------------------------------


class TestComputeModuleOrderUpdates:
    def test_updates_renamed_module(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        order_path = repo / "course_settings" / "module_order.toml"
        with order_path.open("wb") as f:
            tomli_w.dump({"order": ["intro.md", "old-module.md", "outro.md"]}, f)

        path_map = {"modules/old-module.md": "modules/new-module.md"}
        result = compute_module_order_updates(repo, path_map)
        assert result == ["intro.md", "new-module.md", "outro.md"]

    def test_returns_none_when_no_change(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        order_path = repo / "course_settings" / "module_order.toml"
        with order_path.open("wb") as f:
            tomli_w.dump({"order": ["intro.md", "outro.md"]}, f)

        path_map = {"pages/foo.md": "pages/bar.md"}
        assert compute_module_order_updates(repo, path_map) is None

    def test_returns_none_when_no_file(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        assert compute_module_order_updates(repo, {"modules/a.md": "modules/b.md"}) is None


class TestComputeCourseSettingsUpdates:
    def test_updates_renamed_dashboard_image(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        settings_path = repo / "course_settings" / "course_settings.toml"
        with settings_path.open("wb") as f:
            tomli_w.dump({"title": "X", "dashboard_image": "assets/course_settings/old-logo.png"}, f)

        path_map = {"assets/course_settings/old-logo.png": "assets/course_settings/new-logo.png"}
        assert compute_course_settings_updates(repo, path_map) == {
            "dashboard_image": "assets/course_settings/new-logo.png"
        }

    def test_updates_renamed_front_page(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        settings_path = repo / "course_settings" / "course_settings.toml"
        with settings_path.open("wb") as f:
            tomli_w.dump({"title": "X", "front_page": "pages/old-home.md"}, f)

        path_map = {"pages/old-home.md": "pages/home.md"}
        assert compute_course_settings_updates(repo, path_map) == {"front_page": "pages/home.md"}

    def test_updates_both_fields_at_once(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        settings_path = repo / "course_settings" / "course_settings.toml"
        with settings_path.open("wb") as f:
            tomli_w.dump(
                {
                    "front_page": "pages/Old Home.md",
                    "dashboard_image": "assets/course_settings/Old Logo.png",
                },
                f,
            )

        path_map = {
            "pages/Old Home.md": "pages/old-home.md",
            "assets/course_settings/Old Logo.png": "assets/course_settings/old-logo.png",
        }
        assert compute_course_settings_updates(repo, path_map) == {
            "front_page": "pages/old-home.md",
            "dashboard_image": "assets/course_settings/old-logo.png",
        }

    def test_returns_none_when_no_change(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        settings_path = repo / "course_settings" / "course_settings.toml"
        with settings_path.open("wb") as f:
            tomli_w.dump({"dashboard_image": "assets/course_settings/logo.png"}, f)

        path_map = {"pages/foo.md": "pages/bar.md"}
        assert compute_course_settings_updates(repo, path_map) is None

    def test_returns_none_when_no_path_fields_set(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        settings_path = repo / "course_settings" / "course_settings.toml"
        with settings_path.open("wb") as f:
            tomli_w.dump({"title": "X"}, f)

        assert compute_course_settings_updates(repo, {"a": "b"}) is None


class TestComputePinnedResourcesUpdates:
    def _write_settings(self, repo: Path, pinned: list) -> None:
        settings_path = repo / "course_settings" / "course_settings.toml"
        with settings_path.open("wb") as f:
            tomli_w.dump({"pinned_resources": pinned}, f)

    def test_file_pin_follows_path_map(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        self._write_settings(repo, ["pages/old.md"])
        assert compute_pinned_resources_updates(
            repo, {"pages/old.md": "pages/new.md"}, "pages/old.md", "pages/new.md"
        ) == {"pages/old.md": "pages/new.md"}

    def test_folder_pin_follows_directory_move(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        self._write_settings(repo, ["quizzes/old-quiz"])
        path_map = {
            "quizzes/old-quiz/old-quiz.md": "quizzes/new-quiz/new-quiz.md",
            "quizzes/old-quiz/questions/q1.md": "quizzes/new-quiz/questions/q1.md",
        }
        assert compute_pinned_resources_updates(
            repo, path_map, "quizzes/old-quiz", "quizzes/new-quiz"
        ) == {"quizzes/old-quiz": "quizzes/new-quiz"}

    def test_quiz_md_pin_follows_inner_rename(self, tmp_path: Path) -> None:
        """Renaming quizzes/old → quizzes/new also renames old.md → new.md
        inside the folder; a pin on the .md must follow both renames."""
        repo = _make_repo(tmp_path)
        self._write_settings(repo, ["quizzes/old-quiz/old-quiz.md"])
        path_map = {
            "quizzes/old-quiz/old-quiz.md": "quizzes/new-quiz/new-quiz.md",
        }
        assert compute_pinned_resources_updates(
            repo, path_map, "quizzes/old-quiz", "quizzes/new-quiz"
        ) == {"quizzes/old-quiz/old-quiz.md": "quizzes/new-quiz/new-quiz.md"}

    def test_unrelated_pins_untouched(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        self._write_settings(repo, ["quizzes/other-quiz"])
        assert compute_pinned_resources_updates(
            repo, {"pages/a.md": "pages/b.md"}, "pages/a.md", "pages/b.md"
        ) is None

    def test_returns_none_when_no_pins(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        assert compute_pinned_resources_updates(
            repo, {"pages/a.md": "pages/b.md"}, "pages/a.md", "pages/b.md"
        ) is None


# ---------------------------------------------------------------------------
# compute_file_updates
# ---------------------------------------------------------------------------


class TestComputeFileUpdates:
    def test_finds_link_in_module_file(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/old.md": "# Old Page",
            "modules/week1.md": "---\ntitle: Week 1\n---\n- [Page](../pages/old.md)\n",
        })
        path_map = {"pages/old.md": "pages/new.md"}
        updates = compute_file_updates(repo, path_map)
        assert "modules/week1.md" in updates
        _, new_content = updates["modules/week1.md"]
        assert "../pages/new.md" in new_content
        assert "../pages/old.md" not in new_content

    def test_no_updates_when_nothing_references_moved_file(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/old.md": "# No links here",
            "pages/other.md": "# Also no links",
        })
        path_map = {"pages/old.md": "pages/new.md"}
        updates = compute_file_updates(repo, path_map)
        assert len(updates) == 0

    def test_updates_moved_files_outbound_links(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/moveme.md": "See [hw](../assignments/hw1.md)",
            "assignments/hw1.md": "# HW1",
        })
        path_map = {"pages/moveme.md": "pages/sub/moveme.md"}
        updates = compute_file_updates(repo, path_map)
        assert "pages/sub/moveme.md" in updates
        _, new_content = updates["pages/sub/moveme.md"]
        assert "../../assignments/hw1.md" in new_content

    def test_finds_html_href_in_syllabus(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "course_settings/syllabus.md": '<a href="../assets/syllabus/file.docx">Download</a>',
        })
        path_map = {"assets/syllabus/file.docx": "assets/docs/file.docx"}
        updates = compute_file_updates(repo, path_map)
        assert "course_settings/syllabus.md" in updates
        _, new_content = updates["course_settings/syllabus.md"]
        assert "../assets/docs/file.docx" in new_content
        assert "../assets/syllabus/file.docx" not in new_content

    def test_finds_html_img_in_syllabus(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "course_settings/syllabus.md": '<img src="../assets/banner.png" alt="banner"/>',
        })
        path_map = {"assets/banner.png": "assets/images/banner.png"}
        updates = compute_file_updates(repo, path_map)
        assert "course_settings/syllabus.md" in updates
        _, new_content = updates["course_settings/syllabus.md"]
        assert "../assets/images/banner.png" in new_content
        assert "../assets/banner.png" not in new_content


# ---------------------------------------------------------------------------
# run_mv (integration tests)
# ---------------------------------------------------------------------------


class TestRunMv:
    def test_rename_file_updates_manifest_and_links(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/old-page.md": "# Old Page\n\nContent here.",
            "modules/week1.md": "---\ntitle: Week 1\n---\n- [Old Page](../pages/old-page.md)\n",
        })
        _make_manifest(repo, {
            "pages/old-page.md": {
                "canvas_id": 100,
                "canvas_type": "page",
                "last_synced": "2025-01-01T00:00:00+00:00",
            },
        })

        run_mv(repo / "pages/old-page.md", repo / "pages/new-page.md")

        assert not (repo / "pages/old-page.md").exists()
        assert (repo / "pages/new-page.md").exists()

        manifest_path = repo / ".manifest-canvas.toml"
        with manifest_path.open("rb") as f:
            manifest = tomllib.load(f)
        assert "pages/new-page.md" in manifest
        assert "pages/old-page.md" not in manifest
        assert manifest["pages/new-page.md"]["canvas_id"] == 100

        module_content = (repo / "modules/week1.md").read_text()
        assert "../pages/new-page.md" in module_content
        assert "../pages/old-page.md" not in module_content

    def test_rename_directory_updates_all_refs(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "assets/OldDir/img.png": b"PNG".decode(),
            "pages/page1.md": "![fig](../assets/OldDir/img.png)",
        })
        _make_manifest(repo, {
            "assets/OldDir/img.png": {
                "canvas_id": 200,
                "canvas_type": "file",
                "last_synced": "2025-01-01T00:00:00+00:00",
                "canvas_url": "https://example.com/files/200",
            },
        })

        run_mv(repo / "assets/OldDir", repo / "assets/new-dir")

        assert not (repo / "assets/OldDir").exists()
        assert (repo / "assets/new-dir/img.png").exists()

        with (repo / ".manifest-canvas.toml").open("rb") as f:
            manifest = tomllib.load(f)
        assert "assets/new-dir/img.png" in manifest
        assert "assets/OldDir/img.png" not in manifest

        page_content = (repo / "pages/page1.md").read_text()
        assert "../assets/new-dir/img.png" in page_content

    def test_noop_makes_no_changes(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/a.md": "# A",
            "modules/m.md": "- [A](../pages/a.md)\n",
        })
        _make_manifest(repo, {
            "pages/a.md": {"canvas_id": 1, "canvas_type": "page", "last_synced": "2025-01-01T00:00:00+00:00"},
        })

        run_mv(repo / "pages/a.md", repo / "pages/b.md", noop=True)

        assert (repo / "pages/a.md").exists()
        assert not (repo / "pages/b.md").exists()
        module_content = (repo / "modules/m.md").read_text()
        assert "../pages/a.md" in module_content

    def test_move_to_subdirectory_adjusts_outbound_links(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/moveme.md": "Link to [hw](../assignments/hw1.md)",
            "assignments/hw1.md": "# HW1",
        })
        (repo / "pages" / "sub").mkdir()

        run_mv(repo / "pages/moveme.md", repo / "pages/sub/moveme.md")

        content = (repo / "pages/sub/moveme.md").read_text()
        assert "../../assignments/hw1.md" in content

    def test_move_into_existing_directory_keeps_name(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/worksheets/week-1.md": "See [hw](../../assignments/hw1.md)",
            "assignments/hw1.md": "# HW1",
            "modules/unit-06.md": "- [Week 1](../pages/worksheets/week-1.md)\n",
        })
        (repo / "pages" / "worksheets" / "summer").mkdir()
        _make_manifest(repo, {
            "pages/worksheets/week-1.md": {
                "canvas_id": 100,
                "canvas_type": "page",
                "last_synced": "2025-01-01T00:00:00+00:00",
            },
        })

        run_mv(repo / "pages/worksheets/week-1.md", repo / "pages/worksheets/summer")

        assert not (repo / "pages/worksheets/week-1.md").exists()
        moved = repo / "pages/worksheets/summer/week-1.md"
        assert moved.exists()

        with (repo / ".manifest-canvas.toml").open("rb") as f:
            manifest = tomllib.load(f)
        assert "pages/worksheets/summer/week-1.md" in manifest
        assert manifest["pages/worksheets/summer/week-1.md"]["canvas_id"] == 100

        assert "../../../assignments/hw1.md" in moved.read_text()
        assert "../pages/worksheets/summer/week-1.md" in (
            repo / "modules/unit-06.md"
        ).read_text()

    def test_move_directory_into_existing_directory(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "assets/unit-01/img.png": "PNG",
            "pages/page1.md": "![fig](../assets/unit-01/img.png)",
        })
        (repo / "assets" / "units").mkdir()

        run_mv(repo / "assets/unit-01", repo / "assets/units")

        assert (repo / "assets/units/unit-01/img.png").exists()
        assert "../assets/units/unit-01/img.png" in (
            repo / "pages/page1.md"
        ).read_text()

    def test_trailing_slash_dest_moves_into_directory(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        (repo / "pages" / "sub").mkdir()

        run_mv(repo / "pages/a.md", f"{repo}/pages/sub/")

        assert (repo / "pages/sub/a.md").exists()

    def test_trailing_slash_dest_rejects_missing_directory(
        self, tmp_path: Path
    ) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})

        with pytest.raises(ValueError, match="Destination directory does not exist"):
            run_mv(repo / "pages/a.md", f"{repo}/pages/nope/")

        assert (repo / "pages/a.md").exists()
        assert not (repo / "pages/nope").exists()

    def test_move_nested_directory_remaps_every_descendant(
        self, tmp_path: Path
    ) -> None:
        repo = _make_repo(tmp_path, {
            "assets/unit-01/top.png": "PNG",
            "assets/unit-01/slides/deck.pdf": "PDF",
            "assets/unit-01/slides/img/fig.png": "PNG",
            "pages/page1.md": (
                "![top](../assets/unit-01/top.png)\n"
                "[deck](../assets/unit-01/slides/deck.pdf)\n"
                "![fig](../assets/unit-01/slides/img/fig.png)\n"
            ),
        })
        _make_manifest(repo, {
            "assets/unit-01/slides/img/fig.png": {
                "canvas_id": 300,
                "canvas_type": "file",
                "last_synced": "2025-01-01T00:00:00+00:00",
            },
        })

        run_mv(repo / "assets/unit-01", repo / "assets/unit-1")

        assert (repo / "assets/unit-1/slides/img/fig.png").exists()
        assert not (repo / "assets/unit-01").exists()

        with (repo / ".manifest-canvas.toml").open("rb") as f:
            manifest = tomllib.load(f)
        assert "assets/unit-1/slides/img/fig.png" in manifest

        content = (repo / "pages/page1.md").read_text()
        assert "../assets/unit-1/top.png" in content
        assert "../assets/unit-1/slides/deck.pdf" in content
        assert "../assets/unit-1/slides/img/fig.png" in content
        assert "unit-01" not in content

    def test_move_into_existing_directory_rejects_name_collision(
        self, tmp_path: Path
    ) -> None:
        repo = _make_repo(tmp_path, {
            "pages/a.md": "# A",
            "pages/sub/a.md": "# Other A",
        })
        with pytest.raises(ValueError, match="Destination already exists"):
            run_mv(repo / "pages/a.md", repo / "pages/sub")

    def test_updates_module_order_toml(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "modules/old-mod.md": "---\ntitle: Old\n---\n",
        })
        order_path = repo / "course_settings" / "module_order.toml"
        with order_path.open("wb") as f:
            tomli_w.dump({"order": ["intro.md", "old-mod.md", "outro.md"]}, f)

        run_mv(repo / "modules/old-mod.md", repo / "modules/new-mod.md")

        with order_path.open("rb") as f:
            data = tomllib.load(f)
        assert data["order"] == ["intro.md", "new-mod.md", "outro.md"]

    def test_module_order_comments_survive_rename(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "modules/old-mod.md": "---\ntitle: Old\n---\n",
        })
        order_path = repo / "course_settings" / "module_order.toml"
        original = (
            "# Order of modules in Canvas.\n"
            "# Keep intro first.\n"
            "order = [\n"
            '    "intro.md",\n'
            '    "old-mod.md",  # renamed soon\n'
            '    "outro.md",\n'
            "]\n"
        )
        order_path.write_text(original)

        run_mv(repo / "modules/old-mod.md", repo / "modules/new-mod.md")

        assert order_path.read_text() == original.replace('"old-mod.md"', '"new-mod.md"')

    def test_module_order_untouched_when_moving_a_non_module(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        order_path = repo / "course_settings" / "module_order.toml"
        original = '# hand-written\norder = ["a.md","b.md"]\n'
        order_path.write_text(original)

        run_mv(repo / "pages/a.md", repo / "pages/b.md")

        assert order_path.read_text() == original

    def test_quiz_folder_rename_updates_pinned_resources(self, tmp_path: Path) -> None:
        """Moving a pinned quiz rewrites its pinned_resources entries so the pin
        (and the student-progress protection it provides) survives the rename."""
        repo = _make_repo(tmp_path, {
            "quizzes/old-quiz/old-quiz.md": "---\ntitle: Quiz\n---\n",
            "quizzes/old-quiz/questions/q1.md": "---\ntitle: Q1\n---\nQ1 body",
        })
        settings_path = repo / "course_settings" / "course_settings.toml"
        settings_path.write_text(
            "# keep this comment\n"
            'pinned_resources = ["quizzes/old-quiz", "quizzes/other-quiz"]\n'
        )
        make_current(repo)

        run_mv(repo / "quizzes/old-quiz", repo / "quizzes/new-quiz")

        content = settings_path.read_text()
        with settings_path.open("rb") as f:
            data = tomllib.load(f)
        assert data["pinned_resources"] == ["quizzes/new-quiz", "quizzes/other-quiz"]
        assert "# keep this comment" in content

    def test_quiz_folder_rename(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "quizzes/old-quiz/old-quiz.md": "---\ntitle: Quiz\n---\n",
            "quizzes/old-quiz/questions/q1.md": "---\ntitle: Q1\n---\nQ1 body",
        })
        _make_manifest(repo, {
            "quizzes/old-quiz/old-quiz.md": {
                "canvas_id": 300,
                "canvas_type": "quiz",
                "last_synced": "2025-01-01T00:00:00+00:00",
            },
        })

        run_mv(repo / "quizzes/old-quiz", repo / "quizzes/new-quiz")

        assert (repo / "quizzes/new-quiz/new-quiz.md").exists()
        assert not (repo / "quizzes/new-quiz/old-quiz.md").exists()
        assert (repo / "quizzes/new-quiz/questions/q1.md").exists()

        with (repo / ".manifest-canvas.toml").open("rb") as f:
            manifest = tomllib.load(f)
        assert "quizzes/new-quiz/new-quiz.md" in manifest

    def test_updates_canvas_item_ids_in_module_manifest(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/old.md": "# Old",
        })
        _make_manifest(repo, {
            "pages/old.md": {
                "canvas_id": 100,
                "canvas_type": "page",
                "last_synced": "2025-01-01T00:00:00+00:00",
            },
            "modules/week1.md": {
                "canvas_id": 999,
                "canvas_type": "module",
                "last_synced": "2025-01-01T00:00:00+00:00",
                "canvas_item_ids": {
                    "pages/old.md": 50001,
                    "assignments/hw.md": 50002,
                },
            },
        })

        run_mv(repo / "pages/old.md", repo / "pages/new.md")

        with (repo / ".manifest-canvas.toml").open("rb") as f:
            manifest = tomllib.load(f)
        item_ids = manifest["modules/week1.md"]["canvas_item_ids"]
        assert "pages/new.md" in item_ids
        assert "pages/old.md" not in item_ids
        assert item_ids["pages/new.md"] == 50001

    def test_rejects_cross_type(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "# A"})
        (repo / "assignments").mkdir()
        with pytest.raises(ValueError, match="Cannot move across content types"):
            run_mv(repo / "pages/a.md", repo / "assignments/a.md")

    def test_snippet_ref_updated(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "snippets/inline/OLD.md": "https://example.com",
            "pages/page.md": "Go to [Modules]($../snippets/inline/OLD.md$/modules)\n",
        })

        run_mv(
            repo / "snippets/inline/OLD.md",
            repo / "snippets/inline/NEW.md",
        )

        content = (repo / "pages/page.md").read_text()
        assert "$../snippets/inline/NEW.md$" in content
        assert "$../snippets/inline/OLD.md$" not in content

    def test_directory_rename_only_leaf(self, tmp_path: Path) -> None:
        """Only the leaf directory is renamed — parent must already exist."""
        repo = _make_repo(tmp_path, {
            "assets/Lecture-Related/Unit-01/file.png": "img",
            "pages/p.md": "![](../assets/Lecture-Related/Unit-01/file.png)",
        })

        run_mv(
            repo / "assets/Lecture-Related/Unit-01",
            repo / "assets/Lecture-Related/unit-01",
        )

        assert (repo / "assets/Lecture-Related/unit-01/file.png").exists()
        content = (repo / "pages/p.md").read_text()
        assert "../assets/Lecture-Related/unit-01/file.png" in content

    def test_rejects_multi_component_rename(self, tmp_path: Path) -> None:
        """Cannot rename multiple path components at once (dest parent must exist)."""
        repo = _make_repo(tmp_path, {
            "assets/Lecture-Related/Unit-01/file.png": "img",
        })

        with pytest.raises(ValueError, match="Destination parent directory does not exist"):
            run_mv(
                repo / "assets/Lecture-Related/Unit-01",
                repo / "assets/lecture-related/unit-01",
            )

    def test_url_encoded_spaces_matched(self, tmp_path: Path) -> None:
        """Links with %20-encoded spaces match files with actual spaces."""
        repo = _make_repo(tmp_path, {
            "assets/My Image.png": "img-data",
            "pages/page.md": "![photo](../assets/My%20Image.png)",
        })
        _make_manifest(repo, {
            "assets/My Image.png": {
                "canvas_id": 500,
                "canvas_type": "file",
                "last_synced": "2025-01-01T00:00:00+00:00",
            },
        })

        run_mv(repo / "assets/My Image.png", repo / "assets/my-image.png")

        content = (repo / "pages/page.md").read_text()
        assert "../assets/my-image.png" in content
        assert "My%20Image" not in content

        with (repo / ".manifest-canvas.toml").open("rb") as f:
            manifest = tomllib.load(f)
        assert "assets/my-image.png" in manifest
        assert "assets/My Image.png" not in manifest

    def test_moving_dashboard_image_updates_course_settings(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "assets/course_settings/IT-CS_115_dashboard_logo.png": "img-data",
        })
        settings_path = repo / "course_settings" / "course_settings.toml"
        with settings_path.open("wb") as f:
            tomli_w.dump(
                {
                    "format_version": FORMAT_VERSION,
                    "dashboard_image": "assets/course_settings/IT-CS_115_dashboard_logo.png",
                },
                f,
            )

        run_mv(
            repo / "assets/course_settings/IT-CS_115_dashboard_logo.png",
            repo / "assets/course_settings/it-cs_115_dashboard_logo.png",
        )

        with settings_path.open("rb") as f:
            settings = tomllib.load(f)
        assert settings["dashboard_image"] == "assets/course_settings/it-cs_115_dashboard_logo.png"

    def test_moving_front_page_updates_course_settings(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/Old Home.md": "# Home",
        })
        settings_path = repo / "course_settings" / "course_settings.toml"
        with settings_path.open("wb") as f:
            tomli_w.dump(
                {
                    "format_version": FORMAT_VERSION,
                    "title": "Test",
                    "front_page": "pages/Old Home.md",
                },
                f,
            )

        run_mv(repo / "pages/Old Home.md", repo / "pages/old-home.md")

        with settings_path.open("rb") as f:
            settings = tomllib.load(f)
        assert settings["front_page"] == "pages/old-home.md"
        assert settings["title"] == "Test"

    def test_moving_asset_updates_syllabus_html_link(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "assets/syllabus/file.docx": "content",
            "course_settings/syllabus.md": '<a href="../assets/syllabus/file.docx">Download</a>',
            "assets/docs/.gitkeep": "",
        })

        run_mv(repo / "assets/syllabus/file.docx", repo / "assets/docs/file.docx")

        syllabus_content = (repo / "course_settings/syllabus.md").read_text()
        assert "../assets/docs/file.docx" in syllabus_content
        assert "../assets/syllabus/file.docx" not in syllabus_content


def _git_init(repo: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)


class TestRunMvInGitRepo:
    """git mv refuses to touch untracked content, so run_mv must fall back
    to a plain filesystem move instead of failing when files aren't yet
    added to the repo (or aren't yet in the manifest)."""

    def test_moves_untracked_file_in_git_repo(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/old-page.md": "# Old Page"})
        _git_init(repo)

        run_mv(repo / "pages/old-page.md", repo / "pages/new-page.md")

        assert not (repo / "pages/old-page.md").exists()
        assert (repo / "pages/new-page.md").exists()

    def test_moves_untracked_directory_in_git_repo(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"assets/Unit 03/worksheet.docx": "data"})
        _git_init(repo)

        run_mv(repo / "assets/Unit 03", repo / "assets/unit-03")

        assert not (repo / "assets/Unit 03").exists()
        assert (repo / "assets/unit-03/worksheet.docx").exists()

    def test_moves_tracked_file_via_git_mv(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/old-page.md": "# Old Page"})
        _git_init(repo)
        subprocess.run(["git", "add", "pages/old-page.md"], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)

        run_mv(repo / "pages/old-page.md", repo / "pages/new-page.md")

        assert not (repo / "pages/old-page.md").exists()
        assert (repo / "pages/new-page.md").exists()
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=str(repo), capture_output=True, text=True, check=True
        ).stdout
        assert "R  pages/old-page.md -> pages/new-page.md" in status


# ---------------------------------------------------------------------------
# mv rewrites every per-config manifest (mv has no --config option)
# ---------------------------------------------------------------------------


class TestMvMultipleManifests:
    def _entry(self, canvas_id: int) -> dict:
        return {
            "_repo_format": {"format_version": FORMAT_VERSION},
            "pages/old-page.md": {
                "canvas_id": canvas_id,
                "canvas_type": "page",
                "last_synced": "2025-01-01T00:00:00+00:00",
            },
        }

    def test_all_manifests_rewritten(self, tmp_path: Path) -> None:
        """A rename affects every Canvas course the repo drives, so each
        section's manifest is updated."""
        repo = _make_repo(tmp_path, {"pages/old-page.md": "---\ntitle: Old\n---\n"})
        for name, canvas_id in (
            (".manifest-canvas-sec-a.toml", 100),
            (".manifest-canvas-sec-b.toml", 200),
        ):
            with (repo / name).open("wb") as f:
                tomli_w.dump(self._entry(canvas_id), f)

        run_mv(repo / "pages/old-page.md", repo / "pages/new-page.md")

        for name, canvas_id in (
            (".manifest-canvas-sec-a.toml", 100),
            (".manifest-canvas-sec-b.toml", 200),
        ):
            with (repo / name).open("rb") as f:
                manifest = tomllib.load(f)
            assert "pages/old-page.md" not in manifest, name
            assert manifest["pages/new-page.md"]["canvas_id"] == canvas_id

    def test_summary_names_each_manifest(self, tmp_path: Path, capsys) -> None:
        repo = _make_repo(tmp_path, {"pages/old-page.md": "---\ntitle: Old\n---\n"})
        for name in (".manifest-canvas-sec-a.toml", ".manifest-canvas-sec-b.toml"):
            with (repo / name).open("wb") as f:
                tomli_w.dump(self._entry(100), f)

        run_mv(repo / "pages/old-page.md", repo / "pages/new-page.md")

        out = capsys.readouterr().out
        assert ".manifest-canvas-sec-a.toml, .manifest-canvas-sec-b.toml" in out


# ---------------------------------------------------------------------------
# Links inside snippets are relative to the snippet file
# ---------------------------------------------------------------------------


class TestSnippetLinks:
    def test_moving_includer_leaves_snippet_alone(self, tmp_path: Path) -> None:
        from markdown_to_canvas.convert import preprocess_snippets

        snippet_text = "![logo](../assets/logo.png)\n"
        repo = _make_repo(tmp_path, {
            "snippets/policy.md": snippet_text,
            "pages/a.md": "[x](../snippets/policy.md)\n",
            "pages/unit1/.keep": "",
            "assets/logo.png": "x",
        })
        run_mv(repo / "pages/a.md", repo / "pages/unit1/a.md")

        assert (repo / "snippets/policy.md").read_text() == snippet_text
        moved = repo / "pages/unit1/a.md"
        assert moved.read_text() == "[x](../../snippets/policy.md)\n"
        pasted = preprocess_snippets(moved.read_text(), moved, repo / "snippets")
        assert pasted.strip() == "![logo](../../assets/logo.png)"

    def test_moving_snippet_target_rewrites_snippet_link(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "snippets/policy.md": "![logo](../assets/logo.png)\n",
            "assets/logo.png": "x",
            "assets/img/.keep": "",
        })
        run_mv(repo / "assets/logo.png", repo / "assets/img/logo.png")
        assert (repo / "snippets/policy.md").read_text() == "![logo](../assets/img/logo.png)\n"


def test_mv_keeps_a_group_discussions_group_category(tmp_path: Path) -> None:
    """mv does not interpret group_category_id; the moved file keeps it verbatim."""
    text = '---\ntitle: Team\ngroup_category_id: "Project Groups"\n---\n\nPlan.\n'
    repo = _make_repo(tmp_path, {"discussions/team.md": text})
    run_mv(repo / "discussions/team.md", repo / "discussions/team-plan.md")
    assert (repo / "discussions/team-plan.md").read_text() == text


def test_mv_keeps_a_checkpointed_discussion_and_its_due_dates_entry(tmp_path: Path) -> None:
    """mv moves the checkpoints block verbatim; the due_dates entry matches by
    title, so it is left byte-identical."""
    text = (
        "---\ntitle: Forum\ncheckpoints:\n    reply_to_topic:\n        points_possible: 1\n"
        "    # reply_to_others: each student's replies to other students' posts\n"
        "    reply_to_others:\n        points_possible: 1\n        replies_required: 2\n"
        "---\n\nPost.\n"
    )
    repo = _make_repo(tmp_path, {"discussions/forum.md": text})
    settings = repo / "course_settings" / "course_settings.toml"
    settings.write_text(
        settings.read_text()
        + 'due_dates = [{name = "Forum", type = "discussion", '
        'reply_to_topic_due_at = "2026-11-01T23:59:00-08:00", '
        'reply_to_others_due_at = "2026-11-03T23:59:00-08:00"}]\n'
    )
    before = settings.read_bytes()
    run_mv(repo / "discussions/forum.md", repo / "discussions/unit-02-forum.md")
    assert (repo / "discussions/unit-02-forum.md").read_text() == text
    assert settings.read_bytes() == before


# ---------------------------------------------------------------------------
# mv --after: record a move already made on disk
# ---------------------------------------------------------------------------


def _read_manifest(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def _after_repo(tmp_path: Path) -> Path:
    """The College 101 shape: an assignment moved into a subfolder with git,
    linked from a module, tracked by two section manifests."""
    repo = _make_repo(tmp_path, {
        "assignments/educational-plan/advising.md": "---\ntitle: Advising\n---\nBody\n",
        "modules/week-1.md": "- [Advising](../assignments/advising.md)\n",
    })
    for name, cid in ((".manifest-canvas-ol-3.toml", 42270446), (".manifest-canvas-ol-4.toml", 42270453)):
        with (repo / name).open("wb") as f:
            tomli_w.dump({
                "_repo_format": {"format_version": FORMAT_VERSION},
                "assignments/advising.md": {"canvas_type": "assignment", "canvas_id": cid},
                "modules/week-1.md": {
                    "canvas_type": "module", "canvas_id": 7,
                    "canvas_item_ids": {"assignments/advising.md": 99},
                },
            }, f)
    return repo


class TestMvAfter:
    OLD = "assignments/advising.md"
    NEW = "assignments/educational-plan/advising.md"

    def test_records_git_move_in_every_manifest_and_link(self, tmp_path: Path) -> None:
        repo = _after_repo(tmp_path)
        run_mv(repo / self.OLD, repo / self.NEW, after=True)
        for name, cid in ((".manifest-canvas-ol-3.toml", 42270446), (".manifest-canvas-ol-4.toml", 42270453)):
            m = _read_manifest(repo / name)
            assert self.OLD not in m
            assert m[self.NEW]["canvas_id"] == cid
            assert m["modules/week-1.md"]["canvas_item_ids"] == {self.NEW: 99}
        assert (repo / "modules/week-1.md").read_text() == (
            "- [Advising](../assignments/educational-plan/advising.md)\n"
        )
        assert (repo / self.NEW).exists() and not (repo / self.OLD).exists()

    def test_noop_writes_nothing(self, tmp_path: Path, capsys) -> None:
        repo = _after_repo(tmp_path)
        before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
        run_mv(repo / self.OLD, repo / self.NEW, after=True, noop=True)
        assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()} == before
        out = capsys.readouterr().out
        assert f"Would record move: {self.OLD} → {self.NEW}" in out
        assert "Would record the move of 1 file(s)" in out

    def test_refuses_when_old_still_exists(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/a.md": "x", "pages/b.md": "y"})
        _make_manifest(repo, {"pages/a.md": {"canvas_type": "page", "canvas_id": 1}})
        with pytest.raises(ValueError, match="without --after"):
            run_mv(repo / "pages/a.md", repo / "pages/b.md", after=True)

    def test_refuses_when_new_missing(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        _make_manifest(repo, {"pages/a.md": {"canvas_type": "page", "canvas_id": 1}})
        (repo / "pages").mkdir()
        with pytest.raises(ValueError, match="Destination does not exist"):
            run_mv(repo / "pages/a.md", repo / "pages/b.md", after=True)

    def test_refuses_when_no_manifest_has_old(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/b.md": "y"})
        _make_manifest(repo, {})
        with pytest.raises(ValueError, match="no move to record"):
            run_mv(repo / "pages/a.md", repo / "pages/b.md", after=True)

    def test_refuses_across_content_types(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"assignments/a.md": "y"})
        _make_manifest(repo, {"pages/a.md": {"canvas_type": "page", "canvas_id": 1}})
        with pytest.raises(ValueError, match="across content types"):
            run_mv(repo / "pages/a.md", repo / "assignments/a.md", after=True)

    def test_refuses_when_every_manifest_already_has_new(self, tmp_path: Path, capsys) -> None:
        repo = _after_repo(tmp_path)
        for name, cid in ((".manifest-canvas-ol-3.toml", 42309815), (".manifest-canvas-ol-4.toml", 42309822)):
            m = _read_manifest(repo / name)
            m[self.NEW] = {"canvas_type": "assignment", "canvas_id": cid}
            with (repo / name).open("wb") as f:
                tomli_w.dump(m, f)
        before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
        with pytest.raises(ValueError, match="nothing was changed"):
            run_mv(repo / self.OLD, repo / self.NEW, after=True)
        assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()} == before
        out = capsys.readouterr().out
        assert "42270446" in out and "42309815" in out
        assert "42270453" in out and "42309822" in out
        assert "--config course_settings/canvas-ol-4.toml --new" in out

    def test_new_tracked_in_one_section_only(self, tmp_path: Path, capsys) -> None:
        repo = _after_repo(tmp_path)
        ol3 = repo / ".manifest-canvas-ol-3.toml"
        m = _read_manifest(ol3)
        m[self.NEW] = {"canvas_type": "assignment", "canvas_id": 42309815}
        with ol3.open("wb") as f:
            tomli_w.dump(m, f)
        before_ol3 = ol3.read_bytes()
        run_mv(repo / self.OLD, repo / self.NEW, after=True)
        assert ol3.read_bytes() == before_ol3
        ol4 = _read_manifest(repo / ".manifest-canvas-ol-4.toml")
        assert self.OLD not in ol4 and ol4[self.NEW]["canvas_id"] == 42270453
        assert "educational-plan/advising.md" in (repo / "modules/week-1.md").read_text()
        assert ".manifest-canvas-ol-3.toml: left unchanged" in capsys.readouterr().out

    def test_directory_rekeys_every_key_under_it(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/unit-1/a.md": "x", "pages/unit-1/b.md": "y",
        })
        manifest = _make_manifest(repo, {
            "pages/week-1/a.md": {"canvas_type": "page", "canvas_id": 1},
            "pages/week-1/b.md": {"canvas_type": "page", "canvas_id": 2},
        })
        run_mv(repo / "pages/week-1", repo / "pages/unit-1", after=True)
        m = _read_manifest(manifest)
        assert m["pages/unit-1/a.md"]["canvas_id"] == 1
        assert m["pages/unit-1/b.md"]["canvas_id"] == 2
        assert "pages/week-1/a.md" not in m

    def test_quiz_folder_rename_maps_inner_file(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "quizzes/new-quiz/new-quiz.md": "---\ntitle: Q\n---\n",
            "quizzes/new-quiz/questions/q1.md": "q",
        })
        manifest = _make_manifest(repo, {
            "quizzes/old-quiz/old-quiz.md": {"canvas_type": "quiz", "canvas_id": 5},
        })
        run_mv(repo / "quizzes/old-quiz", repo / "quizzes/new-quiz", after=True)
        m = _read_manifest(manifest)
        assert m["quizzes/new-quiz/new-quiz.md"]["canvas_id"] == 5
        assert "quizzes/old-quiz/old-quiz.md" not in m

    def test_moved_file_keeps_links_an_editor_already_fixed(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "pages/x.md": "x",
            "pages/sub/moved.md": "[ok](../x.md) [stale](x.md) [nowhere](missing.md)\n",
        })
        _make_manifest(repo, {"pages/moved.md": {"canvas_type": "page", "canvas_id": 1}})
        run_mv(repo / "pages/moved.md", repo / "pages/sub/moved.md", after=True)
        # ../x.md works from the new folder: kept. x.md only worked from the
        # old folder: rebased. missing.md reaches nothing: kept.
        assert (repo / "pages/sub/moved.md").read_text() == (
            "[ok](../x.md) [stale](../x.md) [nowhere](missing.md)\n"
        )

    def test_module_file_rename_updates_module_order(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"modules/new-mod.md": "x"})
        (repo / "course_settings" / "module_order.toml").write_text(
            'order = ["old-mod.md"]\n'
        )
        _make_manifest(repo, {"modules/old-mod.md": {"canvas_type": "module", "canvas_id": 3}})
        run_mv(repo / "modules/old-mod.md", repo / "modules/new-mod.md", after=True)
        order = tomllib.loads((repo / "course_settings" / "module_order.toml").read_text())
        assert order["order"] == ["new-mod.md"]

    def test_front_page_and_pinned_resources_follow_the_move(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {"pages/new-home.md": "x"})
        settings = repo / "course_settings" / "course_settings.toml"
        settings.write_text(
            settings.read_text()
            + 'front_page = "pages/old-home.md"\npinned_resources = ["pages/old-home.md"]\n'
        )
        _make_manifest(repo, {"pages/old-home.md": {"canvas_type": "page", "canvas_id": 1}})
        run_mv(repo / "pages/old-home.md", repo / "pages/new-home.md", after=True)
        data = tomllib.loads(settings.read_text())
        assert data["front_page"] == "pages/new-home.md"
        assert data["pinned_resources"] == ["pages/new-home.md"]

    def test_existing_directory_dest_is_not_expanded(self, tmp_path: Path) -> None:
        # Plain mv would turn DEST into DEST/SRC.name; with --after DEST is the
        # folder's actual new location.
        repo = _make_repo(tmp_path, {"assets/units/a.png": "png"})
        manifest = _make_manifest(repo, {"assets/unit-01/a.png": {"canvas_type": "file", "canvas_id": 4}})
        run_mv(repo / "assets/unit-01", repo / "assets/units", after=True)
        assert _read_manifest(manifest)["assets/units/a.png"]["canvas_id"] == 4

    def test_cli_after_flag(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner
        from markdown_to_canvas.cli import main

        repo = _after_repo(tmp_path)
        monkeypatch.chdir(repo)
        result = CliRunner().invoke(main, ["mv", "--after", self.OLD, self.NEW])
        assert result.exit_code == 0, result.output
        assert self.NEW in _read_manifest(repo / ".manifest-canvas-ol-3.toml")


class TestCourseSettingsLineForms:
    """front_page / dashboard_image are rewritten however the line is written."""

    def _repo(self, tmp_path: Path, line: str) -> Path:
        repo = _make_repo(tmp_path, {"pages/old-home.md": "# Home"})
        settings = repo / "course_settings" / "course_settings.toml"
        settings.write_text(settings.read_text() + line + "\ntitle = \"T\"\n")
        return repo

    @pytest.mark.parametrize(
        "line, expected_line",
        [
            (
                'front_page = "pages/old-home.md"  # the course home page',
                'front_page = "pages/home.md"  # the course home page',
            ),
            ("front_page = 'pages/old-home.md'", 'front_page = "pages/home.md"'),
            ('front_page="pages/old-home.md"   ', 'front_page = "pages/home.md"'),
        ],
    )
    def test_front_page_line_with_comment_or_single_quotes(
        self, tmp_path: Path, line: str, expected_line: str
    ) -> None:
        repo = self._repo(tmp_path, line)
        run_mv(repo / "pages/old-home.md", repo / "pages/home.md")
        text = (repo / "course_settings" / "course_settings.toml").read_text()
        assert tomllib.loads(text)["front_page"] == "pages/home.md"
        assert expected_line in text.splitlines()
        assert 'title = "T"' in text



class TestAnnotatableAttachment:
    """The frontmatter annotatable_attachment path (repo-relative) follows a move."""

    def test_moved_asset_updates_annotatable_attachment(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "assets/forms/sheet.pdf": "pdf",
            "assignments/a.md": (
                "---\ntitle: A\nsubmission_types: [student_annotation]\n"
                "annotatable_attachment: assets/forms/sheet.pdf\n---\n\n"
                "annotatable_attachment: assets/forms/sheet.pdf (body text)\n"
            ),
            "assignments/b.md": (
                '---\ntitle: B\nannotatable_attachment: "assets/forms/sheet.pdf"  # the form\n---\nBody\n'
            ),
        })
        run_mv(repo / "assets/forms/sheet.pdf", repo / "assets/forms/worksheet.pdf")
        a = (repo / "assignments/a.md").read_text()
        assert "\nannotatable_attachment: assets/forms/worksheet.pdf\n---\n" in a
        # Only the frontmatter key is a path; the same words in the body are prose.
        assert "annotatable_attachment: assets/forms/sheet.pdf (body text)" in a
        b = (repo / "assignments/b.md").read_text()
        assert 'annotatable_attachment: "assets/forms/worksheet.pdf"  # the form\n' in b

    def test_moved_folder_updates_annotatable_attachment(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, {
            "assets/forms/sheet.pdf": "pdf",
            "assignments/a.md": "---\ntitle: A\nannotatable_attachment: assets/forms/sheet.pdf\n---\nBody\n",
        })
        run_mv(repo / "assets/forms", repo / "assets/handouts")
        a = (repo / "assignments/a.md").read_text()
        assert "annotatable_attachment: assets/handouts/sheet.pdf\n" in a

    def test_unrelated_move_leaves_file_alone(self, tmp_path: Path) -> None:
        text = "---\ntitle: A\nannotatable_attachment: assets/forms/sheet.pdf\n---\nBody\n"
        repo = _make_repo(tmp_path, {
            "assets/forms/sheet.pdf": "pdf", "assets/x.png": "png", "assignments/a.md": text,
        })
        run_mv(repo / "assets/x.png", repo / "assets/y.png")
        assert (repo / "assignments/a.md").read_text() == text
