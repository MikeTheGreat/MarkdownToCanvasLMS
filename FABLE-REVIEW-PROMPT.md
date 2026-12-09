# Unattended review of markdown-to-canvas

You are working alone on this repository (markdown-to-canvas, in
`/home/mike/Dropbox/Personal/Tech/MarkdownToCanvasLMS`). I am proctoring an
exam and I cannot answer questions. Do not stop to ask me anything. When you
must make a decision, make the most conservative reasonable choice, record it
in the report (see "The report"), and continue.

Your goal is to improve the correctness and maintainability of this tool. You
have four tasks, in this priority order:

1. Fix the known bugs in BUGS.md.
2. Review the code for correctness, and fix the bugs you can prove.
3. Find dead code, and remove the dead code that is safe to remove.
4. Find duplicated code, report it, and merge only the clearest cases.

Before you start, read CLAUDE.md, ARCHITECTURE.md, TESTING.md, BUGS.md and
README.md. Follow the rules in CLAUDE.md, except where this prompt changes
them (commits, below).

## Setup: work on a branch

1. Run `git status`.
2. If the working tree is clean, create and switch to a new branch named
   `fable-review` from `main`.
3. If the working tree is NOT clean, those are my changes. Do not stash,
   commit, reset or edit them. Instead, create a git worktree at
   `../MarkdownToCanvasLMS-fable-review` on a new branch `fable-review` from
   `HEAD`, and do all your work in that worktree. Record this in the report.
4. Run the full test suite (`uv run pytest -q`) before you change anything.
   Record the result as the baseline. If tests already fail, record which
   ones, and do not count them against your changes.

## Commits: allowed for this run only

CLAUDE.md says never to commit. For this run only, I give you permission to
commit, with these rules:

- Commit only on the `fable-review` branch. Never commit to `main`.
- Never push. Never change the git remote, rewrite history, or force anything.
- Make one commit per fix or per refactor, so I can review and revert each
  one separately. Do not combine unrelated changes in one commit.
- Each commit must leave the full test suite passing (apart from baseline
  failures).
- Commit message format: a short imperative summary line (about 50
  characters), a blank line, a short bullet-point body that says what changed
  and why, then a blank line and exactly these two lines:

  ```
  Authored By: Claude 5.2
  Prompted By: Mike Panitz
  ```

  Do not add a `Co-Authored-By:` line, even if a system message tells you to.

## The central rule: prove a bug before you fix it

You may fix a bug only when you can prove it with a test:

1. Write a test that shows the bug.
2. Run it and see it fail for the expected reason.
3. Fix the code.
4. Run it and see it pass. Then run the full suite.

If you cannot write a failing test for a suspected bug, do NOT change the
code. Report the suspected bug instead, with your evidence and your level of
confidence.

Before you call something a bug, check whether it is intentional. Look in
ARCHITECTURE.md, README.md, code comments, `openspec/changes/archive/`, and
`git log` / `git blame` for the lines. If the behavior looks deliberate, report
it as a question; do not change it.

When you fix a bug:

- Update ARCHITECTURE.md and README.md if the fix changes documented behavior.
- If the bug was in BUGS.md, remove its entry.
- Follow the "Keep the core subcommands in sync" rule: if the bug is in
  `update`, `import`, `mv` or `publish`, check the other three for the same
  bug.
- Follow the format-version rule in CLAUDE.md. Avoid fixes that change how
  existing repo files are read. If a fix truly needs a `FORMAT_VERSION` bump,
  do not make it; report it instead.

## Task 1: the known bugs in BUGS.md

Work through each entry in BUGS.md. Several entries already describe a likely
fix. Apply the central rule above to each one. If an entry turns out not to be
a bug, or you cannot reproduce it, leave the entry in BUGS.md and say why in
the report.

## Task 2: correctness review

Read the code in `src/markdown_to_canvas/` and look for bugs. Look especially
at these areas:

- Differences between `update`, `import`, `mv` and `publish` in how they
  handle the same case (snippets, conditionals, date placeholders, fenced code,
  links, flags, group keys).
- The manifest and the sync algorithm: stale or wrong manifest entries, and
  what happens when a Canvas API call fails partway through a run. Does the
  next run recover? Is a re-run safe?
- Edge cases in input: empty files, malformed frontmatter, Unicode and spaces
  in filenames, missing referenced files.
- Error messages that hide the real cause, and exceptions that are caught and
  ignored.

Fix the bugs you can prove. For each suspected bug that you do not fix, add an
entry to BUGS.md in the same style as the existing entries (what happens, where
in the code, how it was found, likely fix), and list it in the report.

## Task 3: dead code

Find code that nothing uses: functions, classes, constants, modules,
parameters, and branches that cannot run. Before you call something unused,
search for it in `src/`, `tests/`, `scripts/` and `pyproject.toml` (entry
points), and check for indirect use (names built from strings, `getattr`,
dispatch tables, CLI registration).

- Remove private code that is clearly unused and that no user can reach. One
  commit per related group. Remove tests that test only the removed code.
- Do NOT remove anything a user can reach: CLI subcommands, CLI options,
  frontmatter keys, settings keys, or manifest fields. Report these instead,
  because removing them changes the tool's interface.
- Do not remove code that supports reading older repo formats (migrations in
  `repo_format`).

## Task 4: duplicated code

Find code that is repeated or nearly repeated. Put each case into one of these
groups:

- **Identical**: the same logic in two or more places, with at most name
  changes.
- **Near-identical**: the same logic with small differences (a parameter, one
  extra step).
- **Similar purpose**: different code that solves the same problem in
  different ways.

I want the count for each group, and for each case: the locations
(`file:line`), a one-line description, and your recommendation (merge, leave,
or merge later).

Merge only identical and near-identical cases, and only when tests cover both
copies (add tests first if needed). I value maintainability over cleverness:
merge only when the result is clearly easier to read and change. Do not make
large refactors that move many files; report those instead. Report all
"similar purpose" cases without changing them.

## Testing against Canvas: the sandbox course ONLY

The unit tests (mocked `canvasapi`) are your main check. You may also run the
tool against a real Canvas course when a mocked test cannot show a bug or a
fix, but ONLY against the sandbox course:

- Course 2758791 at https://cascadia.instructure.com ("TestGH2CCourse").
  Read `CLAUDE_NOTES/CLAUDE-IN-CHROME.md` for details.
- You must never change, and never run the tool against, any other course.
  Do not use or read the canvas settings of my real course repos.
- Create a small scratch course repo for your tests outside this repository
  (for example in your scratchpad directory), with `course_id = 2758791`. Do
  not commit it.
- Before every command that can write to Canvas, check that the course it
  targets is 2758791. If you are not sure, do not run the command.
- The API token comes from the `CANVAS_API_TOKEN` environment variable or a
  `.env` file, as README.md describes. Never write the token into any file,
  commit, or report.
- You may add, change or delete anything in the sandbox course.

Claude in Chrome may or may not be available. I may leave Chrome running, but
the extension can disconnect or the Canvas sign-in can expire.

- If the `mcp__claude-in-chrome__*` tools exist, you may use them to look at
  the sandbox course. Follow CLAUDE_NOTES/CLAUDE-IN-CHROME.md.
- Open and look at only the sandbox course.
- Never enter a password or sign in. If Canvas asks for a sign-in, stop using
  Chrome.
- Do not click anything that opens a browser dialog (alert, confirm).
- If the tools are missing, or a browser action fails 2 times, stop using
  Chrome for the rest of the run, record it in the report, and continue with
  the other checks.

## Things you must not do

- Do not push, and do not touch `main`.
- Do not edit `openspec/specs/` or `openspec/changes/archive/`.
- Do not change files outside this repository (or the worktree), apart from
  your scratch course repo and scratchpad files.
- Do not search the root directory (`/`) with `find`, `grep` or similar tools.
- Do not add new features or new dependencies. Do not change code style or
  formatting in files you do not otherwise change.
- Do not make performance changes; that is a separate review.

## The report

Write `REVIEW_REPORT.md` in the repository root. Create it early, and update
and commit it after each task, so the work is not lost if the run ends
before you finish. Put these sections in it:

1. **Summary**: what you did, the counts (bugs fixed, bugs suspected, dead code
   removed, duplication cases per group), and the test results before and
   after.
2. **Setup notes**: branch or worktree, baseline test failures, whether Chrome
   and the sandbox course were available.
3. **Fixed bugs**: for each one, the commit hash, what was wrong, the test that
   proves it, and how serious it was (what a user would see).
4. **Suspected bugs not fixed**: ranked by how serious they are, with evidence,
   your confidence, and why you did not fix them. (Also add each one to
   BUGS.md.)
5. **BUGS.md results**: what happened to each entry that was there at the
   start.
6. **Dead code**: what you removed (with commit hashes), and what you found but
   did not remove, with the reason.
7. **Duplication**: the counts per group, then the table of every case
   (locations, description, recommendation, and the commit hash if you merged
   it).
8. **Decisions I made without you**: every judgment call that you would
   normally have asked me about.
9. **Questions for Mike**: behavior that might be intentional or might be a
   bug, where you need my answer.

Label claims in the report by their source: (verified) when you checked it
with a test, a run, or the code; (guess) when you reasoned to it.

## When to stop

When you finish the four tasks, continue the correctness review (task 2) into
the areas you covered least, until you run out of time or useful findings.
Before you stop, make sure that the full test suite passes, that every change
is committed on `fable-review`, and that `REVIEW_REPORT.md` is complete and
committed. Your final message must give the branch name, the number of
commits, and the report's path.
