# Tasks

## 1. Measure Canvas behaviour (sandbox course 2758791 only)

- [x] 1.1 Read CLAUDE_NOTES/CLAUDE-IN-CHROME.md; create a scheduled announcement through the API and record the response fields before and after it posts
- [x] 1.2 Measure: update without `delayed_post_at`, reschedule, new date on a posted one, past date, `updated_at` after a scheduled post
- [x] 1.3 Record the results in ARCHITECTURE.md; stop and ask Mike if a result contradicts design.md

## 2. Relative tables and generate-due-dates

- [x] 2.1 `relative_dates.py`: announcement type, item rules, `default_post_time`, lock rule, term range, name sharing and anchor choice, with tests
- [x] 2.2 `generate_due_dates.py`: entry shape, type-strict matching, cutoff and order checks, title warnings, with tests

## 3. update

- [x] 3.1 Add `iter_announcements()` and type-strict matching; coverage warnings, with tests
- [x] 3.2 Validate announcement entries; send dates on upload and override frontmatter, with tests (mock Canvas)
- [x] 3.3 First-post guards (passed time, missing entry), including `--noop`, `-s`/`-t` and `--force-uploads`, with tests
- [x] 3.4 `update_dates()` and the dates-only pass for announcements; never move a posted one; `dryrun.py`, with tests
- [x] 3.5 Test that a rejected create is never retried without `delayed_post_at`

## 4. Format version

- [x] 4.1 Set `FORMAT_VERSION` to 17 and add migration 16 -> 17, with tests

## 5. Other commands

- [x] 5.1 `import`: help comments and the commented `default_post_time` line, with tests
- [x] 5.2 `publish`: test that announcement entries cause no error or warning
- [x] 5.3 `mv`: confirm with a test that moving an announcement keeps its dates matched
- [x] 5.4 Date placeholders ignore announcement entries; `list-titles` lists them; `cp` warns, with tests

## 6. Verify and document

- [x] 6.1 Run the full test suite
- [x] 6.2 Run `generate-due-dates` and `update` against the sandbox course and check the scheduled announcement in Canvas
- [x] 6.3 Update README.md (announcement items, `default_post_time`, skip rules, format 17)
- [x] 6.4 Update ARCHITECTURE.md
- [x] 6.5 Check TODO.md and BUGS.md for items to revise
