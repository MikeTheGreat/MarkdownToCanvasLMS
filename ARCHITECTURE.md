# MarkdownToCanvasLMS — Internal Documentation

## Project Intent

A tool for managing Canvas LMS course content through Markdown files stored in a Git repository. The workflow converts Markdown (and supporting assets) into HTML fragments and uploads them to a Canvas LMS instance via the Canvas API.

## Workflow

```text
// Setup:
Git repo (Markdown + assets)
git clone (local)

// This tool:
1. git pull                             (ensure local copy is up-to-date)
2. load .manifest-<config stem>.toml    (into in-memory dict; single source of truth during the run)
2.1. build ignore matcher               (from optional .canvasignore at repo root; .gitignore is NOT consulted;
     any matched file/dir is skipped during discovery in every phase below)
2.5. if course_settings/course_settings.toml exists: apply course metadata to Canvas (name, dates, flags, grading
     standards, assignment groups, late policy, post policy, rubrics)
     → sections are change-detected individually via hashes cached in the manifest
       entry's section_hashes sub-table; only sections whose values changed are
       re-sent (see "Section-level change detection" below)
2.6. if course_settings/syllabus.md exists: convert body to HTML and set as course syllabus body
2.7. load centralized due_dates from course_settings.toml (if present);
     these override any due_at/lock_at/unlock_at in individual file frontmatter
3. upload assets/                       (see processing order below)
     → skip any file whose mtime ≤ manifest last_synced (unless --force-uploads)
4. for each content folder in alphabetical order (excludes assets/, course_settings/, modules/,
   question_banks/, quizzes/, snippets/, hidden dirs):
     check for title collisions across all .md files (including subfolders) → abort if any
     for each .md file in that folder (recursively, including subfolders), alphabetically:
       a. skip if mtime ≤ manifest last_synced (unless --force-uploads); print "Skipping (up-to-date)"
       b. snippet preprocessing: replace any [text](snippets/...) links with snippet file contents
       c. convert Markdown → HTML via Pandoc
          - accessibility post-pass (mark_decorative_images(), part of markdown_to_html()):
            any <img> with a missing or whitespace-only alt attribute gets alt="" and
            role="presentation" so Canvas's accessibility checker treats it as decorative;
            images with real alt text or an existing role attribute are untouched.
            Note: on import, _simplify_pandoc_attrs() drops role="presentation" from
            attribute blocks (id + style only), leaving ![](...) — this pass regenerates
            the decorative markup on upload, so the round trip is lossless.
       d. for each <img> and <a href> that points to a local file:
            - if local file does not exist → print error, remove the tag, skip (do NOT stub)
            - if in manifest → rewrite tag to Canvas URL
            - if NOT in manifest → create empty stub in Canvas (unpublished, title only)
                                   → add to manifest dict AND flush to disk
                                   → rewrite tag to Canvas URL
       e. upload the fully-resolved HTML to Canvas (create or update via manifest)
       f. update manifest dict and flush to disk
4a. if phase 2.5 had to re-create any rubric (Canvas no longer listed it), re-associate
     every assignment and graded discussion that references it by title — including files
     whose own .md was up-to-date and therefore skipped in phase 4 (see "Rubric-level
     change detection")
4b. for each quiz folder in quizzes/ alphabetically:
     → skip if quiz .md AND all question files have mtime ≤ manifest last_synced
     → parse quiz-level .md (frontmatter + ordered question list); numbered
       links inside code fences are literal text, not questions
     → parse each question .md file
     → run rewrite_links() on quiz description HTML and each question_text HTML (same as step 4d)
     → create or update quiz in Canvas (Classic Quizzes API), WITHOUT the publish state
     → delete all existing quiz questions, re-add in order
     → apply the publish state last (finalize_quiz_publish_state); warn if a manual
       "Save It Now" is needed (see "Quiz publish ordering" below)
     → update manifest dict and flush to disk
4c. for each question bank in question_banks/ alphabetically:
     → skip if bank .toml mtime ≤ manifest last_synced (unless --force-uploads)
     → parse bank metadata .toml; parse each question .md in questions/
       (validation only: parse errors are reported as usual)
     → print a WARNING and skip — never uploaded, nothing recorded in the manifest.
       canvasapi has no question-bank methods and Canvas's public REST API for
       assessment question banks is GET-only, so there is no write path. (The
       old canvas_api.sync_question_bank called course.create_question_bank(),
       which doesn't exist, and crashed with AttributeError on a real course;
       it was removed.) Import's default .canvasignore excludes question_banks/**.
4d. if front_page is set in course_settings.toml AND either the front_page value
     changed (its section hash) or the target page's .md was re-synced in this
     run → set_front_page (skipped otherwise, to avoid a redundant API call)
5. sync modules/ alphabetically         (all content IDs now guaranteed in manifest)
     → skip any module whose mtime ≤ manifest last_synced (unless --force-uploads)
6. due_dates pass (every run): for each gradeable item with a due_dates entry,
     compare the entry's symbolic resolution against the resolved_dates cache in
     the item's manifest entry; API calls only for items whose resolution changed
     (see "due_dates resolved-value caching" below)
```

**Processing order:**

Course settings and syllabus are applied first. Then `assets/`. Then regular content folders alphabetically. Then `quizzes/`. Then `question_banks/`. Finally `modules/`. All other content folders (`announcements/`, `assignments/`, `discussions/`, `pages/`, etc.) are processed in alphabetical order, with files within each folder also sorted alphabetically. `course_settings/`, `question_banks/`, `quizzes/`, `snippets/`, and `assets/` are excluded from the regular content pass — each has its own dedicated phase.

**Quiz publish ordering ("Save It Now"):**

Canvas Classic Quizzes keep a snapshot (`quiz_data`) of the questions that students actually see. Editing questions (create/update/delete, via UI or API) only sets `last_edited_at` on the quiz; the snapshot is regenerated when the quiz is *saved through the web UI* or when it *transitions* to published. While `last_edited_at > published_at`, the quiz page shows the "you have unsaved changes… Save It Now" banner and **students keep seeing the old questions**. The REST API has no equivalent of the "Save It Now" button: `PUT /quizzes/:id` with `published=true` on an already-published quiz is a no-op state-wise (Canvas only regenerates on a `workflow_state` *change*), and the unpublish→republish dance is rejected when the quiz has student submissions and re-sends "assignment created" notifications in a published course, so the tool deliberately does not attempt it.

What the tool does instead (`_sync_quiz` in `sync.py` + `finalize_quiz_publish_state` in `canvas_api.py`):

- The initial create/edit call omits `published`, so new quizzes are created unpublished.
- Questions are synced next.
- The publish state from frontmatter is applied **last** (with `notify_of_update: false`). For a quiz being published this run (new, or previously unpublished), the unpublished→published transition regenerates the snapshot — no banner, no manual step.
- If the quiz was **already published and stays published**, nothing programmatic can absorb the question changes: the tool prints a warning (also collected into the end-of-run error summary) with the quiz's `html_url` telling the user to open it and click "Save It Now".

**Fenced code blocks in Markdown input:**

All Markdown-input parsing respects fenced code blocks, built on shared primitives in `convert.py` (`split_fenced_segments`, `iter_lines_with_fence_info`, `apply_outside_fences`):

- **Code fences** are literal text: numbered `[x](y.md)` links inside them are not quiz questions (`quiz.split_quiz_body`, shared by sync and the publish study guide), `- [x](y.md)` / `# heading` lines are not module items (`parse_module_body`), `# Answers`-lookalikes do not split question files (`_split_on_headings`), and numbered lines are not answers. Raw-attribute blocks (```` ```{=html} ```` etc.) are fences like any other; there is no special handling beyond what Pandoc itself does with them. (Content is *excluded* via course-flag conditionals, not via raw-attribute "comment" blocks — that older convention has been removed.)
- **Snippet expansion** (`preprocess_snippets`) and the staleness probe (`find_referenced_snippets`) skip fence content, so `$path.md$` / snippet links in a code block stay literal.
- **publish's Pandoc-syntax cleanup** (`_strip_pandoc_syntax`, `_rewrite_quiz_links`) applies only outside fences, so literal `{#id}` / span / quiz-link examples in code blocks survive staging.
- Fence matching follows CommonMark closely enough for course content: ` ``` ` or `~~~` (3+, up to 3 leading spaces), closed by an equal-or-longer fence of the same character; an unclosed fence runs to end of file; fence-lookalikes inside a longer outer fence (e.g. a ``` ``` ``` example shown inside a ` ````markdown ` block) are content, not fences. Indented (4-space) code blocks and inline backtick spans are *not* considered fences by these parsers.

Not fence-aware by design: `mv`'s link updating (renames also fix example links in code blocks, keeping them valid), orphan detection's "in use" scan (a Canvas URL in a code block still protects content from `prune` — conservative), and `link_rewrite.py` (operates on Pandoc's HTML output, where code content is already escaped).

**Content subfolder support:**

Content folders (`pages/`, `assignments/`, `discussions/`, and any other content directories) support arbitrary subdirectory nesting. Files are discovered recursively (`rglob`) and sorted alphabetically by their full relative path. Canvas itself uses a flat namespace (pages are identified by title/slug, assignments and discussions by title), so the subfolder structure is purely for local organisation — all files are flattened when uploaded to Canvas.

Before any content is uploaded, the tool checks for **title collisions**: two or more `.md` files within the same content type that would resolve to the same Canvas title (from frontmatter `title`, or the filename stem as fallback). If a collision is detected, the sync aborts with an error listing the conflicting files. Titles are scoped per content type — `pages/intro.md` and `assignments/intro.md` sharing the title "Introduction" is fine, but `pages/week1/intro.md` and `pages/week2/intro.md` both titled "Introduction" is an error.

The manifest tracks each file by its full repo-relative path (e.g. `pages/week1/notes.md`), so subfolder files get their own manifest entries and can be targeted with `-t` and `-s`.

The `publish` subcommand discovers content in subfolders the same way, and stages files preserving their subfolder structure (e.g. `docs/pages/week1/notes.md`).

Asset traversal is depth-first with files before subdirectories, both sorted alphabetically:

```text
assets/fig.png          ← files at this level first, alphabetically
assets/logo.png
assets/images/          ← then subdirectories, alphabetically
assets/images/chart.png
assets/images/diagram.png
assets/slides/
assets/slides/week1.pdf
```

**Ignore files:**

An optional `.canvasignore` at the repo root controls which files are uploaded. Patterns use git's `gitwildmatch` syntax (via the [`pathspec`](https://pypi.org/project/pathspec/) library), so negation (`!`), `**`, anchoring, and directory-only patterns (`build/`) all behave as in git. `.gitignore` is deliberately **not** consulted: this lets a repo exclude per-term materials from git while still uploading them to Canvas. Content that should be excluded from both git and Canvas must be listed in both files (the duplication is expected and fine). Matching is applied at every discovery point (assets, content folders, quizzes, question banks, modules), matching repo-root-relative POSIX paths; a matched directory is pruned entirely (its contents are never walked). Targeted sync (`update -s` / `-t`, `run_targeted_sync`) reaches files without walking, so it uses `IgnoreMatcher.is_excluded`, which also checks each parent directory (pathspec on its own lets `!keep.md` re-include `drafts/keep.md` under `drafts/`, which git and the directory walk do not). An ignored `-s`/`-t` target is skipped with a `Skipping (matched by .canvasignore)` line; an ignored file reached by `-t` link-following is not queued (reported only with `--verbose`); `course_settings/` is exempt, as in a full update. The end-of-run due_dates and course-flags coverage checks get the matcher in both paths. `rewrite_links()` takes the matcher too (all four call sites pass `ctx.matcher`): a link whose target `is_excluded` is an `ERROR` appended to `errors`, checked before the manifest lookup, so it fires even when the target was uploaded before it was ignored and no stub is ever created for it. The callers already skip the upload when `errors` grows, and the file stays unstamped, so the error repeats each update until fixed. With no `.canvasignore` present, nothing is matched and every file is processed as before. The tool's own manifests (`.manifest-*.toml`, plus the legacy `.canvas-manifest.toml`) are always excluded. Ignoring a file only stops future uploads — it does **not** prune anything already on Canvas (the file still exists locally and keeps its manifest entry; see the `prune` subcommand for removing content). Implemented in `ignore.py`.

**Asset upload detail:**

The `assets/` folder hierarchy is mirrored into Canvas Files. `assets/images/fig.png` is uploaded into a Canvas folder named `images` (not into the course root). This keeps the Canvas Files area organised and avoids name collisions.

**Post-Pandoc link-rewriting detail:**

- `<img src="../assets/images/x.png">` → look up Canvas file URL from manifest → rewrite src
- `<a href="../pages/foo.md">` → look up or stub-create → rewrite to `/courses/:id/pages/slug`
- `<a href="../assignments/bar.md">` → look up or stub-create → rewrite to `/courses/:id/assignments/:id`
- `<a href="../discussions/baz.md">` → look up or stub-create → rewrite to `/courses/:id/discussion_topics/:id`
- `<a href="../announcements/qux.md">` → look up or stub-create → rewrite to `/courses/:id/discussion_topics/:id` (announcements are discussion topics)
- `<a href="../quizzes/foo/foo.md">` → look up → rewrite to `/courses/:id/quizzes/:id`
- `<a href="../modules/week-1.md">` → look up or stub-create (an empty module) → rewrite to `/courses/:id/modules#module_:id`
- any URL with a scheme (`https:`, `mailto:`, `tel:`, `data:`, ...), `#anchor`, or root-relative (`/courses/...`) → leave unchanged
- `<a href="../pages/foo.md#part-2">` → `?query`/`#fragment` ignored when resolving; the `#fragment` is appended to the Canvas URL for content types, dropped for files (their `canvas_url` can carry its own query) and modules (already `#module_:id`)
- a relative path to a missing file, or one that resolves outside the course repo (e.g. `../../assets/x.png` from `pages/`) → error, tag removed

`_classify_ref()` decides each `src`/`href`: not local, a good local key, or a problem (outside the repo, a directory, not found). A relative path that climbs out of the repo makes `_to_local_key()` return None, the same value it returns for an external URL; `_classify_ref()` tells the two apart with `links.is_relative_path_url()` (no scheme, not `#`/`/`, no `$`). Before 2026-09 an escaping path was passed through as if external and reached Canvas as a broken link, `_to_local_key()` recognised only `http(s):`/`mailto:` so a `tel:` or `data:` URL was reported as a missing file and removed, and a `#fragment` or `?query` was kept in the path so `other.md#sec` was reported as a missing file too. Every error from `rewrite_links()` goes into `errors`, and each caller (syllabus, content, quiz) compares the error count before and after and skips the upload without calling `manifest_lib.record()`, so `last_synced` is not stamped and the next `update` reports the error again.

`check_local_links()` is the read-only form of the same classification, used by `publish` (see the publish section). A removed `<a>` start tag leaves its `</a>` behind; browsers ignore the stray end tag.

The `src`/`href` values are raw HTML attribute text, so Pandoc writes a `&` in a file name as `&amp;` (and `'` as `&#39;`). `_to_local_key()` runs `html.unescape()` once before `split_suffix()`/`unquote()`, so `A%20&amp;%20B.pdf` resolves to `A & B.pdf`; this covers `extract_local_refs()` (`cp`, `sync`, `local_orphans`), `check_local_links()` and `rewrite_links()`. `rewrite_links()` still substitutes over the original attribute text, and `_with_fragment()` writes the Canvas URL back with `html.escape()` (a Canvas file URL's query contains `&`), appending the local `#fragment` as raw attribute text. Before 2026-10 the value was only percent-decoded, so a link to a file with `&` in its name was reported as `local file not found: … &amp; …` and `cp` did not copy the file. `mv` was unaffected because it edits the Markdown text.

**Stub creation:**

When a linked file has no Canvas ID yet, the tool creates a minimal placeholder in Canvas (title only, empty body, unpublished) purely to obtain the Canvas ID. The stub is overwritten with real content when that file is processed in the main loop. Stubs exist for pages, assignments, discussions, quizzes (title only, unpublished; `_do_quiz()` later edits it by id) and modules. Content type for the stub is derived from the linked file's directory convention (`infer_canvas_type()`).

Announcements are never stubbed: Canvas posts an announcement the moment it is created (and rejects `published=False` and an empty `message`), so a stub would send students an empty announcement, and a `published: false` one is meant to stay unposted. `rewrite_links()` checks `_UNSTUBBABLE_TYPES` before calling the stub creator. A link to an announcement with no manifest entry keeps its `<a>` but loses the `href` (so the `</a>` still matches and the text renders plain; an `<img>` is dropped), prints a `WARNING: link to … left unresolved`, and appends the key to the caller's `deferred` list. This is not an error, so the file still uploads. The three callers (`_sync_content_file()`, `_sync_quiz()`, `sync_syllabus()`) then call `_leave_stale_for_deferred_links()`, which pops `last_synced` from the file's just-recorded entry, the same effect as `record(..., mark_synced=False)`. The file keeps its `canvas_id` and is retried by every `update` until the announcement has a manifest entry. There is no reverse referrer scan when the announcement posts; the stale referrer carries its own retry. `_phase_content()` processes `announcements/` before every other content folder (explicit sort key, not alphabetical luck), and quizzes and modules run in later phases, so an announcement flipped to `published: true` is posted and recorded before its referrers are rewritten in the same full run. Two cases still take one extra run: the syllabus (synced before the content phase), and a targeted `-t`/`-s` run, which processes the named file before the files it references. `create_stub()` has no announcement branch and raises `ValueError` if asked for one.

A stub entry is recorded without `last_synced`, and `_canvas_is_newer()` returns False for any entry lacking `last_synced`. Without that rule the stub's Canvas `updated_at` (seconds old) always beats the local file's mtime, so the file was reported as "Canvas is newer" and the stub was never filled in. Entries without `last_synced` only ever come from this tool (stubs and partially failed uploads recorded with `mark_synced=False`), so there is no Canvas-side edit to protect.

A markdown link with a missing URL (e.g. `[text]( "title")`, produced by a bad or auto-generated reference) becomes an `<a href="">` in the Pandoc output. `_to_local_key()` resolves an empty href to `source_file.parent` itself, i.e. the file's own containing folder (`assignments/`, `pages/`, etc.). `_resolve_entry()` in `link_rewrite.py` therefore treats that folder path as a real, existing, not-yet-synced local file and stub-creates a bogus Canvas item titled after the folder (e.g. an assignment named "Assignments"), landing in whatever assignment group Canvas defaults new assignments into. `_resolve_entry()` now checks `local_file.is_dir()` alongside `local_file.exists()` and treats a directory match the same as a missing file — printing the removing-tag error and dropping the link — rather than stub-creating from it.

`modules/` maps to `"module"` in `link_rewrite._FOLDER_TO_TYPE`. Before that mapping existed, a link to a module file fell through to the `"page"` default and stub-created a Canvas page, leaving a page entry under the module's manifest key; `_reorder_modules()` then called `get_module()` with the page id and crashed with `ResourceDoesNotExist`. For manifests already in that state, `_sync_module()` discards a non-module entry (warning the user to delete the stray page), `_reorder_modules()` treats a non-module entry as not yet synced, and a failed local reposition is reported as an error instead of aborting the run. `create_or_update_module()` re-creates a module that was deleted on Canvas, matching the other content types (unless another Canvas module has its name; see "Same-name guard on creation"). Canvas's create-module endpoint has no `published` parameter and always creates the module unpublished, so when `published` is true `create_or_update_module()` removes it from the create call and publishes the new module with a follow-up `module.edit()`; updates to an existing module send `published` in their single edit.

**Exception — assets are uploaded, not stubbed.** `canvas_type = "file"` has no stub form: Canvas offers no placeholder file object, and `capi.create_stub()` raises `ValueError` for it. It does not need one either — unlike a page, a file's content is fully known at reference time, so there is nothing to fill in on a later pass. `_make_stub_creator()` therefore branches on `"file"` and calls `capi.upload_asset()` outright (printing `Uploading referenced asset:` instead of `Stub-creating:`). This matters because the syllabus and content phases both run *before* the asset walk, so a syllabus or page link to a not-yet-uploaded asset always arrives here first; before this branch existed it aborted the whole run. The upload records `last_synced`, so the later asset walk skips the file as already synced. `assets_root` is `<repo>/assets` — safe because `"file"` is only ever inferred from an `assets/` path (`link_rewrite._FOLDER_TO_TYPE`).

**Manifest flushing:**

The manifest is flushed to disk immediately after every write (stub creation, asset upload, content upload) — not batched. This means an interrupted sync can be resumed without re-uploading already-completed items or losing Canvas IDs.

A quiz and a module each take several Canvas calls: the create, then the questions or the items. `_sync_quiz()` and `_sync_module()` record a newly created item's `canvas_id` right after the create call, without `last_synced` (`record(..., mark_synced=False)`), and record the full entry at the end. If a later call raises (a Canvas error on one question, a network failure), the next run finds the id, sees the entry as stale and finishes the same item. Without the early record, the next run created a second quiz, and for a module the same-name guard refused the file until the user ran `fix-manifest`.

**Console output:**

```text
Uploading asset: assets/images/fig.png
Skipping (up-to-date): assets/slides/week1.pdf
Processing: assignments/week1.md
  Stub-creating: pages/syllabus.md (referenced but not yet synced)
  Uploading: assignments/week1.md
Skipping (up-to-date): discussions/week1-intro.md
Processing: pages/syllabus.md
  Uploading: pages/syllabus.md
Syncing module: modules/week-1.md
```

## `update` Subcommand

```text
Usage: markdown-to-canvas update [OPTIONS] [COURSE_DIR]
```

`COURSE_DIR` is a positional argument (a path or a registry key); there is no `--repo` flag.
It is optional — see [Course-directory resolution](#course-directory-resolution) below.

After `get_course()` and before either `run_sync` or `run_targeted_sync`, the CLI runs
the stored-course check (`cli._guard_course` → `course_guard.check_course`; see
"Stored course (`_canvas_course`)" under the manifest file). `-y/--yes` answers its prompt
(needed with no TTY). `--check-as-new-course` skips the check; `--noop` runs it in
its no-write mode (see "Stored course").

Before any of that, `run_sync`, `run_targeted_sync` and `course_guard.check_course` call
`repo_format.check_repo_format()`, which refuses a repo or manifest in a different
format version (see "Repo format version and `upgrade`").

### Unrecorded-move check and `--new`

A file moved with git or an editor instead of `mv` keeps its manifest entry
under the old path, so without a check the next `update` would create a second
Canvas item for the new path (the creation sites are `_sync_content_file`,
`_sync_quiz`, `_sync_module`, `_walk_assets` and the link stub creator). One
pre-flight check covers all of them: `unrecorded_moves.check_unrecorded_moves`,
called by `run_sync` after the manifest is loaded and before phase 0
(`sync_course_settings`), and by `run_targeted_sync` right after its manifest
load. Nothing has been written to Canvas at either point. A targeted run checks
the whole repo, because link stubbing can create any file's item.
`--check-as-new-course` skips the check: it starts from an empty manifest, so
there are no orphans. `--noop` runs it unchanged with `manifest_path=None`, so
`--new` forgets entries only in the in-memory copy (`check_unrecorded_moves`
flushes only when `manifest_path` is set) and a move still stops the run.

- **Orphans** come from `unrecorded_moves.find_orphans`, which `run_prune` also
  uses: entries whose file is gone, excluding reserved keys and
  `external_module` entries. Only the types in `CHECKED_TYPES` (page,
  assignment, discussion, announcement, quiz, module, file) are considered.
- **Canvas read**: `load_orphans` fetches each orphan's item once with
  `canvas_api.get_orphan_item` (the `_GETTERS` table; page slug for pages, ID
  otherwise) to learn whether it still exists and its title (`title`, `name` or
  `display_name` by type). A 404 or `workflow_state == "deleted"` drops the
  orphan, since no duplicate can result. Any other `CanvasException` is treated
  as "exists, title unknown", so the orphan can still match by file name and
  the error leans toward stopping. With no orphans there is no Canvas call.
  The full course listing (`list_course_objects`) was rejected: its cost grows
  with the course, while this grows with the orphan count.
- **Matching** (`match_orphans`, pure): equal Canvas type, and equal file name
  (last path component) or equal `pair_manifest.normalize_title`. Files under
  `assets/` match by name only, since their local "title" is their path. Local
  files and titles come from `pair_manifest.collect_local_items`, which applies
  `.canvasignore`. A match against a file with no entry is a probable move. A
  match against a tracked file is an existing duplicate.
- **Moves stop the run**: each pair is reported through `warn()` (so it lands in
  the error summary) with the `mv --after` and `update --new` commands, and
  `run_sync` returns True before any Canvas write. Ambiguous one-to-many pairs
  are all listed. The tool never picks one.
- **Existing duplicates** print a warning (not an error) on every run, naming
  both IDs and the `update --new` / `prune` ways to clear it.
- **`--new PATH`** (repeatable; rejected with `--check-as-new-course`) is resolved from
  the current directory first, like `-t`/`-s`, then from the repo root. Every
  PATH is validated before anything is removed: it must exist, be a file
  `collect_local_items` returns, and match at least one orphan (as a new or a
  tracked file). Any failure stops the run with nothing changed. Then the
  matching orphans' entries are removed from the in-memory manifest and one
  inline warning per entry says the Canvas item was left in place untracked.
  The manifest is flushed only if the run then goes on. If another unrecorded
  move still stops it, the file on disk is untouched.
- **Printed commands** (`unrecorded_moves.Commands`): paths are shown
  relative to the current directory when that is inside the repo, absolute
  otherwise. `cli._move_check_commands` repeats the run's COURSE_DIR (or the
  repo path, since `prune` requires one) and `--config`, so a printed
  `update --new` acts on the same manifest.

`import` and `publish` have no counterpart. `import` builds a repo from an
export and writes no manifest, and `publish` never contacts Canvas or reads a
manifest, so neither can create a duplicate this way.

### Canvas URL comments (`url_comments.py`)

The last step of a real `update` writes `    # URL for <label>: <url>` into the
frontmatter of each tracked Markdown file (README "Canvas URLs in your files").

- **Label.** `cli._url_label` calls `course_registry.keys_for(repo, config)`:
  every non-group `[courses]` entry whose resolved directory and resolved config
  (an entry without `config` stands for `course_settings/canvas.toml`) equal the
  run's. Unparseable entries and a missing or bad registry give no keys, because
  this must never stop a run. The key the run was started with (a group member's
  key, or the `COURSE_DIR` string) wins when it is among the matches; otherwise
  exactly one match is used. Zero or several give `url_label=None` and a
  `url_label_note`, printed once as `NOTICE:` by the pass. `run_sync` and
  `run_targeted_sync` take both as keyword arguments; a library caller that
  passes neither gets no lines and no notice.
- **Setting.** `url_comments.load_setting` reads the top-level
  `record_canvas_urls` (default true; a non-boolean is a `ValueError`, raised
  before the unrecorded-move check in `run_sync` and right after the repo-format
  check in `run_targeted_sync`). The key is in `_NON_METADATA_SETTINGS_KEYS`, so
  it is never hashed or sent as course metadata.
- **The pass** (`url_comments.record_urls`) runs only in `mode == "real"`, at the
  end of `run_sync` (also on the early return after `_phase_content` fails, and
  after runs that collected errors: the URL is valid whenever the manifest has
  the id) and at the end of `run_targeted_sync` with `only_keys` = the keys
  `_process` saw (a quiz targeted through one of its files adds its main
  `.md`). It walks the manifest, not the upload results, so it backfills files
  synced by older versions. Entry filter: not reserved; `canvas_type` in
  `URL_TYPES` (page, assignment, discussion, announcement, quiz, module,
  syllabus); key ends in `.md` and is not under a quiz or bank `questions/`
  folder; file exists; not `matcher.is_excluded`. `entry_url` is
  `config.base_url` + `link_rewrite.canvas_content_url` (pages need
  `canvas_url`, the rest a positive int `canvas_id`, so dry-run negative ids
  never qualify), and `/courses/<id>/assignments/syllabus` for the syllabus
  entry (whose `canvas_id` is the course id).
- **Text edit** (`set_url_line`, pure). The frontmatter is split with
  `markdown_cleanup.split_frontmatter_raw` (the same `---\n` / `\n---\n` rule as
  `convert.parse_frontmatter`). `URL_LINE_RE` (`#`, any spacing, `URL for `,
  label, `: `, an `http(s)://` value) marks the tool's lines; anything else is
  never touched. `_title_first_layout` builds the layout the user asked for
  (2026-11-29): the `title:` block (`_title_block`: a column-0 `title:` line,
  plus the indented/blank lines after it when the value is empty or a block
  scalar), then the "placed" URL lines (the run directly after `---`, which is
  where the first version put them, plus the run directly after the title),
  with each line for the run's label updated and a new line added at its
  natural-sort position (`label_sort_key`: digit runs before text), then every
  other line in its original order. It returns None when URL lines exist only
  elsewhere (the user moved them). The result is kept only if
  `yaml.safe_load` gives the same data before and after (`_same_data`);
  otherwise, or on None, `_in_place_layout` is used: lines for the label are
  updated where they are, or the new line joins the first group of URL lines,
  or goes directly after `---`. The parse check matters for a block-scalar
  title, where an indented comment after the scalar would join its text, and
  for a quoted title that runs over several lines (only its first line would
  move). Directly after `---` is always safe. A file without frontmatter gets
  `---\n<line>\n---\n` prepended (a comment-only block parses to `{}`). It
  returns None (warning, not a run error) for text that starts with `---` but
  does not split (including the BUGS.md case of no newline after the closing
  `---`), text with `\r\n`, or a leading BOM, so no file ever gets a second
  block or mixed line endings. Undecodable files are skipped the same way.
  Checked read-only on the OL3 College 101 repo (107 files written by the first
  version): 106 reorder to title-first with equal parsed data; the one with a
  two-line quoted title keeps its line above the title.
- **mtime.** `write_preserving_mtime` compares `st_mtime_ns` with the value read
  at the start of the file's step (skip if it changed), writes the bytes, and
  `os.utime`s the old atime/mtime back. This, rather than bumping `last_synced`,
  is what keeps the sections independent: a section's manifest saw the file as
  current iff `mtime <= last_synced`, and the old mtime keeps that true for every
  manifest of the repo, while a file edited after some section's sync stays
  stale for it. Bumping only this section's `last_synced` (the first idea) makes
  every other section re-upload the file, and two sections then keep forcing
  each other to re-upload it (once per new file or URL change; a re-upload of a
  published classic quiz can need "Save It Now"). Editors still notice the
  change through the size and inotify, and git through ctime, which `utime`
  cannot reset.
- **Verified live** on the sandbox course (2026-11-29): a run with a registered
  key wrote lines into all 12 tracked files (pages, assignments, discussions,
  quiz, module, syllabus) and the next run uploaded and wrote nothing. Each
  URL was then opened in Chrome and showed the right item:
  `/courses/<id>/assignments/syllabus` is the syllabus page (title "Syllabus for
  <course>", body as uploaded), and the modules page has an `<a
  id="module_<id>">` element, so `#module_<id>` jumps to that module. A
  same-origin `fetch()` of an assignment URL without `Accept: text/html` gets
  a 400 from Canvas; with that header, or in the address bar, it is 200.
- No manifest or repo-format change: the lines are YAML comments (no parsed
  value changes) and `record_canvas_urls` is optional.

### Course-directory resolution

Every command that acts on an existing course takes `COURSE_DIR` and resolves it the same
way: `update`, `publish`, `prune`, `fix-manifest`, `fix-markdown`, `upgrade`,
`generate-due-dates`, `list-titles`, `find-canvas-orphans`, `find-local-orphans` and
`emit-workflow`. The
argument is declared once, by `cli._course_dir_argument()`, as a plain string (not a
`click.Path`, which would reject a registry key) with `course_registry.complete_course` as
its `shell_complete`. `cli._resolve_course(course_dir, config)` does the resolving, prints
`Course dir: <absolute path>` (plus `  (course KEY)` when a key was used) as the first
line of output, and returns `(directory, config)`:

- **Argument given** — `course_registry.resolve_course()`: if a directory exists at that path
  it is used as typed, with no walking up (a wrong path still fails with the missing
  `course_settings/canvas.toml`, rather than silently acting on some parent directory the
  user did not mean). Otherwise the argument is looked up as a key in the registry. A path
  therefore beats a key. Neither → an error that lists the registered keys; a registered
  directory that is gone → an error naming the key. The "path as typed" check
  (`_usable_dir` / `_usable_file`, used by `resolve_course`, `resolve_courses`, `is_group`,
  `resolve_config` and `resolve_term`) treats an `OSError` as "no such path". A relative
  argument is checked against the current directory, and `Path.is_dir()` raises on errors
  other than "not found", such as EIO from a stale mount. Without the catch, running
  `gg update 142` from an unreadable directory crashed before the key lookup that does not
  need that directory.
- **Argument omitted** — walk up from the current working directory via `find_repo_root()`
  looking for `course_settings/course_settings.toml`, so the command can be run from any
  subdirectory of the course. If no course encloses the cwd, the command exits asking for
  the argument. `prune` is the one exception: its argument is `required=True`, so it is
  never inferred from the cwd (it changes Canvas).
- **Config** — the second return value is `--config` if the command line gave one, else the
  registry entry's `config` (joined to the course directory), else `None`, meaning the
  command's own default `<course dir>/course_settings/canvas.toml`. Only a course named by
  key can get a registry config; a path, or a walk-up, never does. Commands with no
  `--config` (`upgrade`, `generate-due-dates`, `find-local-orphans`, `emit-workflow`)
  discard it. The manifest name derives from the config path (`manifest_path_for`), so a
  registry config selects the section's manifest exactly as `--config` does.
- **Groups** — a `[courses]` entry can be an array (a group) of elements. An element is a
  registered key of a non-group entry, an absolute or `~` path string, or a `{path, config}`
  table. A string is tried as a key first, then as a path. It is never resolved against the
  current directory. `course_registry.resolve_courses(arg)` returns the courses the argument
  stands for: one for a path or a plain key, N for a group. It checks the whole group first. An
  empty array, an array element, an element that names another group, a bad table and a
  non-key relative string are all `RegistryError`. A member whose directory is missing is
  returned anyway. `is_group(arg)` says whether an argument is a group key (a directory at the
  path wins, so it is then not a group). `resolve_course` and `resolve_config` raise
  `RegistryError` for a group key, so no caller can take the first member by accident.
  `cli._for_each_course` does the fan-out. It sits between the options and
  `_handle_cli_errors` on `update`, `publish`, `prune`, `fix-manifest`, `fix-markdown`,
  `upgrade`, `generate-due-dates`, `list-titles`, `find-canvas-orphans`,
  `find-local-orphans`, `emit-workflow` and `cp`. For a group it dies first if `--config` was
  given. Then it runs the command once per member, in order. Before each run it prints
  `=== GROUP: MEMBER (i/N) ===`. It catches `SystemExit` (nonzero is a failure),
  `click.exceptions.Exit`, `ClickException` and any other `Exception` (printed as
  `Error: TYPE: message`) per member. Every one of these commands also has
  `@_handle_cli_errors`. `KeyboardInterrupt` and
  `click.Abort` pass through and stop the whole command. After the last member it prints
  `13: ok, 14: failed` and exits 1 if any member failed. The wrapper passes the member's key
  (or its directory, for a path or table member) as `course_dir`, so
  `_move_check_commands` prints commands that work. It also sets the module-level
  `_current_member` context variable. `_resolve_course` reads it in place of resolving the
  string, because a table member has no key. It dies with the usual "not a directory" message
  when the member's directory is missing, which fails only that member. Members run one after
  another, so prompts work and two sections of one repo never touch a manifest at the same
  time. Every option, including `-t`, `-s`, `--new`, `--noop`, `--yes` and any `--output-dir`,
  applies unchanged to every member. `publish` therefore writes each member to the same
  `--output-dir` unless you run the members one at a time. `import` and `mv` take no course
  key, so groups do not apply to them. A path or plain key prints no heading and no summary.
- **`--config` values** — every `--config` option uses `_CONFIG_PARAM` (`_ConfigParam` in
  `cli.py`), which calls `course_registry.resolve_config`. A file that exists at the path as
  typed wins; otherwise a registered key gives that entry's `config` joined to the entry's
  own directory (a group key is an error) (or `course_settings/canvas.toml` there when it has none); otherwise the
  value stays a path and the command's own "Config file not found" error applies. Only the
  config comes from the key, never the course directory. A key whose file is missing dies in
  the converter with the path and the key. The entry config that `_resolve_course` supplies
  for a key course argument is not checked there (commands that ignore config must not
  fail), so a missing file gives the plain "Config file not found" error.

**Click gotcha.** `_course_dir_argument(required=True)` must not pass `default=None`: with
Click 8.4 an explicit `default=None` made a required argument optional, so `prune` fell
through to the walk-up. `tests/test_cli_course_dir.py::test_prune_requires_an_argument_even_inside_a_course`
guards it.

`find_repo_root()` lives in `config.py` because it encodes knowledge of the
`course_settings/` layout. `mv.py` re-exports it (`from .config import find_repo_root`) —
`mv` has always derived its repo root this way, from the source/dest paths rather than the
cwd, and that behavior is unchanged. `mv` has no `COURSE_DIR`, and `update -t/-s` still
resolve relative paths against the cwd; letting them use a registered course is in TODO.md.

`import` deliberately does *not* participate in resolution: its `OUTPUT_DIR` names a repo to be
**created** (it writes `course_settings/` itself and requires an empty or new directory),
so searching for an existing enclosing repo would be backwards. It gains `--register KEY`
instead (below).

### The registry (`course_registry.py`)

Per-user files live under `~/.config/markdown-to-canvas/` (`Path.home()` is looked up on every
call, so tests move `HOME`; `XDG_CONFIG_HOME` is not consulted):

| File | Purpose |
| --- | --- |
| `course_registry.toml` | `[courses]` table: `key = "<path>"`, `key = { path, config }`, or `key = [<element>, ...]` (a group); optional top-level `current_term = "<path>"` |
| `terms/<name>.toml` | term files, named by `--term` without `.toml` |
| `.env` | fallback for `CANVAS_API_TOKEN` and other variables |

The module imports nothing that reads `CANVAS_API_TOKEN` (no `config`, no `canvas_api`),
because `cli` calls `load_env_files()` before those imports.

- **Lazy reading.** `_read_courses()` is called only when a key must be looked up (and by the
  completion helpers), so a path argument or a walk-up works with a broken or missing
  registry. A whole-file TOML error is a `RegistryError` naming the file; an entry is
  validated only when *that* key is looked up (`_parse_entry`: string or table, keys limited
  to `path`/`config`, a leading `~` expanded, anything else non-absolute rejected), so one bad
  entry does not break the others. `RegistryError` subclasses `Exception`, not `ValueError`,
  so `die()` does not get a "KeyError or ValueError:" prefix.
- **Terms.** `resolve_term(arg)`: an existing file at the path wins, else
  `terms/<arg>.toml`, else an error naming both places and listing the terms. An argument
  ending in `.toml` is never looked up as a name.
- **Current term.** `current_term()` reads the top-level `current_term` key (via
  `_read_registry()`, which `_read_courses()` also uses) and returns the path: `~` expanded,
  a relative value joined to the registry file's directory. No term-name lookup. It raises
  `RegistryError` for no registry, no key, a non-string, or no file there; when the key is
  missing at top level but present inside `[courses]` (the line was put below the header) the
  message says to move it. It does not open the term file; the "term has ended" check is
  `generate_due_dates.check_term_not_over`, since reading a term file needs `relative_dates`.
- **`.env`.** `load_env_files()` keeps the old call (`find_dotenv(usecwd=True)`, `override=True`,
  so a `.env` from the cwd or a parent beats the shell) and then loads the fallback with
  `override=False`. Precedence: cwd `.env`, then the shell, then the fallback. The fallback load
  is skipped silently when the file is absent. It also sets `course_registry.token_source` to
  the place `CANVAS_API_TOKEN` came from (the `.env` path, "the shell environment", or None),
  and `config.load()` sets `config.last_token` to the token it returned and whether it came
  from the environment or a canvas.toml `[auth]` block. `_handle_cli_errors` catches
  canvasapi's `InvalidAccessToken` (expired or unknown token), prints the traceback, and dies
  with the full token and its source. This exists because a cwd `.env` overrides the shell,
  including `env -f FILE`, so a stale token in the directory you run from wins without notice.
  When no token is found, `config.load()` raises with a list of every place it searched
  (`config._missing_token_message`, from `course_registry.token_search_report()` plus the
  canvas.toml line). `load_env_files()` records the start directory and the `.env` it found in
  `env_search_start` / `env_search_found` for this. The list exists because the `.env` search
  starts at the cwd, so a token in `~/.env` is not found when you run from outside `~` (for
  example from a mounted drive), and the old one-line error did not show why.
- **`import --register KEY`.** `check_key_free()` runs before `run_import` (so a taken key
  stops before anything is written); `add_entry()` runs only after the import succeeded. It
  edits the registry with `tomlkit` (comments and other entries survive) and never overwrites a
  key. If registration fails after a successful import, the error says the import itself
  succeeded.
- **Completion.** `complete_course` returns the keys that start with the typed prefix plus a
  `dir` item, and `complete_term` the term names plus a `file` item (Click's shell scripts
  then fall back to directory or file completion when no key matches). Both swallow errors and
  read the registry at Tab time; `install-completion` writes Click's stock script, which calls
  the program on each Tab, so a key added later is offered without reinstalling.
  `tests/test_course_registry.py` drives Click's `bash_complete` protocol in a subprocess.

## CLI Options

### `--force-uploads`

Re-uploads every file regardless of its mtime vs `last_synced`. Bypasses the timestamp check for all file types (assets, content, modules).

### `--force-overwrite`

Skips the Canvas-side timestamp check entirely and always overwrites whatever is in Canvas. Use this when you know the local files are authoritative and want to avoid the extra API calls that the overwrite-protection check requires.

Without this flag, after a file passes the local mtime check, the tool fetches `updated_at` from Canvas for every item that already exists in the manifest. If Canvas has a newer version (i.e. someone edited the item directly in Canvas after the last sync) the upload is skipped and the file is added to a summary list printed at the end of the run — making it easy to review which items diverged before deciding whether to overwrite them.

`_canvas_is_newer` compares `updated_at` with `max(local effective mtime, last_synced)`. Comparing with the mtime alone blocked every re-sync whose cause was not a local edit: a course-flag flip or a changed date quoted by a date placeholder leaves the file older than the `updated_at` the tool's own previous upload set, so the file was always reported as "Canvas is newer". For a locally edited file the mtime is already later than `last_synced`, so that case is unchanged. (The flag-flip test passed before only because its mock `updated_at` was a `MagicMock`, which `get_canvas_updated_at` turns into `None`.) `last_synced` comes from the local clock and `updated_at` from Canvas's: a local clock running behind makes a re-upload look blocked (skipped and listed, the safe direction); one running ahead lets a Canvas edit made within that difference after the last upload be overwritten. Entries without `last_synced` still return False before any comparison (see "Stub creation").

### `--target-recursively / -t` (BFS selective sync)

Accepts a comma-separated list of local file paths. For each target, the tool:

1. Converts and uploads the file (subject to timestamp check, overridden by `--force-uploads`)
2. Extracts all locally-referenced files from its content:
   - Content files: local `<img src>` and `<a href>` targets found in the Pandoc-converted HTML
   - Module files: all items listed in the module body
3. Adds any unvisited referenced files to a BFS queue
4. Repeats until the queue is empty

Modules encountered during BFS are deferred until all other content in the BFS wave has been processed and has manifest entries, because `add_module_item` requires canvas IDs for all referenced content. This matches the ordering guarantee of the full sync.

The full course sync is skipped when `-t` or `-s` is present.

### `--single-target / -s` (non-recursive selective sync)

Accepts a comma-separated list of local file paths. Each file is converted and uploaded (subject to timestamp check) with no BFS traversal of its references. The full course sync is skipped.

### Combining `-t` and `-s`

`-t` runs first (full BFS). `-s` runs afterwards, independently — it does not consult `-t`'s visited set. Instead, the manifest `last_synced` timestamps written by `-t` prevent `-s` from re-uploading anything that `-t` just processed, because `needs_sync` compares file mtime against the freshly written `last_synced`.

This ordering means: run `-t` on a module to recursively re-sync everything it references, then run `-s` on a few additional targeted files without worrying about overlap.

### Target path resolution

Paths passed to `-t` and `-s` are resolved as follows:

- Absolute paths: used directly, then made relative to `COURSE_DIR`
- Relative paths: resolved relative to the current working directory, then made relative to `COURSE_DIR`

A target must be a file that is uploaded on its own. `_process()` in `run_targeted_sync` handles the others: any file inside `quizzes/<name>/` (a question file, for example) syncs the quiz `quizzes/<name>/<name>.md`, because a quiz syncs as one unit; a folder, a file in `snippets/` or `question_banks/`, and a file that is not `.md` in a content folder print `cannot be targeted` (or `is a folder`) and are skipped. Before this check a question file was uploaded as a new quiz, a snippet or a `.txt` file as a new page, and a folder raised `IsADirectoryError`.

Paths that resolve outside the repo root print a warning and are skipped.

### Sync modes: real, `--noop`, `--check-as-new-course`

`run_sync` takes `mode` (`sync.SyncMode`): `"real"`, `"noop"` (`update
--noop`) or `"new_course"` (`update --check-as-new-course`).
`run_targeted_sync` takes `"real"` or `"noop"` and raises `ValueError` for
`"new_course"`. `_setup_mode` returns `(api, course, manifest,
manifest_path)` for the mode and prints the dry-run banner; both dry runs set
`ctx.check_only`, which is what switches progress lines to "Would ..." (also
passed as `check_only=` to `sync_course_settings` and `_reorder_modules`,
which sit outside the ctx graph).

| | manifest | course | `api` | `manifest_path` |
| --- | --- | --- | --- | --- |
| real | loaded from disk | `capi.get_course` | `canvas_api` | the file |
| noop | loaded from disk | `capi.get_course`, requester wrapped | `dryrun.NoopCanvas` | `None` |
| new_course | `{}` | `dryrun.DryRunCourse` | `dryrun.DryRunCanvas` | `None` |

`manifest_path=None` makes `manifest_lib.flush()`/`record()` skip the disk
write, so in both dry runs the in-memory manifest can be updated freely (link
rewriting, stubs, module items and `annotatable_attachment` read it) and the
file is byte-identical afterwards.

Shared mechanism (see `sync.py` and `dryrun.py`):

- **API indirection**: all Canvas traffic in the sync pipeline goes through
  `SyncContext.api` (default: the real `canvas_api` module). Functions outside
  the ctx graph (`sync_course_settings`, `_make_stub_creator`,
  `_canvas_is_newer`, `_reorder_modules`) take an `api=capi` parameter, and
  both `run_sync` and `run_targeted_sync` pass the mode's `api` to them.
  Invariant: **no direct canvasapi calls in the run_sync or run_targeted_sync
  graph**. The last two exceptions went through `api` when `--noop` was added:
  `_sync_quiz`'s `course.get_quiz` is now `api.get_quiz` (`canvas_api.get_quiz`
  is a one-line wrapper; the dry-run classes return a placeholder, which only
  their own `sync_quiz_questions`/`finalize_quiz_publish_state` see), and
  `run_targeted_sync`'s direct `capi.*` calls (reads, `upload_asset`,
  `apply_assignment_group_rules`) now use its `api`.
- **`dryrun.DryRunCanvas`** mirrors the canvas_api function signatures and
  return shapes with fake ids. It is lightly stateful — assignment groups and
  rubrics "created" by the settings phase are returned by the corresponding
  `get_*_ids` calls — so name resolution (rubric references, assignment-group
  names) behaves exactly like a real first sync. Its `add_module_item`
  replicates the real function's *local* validation (manifest lookup,
  supported-type check) so missing module items still warn. When the pipeline
  grows a new canvas_api call, add its dry-run twin here; the full-fixture
  runs in `test_check_as_new_course.py` and `test_update_noop.py` catch a
  missing one as an AttributeError.

#### `--noop` (dry run against the current course)

`update --noop` (`-n`) runs the real pipeline with the manifest from disk and
the real course, so `needs_sync`, the section and rubric hash caches,
`_canvas_is_newer` and the unrecorded-move check decide what is reported
exactly as they decide what a real run does. Accepted with every other
`update` option except `--check-as-new-course`; needs a token.

- **`dryrun.NoopCanvas(DryRunCanvas)`**: writes are inherited from
  `DryRunCanvas`. Reads the pipeline uses (`get_canvas_updated_at`,
  `get_orphan_item`, `get_assignment_group_ids`, `get_rubric_ids`,
  `get_group_category_ids`, `get_module_ids_by_name`, `find_module_ids_named`)
  are forwarded to `canvas_api` by name (an explicit list, so a new write
  function is never forwarded by accident), and the name maps are merged with
  what the run has simulated, so a group or rubric "created" in phase 0
  resolves later. Live name maps are fetched once per run. Overrides that
  depend on the course: `sync_assignment_groups` and `sync_rubrics` create only
  names the course lacks (rubrics it has are reported as "Would update"),
  `create_or_update_module` records a created module's name for later lookups,
  and pages created or stubbed in the run get a `noop-new-page-N` URL.
- **Fake ids are negative** (counting down from -1). `NoopCanvas` answers a
  read about a negative id, or a fake page URL, itself
  (`get_canvas_updated_at` returns `None`), so a fake id never reaches Canvas
  and can never equal a real id. `DryRunCanvas` keeps 100001 upward.
- **Request backstop**: `dryrun.block_writes(course)` replaces the course
  requester's `request` with a wrapper that raises `NoopWriteError` for any
  method but GET. canvasapi objects fetched from the course share that
  requester. No read in the pipeline uses another method: GraphQL (always
  POST) is used only by `update_post_policy`, which is a simulated write.
- **Course guard**: `check_course(..., noop=True)` (see "Stored course").
- **Counts**: `SyncContext.counts` (`SyncCounts`: created, updated, skipped)
  is incremented where the "Would ..." lines are printed. `_count_action`
  counts an item as created when its manifest entry, before the upload, is
  missing, has no `canvas_id`, or has a negative one; otherwise as updated.
  `sync_course_settings` adds one update for the settings file when a section
  is stale and one per rubric sent; module order and dates-only updates count
  as updates; group sets/group categories as creates. Skipped counts content
  files and assets that `needs_sync` found unchanged. `_finish_run` prints the
  usual end-of-run summaries and then, in noop mode, `_print_noop_summary`
  (newer-on-Canvas and problems come from `ctx.newer_on_canvas` and
  `ctx.errors`). The counters are maintained in every mode but printed only
  under `--noop`. The CLI exits 1 when the run returned errors.
- **What it cannot report**: anything Canvas decides on a write. That
  includes the reads some `canvas_api` write functions make before writing
  (`sync_grading_standards` comparing against account-level schemes, for
  example), because the whole function is simulated.
- **Live check** (2026-10-07, sandbox course 2758791): `update --noop` sent 7
  requests and `--noop --force-uploads` 14, all GET; the manifest's SHA-1 and
  a snapshot of every page, assignment, discussion, quiz and module were
  identical before and after.

Other core subcommands: `mv` already had `--noop` and never contacts Canvas;
`import` and `publish` never write to Canvas, so none of them gained this
mode. The `emit-workflow` template never used `--check-all`.

#### `--check-as-new-course` (offline dry run of a fresh full sync)

Runs the **entire** `run_sync` pipeline as a dry run simulating a first sync
to a brand-new empty Canvas course. Nothing is uploaded, nothing is written,
Canvas is never contacted (no API token required — `config.load()` takes
`require_token=False`). Exits nonzero if any errors/warnings were collected,
so it can gate a deploy script. Rejected in combination with `-t`/`-s`
(it always checks everything), with `--force-uploads`/`--force-overwrite`
(both meaningless: every file is already treated as new and Canvas timestamps
are never consulted), with `--new`, and with `--noop`. It was called
`--check-all` (short form `-ca`) until 2026-10; the old names were removed
without an alias.
- **Manifest**: the on-disk manifest is ignored — the run starts from an empty
  in-memory dict, so every file takes the full first-sync path.
- **Output**: a `CHECK MODE` banner, then the normal pipeline output with
  action verbs softened via `ctx.check_only` ("Would upload:" instead of
  "Uploading:", `Link:` lines suppressed — the fake URLs mean nothing).
- **Pins**: honored by default. Pinned files are skipped, so a module listing a
  pinned item reports `some items could not be added` unless a link from other
  content stub-created the item (verified for a pinned quiz).
  `--ignore-pinned-resources` (rejected in `cli.update` unless
  `--check-as-new-course` is given) reaches `run_sync` as `ignore_pinned=True`:
  pins are still loaded and validated by `load_pinned_resources`, then
  `SyncContext.pinned` gets an empty list, so no `_skip_if_pinned()` call site
  changes. `check_pinned_resources_coverage` still gets the loaded list.
  `_print_check_pins_note()` prints after the banner whenever there are pins:
  the "temporarily unpinned" note (entries listed with `--verbose`) or, without
  the option, a hint naming it. `run_targeted_sync` never sees the option,
  because check mode rejects `-t`/`-s`; `import`, `mv` and `publish` never
  upload and need nothing.

What it cannot validate: anything only the Canvas server decides (date
rejections outside the term, quizzes needing a manual "Save It Now",
publish-state rejections, permissions). `sync_tab_configuration` is a no-op in
dry-run — tab ids/labels can only be checked against a live course.

## `prune` Subcommand

```text
Usage: markdown-to-canvas prune [OPTIONS] COURSE_DIR

  --delete         Delete the orphaned items from Canvas.
  --unpublish      Unpublish (set published=False) the orphaned items on Canvas.
  --manifest-only  Remove orphaned entries from the local manifest only; never
                   touch Canvas.
  --config PATH    Path to canvas.toml (default: <COURSE_DIR>/course_settings/canvas.toml)
  -y, --yes        Record the course for a manifest that has none without asking
```

`--delete`/`--unpublish` run the stored-course check (`cli._guard_course`, see
"Stored course (`_canvas_course`)" under the manifest file) after connecting;
`--manifest-only` does not, since it never contacts Canvas. `run_prune`'s orphan
scan skips the reserved course entry (its key is not a repo path).

Removes Canvas items whose local source file no longer exists. Because the
manifest is the only record of what the tool created, an entry is treated as an
**orphan** when `COURSE_DIR / <local_key>` is gone from disk — which covers both
deleting a file and renaming one. Since the unrecorded-move check, a rename made
without `mv` stops the next `update` instead of syncing the new path as a fresh
item. The orphan set comes from `unrecorded_moves.find_orphans`, shared with
that check.

Exactly one of `--delete`, `--unpublish`, or `--manifest-only` is required; there
is no default, so the intent is always explicit. Changes are applied immediately
(no preview or confirmation prompt). Pandoc is **not** required for this
subcommand.

`--manifest-only` is a local escape hatch: it drops every orphaned manifest entry
without contacting Canvas at all (no API token or course connection needed). Use
it to clear entries that the Canvas-touching modes leave stranded — items already
deleted on Canvas by hand, unsupported `canvas_type`s, or in-use protected
resources. It ignores the in-use protection and type-support rules below because
it never changes anything on Canvas; it only forgets the local bookkeeping.

When the Canvas object for a `--delete`/`--unpublish` orphan is **already gone**
(deleted manually or by an earlier run), Canvas returns a not-found error. The
desired end state is already reached, so this is treated as success and the stale
manifest entry is dropped rather than failing on every subsequent run.

### How it works

1. Load the manifest and compute the orphan set: every entry whose local file is missing.
2. Query Canvas for the resources it is **actively using** outside of modules — the
   course front page (`course.show_front_page()`) and anything linked from the
   syllabus body (`syllabus_body` scanned for `/courses/.../pages|assignments|...`
   references). These are protected: even when their local file is gone, prune
   keeps them rather than removing content Canvas still relies on.
3. For each orphan, dispatch by `canvas_type`:
   - If the item is covered by a `pinned_resources` entry in
     `course_settings.toml`, skip it (kept, manifest entry retained) — a pin
     means "never touch this on Canvas", and deleting a pinned quiz would
     destroy the student submissions the pin protects. `--manifest-only` is
     exempt (it never contacts Canvas).
   - If the item is in use as the front page or syllabus, skip it (kept, manifest entry retained).
   - `--delete`: fetch the object and call `.delete()`, then drop the manifest key.
   - `--unpublish`: set `published=False` on the object, then drop the manifest key.
   - The Canvas object is addressed by URL slug (`canvas_url`) for pages and by `canvas_id` for everything else — the same identifier rule used by the timestamp check.
4. Flush the manifest after each successful prune, so an interrupted run leaves a consistent file.
5. Print a `N deleted/unpublished, P kept (in use or pinned), M skipped, K errors` summary.

A failure on one item is caught, reported as a warning, and does **not** abort the
run — that entry keeps its manifest key so it can be retried.

### Type support

| `canvas_type` | `--delete` | `--unpublish` |
| --- | --- | --- |
| `page`, `assignment`, `discussion`, `announcement`, `quiz`, `module` | ✅ deleted | ✅ unpublished |
| `file` | ✅ deleted | ⏭️ skipped (Canvas files use a hidden/locked state, not a `published` boolean) |
| `question_bank` | ⏭️ skipped (no reliable delete via `canvasapi`) | ⏭️ skipped (no unpublish concept) |
| `syllabus`, `course_settings`, `module_order` | ⏭️ skipped (bookkeeping / course fields, no standalone object) | ⏭️ skipped |
| `external_module` | n/a — never treated as an orphan (see below) | n/a |

Skipped orphans print a warning and **retain** their manifest entry (nothing is
changed on Canvas), so they can be cleaned up manually if needed.

`external_module` entries (keys under `canvas_modules/`) are filtered out
*before* the orphan scan rather than skipped inside it: they cache the Canvas id
of a module that has no local file by definition, so the "no file on disk"
heuristic would flag every one of them on every prune run.

### Canvas-only modules in `module_order.toml`

`_load_module_order` classifies each `order` entry by whether it ends in `.md`:
a filename resolves through `modules/` and the manifest as before, anything else
is the name of a module that lives only on Canvas. Empty and non-string entries
raise `ValueError` (a whole-run config error, reported via `die()`), which is
what retires the older trick of using `""` to reserve position 1 for a module
the tool could not name.

Positions are the 1-based index into the full list, so Canvas-only entries
occupy real slots; `_local_module_positions` projects out just the file entries
for the per-module `position` passed during a normal content sync.

Name resolution (`_resolve_external_module_id`) matches on
`name.strip().casefold()` against `capi.get_module_ids_by_name(course)`, so a
capitalization change on the Canvas side does not break the file. Canvas allows
duplicate module names, hence the name→**list** of ids; an ambiguous name is an
error rather than a guess. The resolved id is cached as

```toml
["canvas_modules/Getting Started at Cascadia"]
canvas_id = 4213
canvas_type = "external_module"
```

so the happy path costs no `get_modules()` call at all. A cached id that fails
to reposition (module deleted or re-created by whoever owns it) falls back to a
fresh name lookup, which refreshes the cache. The one `get_modules()` call a
reorder pass may need is threaded through the loop as `name_index` so several
unresolved names still cost one request.

Under `--check-as-new-course` the simulated course is empty, so `DryRunCanvas`'s
`get_module_ids_by_name` returns an index in which *every* name resolves —
otherwise a check would report the real course's Canvas-only modules as
missing.

As with local modules, Canvas-only modules are repositioned only when
`module_order.toml` itself is stale (or targeted, or `--force-uploads`).
Canvas's insert-and-shift positioning keeps a correctly placed module in place
while other modules are re-synced around it.

`_reorder_modules()` returns `False` when any entry could not be positioned (a
file not found locally, a module not synced yet, a Canvas-only name that
matches no module or several, or a failed reposition call). The caller then
records the `module_order` manifest entry without `last_synced`, so the next
update tries the order again and repeats the message until every entry is
positioned.

## `fix-manifest` Subcommand

```text
Usage: markdown-to-canvas fix-manifest [OPTIONS] [COURSE_DIR]

  --config PATH                   Path to canvas.toml
  --clean                         Remove entries whose Canvas item is not in the course.
  --pair-canvas-with-local        Add entries for unpaired local files by title.
  --force-pair LOCAL_PATH=CANVAS_ID
                                  Pair one file with one Canvas item (repeatable).
  --apply                         Make the changes. Without it, only report.
  -y, --yes                       With --clean --apply, skip the course-switch confirmation.
```

Renamed from `clean-manifest` (2026-09-24; the old name was dropped with no
alias, and so was its `--no-canvas-check` option, which duplicated deleting the
manifest and `update`'s own course-change path; `plan_invalidate_all` stays
because `course_guard` uses it). The CLI wrapper is `cli.fix_manifest_cmd`. It
dies unless at least one of `--clean`, `--pair-canvas-with-local`,
`--force-pair` is given; `--force-pair` values are parsed before anything else,
so a malformed one fails before Canvas is contacted.

Order of work in `fix_manifest_cmd`:

1. Resolve the course, `_ensure_pandoc()` only with `--clean` (the referrer scan
   converts Markdown; pairing does not), `get_course`, then
   `clean_manifest.load_manifest` (repo format check + load).
2. Pairing without `--clean` on a manifest whose `_canvas_course` differs from
   the configured course → `die()`: the entries' IDs belong to the other course
   and would sit next to new ones.
3. `clean_manifest.list_course(course)` → `capi.list_course_objects(course)`,
   one listing for both jobs. Any exception except `ConnectionError` becomes
   `die()` before anything is written.
4. `--clean`: `plan_clean(manifest, listing.ids, ...)`. Pairing then runs on
   `working`, a shallow copy of the manifest without `clean_plan.removals`, so a
   dry run shows the pairs the clean frees up.
5. Pairing: `pair_manifest.collect_local_items(repo)` then
   `pair_manifest.plan_pairing(working, listing, local_items, forced,
   match_titles=pair_titles)`. A `PairError` → `die()`.
6. Without `--apply`: print both reports and stop. With `--apply`: the
   course-switch confirmation (only reachable with `--clean`, because of step
   2), `apply_clean` (flushes and records the course), `apply_pairing` +
   `set_course_identity` (flushes), then the reports.

### `capi.list_course_objects`

Returns `CourseListing(ids, items)`. `ids` is `{canvas_type: set(ids)}` for
`--clean`: pages by `page_id`, all assignments, discussion topics ∪
announcements (used for both `discussion` and `announcement`, since a topic's
announcement flag can change), classic quizzes, modules (also used for
`external_module`), files. `items` holds `CanvasObject` tuples for pairing, per
type. The assignment pool leaves out assignments whose `submission_types`
contains `discussion_topic` or `online_quiz`: those are graded discussions and
quizzes, and pairing an `assignments/` file with one would point it at the
wrong object. For files, `title` is the path below `course files/`, built from
`course.get_folders()` `full_name` plus `display_name` (the name
`upload_asset` uploads under); `published` is `not locked`; `size` is kept for
the re-upload decision. Exceptions propagate on purpose so a failed listing is
never read as "the course has none". This replaced `list_course_object_ids`.

### `--clean`

Implemented in `clean_manifest.py`.
Removes manifest entries whose Canvas object is not in the configured course,
without any title/slug matching (each entry already names its Canvas ID). This is
the repair path for three failure modes `update` cannot see because
`last_synced` says the entry is current: `course_id` changed after a sync, an item
deleted directly in Canvas, and a wrong type recorded by an older version (links to
`modules/*.md` once stub-created pages). It is also a way to switch a
manifest that records one course to another (see the stored-course check).

Canvas is only read. Pandoc is required (the referrer scan converts Markdown).

1. The ids come from `listing.ids` (above).
2. `check_entries(manifest, canvas_ids, config)` is pure:
   - skips the reserved course entry;
   - fixed-type folders (`_FOLDER_TYPES`: `modules/` → module, `assets/` → file,
     `quizzes/` → quiz) remove an entry of any other type. Content folders are not
     type-checked by folder;
   - `syllabus`: its `canvas_id` is the course id (`sync_syllabus` records it that
     way); a mismatch removes it and counts as *foreign evidence*;
   - `COURSE_LEVEL_TYPES` (`course_settings`, `rubrics`, `module_order`) have no
     checkable id (recorded as 0). They are removed only when there is foreign
     evidence (the stored course differs, or the syllabus mismatch above);
     otherwise listed as unchecked. Removing them is equivalent to
     `--force-uploads` for those files (all sections, rubrics and positions are
     re-sent), which the sync code already supports;
   - any type in `canvas_ids`: removed when `int(canvas_id)` is not in the set.
     Pages are compared by `page_id`, never by `canvas_url`, because slugs repeat
     across courses (a Spring and a Fall copy both have `lecture-01`);
   - anything else (e.g. `question_bank`) is listed as unchecked.
3. `plan_clean` runs only when something is removed: `find_referrers` reuses
   `local_orphans.collect_sources` / `collect_local_refs` (snippet-expanded,
   course-flag branches not applied, so the result is a superset) plus the
   `front_page` / `dashboard_image` keys of `course_settings.toml`. Each surviving
   manifest entry that references a removed key goes into `plan.resync`; a
   `course_settings.toml` reference goes into `plan.settings_sections`.
4. `apply_clean` (only with `--apply`) deletes the removed keys, pops
   `last_synced` from each `resync` entry, pops the named section hashes (and
   `last_synced`) from the settings entry, records the configured course with
   `set_course_identity`, and flushes once.

Why re-sync marking drops `last_synced` instead of back-dating it: a back-dated
`last_synced` would make `needs_sync` true, but `_canvas_is_newer` would then
compare Canvas's `updated_at` (set by the previous render) with the later of the
local mtime and the back-dated `last_synced`, both older, and skip the file as
"Canvas is newer". An entry without `last_synced`
bypasses that check (see "Stub creation"). The cost is that edits made directly in
Canvas to a marked file are overwritten, which is why the report lists them.

With `--apply`, when the manifest records a different course, the CLI prints the
plan and asks for confirmation (`--yes` skips it; no TTY and no `--yes` → `die()`).
Without `--apply` nothing is written, not even the course record.

Not handled: a page renamed on Canvas keeps its old `canvas_url` in the manifest
(checked by id, so the entry is kept); stray Canvas objects are never deleted
(use `find-canvas-orphans`); links already rendered to an object that still exists
but is the wrong one (e.g. a discussion linking to a stray page stub) are not
detected, since the referenced entry itself is valid.

### `--pair-canvas-with-local` and `--force-pair`

Implemented in `pair_manifest.py`. Connects local files that have no entry to
Canvas items that already exist, so `update` does not create duplicates after
`import`, a `cp` into a course that already holds the content, a lost manifest,
or a move to a course copied inside Canvas. Neither `import` nor `cp` writes
manifest entries; `import`'s internal imscc identifiers are not kept in the
local files, so the title is the only thing left to match on.

`collect_local_items(repo)` lists what `update` would sync, with the ignore
matcher applied: `.md` files in content folders (every top-level folder except
`_NON_CONTENT_DIRS`, the same list as `sync._phase_content`), typed by
`infer_canvas_type`; `quizzes/<q>/<q>.md`; `modules/*.md`; and everything under
`assets/` (walked like `sync._walk_assets`, so an ignored folder hides its
contents), whose `title` is the path below `assets/` and which carries its size.
Titles follow `update`: frontmatter `title`, else the stem (the folder name for
a quiz). Frontmatter snippets are not expanded. A YAML error puts the file in
`scan_errors` instead.

`plan_pairing(manifest, listing, local_items, force_pairs, match_titles)` is
pure:

- `_claimed(manifest)` maps (pool, Canvas id) → manifest key. Discussion and
  announcement entries claim both topic pools; `external_module` claims the
  module pool. Claimed items are never paired again.
- Forced pairs are checked first; every problem is collected and raised as one
  `PairError` (file not in `local_items`, no item of the file's type with that
  id, item claimed by another key, a file or item named twice). A forced pair
  may replace the file's own entry (`Pairing.replaced`). Forced items are then
  added to the claimed map.
- Existing entries whose Canvas item's normalized title differs from the local
  one go to `title_mismatches` (report only).
- With `match_titles`, per type: unclaimed Canvas items and entry-less local
  files are grouped by `normalize_title` (`html.unescape`, NFKC, `_QUOTES`
  folding curly quotes and dashes, whitespace collapsed, `casefold`).
  `_pair_group` pairs a group: each local file (path order) first takes a
  candidate whose stripped title is identical, then the rest are zipped with the
  remaining candidates in `_tie_break` order (published, has submissions, lowest
  id). `has_submissions` is `has_submitted_submissions`, which only assignments
  report. Groups with more than one item on either side go to `duplicates`.
- Suggestions: `difflib.SequenceMatcher` ratio of the normalized titles between
  leftover local files and leftover Canvas items of the same type, taken
  greedily from the highest score so each side appears at most once, down to
  `SUGGESTION_THRESHOLD` (0.6). They are only printed.

`apply_pairing` writes `{canvas_id, canvas_type}` with the type from the local
side (so a topic in `announcements/` is recorded as an announcement even when
Canvas lists it as a discussion), plus `canvas_url` for pages (slug) and files
(download URL). There is no `last_synced`, for the same reason `--clean`'s
re-sync marking drops it (see above): the next update must render the file's
links with this course's IDs, and `_canvas_is_newer` must not skip it. Modules
and quizzes get no `canvas_item_ids` / `canvas_question_ids`; their sync clears
and rebuilds the items and questions anyway. Files are the exception: when the
local size equals the Canvas `size`, the entry gets `last_synced = now`
(`file_is_current`), since a file has no links to render and re-uploading
identical bytes only costs time. A same-size file with different bytes is
missed; touching it re-uploads it.

Referrers of newly paired files are not marked for re-sync. A file already
synced that links to an entry-less file would have stub-created that file and
recorded it, so an entry-less file has no synced referrers, except ones the
clean in the same run already marked.

`print_plan` prints suggestions as `--force-pair <shlex-quoted key=id>` with the
titles and score in a shell comment, then one complete command. The command is
built in the CLI (`command_prefix`) from this run's course argument, `--config`,
mode flags and `--force-pair` values, plus `--apply`, so pasting it repeats the
run with the new pairs added.

## `fix-markdown` Subcommand

`cli.fix_markdown_cmd` → `markdown_cleanup.py`. Local only: no config, no Canvas call. `collect_markdown_files(repo)` runs `check_repo_format`, then walks content folders (`local_orphans._content_dirs`), `modules/`, `snippets/`, `quizzes/`, `question_banks/` (all `.md`, including question files) with `local_orphans._walk_files` (hidden and `.canvasignore`d paths pruned), plus `course_settings/syllabus.md`. Top-level files such as `README.md` are not included. `plan_fix_markdown(files)` returns a `FixMarkdownPlan` of `FileFix(path, before, after)`; the CLI prints each file's zero-context unified diff (`FileFix.diff_lines` drops only the two file-header lines; filtering on a `---` prefix used to hide removed `---` rule lines) and, with `--apply`, `apply_fix_markdown` writes them. No format-version bump: nothing about how files are read changed.

`clean_markdown_file_text` splits off frontmatter raw (`split_frontmatter_raw`, unparsed, so it round-trips byte for byte) and runs `clean_markdown_body` on the body. The only frontmatter change is `indent_frontmatter_comments`: a line starting with `#` gets four leading spaces (`FRONTMATTER_COMMENT_INDENT`, the indent import's `_build_frontmatter` has written since commit a910169), because VS Code reads a column-0 `#` line in frontmatter as an H1. Repos imported before that commit have unindented comment lines. An indented `#` line right after a block scalar (`key: |`) would become part of the scalar's text, so the frontmatter is parsed with `yaml.safe_load` before and after and the change is dropped if the data differs or either parse fails. Indenting a comment changes no parsed value, so no format-version bump. Every pass skips fenced code blocks (`apply_outside_fences`) and inline code. The passes, in order:

1. **`repair_swapped_links`**: `[Label][https://url](text)` → `[Label](https://url)text`, unless the URL is a defined reference label.
2. **`remove_stray_brackets`**, per paragraph (split on blank lines). `_structural_brackets` finds brackets that are syntax: a `]` followed by a balanced `(...)` (link/image), by a valid attribute block, or by `[label]` naming a reference definition; a group whose own text is a defined label (shortcut reference); `[^…]` footnotes; task boxes after a list marker; reference definition lines. Each such `]` is paired with its opener by the backward scan. All other unescaped, non-code brackets are stray. They are deleted only if the paragraph has a *seam*: a stray `]` directly followed by `[` where the text between the neighbouring brackets on at least one side contains whitespace. That condition is what separates Word debris (`our ][Finding`, `inven][t][s][ citations`) from prose like `a[i][j]`. This pass runs before the attribute pass on purpose: a trailing `[ ][ ]{.EOP}` still has its block, so the second group is structural and the first forms a seam (`[F][inding] … [ ][ ]{.EOP}` needs this to qualify).
3. **`filter_pandoc_attrs(…, strip_word_attrs)`**: a block containing a Word marker (`is_word_marker`: `.SCXW\d+`, `.BCX\d+`, `.EOP`, `.NormalTextRun`, `.TextRun`, `.OutlineElement`, spelling/grammar/comment/track-change classes, `ccp-*`, `paraid`, `paraeid`) is reduced to id + style; other blocks are returned unchanged, so authored `{class="Button"}` or `{.underline}` survive. Both policies (this one and import's `keep_id_and_style`) also run `drop_noise_styles` on every block: `_clean_style_token` splits a `style=` value on `;` and removes `font-size`, `font-family` and `margin-bottom` declarations (`_NOISE_STYLE_PROPS`) and `color` set to black (`_BLACK_RE`: `#000`, `#000000`, `black`, `rgb(0,0,0)`), then rewrites the token with the rest (keeping its trailing `;`, if it had one) or drops it if nothing is left. Canvas's editor and Word wrap text in nested spans carrying only these, and put `font-size: 14px; margin-bottom: 4px` on headings (which renders the h2 at 14px). Black text inside a styled heading banner overrides the banner's white. The allowlist-by-omission is deliberate: the College 101 repo's other declarations (image centering, banner colours and padding, highlights, callout backgrounds, float) change the page's look. A value holding `;` inside quotes (a font list) would split wrongly, but font-family is dropped whole anyway. Emptied spans and fenced divs are unwrapped as on import. Both callers also pass `drop_white_text=True`: `filter_pandoc_attrs` first collects `styled_elements` (below) and the ranges of those with a background (`_background_value`: `background-color` or `background`, ignoring `transparent`/`none`/`inherit`/`initial`/`unset`), and `_filter_blocks` runs `drop_unbacked_white` on every block whose `{` lies outside all of them before the policy. `drop_unbacked_white` removes a `color` declaration that `parse_css_color` reads as white from a style with no background of its own. The ranges are what keep white heading-banner text: `## [Telephone]{style="color: #ffffff;"} {#telephone style="background-color: #008fc5"}` (College 101 kleahy repo) sets the background on the heading and the white only on the span. The ranges are computed on the whole text and shifted into each fence-free segment, because a `:::` div can enclose a fenced code block and so span segments. The policy alone could not do this: it sees one block's tokens.
   Then **`remove_bare_divs`** (fix-markdown only): `<div>` tags with no attributes are removed along with their matching `</div>` (paired by a stack that also holds attributed opens, so `<div class="box">` keeps its close); an unmatched `</div>` or bare `<div>` is removed too. Tags in fenced or indented code blocks (`code_block_lines`) and inline code are skipped. Lines left empty are deleted by the first `_tidy_changed_lines`.
4. **`repair_prose`**, which import also runs (`_html_to_markdown`, after `_collapse_redundant_spans`). In order:
   - **`shorten_horizontal_rules`**: a line of 4+ dashes (pandoc writes 72 for `<hr>`; VS Code's preview renders that oddly) becomes `---`, keeping up to 3 spaces of indent, when both neighbours are blank, a `:::` fence line, or the text's edge. That condition excludes setext heading underlines (text directly above) and pandoc multiline-table borders (table text on one side).
   - **`flatten_stacked_list_markers`**: a line starting with two or more list markers (`- - - x`, `1.  1.  x`; not a thematic break like `- - -`) keeps only the last; following lines indented at least `indent + removed width` (blank lines included when the next non-blank line qualifies) are dedented by that width. This is how Word's multi-level lists come through pandoc: outer `<li>`s holding only an inner list. The result is less indented than Canvas showed (Canvas presumably hid the outer bullets with `list-style` styles pandoc drops).
   - **`split_empty_break_paragraphs`**: a run of `\`-only lines right after a line ending in a hard break is Word's empty paragraph (two `<br>` = a drawn empty line). List context (the block's first line is a list marker or indented) → the run is deleted, and the previous line's `\` too if the next line is blank or a list marker (then it ends the item); a blank line would make the whole list loose, which pandoc renders as `<li><p>` on every item. Paragraph context → the run becomes one blank line, unless `_inline_open` finds an unclosed `[` or an odd number of `**` runs before it (Word often puts the empty paragraph inside a styled span; splitting there leaves `]{style=…}` as visible text — found on the College 101 repo) or the next line would start another block after a blank line (`_BLOCK_START_RE`: 4-space indent, list marker, heading, quote, fence, table); in those cases it is deleted as in a list.
   - **`drop_final_hard_breaks`**: a trailing `\` is removed only when the next line is blank or the text ends, since pandoc then emits `<br />` right before `</p>`/`</li>`, which browsers do not draw. Kept: breaks mid-paragraph; a `\`-only line whose previous line also ends in a break; and a break after an image alone in its paragraph (`_LONE_IMAGE_RE`, list marker allowed), because removing it turns the paragraph into a pandoc implicit figure with the alt text as a visible caption — found by rendering a real course before and after. A `\`-only line that is removed is deleted, not left blank.
   - **`fix_emphasis_spaces`**: units are paragraphs and list items (split at blank lines and before list-marker lines; emphasis cannot cross either). Unprotected `*` runs (not in code, attribute blocks, link targets, HTML tags, math) are paired in order, `**` first then `*`; a `*` run with whitespace on both sides is skipped (bullets, `5 * 3`). An opener with a space after it (`|** Developed`) gets the space moved before it; a closer with a space before it (`: **In`) gets the space moved after it. A `**` with whitespace on both sides has the inner whitespace dropped: as a closer when a `**` is open (`Developed ** |`, `**Respond: **` at a line end), as an opener when not, provided a later `**` in the unit could close it (`| ** Developed`); otherwise it is skipped, so `2 ** 3` stays. "Inner whitespace" is only spaces, tabs and no-break spaces on the marker's own line: when the run before a closer reaches the line start it is indentation (`?\` + newline + `   ** Make…` in the mpanitz College 101 repo, a closer pushed onto the next line), and when the run after an opener reaches the line end the opener can't open; both are left alone (the opener case abandons the width). Nothing removes whitespace on the outer side of a marker, so the word after a closer is never joined to it. `**word**word` text in course repos comes from somewhere else: the mpanitz College 101 history shows import writing `**Tip:\xa0**If` and a later commit made in VS Code turning it into `**Tip:**If`, which matches markdownlint's MD037 auto-fix (it deletes spaces inside emphasis markers; the user's VS Code formats Markdown with markdownlint on save). Fixes apply only if the runs pair up; a unit with a `***` run or a `\*` is left alone. The College 101 repo has one item (`**Reflect on Your Career/Industry\**` … `Questions: **`) that stays garbled for that reason.
   - **`unescape_quotes`**: `\'`/`\"` → `'`/`"` except inside fenced and indented code blocks (`apply_outside_code_blocks`), inline code, attribute blocks, `](…)` destinations and titles, HTML tags, and `$…$` (where `\'` is a LaTeX accent), and not after an escaped backslash. Because the tool reads `markdown+smart`, straight quotes become curly on the next upload; the README says so.

**Indented code blocks.** `code_block_lines` returns the line indices of fenced blocks (`_fenced_code_lines`) plus indented ones (`_indented_code_lines`), and `apply_outside_code_blocks` applies a transform to the runs of other lines. `_indented_code_lines` is a heuristic: a block starts at a line indented 4+ columns (tabs as 4) past the current list item's content column, or 4 outside a list, when the previous line is blank, an ATX heading, a `:::` line, a fenced-code line or the text's start (so an indented line inside a paragraph is lazy continuation, not code); it continues through lines at least that indented and blank lines between them. The list context is the content column of the latest list-marker line and is cleared by a blank line followed by a line indented under 4 that is not a list item. Blockquotes are not handled. Only `unescape_quotes` and `remove_bare_divs` use it; the other passes still skip only fenced blocks.

**Grid tables.** `clean_markdown_body` first runs `grid_tables.convert_grid_tables(body, code_block_lines(body))`, before the numbered passes and outside `_tidy_changed_lines`, for two reasons: the HTML output puts blank lines around block content in a cell on purpose, which the tidy step would delete as "emptied" lines, and the later passes then see each cell's text as contiguous lines instead of interleaved with the other columns. A table starts at a line that is a border (`+` then `-`/`=`/`:`/`+`, ending in `+`, indent allowed) and runs over lines with the same indent prefix that are borders or `|…|` rows, ending at its last border. The parser is lenient on purpose: it splits each row line on `|` that is not backslash-escaped and not inside a backtick code span (`_split_cells`), and ignores column positions, because the tables it exists for are the ones whose `|` no longer line up with the borders (import's attribute filtering shortened cells without re-padding; see "Tables are imported as pipe tables"). A row's lines are collected per column, dedented and stripped of outer blank lines. The first `=` border below the top one ends the header; only the first header row is kept as header, the rest (and footer rows) become body rows, matching pandoc's pipe-table writer and the College 101 case of a table whose rows are all headers (`=` border at the bottom). No `=` border means no header; the pipe output then has an all-empty header row, which pandoc reads as none. Alignment comes from the colons of the `=` border (or the top border). If every cell is one line of inline text after joining (`_is_inline`: no blank line, no heading/list/quote/fence/HTML-block start, no hard break, no indented continuation) and has no `|` inside code (`_pipe_safe`), the table becomes `| a | b |` / `| --- | --- |`; otherwise an HTML table whose inline cells are written `<td>text</td>` on one line and whose block cells are `<td>`, blank, the Markdown lines, blank, `</td>`. Pandoc's `markdown_in_html_blocks` parses the Markdown in both forms (the blank-line form gives `<p>`s), so links, snippet references and attribute blocks in cells keep working; this matches import's fallback. Lines keep the table's indent, so a table inside a list item stays in it. Not converted, and reported as `TableWarning(line, reason)` in `FixMarkdownPlan.tables` (line numbers offset by the frontmatter in `clean_markdown_file_text`): a border with a different number of segments from the top border (merged columns), a row line with a different number of cells, a cell containing a partial border (`+---`, row spans), an unclosed code span. The CLI prints these after the contrast list.

**Glued emphasis warnings.** `plan_fix_markdown` also runs `find_glued_emphasis` on each cleaned body (line numbers offset by the frontmatter) into `FixMarkdownPlan.glued`; the CLI prints them and nothing is changed. The body is split into the same units as `fix_emphasis_spaces` (blank lines, list-marker lines; `_EMPH_UNIT_SEP_RE`), units touching a code block (`code_block_lines`) are skipped, and `_emphasis_pairs` pairs the unprotected `*` runs (same protection list, same `***`/`\*` bail-out): an opener has no whitespace after it, a closer none before it, a run with whitespace on both sides is not emphasis, and a width whose runs do not pair cleanly yields nothing. A pair is reported when the character after the closer, or before the opener, is alphanumeric (`str.isalnum`, so a no-break space or punctuation counts as separated). The text shown runs from the opener (or the start of the joined word) to the end of the joined word. These come from markdownlint's MD037 auto-fix (see `fix_emphasis_spaces` above): on 2026-11-01 the two mpanitz College 101 repos had 24, the untouched kleahy import none.

**Contrast warnings.** `plan_fix_markdown` also runs `find_low_contrast` on each file's cleaned body (line numbers offset by the frontmatter's lines) and stores the results in `FixMarkdownPlan.contrast`; the CLI prints them after the diffs and nothing is changed. `styled_elements` finds every span (`[text]{…}` with a style; images skipped), ATX heading with a styled heading block (the block on a `#` line that is preceded by whitespace, or not by `)`, `]` or a backtick; its range is the whole line) and fenced div with a styled `{…}` open line (range: open line through close line). Links and inline code are not included. For each element that sets `color` or a background, `_effective` takes the element's own value, else that of the innermost enclosing element (range containment), else `CANVAS_TEXT_RGB` (#2d3b45) on `PAGE_BACKGROUND_RGB` (white). `parse_css_color` reads hex, opaque `rgb()`/`rgba()`, a short table of basic named colours and `var(--ic-brand-font-color-dark)` (as the Canvas text colour; 276 uses in the course repos); anything else makes the element skipped, as does visible text that is empty after removing markup. `contrast_ratio` is the WCAG 2 formula; the minimum is 3:1 on a heading line and 4.5:1 elsewhere (WCAG AA; font sizes are not used because `drop_noise_styles` removes them). A heading banner and the span inside it usually repeat the same colours, so a warning is reported once per (line, colour, background). On the mpanitz College 101 repo it reports 29 banners, all white on a light background (as low as 1.1:1 for white on #faf8f6).

`_tidy_changed_lines` diffs old and new lines, once after passes 1–3 and once after `repair_prose`. After passes 1–3, lines the passes emptied (a line that held only `[ ]{.EOP}`) are deleted, since an empty line would split a paragraph; after `repair_prose` they are not (`drop_emptied=False`), because its blank lines are deliberate. Both times, trailing whitespace is trimmed on a changed line only if its ending differs from the original's (so an existing two-space hard break survives; the no-break space Word puts in its `[ ]` spans is covered by `[^\S\n]`).

Verified on the College 101 repo (28 of 63 files changed) by rendering each file with pandoc before and after: the text is identical apart from bracket and asterisk characters and quote curling, except where debris had broken parsing (links and bold now render), no figures appear or disappear, and `<li>` counts drop only by the flattened wrapper items.

## `import` Subcommand

Converts an exported Canvas course (`.imscc` file) into a local Markdown repo ready for use with this tool.

```text
markdown-to-canvas import <imscc_path> <output_dir>
```

- `<imscc_path>`: `.imscc` zip file **or** a pre-extracted directory (auto-detected)
- `<output_dir>`: where the course repo is written (fails if non-empty)

**Implementation:** `src/markdown_to_canvas/imscc_import.py`

**Scaffolding written up front, before any content conversion:** every folder in
`TOP_LEVEL_FOLDERS` (`pages`, `assignments`, `discussions`, `announcements`,
`quizzes`, `question_banks`, `modules`, `snippets`, `assets`, `course_settings`)
is created even if the course has nothing to put there, so the repo layout is
always the full shape described in README's "How it works" — an empty
`announcements/` is as informative as a missing one would be confusing. A
default `.gitignore` and `.canvasignore` are also written (see `_DEFAULT_GITIGNORE`
/ `_DEFAULT_CANVASIGNORE`); both are starting points the user is expected to
edit as the course grows, not a fixed policy — `.gitignore` covers OS/editor/
Office junk, `.canvasignore` covers the same junk (so nothing junk-like is
uploaded to Canvas either) plus commented course-specific examples (per-term
material, feedback drafts). `.canvasignore` also actively excludes
`course_definition/**` — the `init_course` skill's convention for instructor
reference material (scope-and-sequence docs, curriculum outcome guides) that
should never reach Canvas, even before that folder exists. Neither lists the
tool's own manifest files — `ignore.py`'s `load_ignore_matcher()` already
excludes those unconditionally.

### IMSCC resource classification

| IMSCC type | href / file location | → category |
| --- | --- | --- |
| `webcontent` | `wiki_content/` | `page` |
| `webcontent` | `web_resources/` | `asset` |
| `imsdt_xmlv1p1` | `gXXX.xml` (topicMeta `<type>` = `topic`) | `discussion` |
| `imsdt_xmlv1p1` | `gXXX.xml` (topicMeta `<type>` = `announcement`) | `announcement` |
| `associatedcontent/...` | `gXXX/*.html` | `assignment` |
| `imswl_xmlv1p1` | `gXXX.xml` | `external_url` |
| `imsqti_xmlv1p2/...` | `gXXX/assessment_meta.xml` (standard) or via `<dependency>` (Canvas export) | `quiz` |
| `imsbasiclti_xmlv1p0/v1p3` | `<file href>` in `lti_resource_links/` or root | `lti` (no local output) |
| `associatedcontent/...` | `non_cc_assessments/*.xml.qti` (objectbank root child) | `question_bank` |
| `associatedcontent/...` | `non_cc_assessments/*.xml.qti` (assessment root child) | skipped (quiz-linked QTI, handled via quiz dependency) |

**Quiz detection — two manifest formats:**

Canvas uses two different manifest layouts for quizzes depending on export version:

- **Standard format**: `imsqti_xmlv1p2/` resource with `href="gXXX/assessment_meta.xml"` and a `<file>` child pointing to the QTI questions file. Both `meta_path` and `qti_path` come directly from this one resource.

- **Canvas export format**: `imsqti_xmlv1p2/` resource with `href=""` (empty) and a `<dependency>` child referencing a companion `associatedcontent/` resource. The companion resource's `href` points to `assessment_meta.xml` and its `<file>` children list both the meta file and a `non_cc_assessments/*.xml.qti` QTI file. The `non_cc_assessments/*.xml.qti` is preferred for question parsing because it uses `question_type` and `points_possible` metadata labels (vs. `cc_profile` labels in the CC format QTI in `gXXX/assessment_qti.xml`).

**LTI resources:** Canvas sets `href=""` on `imsbasiclti_` resource elements; the actual file path is in a `<file href="...">` child. The `imscc_path` is read from this child. LTI 1.3 resources cannot be round-tripped into a usable local format (tool installation is platform-specific), so no local output is written. LTI items in modules are handled separately via the module item's own `url` field.

**Question banks:** `non_cc_assessments/*.xml.qti` files whose root child element is `<objectbank>` (Canvas question pools) are classified as `question_bank` and converted to `question_banks/{slug}/`. Files whose root child is `<assessment>` (quiz-linked QTI) are skipped since the quiz's own dependency chain already handles them.

The `_syllabus` resource (`course_settings/syllabus.html`) → `course_settings/syllabus.md`.

### Processing phases

1. Extract zip to a temp dir if needed; pass directory through unchanged
2. Parse `imsmanifest.xml` → build in-memory resource map (`gXXX → {category, local_path, title, ...}`)
3. Copy `web_resources/` → `assets/`, preserving subdirectory structure
4. **Pages:** strip `<html>/<head>/<body>` wrapper, rewrite internal links, Pandoc HTML→Markdown, write `pages/{stem}.md` with `title` and `published: true` frontmatter
5. **Assignments:** read `gXXX/assignment_settings.xml` for title, points_possible, due_at, lock_at, unlock_at, submission_types, grading_type, workflow_state; convert HTML body; write `assignments/{stem}.md`
6. **Discussions:** parse topic XML body and paired topicMeta for title, published, require_initial_post; if `<attachments>` block present, append a `## Attachments` section with `../assets/{href}` links; write `discussions/{slugify(title)}.md`. (Announcements — topicMeta `<type>` = `announcement` — are routed to phase 6a instead.) A checkpointed discussion (`<sub_assignments>` inside the topicMeta's `<assignment>`, with `sub_assignment` elements tagged `reply_to_topic` and `reply_to_entry`) is read by `_parse_checkpoints`: it writes a nested `checkpoints` block (each checkpoint's `points_possible`; `replies_required` from the topic-level `<reply_to_entry_required_count>`, 1 when absent or not a positive integer) and drops the parent's summed `points_possible` and empty `due_at`. Each checkpoint's due date goes into the `due_dates` entry as `reply_to_topic_due_at`/`reply_to_others_due_at` (`_collect_due_date(..., keys=_CHECKPOINT_DATE_KEYS)`; `_due_dates_rows` writes `unlock_at`, the two keys, `lock_at`) and stays in the block as a commented `# due_at:` line (a key starting with `#` in a nested mapping is rendered that way by `_render_mapping`). `_build_frontmatter` renders nested mappings with 4-space indents and writes the comment from `_NESTED_KEY_COMMENTS` directly above `reply_to_others:` (that these are each student's replies to other students' posts). An export with only one of the two tags is imported as a plain discussion. Exported dates have no UTC offset and are UTC; they are copied as they are (see the time-zone note under "Discussion checkpoints").
6a. **Announcements:** a discussion topic whose topicMeta `<type>` is `announcement`. Only the announcement body itself is imported — student replies/likes/comments are never present in an IMSCC export, so there is nothing to drop. The body is read exactly like a discussion (shared `_read_topic_body()`, including any `## Attachments`). Frontmatter carries only two active fields: `title` and `published: false` (**always** false on import, regardless of the export's `workflow_state`). Because Canvas has no draft state for announcements, `published: false` means `update` **does not post it yet** — it stays staged in the repo until you set `published: true` (e.g. post the midterm reminder when the midterm is near); see the "Content mapping" announcements entry. Every other topicMeta leaf element (`type`, `workflow_state`, `discussion_type`, `delayed_post_at`, `posted_at`, …) is written as a **commented** frontmatter line (`# key: value`) — the settings Canvas actually accepts (`canvas_api.ANNOUNCEMENT_SETTABLE_FIELDS`) take effect if the user uncomments them, and the rest are reference-only. The topicMeta `<position>` element is **dropped entirely** (not active, not commented): Canvas orders announcements by post date, not position, so exposing it would falsely imply announcement ordering is controllable from the repo. Written to `announcements/{slugify(title)}.md`. See `parse_announcement_meta()` / `convert_announcement()`. On `update`, a `published: false` announcement is skipped (not posted); see the announcements entry under "Content mapping" and `_upload_announcement()` in the sync pipeline.
6b. **Quizzes:** read `gXXX/assessment_meta.xml` for quiz settings; parse QTI 1.2 XML (`gXXX/gXXX.xml`) for questions; write `quizzes/{slug}/{slug}.md` and one file per question under `quizzes/{slug}/questions/`; unsupported question types emit a warning and are skipped

**Assignment group / rubric association:** Assignments, graded discussions, and quizzes each carry an `assignment_group_identifierref` (top-level for assignments/quizzes, nested under `<assignment>` for discussions); assignments and discussions additionally carry `rubric_identifierref` + `rubric_use_for_grading`. `_resolve_assignment_group_and_rubric()` resolves these IMSCC identifiers against identifier→title maps built once in `run_import()` from `assignment_groups.xml`/`rubrics.xml`, writing `assignment_group_id`/`rubric` frontmatter fields by title (matching how `sync.py` resolves them) and `rubric_use_for_grading` → `use_for_grading` (only when a rubric is present). Refs that don't resolve print a warning and are dropped rather than written as unresolvable raw identifiers.
6c. **Question banks:** parse `non_cc_assessments/*.xml.qti` objectbank files; read bank metadata (bank_title, bank_context_uuid, bank_state) from `<qtimetadata>`; parse all `<item>` children as questions (same QTI format as quizzes, plus `original_answer_ids` metadata written as a commented-out frontmatter line); write `question_banks/{slug}/{slug}.toml` and one question file per item under `question_banks/{slug}/questions/`
7. **Modules:** read `course_settings/module_meta.xml`; emit items in position order (see below); write `modules/{slugify(title)}.md`
8. **Course settings:** collect data from all `course_settings/*.xml` files and `imsmanifest.xml` metadata; write:
   - `course_settings/course_settings.toml` — all course-level settings (see below)
   - `course_settings/syllabus.md` — syllabus HTML converted to Markdown
   - `course_settings/events.md` — calendar events (if any exist in `events.xml`)
   - `course_settings/rubrics.toml` — rubric definitions with criteria and ratings (if any exist in `rubrics.xml`)
   - `course_settings/files_meta.toml` — file visibility/lock metadata (from `files_meta.xml`)
   - `course_settings/canvas.toml` — connection config skeleton pre-populated from `context.xml`
   - `media_tracks.xml` and `canvas_export.txt` are skipped (no useful round-trip content)

### Internal link rewriting

Applied to raw HTML before calling Pandoc (phases 4–6):

| Source link | Rewritten to |
| --- | --- |
| `$CANVAS_OBJECT_REFERENCE$/assignments/gXXX` | `../assignments/foo.md` |
| `$CANVAS_OBJECT_REFERENCE$/pages/gXXX` | `../pages/foo.md` |
| `$CANVAS_OBJECT_REFERENCE$/discussion_topics/gXXX` | `../discussions/foo.md` |
| `$CANVAS_OBJECT_REFERENCE$/modules/gXXX` | `../modules/foo.md` (modules are registered in `temp_manifest` before content conversion) |
| `$CANVAS_OBJECT_REFERENCE$/assignments/gYYY` where `gYYY` is a graded quiz's or graded discussion's embedded `<assignment identifier>` | `../quizzes/foo/foo.md` / `../discussions/foo.md` |
| `$WIKI_REFERENCE$/pages/some-slug` (older RCE links name the page by URL slug) | `../pages/some-slug.md`, matched against the `wiki_content/` file stem |
| `$IMS-CC-FILEBASE$/path/to/file` | `../assets/path/to/file` |
| `https://...` | unchanged |

Graded quizzes (`assessment_meta.xml`) and graded discussions (topicMeta) each embed an `<assignment identifier="...">` whose id differs from the quiz/topic resource id and appears nowhere in `imsmanifest.xml`. Canvas's RCE links to those items through that assignment id. `_register_assignment_aliases()` (called at the end of `parse_imsmanifest()`) adds a `TempEntry` with `category="assignment_alias"` for each one, sharing the target's `local_path`. No converter phase selects that category, so the quiz/discussion is still converted once.

An id that resolves to nothing (typically a link copied from an older course whose target was never brought over; Canvas's own `data-api-endpoint` on these points at the old course) → the whole `<a>` is unwrapped, keeping only its inner content, and a warning names the output file and link text. Removing only the href would make pandoc emit `[text]( "title")`, which `update` resolves to the file's own directory and reports as "local path is a directory". The rewriter substitutes the sentinel `_UNRESOLVED_HREF` first and unwraps anchors carrying it with `_UNRESOLVED_ANCHOR_RE`.

### Heading level handling

Canvas LMS silently converts any `<h1>` in page/assignment/discussion content into a styled paragraph, which looks like a heading but is invisible to screen readers (an accessibility regression). To keep imported content H1-free, `_shift_headings_down()` (applied to converted Markdown in phases 4–6 and to the syllabus/events) shifts every ATX heading down one level (H1→H2, H2→H3, …).

This shift is **conditional**: it runs **only when the converted Markdown actually contains an H1**. Canvas itself already prevents H1s in the content it exports, so the common case is that there is nothing to do and headings keep their original levels — an H2 stays an H2 rather than drifting to H3 on every round-trip. The shift kicks in only when an H1 slips through, demoting it (and everything below it) by one. Existing H6 headings cannot be shifted deeper; they are left at H6 with a printed warning.

The complementary check on the **upload** side (`sync.py`) is unconditional: any content whose rendered HTML contains an `<h1>` is rejected with an error so the author fixes the source rather than letting Canvas silently mangle it.

### Pandoc attribute simplification

Pandoc's HTML→Markdown conversion (`_html_to_markdown()`, used by every content type during import) attaches curly-brace attribute blocks to headings, links, images, spans, code, and fenced divs (`::: {...}`) — e.g. `## Heading {#my-id .some-class data-foo="bar" style="color:red"}`. Most of these attributes are Canvas RCE cruft with no meaning outside Canvas. `_simplify_pandoc_attrs()` strips every such block down to just:

- `#id` — kept because in-document anchor links (e.g. a table of contents) may target it
- `style="..."` — kept because it's user-authored formatting, minus the declarations that only restate defaults (font-size, font-family, margin-bottom, black text colour; see `drop_noise_styles` in the `fix-markdown` section) and white text with no background (`drop_white_text`, same section). Canvas's editor wraps text in `<span style="font-size: 12pt;">`, often nested; such a span is unwrapped.

Everything else (classes, `data-*`, `target`, etc.) is dropped. If a block has nothing left after filtering, the `{...}` (and its braces) are removed entirely — including the bare single-class shorthand Pandoc emits for divs with exactly one class and no other attributes (`::: classname`).

The work is done by `markdown_cleanup.filter_pandoc_attrs(markdown, policy)`, shared with `fix-markdown`; `_simplify_pandoc_attrs()` passes the `keep_id_and_style` policy and `skip_code_blocks=False` (import has always processed fence lines too, so a code block's `{.python}` is dropped as before), then strips trailing whitespace. Two details matter:

- **Emptied spans are unwrapped.** When a span's block (`[text]{.cls}`, detected by `]` immediately before `{`) is emptied, its brackets are removed as well (the `[` is found by a backward, balance-counting scan within the paragraph that skips inline code and escaped brackets). Before 2026-09 only the block was removed, leaving `[text]`, which pandoc renders with visible brackets. With Word Online content, where every run of text is its own classed span, that produced `C[heck out our ][Finding Data](url)[ and ]…` — see the `fix-markdown` section. Images (`![…]`) are never unwrapped.
- **Quoted values may contain braces.** `ATTR_BLOCK_RE` matches double-quoted values with backslash escapes as a unit. The earlier `\{[^{}\n]*\}` could not match Word's `ccp-props="{\"134233117\":false}"`, so whole Word blocks survived import untouched.

Fenced divs get one further step: if a div's attribute block ends up empty, the div wrapper itself (both the opening and closing `:::` fence lines) is removed and its content unwrapped, recursively for nested divs. Since Pandoc only ever emits fenced-div syntax for a `<div>` that has at least one attribute (an attribute-less div is passed through as raw HTML instead), fence pairing is done on the pre-simplification text — every opening fence line is guaranteed to have content, and every bare (attribute-less) `:::` line is unambiguously a closing fence.

### Tables are imported as pipe tables

`_html_to_markdown()` calls pandoc with `to="markdown-grid_tables-simple_tables-multiline_tables"` (`_PANDOC_TO_MARKDOWN`), so the only table syntax left to the writer is the pipe table. The other three formats pad every cell to a fixed width, and the attribute simplification above runs on pandoc's output: deleting a heading's `{#id style="..."}` or unwrapping a `[**text**]{style="color: #000000;"}` span shortens the cell's text without re-padding it, so the `|` separators no longer line up with the `+---+` borders (or the dash line, for simple tables). Pandoc then reads each misaligned row as a single merged cell with literal `|`, `**` and `##` in it. Found on the College 101 repos (2026-11): a "Type of Motivation" table with `<h2>` headings in its cells and a podcast rubric with styled header spans. Pipe tables don't depend on alignment.

When a table can't be a pipe table (pipe cells hold inline content only: a cell with several paragraphs, a list or a heading, or a merged `colspan`/`rowspan` cell), pandoc falls back to a raw HTML `<table>` block. That is deliberate. Leaving `grid_tables` on would make the fallback a grid table, which breaks the same way. The raw HTML keeps its attributes, since `filter_pandoc_attrs` only edits `{...}` blocks. Other behaviour:

- A table whose HTML has every row in the header (the `+===+` line at the *bottom* of an old grid table) becomes a pipe table whose first row is the header and the rest body.
- A table with no header row gets a pipe header row of empty cells; pandoc's reader treats an all-empty pipe header as no header, so it round-trips.
- `|` in cell text is written as `\|`.

Repos imported before this change can still contain broken grid tables; `fix-markdown` converts them (see "Grid tables" under the `fix-markdown` subcommand).

### Nested span collapsing (`_collapse_redundant_spans`)

Runs immediately after `_simplify_pandoc_attrs()` in `_html_to_markdown()`, and cleans up what that pass leaves behind. Pandoc writes an inline `<span>` (and a `<div>` it cannot express as a fence) as `[content]{#id .class}`. Canvas nests several of these around exported content, so once the meaningless `{.class}` blocks are dropped what remains is a run of bare brackets carrying no formatting:

```text
[[[[[[[[[text]]]]]]]{#module_sequence_footer_container}]]
```

The pass keeps only the pairs that still mean something — the character immediately after the close is `(` (link), `[` (reference link), or `{` (an attribute block that survived) — and deletes the rest, yielding `[text]{#module_sequence_footer_container}`.

**This is a performance fix, not cosmetics.** Pandoc parses nested bracketed spans by backtracking exponentially, measured at roughly 3x per level: 3 levels 0.07s, 5 levels 0.59s, 7 levels 4.9s, 8 levels 14.7s, 9 levels several minutes — on a 691-byte file, on every conversion of it, forever. One such file in a real course repo made a `find-local-orphans` run take 5 minutes instead of 5 seconds (see the orphan-detection section).

Safety rules, in order of how much they matter:

- **Only contiguous runs of two or more `[`.** A lone `[text]` is left alone: it is indistinguishable from prose the author wrote (`the value at position [0]`) and costs nothing to parse. This is the single rule that makes the pass safe to run unconditionally.
- **Fenced code blocks and inline code spans are skipped** (`apply_outside_fences` plus an inline-backtick scan). `a[i][j]` and `m[[0]]` are real content in a programming course.
- **Escaped brackets are skipped.** This is what makes the pass lossless in the import pipeline specifically: pandoc *escapes* author-typed literal brackets when writing Markdown (`<p>literal [[x]]</p>` → `literal \[\[x\]\]`), so an unescaped run is always pandoc's own span markup and never author content. Outside the importer that guarantee would not hold, which is why this lives in `imscc_import.py` rather than `convert.py`.
- **Unbalanced runs are left alone.** `_match_bracket_run()` returns `None` when it cannot pair every open in the run, and the caller skips it rather than guessing. (The mismatched real-world case — 9 opens, 7 closes, an id, then 2 closes — *is* balanced overall and is handled.)

The pass is idempotent, and a run may span a line break (`[[[[[[[[[Thanks!\n--Mike]]]]]]]]]` is one run).

Repos imported before this pass existed can still contain such runs; nothing rewrites them retroactively (`fix-markdown` deliberately does not run this pass: in hand-written Markdown `[[1, 2], [3, 4]]` in prose is not pandoc's markup), but `find-local-orphans` names the offending file and says to check for nested `[]`s.

### Module file generation

- `ContextModuleSubHeader` indent 0 → `## Title` heading
- `ContextModuleSubHeader` indent ≥ 1 → `- Title` plain-text list item (with `(indent-1)*2` leading spaces)
- `WikiPage` / `Assignment` / `Discussion` / `DiscussionTopic` / `Quizzes::Quiz` → `- [display_title](../type/file.md)` (`DiscussionTopic` is the name used in real Canvas IMSCC exports; `Discussion` is the IMS CC name — both are handled)
- `ExternalUrl` → `- [display_title](https://url)` — if the linked webLink resource has `target` or `windowFeatures` attributes on its `<url>` element, they are appended as an HTML comment: `<!-- target="_blank" windowFeatures="width=800" -->`
- `ContextExternalTool` (LTI embedded tool) → `- [display_title](url)` (URL comes from the module item's own `url` field, not the LTI resource XML)
- `Attachment` (Canvas File) → `# SKIPPED: Attachment - "title"` comment line + printed warning (no local file equivalent)
- **Per-item published state:** Items with `workflow_state` != `active` in `module_meta.xml` get `<!-- published="false" -->` appended. During sync, the comment is parsed and the tool attempts to set `published=false` on the Canvas module item via a follow-up PUT (Canvas ignores the flag on the initial create call). ExternalUrl items always get the follow-up PUT, `published=true` included, because Canvas creates them unpublished whatever the create call says and whether or not the module is published (measured in the sandbox course 2026-10-04). Content items (Page, Assignment, etc.) need no publish PUT: their published state mirrors the underlying content's. **Known Canvas bug:** the API returns 500 for File-type module items, so those cannot be unpublished programmatically — the tool prints a summary of affected items at the end of the run. The `publish` subcommand skips unpublished items entirely (not rendered in the HTML, not followed for reachability — including any assets reachable only through unpublished links).

### Course settings output (`course_settings/course_settings.toml`)

A TOML file written inside the `course_settings/` folder capturing all course-level metadata. `_write_course_settings_toml` writes `format_version = repo_format.FORMAT_VERSION` and `created_by = repo_format.tool_version()` as the first two lines, before every other key and comment (see "Repo format version and `upgrade`"). Sources and content:

| Source file | Fields extracted |
| --- | --- |
| `imsmanifest.xml` (lom metadata) | `last_modified`, `copyright_restrictions`, `copyright_description` |
| `course_settings.xml` | All elements: title, course_code, dates, visibility flags, grading settings, tab configuration, post policy, etc. |
| `grading_standards.xml` | `[[grading_standards]]` — title, data (threshold array), points_based, scaling_factor |
| `assignment_groups.xml` | `[[assignment_groups]]` — title, position, group_weight, rules (drop_lowest etc.) |
| `late_policy.xml` | `[late_policy]` — deduction enablement, deduction amounts, interval |
| `context.xml` | `canvas_domain` → pre-fills `canvas.toml` base_url; `course_id` → pre-fills `canvas.toml` course_id |
| `wiki_content/*.html` (`<meta>`) | `front_page` — see below |
| discussion `topicMeta`, `assignment_settings.xml` | `group_categories` — the distinct group set/group category names, see below |

After every other section, `_write_course_settings_toml` adds `[relative_due_dates]` (`_relative_due_dates_section()`): help comments and the shared settings commented out directly under the header (so an uncommented key lands in that section), including `relative_dates.CUTOFF_HELP` for `dont_reschedule_dates_before` (shared with migration 8 -> 9) and `relative_dates.CLAMP_HELP` for `clamp_lock_at_to_last_day_of_term` (shared with migration 12 -> 13), then `relative_dates.DEFAULT_TIMES_HELP` and the real keys in `relative_dates.DEFAULT_TIMES` (`default_unlock_time = "00:00"`, `default_lock_time = "23:59"`), then an empty `[relative_due_dates.tables.default]` with `items = []`. It goes last because a key uncommented under it must not be captured by a later header. `_write_term_example()` then writes `course_settings/term_dates.toml`, entirely comments, unless the file exists. Tests that check "commented keys precede the first header" cut the text at `[relative_due_dates]` for this reason. See "`generate-due-dates` Subcommand".

**Group sets/group categories.** Canvas exports a group discussion's or group assignment's group set/group category by **name** (`<has_group_category>true</has_group_category>` + `<group_category>Project Groups</group_category>`), never by ID, and exports no definitions or groups for them (verified on a real export). `parse_topic_meta()` reads the *topic-level* pair with `_el_text` (direct children only: a graded discussion's nested `<assignment>` carries its own `has_group_category`, false in the observed export); `parse_assignment_settings()` reads the pair from `assignment_settings.xml`. Either writes `group_category_id: "<name>"` as active frontmatter. The old code read a `<group_category_id>` tag that Canvas never exports, so group settings were silently lost. `_note_group_category()` collects names in first-seen order on `ImportContext.group_categories`, and `_write_course_settings_toml` always writes `group_categories` (as `[]` when empty) with the other top-level live arrays, before any section header.

### Additional course settings outputs

| Output file | Source | Content |
| --- | --- | --- |
| `course_settings/rubrics.toml` | `rubrics.xml` | `[[rubrics]]` — identifier, title, boolean flags, points_possible, rating_order; nested `[[rubrics.criteria]]` with description, long_description, points; nested `[[rubrics.criteria.ratings]]` with id, description, long_description, points. Fields `sync_rubrics()` never uploads are written commented out — see [Import-only settings are written commented out](#import-only-settings-are-written-commented-out) |
| `course_settings/files_meta.toml` | `files_meta.xml` | `[[folders]]` — path, hidden; `[[files]]` — identifier, locked, hidden, display_name, unlock_at. Entirely import-only; written with a banner saying so |

Boolean fields (`true`/`false`) are stored as TOML booleans. Numeric fields are stored as int or float. Empty elements are omitted. The nested `default_post_policy` element is stored as a TOML inline table.

`_parse_course_settings_full()` is otherwise a straight pass-through of every element in `course_settings.xml`, with one exception: keys in `_COURSE_SETTINGS_DROP` are discarded rather than round-tripped, because the exported value is an artifact of the *source* course. Currently that is just `grading_standard_id` — a Canvas id valid only where it was exported from. `update` resolves the real id by matching `[[grading_standards]]` titles against the target course and its account chain, so the imported value had no legitimate use; worse, being on the `course.update()` allowlist, it would override that resolution on any metadata-only run and silently swap the course's grading scheme. It is now also in `_COURSE_METADATA_SKIP`, so repos imported before this change stop uploading the stale value.

### Front page comes from the page, not from `course_settings.xml`

Canvas does not record *which* page is the home page in any course-settings XML. `course_settings.xml` carries only `default_view` (`wiki` / `modules` / `assignments` / ...); the identity of the wiki home page lives in a `<meta name="front_page" content="true"/>` tag in that page's own `wiki_content/*.html`.

`convert_page()` reads that tag (`_html_meta()`, which searches only the `<head>`, so a page whose *body* quotes the same markup is not mistaken for the home page) and records the page's repo-relative path on `ImportContext.front_page`. The page phase runs before the course-settings phase, so `create_course_settings()` receives it and writes `front_page = "pages/<slug>.md"` next to `default_view`. A cartridge marking two pages keeps the first and warns; `default_view = "wiki"` with no marked page also warns, since the resulting repo cannot say what the home page is.

This was missed until 2026-09: `import` wrote `default_view = "wiki"` and no `front_page`, which left the home page with **no inbound reference anywhere in the repo** — it is in no module, and nothing links to a home page. `find-local-orphans` counts `course_settings.toml`'s `front_page` as a reference (`collect_settings_refs()`), so with the key missing it reported the course's landing page as unreferenced, and `zzRemoveUnusedCanvasFiles.sh` deleted it. Anything reachable only through that page (e.g. an office-hours page) was then orphaned by the next run, cascading. Repos imported before this change need the key added by hand.

### Import-only settings are written commented out

Import is a generic pass-through; upload is an allowlist (`_COURSE_METADATA_KEYS` minus `_COURSE_METADATA_SKIP`, plus the sections `sync_course_settings()` handles by hand). Anything imported but outside the allowlist used to be written as an ordinary-looking key that `update` silently dropped, with nothing in the file to distinguish it from a live setting. Those keys are now written **commented out**.

Four module-level tables in `imscc_import.py` drive this:

| Constant | Applies to | Comment header emitted |
| --- | --- | --- |
| `_COMMENTED_BY_DEFAULT` | `title`, `course_code` | "Optional overrides; uncomment to replace what your school set" |
| `_COMMENTED_ADMIN_ONLY` | `start_at`, `conclude_at`, `restrict_enrollments_to_course_dates`, `is_public`, `is_public_to_auth_users`, `open_enrollment`, `self_enrollment`, `usage_rights_required` | "Usually admin-only; uncomment only if your Canvas role may set them" |
| `_IMPORT_ONLY_READ_ONLY` | `last_modified`, `root_account_uuid` | "Read-only in Canvas; these cannot be changed." (a bare `#` line separates it from the next group) |
| `_IMPORT_ONLY_NOT_UPLOADED` | `copyright_*`, `storage_quota`, the five Canvas feature flags, and the five keys in neither key set (`default_wiki_editing_roles`, `allow_student_organized_groups`, `show_total_grade_as_points`, `filter_speed_grader_by_student_group`, `indexed`) | "Not uploaded by markdown-to-canvas; editing these has no effect." |
| `_RUBRIC_IMPORT_ONLY_KEYS` | rubric `identifier`, `public`, `points_possible`, `hide_score_total`, `free_form_criterion_comments`, `rating_order`; criterion `criterion_id` | file-level header in `rubrics.toml` |

`_COMMENTED_BY_DEFAULT` and `_COMMENTED_ADMIN_ONLY` are the odd ones out: those keys *are* on the upload allowlist and take effect the moment a user uncomments them. `_COMMENTED_BY_DEFAULT` is commented because institutions populate `title`/`course_code` per section (the value carries section number and term), so a sync that re-sent the cartridge's stale value would clobber something useful. `_COMMENTED_ADMIN_ONLY` is commented because Canvas gates those fields on account-level role permissions: which of them a teacher may set varies by school, and Canvas rejects the *entire* `course.update()` with a bare 403 when the body holds one the account may not touch. `update` recovers (see "Permission-gated metadata fields" under course settings), but at the cost of one PUT per field, and the values are institution-owned anyway. A user whose role does have the permission can uncomment them and they upload normally.

Commenting `title` out would have degraded `publish`, which used it for the website title and would otherwise have fallen back to the repo directory name. So `_write_course_settings_toml()` also emits `_PUBLISH_TITLE_KEY` (`title_for_publish_to_website`), **uncommented**, holding the same value. It is a markdown-to-canvas key rather than a Canvas one — it is on no upload path, so editing it cannot reach the course — and it is emitted as a flat key before any section header, like everything else at that level. `publish.load_site_name()` now resolves `title` → `title_for_publish_to_website` → `name` → `course_code` → repo directory name; `name`/`course_code` stay in the chain for hand-written repos that predate this.

The import-only wording is deliberately split. Only the `_IMPORT_ONLY_READ_ONLY` pair is verified un-settable; the feature flags and `storage_quota` are skipped because nobody implemented them, not because Canvas is known to refuse them — hence the weaker "not uploaded by this tool" phrasing for everything else. Do not upgrade that claim without testing against a live course.

Two keys look droppable and are not: `group_weighting_scheme` is absent from `_COURSE_METADATA_KEYS` but `update_course_metadata()` translates it into `apply_assignment_group_weights`, and `dashboard_image` is in `_COURSE_METADATA_SKIP` only because `upload_course_image()` handles it separately. Both stay live. `_COURSE_SETTINGS_DROP` is a different mechanism again — "do not write this key at all" rather than "write it commented".

**Mechanics.** Generated files are built as `tomlkit` documents (see "Generated TOML layout" below). A commented key is a real `tomlkit` comment whose text is `key = value` rendered by `tomlkit` (so escaping stays correct; strings are always single-line), added by `toml_write.add_commented()` for flat keys and, for `rubrics.toml`, by `toml_write.fill_table(..., commented=...)`, which puts the comment where the key would sit. Rating-level `id` is import-only too but sits inside an inline `ratings = [...]` table, so it cannot be commented out on its own; the `rubrics.toml` header says so instead. `files_meta.toml` is 100% import-only and gets a banner rather than a fully commented body.

**Ordering.** The commented block is emitted with the other flat keys, *before* any `[section]` header — a commented line cannot itself break parsing, but a user who uncomments a key below a header would silently nest it. Fixing this ordering also fixed a live bug: `due_dates` (a top-level key) was appended after the `tomli_w` output, which emits `[late_policy]` and `[default_post_policy]` tables at the end — so any course with a late policy produced a file where `due_dates` parsed as `late_policy.due_dates`. `_write_course_settings_toml()` now adds flat keys → commented block → `due_dates` and `tab_configuration` (both top-level inline arrays) → `[late_policy]`/`[default_post_policy]` → arrays-of-tables, in that order because `tomlkit` appends items where they are added.

**Generated TOML layout.** `import` writes `course_settings.toml`, `rubrics.toml`, `files_meta.toml`, question-bank `.toml` files and `module_order.toml` with `tomlkit` through `toml_write.py`, and `mv` rewrites `module_order.toml` with `tomlkit` so comments survive (`_updated_module_order_text()`: a rename keeps the list length, so entries are changed in place and the array's own formatting and comments are untouched). `tomli_w` chose between `[[table]]` blocks and inline `[{...}]` arrays from a 100-character row heuristic the caller could not override, and a `[[table]]` header captures every bare key after it, so a longer row could silently move top-level keys into a table. `toml_write` fixes the layout by key instead: keys in `INLINE_TABLE_ARRAY_KEYS` (`tab_configuration`, `due_dates`, `ratings`, `rules`, `folders`, `files`) are inline arrays of inline tables at any length; any other list of dicts (`grading_standards`, `assignment_groups`, `rubrics`, `criteria`) is a `[[table]]` block array; a list of lists (grading-scale `data`) is a multi-line outer array with each `[name, value]` pair on one line; a list of scalars is one line unless it would exceed 72 characters. `fill_table()` adds every plain key before any sub-table, because `tomlkit` appends and a bare key added after a table header lands inside that table. `tomlkit` writes inline tables as `{a = 1}` (no inner spaces). No `FORMAT_VERSION` bump was needed: the same keys and values are written and files from the old layout parse to the same data. Manifests (`manifest.flush`, `repo_format._write_manifest`) still use `tomli_w`; they are machine-written and hold no arrays of tables whose layout matters. For editing an existing file in place, `toml_write` also has `insert_key()` (insert at a body index), `insert_top_level_key()` (before the first table header, so the key stays top-level) and `add_to_top_level_array()` (append missing names to a top-level string array, creating it if absent); `upgrade` and `cp` use them.

**Side effect on existing repos.** `compute_settings_section_hashes()` hashes `metadata` as "every top-level key not claimed by another section". Commenting keys out removes them from the parsed dict, so the first `update` after a re-import re-sends the metadata section once. Harmless.

`canvas.toml` is written with `base_url` pre-filled from `context.xml`'s `canvas_domain` (instead of a placeholder). If `context.xml` is absent, the placeholder is used.

### Key behaviours

- **No manifest written** — IMSCC `gXXX` identifiers are not real Canvas numeric IDs; the first `sync` run creates all items and populates the manifest with real IDs.
- **`course_settings/` directory** — `course_settings.toml`, `canvas.toml`, syllabus, events, and any other converted content land here.
- **`course_settings/course_settings.toml`** — all course-wide settings, alongside the rest of the course-settings files.
- **Centralized due dates** — during import, `due_at`/`lock_at`/`unlock_at` fields from assignments, discussions, and quizzes are collected into a `due_dates` inline-table array in `course_settings/course_settings.toml`. The individual `.md` files have these fields commented out (with a note pointing to the centralized file). During `update`/`publish`, centralized `due_dates` entries override any frontmatter dates; matching is by title (with an optional `type` field for disambiguation). Unmatched entries produce a warning. Each date field supports sentinel values (case-insensitive): `"NONE"` actively clears the date on Canvas; `"KEEP"` never sends the field (on create or update); `""` (empty string) behaves like KEEP but prints a warning; `"CREATE_NONE_THEN_KEEP"` sends an empty value (clearing the date) only when the item has no `canvas_id` yet, and acts as KEEP on every later update. The two differ only on first create, so `resolve_dates_symbolic()` and the `resolved_dates` cache map both to `"KEEP"`; both sentinels are kept deliberately. If Canvas rejects due dates (e.g. due_at outside availability window), the tool retries without dates and prints a warning.
- **Graded discussion metadata captured** — `points_possible`, `due_at`, etc. written to frontmatter even if not currently used by sync.
- **Quiz question slugification** — question filenames are derived from the QTI `title` attribute via `_slugify()`. Special characters (e.g. `+`) are stripped, so "What is 2+2?" becomes `what-is-22.md`.
- **Course-navigation tabs humanised** — `course_settings.xml`'s `tab_configuration` (an escaped JSON string of Canvas-internal numeric ids and `context_external_tool_<resource-id>` ids) is rewritten into a readable `tab_configuration` inline array. Numeric ids become string ids (`3` → `id = "assignments"`); external-tool ids are resolved to a human `label` via the tool's BLTI `<blti:title>` (with the original id kept for provenance). See `_convert_tab_configuration()`. `_write_course_settings_toml()` writes `tab_configuration` as an inline array under a plain key, before every `[section]` header, whatever the length of its rows. Under `tomli_w` (before the move to `tomlkit`) that depended on a row-length heuristic, and dumping it separately from the sections (before 2026-09) put `tab_configuration` under `[default_post_policy]`, where `update` ignores it. **Caveat:** Canvas only exports a BLTI resource for tools that ship as course *content*; tools used **only in course navigation** have no resource (and no name) in the cartridge — verified against real Canvas exports. Those tabs are written with an empty `label = ""` fill-in slot plus the id, and one summary warning is printed counting them. Sync skips an unfilled placeholder (it can't match a nameless tool); run `create-tool-aliases` against a Canvas course URL to resolve these labels automatically (see README), or supply them by hand.

### Console output style

```text
Extracting: course.imscc → /tmp/...
Copying asset: assets/Images/logo.png
Converting page: pages/syllabus.md
Converting assignment: assignments/week-1-problem-set.md
Converting discussion: discussions/week-01-forum.md
Converting announcement: announcements/midterm-reminder.md
  Converting question: quizzes/week-1-quiz/questions/what-is-2-plus-2.md
  Converting question: quizzes/week-1-quiz/questions/explain-gravity.md
Converting quiz: quizzes/week-1-quiz/week-1-quiz.md
Generating module: modules/getting-started.md
Done. Wrote course repo to: ./my-course/
```

## Repo format version and `upgrade`

`repo_format.py` owns the format version, the check every repo-reading operation runs, and the migrations behind `upgrade`.

**Where the version lives.** `course_settings/course_settings.toml` has a top-level integer `format_version` (missing file or key = 0); `import` also writes `created_by` (the tool version that ran `import`), and `upgrade` appends one string per version-changing run to `upgraded_by` (`"<tool version> on <date>: <from> -> <to>"`). These are the first keys in the file. Every `.manifest-*.toml` has its own `_repo_format` stamp (see the manifest file section), because manifests are local and can lag behind the committed settings on a second machine. `repo_format.FORMAT_VERSION` is the tool's version (currently 13). `tool_version()` returns `importlib.metadata.version("markdown-to-canvas")`, or `"unknown"`. `pyproject.toml` uses `hatch-vcs` (`dynamic = ["version"]`, `fallback-version = "0.0.0+unknown"`), so the version comes from git tags: `0.2.1.devN+g<hash>` after a `v0.2.0` tag. An editable dev install reports the version from its last install, so `created_by`/`upgraded_by` can be stale there.

**The check.** `check_repo_format(repo) -> None` reads the repo version and every manifest's stamp and raises `RepoFormatError` if any differs from `FORMAT_VERSION`: older says to run `markdown-to-canvas upgrade`, newer says to update the tool, and both versions and any offending manifest are named. It compares versions only; it never edits a file, so a matching version is taken to mean the files were set up correctly (`upgrade` is the one place that repairs `tab_configuration`). `RepoFormatError` subclasses `Exception`, not `ValueError`, so `_handle_cli_errors` does not prefix it with "KeyError or ValueError:". It is called first thing in each library entry point, so no code path reads a repo without it:

| Command | Call site |
| --- | --- |
| `update` | `sync.run_sync`, `sync.run_targeted_sync` |
| `update`, `prune` (guard) | `course_guard.check_course`, repo = `manifest_path.parent` |
| `prune` | `sync.run_prune` |
| `mv` | `mv.run_mv`, right after the repo root is found |
| `publish` | `publish.run_publish` |
| `find-local-orphans` | `local_orphans.find_local_orphans` |
| `fix-manifest` | `clean_manifest.load_manifest` |
| `fix-markdown` | `markdown_cleanup.collect_markdown_files` |
| `list-titles` | `sync.collect_title_items` |
| `generate-due-dates` | `generate_due_dates.plan_generation` |
| `find-canvas-orphans` | `cli.find_canvas_orphans_cmd`, since `orphans.find_orphans(course)` never receives the repo |

`import`, `setup`, `install-completion`, `create-tool-aliases` and `emit-workflow` do not check. The guard checks as well as `run_sync`/`run_prune` because the CLI runs the guard first and the guard can write the manifest. The second check is a few file reads.

**`tab_configuration` placement (upgrade only).** `fix_tab_configuration(doc)` walks every table and every element of every array of tables in a `tomlkit` document. A nested key with no top-level key is deleted from its table and inserted at the top level just before the first table header (above the blank line that separates them), through `tomlkit`'s private `Container._insert_at` (the public `add` only appends, which would land it back under the last table). It returns a notice naming the old location. A key in both places raises `RepoFormatError` naming both. The tool cannot use a nested `tab_configuration`, so `upgrade` fixes it once. Other commands do not look for it, and the old warning in `sync.py` (and `_find_nested_key`) were removed, so a `tab_configuration` nested by hand in a current-version repo is silently not applied.

**`upgrade`.** `run_upgrade(repo, noop)` starts at the minimum of the repo's version and every manifest's version and refuses when any is above `FORMAT_VERSION`. `MIGRATIONS` maps a starting version to a function that edits an `UpgradeState` (the `tomlkit` settings document, the manifest dicts, pending renames, and `pending_writes`, a `{path: new text}` map for any other repo file) and returns human-readable change lines; each step is printed. Unless `--noop`, each step writes in this order: renames, manifests (with `_repo_format` set to `v+1`), the term file, `pending_writes`, then `course_settings.toml` with `format_version = v+1`. Writing the settings last means a failure leaves the repo at the last completed version and a re-run resumes from there; a manifest already past a step is not touched again by it (the settings file only advances if its own version was at or below the step). After the migrations `run_upgrade` runs the placement fix, then appends one `upgraded_by` entry if the settings `format_version` changed during the run (so a manifest-only upgrade adds none), and prints "already current" when nothing changed. A missing `course_settings.toml` is created containing only the version keys. Edits use `tomlkit` (a runtime dependency, added for this), which round-trips comments and layout. Manifests are still written with `tomli_w`.

**Migration 0 -> 1** (`_migrate_0_to_1`): rename `.canvas-manifest.toml` to `.manifest-canvas.toml` when the target does not exist (warn if both exist), and stamp every manifest with version 1.

**Migration 1 -> 2** (`_migrate_1_to_2`): append an empty `[relative_due_dates.tables.default]` (with `items = []`) to the end of `course_settings.toml` by parsing a snippet with `tomlkit` and adding its `relative_due_dates` table to the document (a table header at the end cannot capture existing keys), and stamp every manifest with version 2. It does nothing to the settings when `relative_due_dates` already exists, or when the settings file is already at version 2 (`read_repo_version(repo) >= 2`: a manifest that lags a current settings file must not cause the section to be added, for example when the tab_configuration fix rewrites the file). A repo with no settings file gets one from migration 0 -> 1 before this step, so it gains the section too. The bump was chosen although the change is additive, so that repos match what `import` writes; it does not create a term file.

**Migration 2 -> 3** (`_migrate_2_to_3`): the term file no longer names a table, and the table `generate-due-dates` uses is `--table`, else `default`. Two edits, both only when the settings file's own version is below 3 (same guard as 1 -> 2), and a manifest stamp. (1) `UpgradeState` now also holds the in-repo term file (`course_settings/term_dates.toml`, a `tomlkit` document when it exists, plus a `term_changed` flag that `run_upgrade` writes with the manifests, so `--noop` writes neither); an uncommented `relative_table` key is deleted from it. It never creates the file and cannot reach term files outside the repo. (2) `_migrate_relative_tables` renames the table: a lone table not called `default`, or the one non-empty table when the only other is the empty `default` that 1 -> 2 added (that block is dropped first). Anything else (several real tables, or `default` plus two others) is left alone with a `NOTICE: ... --table NAME` line. The rename is done on the *text* by `_rename_table_headers` / `_drop_table_block`, rewriting only the `[relative_due_dates.tables.NAME...]` and `[[...]]` header lines, because that keeps comments and both item layouts (inline `items = [...]` and `[[...items]]` blocks) byte-identical, which moving a `tomlkit` table under a new key does not guarantee. Comment lines directly above the next header stay with that header when an empty `default` is dropped. Afterwards the result is parsed and compared with the expected data; if it does not match (dotted keys, inline `tables = {...}`, quoted oddities) the file is left unchanged and a "could not rename" notice says to use `--table NAME`. `state.settings_doc` is reassigned to the re-parsed document, which is safe because `run_upgrade` reads the attribute afresh.

**Migration 3 -> 4** (`_migrate_3_to_4`, logic in `snippet_migration.py`): links inside block snippets become relative to the snippet file. Only when the settings file's own version is below 4; always stamps the manifests. `find_includers()` maps each snippet file to the files outside `snippets/` that block-include it (a snippet including a snippet is not an includer here, because before format 4 nested refs were never expanded, so there is no old reading to preserve): every `.md` outside `snippets/` and hidden folders, `.canvasignore`d files included, frontmatter split off textually (no YAML parse, so a malformed block does not hide an includer), refs inside fences, `PASTE_SNIPPET_INTO_FRONTMATTER` refs and inline `$...$` refs ignored. `migrate_snippet_links()` runs `links.transform_links(text, snippet_dir, snippet_dir, {}, url_map=...)` over each snippet outside fences, so it sees exactly the links rebasing sees; the `url_map` callback decides each link; `$...$` inline ref paths and block refs to other snippets are decided the same way (`rewrite_inline_snippets` stays on), since they were written for the includers too. With W the set of includer targets that exist (the readings that worked on Canvas) and S the snippet target: W is one file different from S → rewrite to the path from the snippet folder to it (percent-encoding and fragment/query kept), even if other includers resolved the link to nothing, since those were already broken; W = {S} → unchanged; W empty and S exists → unchanged; otherwise (W has several files, or nothing exists) unchanged with a `NOTICE:` listing each includer's reading. The rule was loosened from "every includer agrees" after a trial on a real course, where a snippet included at two depths had one working and one broken reading and the stricter rule left the working pages broken. A snippet with no includers gets a notice for each link whose S does not exist. New text goes to `state.pending_writes`, so `--noop` writes nothing. Undecodable snippet files are skipped with a notice.

**Migration 4 -> 5** (`_migrate_4_to_5`): the checkbox question type `multiple_response_question` becomes `multiple_answers_question` (see "Type names" in the quiz section). Only when the settings file's own version is below 5; always stamps the manifests. Every `.md` outside hidden folders that contains the old name is examined: the YAML region is the leading frontmatter, split exactly as `convert.parse_frontmatter` splits it (`---\n` ... `\n---\n`), or, for a file under `snippets/` with no frontmatter, the whole file (a `PASTE_SNIPPET_INTO_FRONTMATTER` snippet is a bare YAML mapping). Within it `_QUESTION_TYPE_LINE` rewrites block-style `question_type:` lines, keeping indentation, quotes and a trailing comment; body text and commented-out lines are untouched. The rewritten region is then parsed with YAML, and if `question_type` is still the old value (a flow mapping, say) a `NOTICE:` asks for a manual edit. New text goes to `state.pending_writes`.

**Migration 5 -> 6** (`_migrate_5_to_6`, logic in `question_migration.py`): question-file sections become H1 and feedback subsections H2 (see "Question file sections" in the quiz section). Only when the settings file's own version is below 6; always stamps the manifests. `find_question_files()` takes every file a `quizzes/<f>/<f>.md` lists (`quiz.split_quiz_body` on the raw body, so links inside `#if` blocks count) plus every `quizzes/*/questions/*.md` and `question_banks/*/questions/*.md`, skipping hidden paths but not `.canvasignore`d ones; quiz main files and other content are never touched. `migrate_question_text()` splits off the frontmatter like `parse_frontmatter`, then walks `split_fenced_segments` (fenced segments verbatim) line by line with `splitlines(keepends=True)`, the same line breaks `_split_on_headings` sees. It tracks two states: `old_section`, the section the old parser was in (the last `##` line of any name), and `kept_section`, the section the new parser will be in (the last *known* `##`). A `##` line with a known section name loses one `#`; a `###` line with a feedback subsection name loses one `#` only while `old_section` is `feedback`, matching the old reading. Any other `##` line is kept and so becomes content of `kept_section`: silent when that is the question (or the implicit section), a `NOTICE:` when it is answers, feedback or sample solution, since that text was ignored before and would now be read there. An existing body H1 gets a `NOTICE:` (it would start an unknown section); the tool does not demote it. One summary line gives the number of files changed, so the output stays short on repos with hundreds of questions. Run read-only over the nine real repos (722 questions) before release, the only notice was the one body H1 (CS 142 `midterm-factor-redundant-code.md`, fixed by hand), and afterwards every question had text except one whose source is empty.

**Migration 6 -> 7** (`_migrate_6_to_7`): `group_category_id` may now name a group set/group category, and `course_settings.toml` gains a top-level `group_categories` list (`GROUP_CATEGORIES_KEY`). An older tool would drop a named `group_category_id` from a discussion (making a whole-class discussion) and send a name as an ID on an assignment, hence the bump. When the settings file's own version is below 7 and it has no top-level `group_categories`, the migration adds `group_categories = []` via `toml_write.insert_top_level_key()` (before the first `Table`/`AoT`, above the blank lines separating it from the top-level keys; the same helper `fix_tab_configuration` now uses, and `insert_key` moved to `toml_write` from here); an existing key is left alone with a notice. It always stamps the manifests. No content file changes: numeric IDs stay valid.

**Migration 7 -> 8** (`_migrate_7_to_8`): `snippets/inline/CANVAS_COURSE_REFERENCE.md` now expands to its first line plus the config's `course_id`, the rest of the file ignored (see "The course-reference snippet" under Snippets). Read by an older tool, a new-format file would expand to the URL without an ID followed by the comment, and an old file read by the new tool would get the ID twice, hence the bump. Only when the settings file's own version is below 8 and the file exists. The whole file stripped must be one line matching `_OLD_COURSE_REFERENCE_RE` (`https?://.../courses/<digits>` with an optional trailing `/`); it becomes `<prefix>\n` + `convert.COURSE_REFERENCE_COMMENT` via `pending_writes`. A first line already matching `_NEW_COURSE_REFERENCE_RE` (ends in `/courses/`) is left alone with a notice. Anything else raises `RepoFormatError` showing the content and saying what to change; because a migration runs before its step writes anything, the repo stays at version 7 (earlier steps of the same run are already written), and a re-run resumes. The removed ID is compared with `course_id` in `course_settings/canvas.toml` (`_canvas_toml_course_id`, which reads only that default file, never a `--config` one, and returns None on any read or parse problem) and a `NOTE:` is printed when they differ. Always stamps the manifests.

**Migration 8 -> 9** (`_migrate_8_to_9`): `[relative_due_dates]` gains the optional `dont_reschedule_dates_before` (`relative_dates.CUTOFF_KEY`), `default_unlock_time` and `default_lock_time`. An older tool rejects them as unknown keys, hence the bump. Only when the settings file's own version is below 9. Like 2 -> 3 it works on the text (`_with_new_settings`), so the rest of the file stays byte-identical, which inserting items into a `tomlkit` table does not guarantee. Directly after the `[relative_due_dates]` header line (`_RELATIVE_HEADER_RE`), above any help comments already there, it inserts `relative_dates.CUTOFF_HELP` (the same commented lines `import` writes) unless the header's body (up to the next header) already contains the cutoff's name as a key or a comment, then `DEFAULT_TIMES_HELP` and each key of `DEFAULT_TIMES` that the parsed section does not already set, then a blank line. Each skipped piece is reported. These are real values, so existing repos change behavior: the next `generate-due-dates` moves unlock (and some lock) times, visibly in its diff. When the section has no bare header, only `[relative_due_dates.…]` subtable headers (`_RELATIVE_SUBTABLE_RE`; this is what migration 1 -> 2 wrote), it inserts a `[relative_due_dates]` header plus the same lines before the first subtable header, which is valid TOML. A file with no section at all gets a `NOTICE:`. The result is parsed with `tomllib` and, with the added keys removed, compared with the original data; on any difference or parse error the file is left unchanged with a `NOTICE:`. Always stamps the manifests. Tests that run a full upgrade to check an earlier migration's output pass `target_version`, because this step prints a `NOTICE:` for their minimal settings files.

**Migration 9 -> 10** (`_migrate_9_to_10`): format 10 adds date placeholders (see "Date placeholders") and the top-level `replace_date_with_format` key. Older files need no rewriting; the bump is there so an older tool refuses a repo whose bodies it would upload with the span markup still in them. Only when the settings file's own version is below 10. Text-level, like 8 -> 9 (`_with_date_format`): the line `date_placeholders.FORMAT_COMMENT` plus `replace_date_with_format = "<DEFAULT_FORMAT>"` and a blank line go directly above the top-level `due_dates` key (stepping back over comment lines directly above it) when that key comes before the first table header (`_ANY_HEADER_RE`), else before the first header, else at the end. A file that already sets the key is left alone with a message. The result is parsed and, with the key removed, compared with the original; on a difference the file is left unchanged with a `NOTICE:`. Always stamps the manifests. Tests of 8 -> 9 now pass `target_version=9`.

**Migration 10 -> 11** (`_migrate_10_to_11`): format 11 adds `virtual = true` on relative-table items (see "Virtual items" under `generate-due-dates`). Nothing is rewritten; it only returns the manifests' "Record format version 11" lines, and `run_upgrade` writes the settings file's version as for every step. The bump exists because an older tool's `_check_keys` rejects `virtual` as an unknown item key. Tests of 9 -> 10 now pass `target_version=10`.

**Migration 11 -> 12** (`_migrate_11_to_12`): format 12 adds `virtual = true` on `due_dates` entries (see "Virtual due_dates entries" under "Date placeholders"), and `generate-due-dates` writes virtual items as such entries. Nothing is rewritten; like 10 -> 11 it only returns the manifests' "Record format version 12" lines. The bump exists because an older tool would treat a virtual entry as an ordinary one (an every-run "did not match any content file" warning, and a `type=` placeholder could resolve to it). Tests of 10 -> 11 now pass `target_version=11`.

**Migration 12 -> 13** (`_migrate_12_to_13`): format 13 adds `clamp_lock_at_to_last_day_of_term` (`relative_dates.CLAMP_KEY`) to `[relative_due_dates]` and its tables; an older tool's `_check_keys` rejects it, hence the bump. Only when the settings file's own version is below 13. It inserts `relative_dates.CLAMP_HELP` (the commented-out line `import` writes, with its comment) plus a blank line directly after the `[relative_due_dates]` header, using the helpers 8 -> 9 now shares with it: `_relative_section_body()` (the header's body, `""` for a subtables-only section, `None` when there is no section) and `_insert_in_relative_section()` (after the header, or a new header before the first subtable). It adds nothing when the body already mentions the key, prints a `NOTICE:` when there is no section, and compares the re-parsed TOML with the original (nothing is added to the data, so they must be equal) before keeping the edit. Always stamps the manifests. Tests of 11 -> 12 now pass `target_version=12`.

**Migration 13 -> 14** (`_migrate_13_to_14`): format 14 expands date placeholders in module files (see "Date placeholders"). Nothing is rewritten; the bump exists because an older tool would upload module item titles with the span markup in them. Because a module synced by an older tool has no `dates_used`, nothing would make it stale after upgrading, so for every manifest entry with `canvas_type = "module"`, a `last_synced` and a `modules/` key whose file or any snippet it includes (`find_referenced_snippets`) contains the text `replace_date_with` (`_uses_date_placeholders`, a plain search, so a mention inside code also counts), the migration deletes `last_synced` and prints `Mark <key> for re-sync`. The next `update` re-syncs those modules. This removes no overwrite protection: the Canvas modules API returns no `updated_at`, so `_canvas_is_newer` never blocked a module anyway. Always stamps the manifests. Tests of 12 -> 13 now pass `target_version=13`.

**Migration 14 -> 15** (`_migrate_14_to_15`): format 15 adds `last_generated_hash` (`relative_dates.HASH_KEY`) to `[relative_due_dates]` (see "Fingerprint" under `generate-due-dates`); an older tool's `_check_keys` rejects it, hence the bump. Nothing is rewritten, and deliberately no fingerprint is written: only a clean `generate-due-dates` run can vouch that `due_dates` matches the section, so an upgraded repo whose tables have items gets the "no fingerprint" warning until it runs. When `relative_dates.section_has_items` is true for the settings document, it adds a `NOTICE:` saying so. Always stamps the manifests.

**Migration 15 -> 16** (`_migrate_15_to_16`): format 16 adds discussion checkpoints: the `checkpoints` frontmatter block, `reply_to_topic_due_at`/`reply_to_others_due_at` in `due_dates`, and `reply_to_topic_offsets` on relative items (see "Discussion checkpoints"). Older files need no rewriting; the bump is because an older tool would upload a checkpointed discussion as a plain graded discussion with no due date (and an older `generate-due-dates` rejects `reply_to_topic_offsets` as unknown). Only stamps the manifests.

**Migration 16 -> 17** (`_migrate_16_to_17`): format 17 adds scheduled announcements (see "Scheduled announcements"). Adds the commented-out `default_post_time` block (`relative_dates.POST_TIME_HELP`) under the `[relative_due_dates]` header through `_add_commented_setting`, which 12 -> 13 also uses, and stamps the manifests. The bump is because an older tool rejects the new type and key.

**Adding a migration.** Increase `FORMAT_VERSION`, add the function to `MIGRATIONS` keyed by the previous version, and test it (see `tests/test_repo_format.py`). CLAUDE.md states when a bump is required.

## `generate-due-dates` Subcommand and relative due dates

**Scheduled announcements** (format 17). A relative item with `type = "announcement"` yields a `due_dates` entry `{name, type = "announcement", delayed_post_at, lock_at}`.

- *Matching.* `relative_dates.types_match(a, b)` is the one rule: a missing type matches any graded type, never `announcement`. `find_due_date_override`, `_find_entry`, `title_warnings`, coverage warnings and duplicate-item detection use it. `date_placeholders.find_entry` and `cp` skip announcement entries outright. Announcement names are their own namespace, so they never clash with virtual entries (`check_virtual_due_dates`, `_kind_clashes`, `_virtual_collisions`).
- *Calculation.* `_Calculator` memoizes by `RelativeItem.key` (name, is-announcement); `by_name` (what `relative_to` names) prefers the item that is not an announcement. The posting date is carried in `ComputedDates.due_at` with `unlock_at` empty. The starting time of day is `default_post_time` when set. `lock_at` uses only the item's own rule, is never clamped, and must not precede the posting date. Only a date after `last_day` is out of term.
- *Content iteration.* `sync.iter_announcements` is separate from `iter_gradeable_content`, which quizzes, rubrics and checkpoints depend on.
- *First-post guards.* `_announcement_blocked` runs in `_sync_content_file` after the `published: false` skip and before link rewriting, so a skipped file creates no stubs and has no manifest entry (links to it are deferred as usual). It validates the entry, then, only when the topic is not on Canvas (no manifest id, or `get_announcement_state` returns None for a deleted one), refuses a passed `delayed_post_at` (printed, not an error) or a missing entry for a name in `SyncContext.announcement_items` (an error; every relative table counts). A `delayed_post_at` only in frontmatter is not guarded. Targeted and `--force-uploads` runs go through the same function.
- *Existing topics.* `_upload_announcement` and `_apply_announcement_dates_only` (called at the end of `_apply_due_dates_only`) both drop `delayed_post_at` for a posted topic (`_is_posted`, `_hold_posted_date`) and say when a scheduled one is about to receive a passed date. The notice about a posted one is printed once per changed entry, judged against the cached `resolved_dates`. `NONE` for `lock_at` sends `""`, which clears it (measured 2026-12-08).
- *API.* `capi.update_dates(..., "announcement", ...)` sends top-level topic fields. `_strip_discussion_dates` removes only the nested `assignment` dates, so a rejected create is never retried without `delayed_post_at`.

Computes absolute `unlock_at` / `due_at` / `lock_at` from offsets and writes them into the `due_dates` table of `course_settings.toml`. It never contacts Canvas and never applies `only_if`; `update` sends the dates as it does for hand-written entries (see "due_dates resolved-value caching"). Modules: `relative_dates.py` (loading and arithmetic, no I/O beyond reading two files), `generate_due_dates.py` (plan, render, apply), `cli.generate_due_dates_cmd`.

```text
markdown-to-canvas generate-due-dates [COURSE_DIR] [--term TERM_FILE] [--table NAME] [--noop] [--yes] [--verbose]
```

**Choosing the term file.** `--term` goes through `course_registry.resolve_term` (a path, else a term name) and is used as given, with no date check. Without it, `course_registry.current_term()` supplies the registry's `current_term` file and `check_term_not_over` loads it and stops (`RelativeDueDatesError`) when `current_date(term.time_zone) > term.last_day`. Only the end of the term is checked: generating before `first_day` is the normal case. `current_date` is a module-level function so tests can fix the date. The CLI prints `Term file: <path>  (current_term in the course registry)` after the `Course dir:` line in that case. The term used to be a required first positional; it became an option because two optional positionals (`[COURSE_DIR] [TERM_FILE]`) would make `generate-due-dates 2026Fall` bind the term name to COURSE_DIR. The command no longer has `no_args_is_help`, since running it with no arguments inside a course is valid.

**Settings** live in one top-level `[relative_due_dates]` section (a new top-level key is safe at the end of the file because it is a table). `load_tables(settings)` turns it into `RelativeTable`s: the section's `days_of_week`, `class_on_noninstructional_days`, `unlock_relative_default` and `lock_relative_default` are the shared values, and each `[relative_due_dates.tables.<name>]` table may override any of them, so its `TableSettings` are already resolved. Tables sit under `tables` so a table name can never collide with a setting name. `dont_reschedule_dates_before` is in `_SECTION_KEYS` but not `_SETTING_KEYS` (from which `_TABLE_KEYS` is built), so setting it on a table is an unknown-key error; it describes the term, not a schedule. Unknown keys at any level are errors (a typo such as `lock_ofset` would otherwise silently do nothing). Offsets are parsed when loaded, so a bad one is reported before any date is computed. `days_of_week` is stored as a set in week order (the class-day search steps to the next entry of the list). `select_table(tables, cli_name)` picks the table: `--table`, else the one named `default` (`DEFAULT_TABLE`); with no `default` and no `--table` it lists the names and stops, even when there is exactly one other table (migration 2 -> 3 renames the common lone-table case). `sync._NON_METADATA_SETTINGS_KEYS` contains `relative_due_dates`, so editing the section never triggers a course-settings upload. `toml_write.INLINE_TABLE_ARRAY_KEYS` contains `items`, so `import` writes a table's items as inline rows, never as `[[...items]]` blocks.

**Term file** (`load_term`): TOML with `first_day`, `last_day`, `time_zone` (an IANA name, resolved with `zoneinfo`; `tzdata` is a dependency so Windows and slim containers, which have no OS time zone database, work too), `default_due_time`, and `noninstructional_days`; a `relative_table` key is rejected with a message that points at `--table` (it was removed in format version 3). The CLI turns `--term` into a path with `course_registry.resolve_term` (a path, else a term name), or takes the registry's `current_term`, before `load_term`. Dates and times may be TOML values or strings. `import` writes a fully commented example, `course_settings/term_dates.toml`, only when it does not exist. `course_settings/` is never scanned by `find-local-orphans` and no sync code enumerates it, so the file is not reported or uploaded (tested).

**Arithmetic** (`_Calculator`) is a port of MikesGradingTool's `calculateDueDate` and `apply_offsets_to_due_date` (`Canvas/CanvasHelper.py`), on *naive local* `datetime`s; the zone's UTC offset is attached only when a value is formatted (`isoformat(timespec="seconds")`). The grading tool adds `timedelta` to `pytz`-localized values, which keep the offset of their start date, so an item whose own offsets cross a daylight-saving change ends up an hour early counting forward and an hour late counting backward (23:59 on Oct 31 became 00:59 on Nov 1). Local arithmetic avoids that. Other differences: results are memoized per item (`_due`) and cycles are found with an in-progress list; an item's offsets are never modified (the grading tool inserts `-1 CALENDAR_DAY, +1 CLASS_DAY` into the list for `FIRST_CLASS_OF_QUARTER`, which is safe there only because of its cache; here the two offsets are prepended to a new tuple); `-N CLASS_DAY` looks for the previous class day (the original looks for index+1 in both directions, correct only for one or two class days); an `ASSIGNMENT` anchor to an item with no due date is an error for the whole run (the original reports that one item and continues); an `ASSIGNMENT` anchor counts from the anchor's *date* and restarts at `default_due_time`, as the original does. An `ABSOLUTE_DATE` anchor (`relative_to = { type = "ABSOLUTE_DATE", date = "2026-09-28" }`, not in the original) is stored as `RelativeItem.anchor_date`, parsed by `_parse_date` (a TOML date or an ISO string), and starts from that day at `default_due_time` like the term anchors; like every computed due date it is checked against the term's range. `_Calculator.compute` collects every item whose `due_at` is before `first_day` or after `last_day` and, after the loop, raises one `RelativeDueDatesError` listing them all, so `plan_generation` fails before any plan is shown and nothing is written, whatever `--yes`/`--noop` say. Lock and unlock dates are not checked. Each line comes from `_outside_term`; `_absolute_root` follows the `ASSIGNMENT` anchor chain (with a seen-set, though cycles are already rejected by `due()`) to the `ABSOLUTE_DATE` item the date counts from, and the line names that date and, for a dependent, that item. This was a warning until 2026-10: the intended use is a one-term `ABSOLUTE_DATE` override whose usual line is kept in a comment, and an error is what makes the user notice it next term (the warning was printed once, among the title warnings, and scrolled away before the prompt). The class-day search, kept from the original, tracks the index of the next class day, skips a non-instructional day by advancing that index, and starts from the first class day it meets when the start is between class days. It stops with an error after 3,660 steps.

**Lock and unlock** offsets are applied to the item's own due date. Resolution order: the item's `unlock_offset` / `lock_offset`, the table's default, the shared default, then `KEEP`. `NONE` is only valid alone and yields `"NONE"` with no due date needed; any other rule with no due date yields `KEEP` and a warning. The result keeps the due date's time of day (offsets other than `ABS_TIME` do not touch it) unless `default_unlock_time` / `default_lock_time` applies: `TableSettings` holds them as `time | None`, loaded with `_parse_time` and layered like the other shared settings, and `_lock_field` replaces the result's time of day with the setting after `_apply` unless `RelativeItem.due_time_is_explicit` (its own `offsets` contain an `ABS_TIME`) or the rule has an `ABS_TIME` (`_has_abs_time`). Replacing after the offsets is the same as before them, since no offset depends on the time. Combining with a naive local datetime and formatting at the end gives the UTC offset of the result's date.

**Clamping lock dates to the term's end.** `clamp_lock_at_to_last_day_of_term` is in `_SETTING_KEYS` (section and table level), layered by `_load_settings` into `TableSettings.clamp_lock_at_to_last_day_of_term` (bool, else `RelativeDueDatesError`). `compute()` gets an ordinary item's `lock_at` from `_clamped_lock_at(item, due)`, which calls `_lock_field` and then, when the setting is on, compares the result with `last_day` at `TERM_END_TIME` (23:59, naive local): a later date, or `NONE`, becomes that time (formatted with `_format`, so it carries the offset in force on `last_day`), and `ComputedDates.lock_clamped` records why (`CLAMPED_LATER` / `CLAMPED_NONE`). `KEEP` is returned untouched, since `generate-due-dates` does not write that field. Clamping last means the comparison sees the value after `default_lock_time` and `ABS_TIME`. Due dates are already limited to `last_day` by the out-of-term check, so a clamped lock is never before its due date. Virtual items never reach it. `plan_generation` copies the cause onto `EntryChange.lock_clamped`; `GenerationPlan.clamped` is the entries with a cause, minus skipped entries (nothing written) and entries whose `lock_at` is in `kept` (the cutoff won, so the clamped value is not what is written). Unchanged entries count, so the line explains the value on every run. `render_plan` adds `_clamp_lines()` after the kept-resources line: `N lock date(s) set to the term's last day (<format_cutoff(plan.term_end)>): A was/were later, B was/were NONE`, a zero part left out, and with `verbose` one `\tlabel: later` / `\tlabel: was NONE` row each. `plan.term_end` is set in `plan_generation` from the term. `update`, `mv`, `publish` and `cp` do not read the key: `update` sends `due_dates` as written and excludes the whole section from settings sync, and `cp._relative_names` reads only item names.

**Plan and apply.** `plan_generation(repo, term_path, table_name)` calls `check_repo_format`, reads `course_settings.toml` once (text and parsed), computes the dates, and compares each item with the entry `_find_entry` matches (same `name`; types must agree when both give one). Values are compared as strings, case-insensitively for sentinels, and as instants when both parse as aware datetimes, so `23:59-07:00` and `06:59Z` the next day are unchanged. The result is a `GenerationPlan` (per-entry `EntryChange` of kind added / changed / unchanged / skipped, warnings, notices, the source text, the cutoff and errors; see "Rescheduling cutoff"). `render_plan` gives lines flagged as real changes; the CLI prints those with `click.secho(fg="yellow")`, which click strips when the output is not a terminal. `apply_plan` refuses if the file no longer equals the source text (entry indices come from that text), then edits a `tomlkit` document in place: changed entries have their keys assigned, and added entries are appended to the existing array (inline array or `[[due_dates]]` blocks). When there is no `due_dates` key, the array is inserted before the first table header through `repo_format._insert_key`, since appending would put it inside the last table. Confirmation follows `fix-manifest --clean`: no terminal and no `--yes` is an error when there is something to write; nothing to write never prompts; `--noop` stops after printing.

**Fingerprint (`last_generated_hash`).** `update` and `publish` read only `due_dates`, so an edit to `[relative_due_dates]` without a `generate-due-dates` run would go unnoticed. `relative_dates.fingerprint(section)` is `hashing.canonical_hash` (canonical JSON with sorted keys, `default=str` for TOML dates and times, SHA-256, first 16 hex digits; the same helper `sync` uses for course-settings sections) of the parsed section minus `HASH_KEY`. It is computed from parsed values, so comments and layout do not count; every table counts (not only the one used), and so does `dont_reschedule_dates_before`. `due_dates` and the term file are outside it, so term-file edits and hand edits to `due_dates` are not detected. `HASH_KEY` is in `_SECTION_KEYS` only (a table setting it is an unknown key). `plan_generation` stores `GenerationPlan.fingerprint` (from the text the plan was made from) and `recorded_hash`; `plan.clean` is "no `errors` and no `placeholder_errors`", and `plan.hash_current` compares the two. Recording: `apply_plan` writes the fingerprint in the same write as the dates only when `plan.clean`, because the CLI writes the dates first and then exits 1 on those errors, and in that case `due_dates` is not in line with the section. When there is nothing to change, `cli._write_generated_dates` calls `record_fingerprint(plan)` (no prompt, no terminal or `--yes` needed, one "Recorded last_generated_hash ..." line) if the plan is clean and the hash is not current and not `--noop`; without this, the first run after upgrading, or a table edit that changes no date, would leave a warning nothing could clear. Both go through `_with_hash(text, value)`: an existing key is replaced in place with `tomlkit`; a new one (with `# HASH_COMMENT` above it) is inserted on the text by `repo_format._insert_in_relative_section`, directly after the `[relative_due_dates]` header, or under a new header before the first subtable for a subtables-only section, because a key appended by `tomlkit` could land in the last subtable. The result is re-parsed and must equal the old parse plus the key, else `RelativeDueDatesError` and nothing is written. Checking: `relative_dates.stale_warning(settings)` returns `NO_HASH_WARNING` (no key), `STALE_WARNING` (mismatch) or `None`, and `None` whenever `section_has_items` is false (no table has an item; `import` and migration 1 -> 2 give every repo an empty default table, which must stay quiet). It never raises on a malformed section. `sync.relative_due_dates_warning(repo)` reads `course_settings.toml` (absent or unparsable: `None`) and `sync.print_relative_due_dates_warning(repo)` prints it in yellow with `click.secho`. Call sites, each printing it once: `run_sync` and `run_targeted_sync` right after `load_course_flags` (so directly under the course header and any `Flags:` lines, before the run's own output, in full, `--noop`, `--check-as-new-course` and targeted runs; independent of whether `due_dates` is empty); `cli.update` after every final status line, before the `sys.exit(1)` of the `--noop` and `--check-as-new-course` error branches; `publish.run_publish` after `check_virtual_due_dates` and after "Built static site". A run that stops before `load_course_flags` (an invalid `pinned_resources` or `group_categories` entry in `run_sync`; the moved-files or orphan checks in `run_targeted_sync`) skips the first print but not the CLI's. The warning never changes the exit status. `sync._NON_METADATA_SETTINGS_KEYS` already excludes the section, so writing the key never makes course settings look stale. `cp` edits to the section change the fingerprint and correctly trigger the warning.

**Rescheduling cutoff.** `relative_dates.load_cutoff(settings, term, term_path)` reads `dont_reschedule_dates_before` and returns an aware `datetime` in the term's zone, or `None` for an absent key or `""`. Only `"YYYY-MM-DD"` (23:59:59 that day) and `"YYYY-MM-DD HH:MM"` match `_CUTOFF_RE`; a TOML date or datetime literal, an offset, a `T`, or seconds are errors, so a value never depends on how TOML or `fromisoformat` would read it. A cutoff outside 00:00 on `first_day` .. 23:59:59 on `last_day` raises `RelativeDueDatesError`. `plan_generation` calls it right after `load_term` and before `calculate`, so that error stops the run before any computation. The check exists because the comparison is against the *current* `due_dates` values: at the start of a new term those are all last term's dates, so a stale cutoff would freeze most or all of them. In `plan_generation`, after `differing` is computed for an existing entry, each differing field whose current value parses as a datetime (`_as_datetime`; naive values get the term's zone, sentinels return `None`) at or before the cutoff (`<=`) moves into `EntryChange.kept` (field -> (current, computed)). Only differing fields can be kept, so `GenerationPlan.not_rescheduled` (entries with a non-empty `kept`) counts items the cutoff actually held back. Added entries are never kept from. An entry with both kept and still-differing fields is checked by `_inconsistency`: over the resulting values (kept current, changed computed, others current = computed), any of `unlock_at > due_at`, `due_at > lock_at`, `unlock_at > lock_at` among values that are dates makes it kind `skipped` with `fields` cleared, and adds a message to `GenerationPlan.errors` naming the cutoff as the setting writes it (`relative_dates.cutoff_as_written`: `2026-10-01`, or `2026-10-01 08:30` when a time was given). Entries with no kept field are not checked: a computed entry out of order is not this feature's concern. `has_changes` counts only added and changed entries. `render_plan(plan, verbose)` puts the cutoff line first (`relative_dates.format_cutoff`, e.g. `Thu Oct 1, 2026 11:59 PM PDT`), leaves out skipped entries, and adds the "N resources were not rescheduled because of dont_reschedule_dates_before date of …" line before the unchanged count, followed with `verbose` by one tab-indented `name (type): fields` row each. The CLI prints `plan.errors` in red after the plan lines, so they appear before the prompt. `_write_generated_dates` then does the usual nothing / noop / confirm / apply, and afterwards a non-empty `plan.errors` ends the command with `die()` (exit 1) whatever happened in between. `apply_plan` needed no change, since it writes only `changed` entries' `fields`. `update` does not read the key (`sync._NON_METADATA_SETTINGS_KEYS` already excludes the whole section). An entry whose fields were all kept has unchanged resolved dates, so `_apply_due_dates_only` skips it. A partly kept entry is re-sent whole by `_resolve_date_overrides`, kept values included.

**Date placeholders.** `plan_generation` also fills `GenerationPlan.placeholder_errors` (`_placeholder_errors`): `_after_plan` applies the changed fields and appends the added rows (`_new_row`) to a copy of `due_dates`, and `date_placeholders.check_repo` checks every placeholder in the repo against it (`only_if` not applied, as everywhere in this command). They are kept apart from `plan.errors` because the CLI's exit message for those ("entries were left unchanged") would be wrong for them. The CLI prints both lists in red before the prompt, writes as usual, then exits non-zero with a message per kind. A bad `replace_date_with_format` value becomes one placeholder error instead of stopping the plan.

**Checkpointed discussions.** `reply_to_topic_offsets` (`relative_dates.REPLY_TO_TOPIC_OFFSETS`, in `_ITEM_KEYS` and `_NOT_FOR_VIRTUAL`) is loaded into `RelativeItem.reply_to_topic_offsets`; `_load_item` rejects it with a `type` other than `discussion`, with a `NO_DUE_DATE` anchor, empty, or containing `NONE`. `compute()` applies it with `_apply` to the item's due date (the overall, reply-to-others date), so an `ABS_TIME` sets the time; a result after the due date raises, and one outside the term joins the out-of-term list. `ComputedDates.reply_to_topic_due_at` carries it; `due_at` stays the overall date, which is what `ASSIGNMENT` anchors and lock/unlock rules use. `plan_generation` then uses the values `unlock_at`, `reply_to_topic_due_at`, `reply_to_others_due_at`, `lock_at`, and puts the other kind's keys of an existing entry (`due_at`, or the two checkpoint keys when the item lost the key) in `EntryChange.removed`, which makes the entry `changed`, shows as `key: old -> (removed)`, is honoured by `_after_plan` and `_inconsistency` (`source()` returns None for a removed key), and is applied by `apply_plan`. When keys come or go in an inline-table `due_dates`, `apply_plan` rebuilds the row with `_rebuilt_row` (old key order, new keys where the first removed key was, else before `lock_at`) instead of editing it in place, because tomlkit's in-place deletes and inserts leave stray spacing. `_DATE_ORDER` includes the checkpoint pairs, the cutoff applies per key like any field, and `_new_row` writes `CHECKPOINT_DATE_KEYS` in order.

**Virtual items.** An item with `virtual = true` (`RelativeItem.virtual`) names a date for other items to anchor to with `ASSIGNMENT`; it is not content. `_load_item` requires a bool and, for a virtual item, rejects `type`, `unlock_offset`, `lock_offset` (`_NOT_FOR_VIRTUAL`) and a `NO_DUE_DATE` anchor, so a virtual item always has a date. A name shared with any other item of the table is already the duplicate-name error in `load_tables` (a virtual item has no `type`, and no `type` on either side collides). `_Calculator.compute` resolves it through `due()` and the out-of-term check like any item (the error line says "virtual item ... falls on"), then appends a `ComputedDates` row with `virtual=True`, `due_at` from `_format` and empty `unlock_at`/`lock_at`; it never calls `_lock_field`, so a section `lock_relative_default` neither applies nor warns. (Format 11 kept virtual items out of `dates` in a separate `Calculation.virtual_dates` list so nothing downstream could write them; format 12 writes them, so a flag on the row is simpler than a second list every consumer must merge.) `plan_generation` first runs `sync.check_virtual_due_dates` on the existing `due_dates` (its `ValueError` re-raised as `RelativeDueDatesError`, so the command prints it and writes nothing), calculates, calls `_virtual_collisions` (a virtual item's name equal to any content title from `_content_titles`, `(title, type, repo-relative path)`, `ignore` titles included, raises listing each file) and `_kind_clashes` (a virtual item named like an ordinary entry, or an ordinary item named like a virtual entry, raises listing each; this is what a repo that used the pre-feature workaround of an ordinary pseudo-item hits). Matching then keeps the kinds apart: `_matches_entry`/`_find_entry` take `virtual`, and a virtual row matches only entries with `virtual is True`, an ordinary row only the others. A virtual row's `values` hold only `due_at`, so the comparison, the cutoff (`dont_reschedule_dates_before` applies to it like any field) and `apply_plan` touch only that key, and `_inconsistency` has nothing to compare. `EntryChange.virtual` makes `label` read `Name (virtual)`; `render_plan` lists an added entry's `sorted(change.values)`, so a new virtual entry shows only `due_at`. `_new_row` writes `name`, `virtual = true`, `due_at`, in that order, through the same inline-array or array-of-tables paths as ordinary rows. Because the rows go through `_after_plan`, the placeholder check sees the virtual entries the run will write. `title_warnings` works only on ordinary items for the two warnings and ignores virtual entries in `in_due_dates`; for the leftover notice, `produced(entry)` counts a virtual entry as produced only when the table has a virtual item of that name, so a virtual entry whose item was removed, or a hand-written one, is listed (never removed; the user decided against automatic removal). `cp._relative_names` skips raw items with `virtual is True`, so `cp` does not report them as dates left in the source's settings.

**Warnings** (`title_warnings`) compare the table, `due_dates` and the content titles (`sync.iter_gradeable_content`, frontmatter `title`, else the file stem, the same source as `_check_due_dates_coverage`), report each title once, and name the table(s) responsible. `ignore` titles are skipped in the "no item" warning and the leftover notice. Course flags and `published_if` are not evaluated, since the relative table has no flags; `ignore` covers items that do not exist in a term.

**Not covered.** One `due_dates` array is shared by all Canvas sections of a repo, so a run produces one set of dates. `scripts/harvest_relative_due_dates.py` prints a course of the grading tool's config as a relative table (items keyed by Canvas name; `ASSIGNMENT` anchors rewritten from the grading tool's keys to Canvas names), or with `--term` the term file built from the config's top-level `due_date_info` and `app-wide_config`. `scripts/record_grading_tool_dates.py` extracts the grading tool's date functions with `ast` and records their results in `tests/fixtures/grading_tool_relative_dates.json`; `tests/test_relative_dates_vs_grading_tool.py` compares against it (only the daylight-saving hour may differ).

## `publish` Subcommand

Generates a public [MkDocs](https://www.mkdocs.org/) + [Material](https://squidfunk.github.io/mkdocs-material/)
static website from the local course repo and optionally deploys it to GitHub
Pages. The site mirrors Canvas's left-sidebar navigation model so it feels
familiar, without exposing any student data. This is a read-only export — it
never touches Canvas, the API, or the manifest.

```text
markdown-to-canvas publish [COURSE_DIR] [--output-dir site] [--deploy] [--emit-workflow]
```

- `COURSE_DIR`: the course content directory (a path or a registry key). If omitted, resolved by
  walking up from the current directory — see
  [Course-directory resolution](#course-directory-resolution)
- `--output-dir`: where `mkdocs build` writes the static HTML (default: `site/`)
- `--deploy`: run `mkdocs gh-deploy` (push to the repo's `gh-pages` branch) instead of a local build
- `--emit-workflow`: also write a starter `.github/workflows/publish.yml` into the course repo

**Implementation:** `src/markdown_to_canvas/publish.py`

**Optional dependency:** MkDocs and Material are an opt-in extra so the rest of
the tool installs without them. Install with `uv tool install markdown-to-canvas[publish]`
(or `pip install mkdocs mkdocs-material`). If `mkdocs` is not on `PATH`, the
subcommand exits via `die()` with an install hint. Pandoc is **not** needed for
the publish flow — page/assignment/discussion bodies are staged as Markdown and
MkDocs renders them.

### What it does

1. Determine the site name from `course_settings/course_settings.toml` (`title` / `name` /
   `course_code`), falling back to the course directory name.
2. Build the `nav:` tree from `modules/` (alphabetical, matching the sync
   order). Each module becomes a top-level nav section; the module's own `.md`
   becomes a clickable overview/index page (Material `navigation.indexes`).
   SubHeaders (`## Heading` lines) become nested nav groups; `ExternalUrl`
   items become absolute-URL nav links.
3. Stage a temporary MkDocs tree (`mkdocs.yml` + `docs/` + `overrides/`) and run
   `mkdocs build --site-dir <output-dir>` (or `mkdocs gh-deploy --force` with
   `--deploy`), with the working directory set to `COURSE_DIR` so `gh-deploy`
   finds the course repo's git remote.

### Content selection

**Only content referenced by a module is published** — orphaned pages,
assignments, discussions, and quizzes are excluded. `collect_reachable()` walks
Markdown links from the nav items; for a non-module file it applies the course
flags, then expands block snippets with `preprocess_snippets` (stdout
suppressed; staging reports the errors) before extracting links, so a file
linked only from inside an included snippet is staged. Per-content handling:

| Content | Published as |
| --- | --- |
| Pages / assignments / discussions | Markdown body, frontmatter stripped, snippet includes expanded inline (their links rebased onto the file, like `update`), an H1 prepended if the body has none. Cross-links and asset links are left as-is (the staged `docs/` mirrors the repo layout, so relative links resolve). A snippet error (for example a snippet link that escapes the repo) lands in the staging `errors`, which stops `run_publish` before `mkdocs` runs. After snippet expansion (and before the quiz-link rewrite, whose placeholder is not a repo file) `stage_content_markdown()` converts the body with Pandoc and runs `link_rewrite.check_local_links()` on it, so a link or image pointing at a missing file or outside the repo is a staging error under exactly the rules `update` applies. Pandoc rather than a Markdown regex is used so code spans and fences are not mistaken for links. Duplicate messages are dropped, because the front page is staged twice (as `index.md` and as reachable content). Date placeholders are expanded right after snippet expansion with a context `stage()` builds once (flag-filtered `due_dates`, `load_date_format`); errors land in the staging `errors`, so one unresolved placeholder stops the whole publish. `render_quiz_study_guide` is not wired: `stage()` never calls it (quizzes are excluded from the site). |
| Quizzes | A single readable study-guide page (`docs/quizzes/<slug>.md`) with the description and each question's prompt and answer choices; correct choices are marked `**(correct)**`. The `quizzes/<slug>/<slug>.md` folder structure is flattened, and links pointing at it are rewritten. |
| Assets | `assets/` is copied wholesale into `docs/assets/` so every referenced image/file resolves. |

### Canvas-like styling

`docs/stylesheets/extra.css` sets Material's CSS variables to Canvas's charcoal
sidebar (`#2D3B45`) and orange accent (`#E66000`), plus an active-item left
border. `overrides/main.html` extends Material's `base.html` and prepends the
course name to the navigation drawer via the `site_nav` block (a no-op on theme
versions lacking that block, so it never breaks the build).

### Publish console output

```text
Staging site in: /tmp/g2c-publish-xxxx
  Staging module: modules/week-1.md
  Staging content: assignments/week1.md
  Staging content: pages/syllabus.md
Site: Intro to CS  (1 module(s), 3 content file(s))
Running: mkdocs build --site-dir /abs/site -f /tmp/g2c-publish-xxxx/mkdocs.yml
Built static site: /abs/site
```

## `mv` Subcommand

Moves or renames a file or directory within the course repo, updating all
internal references so nothing breaks on the next sync.

```text
markdown-to-canvas mv [--noop/-n] [--verbose/-v] [--after] SRC DEST
```

`resolve_dest()` runs first, before validation and before any path map is
built: when DEST is an existing directory, it is expanded to `DEST/SRC.name`
so the command matches normal `mv` (`gg mv pages/week-1.md pages/summer/`
lands at `pages/summer/week-1.md` instead of erroring with "Destination
already exists"). Case-only renames are exempt — on a case-insensitive
filesystem `dest.is_dir()` is true of the source itself, so expanding would
nest a directory inside its own rename. Everything downstream (`validate_move`,
`build_path_map`, link rewriting) sees the fully expanded destination, so a
real collision (`DEST/SRC.name` already exists) still fails the normal
"Destination already exists" check.

A trailing separator on DEST (`pages/summer/`) means "DEST must be an existing
directory", also matching normal `mv`: `resolve_dest(..., must_be_dir=True)`
rejects a missing or non-directory destination instead of silently renaming SRC
to it. Since `Path()` discards the separator, the CLI declares DEST as
`click.Path(path_type=str)` and `run_mv` accepts `Path | str`, calling
`has_trailing_slash()` on the raw value *before* converting to `Path`. Callers
passing a `Path` (all internal callers and most tests) can never trip the
check, which is correct — only typed input carries the intent.

**What it updates:**

1. **Physical move** — uses `git mv` when inside a git repo and the source has
   git-tracked content (falls back to a plain filesystem move otherwise, e.g.
   for files/directories that haven't been `git add`ed yet). Handles
   case-only renames (e.g. `Unit-01` → `unit-01`) via a temporary
   intermediate name.
2. **Every manifest in the repo root** — `find_manifests()` globs
   `.manifest-*.toml` (plus a legacy `.canvas-manifest.toml` if present) and
   `compute_all_manifest_updates()` rewrites each one that changes: top-level
   keys for moved files, and `canvas_item_ids` sub-tables inside module
   entries. `mv` has no `--config` and a rename is a repo-wide fact, so all of
   the repo's courses are updated in one go; the summary line names the files
   when more than one changed. The reserved stored-course entry
   (`_canvas_course`) is carried over unchanged. `mv` never contacts Canvas, so
   it does not run the stored-course check.
3. **All `.md` files in the repo** — rewrites relative Markdown links
   (`[text](path)`, `![alt](path)`), raw HTML `<img src>`/`<a href>`, and
   inline snippet references (`$path.md$`) that point to moved files. Also
   adjusts outbound links inside a moved file when its directory depth
   changes. Each file's links are resolved from that file's own folder, which
   for a snippet is the snippet-relative reading `update` uses (format 4), so
   moving a file that includes a snippet never touches the snippet. The
   rewriting is `links.transform_links`, shared with snippet expansion (see
   [Snippets](#snippets-snippets-directory)). It skips any URL with a scheme
   (`^[A-Za-z][A-Za-z0-9+.-]*:`), `#`-only and `/`-rooted links, empty URLs and
   anything containing `$`, and keeps a `#fragment`/`?query` suffix out of path
   resolution. It does rewrite links inside fenced code blocks (see BUGS.md).
   The frontmatter key `annotatable_attachment` holds a repo-relative path,
   not a link, so `_rewrite_frontmatter_paths()` updates it separately (the
   value only, inside the frontmatter block; quotes and a trailing comment
   are kept).
4. **`course_settings/module_order.toml`** — updates filenames in the `order`
   array when a module file is renamed.
5. **`course_settings/course_settings.toml`** — updates the `dashboard_image`
   and `front_page` fields when the file they point to is moved (the line may
   use either TOML string form and may end with a comment, which is kept), and rewrites
   `pinned_resources` entries covering the moved path (a stale pin would
   silently unpin the resource, letting the next update re-upload the exact
   thing the pin protects). File pins follow `path_map` (including quiz/qbank
   inner-file renames); folder pins follow the moved directory by prefix.

**Special cases:**

- **Quiz folder renames** — when renaming `quizzes/old-name/` to
  `quizzes/new-name/`, the inner `.md` file that must match the folder name
  is also renamed (`old-name.md` → `new-name.md`).
- **Question bank folder renames** — same as quizzes but for the inner `.toml`
  file.

**Validation (errors before any work is done):**

- Source must exist, destination must not (except for case-only renames).
- Both paths must be within the course repo.
- No cross-content-type moves (e.g. `pages/` → `assignments/`).

**Auto-detects the repo root** by walking up from the source path looking for
`course_settings/course_settings.toml`.

This subcommand is purely local — it never contacts Canvas. Run `update` after
moving files to push the changes.

### `--after` (record a move already made on disk)

`run_mv(after=True)` hands off to `_run_mv_after`, which reuses the update
computations but not the physical move. Differences from a plain `mv`:

- **No `resolve_dest`**: DEST is the actual new location, so an existing
  directory DEST must not be expanded to `DEST/SRC.name`. The repo root is
  found by walking up from DEST (SRC is gone).
- **Validation** (`validate_after`): SRC must not exist (else "use mv without
  --after"), DEST must exist, both in the repo and in the same content-type
  folder.
- **Path map** (`build_after_path_map`): built from what is at DEST, since SRC
  cannot be walked. A file maps to SRC itself. Each file under a directory maps
  to the same suffix under SRC. For a renamed quiz/qbank folder whose inner file
  was renamed with it (`quizzes/b/b.md`), the suffix entry `quizzes/a/b.md` is
  replaced by `quizzes/a/a.md → quizzes/b/b.md`.
- **Manifests one at a time** (`plan_after_manifest_updates`): a manifest that
  has both an OLD key and its NEW key already has the duplicate in that course.
  It is left unchanged, and `_describe_clashes` prints both IDs and the
  `update --new` command for that course (`--config course_settings/<stem>.toml`
  inferred from `.manifest-<stem>.toml`). Other manifests are rekeyed with
  `compute_manifest_updates`. No manifest with an OLD key raises "no move to
  record". All manifests clashing raises before anything is written, links
  included. One section updated after the move and the other not is the case
  this per-manifest rule exists for.
- **Links inside the moved file**: `compute_file_updates(after=True)` finds a
  moved file at its NEW path and passes `transform_links` a `url_map` from
  `_after_link_keeper`. A link that reaches an existing file from the new folder
  is kept (an editor may already have fixed it). One that reaches an existing
  file only from the old folder falls through to the normal rebase. One that
  reaches nothing from either is kept. Links in other files that point at OLD
  are rewritten as for `mv`.
- module_order, `front_page`/`dashboard_image` and `pinned_resources` updates,
  `--noop` and the summary are shared (`_write_updates`, `_describe_changes(after=True)`,
  which says "Recorded the move of N file(s)").

`update`'s unrecorded-move check (see the `update` section) prints the
`mv --after` command for each move it detects.

## `cp` Subcommand

Copies content from one course repo into another, with what it depends on
(`src/markdown_to_canvas/cp.py`). The cross-repo counterpart of `mv`, and like
it purely local: no Canvas calls, no manifest reads or writes, no `git add`.

```text
markdown-to-canvas cp [--noop/-n] [--verbose/-v] [--overwrite] SRC... COURSE_DIR
```

The source repo is found by walking up from each SRC (all must share one);
`COURSE_DIR` goes through `_resolve_course` like every other course argument
and is required. `check_repo_format` runs on both repos before anything is read;
a destination failure is re-raised with the destination path prefixed.

**Files keep their repo-relative paths.** That is what makes the copy work
without link rewriting: a copied file's relative links (`../assets/…`,
`../snippets/…`) resolve in the destination exactly as they did in the source.
There is deliberately no destination sub-path argument.

**Two phases.** `build_copy_plan()` returns a `CopyPlan` and writes nothing;
`run_cp()` prints it and writes only when there is no unresolved conflict (and
not under `--noop`), so a copy happens in full or not at all. Returning `False`
(conflicts, no `--overwrite`) makes the CLI exit 1.

**Dependency walk** (`_Planner.walk`), a worklist over repo-relative keys:

- References come from `local_orphans.collect_local_refs` (run under
  `_quiet()`), the same walker `find-local-orphans` uses, so the two agree on
  what a file references: body links and images after snippet expansion,
  `annotatable_attachment`, module items, quiz description and question files,
  question-bank questions. Conditionals are not applied, so every `#if` branch's
  references are copied. `sync._get_file_refs` is not used because it skips
  quizzes.
- `assets/…` refs are copied. From a module file, every item is followed as a
  copied item (content and asset items alike). Any other content ref is
  recorded in `links_not_followed` with whether the destination already has
  that path, and filtered out at the end if the target got selected anyway.
- Snippets come from `convert.find_referenced_snippets` on the raw text (which
  also catches `PASTE_SNIPPET_INTO_FRONTMATTER`), plus each quiz/bank question
  file.
- Any key inside `quizzes/<name>/` or `question_banks/<name>/` expands to the
  whole folder (a quiz or bank syncs as one unit).
- Files matched by the source `.canvasignore` — directly or through an ignored
  parent directory — are skipped and listed.

**Classification** (`_Planner.classify`): `new`, `identical` (byte compare,
`.md` files after `url_comments.strip_url_lines` on both sides; skipped), `conflict`, or `snippet-kept`. A snippet that was pulled in as a
dependency (not named on the command line) and differs in the destination is
kept as the destination's, even with `--overwrite` — course-specific snippets
such as `CANVAS_COURSE_ID` must not be replaced. A snippet named as SRC follows
the normal conflict rule.

**Rubrics** (`_plan_rubrics`), for copied assignments and discussions with a
string `rubric:` (frontmatter snippets expanded first): a title the destination
already has is used as-is, with a warning when criteria/ratings
(`description`, `long_description`, `points`) differ. Otherwise the source's
raw `[[rubrics]]` block — split at top-level `[[rubrics]]` header lines by
`split_rubric_blocks()` and titled by parsing each block alone — is appended as
text, once per title. Raw text rather than `tomlkit`/`toml_write` so the
commented-out import metadata survives. The resulting text is parsed with
`tomllib` before anything is written; invalid TOML or a missing title aborts.
Numeric `rubric:` values only warn.

**`module_order.toml`**: a copied module's name (path under `modules/`) is
appended to `order` with `tomlkit`, keeping comments — only when the file
already exists in the destination and does not list it.

**`group_categories`** (`_plan_group_categories`): every string
`group_category_id` in a copied assignment or discussion (frontmatter snippets
expanded) is added to the destination's top-level `group_categories` with
`toml_write.add_to_top_level_array()` on a `tomlkit` document: missing names
are appended once each (compared trimmed), and an absent key is created before
the first table header by `toml_write.insert_top_level_key()`, so the rest of
the file is untouched. The names are reported (`Would add …` under `--noop`) and
the new text is written with the other files. A non-array value only warns.

**Warnings** (`_plan_warnings`, never fatal; copied files stay byte-identical):
string `assignment_group_id` not among the destination's `[[assignment_groups]]`
titles; numeric `assignment_group_id` / `group_category_id` / `final_grader_id`
(a string `group_category_id` is merged, above, not warned about);
flags from `find_referenced_flags` / `find_referenced_flags_in_frontmatter` not
defined in the destination (`course_settings.toml` `[course_flags]` plus every
`course_settings/canvas*.toml`); graded items whose title appears in the source's
`due_dates` (`name`) or any non-virtual `relative_due_dates` table item; same title and
content type as a different destination file; `/courses/<id>/` URLs matching a
`course_id` read with plain `tomllib` from the source's `canvas*.toml` (no token
needed); date placeholders with an explicit `item=` (in the file, or in a
snippet `find_referenced_snippets` finds for it) naming no entry of the
destination's `due_dates` with a compatible `type` (`_warn_unresolvable_placeholders`,
one warning per item/type pair per file; placeholders without `item=` are
covered by the own-entry warning).

**Fresh mtimes.** Files are written with `shutil.copyfile` (`.md` files with
`write_bytes` of the source minus its Canvas URL comment lines, `_comparable`),
not `copy2`. With `copy2` an overwritten destination file could keep a source
mtime older than its own manifest `last_synced`, and `update` would never upload
it. The URL lines are dropped because they name the source course; the
source-course URL warning scans the stripped text for the same reason.

None of the other core subcommands (`update`, `import`, `mv`, `publish`) changed
for `cp`: it only writes files `update` already reads, and the rest act on one
repo as they find it. (`mv` and `publish` also needed no change for group
sets/group categories: `mv` never interprets `group_category_id`, and `publish`
renders a group discussion like any other.)

## Orphan detection (`find-local-orphans` / `find-canvas-orphans`)

Two independent implementations of "what does nothing point at?", from opposite
sides. Both are read-only reports and both are **non-transitive**: only zero
inbound references count, so an asset linked from an orphaned page is not
itself an orphan. Reachability from the module roots is future work (TODO.md).

`find-canvas-orphans` (`orphans.py`) queries the live course: it fetches pages,
assignments, discussions and quizzes, regex-scans their HTML for
`/courses/<id>/{pages,assignments,discussion_topics,quizzes,files,modules}/…`
references (`extract_canvas_refs`), adds module item membership, the front page
and the syllabus, and reports every fetched resource not in the referenced set.
Note that Canvas **files** are collected as reference *targets* but never
enumerated as candidates, so an uploaded-but-unlinked Canvas file is not
reported (see TODO.md).

`find-local-orphans` (`local_orphans.py`) never contacts Canvas — no config
file is read beyond `course_settings.toml`, and no API token is needed. It
computes `candidates - referenced` over repo-root-relative keys (the same keys
the manifest uses).

**Candidates** (`collect_candidates`) — what may be reported:

| Source | Key |
| --- | --- |
| `assets/**` | every file, recursively |
| content folders (repo root dirs minus `{assets, modules, quizzes, snippets, course_settings, question_banks, announcements}` and dotdirs) | every `.md`, recursively |

Never candidates, and each for its own reason: `quizzes/` and `announcements/`
(nothing links to an announcement and a quiz is reached from a module or
directly in Canvas, so "unreferenced" is no deletion signal; both remain
reference *sources*, so their links still protect assets — `announcements` is
excluded via `_NEVER_REPORTED_DIRS` in `collect_candidates`, and quizzes simply
have no candidate loop), `snippets/` (a library file;
"unused this term" is not a deletion signal — the user's explicit call),
`modules/` and `course_settings/` (the roots — nothing in a repo links *to*
them), and `question_banks/` (quizzes embed their questions inline; the format
has no "draw N from bank X" reference, so every bank would be reported every
run). Quizzes were candidates (one unit keyed by its main file) until 2026-09-18.

**Reference sources** (`collect_sources` → `collect_local_refs`) — what is
scanned, dispatched on the top-level folder:

| Folder | Extraction |
| --- | --- |
| content, `snippets/`, `course_settings/syllabus.md` | `parse_frontmatter` → `expand_frontmatter_snippets` → `preprocess_snippets` → `markdown_to_html` → `extract_local_refs()`, plus the frontmatter `annotatable_attachment` path |
| `modules/` | `parse_module_body()`, taking `local_path` of every `type == "content"` item |
| `quizzes/` | `split_quiz_body()` for the question list, then the same HTML pass over the description and each question file |
| `question_banks/` | each `questions/*.md` through the content path |
| `assets/` | nothing (binary leaves) |

`course_settings.toml` contributes `front_page` and `dashboard_image` as direct
references, plus `pinned_resources` — returned separately by
`collect_settings_refs` because a pin may name a folder, which needs
`find_pinned_match()`'s prefix rule against each candidate rather than a set
lookup. `due_dates` contributes nothing: those entries match content by title,
not by path.

**`collect_local_refs` overlaps `sync._get_file_refs` deliberately and must not
be merged with it.** `_get_file_refs` drives targeted-sync BFS, where quizzes
intentionally return no refs (see its TODO). Here quizzes *must* be followed —
otherwise every asset used only inside a quiz would be reported as an orphan.
The two have different correctness requirements for the same-looking question.

**Conservative by construction**, in three places:

- Course-flag conditionals are **not** applied, so a link in a currently-false
  `#if` branch still counts — same conservative-superset stance as
  `_get_file_refs` and the `_phase_modules` pre-scan. Turning a flag off never
  makes content look deletable.
- `pinned_resources` entries count as referenced, so a pinned live quiz is
  never reported.
- Parse and conversion failures are **reported** instead of dropping the file's
  links silently. A malformed-frontmatter file has its `---` block stripped
  textually and its body probed anyway (Pandoc parses a leading `---` fence as
  YAML metadata and dies on the same content, so the block must go). A module
  item resolving outside the repo, a Pandoc failure, or a conversion timeout
  appends `(local_key, message)` to `report.errors` rather than manufacturing
  orphans. `_print_errors()` renders that list **last**, after the findings,
  since each entry means the orphan list above may name a file that is really
  referenced.

**Conversion timeout.** `_to_html()` calls `markdown_to_html(..., timeout=_PANDOC_TIMEOUT_SECONDS)`
(20s). Pandoc parses nested bracketed spans by backtracking exponentially —
measured at roughly 3x per level on real hardware: 3 levels 0.07s, 7 levels
4.9s, 9 levels several minutes on a 691-byte file. Runs like that are Canvas
export artifacts (see `_collapse_redundant_spans` below). `update` rarely trips
over one because its mtime staleness gate converts only changed files; this
command has no manifest and re-converts everything every run, so one such file
dominated a whole scan (measured: 5m00s total, ~4.5m of it in one file, 5.4s
after that file was fixed). The timeout turns that into a named error line
(`timed out after 20s - check for nested []s`) instead of a stall.

`_quiet()` (a `redirect_stdout` context manager) swallows parser chatter during
the scan — snippet-resolution errors, module indent warnings. Those belong to
`update`, which reports them properly; repeating them here would bury the
finding.

**`-v` / `--verbose`.** `find_local_orphans()` returns a `LocalOrphanReport`
(`orphans`, `referenced`, `warnings`) rather than a bare orphan list, because
the scan already knows the inbound edges and throwing them away would mean
re-scanning to explain a result. `referenced` maps each referenced candidate to
the sorted keys of everything referring to it, built by accumulating
`referrers[key].add(source_key)` as each source is scanned. `orphans` and
`referenced` **partition the candidate set** — every candidate is in exactly one
— so the two counts always add up to the number of candidates, and
non-candidates (snippets, modules, course settings, question banks) appear in
neither: listing them as "referenced" would imply they could otherwise have been
reported. Settings-derived references are credited to
`course_settings/course_settings.toml`; a pin is credited to that path with a
`(pinned_resources)` suffix, since a pin is not a link but *is* what keeps the
file off the orphan list. `print_report(report, verbose=False)` renders the
referenced section first so the orphan list stays at the bottom of the output,
and always leads with `_SCOPE_NOTE` naming the four folder classes that are
never listed — an empty report otherwise reads as "everything is referenced".

### Bounded Markdown conversion (`markdown_to_html(text, timeout=...)`)

`convert.markdown_to_html()` has two conversion paths. With no `timeout` it
calls `pypandoc.convert_text()` as before — that is what every upload path uses,
since a silent partial result would be worse than a slow one for a file the user
is actively syncing. With a `timeout` it calls pandoc directly via
`subprocess.run` (`_convert_with_timeout`), because pypandoc exposes no timeout,
and raises `subprocess.TimeoutExpired` past the deadline. The pandoc flags live
in `_PANDOC_FROM` / `_PANDOC_TO` / `_PANDOC_EXTRA_ARGS` so both paths share one
definition, and `test_convert.py` asserts both return byte-identical HTML for a
representative document — the two paths must not drift. Only
`find-local-orphans` passes a timeout today.

## Configuration

### Tool config file (`course_settings/canvas.toml`)

Provided once per course repo (in the `course_settings/` folder), checked into git:

```toml
base_url = "https://yourschool.instructure.com"
course_id = 12345

[auth]
# Prefer env var CANVAS_API_TOKEN; this is a fallback for local use only
api_token = ""
```

The API token should be passed via the `CANVAS_API_TOKEN` environment variable rather than committed to the repo. On startup the tool searches for a `.env` file starting from the current working directory (walking up the directory tree) and loads it automatically, so a `.env` in your course repo or any parent directory is picked up without any extra steps.

### Content mapping

Content type is determined by **directory convention** — no explicit config needed for the common case:

```text
pages/          → Canvas Pages
assignments/    → Canvas Assignments
discussions/    → Canvas Discussion Topics
announcements/  → Canvas Announcements (discussion topics with is_announcement)
quizzes/        → Canvas Quizzes (Classic) — nested structure, see below
modules/        → Canvas Modules (special — see below)
```

The directory name maps directly to the Canvas content type. A frontmatter `canvas_type` field can override the default if a file lives outside these directories.

**Announcements** (`_upload_announcement()` → `capi.create_or_update_announcement()`): a Canvas announcement is a discussion topic created with `is_announcement=True`, so it reuses the discussion-topic API, manifest addressing (`discussion_topics/:id`), timestamp check, prune, and link-rewriting — the only differences are the `is_announcement` flag and a distinct `canvas_type = "announcement"` recorded in the manifest. **Canvas has no unpublished/draft state for announcements** — creating one posts it immediately (`create_discussion_topic(..., published=False)` is rejected with *"This topic cannot be set to draft state because it is an announcement"*). So `published` acts as an on/off switch for whether the announcement is sent at all: a `published: false` announcement is **skipped** in `_sync_content_file()` — it stays staged in the repo until you set `published: true`, at which point it posts. The `Processing: <key>` line already carries the reason: `_unposted_announcement_note()` quietly peeks at the frontmatter (announcements only; a literal `published: false` or missing key, no `published_if`, parseable YAML) and appends `(skipped because published: false)`, since the line prints before `published` is resolved. It is a hint, not the skip decision, so a later error on the same file (e.g. an `<h1>`) can show both. The verbose-only `Skipping (unpublished announcement…)` detail is unchanged. The skip happens *before* link rewriting, so a not-yet-posted announcement never stub-creates the content it links to. The reverse case, other content linking *to* a not-yet-posted announcement, is handled in `rewrite_links()`: no stub, the link is left unresolved and the referrer stays stale (see "Stub creation"). If a `published: false` file already has a manifest entry (it was posted on a previous run), the tool warns that Canvas cannot un-post an announcement and leaves it (use `prune` or delete it in Canvas). Because posting is implicit, `published` itself is never sent to Canvas; a future `delayed_post_at` schedules the post instead of publishing immediately. Announcements cannot be graded, so — unlike discussions — no due-date, assignment-group, or rubric parameters are sent; but any discussion-topic settings in `capi.ANNOUNCEMENT_SETTABLE_FIELDS` (`delayed_post_at`, `lock_at`, `locked`, `discussion_type`, `require_initial_post`, `allow_rating`, `only_graders_can_rate`, `sort_by_rating`, `podcast_enabled`, `pinned`) that appear as active frontmatter are forwarded verbatim. Any other active frontmatter key (other than the handled `title`/`published`/`canvas_type`) is **not** silently dropped: `_upload_announcement()` prints a `WARNING: … ignoring frontmatter field '…'` as it happens and appends `(local_key, field)` to `ctx.ignored_fields`, which `_print_ignored_fields_summary()` lists at the end of the run (alongside the newer-on-Canvas and unpublishable-items summaries). There is no `position` handling — Canvas orders announcements by post date, so it is neither imported nor sent (and an explicit `position:` in a file is reported as ignored). Announcements are **not** valid Canvas module items; if one is referenced from a module the item is skipped with a warning. The `publish` (MkDocs) subcommand does not stage announcements (they are not module content).

**Announcement dates on Canvas** (measured on sandbox course 2758791, 2026-12-08, REST API and Announcements page):

| Action | Result |
| --- | --- |
| Create with a future `delayed_post_at` | Scheduled: the page shows "Delayed until" |
| Update title/message with no `delayed_post_at` | The schedule is kept |
| New future `delayed_post_at` on a scheduled one | Rescheduled |
| Past `delayed_post_at` on create, or on a scheduled one | Posted immediately |
| New future `delayed_post_at` on a **posted** one | It goes back to "Delayed until" |

The last row is why `update` never sends `delayed_post_at` to a posted announcement. A topic response has no `workflow_state`, and `posted_at` is set at creation even for a scheduled one, so neither says whether it posted. The only usable test is `delayed_post_at`: absent or not later than now means posted. The response also has no `updated_at`, so `_canvas_is_newer()` never blocks an announcement (see BUGS.md). Student View was not checked.

### Per-file metadata (YAML frontmatter)

Each Markdown file carries its Canvas-specific metadata in YAML frontmatter. The body of the file (everything after the frontmatter block) is the content that gets converted to HTML.

**Common fields (all types):**

```yaml
---
title: "Week 1 Introduction"
published: true
---
```

**Assignment-specific fields:**

```yaml
---
title: "Week 1 Problem Set"
canvas_type: assignment      # optional if file is in assignments/
points_possible: 50
due_at: "2025-02-01T23:59:00-05:00"
lock_at: "2025-02-08T23:59:00-05:00"
unlock_at: "2025-01-27T00:00:00-05:00"
grading_type: "points"       # points | percent | letter_grade | gpa_scale | pass_fail
omit_from_final_grade: true  # optional; "Do not count towards the final grade".
                             #   Also valid on graded discussions (nested under
                             #   `assignment`) and quizzes (see below)
submission_types: [online_upload]
published: true
---
```

**Discussion-specific fields:**

```yaml
---
title: "Introduce Yourself"
require_initial_post: true
published: true
---
```

Graded discussions additionally accept these fields, which are passed to Canvas as nested assignment params:

```yaml
---
title: "Week 1 Discussion"
require_initial_post: true
points_possible: 10
due_at: "2025-02-01T23:59:00-05:00"
lock_at: "2025-02-08T23:59:00-05:00"
unlock_at: "2025-01-27T00:00:00-05:00"
assignment_group_id: "Labs"   # same name/numeric-ID resolution as assignments and quizzes
published: true
---
```

**Discussion checkpoints.** A graded discussion may have a `checkpoints` block (`reply_to_topic: {points_possible, due_at}`, `reply_to_others: {points_possible, replies_required, due_at}`; `reply_to_others` is Canvas's `reply_to_entry`). Added in format 16 (OpenSpec change `discussion-checkpoints`).

- *Parsing and validation* (`checkpoints.py`, pure): `parse(frontmatter, canvas_type)` returns a `Checkpoints` (or None without the key) and raises `CheckpointError(problems)` for a block on a non-discussion, unknown or missing keys, bad values, a top-level `points_possible`/`due_at` beside the block, or a reply-to-topic `due_at` after the reply-to-others one. `entry_problems(entry, checkpoints, canvas_type)` checks the matched `due_dates` entry: `due_at` in a checkpointed discussion's entry, either `ENTRY_KEYS` key (`reply_to_topic_due_at`, `reply_to_others_due_at`) in anything else's, and their order. `sync.check_checkpoints` runs both in `_sync_content_file` (after frontmatter snippets), `_sync_quiz` and `_apply_due_dates_only`, reporting each problem as `ERROR: <file>: …` and returning `CHECKPOINTS_INVALID`, which stops that file (no upload, no dates sent) and fails the run. `check_virtual_due_dates` rejects the two keys on a virtual entry (`_NOT_FOR_VIRTUAL_ENTRY`).
- *Dates* (`resolve_dates(frontmatter, checkpoints, entry, creating=)`): frontmatter `unlock_at`/`lock_at` and each checkpoint's `due_at`, overridden by the entry's `unlock_at`, `reply_to_topic_due_at`, `reply_to_others_due_at`, `lock_at`. Each value becomes a date string, `None` (clear) or `OMIT` (leave alone): `NONE` -> None, `KEEP` and empty -> OMIT (empty is warned about), `CREATE_NONE_THEN_KEEP` -> None when `creating` (the topic is new, or plain and being converted) else OMIT. `graphql_checkpoints()` builds the mutation's `checkpoints` input, leaving out OMIT keys (measured: an omitted key is left unchanged, `null` clears).
- *Feature flag*: `_checkpoints_enabled(ctx)` calls `api.discussion_checkpoints_enabled(course)` once per run, only when a checkpointed discussion is about to be uploaded or have its dates sent (`SyncContext.checkpoints_enabled` / `checkpoints_looked_up`). `capi.discussion_checkpoints_enabled` GETs `accounts/<course.account_id>/features/flags/discussion_checkpoints`: `on`/`allowed_on` -> True, `off`/`allowed` -> False, anything else or a refused request -> None (unknown; the upload goes ahead and Canvas's own "feature flag must be enabled" GraphQL error, mapped to `CheckpointsDisabled`, gives the same message). False prints `checkpoints.feature_off_message()` (the alternatives: `points_possible`, `due_at`, `require_initial_post: true`, and the reply-to-topic deadline in the body via a placeholder on a virtual entry) and skips the discussion.
- *Upload* (`_upload_discussion(…, checkpoints=)`): the REST params get `points_possible` = the sum and `due_at`/`unlock_at`/`lock_at` from `resolve_dates(creating=True)`, and `create_or_update_discussion(…, checkpoints_wanted=bool)`. For an existing topic, `capi._do_discussion` has already GET it; `_apply_checkpoint_state` then decides from `_checkpoint_state(topic)` (`is_checkpointed is True` or `assignment.has_sub_assignments is True`; a reply count that is not an int counts as having replies): checkpointed + wanted -> drop `CHECKPOINT_PARENT_KEYS` (`points_possible`, `due_at`, `unlock_at`, `lock_at`) from the nested `assignment`, because REST would write them onto the parent; checkpointed + not wanted -> `CheckpointChangeRefused("remove")` with replies, else `remove_discussion_checkpoints` (GraphQL `setCheckpoints: false`, `forCheckpoints: false`, the file's points) *before* the REST update, which then sends the plain discussion's points and dates; plain + wanted + replies -> `CheckpointChangeRefused("add")`. Refusals happen before anything is written, and `update` reports them as errors. Announcements and other callers pass `checkpoints_wanted=None`, which skips all of this. After REST, `_send_checkpoints` runs `set_discussion_checkpoints` (GraphQL `updateDiscussionTopic` with `assignment: {forCheckpoints: true}` and both checkpoints) with `creating = not entry["was_checkpointed"]`. A refusal or other failure there is reported (saying the topic is currently a plain graded discussion when it was being created or converted) and the manifest entry is recorded without `last_synced`, so the next run converts the same topic instead of creating another. The rubric step runs as for any graded discussion.
- *Dates-only pass*: for a checkpointed discussion `_apply_due_dates_only` caches `resolved_dates` with `checkpoints.SYMBOLIC_KEYS` (`unlock_at`, `reply_to_topic_due_at`, `reply_to_others_due_at`, `lock_at`) and sends one `set_discussion_checkpoints` (points and `replies_required` from the file, `creating=False`) instead of REST `update_dates`.
- *Dry runs*: `DryRunCanvas` answers the flag lookup with None and makes the two GraphQL calls no-ops. `NoopCanvas.discussion_checkpoints_enabled` reads the real flag, and its `create_or_update_discussion` reads the real topic's state through `capi.get_discussion_checkpoint_state` to raise the same refusals and print `Would turn off checkpoints`.
- *Other commands*: `list-titles` shows a checkpointed discussion's `reply_to_others_due_at` (entry, else frontmatter). Date placeholders resolve `due_at` to `reply_to_others_due_at` when the entry has it and no `due_at` (`date_placeholders._render`); `field` does not accept the checkpoint keys. `cp`'s "dates … were not copied" warning names the checkpoint keys when the source entry has them. `mv` and `publish` need nothing: `mv` moves files and matches `due_dates` by title, `publish` strips the frontmatter. The due_dates coverage check matches entries by name and type, so checkpoint entries count.
- *Import*: see "Discussions" under the `import` subcommand.

The Canvas notes below were measured on 2026-11-02 in sandbox course 2758791 (Cascadia) unless marked as read from the Canvas source (instructure/canvas-lms `master`, same date).

- What a checkpoint is: a graded discussion's assignment becomes a parent (`has_sub_assignments: true`, no `due_at` of its own, points = the sum of its two children) with two `SubAssignment`s tagged `reply_to_topic` and `reply_to_entry`, each with its own points, `due_at`, `unlock_at` and `lock_at`. The number of required replies is `reply_to_entry_required_count` on the topic. Canvas generates the display names "`<title>` Reply to Topic" and "`<title>` Required Replies (N)"; the stored titles equal the discussion's.
- Feature flag: `discussion_checkpoints`, account-level (`Course#discussion_checkpoints_enabled?` asks the course's account). `GET /api/v1/accounts/<course.account_id>/features/flags/discussion_checkpoints` works for a non-admin teacher token (`GET /api/v1/accounts` returned `[]`) and returned `"state": "allowed_on"` for Cascadia. The course-level flag URL returns 404 and the course's `features/enabled` list does not include it. Only `allowed_on` has been observed; that `off`/`allowed` mean off and `on` means on comes from Canvas's feature-flag semantics. With the flag off, Canvas's checkpoint services raise "discussion_checkpoints feature flag must be enabled" (source), and IMSCC import drops checkpoint data (source).
- No REST route creates or edits checkpoints; the REST Discussion Topics docs do not mention them. Reading works over REST: the topic JSON has `is_checkpointed`, `reply_to_entry_required_count`, and `assignment.has_sub_assignments` and `assignment.checkpoints` (each with `tag`, `name`, `points_possible`, `due_at`, `unlock_at`, `lock_at`, `only_visible_to_overrides`, `overrides`).
- GraphQL `createDiscussionTopic` and `updateDiscussionTopic` take `assignment: {forCheckpoints: true, ...}` and exactly two `checkpoints`, each `{checkpointLabel: reply_to_topic | reply_to_entry, pointsPossible, repliesRequired, dates: [{type: "everyone", dueAt, unlockAt, lockAt}]}`. `pointsPossible` on the parent is rejected: "Cannot set points_possible in the parent assignment for checkpoints."
- `updateDiscussionTopic` with two checkpoints replaces their points, dates and the required-replies count, and repairs the parent (points = sum, `due_at` null, availability dates synced). On a plain graded discussion created over REST (no replies) it converts the topic in place, keeping the topic and assignment ids.
- Within a checkpoint's `dates` entry, an omitted `dueAt`, `unlockAt` or `lockAt` leaves that value unchanged, and an explicit `dueAt: null` clears the checkpoint's due date (measured 2026-11-02). So `KEEP` maps to omitting the key and `NONE` to `null`.
- A date without a UTC offset (`2026-11-12T23:59:00`) sent in a checkpoint's `dueAt` is read in the course's (or user's) time zone: it was stored as `2026-11-13T07:59:00Z`, 23:59 Pacific (measured 2026-11-02). IMSCC exports write dates in UTC without an offset (the sample's `due_at` `2026-11-04T07:59:59` has `all_day_date` 2026-11-03), and `import` copies them into `due_dates` unchanged, so an imported offset-less date is uploaded 7-8 hours off. Whether REST `due_at` reads offset-less dates the same way has not been measured.
- `assignment.checkpoints` in the REST topic JSON is not in a fixed order (after an update `reply_to_entry` came first); match checkpoints by `tag`.
- A rubric associated with the parent assignment through the REST rubric-association call, a REST `group_category_id` update and REST publish/unpublish all leave the checkpoints unchanged, and a later `updateDiscussionTopic` keeps the rubric and the group set/group category (measured 2026-11-02).
- `updateDiscussionTopic` with `setCheckpoints: false, assignment: {forCheckpoints: false, pointsPossible: N}` removes the checkpoints and leaves a plain graded discussion with N points, no due date and `reply_to_entry_required_count` null. Not tested on a discussion with replies.
- REST PUT of `title`, `message` or `published` on a checkpointed topic leaves the checkpoints unchanged. REST PUT of `assignment[points_possible]`, `assignment[due_at]` or `assignment[unlock_at]`/`assignment[lock_at]` is accepted (200) and changes only the parent: its points stop matching the sum, it gets a due date, and its availability dates differ from the checkpoints'. Canvas neither rejects nor repairs this, which is why the tool never sends those keys to a checkpointed topic (`capi.CHECKPOINT_PARENT_KEYS`).
- Canvas refuses to enable checkpoints once a discussion has replies ("Checkpoints cannot be enabled after replies have been made.") and refuses them when the course has "Restrict Quantitative Data" on (both from source).
- IMSCC export (source, confirmed by the sample export `coll101-ol3-12086-f26-college-strategies-export.imscc`): inside the topicMeta's `<assignment>`, after the parent's fields, `<sub_assignments>` holds two `<sub_assignment identifier="..." tag="reply_to_topic|reply_to_entry">` elements, each with a full set of assignment fields; the parent's `<due_at/>` is empty and its `<points_possible>` is the sum; `<reply_to_entry_required_count>` follows `</assignment>` at the topic level. The checkpoints have no manifest resources of their own. A rubric (`rubric_identifierref`) and a group set/group category can both be present on a checkpointed discussion.

**Page-specific fields:**

```yaml
---
title: "Syllabus"
editing_roles: teachers
published: true
---
```

### Quiz file format

Quizzes use a **nested folder structure** — each quiz lives in its own sub-folder under `quizzes/`, named with the slugified quiz title. Questions are stored as individual files in a `questions/` sub-folder.

```text
quizzes/
└── my-quiz/
    ├── my-quiz.md          # quiz-level file (same name as folder)
    └── questions/
        ├── question-one.md # individual question files (human-readable names)
        └── question-two.md
```

**Quiz-level file** (`quizzes/{slug}/{slug}.md`):

The frontmatter holds quiz settings. The body is an optional description shown to students before they begin, followed by a numbered list of links to question files. The link order defines the question order in Canvas.

```yaml
---
title: "Week 1 Quiz"
quiz_type: assignment        # assignment | practice_quiz | graded_survey | survey
points_possible: 6.0
time_limit: 30               # minutes; omit if no time limit
allowed_attempts: 1
shuffle_answers: false
show_correct_answers: true
assignment_group_id: "Labs"   # name (resolved via course_settings.toml) or numeric
                              #   Canvas ID; shared resolution logic with
                              #   assignments and discussions (sync.py:
                              #   _resolve_assignment_group_id). Only affects
                              #   grading when quiz_type is assignment or
                              #   graded_survey.
published: true
---

Read each question carefully before answering.

1. [What is 2+2?](questions/what-is-2-plus-2.md)
2. [Explain gravity](questions/explain-gravity.md)
```

**Multiple choice question** (`question_type: multiple_choice_question`):

`correct` is the 1-based index of the correct answer in the `# Answers` list.

```yaml
---
title: "What is 2+2?"
question_type: multiple_choice_question
points_possible: 1
correct: 2
---

What is the result of adding 2 and 2?

# Answers

1. 3
2. 4
3. 5
```

**True/false question** (`question_type: true_false_question`):

No `# Answers` section — Canvas always provides "True" and "False". `correct` is the boolean value.

```yaml
---
title: "The sky is blue"
question_type: true_false_question
points_possible: 1
correct: true
---

The sky appears blue during the day due to Rayleigh scattering.
```

**Essay question** (`question_type: essay_question`):

No `correct` field or `# Answers` section — manually graded.

```yaml
---
title: "Explain gravity"
question_type: essay_question
points_possible: 5
---

In 3–5 paragraphs, explain the concept of gravity and how it affects objects with different masses.
```

**Multiple-answers (checkbox) question** (`question_type: multiple_answers_question`):

`correct` is a list of 1-based indices of all correct answers. Answers section is the same format as MCQ.

```yaml
---
title: "Select all prime numbers"
question_type: multiple_answers_question
points_possible: 2
correct: [1, 2, 4]
---

Which of the following are prime numbers? Select all that apply.

# Answers

1. 2
1. 3
1. 4
1. 5
```

**Fill-in-blank question** (`question_type: fill_in_blank_question`):

`answers` is a list of all accepted correct strings (case-insensitive exact match). No `# Answers` section.

```yaml
---
title: "Speed of light"
question_type: fill_in_blank_question
points_possible: 1
answers: [300000, 300 000]
---

The speed of light is approximately _____ km/s.
```

**Pattern-match question** (`question_type: pattern_match_question`):

`answers` lists accepted patterns (case-insensitive substring match). `match_type: substring` signals the matching mode.

```yaml
---
title: "Name a language"
question_type: pattern_match_question
points_possible: 1
answers: [python, r language]
match_type: substring
---

Name a programming language used in data science.
```

**Question feedback** (all types): If the QTI item has `<itemfeedback>` elements, a `# Feedback` section is appended after the question text / answers with subsections `## General`, `## Correct`, `## Incorrect`, and `## Per-answer` (only those present in the source). Per-answer feedback lists each answer by 1-based index, written as `- answer N: text` bullets (a following line that isn't itself a `- answer M:` bullet is treated as a continuation paragraph of the same item).

On the sync side, `quiz.parse_question_file()` reads all four subsections: `## General`/`## Correct`/`## Incorrect` become the question's `neutral_comments`/`correct_comments`/`incorrect_comments` (forwarded to Canvas by `canvas_api._build_question_params`), and `## Per-answer` becomes an `answer_comments` key on the matching entry in `answers` (MCQ/multiple-answers/true-false only — matched by the same 1-based position used elsewhere for `correct`).

**Essay sample solution**: If the QTI item has `<itemfeedback ident="solution">`, a `# Sample Solution` section is appended after the question text.

**Quiz manifest entry:**

The manifest key is the quiz-level `.md` path. `canvas_question_ids` maps each question file's path (relative to the quiz folder) to its Canvas question ID.

```toml
["quizzes/my-quiz/my-quiz.md"]
canvas_type = "quiz"
canvas_id = 12345
last_synced = "2025-02-01T10:00:00"
canvas_question_ids = {"questions/what-is-2-plus-2.md" = 111, "questions/explain-gravity.md" = 222}
```

**Quiz sync behaviour:**

- The quiz is re-synced if the quiz `.md` file **or any question file** has mtime newer than `last_synced`. A change to a single question triggers a full quiz re-sync.
- On each sync, all existing Canvas questions are deleted and re-created in the order listed in the quiz `.md`. This keeps question order correct and avoids stale questions after edits.
- Canvas module items reference the quiz by `canvas_id` and use module item type `"Quiz"`.
- Question file sections (format 6): `quiz._split_sections` splits the body at every H1 (`_SECTION_HEADING_RE`, `^#\s+`) outside fences, keyed by the lowercased heading, and `_parse_feedback_section` splits `# Feedback` at H2 (`_SUBSECTION_HEADING_RE`). `parse_question_file` reads only `question` (else the implicit section before the first heading), `answers`, `feedback` and `sample solution` (`_QUESTION_SECTIONS`); other sections are dropped, and so is feedback text outside `general`/`correct`/`incorrect`/`per-answer` (`_FEEDBACK_SUBSECTIONS`). Sections are H1 so that question text can use `##` and deeper: Canvas question HTML often starts with an `<h2>`, and before format 6 (sections at `##`, subsections at `###`) that heading started an ignored section, so 339 of 722 question files (nearly all imported) in the College 101 and CS 142/143 repos uploaded with empty text. The section lines are split off before `markdown_to_html`, so no `<h1>` reaches Canvas (content files, by contrast, fail on an `<h1>`). `_warn_ignored_sections` prints (without adding to `errors`, so the upload goes ahead) a `WARNING:` for each unrecognized `#` heading (noting when the question text is empty), for text above the first heading made unused by `# Question`, for a `##` heading named like a section and (inside `# Feedback`) a `###` named like a subsection, i.e. the old layout (`_OLD_SECTION_HEADING_RE`), and for an unrecognized `##` inside `# Feedback`. `import` writes nothing but `#` sections and `##` feedback subsections, and does not shift headings in question text; a Canvas `<h2>` inside *feedback* is written as `##` and dropped with a warning (see TODO.md; none occurred in the real repos).
- Quiz description HTML and question text HTML are passed through `rewrite_links()` before upload, so cross-links to other course content resolve to correct Canvas URLs.
- A question file listed in the quiz `.md` but missing on disk is a hard error: the whole quiz upload is skipped (nothing recorded in the manifest, so the quiz is retried next run) and the run's error summary fails the run.

**Supported question types:** `multiple_choice_question`, `true_false_question`, `essay_question`, `multiple_answers_question`, `fill_in_blank_question`, `pattern_match_question`. On import, other types emit a warning and are skipped.

**Type names.** Question files use Canvas's Classic Quiz API names, and `canvas_api._build_question_params` sends `question_type` unchanged, except that `fill_in_blank_question` and `pattern_match_question` are sent as `short_answer_question` (`quiz.parse_question_file`). The checkbox type was `multiple_response_question` (the IMS CC `cc.multiple_response.v0p1` name) before format 5; Canvas does not know that name, and the importer, which reads Canvas's `non_cc_assessments` QTI with its `question_type` label, skipped every `multiple_answers_question` in real exports. Format 5 uses `multiple_answers_question` throughout: `_CC_PROFILE_MAP` maps the CC profile to it, and `parse_question_file` reports a question still using the old name as an error through `errors` (so `sync` skips the quiz) instead of uploading a type Canvas does not recognise.

**Effectively required fields per question type** (missing them won't crash the upload, but the question will be ungradable in Canvas):

| Question type | Field | Effect if missing |
| --- | --- | --- |
| `multiple_choice_question` | `correct` (1-based int) | No answer marked correct |
| `multiple_choice_question` | `# Answers` section | No answer choices at all |
| `true_false_question` | `correct` (bool) | Neither True nor False marked correct |
| `multiple_answers_question` | `correct` (list of 1-based ints) | No answers marked correct |
| `multiple_answers_question` | `# Answers` section | No answer choices at all |
| `fill_in_blank_question` | `answers` (list of strings) | No accepted answers |
| `pattern_match_question` | `answers` (list of patterns) | No accepted patterns |

All other fields across all resource types (`title`, `published`, dates, points, etc.) have safe defaults — nothing will crash or be skipped if they are absent.

### Question bank file format

Canvas question banks (pools) are written to `question_banks/{slug}/`:

```text
question_banks/
└── unfiled-questions/
    ├── unfiled-questions.toml   # bank metadata
    └── questions/
        ├── how-many-exams.md    # one file per question (same format as quiz questions)
        └── ...
```

**Bank metadata TOML** (`question_banks/{slug}/{slug}.toml`):

```toml
bank_title = "Unfiled Questions"
bank_context_uuid = "SRI51UyJjHbdsdzYFn1LYxMYjMYh4GITEORKR38K"
bank_state = "active"
```

**Bank question files** use the same format as quiz question files. Both quiz and bank
questions may carry one extra frontmatter line, written as a comment:

`# original_answer_ids` — the Canvas-internal answer IDs from the original export, kept
as import-only fidelity metadata. Present only on choice-based questions (MCQ,
multiple-response) where Canvas assigned them. It is written commented-out because
nothing consumes it: `update`/`publish`/`sync` never read it, and re-uploading a
question always gets fresh Canvas-assigned answer IDs. Uncomment it manually if you
need to reference the original IDs for some other purpose.

```yaml
---
title: "How many exams?"
question_type: multiple_choice_question
points_possible: 1.0
correct: 3
# original_answer_ids: [8230, 5348, 7678, 5601]
---
```

Note: quizzes that draw from question banks export their questions **inline** in the quiz's own QTI file. There is no "draw N from bank X" reference in the IMSCC output. Question banks and quizzes are independent exports. Deleted banks (`bank_state = "deleted"`) are still imported in deleted state to preserve round-trip fidelity.

**Question bank manifest entry:** None is written, since banks are never uploaded. Older manifests may still contain entries keyed by the bank `.toml` path with `canvas_type = "question_bank"`.

**Import warning and default ignore:** Phase 5c counts converted banks and, if any, prints a `WARNING` that they cannot be re-uploaded to Canvas. `_DEFAULT_CANVASIGNORE` includes `question_banks/**` so a freshly imported repo doesn't print the per-bank skip warning on every `update`.

### Course settings files

These files are never uploaded as Canvas Pages. Each has a dedicated upload path:

| File | Upload behaviour |
| --- | --- |
| `course_settings/course_settings.toml` | Applied via `course.update()` for flat metadata; dedicated API calls for grading standards, assignment groups, late policy, post policy, course-navigation tabs, and rubrics. `group_categories` is not part of `sync_course_settings()`: missing group sets/group categories are created by `_ensure_group_categories()` right after it, every full run (see "Group sets/group categories" below) |
| `course_settings/syllabus.md` | Body converted to HTML and set as `course.syllabus_body` via `course.update()` |
| `course_settings/events.md` | Not yet uploaded (future feature) |
| `course_settings/rubrics.toml` | Each rubric created or updated in place (matched by title) via `course.create_rubric()` / `PUT rubrics/:id`; supports `long_description`, `reusable`, `read_only`. Created with a course-level association of `purpose: "bookmark"` (see below — `"grading"` makes Canvas fork the rubric on every edit). Per-rubric change detection via the manifest entry's `rubric_hashes` sub-table; rubrics deleted on Canvas are detected and re-created, and their assignments re-associated (see below) |
| `course_settings/files_meta.toml` | Not yet uploaded (requires matching Canvas file IDs after asset upload) |

**`course_settings/course_settings.toml` upload detail:**

**Permission-gated metadata fields.** Canvas gates individual course fields on account-level role permissions (course visibility, term dates, self-enrollment and similar are commonly withheld from teachers). When the `PUT courses/:id` body contains even one such field, Canvas rejects the *entire* call with a blanket `403 {"status":"unauthorized"}` and no indication of which field caused it — previously an uncaught `canvasapi.exceptions.Forbidden` traceback that killed the run before any content synced. `update_course_metadata()` now catches that 403 and re-sends the fields one at a time, so every field the account *may* set is still applied, and it returns the list of refused API field names. `sync_course_settings()` warns with that list (recorded in `errors`, so the run reports failure) and names the fields so the instructor can comment them out. The section is still marked done: the refusal is a standing account-permission fact, not a transient error, so re-probing on every run would cost one PUT per field forever. If *no* field gets through, the account cannot edit the course at all; the `Forbidden` is re-raised and handled as an ordinary section failure (warned, hash not recorded, retried next run).

The following sections are handled separately from the flat `course.update()` call:

- `[[grading_standards]]` — each entry created via `course.add_grading_standards()` if title not already present; first standard's ID passed as `grading_standard_id` in the course update. **Canvas is asymmetric about scheme values:** reads (and the `data` blob in an IMSCC export, which is what `import` writes into the .toml) give fractions in 0..1, but the *create* endpoint documents `value` as the lower bound on a 0..100 scale and divides by 100 on the way in. `_grading_scheme_entries()` therefore multiplies by 100 when every value is <= 1.0, and passes values through untouched when any exceeds 1.0 (a hand-written file already using 0..100). Uploading 0.95 verbatim meant "0.95%", which silently put every student in the top band.

  **Lookup spans the account chain.** `GET /courses/:id/grading_standards` returns *only* course-owned standards: an account-level scheme the course actually uses is absent from that list, and fetching it by id through the course context 404s (verified against Canvas 2026-09). Matching on that list alone meant a title never matched, so every course got its own clone of the institution's scheme — and, before the 0..100 fix above, a clone with cutoffs 100× too small. `_visible_grading_standards()` therefore also walks `course.account_id` upward via `GET /accounts/:id/grading_standards`, nearest account first, and `sync_grading_standards()` matches titles against the union (course-owned wins a tie). Reuse prints `NOTICE: using account-level standard …`; accounts the token cannot read are skipped rather than fatal, so a teacher without account-read permission still gets a working sync via the create path. A newly created standard prints its id, since nothing in the repo records it.

  **A title match is verified before use.** `_scheme_differences()` compares the live standard against `data` — band count, names, cutoffs (normalized to fractions, so a .toml on either scale compares correctly), and `points_based`/`scaling_factor` when the .toml sets them. On any difference **nothing is changed**: `sync_grading_standards()` returns `standard_id=None` (suppressing the change even for standards that *did* match, since repointing the course at a different standard is itself a silent grade change) plus a `mismatches` list. `sync_course_settings()` prints those, skips `_section_done("grading_standards")`, *and* appends to `section_failures`. Both are required for the error to persist: the missing section hash re-runs the section, and the missing `last_synced` is what makes `needs_sync()` re-examine the file at all when its mtime hasn't changed. The result is an error that repeats every `update` until the instructor reconciles .toml and Canvas — deliberate, because a scheme mismatch silently changes letter grades.

  Note that a standard whose title matches and whose scheme *agrees* is reused as-is, never rewritten — fixing a bad scheme means editing or deleting it on Canvas.
- `[[assignment_groups]]` — each entry created or updated via `course.create_assignment_group()` / `ag.edit()`, matched by name; processed in `position` order. Both calls must pass **flat top-level params** (`name`, `position`, `group_weight`, `rules`): Canvas's assignment-group endpoints `params.permit` only those names and silently drop anything nested under `assignment_group[...]` (unlike most other Canvas endpoints, which expect the nested form). Per-group `group_weight` values only take effect (and only display on the Assignments page) when the course-level `apply_assignment_group_weights` flag is on, so `update_course_metadata()` sets that flag in the `course.update()` call: `group_weighting_scheme = "percent"` (the Canvas IMSCC export name, round-tripped by the importer) maps to `true`, any other value to `false`, and when the key is absent the flag is inferred as `true` if any group has a `group_weight`. When neither the key nor any weight is present the flag is not sent, leaving the course's existing setting alone. **Drop rules deferral:** a group's `rules` (`drop_lowest`/`drop_highest`) are validated by Canvas against the *current* number of assignments in the group ("Drop rules cannot be higher than the number of assignments"). Because course settings are applied in phase 0 — before any assignments exist — a fresh course would reject every drop rule. So `sync_assignment_groups()` catches that specific `BadRequest`, creates/updates the group **without** the rules (warning `Deferring drop rules for assignment group …`), and returns the affected group names; `run_sync()` then re-applies them via `capi.apply_assignment_group_rules()` after the content and quiz phases (phase 2.65), once the groups contain their assignments. A group that still lacks enough assignments at that point is warned about, not fatal. While rules are deferred, the `assignment_groups` section hash is **not** recorded and the settings entry gets no `last_synced`: `sync_course_settings()` returns a `DeferredAgRules` (names, the pending section hash, and whether every other section succeeded), and `finish_deferred_ag_rules()` (called by both `run_sync()` and the `-t`/`-s` path) records the hash — and `last_synced`, if no other section failed — only when `apply_assignment_group_rules()` reports no failures. A rejected re-apply, or a run that stops before phase 2.65, therefore leaves the section stale, and the next run sends the groups and their rules again. (Before this, the hash was recorded in phase 0, so a failed re-apply was never retried and the rules silently never reached Canvas.)
- `[late_policy]` — applied via `PATCH /api/v1/courses/:id/late_policy` (raw requester call, not wrapped in `canvasapi`). This genuinely is a REST resource, so it stays REST.
- `[default_post_policy]` — applied via the **GraphQL** `setCoursePostPolicy` mutation (`POST /api/graphql`), issued through the shared requester (`canvas_api.graphql()` / `update_post_policy()`). Post policies are GraphQL-only in Canvas; the former `PUT /api/v1/courses/:id/post_policies` REST route does not exist and returned 404.
- `tab_configuration` — controls the **course-navigation sidebar** (the left-hand "Assignments", "Modules", … links). An inline array, one entry per tab, in display order. Each entry is applied via `tab.update(position=…, hidden=…)` against `course.get_tabs()`; `hidden` defaults to false. Positions are assigned in list order **starting at 2**, because Canvas pins **Home** at position 1 and rejects any other tab placed there (`"That tab location is invalid"`).

  Each entry names one tab via `id` **or** `label` — the two are interchangeable (a non-empty `label` is used as the name when present, else `id`). `_resolve_tab_entry()` matches the typed name, **case-insensitively**, against: (1) a built-in tab id (`home`, `syllabus`, `pages`, `assignments`, `modules`, `announcements`, …); then (2) any live tab's **display label**, which covers external tools (`Zoom`, `Panopto Recordings`) and renamed built-ins (Conferences shown as `BigBlueButton`). This means a user can simply type the sidebar name without knowing whether it's a built-in or a tool. An entry may still carry both keys (e.g. the importer writes `label = "Zoom"` plus the original `id = "context_external_tool_g…"` for provenance); the tool id is not used for matching because the cartridge's id never equals a live course's Canvas-assigned tool id.

  Only reordering and hiding are supported — new tabs cannot be created. Entries that don't resolve to any tab in the course (no built-in or installed tool by that name) are **warned about and skipped**, never created. The unmovable `home` and `settings` tabs are silently left alone. Also accepted for backward compatibility: Canvas's internal **numeric** tab ids (`0`=home, `3`=assignments, …; see `NUMERIC_TAB_IDS`) and a single JSON-encoded string, the forms older imports/exports produced.

Read-only or infrastructure fields (`storage_quota`, `root_account_uuid`, `image_identifier_ref`, `last_modified`, `copyright_restrictions`, `copyright_description`, and others) are present in the TOML for round-trip fidelity but are silently ignored by the uploader.

**Front page failures are retried.** The `front_page` section has no action in `sync_course_settings()`; it is marked applied there, and `_phase_front_page()` sets the page later in the run. If that call fails (a Canvas error, an unpublished page, a page with no manifest entry), `_forget_front_page_section()` removes the section's hash and `last_synced` from the settings entry, so the next update sees `front_page` as changed and tries again.

**Section-level change detection** (`DESIGN-settings-caching.md`): the settings file is split into named sections — `metadata` (every top-level key not claimed by another section, so unknown keys conservatively count as metadata), `grading_standards`, `dashboard_image`, `assignment_groups`, `late_policy`, `default_post_policy`, `tab_configuration`, and `front_page` — and each section's canonical-JSON SHA-256 hash (first 16 hex chars; `compute_settings_section_hashes()`) is cached in the manifest entry's `section_hashes` sub-table. When the file's mtime is stale, only sections whose hash differs are re-applied; a comment-only edit re-runs nothing. `due_dates`, `[course_flags]`, `pinned_resources`, `group_categories` and `replace_date_with_format` are excluded from every section (including metadata; the last affects only bodies, which re-sync through `dates_used`): due_dates changes are handled per-item by the dates pass, flag changes per-file via `flags_used`, `pinned_resources` only gates uploads locally (there is nothing on Canvas to update), and `group_categories` is handled by `_ensure_group_categories()` every full run, so editing any of them re-sends no settings section. Couplings: a `grading_standards` or `assignment_groups` change also forces the `metadata` action (the metadata call carries `grading_standard_id` and the group-weight inference); when only metadata changed, `gs_id` is `None` and the course's existing grading standard is left alone. The dashboard image **file's own mtime** joins the staleness check (via `extra_mtime_paths` against the settings entry's `last_synced`), so editing the image alone re-uploads it — and conversely, unrelated settings edits no longer re-upload it. `front_page` has no action inside `sync_course_settings()`; `run_sync` keys the front-page phase off `"front_page" in changed_sections` (or the page itself having re-synced). **Failure/retry:** a failed section is recorded via `warn(..., errors)` (fails the run) and its hash is *not* updated; the entry is recorded with `mark_synced=False`, so the next run re-parses and retries exactly the failed sections while skipping the succeeded ones. A nested `tab_configuration` is not repaired here: `upgrade` moves it once, and `sync_course_settings()` reads only the top-level key. `format_version`, `created_by` and `upgraded_by` are in `_NON_METADATA_SETTINGS_KEYS`, so `upgrade` does not change the `metadata` hash. Migration: an entry without `section_hashes` (older tool version) re-runs all sections once when stale, then records hashes.

**Rubric-level change detection**: `rubrics.toml` gets the same treatment, one hash per rubric. Each `[[rubrics]]` table's canonical-JSON hash (`_section_hash()`, an alias of `hashing.canonical_hash`) is cached, keyed by title, in the manifest entry's `rubric_hashes` sub-table. When the file's mtime is stale, only rubrics whose hash differs are sent to `capi.sync_rubrics()`; the rest are skipped (in verbose mode: `Skipping rubric (unchanged): …`). Per rubric, create-vs-update is decided by an exact title match against a live `course.get_rubrics()` fetch — **not** by the manifest — so `Created rubric:` means Canvas didn't list that title at sync time. Updates print `Updated rubric: …`. **Failure/retry:** `sync_rubrics()` catches per-rubric API errors and returns them as `(title, error)` pairs instead of aborting the batch; a failed rubric's hash is not advanced and the entry is recorded with `mark_synced=False`, so the next run retries exactly the failed rubrics. Titles removed from the file drop out of `rubric_hashes` (the Canvas rubric itself is left alone). `--force-uploads` (or a missing `rubric_hashes` sub-table, i.e. older tool version) re-sends every rubric once.

**A rubric that could not be attached leaves the file stale.** `_apply_rubric()` returns `False` when the `rubric:` title is not on Canvas, or when the association or the removal call fails (each is also reported in `errors`). `_upload_assignment` and `_upload_discussion` then call `_leave_stale()`, which drops `last_synced` from the entry just recorded (the `canvas_id` stays, so the next run updates the same item). Without this the file was marked synced and the rubric was never attached, with no further message: for example when `rubric:` was added to an assignment before the rubric was added to `rubrics.toml`. Now each update uploads the file again and repeats the message until the rubric attaches.

**Discussion rubrics.** Canvas keeps a graded discussion's rubric on the discussion's underlying assignment (`assignment_id` on the topic), so `_upload_discussion` calls `_apply_discussion_rubric()`, which hands that id to the shared `_apply_rubric(..., assignment_id=...)` — association with `association_type: "Assignment"` and removal when the `rubric:` key is gone, exactly as for assignments. No extra GET is needed: the create/update response for a graded topic nests the full assignment object, `rubric_settings` included (`null` when no rubric is attached), and `_do_discussion()` copies `assignment_id` and `rubric_settings` from it into its result for `canvas_type == "discussion"` (announcements get neither). An ungraded topic has `assignment_id: null` and no nested assignment, so a `rubric:` key on it cannot be honored; `_apply_discussion_rubric()` reports it as a `WARNING:` in `errors` instead of dropping it. Sending any grading parameter (the nested `assignment` dict) makes Canvas create the assignment. All of this was verified against the sandbox course on 2026-10-23: association via the topic's `assignment_id` shows in the nested `rubric_settings` on the next GET and update, and `remove_rubric_from_assignment` with that id clears it while the rubric survives via its course-level association. `dryrun.DryRunCanvas` mirrors this: a fake `assignment_id` when grading parameters are sent, `None` otherwise.

**Rubrics deleted on Canvas — detection and repair.** (Full measured behaviour, including the diagnosis recipes, is in **[todo/RUBRIC_ISSUES.md](todo/RUBRIC_ISSUES.md)**.) Canvas soft-deletes a rubric the moment its **last association is destroyed** (verified 2026-08; the `purpose` of that association is irrelevant, and deleting a rubric from the Manage Rubrics page also destroys its assignment associations). A soft-deleted rubric drops out of `course.get_rubrics()` while assignments that were re-associated with it afterwards keep pointing at it — and the Canvas UI's Rubrics page still lists it, because that page renders the course's rubric *associations*, not the rubric list. The symptom is `rubric 'X' not found on Canvas` for a rubric that is plainly visible in the web UI. Two mechanisms handle this:

- **Detection** (`sync_course_settings`): `rubrics.toml` is loaded on **every** run — even when its mtime is unchanged and the settings phase would otherwise return early — and its titles are compared against the live rubric list. Any title that `rubric_hashes` records as previously synced but Canvas no longer lists is announced (`NOTICE: rubric '…' is in rubrics.toml but no longer on Canvas`) and forced past the hash cache into `stale_rubrics`, so it is re-created in phase 2.5 and `rubric_ids` is correct for the rest of the run. A title Canvas has never seen is *not* treated as deleted — it is simply new (first sync, or `--check-as-new-course`, whose simulated course starts empty). Without this the hash cache pinned the broken state in place run after run.
- **Repair** (`_repair_rubric_associations`, phase 4a): creating the same title again does **not** restore the soft-deleted rubric — Canvas mints a new id and leaves the old one deleted but still attached to its assignments — so every assignment referencing a re-created title has to be re-associated. This cannot ride on the normal upload path: an unchanged `.md` returns from `needs_sync` before its frontmatter is ever parsed, so `_apply_rubric` never runs for it. The pass walks `iter_gradeable_content()` (assignments and discussions; quizzes carry no rubric), skips files already synced this run, reads each file's `rubric:` after `expand_frontmatter_snippets()` (as the upload path does, so a rubric shared through a frontmatter snippet is repaired too), and re-associates from the manifest's `canvas_id` — for a discussion, that is the topic id, so `capi.get_discussion_assignment_id()` GETs the topic for its `assignment_id` first and an ungraded one is skipped — printing `Re-associated rubric '…': …`. Numeric `rubric:` references are left alone: an id names a Canvas rubric directly and there is nothing to re-resolve it to. Run by both `run_sync` and `run_targeted_sync` (repo-wide in both — a re-created rubric strands assignments outside any target set).

**Course-level rubric association uses `purpose: "bookmark"`, not `"grading"`.** Canvas forks a rubric on edit — creating an orphan copy titled `X (1)` and leaving the real rubric's criteria untouched — once the rubric has more than one *grading* association, and a course-level `grading` association counts toward that total. With `"grading"` a rubric attached to even one assignment forked on every sync (the source of long `Class Notes (1) … (11)` runs of junk rubrics in a course); with `"bookmark"` the same edit applies in place. Verified against Canvas 2026-08. The fork still happens for a rubric attached to **2 or more** assignments — see TODO.md.

**Unpublish refused** (`capi._retry_without_unpublish`, wrapping `_retry_without_dates` in `create_or_update_assignment` / `create_or_update_discussion`): when `published` is `False` and Canvas answers `BadRequest` mentioning "unpublish" or "draft state" (assignment: "Can't unpublish if there are student submissions", measured 2026-09 with a View-As-Student submission; the discussion wording is unverified), the call is retried without `published`, so the other changes still upload and the item stays published, and the result carries `unpublish_refused`. Before this the `BadRequest` escaped as a traceback and ended the whole run. `_warn_unpublish_refused()` in `_upload_assignment` / `_upload_discussion` turns it into an `ERROR:` in `errors`, and the manifest entry is recorded with `mark_synced=False`, so the file stays stale and the error repeats every run until the file says `published: true` or the submissions are removed. Any other `BadRequest`, or one while publishing, still propagates.

**due_dates resolved-value caching** (`DESIGN-settings-caching.md`): the dates-only pass (`_apply_due_dates_only`, phase 6) runs on **every** update — not just when settings changed — and each gradeable item's manifest entry caches the **symbolic resolution** of its due_dates entry in a `resolved_dates` sub-table: per date key, a concrete date string (verbatim), `"NONE"` (clear), or `"KEEP"` (leave alone; also what empty values and — for existing items — `CREATE_NONE_THEN_KEEP` resolve to). Computed by `resolve_dates_symbolic()`; comparison is verbatim-string, so reformatting the same instant re-sends once (harmless). Per item: skip if synced this run (the full-sync upload paths record `resolved_dates` themselves, via `extra=` since `record()` rebuilds entries wholesale); if no entry matches but a cache exists, print a one-time `NOTICE` and drop the cache (deleting an entry means "stop managing", never "clear dates"); if the fresh resolution equals the cache, skip with no API call (`--force-uploads` bypasses); otherwise send the changed fields via `update_dates()` and advance the cache — including when there is nothing to send because everything resolved `KEEP` (the cache must advance or the entry re-triggers forever). A Canvas date rejection (`date_warning`) leaves the cache un-written so the item is retried (and re-warned, failing the run) every run until fixed. This structurally fixes the old crash hole where the settings entry was recorded before the dates pass ran, so an interrupted run silently skipped the remaining date updates. Deliberately **not** in scope: the cache never triggers a body re-sync (bodies that quote a date through a date placeholder re-sync through their own `dates_used` records, not this cache), and frontmatter-only dates are not cached (the dates pass has never applied them). First run after upgrading seeds the cache by applying every matched entry once. A checkpointed discussion's cache holds `unlock_at`, `reply_to_topic_due_at`, `reply_to_others_due_at` and `lock_at` instead, and its dates go through GraphQL (see "Discussion checkpoints").

**Pinned resources (`pinned_resources`)**: a top-level array of repo-relative paths (file or folder; a folder entry covers everything under it) whose content is **never uploaded** — the motivating case is a quiz students have started, since `sync_quiz_questions()` deletes and re-creates every question, which disconnects existing submissions. Loaded once per run by `load_pinned_resources(repo_path, settings=None)` in `sync.py` (mirrors `load_course_flags`; non-list, non-string entry, or absolute path raises `ValueError` → `die()`; entries are normalized: trimmed, backslashes → `/`, trailing `/` stripped), threaded through `SyncContext.pinned`. An entry pointing *inside* a `quizzes/<name>/` or `question_banks/<name>/` folder that isn't the folder itself or its main file (`<name>.md` / `<name>.toml`) — e.g. a single question file — is also `ValueError` → `die()`: those sync as one unit, so such a pin could only be silently ineffective (the quiz would still sync and still delete/re-create the "pinned" question). `run_sync` validates pins *before* phase 0 so the hard stop happens before anything is applied to Canvas; `run_targeted_sync` and `run_prune` load (and thus validate) them before processing anything as well. Matching is `find_pinned_match()`: exact key or `entry + "/"` prefix. The check (`_skip_if_pinned()`) sits in every upload path — `_sync_content_file`, `_sync_quiz`, `_sync_module`, `_sync_question_banks`, `sync_syllabus`, `_walk_assets`, and the targeted-sync assets branch — **after** the `needs_sync`/`_quiz_needs_sync` staleness gate (an up-to-date pinned resource stays silent, and no Canvas call is made for a pinned skip) and **before** `_canvas_is_newer`. Placement after the staleness gate means the pin wins over `--force-uploads` and explicit `-t`/`-s` targeting by construction (both merely force the gate open). The skip is a **soft warning**: printed inline and accumulated in `ctx.pinned_skips` for `_print_pinned_summary()`, never appended to `ctx.errors`, so the run still succeeds. `check_pinned_resources_coverage()` warns (never errors) about entries matching nothing on disk. `run_prune` also protects pinned orphans in `delete`/`unpublish` modes (counted as "kept"; `manifest` mode is exempt since it never contacts Canvas), and `mv` rewrites pin entries via `compute_pinned_resources_updates()` + `_replace_toml_quoted_string()` (file pins resolve through `path_map`, which includes quiz/qbank inner-file renames; folder pins by prefix against the moved directory) so a rename can't silently unpin a live quiz. `publish` and `import` are unaffected (neither uploads to Canvas). `update --check-as-new-course --ignore-pinned-resources` validates the pins and then runs with an empty `SyncContext.pinned` (see the `--check-as-new-course` section). Not manifest state: the pin list lives only in `course_settings.toml`, so unpinning simply lets the normal mtime staleness check re-upload on the next run.

**Group sets/group categories (`group_categories`, `group_category_id`)**. Canvas's UI says "group set", its API and export XML "group category"; docs and comments say "group set/group category". `group_categories` is a top-level array of names in `course_settings.toml`; `load_group_categories(repo_path, settings=None)` (mirrors `load_pinned_resources`) trims them and raises `ValueError` → `die()` for a non-array value, a non-string or empty entry, or a duplicate. `run_sync` loads it before phase 0 alongside the pins; `run_targeted_sync` loads it before processing anything. The key is in `_NON_METADATA_SETTINGS_KEYS`, so editing it never re-sends course metadata. The names go on `SyncContext.group_categories`.

- **Creation.** In a full run, `_ensure_group_categories(ctx)` runs right after `sync_course_settings()` (phase 0.2). With an empty list it makes no request. Otherwise it fetches `api.get_group_category_ids(course)` once (`{trimmed name: [ids]}`, from `course.get_group_categories()`; a list because Canvas can hold duplicate names), stores it in `ctx.group_category_ids`, and calls `api.create_group_category(course, name)` (`course.create_group_category(name)`, empty set) for each listed name the course lacks, printing `Created group set/group category: …` (`Would create …` in either dry run). It never renames, edits or deletes, and unlisted Canvas entries are ignored. This runs every full run instead of using a section hash, so one deleted on Canvas is recreated; the cost is that one GET. A failed create is warned into `errors` and the name is added to `ctx.group_category_failures`, so files using it fail without retrying the create. The targeted sync does not call `_ensure_group_categories`; the resolver below fetches the map lazily (`ctx.group_category_ids is None`) and creates a listed name on demand.
- **Why IDs are not cached in the manifest.** Resolution already costs one GET per run, not one per file or name, and the fresh list is needed anyway to recreate a deleted group set/group category. A cached ID would go stale when one is deleted or recreated on Canvas, attaching content to a missing set. Assignment group IDs are not cached either.
- **Resolution** (`_resolve_group_category_id(ctx, value, local_key)`): an int (not bool) passes through with no lookup and no listing requirement. A string must be in `ctx.group_categories`, even if Canvas has it (that keeps `--check-as-new-course` exact offline and makes the repo a full description of the course). A listed name missing from the map is created; one with several IDs on Canvas fails with the IDs listed. Every failure is an `ERROR:` in `ctx.errors` and returns `None`. `_upload_discussion` and `_upload_assignment` call it after building their params and **return without any Canvas write** on `None`: skipping only the field (as `assignment_group_id` does) would create a whole-class discussion or individual assignment that Canvas may refuse to convert once students have posted. Link rewriting (and any stub creation for *other* files) has already run by then; a stub of the file itself left by an earlier link stays an empty unpublished stub until a later run succeeds.
- **Sending.** Discussions get a top-level `group_category_id` kwarg to `create_discussion_topic()` / `topic.update()` (not inside the nested `assignment` dict of a graded discussion). Assignments send it in the `assignment` params, as before.
- **Change safeguard** (`capi._guard_group_category`, called by `_do_discussion` / `_do_assignment` only when `group_category_id` is being sent and the item already exists, using the object they already GET): same ID as Canvas's `group_category_id` → the key is dropped from the update, so an unchanged value is never re-sent under student work; Canvas has none → allowed only when `discussion_subentry_count == 0` / `has_submitted_submissions` is false (a missing field counts as "has work"); Canvas has a different one → refused. Refusal raises `capi.GroupCategoryChangeRefused`, which `_upload_discussion` / `_upload_assignment` catch and turn into an `ERROR:` with no manifest record. The re-create-after-404 path is unguarded (a new item has no student work).
- **Absent key.** No `group_category_id` in frontmatter means none is sent, so Canvas keeps whatever it has; un-grouping is done in Canvas.
- **Announcements** need no code: `group_category_id` is not in `ANNOUNCEMENT_SETTABLE_FIELDS`, so the ignored-field warning reports it.
- **`--check-as-new-course`**: `DryRunCanvas.get_group_category_ids` returns the IDs its `create_group_category` fabricated, so listed names resolve after phase 0.2 and unlisted ones fail exactly as in a real run.

Measured on a live course (2026-09-27): listing group categories, `group_category_id` on topic create for ungraded and graded discussions (one call with the nested `assignment`), the topic object's `group_category_id` / `discussion_subentry_count` / `can_unpublish` fields, and group assignments. A graded group discussion's assignment reports `group_category_id = None`; the setting lives on the topic, which is why the discussion safeguard reads the topic. Also measured: creating a group category, adding `group_category_id` to a stub topic created by link rewriting, the safeguard refusing a switch, a re-sync after a student reply keeping the reply, and the unpublish refusal on assignments and discussions with student work. See the archived `group-discussions` OpenSpec change.

### Module file format

Module files differ from content files: they don't have a body that becomes HTML. Instead, the frontmatter holds module attributes and the body is a Markdown list of links to local content files. The order of links defines the order of items in the Canvas module.

```markdown
---
title: "Week 1: Introduction"
published: true
unlock_at: 2025-01-20T00:00:00-05:00
require_sequential_progress: false
---

- [Syllabus](../pages/syllabus.md)
- [Week 1 Lecture Notes](../pages/week1-lecture.md)
- [Week 1 Assignment](../assignments/week1.md)
- [Week 1 Discussion](../discussions/week1-intro.md)
```

The link text becomes the display title of the item within the module. The link target is either:

- A relative path to a local content file (page, assignment, discussion, or quiz)
- An absolute URL (`https://...`) — rendered as a Canvas ExternalUrl module item

**External URL items** with a `target="_blank"` attribute (written as an HTML comment on the same line by the importer) open in a new tab in Canvas:

```markdown
- [Course Website](https://example.com) <!-- target="_blank" windowFeatures="width=800" -->
```

The `target` attribute is mapped to Canvas's `new_tab` boolean; `windowFeatures` is discarded (no Canvas equivalent). External URL items default to `new_tab: true` (opens in a new window); add `<!-- target="_self" -->` to embed in an iframe instead.

**Section sub-headers** within a module (Canvas calls these `SubHeader` items) can be written two ways:

1. A `## heading` line becomes a SubHeader at **indent 0**. These stand out visually in both the Markdown source and Canvas.
2. A **plain-text list item** (a bullet with no link) becomes a SubHeader starting at **indent 1**. Nesting with leading spaces increases the indent level (2 spaces per level, same as link items).

```markdown
---
title: "Week 1: Introduction"
published: true
---

## Readings                                         <!-- SubHeader indent 0 -->

- [Week 1 Lecture Notes](../pages/week1-lecture.md)

## Work                                             <!-- SubHeader indent 0 -->

- [Week 1 Assignment](../assignments/week1.md)
- [Week 1 Discussion](../discussions/week1-intro.md)
- Please read the instructions carefully            <!-- SubHeader indent 1 -->
  - And bring your textbook                         <!-- SubHeader indent 2 -->
```

**Item paths:** `_resolve_item_href()` resolves a content item's link. The path as written wins when that file exists; otherwise `<path with spaces>`, percent-encoding (`My%20Page.md`) and a `#fragment`/`?query` suffix are accepted, the same forms that work in page bodies. A link that resolves outside the course repo prints a warning and the item is skipped (it used to raise `ValueError` and stop the run). `quiz.split_quiz_body()` accepts a percent-encoded question path the same way.

**Item indentation:** Leading spaces on list items control the Canvas module item `indent` parameter (0-5). Every 2 spaces = 1 indent level. `parse_module_body()` captures this from the Markdown and stores it as an `"indent"` key on each item dict. `add_module_item()` passes it through to `module.create_module_item()`. Values exceeding Canvas's maximum of 5 are clamped with a warning. `## headings` always get indent 0; plain-text list items start at indent 1. For the publish website, `render_module_overview()` renders indent-0 SubHeaders as `## headings` and indented SubHeaders as bold `<li>` elements.

**Link text with brackets:** `_MODULE_LINK_RE`, `quiz._QUIZ_LINK_RE` and `convert._SNIPPET_LINK_RE` build their link-text group from `links.LINK_TEXT`, which accepts one level of balanced brackets and backslash escapes. Before this they used `[^\]]+`, so a title like `Part 1 [beginning of the quarter]` failed the link match and fell through to `_MODULE_PLAIN_LIST_RE`, silently becoming a SubHeader that displayed the raw Markdown. `parse_module_body()` now prints a warning when a plain list item still looks like a link (`_MODULE_LINKLIKE_RE`). No format-version bump: the only files read differently are ones the old parser mangled.

**Same-name guard on creation:** When `_sync_module()` has no manifest entry for the file, it calls `api.find_module_ids_named(course, title)` (casefolded, stripped — the same index `get_module_ids_by_name()` builds for `module_order.toml`) before creating anything. Any match means Canvas already has a module the manifest doesn't link to this file (left over from a course copy, or an entry lost from a gitignored manifest). The module is then not synced: an `ERROR` line is printed and the message goes into `ctx.errors` for the end-of-run summary, suggesting a rename or `fix-manifest --force-pair <key>=<first id> --apply`. The dry-run API returns `[]` (the simulated course is empty). The two other creation paths have the same guard, with the same advice (`_module_name_taken_reason()`). (1) `create_or_update_module()` re-creating a module that was deleted on Canvas raises `capi.ModuleNameTaken` when another Canvas module has the title; `_sync_module()` reports it and does not sync the module. (2) The stub creator (`_make_stub_creator()`) titles a module stub from the module file's frontmatter `title` (`_module_file_title()`; the filename-derived title is the fallback) and raises `link_rewrite.StubRefused` when Canvas already has a module with that title. `rewrite_links()` turns `StubRefused` into an entry in `errors`, so the file that holds the link is not uploaded and stays stale until the module file is paired or renamed.

**Synchronisation notes:**

- All content files linked from a module must already exist in Canvas (i.e., have entries in the manifest) before the module can be synced. The tool should sync content first, modules second.
- Canvas modules hold a flat ordered list of items. The tool syncs this by comparing the desired item list (derived from the Markdown) against the current Canvas module items and adding, removing, or reordering as needed.
- The manifest tracks both the module's Canvas ID and the Canvas item IDs within it (needed to reorder or delete individual items).
- If any item cannot be added (e.g., its file was never synced so it has no manifest entry), the module's manifest entry is written **without** `last_synced` (`record(..., mark_synced=False)`) — the Canvas ID is kept so the next run updates the same module instead of duplicating it, but the module stays stale and is retried on the next `update`.
- **Module publish state is module-only:** `create_or_update_module()` adds `skip_content_tags: true` to any module edit that sets `published` (the follow-up publish edit after a create as well), and `prune`'s unpublish of an orphaned module does the same. Without it Canvas cascades the change to every item and its underlying content (see the next bullet), which made a module's `published: false` override its content's `published: true` and also unpublished content shared with other modules. With it, a module file's `published` changes only the module; content follows its own frontmatter and ExternalUrl/SubHeader items follow their `<!-- published -->` comment. An earlier version warned about "published content in an unpublished module" (`_warn_module_publish_conflicts`, `ctx.publish_conflicts`); that warning was removed with the cascade. Students can still reach published content in an unpublished module by URL, which is intended. No format-version bump: module files are parsed the same way and need no migration; only the Canvas-side effect changed. Content that an older version unpublished through the cascade stays unpublished until its file is re-uploaded (`--force-uploads`).
- **Module publish API behavior (measured in the sandbox course 2026-10-04):** the single-module edit `PUT /courses/:id/modules/:module_id` with `module[published]` cascades in both directions: `false` unpublishes the module's items and their underlying content, and `true` publishes them all, including content whose own frontmatter says `published: false`. The cascade only touches items that exist at the time of the edit; `_sync_module()` edits the module before it clears and re-creates the items, so re-created items take their state from the content (or, for ExternalUrl, from the follow-up PUT). Adding `module[skip_content_tags]=true` to the same edit changes only the module and leaves items and content alone, the API equivalent of the web UI's "Publish/Unpublish module only". The documented bulk endpoint `PUT /courses/:id/modules` with `module_ids[]`, `event=publish|unpublish` and `skip_content_tags=true` does the same and returned `{"completed": [ids], "progress": null}`. `create_or_update_module()` and prune use the single-module edit form.

### Manifest file (`.manifest-<config stem>.toml`)

The tool maintains a manifest in the course repo that maps local file paths to their Canvas IDs. The tool reads this file to decide whether to create or update, and writes to it after each successful publish.

**One manifest per `canvas.toml`.** The file name is derived from the config in use (`manifest.manifest_name_for(config_path)`): `course_settings/canvas.toml` → `.manifest-canvas.toml`, `course_settings/canvas-sec-a.toml` → `.manifest-canvas-sec-a.toml`. `Config.config_path` carries the path `config.load()` read, and `run_sync`/`run_targeted_sync`/`run_prune` derive the manifest path from it, so pointing `--config` at a second course (another section, a sandbox) keeps two independent sets of Canvas IDs and `last_synced` times in one repo. `find-canvas-orphans` takes `--config` too but reads no manifest; `publish` and `import` touch none.

**Stored course (`_canvas_course`).** The manifest name tracks the config file, not the course inside it, so editing `course_id` in `canvas.toml` silently keeps every old Canvas ID (observed: 83 assets uploaded to a Spring course kept their Spring ids after `canvas.toml` moved to Fall, so they were never uploaded to Fall and 24 pages kept linking to the Spring copies). The manifest therefore holds a reserved entry `manifest.COURSE_KEY = "_canvas_course"` with `canvas_type = "course_identity"` (`COURSE_TYPE`), `base_url`, `course_id`, `course_name`, `recorded_at`. Helpers in `manifest.py`: `is_reserved_key` (covers this entry and the format stamp below), `get_course_identity`, `set_course_identity` (writes and flushes), `same_course` (base_url compared case-insensitively without trailing slash), `has_content_entries`. Every place that walks the whole manifest skips reserved entries with `is_reserved_key`: `run_prune`, `clean_manifest` (`check_entries`, `plan_invalidate_all`), `pair_manifest._claimed`, `course_guard`, `has_content_entries`, and `mv.compute_manifest_updates` (which passes them through unchanged); `_phase_due_dates` ignores them (no `resolved_dates`).

`course_guard.check_course(manifest_path, config, course_name, assume_yes, confirm, interactive, noop)` is called from `cli._guard_course` after `get_course()` in `update` (full and `-t`/`-s`, with `noop=True` under `--noop`) and `prune --delete/--unpublish`; not in `update --check-as-new-course` or `prune --manifest-only` (no Canvas contact). It lives in the CLI layer, so `run_sync` and friends (and their tests) are unaffected. Outcomes (every prompt defaults to no; the CLI has already printed the repo, course id, base URL and course name, which is what the person is being asked to check):

- same course → return, silently;
- nothing stored → explain (first sync, or a manifest from an older version) and ask before recording. Both cases ask, so a wrong `course_id` on a first sync is caught before anything is uploaded;
- different course stored → print recorded vs requested plus the entry count and the duplicate-content warning, ask, and on yes hand the manifest to `clean_manifest.plan_invalidate_all` + `apply_clean`, which drops every entry and records the new course. The run then continues into the sync, which re-creates the content in the new course. Invalidating without asking Canvas is sound because Canvas object ids are unique per object: nothing in the new course can hold an id recorded against the old one, so a listing could only confirm that every entry is dead.

With `noop` nothing is asked or written: same course returns, nothing stored prints the explanation plus a "--noop: update would ask to record ..." line and returns, and a different course prints the explanation and raises `CourseGuardError` ("--noop stopped ..."), since that almost always means `canvas.toml` is wrong.

`assume_yes` answers any of these; with `interactive()` false and no `assume_yes`, `CourseGuardError` names `--yes`. Declining also raises it. The CLI turns `CourseGuardError` into `die()`. `check_course` calls `check_repo_format` on `manifest_path.parent` before loading the manifest, because the guard can write the manifest and must not do so for a repo in the wrong format.

**Format stamp (`_repo_format`).** A second reserved entry, `manifest.FORMAT_KEY = "_repo_format"`, holds `{ format_version = N }`, the repo format version the manifest was written in. `manifest.load()` of a nonexistent path returns a dict that already contains the stamp at `FORMAT_VERSION`, and `manifest.flush()` adds it to any dict that lacks it, so every manifest the tool writes is stamped. A manifest with no stamp is version 0.

**Legacy manifest:** repos written before per-config manifests have a single `.canvas-manifest.toml`. Migration 0 -> 1 (`repo_format._migrate_0_to_1`) renames it to `.manifest-canvas.toml` when that name is free, and warns and leaves it when both exist. Nothing else renames it: `manifest.migrate_legacy_manifest()` was removed and the callers use `manifest_path_for()`. `ignore.py` still ignores both `.manifest-*.toml` and the legacy name, so no manifest is ever treated as uploadable content.

Manifests are local: they record the Canvas IDs of one Canvas course and must never be committed. `import` writes `.manifest-*.toml` into the repo's default `.gitignore`.

```toml
# .manifest-canvas.toml — local; never commit this file

[_repo_format]
format_version = 1

["pages/syllabus.md"]
canvas_id = 11111
canvas_type = "page"
last_synced = "2025-02-01T10:00:00"

["assignments/week1.md"]
canvas_id = 98765
canvas_type = "assignment"
last_synced = "2025-02-01T10:01:00"

# flags_used records the [course_flags] values in effect at this file's last
# successful sync — every flag the file references directly or via any snippet
# it includes. Omitted entirely for files that reference no flags. See
# "Course flags (conditional content)" below.
["assignments/week1.md".flags_used]
in_person_class = true

# resolved_dates caches the symbolic resolution of this item's due_dates entry
# as of its last successful date application (concrete date / "NONE" / "KEEP";
# all three keys always present). Omitted when no due_dates entry matches. The
# every-run dates pass skips items whose fresh resolution equals this cache.
# See "due_dates resolved-value caching" above.
["assignments/week1.md".resolved_dates]
due_at = "2025-02-01T23:59:00-05:00"
unlock_at = "NONE"
lock_at = "KEEP"

# dates_used records each date placeholder the file's body (and its snippets;
# for a quiz, its description and every question file) resolved at its last
# successful upload: the entry name, the type filter used ("" for none), the
# field, the explicit format ("" = the course default, re-read every run) and
# the text produced. Omitted for files without placeholders. See "Date
# placeholders" below.
[["assignments/week1.md".dates_used]]
item = "Week 1 Problem Set"
type = "assignment"
field = "due_at"
format = ""
text = "Monday, October 5 by 11:59 PM"

# section_hashes (settings entry only) caches each course_settings.toml
# section's content hash as of its last successful application; only sections
# whose hash changed are re-applied. See "Section-level change detection" above.
["course_settings/course_settings.toml"]
canvas_id = 0
canvas_type = "course_settings"
last_synced = "2025-02-01T10:00:30"

["course_settings/course_settings.toml".section_hashes]
metadata = "9f2b4c1a0d3e5f67"
grading_standards = "e3b0c44298fc1c14"
assignment_groups = "a1b2c3d4e5f60718"
late_policy = "0123456789abcdef"
default_post_policy = "fedcba9876543210"
tab_configuration = "00112233445566aa"
dashboard_image = "bb4455667788ccdd"
front_page = "5566778899aabbcc"

# rubric_hashes (rubrics entry only) caches each [[rubrics]] table's content
# hash, keyed by title, as of its last successful upload; only rubrics whose
# hash changed are re-sent. See "Rubric-level change detection" above.
["course_settings/rubrics.toml"]
canvas_id = 0
canvas_type = "rubrics"
last_synced = "2025-02-01T10:00:35"

["course_settings/rubrics.toml".rubric_hashes]
"Essay Rubric" = "1a2b3c4d5e6f7081"
"Lab Rubric" = "8899aabbccddeeff"

["modules/week-1.md"]
canvas_id = 55555
canvas_type = "module"
last_synced = "2025-02-01T10:02:00"
# canvas_item_ids maps each linked file path to its Canvas module item ID
# (needed to reorder or delete individual items within the module)
canvas_item_ids = {"pages/syllabus.md" = 201, "assignments/week1.md" = 202}
# flags_used and dates_used are recorded for modules as for content files
```

Source Markdown files stay clean — no tool-written fields mixed in with author-written frontmatter. On first publish the tool creates the item, records the Canvas ID in the manifest, and writes the updated manifest back to disk. On subsequent runs it looks up the Canvas ID from the manifest and updates the existing item.

**Error-retry semantics:** `last_synced` is only stamped on a fully successful upload — every "Skipping upload due to errors" path returns before `manifest.record()`, so an errored file stays stale and is retried on the next `update`. Partial cases use `record(..., mark_synced=False)`, which records the `canvas_id` (so the next run updates rather than duplicates) but omits `last_synced`, leaving the entry stale for retry: a module some of whose items could not be added (`_sync_module()`), and `course_settings.toml` when any settings section failed (the succeeded sections' hashes *are* recorded, so the retry re-runs only the failed ones). Similarly, an item whose due-date update Canvas rejected keeps its `resolved_dates` cache un-advanced, so the dates pass retries it every run until fixed.

## Snippets (`snippets/` directory)

A `snippets/` directory at the repo root holds reusable Markdown fragments. Content files include a snippet using a **normal Markdown link** whose target path resolves into `snippets/`. The preprocessor detects these links and replaces the entire `[text](path)` token with the raw Markdown content of the snippet file, before Pandoc ever runs. Students see the rendered content inline — not a hyperlink.

Example use case: `snippets/office-hours.md` contains your current office hours. Reference it from a dozen pages; update once, re-sync, and the change propagates everywhere.

**Include syntax — standard Markdown links:**

```markdown
[My Office Hours](../snippets/office-hours.md)
```

Any link whose resolved path falls inside the `snippets/` directory triggers inclusion. The link text is discarded and replaced by the snippet's Markdown content.

A snippet containing a single sentence or phrase pastes in cleanly mid-sentence — Markdown treats a single embedded newline as a space. A snippet containing block-level elements (headings, blank lines between paragraphs, lists, code blocks) will break out of any surrounding sentence, so those should be placed as standalone blocks in the including file. The snippet's content determines where it can sensibly be used.

Markdown editors render the include as a normal clickable link, making it easy to navigate to the snippet source to see what will be inlined.

**Behaviour:**

- Substitution happens before Pandoc, so snippet Markdown (headings, lists, etc.) renders naturally as HTML
- Snippet files contain only Markdown body content — no frontmatter
- Snippets are never uploaded to Canvas and have no manifest entries
- **Snippets can include snippets** (format version 4), in block or inline form. `preprocess_snippets` is recursive: `_expand_text(text, file, chain)` expands the refs in `text` relative to `file`; `_load_snippet` reads a snippet, applies the course flags, and calls `_expand_text` on its content with the snippet as `file` before returning it, and `_replace` then rebases the (fully expanded) content onto the file it is pasted into. Rebasing therefore composes level by level: an inner snippet's links are first rebased onto the outer snippet, and the outer snippet's pasted text (inner links included) is then rebased onto the includer. `MAX_SNIPPET_DEPTH = 10`: a reference that would open an 11th level is left unexpanded and reported (naming the top-level file and the chain), which is what stops a snippet that includes itself; the error goes through `errors`, so the includer is not uploaded. A candidate ref is skipped unless `links.is_relative_path_url` accepts it (no scheme, `#`, `/`, `$`, or newline); block refs have their title and `<>` stripped first. The old one-level "nested include not supported" check is gone; it misreported `https:`, `mailto:` and `#anchor` links as nested includes because it resolved every link in the snippet. The newline rule matters for passive probes that run without flags: an inline snippet whose `#if` lines are not evaluated pastes multi-line text into a link, which must not be read as a path.
- **Links inside a snippet are relative to the snippet file** (format version 4). `_replace` in `preprocess_snippets` rebases the pasted text onto the including file with `links.transform_links(content, snippet_dir, includer_dir, {}, rewrite_inline_snippets=False, on_escape=..., url_map=...)`, applied outside fenced code. The forms, and what is skipped (scheme URLs, `#`/`/` links, `$` links), are the ones `mv` rewrites; the shared function lives in `links.py`. The `url_map` callback keeps a link verbatim when it already names the same file from both folders (an includer at the snippet's depth), so such files see no diff. A link that resolves outside the repo from the snippet's folder calls `on_escape`, which records an error through `warn(msg, errors)`: in `sync` that skips the includer's upload (any error added during expansion does), `--check-as-new-course` and `--noop` exit 1, and `publish` stops. The includer folder is `source_file.resolve()` relative to `snippets_dir.parent`; an includer outside the repo gets no rebasing. Inline `$...$` content is never rebased (inline refs inside a snippet are expanded relative to that snippet, see the previous bullet). After rebasing, `link_rewrite` (which resolves against the including file) needs no change, and every consumer of `preprocess_snippets` (`sync` content/probes/targeted BFS, `quiz.py`, `publish` staging and reachability, `local_orphans`, `cp`) sees the same links.
- Links inside a snippet that point to content files (pages, assignments, etc.) are then treated normally by the post-Pandoc link-rewriting step — they will be rewritten to Canvas URLs just like any other link
- **Editing a snippet automatically re-syncs files that include it, on the next full `update`/`publish` run.** See [Snippet dependency staleness](#snippet-dependency-staleness) below for how.
- **The course-reference snippet** (format version 8). `convert.COURSE_REFERENCE_RELPATH` (`inline/CANVAS_COURSE_REFERENCE.md` under the snippets dir, compared as a resolved path, so a file with that name elsewhere is ordinary) is intercepted in `_load_snippet` after the existence and depth checks and before the file is read normally: `course_reference_url(path, course_id)` returns the stripped first line, with a `/` added (and a warning printed once per path per process, tracked in the module-level `_warned_no_slash`) when missing, plus `course_id`. Course flags and nested refs are not applied to it, and it applies to block refs as well as inline ones. `preprocess_snippets`, `quiz.parse_quiz_file` and `quiz.parse_question_file` take `course_id: int | None = None`. `sync` passes `ctx.course_id` (the config's) wherever the result is uploaded: syllabus, content files, module bodies, quizzes and bank questions. The passive probes (module staleness, targeted-sync BFS), `local_orphans` and `publish.collect_reachable` only look for local links and pass nothing, so they see the URL without an ID. `publish.stage` passes `config.course_id` when a canvas.toml was loaded and has a nonzero `course_id` (`_flags_config` loads with `require_course=False`, which gives 0 when the key is absent), and otherwise prints a warning if the snippet exists. `COURSE_REFERENCE_COMMENT` is the text `import` (`_write_canvas_course_reference_snippet`, which strips the trailing digits from `https://<domain>/courses/<id>`) and migration 7 -> 8 write after the URL line. It deliberately contains no `$...$` or `[..](..)` reference, because the `mv` link rewriter and the snippet scanners read the whole file.

### Frontmatter snippets (`PASTE_SNIPPET_INTO_FRONTMATTER`)

The body-content snippet mechanism above can't reach into a file's YAML frontmatter — `parse_frontmatter()` splits the frontmatter block off and parses it before `preprocess_snippets()` ever sees the body, so a `[text](path)` link living inside the YAML block would just be plain text. `expand_frontmatter_snippets()` (`convert.py`) closes that gap with a separate, special-cased mechanism for **merging shared frontmatter values** (e.g. `points_possible`, `rubric` shared by every "worksheet" assignment) rather than reusing body text.

**Syntax:**

```markdown
---
title: "Worksheet 1"
canvas_type: assignment
---
[PASTE_SNIPPET_INTO_FRONTMATTER](../snippets/worksheet-defaults.md)
[PASTE_SNIPPET_INTO_FRONTMATTER](../snippets/another-snippet.md)

Do the worksheet...
```

The link text must be the literal string `PASTE_SNIPPET_INTO_FRONTMATTER` — this is what makes the reference visually distinct from a normal link, and (unlike a bare YAML key) it's clickable in VS Code, since VS Code's Markdown link provider only recognizes `[text](path)` inside the parsed body, never inside frontmatter (the frontmatter block is consumed as a single opaque token before inline parsing runs).

**Resolution algorithm** (`expand_frontmatter_snippets()`):

1. Scan the body line by line from the top. Blank/whitespace-only lines are skipped without stopping the scan.
2. If the first non-blank line isn't a `PASTE_SNIPPET_INTO_FRONTMATTER` link, the body and frontmatter are returned completely unchanged (no marker mode at all — this is a cheap lookahead so ordinary files pay no cost and are never mutated).
3. Otherwise, keep consuming `PASTE_SNIPPET_INTO_FRONTMATTER` lines (and blank lines between them) until hitting the first line that is neither. That line, and everything after it, becomes the returned body.
4. Each referenced file is loaded relative to the *including* file (same convention as body snippets) and validated to resolve inside `snippets_dir` (same path-escape guard as `preprocess_snippets`).
5. Each referenced file's content is parsed with `yaml.safe_load()` — it must be a YAML mapping, not Markdown prose. An error is reported (and that reference skipped) if the path escapes `snippets/`, the file is missing, the YAML is malformed, or it doesn't parse to a mapping.
6. Matched snippets are merged into a `defaults` dict in order — later references override earlier ones for shared keys.
7. The final frontmatter is `{**defaults, **frontmatter}` — the file's own frontmatter always wins over snippet values, so a single file can override one or two fields from a shared default without losing the rest.

**Call sites:** wired in everywhere frontmatter is parsed for actual content sync — `_sync_content_file()` (pages/assignments/discussions) and the module sync path in `sync.py`, plus `parse_quiz_file()` and `parse_question_file()` in `quiz.py` (so quiz-level settings like `time_limit`, or per-question settings like `question_type`/`points_possible`, can be shared across a question bank too). It always runs *before* `preprocess_snippets()`, since the latter only needs to see the real Markdown body.

`publish.py`'s `stage_content_markdown()` (pages/assignments/discussions in the static site) also calls `expand_frontmatter_snippets()` before `preprocess_snippets()`, for the same reason. Skipping it there was a bug: `preprocess_snippets()`'s block-snippet regex (`[text](path)`) matches the `PASTE_SNIPPET_INTO_FRONTMATTER` marker too, so without the frontmatter pass running first, the marker got treated as an ordinary body snippet include and the *raw YAML* of the referenced snippet was spliced straight into the published page body.

**Differences from centralized `due_dates`:** `due_dates` (in `course_settings/course_settings.toml`) is for fields that are mostly *unique per item* but worth reviewing in one place, matched by title. `PASTE_SNIPPET_INTO_FRONTMATTER` is for fields that should be *identical* across many files — edit the snippet once, and every file that references it picks up the change on its next full `update`/`publish` run (see below).

### Snippet dependency staleness

Editing a snippet file (body or frontmatter form) automatically marks every file that references it as stale, without `--force-uploads` or `touch`. No new manifest bookkeeping is involved — `last_synced` is never rewritten, and snippets still have no manifest entries of their own.

**Mechanism:**

- `find_referenced_snippets(text, source_file, snippets_dir)` (`convert.py`) is a passive discovery pass: it reuses `_INLINE_SNIPPET_RE` and `_SNIPPET_LINK_RE` (the same regexes `preprocess_snippets` uses) to resolve every `$path.md$` / `[text](path)` candidate in `text` to an absolute path, keeping the ones that land inside `snippets_dir` and exist, and recursing into each snippet it finds (refs resolved from that snippet's folder, a visited set stopping cycles), so a page is stale when any snippet at any depth below it changes; `_flags_used_for` and `cp` get nested snippets the same way. Since `PASTE_SNIPPET_INTO_FRONTMATTER` is just `[text](path)` syntax, it's caught automatically — no separate handling needed. Unlike `preprocess_snippets`/`expand_frontmatter_snippets`, it never reports errors; it's just a staleness probe.
- `manifest.needs_sync()` gained an optional `extra_mtime_paths: Callable[[], Iterable[Path]] | None` parameter. It's a zero-arg *callable*, not a plain list, so the (file-reading) work of resolving referenced snippets is only done when the file's own mtime didn't already settle the staleness question — most files that need syncing for the usual reason never pay the extra cost.
- `sync.py`'s `_file_referenced_snippets(path, snippets_dir)` reads a file, parses its frontmatter (swallowing `yaml.YAMLError` — if the file does need a real sync, its normal processing path reports the error properly), and delegates to `find_referenced_snippets()` on the body.
- Every staleness check that gates a real sync passes this in: `_sync_content_file()` and `_sync_module()` call `manifest_lib.needs_sync(..., extra_mtime_paths=lambda: _file_referenced_snippets(...))`; `_quiz_needs_sync()` folds snippets referenced by the quiz file *and* every question file into its existing mtime comparison; `_sync_question_banks()` does the same via `_question_files_referenced_snippets()`, unioning snippet references across all question files in a bank.

**Scope:** covers pages, assignments, discussions, modules, quiz-level files, question files, and question banks. **Targeted syncs (`-s`/`-t`) are intentionally excluded** — they only ever call the per-file sync functions for files already in their explicit/BFS-derived target set, so this logic never causes a narrow `-s` run to reach outside the files you named. If a snippet shared by two files changes and you `-s` one of them, only that one re-syncs; the other picks up the change on the next full `update`/`publish`.

**Out of scope:** snippet deletion or rename gets no special handling — a file referencing a now-missing snippet still surfaces the existing "snippet not found" error the next time it's actually processed. `_sync_question_banks()` also still doesn't compare individual question file mtimes against the bank's own `last_synced` for non-snippet edits (a pre-existing gap, unrelated to snippets — see TODO.md).

**Not supported:** nested includes (a frontmatter snippet referencing another snippet) — snippet files are parsed as flat YAML, so there is no recursive expansion to support in the first place.

## Date placeholders (`replace_date_with`)

`[TEXT]{.replace_date_with item="..." type=... field=... format="..."}` in a body or a module file is replaced with a date from `due_dates`. Module: `date_placeholders.py`. User-facing rules are in README "Quoting due dates in text".

**Where in the pipeline.** Expansion works on Markdown, after `preprocess_snippets` (so a placeholder inside a snippet resolves for the including file) and before Pandoc. This was chosen over substituting in Pandoc's HTML (`<span class="replace_date_with" data-item=...>`) because `publish` has no HTML stage, and one function now serves `update`, `publish`, `generate-due-dates` and `cp`. Call sites: `_sync_content_file`, `sync_syllabus`, `parse_quiz_file` / `parse_question_file` (`dates=` / `dates_used=` params; `_sync_quiz` passes the run context for the description, which `parse_quiz_file` narrows to the quiz's own entry from its frontmatter title, and a `for_file(title, "quiz")` context for each question; `_sync_question_banks` passes the plain run context, for validation only), `_sync_module`, `publish.stage_content_markdown` and `publish.render_module_overview`. Not expanded: frontmatter.

**Module files.** `_sync_module` expands after `preprocess_snippets` and before `parse_module_body`, on the whole body, so a placeholder works in a `##` heading, a plain list line (text SubHeader) or a link's text (`links.LINK_TEXT` accepts the one level of brackets a span adds, so the passive probes that parse the unexpanded body still see the link). A module has no own entry (`own=(None, None)`), so `item` is required. `expand(..., escape=False)` inserts the date unescaped, because item titles go to Canvas verbatim and are never Markdown-rendered; `render_module_overview` does the same, after conditionals and `preprocess_snippets` (so in `publish`, as in `update`, a module item URL or a placeholder can come from a snippet the module file includes; `collect_reachable` expands snippets in module files too, before it parses the items). `_sync_module` passes `extra_stale=_dates_stale(ctx)` to `needs_sync` and records `dates_used` through `_tracking`, like content files. A module with a placeholder error prints `Skipping upload due to errors` before any Canvas call. `iter_sources` yields `modules/*.md` with no own entry, so `generate-due-dates` checks them; `cp` already scanned every copied `.md`.

**Matching.** `_SPAN_RE` matches `[TEXT]{ATTRS}` with no brackets in `TEXT` and no braces or newline in `ATTRS`; the span is a placeholder when `ATTRS` has the `.replace_date_with` class token. A nested span like `[**by [x]{.replace_date_with}**]{style=...}` works because the regex cannot match the outer span (it contains `[`) and finds the inner one; only the inner is replaced. `_outside_code` skips fenced blocks (`split_fenced_segments`) and inline code spans. `parse_attributes` reads Pandoc attribute syntax (`.class`, `#id`, `key=bare|"double"|'single'`); any other class, an id, an unknown or repeated key, a bad `field`/`type`, or an empty `item`/`format` is a `PlaceholderError`. A span the regex could not match (brackets in its text, attributes over several lines) is caught by `_LEFTOVER_MD_RE` on the text with matched spans removed, and as a last resort by `check_leftovers_html` on the converted HTML in the content and syllabus paths. The inserted date is Markdown-escaped (`\ ` * _ [ ]`), the characters both Pandoc and Python-Markdown (MkDocs) accept escaped.

**Resolution.** `DatePlaceholderContext(due_dates, default_format, own_title, own_type)`. `SyncContext.date_context` builds it from `ctx.due_dates` (already filtered by `filter_due_dates_by_flags`, the list the dates pass uses) and `ctx.date_format` (`load_date_format`, a non-string value raises `ValueError`, which the CLI reports like other configuration errors). `own_entry(canvas_type, title)` gives the own title/type for assignments, discussions and quizzes, `None` otherwise. `find_entry` matches `name` exactly and, when a type filter is given, ordinary entries with that type or none (a virtual entry names no content, so a type filter never matches it; `cp._warn_unresolvable_placeholders` applies the same rule); zero or several matches are errors, with a separate message when every match is virtual (two virtual entries share a name and `only_if` did not leave one). This differs from `find_due_date_override`, which takes the first match; an ambiguity the dates pass silently resolves is an error here. Values are parsed with `datetime.fromisoformat` (TOML datetimes and dates are accepted too); sentinels, empty and missing values are errors. `due_at` of an entry that has `reply_to_others_due_at` and no `due_at` (a checkpointed discussion) reads `reply_to_others_due_at`. `format_date` substitutes `%-d %-m %-H %-I %-M %-j` itself before `strftime`, because `%-` is a glibc/BSD extension Windows lacks. No time-zone conversion: the stored offset is kept.

**Virtual due_dates entries.** An entry with `virtual = true` names a date that belongs to no content (`sync.is_virtual_entry`). Placeholders resolve against it like any entry, which is its purpose; nothing that talks to Canvas sees it: `find_due_date_override` skips it (covering the dates pass `_apply_due_dates_only`, the full-upload paths for assignments, discussions and quizzes, and `list-titles`), and `_check_due_dates_coverage` skips it in the "did not match any content file" loop. Since a virtual entry never matches content, it never gets a `resolved_dates` cache, so deleting one prints no "was removed" notice. A changed virtual date reaches Canvas only through the files that quote it, by the usual `dates_used` staleness.

`sync.check_virtual_due_dates(due_dates, repo_path, matcher)` validates the raw list (before `only_if`, so an entry dormant in this run is still checked) and raises one `ValueError` listing every problem: a non-bool `virtual`; `type`, `unlock_at` or `lock_at` on a virtual entry (`_NOT_FOR_VIRTUAL_ENTRY`); a `due_at` that is missing, empty, a sentinel or not ISO (`_is_date_value`; TOML date and datetime values pass); a name shared with an ordinary entry; a name equal to the title of gradeable content not excluded by `.canvasignore` (`iter_gradeable_content` plus frontmatter, the same scan as the coverage check, skipped when no entry is virtual). Two virtual entries may share a name, for per-section `only_if` variants. Callers: the `update` CLI before `get_course()` (so the run stops before any Canvas request; it reports with `die(str(e))`), `run_sync` and `run_targeted_sync` again right after the format check and before `_setup_mode` (for library callers and tests; with virtual entries present the content frontmatter is read once more), `collect_title_items` (`list-titles`), `publish.run_publish` before staging, and `generate_due_dates.plan_generation`.

**Errors.** `expand` reports each failure through `convert.warn` as `ERROR: <file>: date placeholder <span>: <reason>` and leaves the span. `sync._expand_dates` compares the error count and returns `None`, and the caller prints `Skipping upload due to errors` before anything is recorded, so the entry stays stale and the error repeats. In quizzes the parse-error count check that already follows `parse_quiz_file` and the per-question checks cover it.

**Staleness (`dates_used`).** `expand` returns one record per distinct placeholder: `{item, type, field, format, text}`, where `item`/`type` are the resolved name and type filter (so a placeholder without `item` is recorded under the own title), and `format` is `""` when the default was used so a change to `replace_date_with_format` is seen. `sync._tracking(flags_used, dates_used)` builds the per-file manifest extras; the upload functions take that dict (`tracking`) instead of the former `flags_used` argument. `manifest.needs_sync` and `sync._quiz_needs_sync` gained `extra_stale`, a callable given the entry; `sync._dates_stale(ctx)` returns one that re-renders each record (`first_stale_reason`) and reports the first whose text differs or that no longer resolves (printed in verbose mode). `manifest.py` stays free of placeholder knowledge this way. A re-upload caused this way passes `_canvas_is_newer`'s comparison with `last_synced` (see `--force-overwrite`). `mv` re-keys entries wholesale, so `dates_used` moves with them.

**Checking without uploading.** `date_placeholders.problems(text, ctx, source_desc)` returns messages instead of printing; `iter_sources(repo, matcher)` lists every file whose body is expanded with its own title/type (content folders, module files, the syllabus, quiz files and their question files with the quiz's title, question-bank questions); `check_repo` expands snippets (output silenced, since snippet errors are `update`'s to report; conditionals not applied, so every branch is checked) and collects problems. Used by `generate-due-dates`; `cp` uses `find_placeholders` directly.

## Course flags (conditional content)

Boolean flags in the optional `[course_flags]` table of `course_settings.toml` gate regions of Markdown body content via C-preprocessor-style HTML-comment directives (`<!-- #if flag -->` / `#elif` / `#else` / `#endif`, each alone on its own line). Implemented in `conditionals.py`; the original design rationale (including settled decisions and future work) is in `DESIGN-course-flags.md`.

**Per-config overrides (`[course_flags]` in `canvas.toml`):** a `canvas.toml` may carry its own `[course_flags]` table. `config.load()` validates it with `validate_course_flags(table, source)` — the same function `load_course_flags()` uses for `course_settings.toml`, so both files enforce the same name/boolean rules and the error names the offending file — and stores it on `Config.course_flags`. `sync.load_course_flags(repo_path, settings=None, config=None)` then starts from the `course_settings.toml` table and `dict.update()`s the config's on top: same-named flag → the `canvas.toml` value wins, flags in only one file are kept (union). This is what makes `--config` a per-section switch: flags reach `#if`, `published_if` and due_dates `only_if`, so one repo can drive sections that differ in text, publish state and dates while sharing the rest of `course_settings.toml` (course name, grading standards, assignment groups, late policy, tabs — none of which can vary per config). Because each config also has its own manifest, the `flags_used` values recorded per file are per section and flipping between sections never forces a re-sync of the other one. When the config contributes any flags, `load_course_flags()` prints a `Flags:` line naming the file and, if any override changed a value, a second line listing the shadowed names. `publish` and `list-titles` take `--config` for the flags alone: `cli._flags_config()` loads it with `require_token=False, require_course=False` (an explicit `--config` must exist; the default `<repo>/course_settings/canvas.toml` is optional), and `run_publish`/`stage` thread it into `load_course_flags`. `mv` and `find-local-orphans` need no flags.

**Module surface (`conditionals.py`):**

- `apply_conditionals(text, flags, source_desc, errors=None, *, quiet=False) -> str | None` — evaluates directives, returns the filtered text, or `None` if any directive error occurred (caller must skip the file). Errors are reported through the usual `warn(msg, errors)` convention; `quiet=True` suppresses reporting for passive probes (used by `publish.collect_reachable`, which must not double-report errors that staging will report anyway). Directive lines and false-branch lines are removed **entirely** (no blank line left behind — that's what keeps a conditional list item inside one tight list).
- `find_referenced_flags(text) -> set[str]` — lexical probe: every flag name in any directive, any branch, taken or not. Never errors (malformed directives contribute nothing); the flag-usage analogue of `find_referenced_snippets()`.

**Parsing rules:** only a line that is *nothing but* an HTML comment is considered, and only when its content starts with `#` followed by one of the four keywords or the five reserved misspellings (`#ifdef`, `#ifndef`, `#elseif`, `#elsif`, `#fi` — each a hard error with a "did you mean" hint). Everything else (`<!-- #region -->`, `<!-- published:false -->`, ordinary comments, directive-lookalikes not alone on their line) passes through untouched. Conditions are one flag name, optionally preceded by `not`; an undefined flag is a hard error in **any** directive, taken branch or not (the point of hard errors is catching typos *before* the flag flip that would expose them). Nesting is a plain stack; evaluation is standard preprocessor logic (`parent_active` captured at `#if`, `any_taken` across `#elif` arms, at most one `#else`, last).

**Fence-awareness:** processing iterates `split_fenced_segments()` output. Plain segments are scanned line by line; fenced segments are never scanned and are kept/dropped wholesale by the conditional state in force when the fence opened. This also covers raw-attribute blocks such as ```` ```{=html} ```` (a directive inside one is literal; the block as a whole follows the enclosing conditional).

**Pipeline placement:** the pass runs on each body immediately after `parse_frontmatter`/`expand_frontmatter_snippets` and **before** `preprocess_snippets` — so a snippet ref inside a false branch is removed before snippet expansion (a broken snippet path in a dormant branch reports nothing), and before all structural line parsers (module items, quiz question lists, question sections), which is what makes conditional module items / quiz questions work with no parser changes. `preprocess_snippets()` additionally takes a `flags` param and applies the pass to each snippet's content at insertion time (both block and `$inline.md$` forms; a snippet whose directives error contributes an error and the ref is left unexpanded). Consequence: directives must be balanced within each file and within each snippet file independently. Frontmatter is never processed (YAML; no use case). Loaded once per run by `load_course_flags(repo_path, settings=None)` in `sync.py` (mirrors `load_due_dates`; invalid flag name or non-boolean value raises `ValueError` → `die()`), threaded through `SyncContext.flags`.

**Call sites:** `_sync_content_file()` (pages/assignments/discussions/announcements), `_sync_module()`, `sync_syllabus()`, `parse_quiz_file()`/`parse_question_file()` (via `flags`/`source_desc`/`errors` params, covering quizzes and question banks), and in `publish.py`: `stage_content_markdown()`, `render_module_overview()`, `render_quiz_study_guide()`, `collect_reachable()`, `_render_index()`. `publish` uses the **same** flag values as `update` (no per-target overrides in v1). Three passive probes intentionally do *not* apply conditionals and work on the conservative superset instead: the `_phase_modules` pre-scan, `_get_file_refs()` (targeted-sync BFS), and `local_orphans.collect_local_refs()` (`find-local-orphans`) — at worst the first two re-sync/visit a file that active content no longer references, and the third counts a link in a false branch as a real reference so flipping a flag off never makes content look deletable. The real per-file pass reports any errors exactly once.

**Error handling:** every directive problem (undefined flag, misspelled keyword, missing/unexpected/malformed argument, unbalanced structure — see the README's syntax guide or `DESIGN-course-flags.md` §7 for the full table) is a per-file hard error: reported via `warn()` with the repo-relative path and the offending line, the file is skipped (no upload / not staged), the run continues, and the end-of-run summary fails the run. In `publish`, staging errors are collected into the `stage()` info dict and `run_publish()` raises `ValueError` (→ `die()`) before building the site. Fatal whole-run errors (via `ValueError` → `die()`): non-boolean value or invalid name in `[course_flags]`.

**Manifest caching / selective re-sync:** each entry for a file that references flags gains a `flags_used` sub-table recording the flag **values** in effect at its last successful sync — per-file values, not a global snapshot, so a file that errored/was skipped during the run that flipped a flag stays correctly stale. Computed by `_flags_used_for()` as `find_referenced_flags(body) ∪ find_referenced_flags(each referenced snippet's content)` (snippets enumerated with `find_referenced_snippets()`, same as the snippet-mtime path). `manifest.needs_sync()` gained `current_flags`/`verbose` params: after the mtime checks, an entry is stale when any recorded flag is missing from `current_flags` or differs in value (`manifest.flag_change()` finds the first difference; in verbose mode the reason is printed, e.g. ``re-syncing: flag 'in_person_class' changed true → false``). A flag *deleted* from the TOML makes referencing files stale → they re-sync → they hit the undefined-flag hard error (desired loud failure). Snippet-borne flags need no extra machinery: adding a directive to a snippet bumps the snippet's mtime, which the existing `extra_mtime_paths` check catches, and the re-sync refreshes `flags_used`. `_quiz_needs_sync()` folds the flag check in the same way it folds question-file mtimes, and the quiz entry's `flags_used` unions the quiz `.md` and **all** question files (globbed, not just currently-listed ones — a question excluded by a false flag must still make the quiz stale when the flag flips); quiz + questions sync as one unit. Question banks apply conditionals to question content but get no `flags_used` until their pre-existing staleness gap is fixed (see TODO.md). `mv` needs no changes — `flags_used` lives inside the per-file entry, which `mv` re-keys wholesale (covered by a test).

**Unused-flag warning:** after the content pass, `check_course_flags_coverage()` (mirroring `_check_due_dates_coverage()`) scans every `.md` in the repo (including snippets — a flag referenced only inside a snippet counts as used), unions `find_referenced_flags()`, and warns once per defined-but-unreferenced flag. Warning only, never an error (defining a flag before writing the content that uses it is legitimate). Runs in `update` (full and targeted) and `publish`.

**Subcommand matrix:** `update` — full feature; `publish` — same pass, same flag values, same hard errors (file skipped from the site) and unused-flag warning, no manifest/staleness work; `import` — no change (the importer never generates directives); `mv` — no change (entry re-keyed wholesale); `find-canvas-orphans`/`prune` — no change (Canvas-side / manifest/file-presence based); `find-local-orphans` — scans content but deliberately does not apply directives (conservative superset, above).

**Future work** (spec'd in `DESIGN-course-flags.md` §12, tracked in TODO.md): whole-resource exclusion via delete/prune (as opposed to the unpublish-based `published_if` below), `--flag` CLI overrides, richer conditions (`and`/`or`, non-boolean values), and a `list-flags` report.

### `published_if` (frontmatter) and due_dates `only_if`

Structured, per-key evaluation of a flag condition — deliberately narrower than the general `#if` pass above: it computes exactly one value (`published`, or whether a `due_dates` entry applies) instead of filtering arbitrary text, so it sidesteps the call-site-sprawl and per-variant-YAML-breakage risks that ruled out a general `#if` in frontmatter/TOML (see TODO.md).

**`resolve_published_if(frontmatter, flags, source_desc, errors=None, *, quiet=False, forbid=False, forbid_reason="") -> bool | None`** (`conditionals.py`) — resolves the effective `published` boolean for one content file. Absent `published_if`, it's just `frontmatter.get("published", False)`. With `published_if: flag_name` (or `not flag_name`, same grammar as `#if`, via the shared `parse_condition()`/`_parse_condition()` helper), it computes `published` from the flag instead. Returns `None` on any problem (caller skips the file): `published_if` combined with a literal `published` key (ambiguous — hard error), a malformed/missing condition, an undefined flag, or `forbid=True` (set for announcements — Canvas can never un-post one, so the whole feature is disallowed there; message names `forbid_reason`). `quiet=True` suppresses reporting for passive probes, same convention as `apply_conditionals`. `find_referenced_flags_in_frontmatter(frontmatter) -> set[str]` is the frontmatter analogue of `find_referenced_flags()` — the `published_if` flag name if well-formed, else empty; never errors.

**Call sites (loud, primary):** `_sync_content_file()` computes `canvas_type` up front (pure function of `local_key`) so the `forbid=(canvas_type == "announcement")` check runs right after frontmatter/frontmatter-snippet expansion, before body conditionals or HTML conversion — fail fast, and the existing "skip unpublished announcement" block downstream now reads the resolved `published` instead of `frontmatter.get("published", ...)` directly. `_sync_quiz()` resolves it the same way from `parse_quiz_file()`'s (snippet-expanded) frontmatter. Both skip the upload (`Skipping upload due to errors: …`) when resolution returns `None`.

**Call sites (quiet, passive probes):** `_content_default_published()` (module-item default when there's no explicit `{published:...}` override) and `publish.py`'s `_published_title()`/`_item_published()` resolve quietly (`quiet=True`) and default to *not published* on any problem — the referenced file reports the error loudly when it syncs/discovers on its own; these probes must not double-report. `flags` is threaded through the publish call graph that didn't need it before: `_discover_type()`, `_find_syllabus()`, `build_nav()`, `_item_published()`, `_content_default_published()`.

**`flags_used`:** `_flags_used_for()` now expands frontmatter snippets (`expand_frontmatter_snippets()`) before scanning, and unions `find_referenced_flags_in_frontmatter(fm)` with the existing body/snippet scan — so a `published_if` flag (including one delivered via `PASTE_SNIPPET_INTO_FRONTMATTER`) is recorded and a flip re-syncs (and thus unpublishes/republishes) exactly the right files, via the same `manifest.flag_change()` machinery `#if` already uses. `check_course_flags_coverage()` also unions `find_referenced_flags_in_frontmatter()` so a flag used only via `published_if` doesn't spuriously warn as unused.

**`filter_due_dates_by_flags(due_dates, flags) -> list[dict]`** (`sync.py`) — drops `due_dates` entries whose `only_if` (or `not only_if`) condition is unmet, called immediately after `load_due_dates()` in `run_sync`/`run_targeted_sync`/`list-titles` (flags loaded first so they're available). No TOML preprocessing: entries without `only_if` are always kept, so `course_settings.toml` stays valid TOML in every flag configuration. An undefined flag or malformed condition is a whole-run config error — raises `ValueError` → `die()`, same convention as `load_course_flags()`. Filtered-out entries are simply absent from `ctx.due_dates`, so `_apply_due_dates_only()` never sees them (no API call, no cache write) and needs no changes itself.

**Due-dates coverage interaction:** `_check_due_dates_coverage()` gained a `flags` param; for each gradeable content file with a `published_if` key it quietly resolves it, and an item resolving to *not published* (this offering doesn't include it) is treated as expected-to-have-no-`due_dates`-entry — excluded from the "no due_dates entry" warning list. This is orthogonal to `only_if`: an entry dropped by `only_if` still leaves its content file subject to the normal "no entry" warning unless that file is itself `published_if`-excluded.

**Why not a general `#if` in frontmatter/TOML instead:** considered and rejected (2026-07-06) in favor of the narrower structured-key approach above. A full "process `#if` everywhere" design would need conditional YAML to stay valid under *every* flag combination (nothing checks unselected combinations — breakage surfaces a quarter later), would touch dozens of `parse_frontmatter` call sites beyond the handful `apply_conditionals` hits today (title-collision check, due-dates coverage, `list-titles`, `mv`, …) risking silent `update`/`publish` drift if one site is missed, and `<!-- #if flag -->` is invalid YAML/TOML syntax (unlike in a Markdown body), so VSCode would flag conditional frontmatter as broken. `published_if`/`only_if` sidestep all three by computing exactly one value per key, post-parse, from the same settings dict already loaded — no flags-file migration, no per-site drift risk, no invalid-syntax problem.

**`omit_from_final_grade`:** an assignment field in Canvas. Assignments and graded discussions send it in the assignment params (discussions nest it under `assignment`). Quizzes have no such quiz field, so `_do_quiz` pops it from the quiz params and, after the quiz is saved, edits `course.get_assignment(quiz.assignment_id)` with it; ungraded quiz types have no `assignment_id`, so it is silently a no-op there. This quiz path has only been tested against mocks, not live Canvas. `import` reads `<omit_from_final_grade>` from assignment settings, the discussion's nested `<assignment>` and `assessment_meta.xml`, and writes the key only when true.
