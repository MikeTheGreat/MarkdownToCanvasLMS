# Review report: markdown-to-canvas (branch `fable-review`)

Run date: 2026-11-10. This file is updated after each task. Claims are labelled
(verified) when a test, a run or the code was checked, and (guess) when the
claim is reasoning only.

## 1. Summary

In progress. Task 1 (BUGS.md) is done; tasks 2 to 4 follow.

- Tests before: 2708 passed, 0 failed (verified, `uv run pytest -q`).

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

## 4. Suspected bugs not fixed

(filled in at the end)

## 5. BUGS.md results

| Entry at the start | Result |
| --- | --- |
| `publish` doesn't expand inline snippets in module files | Fixed in `4c95524`. Entry removed. |
| `mv` rewrites links inside fenced code blocks | Not changed. ARCHITECTURE.md ("Fenced code blocks in Markdown input") says this is by design: "renames also fix example links in code blocks, keeping them valid". The BUGS.md entry is newer (2026-09-25) and says the opposite. See section 9. Entry left in place. |
| A stub-created module can duplicate an existing Canvas module | Fixed in `da1df2e`, both paths. Entry removed. |
| Imported dates have no UTC offset | Not fixed. I measured the open question in the sandbox course: REST reads offset-less dates as Pacific time too (verified; the numbers are now in the BUGS.md entry). So every date `import` writes is affected. The fix needs a decision (`Z`, or the course time zone), see section 9. Entry updated and left in place. |
| `publish` with a group key writes every course to the same directory | Not fixed. README.md documents this as a known limit with a workaround, and both possible fixes change the command's interface. See section 9. Entry left in place. |

## 6. Dead code

## 7. Duplication

## 8. Decisions I made without you

## 9. Questions for Mike
