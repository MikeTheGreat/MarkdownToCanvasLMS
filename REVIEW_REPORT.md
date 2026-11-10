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

(filled in below as fixes land)

## 4. Suspected bugs not fixed

## 5. BUGS.md results

## 6. Dead code

## 7. Duplication

## 8. Decisions I made without you

## 9. Questions for Mike
