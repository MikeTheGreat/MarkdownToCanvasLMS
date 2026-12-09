# Known bugs

## `mv` rewrites links inside fenced code blocks

`mv` updates relative links in every `.md` file with `links.transform_links`
(src/markdown_to_canvas/links.py), called from `mv.compute_file_updates`. That
function does not skip fenced code blocks, so a link shown as example text
inside a ```` ``` ```` block is rewritten when the file, or the file the link
names, moves. Everything else in the tool treats fenced code as literal text:
snippet expansion, conditionals and the staleness probe all skip it, and
snippet-link rebasing applies `transform_links` only outside fences.

Found by reading the code on 2026-09-25 while adding snippet-link rebasing; not
yet reproduced with a test.

Likely fix: in `mv.compute_file_updates`, call `transform_links` through
`convert.apply_outside_fences`, as `convert.preprocess_snippets` does, and add
a test that a moved file's fenced example link is unchanged.

## Imported dates have no UTC offset, so Canvas may read them in the wrong time zone

Canvas's IMSCC export writes dates in UTC without an offset: in
`coll101-ol3-12086-f26-college-strategies-export.imscc`, a checkpoint with
`<due_at>2026-11-04T07:59:59</due_at>` has `<all_day_date>2026-11-03</all_day_date>`,
so it is due 23:59:59 Pacific on Nov 3. `import` copies such values unchanged
into `due_dates` (and into commented frontmatter lines), for example
`reply_to_others_due_at = "2026-11-04T07:59:59"`.

Measured on 2026-11-02 in sandbox course 2758791: a checkpoint `dueAt` of
`2026-11-12T23:59:00` (no offset) sent through GraphQL `updateDiscussionTopic`
was stored as `2026-11-13T07:59:00Z`, that is, read as Pacific time, not UTC.
So an imported, offset-less checkpoint date is uploaded 7-8 hours later than
the original (07:59 Pacific the next day instead of 23:59).

Measured on 2026-11-10 in sandbox course 2758791 (course time zone
`America/Los_Angeles`): REST reads offset-less dates the same way. An
assignment created with `due_at=2026-11-12T23:59:00`,
`unlock_at=2026-11-10T07:59:59` and `lock_at=2026-11-13T07:59:59` was stored
as `2026-11-13T07:59:00Z`, `2026-11-10T15:59:59Z` and `2026-11-13T15:59:59Z`.
A quiz (`due_at`, `lock_at`) and a graded discussion (`assignment[due_at]`,
`lock_at`, `delayed_post_at`) gave the same 8-hour shift. So every date that
`import` writes is affected, not only checkpoint dates: assignments,
discussions, quizzes, module `unlock_at`, announcement `delayed_post_at`,
`peer_reviews_assign_at`, and the course `start_at`/`conclude_at`.

Not fixed in the 2026-11-10 review because the fix needs a decision: `Z` keeps
the instant with the smallest change, but date placeholders print the wall
time as written (`date_placeholders` does not convert zones), so a `Z` date
still prints as 07:59 the next day. Converting to the course time zone fixes
both, but needs a mapping from the Rails zone names in `course_settings.xml`.

Likely fix: in `import`, treat an offset-less exported date as UTC and write it
with an explicit offset (either `Z`, or converted to the course's
`default_time_zone` from `course_settings.xml` with that zone's offset), and add
a migration note for repos imported before the fix.

## `update` does not detect Canvas edits to announcements

`_canvas_is_newer` compares the Canvas object's `updated_at`. A discussion topic
response has no `updated_at` (measured on announcements, sandbox course
2758791, 2026-12-08), so `get_canvas_updated_at` returns None and `update`
overwrites an announcement that was edited in Canvas. Discussions use the same
API call and are probably affected too; not measured.

Likely fix: find another field or endpoint that records an edit, or warn that
the check is not possible for these types.

## `publish` with a group key writes every course to the same directory

`publish` accepts a course registry group key (for example `publish 101`, where
`101 = ["13", "14"]`) and runs once for each member. Every run uses the same
`--output-dir` (default `site/`). Each run replaces the output of the run before
it, so only the last member's site stays on disk. The summary still shows
`13: ok, 14: ok`.

Found on 2026-11-04 while adding groups (change `course-registry-multi-keys`).
README.md and ARCHITECTURE.md describe the behavior. No test covers the overwrite.

Likely fix: for a group, write each member to its own directory (for example
`<output-dir>/<member name>`), or refuse a group for `publish` and tell the user
to publish one key at a time.

## `publish` ignores `.canvasignore`

`update` skips every file that `.canvasignore` (or `.gitignore`) excludes.
`publish` does not load the ignore matcher for content: `_discover_type`,
`_find_syllabus` and `collect_reachable` (src/markdown_to_canvas/publish.py)
walk `assignments/`, `modules/` and `pages/` directly. So a file that is kept
off Canvas with `.canvasignore`, and has `published: true`, is put on the
public site.

Found on 2026-11-10 by reading the code, then confirmed with a script: a repo
with `assignments/drafts/key.md` (`published: true`) and
`assignments/drafts/` in `.canvasignore`. `publish.stage()` staged
`assignments/drafts/key.md`; `update --check-as-new-course` did not process it.
Not fixed, because no document says whether `.canvasignore` is meant to apply
to `publish`.

Likely fix: load `load_ignore_matcher(repo)` in `stage()` and skip ignored
files in `_discover_type`, `_find_syllabus` and `collect_reachable`.

## A module item with a non-http link is read as a local file

`parse_module_body` (src/markdown_to_canvas/sync.py) makes an `ExternalUrl`
item only for a link that starts with `http://` or `https://`. Any other link
is resolved as a path. `- [Mail](mailto:a@b.c)` becomes a content item with
`local_path = "modules/mailto:a@b.c"`, and `- [Top](#top)` becomes one with
`local_path = "modules"`. `update` then prints `module item not in manifest
(skipping)`, which does not name the real cause, and retries the module on
every run.

Found on 2026-11-10 by reading the code; confirmed by calling
`parse_module_body` on those lines.

Likely fix: use `links.has_url_scheme()` for the external test (decide first if
Canvas accepts a `mailto:` ExternalUrl item), and report a `#anchor` link as an
error.

## A multiple-choice question with a wrong `correct` value uploads with no correct answer

`quiz._parse_answers_section` gives weight 100 to the answer whose 1-based
number equals `correct`. If `correct` is missing, is larger than the number of
answers, or is a string such as `"2"`, every answer gets weight 0. Nothing
reports this, so the question reaches Canvas with no correct answer. The same
holds for `multiple_answers_question` when `correct` is not a list, and for
`true_false_question` when `correct` is not a boolean.

Found on 2026-11-10 by reading the code; not reproduced against Canvas, so what
Canvas does with such a question is not measured.

Likely fix: in `parse_question_file`, report an error (which skips the quiz)
when no answer of a choice question has weight 100.

## Frontmatter with no newline after the closing `---` is not read

`convert.parse_frontmatter` looks for `"\n---\n"`. A file that ends right after
the closing `---` (no final newline, so no body) has no match, and the whole
file, frontmatter lines included, is treated as the body with no frontmatter.
The page is uploaded with the file name as its title and the frontmatter text
as its content, with no warning.

Found on 2026-11-10 with a script (`pages/n.md` = `"---\ntitle: N\n---"`,
`run_sync(mode="new_course")` reported no problem).

Likely fix: also accept `"\n---"` at the end of the text.

## A freshly imported repo makes `update` report due_dates "errors"

`import` writes every `due_dates` row with all three date keys, and uses an
empty string for a date the item does not have, for example
`{name = "Week 01 Forum", type = "discussion", unlock_at = "", due_at = "2025-09-10T23:59:00", lock_at = ""}`
(`imscc_import._due_dates_rows`). `update` treats an empty value as KEEP but
also prints `WARNING: ...: due_dates entry has empty value for unlock_at,
lock_at — treating as KEEP (use 'KEEP', ... to suppress this warning)` and adds
it to the error list (`sync._resolve_date_overrides`), so the run ends with
"errors occurred". README.md says an empty string means "leave alone". So the
two commands disagree: one writes a value that the other reports.

Found on 2026-11-10 by importing `tests/fixtures/imscc` and running
`update --check-as-new-course` on the result. Not fixed, because the warning is
deliberate (test_due_dates.py checks it) and the fix is a choice.

Likely fix: make `import` write `"KEEP"` for a date the item does not have (the
same meaning, no warning), or stop counting the empty-value notice as an error.

## `prune` deletes without its "in use" protection when Canvas cannot be read

`sync._in_use_resources` finds what the syllabus and the front page use, so
that `prune` does not delete those items. Each lookup is wrapped in
`except Exception: pass`. If the syllabus request fails (a network error, a 5xx
response), the set is empty and `prune --delete` goes on and deletes orphaned
items that the syllabus links to. The docstring of
`canvas_api.get_syllabus_body` says callers degrade on purpose, which is
reasonable for the report-only `find-canvas-orphans`, but not for a delete.

Found on 2026-11-10 by reading the code; not reproduced with a test, because
the behavior is documented as intended.

Likely fix: in `run_prune` (delete and unpublish modes), stop with an error
when the syllabus cannot be read, and treat only a 404 from
`show_front_page()` as "no front page".
