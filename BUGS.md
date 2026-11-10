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
