# Design

## Context

- `relative_dates.CONTENT_TYPES` allows only `assignment`, `discussion`, `quiz`.
- `iter_gradeable_content()` drives coverage warnings, the dates-only pass, `list-titles` and title warnings. It does not read `announcements/`.
- `_upload_announcement()` forwards frontmatter `delayed_post_at` and `lock_at` unchanged.
- Canvas has no draft state for announcements. A wrong date can post to students, and the tool cannot un-post.

## Goals / Non-Goals

**Goals:** compute posting dates each term; never post early or late by accident.

**Non-Goals:** quoting `delayed_post_at` with a date placeholder; changing `published: false`; fixing offset-less imported dates (BUGS.md); showing announcements in `publish`.

## Decisions

Confirmed by Mike on 2026-12-08:

1. The posting date comes from a relative-table item with `type = "announcement"`, is written to `due_dates` as `delayed_post_at`, and is sent by `update`. (Presented as the base plan; Mike did not object.)
2. New `default_post_time`; an item's `ABS_TIME` wins; without the setting, `default_due_time`.
3. A passed posting time on a first upload: skip with a warning.
4. `lock_offset` is supported, from the posting date. `lock_relative_default` does not apply.
5. Relative item but no `due_dates` entry on a first upload: skip with an error.

Constraint from the project rules: format version 16 -> 17 with a migration.

## Implementation approach

- Keep announcements out of `iter_gradeable_content()`, because quizzes, rubrics and checkpoints depend on it. Add `iter_announcements()` and call it where needed.
- Make entry matching type-strict for announcements in one place (`find_due_date_override`, `_find_entry`, `title_warnings`, placeholder `find_entry`), so an untyped entry never matches an announcement.
- Put both first-post guards in `_sync_content_file()` before link rewriting, next to the `published: false` skip, so a skipped announcement creates no stubs. It then has no manifest entry, so existing deferred-link handling covers links to it.
- Extend `update_dates()` for `announcement` and cache `resolved_dates` on its manifest entry.
- `_retry_without_dates` strips only the nested `assignment` dates, so it does not drop `delayed_post_at` (verified in `canvas_api.py`). Keep that, and add a test.

## Canvas behaviour

| Behaviour | Status |
| --- | --- |
| Announcements cannot be drafts | Verified earlier (ARCHITECTURE.md) |
| Offset-less dates are read in the course time zone | Verified for `delayed_post_at` on a graded discussion (BUGS.md) |
| A future `delayed_post_at` on create schedules the announcement | Unverified for the API path (README says it does) |
| A re-upload without `delayed_post_at` keeps the schedule | Unverified. Could post early. |
| A new `delayed_post_at` on a scheduled announcement reschedules it | Unverified |
| A `delayed_post_at` on a posted announcement | Unverified. Could hide it from students. Never sent. |
| Which response field shows "already posted" | Unverified |
| A past `delayed_post_at` posts immediately | Unverified |
| A scheduled post changes `updated_at` | Unverified. Could make the newer-on-Canvas check skip later uploads. |

Measure these in sandbox course 2758791 before writing the `update` code (task group 1).

## Manifest

Announcement entries gain the existing `resolved_dates` key. An entry without it is applied once. The only migration is the format stamp.

## Overwrite safeguards

The change overwrites only posting and lock dates of announcements that have a `due_dates` entry. Entries match by explicit type and exact title. Posted announcements keep their posting date. `--noop` shows each change first.

## Risks / Trade-offs

- [The skip warning for a passed date repeats on every run] -> Accept. Set `published: false` to silence it.
- [A first upload after the posting time silently loses a reminder] -> The warning names the file and the date. To post it, give the entry a future date.
- [`dont_reschedule_dates_before` keeps an old posting date] -> Same behaviour as other dates.

## Migration Plan

`upgrade` adds the commented `default_post_time` line and stamps manifests. To go back, revert the tool and the repo changes in git.

## Open Questions

These are proposed defaults that the specs assume. Mike has not confirmed them.

1. Posting dates before `first_day` are accepted (welcome messages). Other items keep the current error.
2. `clamp_lock_at_to_last_day_of_term` does not apply to announcements.
3. A posted announcement never gets a new `delayed_post_at`; a notice is printed.
4. `delayed_post_at` accepts only a date with a UTC offset, no `NONE` or `KEEP`.
5. An announcement requires an explicit `type`; its title may equal that of an assignment or quiz.
6. The missing-entry guard looks at every relative table, not only `default`.
7. A frontmatter-only past date keeps today's behaviour.
8. Date placeholders ignore announcement entries; `list-titles` lists them; `cp` warns about them.
