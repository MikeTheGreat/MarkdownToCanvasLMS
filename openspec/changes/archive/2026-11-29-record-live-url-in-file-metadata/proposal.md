# Proposal

## Why

When you edit a Markdown file, you often want to see the live Canvas item that it
makes. Today the only way to find it is to read the `Link:` line that `update`
prints when it uploads the file, or to search for the item in Canvas. A repo
that feeds more than one section (for example OL3 and OL4) has one Canvas item
per section, so the file must show one URL for each section.

## What Changes

- `update` writes one YAML comment line per section into the frontmatter of
  each Markdown source file that has a Canvas item:
  `    # URL for OL3: https://<canvas>/courses/<id>/pages/<slug>`
  The label is the course-registry key of the section that the run uses.
  The lines are sorted by label (natural sort).
- The lines are written from the manifest, not from the upload result. A full
  `update` writes them for every tracked file (backfill). A targeted `update`
  (`-t`/`-s`) writes them only for its targets.
- After the tool writes a file, it sets the file's modification time back to
  its value before the write. Thus no manifest (of this section or of another
  section) sees the file as changed, and no extra upload occurs.
- Types: pages (including the front page), assignments, discussions,
  announcements, the main `.md` file of a quiz, `modules/*.md` and
  `course_settings/syllabus.md`. Not: assets, snippets, quiz question files,
  question banks (the tool never uploads banks, so it has no bank ID).
- The tool finds the label by a reverse lookup in the course registry (course
  directory + config file). When no key matches, the tool writes no lines and
  prints a notice.
- New optional top-level setting `record_canvas_urls` (boolean, default
  `true`) in `course_settings/course_settings.toml` turns the feature off.
- `cp` removes these URL lines from the files it copies, because they point to
  the source course.

Existing mechanisms that relate to this:

- `update` already prints `Link: <html_url>` for each uploaded item. This is
  console output only; nothing keeps it.
- `link_rewrite.canvas_content_url()` already builds a course-relative Canvas
  URL from a manifest entry. This change uses it (plus `base_url`).
- `fix-markdown` already indents frontmatter comment lines by 4 spaces. The new
  lines use the same indent, so `fix-markdown` does not change them.
- No TODO.md item covers this feature.

Core subcommands:

- **update**: changed (writes the lines).
- **mv**: not changed. The lines move with the file, and the Canvas URL does
  not change when a file moves.
- **publish**: not changed. It removes the frontmatter before it builds the
  site, so the comments never show.
- **import**: not changed. It builds a new repo from an export. It has no
  manifest and no registry key, and URLs of the export's course would be wrong.
- **cp** (not a core subcommand) is changed, as stated above.

## Capabilities

### New Capabilities

- `record-canvas-urls`: `update` keeps a per-section Canvas URL comment in the
  frontmatter of each Markdown source file, without changing what is uploaded.

### Modified Capabilities

- `copy-between-courses`: copied files are no longer byte-identical to the
  source. `cp` removes Canvas URL comment lines, and the conflict check
  ignores these lines.

## Impact

- `src/markdown_to_canvas/sync.py`: new end-of-run pass in `run_sync` and
  `run_targeted_sync`; `record_canvas_urls` added to the keys that are not
  Canvas course metadata.
- New module (for example `url_comments.py`): parse, insert, update and remove
  the URL lines; write a file and restore its modification time.
- `src/markdown_to_canvas/course_registry.py`: reverse lookup from (directory,
  config) to a key.
- `src/markdown_to_canvas/cli.py`: pass the label to the sync functions.
- `src/markdown_to_canvas/cp.py`: remove URL lines on copy and in the
  conflict comparison.
- README.md, ARCHITECTURE.md; tests in `tests/`.
- Course repos: the first full `update` after this change edits almost every
  Markdown file (one git diff). No Canvas content changes.
- No repo format version bump (see design.md).
