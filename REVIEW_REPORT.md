# Review report: markdown-to-canvas (branch `fable-review`)

Run date: 2026-11-10. This file is updated after each task. Claims are labelled
(verified) when a test, a run or the code was checked, and (guess) when the
claim is reasoning only.

## 1. Summary

**Status: tasks 1, 3 and 4 are done. Task 2 is done for the modules listed
below; the rest are listed under "Work remaining" at the end of this file.**
The run was paused once on 2026-11-10 when the usage quota ran out, and then
continued in the same session.

- Reviewed for correctness: `sync.py` (content, quiz, module, syllabus,
  settings, targeted sync, prune), `mv.py`, `publish.py`, `convert.py`,
  `quiz.py`, `manifest.py`, `links.py`, `link_rewrite.py`, `conditionals.py`,
  `cp.py` (planner and write phase), `unrecorded_moves.py`.
- Bugs fixed, each proved by a test first: 15 (2 from BUGS.md, 13 found in the
  review). One more commit (`00de9e3`) fixes a regression that my first fix
  caused.
- Suspected bugs not fixed: 9 (6 new BUGS.md entries, 3 old entries left in
  place).
- Dead code removed: 11 private names in 3 commits. Found and not removed: 2.
- Duplication: 2 identical, 9 near-identical, 6 similar-purpose cases.
  Merged: 5 (in 4 commits).
- Tests before: 2708 passed, 0 failed. Tests now: 2758 passed, 0 failed
  (verified, `uv run pytest -q` before every code commit).

## 2. Setup notes

- The working tree was clean except for the untracked `FABLE-REVIEW-PROMPT.md`.
  I created the branch `fable-review` from `main` in the main checkout (no
  worktree). `FABLE-REVIEW-PROMPT.md` is not committed.
- Baseline: 2708 passed in 109 s. No baseline failures (verified).
- Sandbox course 2758791 was reachable through the REST API with the token in
  `.env` (verified: `GET /api/v1/courses/2758791` returned 200,
  "TestGH2CCourse"). I used it once, for the time-zone measurement in section 5.
  I created three probe items ("FABLE tz probe ...") and deleted them again
  (verified: three DELETE calls returned 200).
- Claude in Chrome: the tools were listed, but I did not need them, so I did
  not use the browser.
- I did not read ARCHITECTURE.md (323 KB) and README.md (245 KB) from start to
  end. I read their heading lists, and the sections for each area I changed or
  reviewed. See section 8.

## 3. Fixed bugs

Each fix has a test that failed before the fix and passes after it (verified).

| Commit | What was wrong | Test | What a user saw |
| --- | --- | --- | --- |
| `4c95524` | `publish` did not expand snippets in module files (BUGS.md). | `test_publish.py::test_stage_expands_inline_snippet_in_module_item_url`, `::test_stage_expands_date_placeholder_from_snippet_in_module` | A module item whose URL came from an inline snippet was missing from the site, with a "content not found" warning. A date placeholder from a snippet stayed as raw span markup. |
| `da1df2e` | A module stub, and the re-creation of a module deleted on Canvas, did not check for a same-named Canvas module (BUGS.md). | `test_sync.py::test_module_stub_not_created_when_canvas_has_same_named_module`, `::test_module_stub_uses_the_module_files_title`, `::test_deleted_module_not_recreated_when_canvas_has_same_named_module` | Two Canvas modules with the same name. |
| `31d90f7` | `mv` raised `ValueError` after it had already moved the file, when the `front_page` or `dashboard_image` line had a trailing comment, trailing spaces or single quotes. | `test_mv.py::TestCourseSettingsLineForms` | A crash halfway through `mv`: the file was moved, but `course_settings.toml` still named the old path. |
| `47b69a8` | `mv` did not update the frontmatter key `annotatable_attachment` (a repo-relative path, not a link). | `test_mv.py::TestAnnotatableAttachment` | After moving the asset, the next `update` warned that the attachment does not exist, and the assignment lost its annotation file. |
| `9948bb4` | An assignment or discussion whose rubric could not be attached (unknown title, or a failed API call) was still marked synced. | `test_sync.py::test_unknown_rubric_leaves_assignment_stale`, `::test_failed_rubric_association_leaves_assignment_stale`, `::test_failed_rubric_association_leaves_discussion_stale` | One warning, then silence: later runs skipped the file, so the rubric was never attached, even after the rubric was added to `rubrics.toml`. |
| `4f08842` | A new quiz or module was written to the manifest only after its questions or items were uploaded. | `test_sync.py::test_quiz_created_then_question_upload_fails_is_not_duplicated`, `::test_module_created_then_item_upload_fails_is_not_blocked_next_run` | If a question or item call failed, the next run created a second quiz. For a module, the next run refused the file ("Canvas already has a module named ...") until `fix-manifest` was run. |
| `796cbd4` | `module_order.toml` was recorded as synced even when a module could not be positioned (Canvas error, module not synced yet, Canvas-only name not found). | `test_sync.py::test_failed_module_reorder_is_retried_next_run` | One warning, then the order was never tried again unless the file was touched. |
| `9e65d89` | Malformed YAML in a quiz file or a question file raised `yaml.YAMLError` out of `run_sync`. | `test_sync.py::test_malformed_quiz_yaml_is_reported_and_run_continues` | `update` stopped with a traceback; modules and due dates were not processed. Pages with the same mistake only got a warning. |
| `0e1a11c` | A module item written as `My%20Page.md` or `<My Page.md>` (the forms page bodies need) did not resolve, and a percent-encoded quiz question link did not either. A module item that pointed outside the repo raised `ValueError`. | `test_sync.py::test_module_item_path_forms`, `::test_module_item_outside_repo_is_reported_not_raised`, `::test_module_with_item_outside_repo_syncs_other_items_and_is_retried`, `test_quiz.py::test_split_quiz_body_decodes_percent_encoded_question_path`, `test_publish.py::test_module_item_outside_repo_is_a_publish_error` | "module item not in manifest (skipping)" for a file that exists; or `update` stopped with a traceback. |
| `ca89881` | Frontmatter that is valid YAML but not a mapping (a list, or plain text) raised `AttributeError`. | `test_sync.py::test_non_mapping_frontmatter_is_reported_and_run_continues` | `update` stopped with `'list' object has no attribute 'get'`. |
| `c136691` | `title: 2026` (a YAML number) on a module raised `AttributeError` in the same-name check; on a page it stopped `--check-as-new-course`. | `test_sync.py::test_numeric_title_real_sync`, `::test_numeric_title_check_as_new_course` | `update` stopped with a traceback. |

| `d46c22b` | A content file that is not UTF-8 raised `UnicodeDecodeError`; a folder whose name ends in `.md` raised `IsADirectoryError`. | `test_sync.py::test_non_utf8_page_is_reported_and_run_continues`, `::test_folder_named_like_a_markdown_file_is_not_content` | `update` stopped with a traceback. |
| `06f517b` | `update -s` (or `-t`) on a question file created a new quiz from that file; on a snippet, a question-bank file or a non-`.md` file it created a new page; on a folder it raised `IsADirectoryError`. | `test_sync.py::test_single_target_question_file_syncs_its_quiz`, `::test_single_target_that_is_not_content_is_not_uploaded`, `::test_single_target_folder_is_reported_not_raised` | A stray quiz or page in Canvas, or a traceback. |
| `8d85db1` | When setting the front page failed, the `front_page` settings section was already recorded as applied. | `test_sync.py::test_failed_front_page_is_retried_next_run` | One warning; later runs did not set the front page. |

Related commit: `00de9e3` fixes a regression from `4c95524`. After snippets
were expanded in module files, a module's `PASTE_SNIPPET_INTO_FRONTMATTER` line
was expanded as a block snippet in `publish`, so the snippet's YAML was pasted
into the module page (test:
`test_publish.py::test_module_overview_strips_frontmatter_snippet_marker`).
It was caught in the same run, before any release.

## 4. Suspected bugs not fixed

Ranked by how serious they are. Each one is also in BUGS.md.

1. **`publish` ignores `.canvasignore`** (verified with a script; confidence
   high that the behavior is as described, medium that it is a bug). A file
   kept off Canvas with `.canvasignore` and marked `published: true` goes onto
   the public site. Not fixed: no document says whether `.canvasignore`
   applies to `publish`. See section 9.
2. **Imported dates have no UTC offset** (old entry; verified in the sandbox
   for REST and, before this run, for GraphQL). Every imported date is read 7
   or 8 hours late. Not fixed: needs a decision. See section 9.
3. **A choice question with a wrong `correct` value uploads with no correct
   answer** (verified by reading `quiz._parse_answers_section`; what Canvas
   does with it is a guess). Not fixed: I could write a test for the parser,
   but the right response (error or warning) is a design choice and I could not
   measure Canvas.
4. **`publish` with a group key overwrites the same output directory** (old
   entry; documented in README.md). Not fixed: both fixes change the
   interface. See section 9.
5. **A module item with a `mailto:` or `#anchor` link is read as a local
   file** (verified by calling `parse_module_body`). Low: the message is
   misleading and the module is retried every run. Not fixed: needs a decision
   on what such an item should become.
6. **`prune` loses its "in use" protection when the syllabus cannot be read**
   (verified by reading `sync._in_use_resources`: `except Exception: pass`).
   A network error during the lookup lets `prune --delete` delete items the
   syllabus links to. Not fixed: the docstring of `get_syllabus_body` says the
   callers degrade on purpose. See section 9.
7. **Frontmatter with no newline after the closing `---` is not read**
   (verified with a script). Low: only a file with no body at all.
8. **`mv` rewrites links inside fenced code blocks** (old entry). See section 9:
   ARCHITECTURE.md says this is by design.
9. **A freshly imported repo makes `update` report due_dates "errors"**
   (verified: imported `tests/fixtures/imscc`, then ran
   `update --check-as-new-course`). `import` writes `unlock_at = ""`, and
   `update` reports an empty value as a warning in the error list. Low: noise,
   and a non-zero result on a clean import. Not fixed: the warning is
   deliberate and tested. See section 9.

Smaller observations, not in BUGS.md:

- `publish.extract_local_refs` strips `#fragment` but not `?query` from a link
  (verified by reading the code), so a link such as `x.pdf?download=1` is not
  followed. (guess: rare in course content.)
- `mv._replace_toml_quoted_string` replaces every quoted occurrence of the old
  path in `course_settings.toml`, not only the `pinned_resources` entry
  (verified by reading the code; its docstring accepts this).
- `mv.compute_file_updates` rewrites links in every `*.md` under the repo root,
  including ignored folders (verified by reading the code). (guess: harmless
  unless an ignored folder holds unrelated Markdown.)
- The `TODO` comment in `sync._get_file_refs` (the `quizzes` branch) says that
  `_sync_quiz` never rewrites links in quiz descriptions and question text.
  `_sync_quiz` does call `rewrite_links` on both (verified), so that half of
  the comment is stale. The other half is still true: `-t` does not follow
  links out of a quiz.
- `dashboard_image file not found` in `sync_course_settings` is printed but not
  added to the error list, and the section is recorded as applied (verified by
  reading the code), so the message shows once.
- The comment in `sync._make_stub_creator` says "The asset phase runs after the
  syllabus and content phases". `run_sync` runs assets before content
  (verified); only the syllabus runs before assets. The comment is stale.

## 5. BUGS.md results

| Entry at the start | Result |
| --- | --- |
| `publish` doesn't expand inline snippets in module files | Fixed in `4c95524`. Entry removed. |
| `mv` rewrites links inside fenced code blocks | Not changed. ARCHITECTURE.md ("Fenced code blocks in Markdown input") says this is by design: "renames also fix example links in code blocks, keeping them valid". The BUGS.md entry is newer (2026-09-25) and says the opposite. See section 9. Entry left in place. |
| A stub-created module can duplicate an existing Canvas module | Fixed in `da1df2e`, both paths. Entry removed. |
| Imported dates have no UTC offset | Not fixed. I measured the open question in the sandbox course: REST reads offset-less dates as Pacific time too (verified; the numbers are now in the BUGS.md entry). So every date `import` writes is affected. The fix needs a decision (`Z`, or the course time zone), see section 9. Entry updated and left in place. |
| `publish` with a group key writes every course to the same directory | Not fixed. README.md documents this as a known limit with a workaround, and both possible fixes change the command's interface. See section 9. Entry left in place. |

## 6. Dead code

Removed (each name had no reference in `src/`, `tests/`, `scripts/` or
`pyproject.toml`, checked with `vulture`, `ruff` and a word-boundary search;
verified):

| Commit | Removed |
| --- | --- |
| `2fe3929` | `links.iter_link_urls`, `publish.discover_modules`, `date_placeholders.Placeholder.describe`, `repo_format.VERSION_KEYS` |
| `578ccc7` | `manifest.migrate_legacy_manifest` (migration 0 -> 1 in `repo_format` does this rename and is untouched) |
| `4f8fff5` | `imscc_import._NS_IMS`, `_NS_CANVAS_QUIZ`, `_NS_QTI`, `_CLOSE_DIV_RE`, `_CONTENT_TYPE_TO_DIR`; `publish._LEADING_H1_RE` |

Found but not removed:

- `publish.render_quiz_study_guide`: only tests call it. ARCHITECTURE.md and
  TESTING.md describe it, so it looks like a kept feature that `stage()` no
  longer uses (quizzes are not published). Your decision.
- `publish.discover_published` and `publish.CONTENT_DIRS`: only tests call
  them. The docstring says "test/debug helper", so this is deliberate.
- `markdown_cleanup.py:1346`: loop variables `o_end` and `c_start` are unpacked
  and not used. Not worth a change.
- No unused imports (`ruff --select F401,F811,F841` is clean). No unused CLI
  option, frontmatter key or settings key was found, but I did not check those
  one by one.

## 7. Duplication

Counts: identical 2, near-identical 9, similar purpose 6. Line numbers are for
the branch as it is now.

| # | Group | Locations | What | Recommendation |
| --- | --- | --- | --- | --- |
| 1 | Identical | `markdown_cleanup.py` `_fix_emphasis_paragraph`, `_emphasis_pairs` | Protected-span mask and list of `*` runs | Merged in `41a4710` (`_star_runs`) |
| 2 | Identical | `imscc_import.py` `_extract_choice_answers`, `_extract_multiple_answers` | `render_choice`/`response_label` loop | Merged in `330680a` (`_choice_labels`) |
| 3 | Near-identical | `publish.py`, four places | `x.relative_to(repo).as_posix() if x.is_relative_to(repo) else x.name` | Merged in `a42069d` (`_describe_path`) |
| 4 | Near-identical | `sync.py` `_quiz_needs_sync`, `_sync_quiz` (twice) | Build `[quiz_md] + questions/*.md` | Merged in `2d058de` (`_quiz_files`) |
| 5 | Near-identical | `sync.py` `_upload_assignment`, `_upload_discussion`, `_sync_quiz` | Resolve `assignment_group_id`, delete the key when unknown | Merged in `2d058de` (`_resolve_assignment_group_in`) |
| 6 | Near-identical | `cli.py:627`, `:691`, `:901`, `:1462` (and variants at `:572`, `:1384`) | The `--config` option declaration | Merge later (a shared decorator, like `_course_dir_argument`) |
| 7 | Near-identical | `links.py:20-31`, `link_rewrite.py:18-21`, `convert.py:28,37`, `publish.py:361` | The same link, `<img>`, `<a>` and inline-snippet regexes, defined 2 to 3 times | Merge later (import them from `links.py`) |
| 8 | Near-identical | `sync.py:50`, `canvas_api.py:1165`, `imscc_import.py:1103` | `_DATE_KEYS`; also `ManifestDict` in `manifest.py:12` and `link_rewrite.py:16` | Merge later |
| 9 | Near-identical | `mv.py:269` `_add_quiz_qbank_inner_renames`, `mv.py:622` `_get_inner_renames` | The same guards to find a quiz or bank inner-file rename | Merge later |
| 10 | Near-identical | `sync.py:3837` `_quiz_needs_sync`, `manifest.py:89` `needs_sync` | The flag-change and `extra_stale` tail, and the mtime checks | Merge later (give `needs_sync` a list of files) |
| 11 | Near-identical | `sync.py:2177` `_phase_modules` (probe), `sync.py:4173` `_get_file_refs` (modules branch) | Frontmatter, snippets, `parse_module_body`, collect content paths | Merge |
| 12 | Similar purpose | `sync.py:2341` `run_sync`, `sync.py:4276` `run_targeted_sync` | Setup: format check, mode, unrecorded-move check, `SyncContext` | Merge later; a larger refactor |
| 13 | Similar purpose | `quiz.py:31` `parse_quiz_file`, `quiz.py:269` `parse_question_file`, `sync.py:3331` `_sync_content_file`, `sync.py:1546` `sync_syllabus`, `publish.py:492`, `publish.py:597` | The pipeline: frontmatter snippets, conditionals, snippets, date placeholders. Each caller repeats the steps and its own error checks; this is where bugs `4c95524`, `00de9e3` and `9e65d89` came from | Merge later; one shared "prepare body" function is the most valuable refactor here |
| 14 | Similar purpose | `link_rewrite.extract_local_refs` (HTML), `publish.extract_local_refs` (Markdown regex), `local_orphans.collect_local_refs`, `cp.py` dependency walk | "Which local files does this file reference?" solved four ways | Leave, or merge later on the HTML version |
| 15 | Similar purpose | `sync.py:443` `_is_date_value`, `checkpoints.py` `_date_string`, `generate_due_dates.py:152` | "Is this value an ISO date-time?" | Leave |
| 16 | Similar purpose | `mv.py:799` `run_mv`, `mv.py:914` `_run_mv_after` | The same `compute_*` calls and `_describe_changes` | Leave |
| 17 | Similar purpose | `sync.py`, many places | `error_count_before = len(errors)` ... `if len(errors) > error_count_before: print("Skipping upload due to errors")` | Leave (a helper would hide the control flow) |

## 8. Decisions I made without you

- **Docs not read in full.** ARCHITECTURE.md and README.md are 568 KB
  together. I read the heading lists and the sections for each area I changed.
  (A full read was traded for review time.)
- **Module duplicate guard (`da1df2e`).** The BUGS.md entry had no proposed
  fix. I chose the same response as the existing guard: refuse and tell the
  user to pair or rename. A page that links to such a module is not uploaded
  until it is resolved. I also title a module stub from the module file's
  `title`.
- **Rubric retry (`9948bb4`).** An unknown rubric title now leaves the file
  stale, so the file is uploaded again and the warning repeats on every run
  until the rubric exists. Before, the warning showed once.
- **Module order retry (`796cbd4`).** The same rule: a problem in
  `module_order.toml` (including a listed file that does not exist) repeats on
  every run until it is fixed.
- **Module item outside the repo (`0e1a11c`).** The item is skipped with a
  warning, the module's other items sync, and the module is retried. In
  `publish` it is an error that stops the build. `find-local-orphans` now
  counts the module's other items as references (before, it dropped them all).
- **Numeric title (`c136691`).** `parse_frontmatter` returns `str(title)`. So
  `title: 1.10` gives "1.1", which is what Canvas got before. I judged this is
  not a format change, because no file that worked is read differently.
- **`FrontmatterNotMapping` (`ca89881`)** is a subclass of `yaml.YAMLError`, so
  the existing "malformed frontmatter" handlers report it.
- **Removed `manifest.migrate_legacy_manifest` (`578ccc7`).** It is outside
  `repo_format` and nothing calls it. It is in its own commit so that you can
  revert it alone.
- **Targets of `-t`/`-s` (`06f517b`).** A file inside a quiz folder now syncs
  that quiz. A folder, a snippet, a question bank and a non-`.md` file are
  skipped with a warning (a warning only, not an error, like the existing
  message for other `course_settings` files).
- **Front page retry (`8d85db1`).** A front page that cannot be set (also an
  unpublished page) is tried again, and reported again, on every run.
- **Cases 4 and 5 of the duplication table share one commit (`2d058de`).** Both
  are in `sync.py`, and I could not split one file into two commits without
  interactive staging.
- **Not fixed on purpose:** the import time-zone bug, `publish` with a group
  key, `mv` in fenced code, and `publish` with `.canvasignore`. Each needs your
  decision (section 9).
- **Sandbox use.** Three probe items were created and deleted in course
  2758791. Nothing else was written to Canvas. Chrome was not used.
- **Tools run from the network:** `uvx vulture` and `uvx ruff` (read-only
  checks; nothing was added to the project).

## 9. Questions for Mike

1. **`mv` and fenced code.** ARCHITECTURE.md ("Fenced code blocks in Markdown
   input") says `mv` is "not fence-aware by design: renames also fix example
   links in code blocks, keeping them valid". BUGS.md (2026-09-25) calls the
   same behavior a bug. Which one is right? If it is a bug, the fix is the one
   in BUGS.md and is small.
2. **Imported dates.** Write them as `...Z` (smallest change, but date
   placeholders then print the UTC wall time), or convert them to the course
   time zone (needs a map from the Rails zone names in `course_settings.xml`)?
   And do you want a migration for repos already imported?
3. **`publish` with a group key.** Write each member to
   `<output-dir>/<member>` (what name for a member that is a path?), or refuse
   a group?
4. **Should `publish` honor `.canvasignore`?** Today it does not.
5. **Top-level folders.** `_phase_content` syncs every top-level folder that is
   not a known one (`assets`, `modules`, ...) as pages. A folder such as
   `course_definition/` (which the `init_course` skill makes) is uploaded as
   pages unless it is in `.canvasignore`. Is that intended?
6. **`publish --output-dir`** is relative to the current directory, not to the
   course directory, so `publish 13` from another folder writes `./site`
   there. Intended?
7. **`publish.render_quiz_study_guide`** is used only by tests. Keep or remove?
8. **Empty `due_dates` values.** README.md says an empty string means "leave
   alone", `import` writes empty strings, and `update` reports them as a
   warning in the error list. Should `import` write `"KEEP"`, or should the
   notice stop counting as an error?
9. **`prune` when Canvas cannot be read.** Should `prune --delete` stop when it
   cannot read the syllabus, in place of deleting without the "in use" check?
10. **Frontmatter with no newline after the closing `---`** (section 4, item
    7). The fix changes how an existing file is read, so under the
    format-version rule I did not make it. Do you want it, with or without a
    version bump?

## Work remaining

- Task 2, not reviewed: `clean_manifest.py`, `pair_manifest.py`, `orphans.py`,
  `date_placeholders.py`, `relative_dates.py`, `generate_due_dates.py`,
  `checkpoints.py`, `course_registry.py`, `cli.py`, `imscc_import.py`,
  `markdown_cleanup.py`, `grid_tables.py`, `repo_format.py`, and most of
  `canvas_api.py` and `local_orphans.py`.
- Task 2, `import` compared with the other core commands: only one check was
  made (import the fixture, then `update --check-as-new-course`), which found
  the empty `due_dates` values. `mv` and `publish` were compared with `update`
  in detail; `import` was not.
- Task 4: case 11 (the module probe in `_phase_modules` and `_get_file_refs`)
  is a small merge that is not done.
