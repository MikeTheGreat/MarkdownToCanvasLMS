# Design

## Context

See proposal.md for the motivation and specs/ for the required behavior.

Current state that shapes the approach (all verified in the code on 2026-11-29):

- Staleness is `file mtime > entry.last_synced` (`manifest.needs_sync`). Each
  config file has its own manifest (`.manifest-<config stem>.toml`), so two
  sections of one repo (OL3, OL4) keep separate `last_synced` times for the
  same file.
- Each manifest entry has enough data to build a URL:
  `link_rewrite.canvas_content_url(entry, course_id)` returns the
  course-relative path for page, assignment, discussion, announcement, quiz
  and module entries. The syllabus entry (`canvas_type = "syllabus"`, key
  `course_settings/syllabus.md`) is not covered by it.
- `convert.parse_frontmatter` splits on a leading `---\n` and the first
  `\n---\n`. A block of comments only parses to `{}`. BUGS.md lists the case
  of a file that ends right after the closing `---` (no newline): it is read
  as having no frontmatter.
- `markdown_cleanup.FRONTMATTER_COMMENT_INDENT` (4 spaces) is the house
  indent for frontmatter comment lines.
- `cli._resolve_course` knows the registry key only when the course was given
  as a key or as a group member. A path or a walk-up has no key.
- `compute_settings_section_hashes` treats each unknown top-level key of
  `course_settings.toml` as Canvas course metadata.
- `cp` copies with `shutil.copyfile` so that copies get a fresh mtime.

## Goals / Non-Goals

**Goals:**

- One URL line per section in each tracked Markdown file, kept correct by every
  full `update`.
- No extra Canvas traffic and no manifest change because of the lines.

**Non-Goals:**

- URLs for question banks, assets, snippets or quiz question files.
- Removing lines for old sections or old terms.
- Reading the lines back. The tool never uses them as data.
- Changes to `import`, `mv` or `publish`.

## Decisions

Confirmed by the user in the explore session:

1. **Restore the mtime instead of changing the manifest.** After the write,
   `os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))` with the `stat`
   taken just before the write. Alternatives: (A) set this section's
   `last_synced` to now, which makes every other section upload the file
   again and, with two sections, makes them take turns uploading it; (C) also
   change the other sections' manifests, which is correct but lets one run
   edit another section's manifest. Restoring the mtime keeps the sections
   independent and needs no manifest change. Correctness: when the file was
   current for a manifest before the write, its old mtime is not after that
   manifest's `last_synced`, so it stays current; when it was stale, it stays
   stale.
2. **Backfill from the manifest at the end of the run.** A single pass after
   the last phase of `run_sync` (and of `run_targeted_sync`, restricted to the
   target set) walks the manifest, not the upload results. This also covers
   files uploaded by earlier versions of the tool. Because the pass reads each
   file again at the end, an edit that the user saved during the upload is
   kept: the pass works on the new text and restores the new (later) mtime,
   so the file stays stale and the next run uploads it.
3. **Label by reverse registry lookup.** New
   `course_registry.keys_for(directory, config_path)`: every non-group entry
   whose resolved directory and resolved config (default
   `course_settings/canvas.toml`) are equal to the run's. No match: no lines,
   one notice. The CLI computes the label and passes it to `run_sync` /
   `run_targeted_sync` (new parameter `url_label: str | None`).
4. **Types:** page, assignment, discussion, announcement, quiz main file,
   module, syllabus.
5. **Lines for other labels are never removed.**
6. **Switch:** top-level `record_canvas_urls` in `course_settings.toml`,
   default `true`. Added to `_NON_METADATA_SETTINGS_KEYS` so a change to it is
   not sent to Canvas as course metadata.
7. **Line text:** `    # URL for <label>: <url>` (4-space indent, one space
   after `#`).
8. **Targeted runs** write lines only for their target set.
9. **Natural sort** of labels; digits before letters.
10. **Existing lines stay where they are**; only the URL is changed.

Technical choices made for the design (see Open Questions for the ones the
user has not confirmed):

- **New module `url_comments.py`**, pure functions plus one writer:
  - `URL_LINE_RE`: `^\s*#\s*URL for (.+?): (https?://\S+)\s*$`.
  - `set_url_line(text, label, url) -> str | None`: returns the new text, or
    the same text when nothing changes, or None when the file cannot be
    changed safely (starts with `---` but `split_frontmatter_raw` finds no
    closing line, or contains `\r\n`).
  - `strip_url_lines(text) -> str`: for `cp`.
  - `write_preserving_mtime(path, old_text, new_text)`: `stat`, compare
    `st_mtime_ns` with the value read at the start of the pass (skip when it
    changed), write, `utime`.
  - Insertion point: the group of adjacent URL lines that holds the first URL
    line, before the first line whose label sorts after the new label;
    otherwise directly after the opening `---`. Placing new lines at the top
    of the block is also the one position that is always safe in YAML: a
    comment directly after a `key: |` line would become part of the block
    scalar's text.
- **URL building:** `config.base_url` (already stripped of a trailing `/`) +
  `canvas_content_url(entry, config.course_id)`, plus
  `/courses/<id>/assignments/syllabus` for the syllabus entry.
- **Entry filter:** not reserved (`manifest.is_reserved_key`), `canvas_type`
  in the types above, a positive `canvas_id` (or `canvas_url` for pages), the
  key ends in `.md`, the key is not inside a quiz `questions/` folder, the
  file exists, and `.canvasignore` (`ctx.matcher`) does not exclude it.
- **Mode:** the pass runs only when `mode == "real"`, so `--noop` and
  `--check-as-new-course` never write.
- **Output:** one summary line, `Recorded Canvas URLs in N file(s)` (only when
  N > 0); each written file listed with `--verbose`; warnings for skipped
  files through `warn()` but not counted as errors for the exit status.
- **`cp`:** `strip_url_lines` on every copied `.md` file (the write then uses
  `write_text`, which also gives a fresh mtime); the conflict check compares
  `strip_url_lines(src)` with `strip_url_lines(dest)` for `.md` files; the
  source-course URL warning scans the stripped text.

## Canvas behavior this design depends on

- The page at `<base_url>/courses/<id>/pages/<slug>`,
  `/assignments/<id>`, `/discussion_topics/<id>`, `/quizzes/<id>` is the
  item's page. Verified: these are the same paths the tool already writes
  into rewritten links, and `update` prints `html_url` values of this form.
- `/courses/<id>/modules#module_<id>` opens the modules page at that module.
  Verified as the form the link rewriter already uses; that the anchor
  scrolls to the module is unverified (harmless if it does not).
- `/courses/<id>/assignments/syllabus` is the syllabus page. Unverified (from
  memory). Check on the sandbox course 2758791 during implementation.
- `base_url` in `canvas.toml` is the address a person uses in a browser.
  Unverified in general; true for the user's courses.

No Canvas content is created, changed or deleted by this change, so no
confirmation or false-positive safeguard is needed for Canvas.

## Manifest and repo format

- No manifest format change. The pass only reads the manifest.
- No `repo_format.FORMAT_VERSION` bump. The URL lines are YAML comments, so
  every parsed value is unchanged and an older tool reads the files the same
  way. `record_canvas_urls` is optional and older files already satisfy it.
  An older tool that reads a `course_settings.toml` with
  `record_canvas_urls` treats it as an unknown metadata key; it does not
  write URL lines, which is harmless.

## Risks / Trade-offs

- [The first full `update` changes almost every Markdown file, so git shows a
  large diff] -> Expected and one time only. The summary line says how many
  files got URL lines. `record_canvas_urls = false` prevents it.
- [An editor that has the file open does not see the change because the
  mtime is old] -> The size of the file changes, and Vim and VS Code also
  check the size or use file-system events (from memory). If the editor then
  saves its older copy, the URL line is lost and the file is uploaded once;
  the next run writes the line again.
- [A backup or sync tool that checks only size + mtime misses a change of the
  same size (a URL replaced by one of equal length)] -> Rare. Dropbox and git
  do not depend on mtime alone (git also checks ctime, which `utime` cannot
  reset) (from memory).
- [A user saves the file between the pass's read and its write] -> The pass
  compares `st_mtime_ns` just before the write and skips the file when it
  changed. A window of a few milliseconds remains.
- [A frontmatter line that a user wrote happens to match the URL pattern] ->
  The pattern needs the exact text `URL for` and an `http(s)` value; such a
  line is very probably a URL line already.
- [A page slug changes when its title changes] -> The upload records the new
  slug in the manifest, and the end-of-run pass then replaces the URL.

## Migration Plan

Nothing to migrate. The first full `update` after the release backfills the
lines. To undo: set `record_canvas_urls = false`, and remove the lines by hand
or with a search-and-replace.

## Open Questions

These are proposed defaults that the user has not explicitly confirmed. None
changes the approach or the task breakdown, but each changes a detail of the
behavior:

- **Several matching registry keys** for one (directory, config): proposed:
  use the key that the run was started with when it is one of them;
  otherwise print a notice that names them and write no lines.
- **Files matched by `.canvasignore`** that still have a manifest entry:
  proposed: skip them (the user asked the tool to leave them alone).
- **A file with no frontmatter**: proposed: give it a new frontmatter block
  that holds only the URL line.
- **Runs with errors**: proposed: still run the pass for every entry that has
  a Canvas ID (the URL is valid even when the upload was partial). A run that
  stops before phase 0 (unrecorded-move check, course guard) does not reach
  the pass.
- **`cp`**: proposed: remove URL lines on copy, ignore them in the conflict
  check, and drop a frontmatter block that is then empty.
- **Two lines with the same label** (for example after a merge): proposed:
  update both in place.
