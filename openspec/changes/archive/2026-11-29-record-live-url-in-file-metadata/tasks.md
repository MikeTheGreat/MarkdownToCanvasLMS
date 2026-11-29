# Tasks

## 1. URL line text handling (`url_comments.py`)

- [x] 1.1 Add `url_comments.py` with `URL_LINE_RE`, `format_url_line(label, url)` and a natural-sort key for labels; verify with unit tests that `    # URL for OL3: https://x/courses/1/pages/a` matches, `    # delayed_post_at: 2026-01-05` does not, and `OL3 < OL4 < OL10` and `142 < OL3`.
- [x] 1.2 Add `set_url_line(text, label, url)`: update every line with that label in place; else insert into the first group of URL lines in sorted position; else insert directly after the opening `---`; else add a new frontmatter block. Return None for a file that starts with `---` with no closing `\n---\n`, or that contains `\r\n`. Verify with unit tests for each spec scenario in "Placement and order of URL lines", the no-change case (same text returned), and that `convert.parse_frontmatter` gives the same dict before and after (including a frontmatter with a `key: |` block scalar).
- [x] 1.3 Add `strip_url_lines(text)`, which also drops a frontmatter block left empty; verify with unit tests (lines at top, lines moved lower, block with only URL lines, file with no URL lines unchanged byte for byte).
- [x] 1.4 Add `write_preserving_mtime(path, expected_mtime_ns, new_text)`: skip when `st_mtime_ns` differs from the expected value, write, then `os.utime(..., ns=(atime_ns, mtime_ns))`; verify with a test that the mtime after the write equals the mtime before it and the content is new, and that a changed mtime makes it skip.

## 2. Label lookup

- [x] 2.1 Add `course_registry.keys_for(directory, config_path)`, which returns every non-group key whose resolved directory and resolved config (default `course_settings/canvas.toml`) equal the given ones; verify in `tests/test_course_registry.py` with a plain path entry, a `{path, config}` entry, two sections of one directory, a group entry (not returned), a `~` path, and no registry file (empty result).
- [x] 2.2 In `cli.py`, compute the label for `update` after `_resolve_course` and config resolution (the key the run was started with wins when it is among the matches; one match is used; zero or several give None plus a reason) and pass it to `run_sync` / `run_targeted_sync`; verify in `tests/test_cli_course_dir.py` that a walk-up, a path, a key and a group member each give the expected label.

## 3. Setting

- [x] 3.1 Read the top-level `record_canvas_urls` (default true; a non-boolean stops the run with an error naming the key before Canvas is changed) and add it to `_NON_METADATA_SETTINGS_KEYS`; verify with tests that the bad value fails early and that changing the key does not change the `metadata` section hash (`tests/test_settings_sections.py`).

## 4. End-of-run pass in `update`

- [x] 4.1 Add `record_canvas_urls(ctx, label, only_keys=None)` in `sync.py`: filter manifest entries (types, `.md`, not under a quiz `questions/` folder, file exists, not `.canvasignore`d, has a Canvas ID or slug), build the URL from `config.base_url` + `link_rewrite.canvas_content_url` (syllabus: `/courses/<id>/assignments/syllabus`), and call `set_url_line` + `write_preserving_mtime`; warn (not an error) for skipped files; print `Recorded Canvas URLs in N file(s)` when N > 0, each file with `--verbose`; print the no-label notice once when the setting is on and the label is None. Verify with unit tests in `tests/test_sync.py` for each type's URL and for each "Which files get a URL line" scenario.
- [x] 4.2 Call the pass at the end of `run_sync` only in `mode == "real"`, including after a run that collected errors; verify that a real run writes the lines, that `tests/test_update_noop.py` still shows no file changed under `--noop`, and that `--check-as-new-course` writes nothing.
- [x] 4.3 Call the pass at the end of `run_targeted_sync` with `only_keys` set to the target set (`-s` files and the `-t` BFS set); verify with a test that a file outside the target set is not changed.
- [x] 4.4 Integration test: full `update` uploads a page, writes its URL line, and a second run with no change uploads nothing; then a second config (second manifest) synced before the first run's write does not see the file as stale; then a real edit after the second config's sync makes it stale for that config. Covers the "Writing a URL line does not cause an upload" scenarios.

## 5. `cp`

- [x] 5.1 In `cp.py`, write copied `.md` files as `strip_url_lines(source text)` instead of `shutil.copyfile`, compare `.md` files with URL lines stripped on both sides in the conflict check, and scan the stripped text for the source-course URL warning; verify in `tests/test_cp.py` with the "Only URL lines differ", "URL lines removed on copy" and "Frontmatter that held only URL lines" scenarios, and that the existing fresh-mtime test still passes.

## 6. Live check and documentation

- [x] 6.1 On sandbox course 2758791 (see CLAUDE_NOTES/CLAUDE-IN-CHROME.md), run `update` on a test repo with a page, assignment, discussion, quiz, module and syllabus, and open each written URL in Chrome; verify each opens the right item (record the syllabus and module-anchor results in ARCHITECTURE.md).
- [x] 6.2 Update README.md (what the lines are, the label and registry requirement, `record_canvas_urls`, the one-time large diff, `cp` stripping) and ARCHITECTURE.md (the pass, mtime restore and why, label lookup, entry filter, `cp` changes, no format bump); verify that the two docs describe the same behavior as the specs.
- [x] 6.3 Run the full test suite (`uv run pytest`) and verify that it passes; check TODO.md and BUGS.md for items this change affects.
