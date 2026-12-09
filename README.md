# markdown-to-canvas

Sync a Markdown course repository to [Canvas LMS](https://www.instructure.com/canvas).

Write your course content as Markdown files in a local folder. Run this tool to convert them to HTML and publish them to Canvas — pages, assignments, discussion topics, and modules.

## Project Vision

Way back when I used to publish all my course materials using a website.  It was great!  I could use a WYSIWIG HTML editor as "Word, but for the web" and then I could use an FTP client to upload everything I'd done.  The FTP client overwrote stuff on the webserver only if the local file was newer so I could just tell it to "upload everything" and know that a couple minutes later all my changes would be there.  

Contrast that with the Canvas LMS web UI, which still doesn't have a search feature here in late 2026, but does feature a 3-10 second load time for every page you want to look at (and another 3-10 seconds to open the "Edit this page" page) assuming you even remember where you need to make changes.

Having the "real" copy of my course as a folder of local files was great.  Want to make a quick change to your class, during class, on the fly?  Change it, tell FileZilla to upload it, and it'll be done inside of 2 minutes.  Want to fix a typo somewhere that you just noticed?  Fix it, forget it, and rest easy knowing that the next time you upload everything that "teh" will become "the".  Want to search everything in your course?  No problem - the entire course is right here.  Want to make changes to a bunch of assignments ("Here's my brand-shiny-new AI policy:...")?  It's quick and easy!  So is "find and replace"! It was super easy, barely an inconvenience!

This tool, markdown-to-canvas, attempts to replicate that experience.

### Goals and Benefits

* **Your local files are the source of truth for your course**  
  * Stuff in Canvas gets overwritten by your local files, but only if your changes are newer
  * You can add stuff to Canvas that's not in your local files and this tool ignores it.  E.g., you can post an Announcement directly in Canvas and this tool won't touch it.
  * Your local files serve as a backup for the next time [Canvas goes down](https://www.npr.org/2025/10/20/nx-s1-5580312/aws-outage) or [Canvas gets hacked.](https://en.wikipedia.org/wiki/2026_Canvas_data_breach).

- **You can store your entire course here**
  * Assignments, Pages, Modules, Quizzes, the syllabus, that thumbnail that gets displayed on the course dashboard, your grading schema, due dates, everything

* **You can track your courses using a source control system**
* **There's a single "update" command the uploads everything that's changed**
  * I can edit a whole bunch of different files for a given unit of instruction, run the update command, and not have to worry that I remembered to upload everything I changed.
* **Markdown is "good enough"**
  * There's enough structure to make documents readable (headings, lists, links) but it's limited enough that you won't get derailed trying to do something fiddly with HTML + CSS.
  * Because it's pretty simple, the resulting HTML is surprisingly accessible.
* **You can diff courses against each other**
* **The tool is a CLI not a GUI**
  * It's easy for computer geeks to use and could be incorporated into larger scripts or whatnot

**Note**: except for this "Project Vision" section pretty much the entire rest of this file is AI written.  It's meant to be a guide for using the tool (how to install, command line arguments, file formats, etc)

## Important Gotch'yas

* If you change a Module Markdown file then all the links in that module will be invalidated.  

* If you want to move or rename a file please use the `mv` subcommand - it'l adjust links, the manifest cache, etc, for you.
  If you moved it some other way (git, a file manager, an editor), `update` stops before creating a duplicate Canvas item and tells you to run `mv --after OLD NEW`. See [Files moved without `mv`](#files-moved-without-mv).

## Contents

- [markdown-to-canvas](#markdown-to-canvas)
  - [Project Vision](#project-vision)
    - [Goals and Benefits](#goals-and-benefits)
  - [Important Gotch'yas](#important-gotchyas)
  - [Contents](#contents)
  - [How it works](#how-it-works)
  - [Installation](#installation)
    - [Requirements](#requirements)
    - [Recommended: install as a `uv` tool](#recommended-install-as-a-uv-tool)
    - [Run without installing (one-off)](#run-without-installing-one-off)
    - [Install for development](#install-for-development)
    - [Installing Pandoc](#installing-pandoc)
  - [Configuration](#configuration)
    - [`canvas.toml`](#canvastoml)
    - [Several Canvas courses from one repo](#several-canvas-courses-from-one-repo)
      - [Making the sections differ](#making-the-sections-differ)
    - [Naming a course: `COURSE_DIR`, the registry and terms](#naming-a-course-course_dir-the-registry-and-terms)
      - [The course registry](#the-course-registry)
      - [Term names](#term-names)
      - [Registering on import, and Tab completion](#registering-on-import-and-tab-completion)
    - [Which course a manifest belongs to](#which-course-a-manifest-belongs-to)
    - [API token](#api-token)
  - [Usage](#usage)
  - [Canvas overwrite protection](#canvas-overwrite-protection)
    - [Full sync (default)](#full-sync-default)
    - [Typical full-sync workflow](#typical-full-sync-workflow)
    - [Files moved without `mv`](#files-moved-without-mv)
  - [Canvas URLs in your files](#canvas-urls-in-your-files)
  - [Seeing what `update` would do (`--noop`)](#seeing-what-update-would-do---noop)
  - [Checking a course before deploying (`--check-as-new-course`)](#checking-a-course-before-deploying---check-as-new-course)
    - [Checking pinned content (`--ignore-pinned-resources`)](#checking-pinned-content---ignore-pinned-resources)
  - [Selective sync](#selective-sync)
    - [`-t` — recursive (BFS)](#-t--recursive-bfs)
    - [`-s` — single target (no traversal)](#-s--single-target-no-traversal)
    - [Combining `-t` and `-s`](#combining--t-and--s)
  - [Removing content (`prune`)](#removing-content-prune)
  - [Checking and repairing the manifest (`fix-manifest`)](#checking-and-repairing-the-manifest-fix-manifest)
  - [Cleaning Word debris out of Markdown (`fix-markdown`)](#cleaning-word-debris-out-of-markdown-fix-markdown)
  - [Moving and renaming files (`mv`)](#moving-and-renaming-files-mv)
    - [Recording a move made without `mv` (`--after`)](#recording-a-move-made-without-mv---after)
  - [Copying content between courses (`cp`)](#copying-content-between-courses-cp)
  - [Finding unreferenced content](#finding-unreferenced-content)
    - [`find-local-orphans` — the repo](#find-local-orphans--the-repo)
      - [`-v` / `--verbose` — showing what refers to what](#-v----verbose--showing-what-refers-to-what)
    - [`find-canvas-orphans` — the live course](#find-canvas-orphans--the-live-course)
  - [Content file format](#content-file-format)
    - [`course_settings.toml`](#course_settingstoml)
      - [Centralized due dates](#centralized-due-dates)
        - [Virtual entries (named dates)](#virtual-entries-named-dates)
      - [Quoting due dates in text (`replace_date_with`)](#quoting-due-dates-in-text-replace_date_with)
      - [Pinned resources (`pinned_resources`)](#pinned-resources-pinned_resources)
      - [Group sets/group categories (`group_categories`)](#group-setsgroup-categories-group_categories)
    - [Syllabus (`course_settings/syllabus.md`)](#syllabus-course_settingssyllabusmd)
    - [Rubrics (`course_settings/rubrics.toml`)](#rubrics-course_settingsrubricstoml)
    - [Other `course_settings/` files (import-only)](#other-course_settings-files-import-only)
    - [Page (`pages/`)](#page-pages)
    - [Assignment (`assignments/`)](#assignment-assignments)
    - [Discussion (`discussions/`)](#discussion-discussions)
      - [Discussion checkpoints](#discussion-checkpoints)
    - [Announcement (`announcements/`)](#announcement-announcements)
    - [Module (`modules/`)](#module-modules)
      - [Ordering modules that exist only on Canvas](#ordering-modules-that-exist-only-on-canvas)
    - [Quiz (`quizzes/`)](#quiz-quizzes)
    - [Question banks (`question_banks/`)](#question-banks-question_banks)
    - [Snippets](#snippets)
      - [Inline snippets and the `CANVAS_COURSE_REFERENCE` snippet](#inline-snippets-and-the-canvas_course_reference-snippet)
      - [Shared frontmatter via `PASTE_SNIPPET_INTO_FRONTMATTER`](#shared-frontmatter-via-paste_snippet_into_frontmatter)
    - [Course flags — conditional content (`#if` / `#elif` / `#else` / `#endif`)](#course-flags--conditional-content-if--elif--else--endif)
      - [`published_if`: gating a whole item by flag](#published_if-gating-a-whole-item-by-flag)
      - [`only_if`: excluding a `due_dates` entry by flag](#only_if-excluding-a-due_dates-entry-by-flag)
  - [Manifest file](#manifest-file)
    - [Deleting a file in Canvas](#deleting-a-file-in-canvas)
  - [Upgrading a repo (`upgrade`)](#upgrading-a-repo-upgrade)
    - [Which tool version am I running?](#which-tool-version-am-i-running)
  - [IMSCC import](#imscc-import)
    - [Verifying the import](#verifying-the-import)
  - [Listing content titles (`list-titles`)](#listing-content-titles-list-titles)
  - [Generating due dates from offsets (`generate-due-dates`)](#generating-due-dates-from-offsets-generate-due-dates)
    - [The term file](#the-term-file)
    - [The `[relative_due_dates]` section](#the-relative_due_dates-section)
    - [Offsets](#offsets)
    - [Virtual dates (`virtual = true`)](#virtual-dates-virtual--true)
    - [Running it](#running-it)
    - [Noticing an edited table (`last_generated_hash`)](#noticing-an-edited-table-last_generated_hash)
    - [Not rescheduling past dates (`dont_reschedule_dates_before`)](#not-rescheduling-past-dates-dont_reschedule_dates_before)
  - [Resolving external-tool labels (`create-tool-aliases`)](#resolving-external-tool-labels-create-tool-aliases)
    - [Workflow](#workflow)

---

## How it works

```
course-repo/
├── pages/                  ← subfolders OK (flattened to Canvas)
│   ├── syllabus.md
│   └── week1/
│       └── notes.md
├── assignments/            ← subfolders OK
│   └── week1.md
├── discussions/            ← subfolders OK
│   └── week1-intro.md
├── announcements/           ← posted only when published: true
│   └── midterm-reminder.md
├── modules/
│   └── week-1.md
├── snippets/               ← reusable Markdown fragments
│   └── office-hours.md
└── assets/
    └── images/
        └── diagram.png
```

On each run the tool:

1. Applies `course_settings.toml` (name, dates, grading standards, assignment groups, policies)
2. Uploads `course_settings/syllabus.md` as the course syllabus body
3. Uploads everything in `assets/` to Canvas Files
4. Converts each `.md` in `pages/`, `assignments/`, `discussions/`, `announcements/` (including subfolders) to HTML via Pandoc and uploads
5. Syncs `quizzes/` (Classic Quizzes API); `question_banks/` is validated but not uploaded (see [Question banks](#question-banks-question_banks))
6. Rewrites cross-links between files to correct Canvas URLs
7. Syncs `modules/` last (after all content has Canvas IDs)

Files are skipped if their local modification time is older than the `last_synced` timestamp in the manifest — so unchanged files cost nothing on repeat runs.

A relative link or image path that points to a file that doesn't exist, or that resolves outside the course repo (for example `../../assets/pic.png` written in a file directly inside `pages/`, one `../` too many), is an error. The file containing it is not uploaded and its `last_synced` is not updated, so every `update` reports the error again until you fix the path. Other files still upload. `publish` applies the same check to the files it stages and stops before building the site if any link is broken. A `#section` at the end of a link to another page (`[late work](syllabus.md#late-work)`) is kept on the Canvas link.

Files matched by an optional `.canvasignore` (git's `gitignore` syntax) at the repo root are never uploaded — handy for excluding editor backups and temp files such as Word's `~$*.docx`. `.gitignore` is **not** consulted, so you can keep per-term materials out of git while still uploading them to Canvas. To exclude content from both git and Canvas, list it in both files. This applies to `update -s` and `-t` too: an ignored file named as a target is skipped with a message, `-t` does not follow links into ignored files, and ignored files are left out of the due_dates coverage warnings. A page, assignment, discussion, announcement, quiz, or syllabus that links to an ignored file is an error: `update` prints it, does not upload the linking file, and repeats the error on every run until you remove the link or stop ignoring the target. (Module items are not covered by this check. A module that lists an ignored file that was never uploaded leaves that item out with a warning; if the file was uploaded before you ignored it, the item is still added.)

A manifest file named after the `canvas.toml` in use (`course_settings/canvas.toml` → `.manifest-canvas.toml`) is written to your course repo to track Canvas IDs and sync times. It is local to your machine and must never be committed (`import`'s default `.gitignore` excludes it). Each machine that holds a manifest also runs `upgrade` when the repo's file format changes (see [Upgrading a repo](#upgrading-a-repo-upgrade)).

---

## Installation

### Requirements

* Python 3.11+
* [uv](https://docs.astral.sh/uv/) (for install/run)
* Pandoc — either install it system-wide **or** run `markdown-to-canvas setup` after installing the tool (see below)
* A Canvas LMS account with API access

### Recommended: install as a `uv` tool

```bash
uv tool install git+https://github.com/MikeTheGreat/MarkdownToCanvasLMS
```

Then run from anywhere:

```bash
markdown-to-canvas ./my-course
```

### Run without installing (one-off)

```bash
uvx --from git+https://github.com/MikeTheGreat/MarkdownToCanvasLMS markdown-to-canvas \
  ./my-course
```

One-off `uvx` runs require a system-wide Pandoc install — `markdown-to-canvas setup` cannot help here because `uvx` uses a temporary environment that is discarded after the run.

### Install for development

```bash
git clone https://github.com/MikeTheGreat/MarkdownToCanvasLMS
cd MarkdownToCanvasLMS
uv venv
uv pip install -e ".[dev]"
```

After that, run the CLI directly without activating the venv:

```bash
uv run markdown-to-canvas ./my-course
```

Or activate the venv first and then call the command normally:

```bash
source .venv/bin/activate
markdown-to-canvas ./my-course
```

Run the tests the same way:

```bash
uv run pytest
# or, with the venv active:
pytest
```

### Installing Pandoc

You have two options:

* **System-wide install** (required for `uvx` one-off runs): install from [pandoc.org](https://pandoc.org/installing.html) or via your package manager (`brew install pandoc`, `apt install pandoc`, etc.).
* **Tool-local install** (after `uv tool install` only): run the `setup` subcommand to download Pandoc into the tool's own environment:

  ```bash
  markdown-to-canvas setup
  ```

  This places the Pandoc binary alongside the tool so no separate system installation is needed. It is a no-op if Pandoc is already found.

---

## Configuration

### `canvas.toml`

Place this file in your course repo's `course_settings/` folder (i.e. `course_settings/canvas.toml`), or pass `--config` to point elsewhere. Commit it — it contains no secrets.

```toml
base_url  = "https://yourschool.instructure.com"
course_id = 12345

[auth]
# Fallback token for local use only. Prefer the CANVAS_API_TOKEN env var.
# Never commit a real token to version control.
api_token = ""

# Optional. Overrides the same-named flags in course_settings.toml for runs
# that use *this* config — see "Several Canvas courses from one repo".
[course_flags]
in_person_class = false
```

### Several Canvas courses from one repo

One course repo can drive more than one Canvas course — a separate section of
the same class, a sandbox copy, a colleague's shell — by keeping one
`canvas.toml` per course and naming it with `--config`:

```
course_settings/
  canvas.toml            # base_url + course_id for the main section
  canvas-sec-a.toml      # same base_url, different course_id
  canvas-sec-b.toml
```

```bash
markdown-to-canvas update . --config course_settings/canvas-sec-a.toml
markdown-to-canvas update . --config course_settings/canvas-sec-b.toml
```

Each config gets its own manifest, named after the config file:
`canvas-sec-a.toml` → `.manifest-canvas-sec-a.toml`. That is what keeps the
runs independent — Canvas IDs and `last_synced` times are per course, so
syncing section B does not make section A look up to date, and a `-t`/`-s`
run against one section never touches the other's IDs. Commit all of them.

`--config` is accepted by `update`, `prune`, `fix-manifest`, and `find-canvas-orphans`. `mv`
has no `--config`: a rename is a repo-wide fact, so it rewrites every
`.manifest-*.toml` it finds in the repo root.

#### Making the sections differ

The content is one repo, so by default every section gets the same pages. To
make a section differ, give its `canvas.toml` a `[course_flags]` table:

```toml
# course_settings/canvas-sec-a.toml
base_url  = "https://yourschool.instructure.com"
course_id = 67890

[course_flags]
in_person_class = false
night_section   = true
```

These merge with the `[course_flags]` table in `course_settings.toml`: a flag
defined in both takes the `canvas.toml` value, and flags defined in only one
file are kept as they are. Everything that reads flags then follows —
`#if`/`#elif` regions in bodies, `published_if` in frontmatter, and `only_if`
on `due_dates` entries — so one repo can give section B different text,
different published items, and different due dates while sharing grading
standards, assignment groups, rubrics and the rest of
`course_settings.toml`. See
[Course flags](#course-flags--conditional-content-if--elif--else--endif).

When a run's `canvas.toml` contributes flags, the tool prints them and says
which ones overrode `course_settings.toml`:

```text
Flags:     in_person_class=false, night_section=true  (from canvas-sec-a.toml)
           overriding course_settings.toml: in_person_class
```

`publish` and `list-titles` take `--config` for this reason too — they read
the file only for its `[course_flags]` table, so no API token (and no
`base_url`/`course_id`) is needed. What still cannot vary per section is
everything else in `course_settings.toml`: course name, grading standards,
assignment groups, late policy, tab configuration. Those are one set of values
per repo.

### Naming a course: `COURSE_DIR`, the registry and terms

Every command that acts on a course takes an optional `COURSE_DIR` argument:
`update`, `publish`, `prune`, `fix-manifest`, `fix-markdown`, `upgrade`,
`generate-due-dates`, `list-titles`, `find-canvas-orphans`, `find-local-orphans`
and `emit-workflow`.
(`mv` takes file paths and works out the course from them; `import` names a
directory to create.) A course directory does not have to be a git repo.

`COURSE_DIR` can be given three ways:

- **Left out.** The command walks up from the current directory to the nearest
  directory that contains `course_settings/course_settings.toml`, so you can run
  it from any subdirectory of a course. If there is none, it stops and asks for
  the argument. `prune` is the exception: it changes Canvas, so its `COURSE_DIR`
  is always required and is never guessed from where you are.
- **A path.** If a directory exists at that path, it is used exactly as typed,
  with no walking up.
- **A registry key.** If no such directory exists, the argument is looked up in
  the course registry (below).

The path wins over a key, so a directory named `142` in your current directory
is used even if `142` is also a registry key. Every command prints the directory
it settled on, as its first line, so you can see which course it is about to
act on:

```text
$ markdown-to-canvas update 142
Course dir: /home/you/Courses/it142  (course 142)
```

#### The course registry

The registry is a file you edit by hand,
`~/.config/markdown-to-canvas/course_registry.toml`. It maps a short key to a
course directory (or to a group of them), so you can run a command from anywhere:

```toml
[courses]
142  = "/home/you/Courses/_IT_CS_142/it142"
143  = "~/Courses/_IT_CS_143/it143"

# An entry can also be a table, to pick a canvas.toml other than the default
# (see "Several Canvas courses from one repo"). `config` is relative to the
# course directory.
142a = { path = "~/Courses/_IT_CS_142/it142", config = "course_settings/canvas-sec-a.toml" }
142b = { path = "~/Courses/_IT_CS_142/it142", config = "course_settings/canvas-sec-b.toml" }
```

```bash
markdown-to-canvas update 142            # from any directory
markdown-to-canvas update 142a           # the section-A Canvas course of the same repo
markdown-to-canvas list-titles 142
```

- An entry can also be a **group**: an array of other keys, paths and tables.
  A command that takes `COURSE_DIR` then runs once for each element:

  ```toml
  101 = ["13", "14"]                              # two registered keys
  all = ["13", "~/Courses/it142", { path = "~/Courses/it143", config = "course_settings/canvas-b.toml" }]
  ```

  ```bash
  markdown-to-canvas update 101        # updates 13, then 14
  ```

  - Each run starts with a heading such as `=== 101: 13 (1/2) ===`. After the
    last run you get a summary such as `13: ok, 14: failed`.
  - A failed run does not stop the next one. The command exits with status 1
    if any run failed.
  - A string in a group is a registered key if one exists. Otherwise it must be
    a path that is absolute or starts with `~`. It is never a path relative to
    your current directory.
  - All other options apply to every run (`-t`, `-s`, `--noop`, `--yes`, and so
    on). Each run asks its own confirmation questions.
  - `--config` cannot be used with a group, and `--config` cannot name a
    group. Each course uses its own config.
  - A group cannot contain another group.
  - `publish` writes every run to the same `--output-dir`. Give `publish` one
    key at a time if you want separate sites.
  - A directory with the same name as the group key still wins, as with any key.
- A path must be absolute or start with `~`. A key that is not registered, or a
  registered directory that no longer exists, is an error that names the key;
  the "not registered" message lists the keys you do have.
- An entry's `config` is used only when the course was named by its key.
  `--config` on the command line overrides it. `--config` also accepts a
  registry key: `--config 142a` uses that entry's canvas.toml (its `config`, or
  `course_settings/canvas.toml` in its directory if it has none). A file that
  exists at the path you typed wins over a key, as with COURSE_DIR. Only the canvas.toml comes from the key; the course directory still comes
  from COURSE_DIR. If that file is missing you get `Config file not found: <path>
  (from registry key '142a')`. A course named by a path, or left
  out, uses the default `course_settings/canvas.toml`. The manifest follows the
  config, exactly as it does with `--config` (`.manifest-canvas-sec-a.toml` for
  `canvas-sec-a.toml`).
- `config` matters to the commands that read a `canvas.toml`: `update`,
  `publish`, `prune`, `fix-manifest`, `find-canvas-orphans` and `list-titles`.
  The others ignore it.
- The registry is read only when a key has to be looked up. A path, or a course
  found by walking up, works even if the registry file is missing or broken.
- Relative `-t` / `-s` paths for `update`, and the paths given to `mv`, are
  still resolved from your current directory, so use them from inside the course.

#### Term names

`generate-due-dates` needs a term file. Its `--term` option may be a path or a
term name: the name of a file in `~/.config/markdown-to-canvas/terms/` without
the `.toml`. A file that exists at the path you typed wins over a name.

```bash
# ~/.config/markdown-to-canvas/terms/2026Fall.toml holds the term's dates
markdown-to-canvas generate-due-dates 142 --term 2026Fall
markdown-to-canvas generate-due-dates --term 2026Fall          # inside a course
markdown-to-canvas generate-due-dates 142 --term course_settings/term_dates.toml   # a path still works
```

See
[Generating due dates from offsets](#generating-due-dates-from-offsets-generate-due-dates)
for what a term file holds; several courses can share one term file.

#### The current term

Instead of passing `--term` every time, name the current term's file in the
registry with a top-level `current_term` key. It must come before the
`[courses]` header; below it, TOML would make it part of `[courses]`.

```toml
# ~/.config/markdown-to-canvas/course_registry.toml
current_term = "terms/2026Fall.toml"
[courses]
    142 = "~/Courses/it142"
```

The value is a path: absolute, starting with `~`, or relative to the directory
the registry file is in. A bare term name such as `"2026Fall"` is not looked up
in the terms directory. When `--term` is left out, `generate-due-dates` uses
this file and prints `Term file: ...` so you can see which one it picked:

```bash
markdown-to-canvas generate-due-dates 142
```

The command stops with an error, and writes nothing, when there is no registry,
no `current_term` key, or no file at that path, and when the term's `last_day`
is before today (today's date in the term file's `time_zone`). The last check
catches a `current_term` left over from a term that has ended. A term that has
not started yet is accepted, because due dates are usually generated before the
first day. An explicit `--term` skips the date check.

#### Registering on import, and Tab completion

`import` can add the new course to the registry for you:

```bash
markdown-to-canvas import export.imscc ~/Courses/it143 --register 143
```

It refuses a key that is already registered (and does so before writing
anything), and it registers the course only after the import succeeds. Comments
and other entries in the registry are kept. This is the only thing that writes
the file; everything else is up to you.

After `markdown-to-canvas install-completion`, pressing Tab after a command
offers your registry keys (as well as directories) for `COURSE_DIR`, and your
term names (as well as files) for `--term`. The lists are read each time you
press Tab, so a key you add later shows up without reinstalling.

### Which course a manifest belongs to

The manifest is named after the `canvas.toml` file, not after the course inside
it, so changing `course_id` in `canvas.toml` keeps using the same manifest — and
all of its Canvas IDs still point into the old course. To catch that, the
manifest records the course it belongs to (a `_canvas_course` entry holding
`base_url`, `course_id` and the course name), and `update`, `prune --delete` and
`prune --unpublish` check it after connecting to Canvas.

These commands already print the course directory, the course id and base URL, and the
course's name as it comes back from Canvas:

```text
Course dir: /home/you/Courses/my-course  (course 142)
Course ID: 2735395  (https://cascadia.instructure.com)
Course:    IT-CS 142 (2026 Fall)
```

(`(course 142)` appears only when the directory was named by a registry key; see
[Naming a course](#naming-a-course-course_dir-the-registry-and-terms).)

The prompts below come right after those lines, so you can check the course name
before anything is uploaded to it.

- **Same course recorded** — the run continues with no prompt.
- **No course recorded** — you are asked to confirm before it is recorded. This
  covers a first sync (a new manifest) and a manifest written before this check
  existed. In the second case, answer no and run `fix-manifest --clean` first if the
  manifest may have been used with another course.
- **A different course recorded** — the recorded and requested courses are
  printed together and you are asked whether to change. Answering yes clears
  every Canvas ID from the manifest and records the new course, then the run
  continues and re-creates this repo's content in it. Every recorded ID belongs
  to the old course — Canvas IDs are unique per object, so none of them can exist
  in the new one. **If the new course already holds a copy of this content (for
  example it was copied from the old course inside Canvas), this leaves
  duplicates.** In that case answer no, delete the manifest, and run
  `fix-manifest --pair-canvas-with-local` to connect the local files to the
  copies (see "Checking and repairing the manifest"). Answering no changes
  nothing, which is also what you want if `canvas.toml` is simply wrong.

`-y`/`--yes` answers yes to any of these prompts, which is needed when there is
no terminal (a script or CI job). Without a terminal and without `--yes`, the run
stops and changes nothing.

`update --check-as-new-course` and `prune --manifest-only` never contact Canvas
and do not check. `update --noop` checks but never asks or writes: with no
course recorded it says it would ask and carries on, and with a different
course recorded it stops.

### API token

Get your token from Canvas: **Account → Settings → New Access Token**.

Pass it as an environment variable (recommended):

```bash
export CANVAS_API_TOKEN="your-token-here"
markdown-to-canvas ./my-course
```

Or put it in a `.env` file in your working directory (loaded automatically on startup):

```bash
# .env
CANVAS_API_TOKEN=your-token-here
```

Because a course can now be named from any directory, there is also a fallback
file, `~/.config/markdown-to-canvas/.env`, in the same format. For each
variable the tool uses the first of these that sets it: the `.env` in the
current directory (or the nearest parent that has one), then the shell
environment, then the fallback file. A `.env` in the current directory
therefore overrides a token you set with `export` or `env -f FILE`.

If Canvas rejects the token (expired or unknown), the tool prints the stack
trace, the full token it sent, and where that token came from (which `.env`
file, the shell, or a canvas.toml `[auth]` block).

If no token is set at all, the error lists each place the tool searched and
what it found there. The `.env` search starts at the current directory, so a
token in `~/.env` is not found when you run the tool from outside your home
directory (for example from a mounted drive). Put the token in the fallback
file to use it from any directory.

Or put it in the `[auth]` block of `course_settings/canvas.toml` for local-only use (add `course_settings/canvas.toml` to `.gitignore` if you do this).

---

## Usage

```
Usage: markdown-to-canvas update [OPTIONS] [COURSE_DIR]

  Sync a Markdown course repo to Canvas LMS.

Arguments:
  COURSE_DIR                      A path or a registered course key. If omitted, the
                                  enclosing course is found by walking up from the current
                                  directory, so you can run `markdown-to-canvas update` from
                                  any subdirectory.  [optional]

Options:
  --config PATH                   Path to canvas.toml  [default: <COURSE_DIR>/course_settings/canvas.toml,
                                  or the registry entry's config]
  --force-uploads                 Re-upload all files even if unchanged since last sync
  --force-overwrite               Skip Canvas timestamp check; always overwrite Canvas
  -t, --target-recursively FILE   Comma-separated files; each is synced plus all resources
                                  it transitively references (BFS). Skips the full sync.
  -s, --single-target FILE        Comma-separated files to sync without traversing references.
                                  Runs after -t. Skips the full sync.
  --check-as-new-course           Dry run: validate the whole repo as if uploading it for the
                                  first time to a brand-new empty Canvas course. Contacts
                                  Canvas for nothing and writes nothing. Exits nonzero if any
                                  problems are found.
  --ignore-pinned-resources       With --check-as-new-course: treat every
                                  pinned_resources entry as unpinned for this
                                  simulated run, so pinned content is checked too.
                                  Only works with --check-as-new-course.
  -n, --noop                      Show what this update would do to the course as it is now,
                                  without doing it: reads Canvas and the manifest, changes
                                  nothing in Canvas and writes no file. Works with -t, -s and
                                  the other options. Exits nonzero if any problems are found.
  --new PATH                      PATH is a separate item, not a moved copy of the
                                  orphaned manifest entries it matches: forget those
                                  entries (their Canvas items stay in Canvas, untracked)
                                  and continue. Repeatable. See "Files moved without mv".
  -y, --yes                       Record the course for a manifest that has none
                                  without asking (see "Which course a manifest
                                  belongs to"). Never overrides a different course.
  --help                          Show this message and exit.
```

**Warning**: In order to get changes to the left-hand course navigation column you may need to go
to Settings ➡ Navigation and then click the 'Save' button.

---

## Canvas overwrite protection

By default, before uploading any item that already exists in Canvas the tool fetches its `updated_at` timestamp from Canvas and compares it to the later of the local file's modification time (including the snippets it includes) and the time of the item's last upload. If Canvas is newer — meaning someone edited the item directly in Canvas after the last sync — the upload is **skipped**. Comparing with the last upload as well means that a re-upload caused by something other than editing the file (a [course flag](#course-flags--conditional-content-if--elif--else--endif) flip, or a changed date quoted by a [date placeholder](#quoting-due-dates-in-text-replace_date_with)) is not blocked by the `updated_at` that the tool's own previous upload set.

At the end of the run, all skipped items are printed together as a single list:

```text
The following resources were NOT uploaded because Canvas has a newer version.
Review these files and re-upload manually if needed (use --force-overwrite to skip this check):
  pages/syllabus.md
  assignments/week2.md
```

This lets you review the diverged items before deciding what to do:

* **Keep the Canvas version** — update your local file to match Canvas, then sync again.
* **Keep the local version** — use `--force-overwrite` to overwrite Canvas regardless:

```bash
markdown-to-canvas update . --force-overwrite
```

`--force-overwrite` skips the Canvas timestamp check entirely. This is also faster (no extra API calls) when you know the local repo is the authoritative source and don't need the protection.

The two flags are independent:

|                                   | `--force-uploads` | `--force-overwrite`   |
| --------------------------------- | ----------------- | --------------------- |
| Bypasses local`mtime` check       | Yes               | No                    |
| Bypasses Canvas timestamp check   | No                | Yes                   |
| Extra Canvas API calls (per item) | Same              | Fewer (check skipped) |

Use both flags together to re-upload and overwrite everything unconditionally.

---

### Full sync (default)

Syncs every file in the course repo. Files that haven't changed since their last `last_synced` manifest timestamp are skipped automatically.

```bash
# canvas.toml lives in the repo's course_settings/ folder (default)
markdown-to-canvas update ./my-course

# explicit config path
markdown-to-canvas update ./my-course --config ~/secrets/canvas.toml

# force re-upload of everything regardless of timestamps
markdown-to-canvas update ./my-course --force-uploads
```

### Typical full-sync workflow

```bash
# 1. Pull latest content
cd my-course && git pull

# 2. Sync to Canvas (only changed files are uploaded)
CANVAS_API_TOKEN=your-token-here \
  markdown-to-canvas update .
```

The manifest (`.manifest-canvas.toml`) that `update` writes is local. Do not
commit it.

### Files moved without `mv`

The manifest records which Canvas item belongs to each file by the file's path.
When a file is moved or renamed with git, a file manager or an editor instead
of [`mv`](#moving-and-renaming-files-mv), its manifest entry stays under the
old path, and `update` would treat the file at the new path as new and create
a second Canvas item next to the first. Students can then submit to both.

So before it changes anything in Canvas, `update` (including `-t`/`-s` runs,
which check the whole repo) looks for files that have no manifest entry and
match an *orphaned* entry, one whose file is gone. A file matches an orphan
when both are the same kind of Canvas item and they have the same file name or
the same title. The orphan's title is read from Canvas, one request per
orphaned entry; a run with no orphaned entries makes no extra requests. An
orphan whose Canvas item has been deleted never matches.

When something matches, `update` stops, changes nothing, and prints the pair
with two ways forward:

```text
  ERROR: assignments/advising.md → assignments/educational-plan/advising.md (same file name and same title): this looks like a move made without `markdown-to-canvas mv`. Updating would create a second Canvas assignment next to assignment 42270446.
      To record the move and keep using assignment 42270446:
        markdown-to-canvas mv --after assignments/advising.md assignments/educational-plan/advising.md
      Or, if assignments/educational-plan/advising.md is a separate item, forget the old entry (assignment 42270446 stays in Canvas):
        markdown-to-canvas update . --new assignments/educational-plan/advising.md
```

* `mv --after OLD NEW` records the move (see
  [Recording a move made without `mv`](#recording-a-move-made-without-mv---after)).
  The next `update` keeps using the existing Canvas item.
* `update --new NEW` says the file really is a separate item. The manifest
  entries of the orphans that match it are removed (Canvas is not changed),
  a warning is printed for each one, and the run continues and creates NEW as
  a new Canvas item. The old Canvas item stays in Canvas, no longer tracked by
  the tool, so `prune` will not see it either; delete it in Canvas if you don't
  need it. `--new` is repeatable. It cannot be combined with
  `--check-as-new-course`. With `--noop` the entries are forgotten for that run
  only, and the manifest file is not changed.

If a duplicate already exists (an earlier `update` created it before this
check existed), `update` prints a warning on every run naming both files and
both Canvas IDs, and carries on. To stop the warning, either run
`update --new` with the file that is still in the repo, which forgets the old
entry and leaves both Canvas items alone, or remove the old item with
[`prune`](#removing-content-prune). `prune` acts on every orphaned entry at
once, and deleting an assignment also deletes the submissions made to it.
Canvas will not unpublish an assignment that has submissions.

`--check-as-new-course` does not run this check, because it ignores the
manifest. `--noop` runs it and stops the same way.

---

## Canvas URLs in your files

At the end of each run, `update` writes the address of each item's Canvas page
into the item's Markdown file, as a comment at the top of the frontmatter. Each
course section gets its own line, labelled with its key in the
[course registry](#naming-a-course-course_dir-the-registry-and-terms):

```yaml
---
title: Week 1
    # URL for OL3: https://canvas.example.edu/courses/111/pages/week-1
    # URL for OL4: https://canvas.example.edu/courses/222/pages/week-1
published: true
---
```

* **Which files.** Pages (the front page too), assignments, discussions,
  announcements that have been posted, the main `.md` file of each quiz, module
  files and `course_settings/syllabus.md`. Not assets, snippets, quiz question
  files, question banks (the tool never uploads them, so it has no address for
  them), or files that `.canvasignore` excludes. A file with no frontmatter gets
  a frontmatter block that holds only the line.
* **Which runs.** A full `update` writes the line for every file it has a Canvas
  item for, including files it did not upload in this run, so existing courses
  get their lines on the next `update`. Expect one large git diff the first
  time. `update -t` / `-s` writes lines only for the files it processed.
  `--noop` and `--check-as-new-course` write nothing.
* **No extra uploads.** When the tool adds or changes a line, it puts the file's
  modification time back to what it was. So the line does not make the file
  look changed to this section's manifest or to any other section's manifest.
  A file you really edited stays changed and is uploaded as usual.
* **The label** is the registry key whose directory and config file are the
  ones this run uses. It does not matter whether you gave the key, a path, or
  nothing (walk-up): `gg update` inside a registered course still finds its
  key. An entry without `config` stands for `course_settings/canvas.toml`.
  When no key matches (or several do and you did not name one), no lines are
  written and a `NOTICE:` says how to register the course.
* **Placement.** The frontmatter is laid out as `title:` first (moved there if
  it is elsewhere), then the URL lines sorted by label (`OL3` before `OL4`
  before `OL10`), then every other line in its original order. Without a
  `title:`, the URL lines come first. URL lines written above `title:` by an
  earlier version are moved below it on the next `update`. A group of URL lines
  you moved elsewhere in the frontmatter stays there; only the addresses are
  updated, and a new section's line joins that group. A title that cannot be
  moved without changing its value (a block scalar such as `title: >`, or a
  quoted title that runs over two lines) stays where it is, and the URL lines go
  directly after the opening `---`. Lines for other labels, including old
  sections, are never removed; delete them by hand when you no longer want them.
* **Skipped files.** A file whose frontmatter cannot be changed safely (no
  closing `---` line followed by a newline, Windows line endings, a byte-order
  mark, or not UTF-8) gets a `WARNING:` and no line. This does not fail the run.
* **Turning it off.** Put `record_canvas_urls = false` at the top level of
  `course_settings/course_settings.toml` (above the first `[section]`). The
  default is `true`.

The tool never reads these lines. [`cp`](#copying-content-between-courses-cp)
removes them from the files it copies, because they point at the source course.

---

## Seeing what `update` would do (`--noop`)

`update --noop` (or `-n`) runs `update` against the course as it is now and
prints what it would do, without doing it. It reads the manifest and Canvas the
way a real `update` does, so it reports only what a real run would act on: the
files changed since their last sync, new files, items newer on Canvas, and any
problems. Nothing is changed in Canvas and no file is written; the manifest is
byte-for-byte the same afterwards.

```bash
markdown-to-canvas update ./my-course --noop
markdown-to-canvas update ./my-course --noop -t pages/week3.md
markdown-to-canvas update ./my-course --noop --force-uploads
```

The output is the normal `update` output with "Would upload", "Would create",
"Would sync" and so on in place of the action lines, followed by a summary:

```text
NOOP SUMMARY (nothing was changed)
  Would create:            1
  Would update:            3
  Up to date (skipped):   37
  Newer on Canvas:         0
  Problems:                0
```

"Would create" counts items that do not exist on Canvas yet; "Would update"
counts existing items that would be sent again (content, modules, course
settings, rubrics, module order and dates-only updates). "Up to date" counts
files skipped because they have not changed.

`--noop` works with every other `update` option except
`--check-as-new-course`: `-t`, `-s`, `--force-uploads`, `--force-overwrite`,
`--new`, `--config`, `--verbose` and `--yes`. It needs an API token, because it
reads the course. It exits 1 when a real `update` would report a problem
(including a [file moved without `mv`](#files-moved-without-mv)), so it can
gate a script.

It cannot show what Canvas would do with the writes it skips: dates Canvas
rejects, quizzes that need "Save It Now", and the comparisons that the course
settings make against Canvas while writing (for example a grading scheme that
already exists at the account level) are not reported.

---

## Checking a course before deploying (`--check-as-new-course`)

`--check-as-new-course` runs the entire update pipeline as a **dry run simulating a
first sync to a brand-new, completely empty Canvas course** — every file is
converted, every link resolved, every rubric / assignment-group / due-date
reference checked — but:

* **Canvas is never contacted** (works offline; no API token needed), and
* **nothing is written** (no Canvas changes, no manifest
  changes — the existing manifest is ignored so *everything* gets checked,
  not just files changed since the last sync).

```bash
markdown-to-canvas update ./my-course --check-as-new-course
```

To see what the next `update` would change in the course as it is now, use
[`--noop`](#seeing-what-update-would-do---noop) instead.

Typical use: develop a course repo over a break, run `--check-as-new-course`
periodically to catch problems, then deploy the whole course with a plain
`update` when the quarter starts. It exits nonzero when problems are found,
so it also works in scripts and pre-deploy hooks.

Problems it catches include: broken local links/images (including relative
paths that resolve outside the course repo), rubric names not
defined in `rubrics.toml`, unknown assignment groups, malformed YAML
frontmatter, missing snippets, course-flag/`published_if` errors, `<h1>`
headings, title collisions, quiz/question parse errors, module items pointing
at missing files, `due_dates` entries matching nothing, missing
`annotatable_attachment` files, unused course flags, and `pinned_resources`
entries matching nothing on disk.

What it **cannot** catch: anything only the Canvas server decides — e.g. due
dates rejected for falling outside the term, quizzes needing a manual "Save
It Now", or API permission errors. Those can still surface on the real
deploy.

`--check-as-new-course` always checks the whole repo, so it cannot be combined with
`-t`/`-s`; `--force-uploads`/`--force-overwrite` are meaningless here (every
file is already treated as new, and Canvas timestamps are never consulted)
and are rejected too.

### Checking pinned content (`--ignore-pinned-resources`)

By default the check honors [`pinned_resources`](#pinned-resources-pinned_resources)
the same way a real `update` does: pinned files are skipped without being
converted or checked, and a module that lists a pinned item can report
`some items could not be added`, because the simulated empty course never gets
that item (unless a link from other content stub-created it). When the course has pins, the check starts with a note saying how
many entries will be skipped.

Add `--ignore-pinned-resources` to treat every entry as unpinned for that one
simulated run, so pinned content is checked like everything else:

```bash
markdown-to-canvas update ./my-course --check-as-new-course --ignore-pinned-resources
```

The run starts with a note saying how many entries are temporarily unpinned
(`--verbose` also lists them). `course_settings.toml` is not changed. The entries
are still validated, so an entry a real `update` would reject still stops the
check, and an entry matching nothing on disk still produces its warning. The
option only works together with `--check-as-new-course`; with a plain `update`
or `--noop` it is an error.

A real `update` to a new, empty course still honors pins, so pinned items are
not created there. Clear `pinned_resources` before deploying the repo to a new
course.

---

## Selective sync

Use `-t` or `-s` when you only want to sync part of the course. Both flags skip the full course sync.

### `-t` — recursive (BFS)

Syncs the specified file(s) and every resource they transitively reference, following links depth-first until no new local files are found.

```bash
# Re-sync a module and everything it links to
markdown-to-canvas update . -t modules/week-1.md

# Re-sync two modules and all their dependencies
markdown-to-canvas update . -t modules/week-1.md,modules/week-2.md

# Force re-upload even for unchanged files
markdown-to-canvas update . -t modules/week-1.md --force-uploads
```

**What counts as a reference:**

* Content files (pages, assignments, discussions): all local `<img src>` and `<a href>` targets in the converted HTML
* Module files: all items listed in the module body
* Asset files: no outgoing references (assets are leaf nodes)

**Module ordering:** modules discovered during BFS are synced last, after all the content they reference has been uploaded and has Canvas IDs — the same guarantee as a full sync.

### `-s` — single target (no traversal)

Syncs only the listed file(s), with no recursive traversal. Useful when you know exactly which files changed and don't need their dependencies re-synced.

```bash
# Re-sync one page
markdown-to-canvas update . -s pages/syllabus.md

# Re-sync several specific files
markdown-to-canvas update . -s assignments/week1.md,discussions/week1-intro.md
```

### What you can name as a target

A target is a file: a page, assignment, discussion, announcement, module, asset
or quiz file, or one of `course_settings.toml`, `rubrics.toml`, `syllabus.md`
and `module_order.toml`. A file inside a quiz folder (a question file) syncs
that quiz. A folder, a snippet, a question bank and a non-`.md` file in a
content folder are skipped with a warning.

### Combining `-t` and `-s`

`-t` runs first (full BFS). `-s` runs after, independently. If `-t` already uploaded a file and updated its manifest timestamp, `-s` will skip it automatically via the timestamp check — no special coordination needed.

```bash
# Re-sync a module and all its content (via -t),
# then also sync an unrelated page (via -s)
markdown-to-canvas update . \
  -t modules/week-3.md \
  -s pages/office-hours.md
```

---

## Removing content (`prune`)

`update` never deletes anything from Canvas — if you delete or rename a Markdown
file locally, the item it created stays in Canvas and a stale entry remains in the
manifest. Use `prune` to clean those up.

```text
Usage: markdown-to-canvas prune [OPTIONS] COURSE_DIR

  Delete or unpublish Canvas items whose local source file no longer exists.

Options:
  --config PATH    Path to canvas.toml  [default: <COURSE_DIR>/course_settings/canvas.toml]
  --delete         Delete the orphaned items from Canvas
  --unpublish      Unpublish (set published=False) the orphaned items on Canvas
  --manifest-only  Remove orphaned entries from the local manifest only; never
                   touch Canvas
  -y, --yes        Record the course for a manifest that has none without asking
  --help           Show this message and exit.
```

`prune` looks for **orphans** — manifest entries whose local file is gone — which
covers both deleting a file and renaming one without `mv`. A renamed or moved
file is caught by `update` before it can create a second Canvas item (see
[Files moved without `mv`](#files-moved-without-mv)); record it with
`mv --after` rather than pruning the old entry.

You must pass exactly one of `--delete`, `--unpublish`, or `--manifest-only`;
there is no default, so the intent is always explicit. Changes are applied
**immediately** — there is no preview or confirmation prompt — so commit your
manifest first if you want an easy way to undo.

```bash
# Delete every orphaned item from Canvas
markdown-to-canvas prune ./my-course --delete

# ...or hide them instead of deleting (where the type supports it)
markdown-to-canvas prune ./my-course --unpublish

# ...or just clear stale manifest entries without touching Canvas
markdown-to-canvas prune ./my-course --manifest-only
```

Pages, assignments, discussions, quizzes, and modules can be either deleted or
unpublished. Files can only be deleted (Canvas files have no published flag).
Question banks and course-level bookkeeping entries (syllabus, course settings,
module order) are skipped with a warning and keep their manifest entry. A failure
on one item is reported but does not stop the rest of the run.

If a `--delete`/`--unpublish` orphan is **already gone** on Canvas (you deleted it
by hand, or a previous run did), that's treated as success and its stale manifest
entry is dropped — so a half-finished cleanup won't keep failing on the same item.

`--manifest-only` is a local-only escape hatch: it drops every orphaned manifest
entry **without contacting Canvas at all** (no API token or course connection
needed). Use it to clear entries the other modes leave behind — items you already
removed from Canvas manually, unsupported types, or in-use protected resources. It
ignores the in-use protection and type rules above because it never changes
anything on Canvas; it only forgets the local bookkeeping.

---

## Checking and repairing the manifest (`fix-manifest`)

`fix-manifest` repairs the manifest's connection between local files and Canvas
items. It has two jobs, chosen with options:

- `--clean` removes entries whose Canvas item is not in the course.
- `--pair-canvas-with-local` connects local files that have no entry to Canvas
  items that already exist, by title. `--force-pair` connects one file to one
  Canvas item that you name.

```text
Usage: markdown-to-canvas fix-manifest [OPTIONS] [COURSE_DIR]

Options:
  --config PATH                   Path to canvas.toml  [default: <COURSE_DIR>/course_settings/canvas.toml]
  --clean                         Remove entries whose Canvas item is not in
                                  the configured course.
  --pair-canvas-with-local        Add entries for local files that have none,
                                  pairing each with the Canvas item of the same
                                  type and title.
  --force-pair LOCAL_PATH=CANVAS_ID
                                  Pair this local file with this Canvas item (a
                                  page takes its page ID). Repeatable. Replaces
                                  an existing entry for the file.
  --apply                         Make the changes. Without it, only report
                                  what would change.
  -y, --yes                       With --clean --apply, skip the confirmation
                                  when the manifest records a different course.
  --help                          Show this message and exit.
```

At least one of `--clean`, `--pair-canvas-with-local` and `--force-pair` is
required. When several are given, the clean runs first, then the `--force-pair`
pairs, then the title matching. Without `--apply` nothing is written; the report
shows what would change. That preview already accounts for the clean, so a file
whose bad entry the clean would remove shows up as paired in the same report.

Canvas itself is only read, never changed. If listing the course fails, nothing
is changed. After `--apply`, the manifest records the configured course (see
"Which course a manifest belongs to").

```bash
# Report only: nothing is changed
markdown-to-canvas fix-manifest --clean --pair-canvas-with-local

# Do both
markdown-to-canvas fix-manifest --clean --pair-canvas-with-local --apply

# Then upload
markdown-to-canvas update
```

### Removing bad entries (`--clean`)

The manifest trusts its Canvas IDs indefinitely. An ID stops being valid when
`canvas.toml` is pointed at a different course after a sync, when the item is
deleted directly in Canvas, or when an older version of the tool recorded the
wrong type. `update` does not notice: the entry's `last_synced` says it is up to
date, so the item is skipped and every page that links to it keeps linking to the
bad ID. `--clean` finds and removes those entries.

It lists the course's pages, assignments, discussions, announcements, quizzes,
modules and files once each, then checks every manifest entry:

- **Entries with a Canvas ID** are removed when that ID is not in the course as
  that type. Pages are checked by page ID, not by URL slug, because two courses
  often have pages with the same slug.
- **Wrong type**: a file under `modules/` recorded as anything other than a
  module (and likewise `assets/` → file, `quizzes/` → quiz) is removed.
- **Syllabus**: removed when it was last synced to a different course.
- **Course settings, rubrics and module order** have no ID to check. They are
  removed only when the manifest was demonstrably used with another course (it
  records a different course, or the syllabus was synced to one), so the next
  `update` re-sends all of them.
- Anything else (for example question banks) is listed as not checked.

Removing an entry does not by itself fix the pages that link to it, because
those files are unchanged locally. So every file that links to a removed entry
(found the same way `find-local-orphans` finds links, including links that come
from snippets) is marked for re-sync, and `course_settings.toml`'s `front_page` /
`dashboard_image` sections are marked if they name one. The next `update`
re-renders those files. They are listed in the report because any edits made to
them directly in Canvas will be overwritten.

If the manifest records a different course, `--clean --apply` asks you to
confirm the switch first (or needs `--yes` when there is no terminal).

To empty the manifest completely, delete the `.manifest-*.toml` file. The next
`update` asks you to confirm the course and then treats the repo as a first sync.

### Connecting local files to existing Canvas items (`--pair-canvas-with-local`)

A local file with no manifest entry is new as far as `update` is concerned, so
`update` creates it in Canvas. That makes duplicates when the course already
holds the item. This happens after:

- `import`, which does not write manifest entries;
- `cp` from another course, when this course already has a copy of the content
  (for example because it was itself imported from Canvas);
- a lost or deleted manifest;
- moving the repo to a course that was copied from the old one inside Canvas.

`--pair-canvas-with-local` gives each such file the entry of the Canvas item
that matches it:

- **Content** (pages, assignments, discussions, announcements, quizzes) and
  **modules** match by title within the same type: a page "Syllabus" never
  matches an assignment "Syllabus". The local title is the frontmatter `title`,
  or else the file name (the folder name for a quiz), the same rule `update`
  uses. The type comes from the folder, as in `update`. Assignments that belong
  to graded discussions and quizzes are not offered as assignments.
- **Titles are compared loosely**: case, runs of whitespace, curly quotes versus
  straight ones, the different dash characters, and HTML entities such as
  `&amp;` are ignored. Pairs that match only this way are marked in the report.
- **Files under `assets/`** match by path: `assets/img/a.png` matches the Canvas
  file `a.png` in the folder `course files/img`.
- Only files the manifest has no entry for are paired, and only with Canvas
  items no entry already points to. Files matched by `.canvasignore` are left
  out.

**Several items with one title.** Local files are taken in path order. A Canvas
item whose title matches exactly is preferred; after that, published items come
before unpublished ones, then items with submissions, then the oldest (lowest
ID). Every such group is listed with the items that were not used.

**What the next `update` does.** A new entry has no `last_synced`, so the next
`update` uploads the local file over the Canvas item. That renders its links
with this course's IDs, and it also overwrites any edits made to the item
directly in Canvas. The report says how many items this applies to. A file under
`assets/` whose size equals the Canvas copy's size is marked as synced instead,
so unchanged files are not uploaded again.

**Similar titles.** For a local file left unpaired, the most similar unpaired
Canvas item of the same type is suggested when the titles are close enough
(similarity 0.6 or more). Suggestions are never applied automatically. Each one
is printed as a `--force-pair` argument, followed by a complete command that
contains all of them:

```text
Similar titles (1). These are not paired. To pair one, pass its line to fix-manifest:
  --force-pair pages/lab3.md=2   # page "Lab 3: Loops" ~ "Lab 3 - Loops" (0.88)

Or all of them at once (delete the lines you do not want):
markdown-to-canvas fix-manifest --pair-canvas-with-local --apply \
  --force-pair pages/lab3.md=2
```

The report also lists local files with no Canvas match (the next `update`
creates them), Canvas items with no local file, and existing entries whose Canvas
title differs from the local title.

### Pairing one file by hand (`--force-pair`)

`--force-pair LOCAL_PATH=CANVAS_ID` connects one local file to one Canvas item.
Give it once per pair. The path is relative to the course directory. The ID is
the number the report prints; for a page that is the page ID, not the URL slug.
A forced pair replaces an entry the file already has.

It is refused, and nothing is written, when the file is not one `update` would
sync, when the course has no item of the file's type with that ID, when another
manifest entry already points to that item, or when two `--force-pair` options
name the same file or item. Every problem is listed at once.

`--force-pair` works on its own, without title matching. Like
`--pair-canvas-with-local`, it is refused when the manifest records a different
course unless `--clean` is also given.

---

## Cleaning Word debris out of Markdown (`fix-markdown`)

Text pasted into Canvas from Word (especially Word Online) carries markup that
survives import as clutter in the Markdown, and sometimes as visible brackets
on the Canvas page:

```text
**Tip**: C[heck out our ][Finding Data](https://...)[ and ][Job Searching](https://...)[ ]{.EOP .SCXW142461653 .BCX0 ccp-props="{}"}
```

`fix-markdown` repairs this in the files already in your repo. It reads the
repo only; it needs no Canvas access.

```text
Usage: markdown-to-canvas fix-markdown [OPTIONS] [COURSE_DIR]

Options:
  --apply  Rewrite the files. Without it, only show what would change.
```

Without `--apply` it prints every line it would change (old line in red, new
in green) and writes nothing. With `--apply` it rewrites the files; run
`update` afterwards to upload them. The line above becomes:

```text
**Tip**: Check out our [Finding Data](https://...) and [Job Searching](https://...)
```

It looks at every content file, module, snippet, quiz and question-bank file
(including question files) and `course_settings/syllabus.md`. Fenced code
blocks are never changed, and neither are brackets or quotes inside
`inline code`. The escaped-quote and `<div>` changes also leave indented
(4-space) code blocks alone. Frontmatter is changed in one way only (see the first item
below). What it changes:

- **Frontmatter comment lines.** A frontmatter line that starts with `#` (such
  as the commented-out `# due_at: ...` lines that older versions of `import`
  wrote) is indented by four spaces, so VS Code stops showing it as a heading.
  Import has written them this way since 2026-09-27. A comment right after a
  multi-line value (`key: |`) is left alone, since indenting it would make it
  part of that value.

- **Word attribute blocks.** A `{...}` block containing a marker only Word
  writes (`.EOP`, `.SCXW…`, `.BCX…`, `.TextRun`, `ccp-props=…`, and similar)
  is cut down to its `#id` and `style="…"`, or removed if nothing is left. A
  span left with no attributes is unwrapped (`[text]{.EOP}` → `text`). Blocks
  without a Word marker, such as `{class="Button"}` or `{.underline}`, are left
  alone.
- **Styles that only restate the defaults.** In any `{...}` block's
  `style="…"`, the `font-size`, `font-family` and `margin-bottom` settings
  are removed, and so is a black text colour (`color: #000000`, `#000`,
  `black`, `rgb(0, 0, 0)`). Everything else in the style is kept, so centered
  images, coloured heading banners, highlights and callout boxes look the same.
  A style left empty is removed, and a span left with no attributes is
  unwrapped:
  - `[[text]{style="font-size: 12pt;"}]{style="font-size: 12pt;"}` → `text`
  - `## Why? {#why style="font-size: 14px; margin-bottom: 4px;"}` →
    `## Why? {#why}` (a fixed font-size on a heading makes it smaller than a
    normal heading)
  - `[text]{style="font-size: 24pt; background-color: #ecff00;"}` →
    `[text]{style="background-color: #ecff00;"}`

  Import removes the same settings.
- **White text with no background.** A white text colour (`color: #ffffff`,
  `#fff`, `white`, `rgb(255, 255, 255)`) is removed from a style that has no
  `background-color` (or `background`), because white text on Canvas's white
  page is invisible. It is kept when the text sits inside a span, heading or
  `:::` div that has a background, so white text in a coloured heading banner
  stays white:
  - `[**Tasks**]{style="color: #ffffff;"}` → `**Tasks**`
  - `## [Telephone]{style="color: #ffffff;"} {#telephone style="background-color: #008fc5;"}`
    is unchanged

  Import removes white text the same way.
- **Stray brackets.** In a paragraph that shows the `][` seams above, brackets
  that are not part of a link, image, styled span, footnote, task box
  (`- [ ]`) or reference link are removed. Paragraphs without such a seam are
  not touched, so `a[i][j]` or `[sic]` in ordinary prose stays.
- **Swapped links.** `[Label][https://url]( and )` becomes
  `[Label](https://url) and `.
- **Bare `<div>` tags.** `<div>` and its matching `</div>` are removed, and
  so is a `</div>` with no `<div>` before it. A line left empty is deleted. A
  `<div>` with attributes (`<div class="box">`) is kept along with its
  `</div>`.
- **Escaped quotes.** `\'` and `\"` become `'` and `"`, except in code
  (fenced, indented and inline), attribute blocks, link targets and titles, HTML tags and `$math$`. This
  changes how they look in Canvas: the escaped form renders as a straight quote,
  the plain form as a curly one (’ “ ”).
- **Line breaks that do nothing.** A backslash at the end of a line is a line
  break. One at the end of a paragraph or list item draws nothing and is
  removed. Breaks in the middle of a paragraph are kept, and so is the break
  after an image alone in its paragraph (without it the image's alt text would
  show as a caption).
- **Empty paragraphs.** Word's empty paragraphs arrive as a line ending in `\`
  followed by a line holding only `\` (two line breaks, which draw an empty
  line). In an ordinary paragraph the `\` line becomes a blank line, so the
  text above and below become separate paragraphs. Inside a list item the `\`
  line is deleted instead, because a blank line there would give every item in
  the list paragraph spacing. It is also deleted, rather than split, when a
  styled span or `**` is still open across it.
- **Spaces inside bold and italic markers.** `**Scenario: **In` becomes
  `**Scenario:** In`, and `|** Developed**` becomes `| **Developed**` (the
  first forms show their asterisks on the page). The space is moved outside
  the markers, or dropped when there is already a space outside them
  (`| ** Developed ** |` becomes `| **Developed** |`), so the word after the
  bold text is never joined to it. Markers are paired within each paragraph or
  list item; one where they do not pair up, or that contains `***` or `\*`, is
  left alone.

  If you format Markdown with the markdownlint extension in VS Code, its fix
  for spaces inside emphasis (rule MD037) deletes the space instead of moving
  it, so `**watch out **for` becomes `**watch out**for`, which shows as
  "watch outfor". Running `fix-markdown` before editing those files avoids
  this.
- **Stacked list markers.** `- - - Identify…` and `1.  1.  Think of…` (a list
  item holding only another list, which shows a stack of bullets) keep only
  the last marker, and the lines belonging to it lose the same indentation.
  The list ends up one or two levels less indented than in Canvas.

- **Horizontal rules.** The 72-dash lines pandoc writes for a horizontal rule
  become `---`. A dash line directly under text (a heading underline) or
  touching a table is left alone.
- **Grid tables.** Every grid table (the kind drawn with `+-----+` borders)
  becomes a pipe table, the same format `import` writes. Older imports wrote
  grid tables, and the attribute cleanup could leave their columns out of
  line, which makes each row show up in Canvas as one merged cell with `|`
  and `**` in it. `fix-markdown` finds the cells by their `|` separators
  rather than by column position, so it repairs those tables as well. A table
  with a cell holding more than one paragraph, a list or a heading becomes an
  HTML `<table>` instead, with the cell contents still written in Markdown.
  Only the first header row stays a header; further header rows become
  ordinary rows. A table with merged cells, or rows with different numbers
  of cells, is left unchanged and listed after the changes:

  ```text
  Grid tables not converted (1; convert these by hand):
    pages/rubric.md:42  a border has a different number of columns (merged cells)
  ```

After the changes, `fix-markdown` lists bold or italic text that has a word
joined straight onto it, which reads as one word on the page ("Tip:If"). It
can't tell where the missing space belongs, so it only reports these:

```text
Bold or italic text joined to a word (2; add the missing space by hand):
  assignments/advising-appointment-summary.md:50  **Screenshot**of
  assignments/career-exploration-assignment.md:121  in**the next 2 years**
```

The list includes a word joined before the bold text too, and
deliberate in-word emphasis such as `*note*s`; leave those as they are.

After the changes, `fix-markdown` lists styled text whose colour against its
background is below the WCAG AA contrast minimum (4.5:1 for ordinary text,
3:1 for headings). It does not change these; pick a darker banner or text
colour by hand. The check uses the cleaned files, with and without `--apply`,
so text it is about to fix is not listed:

```text
Low-contrast text (2, below WCAG AA; not changed):
  quizzes/self-care/questions/part-1.md:19  1.1:1, needs 3:1  #ffffff on #faf8f6  "Reflect"
  pages/welcome.md:12  3.5:1, needs 4.5:1  #888888 on white page  "Note"
```

Only spans, headings and `:::` divs that set a text colour or a background
are checked. A colour inherited from an enclosing span, heading or div is
used; where nothing sets one, the text is Canvas's text colour (`#2d3b45`) on a
white page. Colours the check cannot read (`hsl()`, translucent `rgba()`,
named colours beyond the basic ones, background images) are skipped, as are
links and images.

A few things are still left for hand editing, for example a bold heading whose
closing `**` got separated from it by a literal `\*`. The dry-run output is a
good place to spot them.

`import` applies the same repairs (everything except the stray-bracket and
swapped-link passes, which it has no need for since it now unwraps the spans it
strips), so newly imported courses should not contain this debris.

---

## Moving and renaming files (`mv`)

Use `mv` to move or rename files and directories within your course repo.
It handles all the bookkeeping so nothing breaks on the next `update`:

```text
Usage: markdown-to-canvas mv [OPTIONS] SRC DEST

  Move or rename a file/directory, updating the manifest and all references.

Options:
  -n, --noop     Show what would change without making any modifications.
  -v, --verbose  Print each individual change (moved file, updated link, etc.).
  --after        Record a move already made on disk (with git, a file manager
                 or an editor): SRC is gone and DEST exists. Updates
                 everything mv does except moving the files.
  --help         Show this message and exit.
```

As with the normal `mv` command, if DEST is an existing directory then SRC is
moved *into* it and keeps its own name; otherwise DEST is the new full path.
Writing DEST with a trailing `/` says "this must be an existing directory" —
`gg mv pages/a.md pages/typo/` is an error rather than a silent rename of
`a.md` to a file called `typo`.

`mv` updates:

* The file/directory on disk (via `git mv` when inside a git repo and the
  source is git-tracked; falls back to a plain filesystem move otherwise,
  e.g. for files not yet `git add`ed)
* Every manifest in the repo root (`.manifest-*.toml`) — manifest keys and `canvas_item_ids` in module entries; `mv` has no `--config`, and a rename applies to every course the repo drives
* All Markdown files — relative links, snippet references, and the `annotatable_attachment` path in an assignment's frontmatter
* `module_order.toml` — if a module file is renamed
* `course_settings.toml` — `dashboard_image` and `front_page`, if the file they point to is renamed

**Examples:**

```bash
# Rename a page
markdown-to-canvas mv pages/old-name.md pages/new-name.md

# Rename an asset directory (updates all references across the repo)
markdown-to-canvas mv assets/Lecture-Related/Unit-01 assets/lecture-related/unit-01

# Rename a quiz folder (also renames the inner .md to match)
markdown-to-canvas mv quizzes/old-quiz quizzes/new-quiz

# Move a file into an existing directory, keeping its name
# (like normal mv — this lands at pages/summer/week-1.md)
markdown-to-canvas mv pages/week-1.md pages/summer/

# Preview what would change without doing anything
markdown-to-canvas mv --noop pages/old.md pages/new.md
```

**Restrictions:**

* Both source and destination must be within the same course repo (to copy
  content into a different course, use [`cp`](#copying-content-between-courses-cp))
* Cannot move across content-type directories (e.g. `pages/` to `assignments/`)
* The destination's parent directory must already exist — this prevents accidental
  renames of intermediate path components due to typos. To rename multiple levels,
  rename them one at a time.
* The repo root is auto-detected by looking for `course_settings/course_settings.toml`

This command is purely local — it never contacts Canvas. Run `update` afterward
to push the changes.

### Recording a move made without `mv` (`--after`)

`mv --after OLD NEW` is for a file or folder that was already moved with git,
a file manager or an editor. OLD is where it used to be and NEW is where it is
now. It makes every change `mv` makes except moving anything: it rekeys every
manifest, rewrites links to OLD in other files, and updates `module_order.toml`,
`front_page`, `dashboard_image` and `pinned_resources`. `update` then keeps
using the existing Canvas items.

```bash
# The file was moved with git
git mv assignments/advising.md assignments/educational-plan/
markdown-to-canvas mv --after assignments/advising.md assignments/educational-plan/advising.md

# A folder was renamed in the file manager
markdown-to-canvas mv --after pages/week-1 pages/unit-1
```

NEW is always the actual new location, so an existing folder NEW is not
expanded to `NEW/OLD-name` the way plain `mv` does.

Links inside the moved file may have been written for its old folder or
already fixed by your editor for the new one. A link that reaches an existing
file from the new folder is left alone; a link that only reaches an existing
file from the old folder is rewritten for the new folder; a link that reaches
nothing from either is left alone.

It refuses, changing nothing, when OLD still exists (use plain `mv`), when NEW
does not exist, when no manifest has OLD, or when the two are in different
content folders. If a manifest already has an entry for NEW as well as OLD,
that course already has the duplicate: the manifest is left unchanged, both
Canvas IDs are printed, and the `update --new` command that forgets the old
entry for that course is shown. Other manifests are still updated. If every
manifest that has OLD also has NEW, nothing is changed at all.

---

## Copying content between courses (`cp`)

Use `cp` to copy pages, assignments, discussions, announcements, quizzes,
question banks or whole modules from one course repo into another. It copies
what the content needs along with it: images and other assets, snippets, and
rubrics, and the names of the group sets/group categories it uses.

```text
Usage: markdown-to-canvas cp [OPTIONS] SRC... COURSE_DIR

Options:
  -n, --noop     Show what would be copied without writing anything.
  -v, --verbose  List every file, including ones already identical in the
                 destination.
  --overwrite    Replace destination files that differ from the source
                 (snippets the destination already has are still kept).
```

SRC is one or more files or folders inside a course repo; the source course is
the repo they are in. COURSE_DIR is the destination course, as a path or a
registered course key (see [Naming a course](#naming-a-course-course_dir-the-registry-and-terms)).
Every file is copied to the **same path** in the destination
(`assignments/hw1.md` lands at `assignments/hw1.md`), so the relative links
inside it keep working.

```bash
# From inside the IT 142 repo, copy an assignment into the course registered as 143
gg cp assignments/hw1.md 143

# Copy a whole module: the module file plus every item it lists
gg cp modules/week-1.md ~/courses/it143

# See what would happen first
gg cp --noop modules/week-1.md 143
```

**What gets copied with each item:**

* Every file under `assets/` it links to or shows as an image, including images
  that come from a snippet it includes, and its `annotatable_attachment`.
* Every snippet it includes (block, inline `$...$`, and
  `PASTE_SNIPPET_INTO_FRONTMATTER`).
* For a quiz: the whole quiz folder, plus the assets and snippets its
  description and questions use. Naming any file inside the folder copies the
  whole quiz. Question banks work the same way.
* For a module: every item the module lists (pages, assignments, discussions,
  quizzes, and linked files), each with its own assets and snippets. If the
  destination has `course_settings/module_order.toml`, the module is added to
  the end of its `order` list.
* For a folder: every file in it.
* Content inside every `#if` branch counts, whatever the flags are set to.

**What is not copied:**

* Links to other pages, assignments, discussions or quizzes (outside a module's
  item list) are not followed. The link is left exactly as it is, and `cp` lists
  each one, saying whether the destination already has a file at that path. If
  it doesn't, `update` on the destination reports the broken link as an error
  and skips uploading that item until you fix it (copy the target too, or
  change the link).
* Nothing in `course_settings/` is copied except rubric blocks, the
  `module_order.toml` entry and the `group_categories` names described here.
  `cp course_settings/...` is an error.
* Files matched by the source's `.canvasignore` are skipped and listed.
* Manifests are not read or changed, and nothing is `git add`ed.

**If the destination course already has the content in Canvas**, the copied
files have no manifest entries, so `update` would create a second copy of each.
Run `fix-manifest --pair-canvas-with-local` in the destination first to connect
the copied files to the existing Canvas items (see "Checking and repairing the
manifest").

**Files that already exist in the destination.** `cp` works out the whole copy
before writing anything. A file that is byte-identical in the destination is
skipped. Markdown files are compared without their
[Canvas URL lines](#canvas-urls-in-your-files), which `cp` never copies: a copied
file loses them (and a frontmatter block that held nothing else), and a file
that differs from the destination's only in those lines counts as identical. If any file exists with *different* content, `cp` lists every such file
and copies **nothing**; re-run with `--overwrite` to replace them. The exception
is snippets: when a snippet that was pulled in as a dependency already exists in
the destination, the destination's version is kept, even with `--overwrite`, and
`cp` says so. This keeps course-specific snippets such as
`snippets/inline/CANVAS_COURSE_ID.md` correct. A snippet you name on the command
line is treated like any other file.

**Rubrics.** For each copied assignment or discussion whose frontmatter names a
rubric by title, `cp` checks the destination's `course_settings/rubrics.toml`:

* If a rubric with that title is already there, it is used and not changed. If
  its criteria or ratings differ from the source's, `cp` warns you.
* If not, the source's `[[rubrics]]` block (with its comments) is appended to
  the destination's `rubrics.toml`, which is created if needed. The rest of the
  file is left untouched.
* A numeric rubric ID only produces a warning, since the ID belongs to the
  source course.

**Group sets/group categories.** For each copied assignment or discussion whose
`group_category_id` is a name, `cp` adds that name to the destination's
`group_categories` list in `course_settings.toml` if it is not already there
(creating the key, above the first `[section]`, when the file has none). Each
name is added once and reported; the rest of the file is left untouched. The
next `update` on the destination creates the group set/group category on Canvas;
you still put students into its groups there. A numeric `group_category_id` is
not added and gets a warning instead.

**Warnings.** Copied files are never edited. `cp` warns about values that won't
work in the destination:

* an `assignment_group_id` name that the destination's `course_settings.toml`
  does not define, and numeric `assignment_group_id`, `group_category_id` or
  `final_grader_id` values (a `group_category_id` *name* is added to the
  destination instead, as described above);
* course flags (in `#if` directives or `published_if`) that the destination does
  not define;
* items whose dates are set in the source's `due_dates` or `relative_due_dates`
  (those dates stay in the source's `course_settings.toml`);
* an item with the same title and type as a different file already in the
  destination;
* absolute Canvas URLs that point at the source course (`/courses/<id>/...`),
  which are common in imported courses;
* [date placeholders](#quoting-due-dates-in-text-replace_date_with) with an
  `item=` that names no entry of the destination's `due_dates` (in the file or a
  snippet it includes).

`cp` never contacts Canvas. Run `update` on the destination course afterwards
to upload what was copied.

---

## Finding unreferenced content

Two subcommands answer "what is nothing pointing at?", from opposite sides.
Both are read-only: neither deletes or changes anything.

Both are **non-transitive**. They report only things that nothing at all
references. An image linked from a page that is itself unreferenced is *not*
reported — the image has an inbound link. Run the command again after acting on
its output to find the next layer.

### `find-local-orphans` — the repo

Reads the course repo on disk. No Canvas call, no API token, works offline.

```bash
markdown-to-canvas find-local-orphans path/to/course-repo
markdown-to-canvas find-local-orphans 142     # a registry key
markdown-to-canvas find-local-orphans         # inside the course (walks up)
```

```text
Note: snippets, modules, course settings, question banks, quizzes and
announcements are never listed here — they are excluded by design (see
README).

Unreferenced local files (3):

  Assets:
    - assets/handouts/2024-syllabus.pdf
    - assets/old-diagram.png
  Pages:
    - pages/draft-week9.md
```

Every run leads with that note, so an empty report is never mistaken for
"everything in the repo is referenced".

**What can be reported:** files under `assets/`, `.md` files in the content
folders (`pages/`, `assignments/`, `discussions/`, …). Quizzes and announcements
are never reported (see below), though both are still scanned for links.

**What is scanned for references:** content files, `modules/`, `snippets/`,
quizzes and their question files, question banks and their question files,
`course_settings/syllabus.md`, and the `front_page`, `dashboard_image` and
`pinned_resources` keys in `course_settings.toml`. Markdown links, raw HTML
`<img src>`/`<a href>`, module item lists, snippet includes, and an
assignment's `annotatable_attachment` all count as references. `due_dates`
entries do not — they match content by title, not by path.

**What is never reported**, by design:

* **Snippets.** A snippet is a library file. "Nothing includes it this term" is
  not a reason to delete it.
* **`modules/` and `course_settings/`.** These are the roots — nothing in a repo
  ever links *to* a module file or the syllabus, so listing them would be noise.
* **Quizzes and announcements.** Announcements are rarely linked to, and a quiz is
  usually reached from a module or taken directly in Canvas, so "unreferenced"
  is not a deletion signal for either. Their contents still count: an asset
  used only inside a quiz or announcement is not reported.
* **Question banks.** Quizzes embed their questions directly; there is no "draw
  N from bank X" reference anywhere in the format, so every bank would be
  reported on every run.
* **Anything in `pinned_resources`**, including everything under a pinned
  folder.
* **Anything matched by `.canvasignore`.**

The command errs toward saying nothing rather than saying something wrong. Links
inside an inactive course-flag branch (`#if` that currently evaluates false)
still count as references, so turning a flag off never makes content look
deletable.

**Errors are listed last.** A file that cannot be parsed or converted has its
links left unfollowed, which can make something it uses look unreferenced. Those
files are named at the bottom of the report, after the findings, so they are hard
to miss:

```text
Errors (1) — these files could not be scanned, so the results above may be incomplete:

    - announcements/no-hybrid-participation.md : timed out after 20s - check for nested []s
```

Conversion is capped at 20 seconds per file. Well-formed course content converts
in well under a second; the cap exists because a run of nested square brackets
makes Pandoc backtrack exponentially — roughly 3x per level, so nine levels takes
*minutes* on a file of a few hundred bytes. Runs like that come from Canvas
exports (see [IMSCC import](#imscc-import)); `update` rarely trips over one
because it skips files whose mtime is unchanged, but this command re-converts
everything on every run. If a file times out, collapse the bracket run — the
brackets carry no formatting.

Nothing in the report is automatically safe to delete — it is a list of things
worth *looking at*. Check them by hand before removing anything.

#### `-v` / `--verbose` — showing what refers to what

`-v` adds a second section listing every *referenced* file with the files that
refer to it. It comes first, so the unreferenced list stays at the bottom of the
output where it is easy to find.

```bash
markdown-to-canvas find-local-orphans -v path/to/course-repo
```

```text
Note: snippets, modules, course settings, question banks, quizzes and
announcements are never listed here — they are excluded by design (see
README).

Referenced local files (3):

  Assets:
    - assets/logo.png : pages/home.md
  Pages:
    - pages/home.md : course_settings/course_settings.toml, modules/week1.md
  Quizzes:
    - quizzes/midterm/midterm.md : course_settings/course_settings.toml (pinned_resources)

Unreferenced local files (2):

  Assets:
    - assets/old-diagram.png
  Pages:
    - pages/draft-week9.md
```

Use it to check *why* something is not being reported — a page you expected to
see listed as an orphan will show the file that still links to it.

The two sections together cover exactly the same set of files: everything that
could be reported as an orphan is in one list or the other. Snippets, modules,
course settings and question banks are in neither, since they can never be
reported (see above). A pin shows up as a referrer labelled
`(pinned_resources)`, since a pin is what is keeping that file off the orphan
list.

### `find-canvas-orphans` — the live course

Queries Canvas and reports resources in the live course that nothing else in
the course references.

```bash
markdown-to-canvas find-canvas-orphans path/to/course-repo
markdown-to-canvas find-canvas-orphans 142    # a registry key, or omit it inside the course
```

It scans page, assignment, discussion, and quiz HTML for internal Canvas links,
follows module item membership, and checks the front page and syllabus.
Resources with zero inbound references are reported with their publish state and
a link.

Use this one to find leftovers from before the repo existed, or content someone
added through the Canvas web UI. Use `find-local-orphans` for the repo you
actually edit.

---

## Content file format

Content files (`pages/`, `assignments/`, `discussions/`, `modules/`, quizzes, and
questions) use **YAML frontmatter** followed by a **Markdown body**. Course-level
settings live in `course_settings.toml` and use **TOML**.

> **Subfolder support:** `pages/`, `assignments/`, and `discussions/` can contain
> arbitrarily nested subfolders for local organisation. Canvas uses a flat namespace,
> so the tool flattens everything on upload. If two files within the same content
> type share the same title (from frontmatter, or filename if no title is set), the
> tool will print an error and abort — rename one of them or give them different
> `title:` values. Module and quiz directories remain flat.

Every example below lists **all available options** with an inline comment for each.
To create a new file, copy the whole block and then delete, edit, or replace the
options you don't want. **Every field is optional** unless a comment says otherwise —
omitted fields are simply left unchanged in Canvas (and `title` falls back to the
filename). All dates are ISO 8601 strings; include a timezone offset (e.g. `-08:00`)
to avoid surprises.

> **Tip — commenting out content:** to exclude content from Canvas — temporarily,
> or per course offering — use **course flags**: wrap the region in
> `<!-- #if flag -->` … `<!-- #endif -->` with a flag defined in
> `course_settings.toml`. This works everywhere, including the structured lists
> the tool parses itself: quiz question links, module items, and question
> `# Answers` entries inside a false branch are skipped (not uploaded, not
> published). See
> [Course flags — conditional content](#course-flags--conditional-content-if--elif--else--endif).
>
> Relatedly, regular fenced code blocks are always literal: links, headings,
> and snippet references (`$path.md$`) inside ```` ``` ```` fences are shown
> as-is, never expanded or treated as quiz questions / module items.

### `course_settings.toml`

Placed inside the `course_settings/` folder (i.e. `course_settings/course_settings.toml`).
Drives the course's own settings: identity, dates, visibility, grading scheme,
assignment groups, and policies. Applied before any content is uploaded.

Edits to this file are change-detected **per section**: only the parts whose
values actually changed are re-sent to Canvas. Flipping a `[course_flags]`
value, editing one `due_dates` entry, or adding a comment does *not* re-send
course metadata, re-upload the dashboard image, or touch the other sections.
(Conversely, editing the `dashboard_image` file itself — without touching the
TOML — *does* re-upload it.)

> **Commented-out settings after an `import`.** A Canvas cartridge carries more
> course settings than this tool uploads. `import` records all of them, but
> writes anything it will not send to Canvas as **comments**, in two labelled
> groups near the top of the file:
>
> ```toml
> # Website title used by `publish`. Not uploaded to Canvas; it exists
> # because `title` below is commented out.
> title_for_publish_to_website = "Intermediate Programming"
>
> # --- Optional overrides; uncomment to replace what your school set ---
> # title = "IT-CS142 OL1 6563 - SU26 - Intermediate Programming"
> # course_code = "IT-CS142 OL1 6563"
>
> # --- Usually admin-only; uncomment only if your Canvas role may set them ---
> # Canvas reserves these to admins at many schools. If your account isn't
> # allowed to change one, Canvas rejects it and `update` reports which.
> # start_at = "2026-04-06T07:00:00"
> # conclude_at = "2026-08-27T07:00:00"
> # is_public = false
>
> # --- Import-only settings, kept for round-trip fidelity ---
> # Read-only in Canvas; these cannot be changed.
> # last_modified = "2025-08-01"
> # root_account_uuid = "BhFU8G3kLiIaPccavNtu4PL9qD7pMpewi1WBKZvh"
> #
> # Not uploaded by markdown-to-canvas; editing these has no effect.
> # storage_quota = 524288000
> # show_total_grade_as_points = false
> ```
>
> The three groups behave differently:
>
> * **Optional overrides** (`title`, `course_code`) *are* uploaded if you
>   uncomment them. Schools normally populate these per section, and their
>   values carry the section number and term, so `import` leaves them commented
>   so a sync cannot overwrite that. Uncomment only if you want this tool to own
>   the field.
> * **Usually admin-only** (`start_at`, `conclude_at`,
>   `restrict_enrollments_to_course_dates`, `is_public`,
>   `is_public_to_auth_users`, `open_enrollment`, `self_enrollment`,
>   `usage_rights_required`) are also uploaded if you uncomment them, but Canvas
>   often reserves them to admins — see "Settings your Canvas account isn't
>   allowed to change" above. Uncomment one only if your role can set it.
> * **Import-only settings** do nothing when uncommented — they are ignored on
>   upload. Some of them are settings Canvas would probably accept; they are
>   unimplemented rather than impossible. See `TODO.md`.
>
> `title_for_publish_to_website` sits above both groups and is **live but
> Canvas-free**: `publish` uses it for the website's title, and nothing ever
> uploads it, so editing it cannot affect the course. `import` seeds it with the
> cartridge's course name. `publish` resolves its title as `title` →
> `title_for_publish_to_website` → `name` → `course_code` → the repo folder
> name, so uncommenting `title` overrides it.
>
> Re-running `import` over an existing repo rewrites the file, so edits to these
> commented lines are not preserved.

> **Settings your Canvas account isn't allowed to change.** Canvas restricts
> some course fields to admins — which ones depends on how your school
> configured the teacher role. Common examples are the visibility flags
> (`is_public`, `is_public_to_auth_users`), the course dates (`start_at`,
> `conclude_at`, `restrict_enrollments_to_course_dates`), and the enrollment
> flags (`open_enrollment`, `self_enrollment`). Canvas rejects the whole update
> if it contains even one of them, without saying which, so `update` retries the
> fields one at a time: everything you *are* allowed to set still gets applied,
> and the run warns with the exact list it was refused, e.g.
>
> ```
>   WARNING: Canvas refused these course_settings fields (is_public, start_at) —
>   your Canvas account lacks permission to change them on this course. …
> ```
>
> Comment those keys out of `course_settings.toml` to silence the warning, or
> ask a Canvas admin to set them (or to grant your role the permission).

```toml
# course_settings/course_settings.toml — TOML syntax. Every key is optional.

# ── Repo format (written by `import` and `upgrade`; do not edit) ─────────
# These come first in the file. They are never sent to Canvas.
format_version = 2                                 # the repo's file-format version
created_by     = "0.2.1"                           # tool version that ran `import`
upgraded_by    = ["0.2.2 on 2026-09-20: 1 -> 2"]   # one entry per `upgrade` run

# ── Course identity & display ────────────────────────────────────────────
title        = "Intro to Programming"          # Canvas course name
course_code  = "CS 101"                        # short code shown in the UI
start_at     = "2025-01-06T00:00:00-08:00"     # course start date
conclude_at  = "2025-03-20T23:59:00-07:00"     # course end date
default_view = "wiki"   # landing page: feed | wiki | modules | syllabus | assignments
front_page   = "pages/welcome.md"  # the wiki home page (takes effect when default_view = "wiki")
                                   #   also marks the page as referenced, so find-local-orphans
                                   #   does not report your landing page as unused
license      = "private"  # private | public_domain | cc_by | cc_by_sa | cc_by_nc
                          #   | cc_by_nc_sa | cc_by_nd | cc_by_nc_nd
dashboard_image = "assets/course-banner.png"    # image shown on the Canvas Dashboard card

# ── Visibility & enrollment ──────────────────────────────────────────────
is_public               = false   # course visible to the public
is_public_to_auth_users = false   # visible to any logged-in user
public_syllabus         = false   # syllabus visible to the public
public_syllabus_to_auth = false   # syllabus visible to any logged-in user
open_enrollment         = false
self_enrollment         = false

# ── Grades ───────────────────────────────────────────────────────────────
grading_standard_enabled = true   # use a letter-grade scheme
# grading_standard_id is NOT read from this file — it is resolved from
# [[grading_standards]] below, by title, against the course and its Canvas
# account chain. `import` no longer writes it (the exported value is the source
# course's id, meaningless elsewhere), and any value left in an older repo is
# ignored rather than uploaded.
hide_final_grade         = false  # hide running total from students
hide_distribution_graphs = false  # hide grade-distribution graphs
# Weight the final grade by assignment group ("percent") or grade on raw
# points ("equal"). Usually you can omit this: if any [[assignment_groups]]
# entry below has a group_weight, weighting is turned on automatically.
# Set it explicitly only to force weighting OFF while keeping the weights:
# group_weighting_scheme = "equal"

# ── Discussions / forums / wiki ──────────────────────────────────────────
allow_student_discussion_topics  = true
allow_student_discussion_editing = true
allow_student_forum_attachments  = true
allow_student_wiki_edits         = false
lock_all_announcements           = false

# ── Announcements on the home page ───────────────────────────────────────
show_announcements_on_home_page = false
home_page_announcement_limit    = 3

# ── Access windows ───────────────────────────────────────────────────────
restrict_student_future_view         = false  # hide course before start_at
restrict_student_past_view           = false  # hide course after conclude_at
restrict_enrollments_to_course_dates = false

# ── Miscellaneous ────────────────────────────────────────────────────────
syllabus_course_summary = true    # show the auto course summary on the syllabus
usage_rights_required   = false   # require usage rights on uploaded files
enable_course_paces     = false

# ── Course navigation (the left-hand sidebar) ────────────────────────────
# Inline array of objects, one per tab, in the order they should appear.
# Name each tab with `id` or `label` (they're interchangeable) — just type the
# tab's name as you see it in Canvas, whether it's a built-in tab or an external
# tool; matching is case-insensitive. Omit `hidden` to leave a tab visible.
#
# IMPORTANT: this is a top-level key, so it MUST appear BEFORE any [section]
# or [[section]] header below (e.g. [late_policy], [[grading_standards]]).
# In TOML, every key after a section header belongs to that section. If it ends
# up under a section anyway (as in repos imported by older versions), `upgrade`
# moves it to the top level once. Other commands do not move it, and a nested
# tab_configuration is not applied.
tab_configuration = [
    { id = "Home" },
    { id = "Modules" },
    { id = "Assignments" },
    { id = "Grades" },
    { id = "Zoom" },                    # an external (LTI) tool — same syntax
    { id = "Files", hidden = true },    # hide a tab from students
    { id = "Discussions", hidden = true },
]

# ── Centralized due dates ───────────────────────────────────────────────
# Manage unlock/due/lock dates for assignments, discussions, and quizzes in
# one place instead of editing each file's frontmatter individually.
# Each entry is an inline table with the item's title and up to three dates.
# An empty string means "leave alone" — any frontmatter value or existing
# Canvas value is preserved. These override any dates in frontmatter.
# The optional `type` field disambiguates if two items share a title
# (valid values: assignment, discussion, quiz).
#
# Use `markdown-to-canvas list-titles <COURSE_DIR>` to see all available titles.
#
# IMPORTANT: like tab_configuration, this is a top-level key and must appear
# BEFORE any [section] or [[section]] header.
due_dates = [
    { name = "Week 1 Problem Set", unlock_at = "2025-01-27T00:00:00-05:00", due_at = "2025-02-01T23:59:00-05:00", lock_at = "2025-02-08T23:59:00-05:00" },
    { name = "Week 1 Discussion", type = "discussion", unlock_at = "NONE", due_at = "2025-02-03T23:59:00-05:00", lock_at = "CREATE_NONE_THEN_KEEP" },
    { name = "Midterm Quiz", type = "quiz", unlock_at = "NONE", due_at = "2025-03-01T23:59:00-05:00", lock_at = "CREATE_NONE_THEN_KEEP" },
]

# ── Group sets/group categories ─────────────────────────────────────────
# Names of the course's group sets/group categories. `update` creates any
# that the Canvas course lacks (empty; add students to groups in Canvas).
# A group_category_id name in a discussion or assignment must be listed here.
# See "Group sets/group categories" below. Top-level key: keep it BEFORE any
# [section] or [[section]] header.
group_categories = ["Project Groups"]

# ── Default post policy (when grades become visible to students) ──────────
[default_post_policy]
post_manually = true   # true = grades hidden until you post them; false = automatic

# ── Late / missing submission policy ─────────────────────────────────────
[late_policy]
missing_submission_deduction_enabled    = false
missing_submission_deduction            = 0.0    # percent deducted for missing work
late_submission_deduction_enabled       = false
late_submission_deduction               = 0.0    # percent deducted per interval
late_submission_interval                = "day"  # "day" or "hour"
late_submission_minimum_percent_enabled = false
late_submission_minimum_percent         = 0.0    # floor: never deduct below this %

# ── Relative due dates (see "Generating due dates from offsets") ─────────
# Offsets from the start of the term; `generate-due-dates` turns them into the
# absolute dates of the due_dates table above. `import` writes an empty one.
[relative_due_dates]
days_of_week = ["Mon", "Wed"]
lock_relative_default = "+7 CALENDAR_DAY"
default_unlock_time = "00:00"   # time of day for unlock/lock dates (an explicit
default_lock_time = "23:59"     # due time or ABS_TIME wins)
# When announcements post (see "Scheduling announcements from the term dates"):
# default_post_time = "08:00"
# Dates in due_dates on or before this are not rescheduled ("" = no cutoff):
# dont_reschedule_dates_before = "YYYY-MM-DD"

[relative_due_dates.tables.default]
items = [
    { name = "Week 1 Problem Set", relative_to = { type = "START_OF_QUARTER" }, offsets = ["+1 CLASS_DAY"] },
]

# ── Course flags (conditional content) ───────────────────────────────────
# Boolean switches referenced by <!-- #if flag --> directives in Markdown
# bodies; flip one value here to switch the whole course between offerings.
# Names must be identifiers ([A-Za-z_][A-Za-z0-9_]*); values must be booleans.
# See "Course flags — conditional content" below for the directive syntax.
[course_flags]
in_person_class = true
hybrid          = false

# ── Grading standards (letter-grade schemes) ─────────────────────────────
# Array-of-tables. `data` is a list of [label, minimum-fraction] rows, highest
# first — fractions in 0..1, matching what `import` writes and what Canvas
# returns when you read a scheme back (0.90 means 90%). The tool rescales them
# to the 0..100 form Canvas's create endpoint wants. The first standard listed
# here becomes the course's grading standard.
#
# Entries are matched BY TITLE against the standards the course can already
# use — its own, plus every Canvas account above it — so a scheme your college
# publishes is reused, not cloned into the course. A match is verified against
# `data` first: if any band differs, nothing is changed and the mismatch is
# reported on every update until the .toml and Canvas agree.
[[grading_standards]]
title = "Standard Scale"
data = [
  ["A", 0.90],
  ["B", 0.80],
  ["C", 0.70],
  ["D", 0.60],
  ["F", 0.0],
]
points_based   = false   # optional: scheme is points-based rather than percent
scaling_factor = 1.0     # optional: used together with points_based

# ── Assignment groups (grade categories & weighting) ─────────────────────
# Giving any group a group_weight automatically enables weighted grading for
# the course (the percentages then show on the Assignments page); see
# group_weighting_scheme in the Grades section above to override that.
[[assignment_groups]]
title        = "Homework"
position     = 1         # display order (lowest first)
group_weight = 40.0      # percent of the final grade
# Optional drop rules — drop_type is "drop_lowest" or "drop_highest":
[[assignment_groups.rules]]
drop_type  = "drop_lowest"
drop_count = 1

[[assignment_groups]]
title        = "Exams"
position     = 2
group_weight = 60.0
```

`id` and `label` are interchangeable, and matching is **case-insensitive** — just
type the name shown in the sidebar. That name resolves to a built-in tab id first
(`announcements`, `assignments`, `chat`, `collaborations`, `conferences`,
`discussions`, `files`, `grades`, `groups`, `modules`, `outcomes`, `pages`,
`people`, `quizzes`, `syllabus`, `home`, `settings`), and otherwise to any tab's
display label — which is how external tools (Zoom, Panopto, etc.) and renamed
built-ins (e.g. Conferences shown as "BigBlueButton") are matched. `home` and
`settings` are always shown and can't be moved or hidden. Only reordering and
hiding are supported — tabs can't be created here; any entry that doesn't match a
tab already in the course is skipped with a warning.

> **Edge case:** because a built-in id is matched before a tool label, if a course
> happened to have an external tool named exactly like a built-in tab id (e.g. a
> tool literally named "assignments"), the built-in wins and there's currently no
> way to target the tool in that clash. This is extremely unlikely; mentioned only
> for completeness.
>
> **Imported external tools may need a label filled in.** Canvas does not export
> the names of external tools that are used only in course navigation, so on
> `import` such tabs are written with an empty `label = ""` (their original id is
> kept for reference) and a warning is printed. Fill in each label with the tool's
> name as it appears in the destination course — e.g. `{ label = "Panopto", id =
> "context_external_tool_g…" }` — to position or hide it; until then sync leaves
> that tab untouched. The [`create-tool-aliases`](#resolving-external-tool-labels-create-tool-aliases)
> subcommand can generate a complete `tab_configuration` block with labels
> filled in from a Canvas course where you have already imported the IMSCC.

#### Centralized due dates

The `due_dates` array lets you manage `unlock_at`, `due_at`, and `lock_at` for
all assignments, discussions, and quizzes in one place. Each entry names a
content item by its `title` (from frontmatter); an optional `type` field
(`assignment`, `discussion`, or `quiz`) disambiguates if two items share a
title. Centralized dates override any dates set in frontmatter.

Each date field (`unlock_at`, `due_at`, `lock_at`) accepts either a date string
or one of these sentinel values (case-insensitive):

| Value | Behaviour |
| --- | --- |
| `"2025-02-01T23:59:00"` | Set this date on Canvas |
| `"NONE"` | Actively **clear** this date on Canvas |
| `"KEEP"` | Never send this field, whether the item is new or already exists. A brand-new item gets whatever Canvas defaults to (or whatever the frontmatter sets) |
| `""` (empty string) | Same as `KEEP`, but prints a warning suggesting you use an explicit value |
| `"CREATE_NONE_THEN_KEEP"` | Clear the date when the item is first created on Canvas; on every later update, act as `KEEP` |
| `"NONE"` | Clear the date on every update, not just on create |

A [checkpointed discussion](#discussion-checkpoints) has two due dates, so
its entry uses `reply_to_topic_due_at` and `reply_to_others_due_at` instead of
`due_at`, with the same values and sentinels; `unlock_at` and `lock_at` apply
to both checkpoints:

```toml
due_dates = [
    {name = "Unit 02 Forum", type = "discussion", unlock_at = "KEEP", reply_to_topic_due_at = "2026-10-10T23:59:00-07:00", reply_to_others_due_at = "2026-10-12T23:59:00-07:00", lock_at = "KEEP"},
]
```

A `due_at` in the entry of a checkpointed discussion is an error, and so are
the two checkpoint keys in the entry of anything else; the item is then neither
uploaded nor has its dates sent. Write dates with their UTC offset (as above):
Canvas reads a checkpoint date without one in the course's time zone.

`KEEP` and `CREATE_NONE_THEN_KEEP` behave identically for an item that already
exists on Canvas. They differ only on the first upload of a new item.
`CREATE_NONE_THEN_KEEP` is useful for `lock_at` — it clears any lock date
imported from a previous term when the assignment is first created, but leaves
it alone if you later set one by hand in Canvas.

If Canvas rejects the due dates (e.g. `due_at` falls outside existing
`unlock_at`/`lock_at` availability dates), the tool retries the upload without
date fields and prints a warning. The content is still synced; only the dates
are skipped.

Every `update` checks the `due_dates` table against Canvas, but each item's
last-applied dates are cached in the manifest, so **only entries you actually
changed produce API calls** — editing one due date out of dozens updates one
item. (The first run after upgrading to a version with this cache seeds it by
applying every entry once.) A rejected date is deliberately *not* cached: it is
retried, and re-warned about, on every run until you fix it.

**Deleting** a `due_dates` entry does not clear anything on Canvas — it means
"stop managing this item's dates here". The run after the deletion prints a
one-time notice (`NOTICE: due_dates entry for "…" was removed — leaving Canvas
dates as-is`) so the change is visible.

During `update`, the tool prints warnings for:

* A `due_dates` entry whose `name` doesn't match any content file (typo or
  stale entry). [Virtual entries](#virtual-entries-named-dates) are not
  reported.
* An assignment, discussion, or quiz that has **no** corresponding `due_dates`
  entry (so you know what's not yet tracked centrally).

Use [`list-titles`](#listing-content-titles-list-titles) to see all available
titles and their current due dates.

##### Virtual entries (named dates)

An entry with `virtual = true` names a date that is not the date of any
assignment, discussion or quiz, such as the start of a week or the last day to
withdraw. [Date placeholders](#quoting-due-dates-in-text-replace_date_with) can
quote it, and `update` never sends it to Canvas or warns that it matches no
content file. `generate-due-dates` writes one for each
[virtual item](#virtual-dates-virtual--true) of a relative table; you can also
write them by hand:

```toml
due_dates = [
    { name = "Start_of_week_3", virtual = true, due_at = "2026-10-12T00:00:00-07:00" },
    { name = "Last day to withdraw", virtual = true, due_at = "2026-11-13T17:00:00-08:00" },
]
```

A virtual entry may have only `name`, `virtual`, `due_at` and `only_if`.
`update`, `publish`, `list-titles` and `generate-due-dates` check every virtual
entry first (including one whose `only_if` does not apply to this run) and stop,
listing every problem and changing nothing, when:

* it has `type`, `unlock_at` or `lock_at`;
* its `due_at` is missing, empty, `NONE`, `KEEP`, `CREATE_NONE_THEN_KEEP` or
  not a date;
* `virtual` is not `true` or `false`;
* its name is the title of an assignment, discussion or quiz (not counting
  files excluded by `.canvasignore`);
* its name is also the name of an ordinary `due_dates` entry.

Two virtual entries may share a name when `only_if` picks one of them for each
course. A hand-written virtual entry that no relative table produces is listed
by `generate-due-dates` among the entries the table did not produce, like a
hand-written ordinary entry; add its name to the table's `ignore` list to
silence that.

If you plan the term as offsets ("due four class days after the start of the
quarter, locks a week later") rather than as calendar dates, the
[`generate-due-dates`](#generating-due-dates-from-offsets-generate-due-dates)
command computes this table from a relative schedule at the start of each term.
After that you edit `due_dates` by hand as usual.

#### Quoting due dates in text (`replace_date_with`)

Instructions often repeat a due date in the body ("Complete step 5 by Monday,
October 27"). Typed by hand, that text goes stale when the dates move next term.
A date placeholder fills it in from the `due_dates` table instead:

```markdown
[**Complete Step 5 by [Oct 27]{.replace_date_with}**]{style="background-color: #fbeeb8;"}

Career Exploration is due [Oct 19]{.replace_date_with item="Career Exploration Assignment" format="%A, %B %-d"}.
```

A placeholder is a Pandoc span with the class `replace_date_with`. `update` and
`publish` replace the whole span (brackets, text and attributes) with the date,
as plain text; nothing of the span reaches Canvas. The text inside the brackets
is ignored. It is only there so the file reads sensibly in an editor preview,
and it must not contain `[` or `]`. A placeholder can sit inside other spans or
emphasis, as in the first line above.

| Attribute | Meaning |
| --- | --- |
| `item` | The `name` of a `due_dates` entry. Leave it out in an assignment, discussion or quiz (including a quiz's question files) to mean that item's own entry, found by its title the way `update` finds it. Pages, announcements, the syllabus and question banks have no entry of their own, so they must give `item`. |
| `type` | `assignment`, `discussion` or `quiz`. Needed only when two entries share a name; it picks the entry with that type (an entry with no `type` matches any). A placeholder with `type` never matches a [virtual entry](#virtual-entries-named-dates). |
| `field` | `due_at` (the default), `unlock_at` or `lock_at`. For a [checkpointed discussion](#discussion-checkpoints), `due_at` means its `reply_to_others_due_at`, the discussion's overall due date; its earlier reply-to-topic date cannot be quoted. |
| `format` | A [strftime](https://docs.python.org/3/library/datetime.html#format-codes) format. When left out, the course-wide default is used. |

Only entries in `due_dates` can be quoted, and they are named by title, so
moving or renaming files with `mv` does not affect placeholders. Renaming an
item's title does: update the placeholders that name it. Entries removed by
[`only_if`](#only_if-excluding-a-due_dates-entry-by-flag) for the course being
updated cannot be quoted. [Virtual entries](#virtual-entries-named-dates), which
name dates that belong to no assignment, can be quoted. The default format ends
in a time ("by 11:59 PM"), so give one without it when quoting a date such as
the start of a week:

```markdown
Week 3 begins [Oct 12]{.replace_date_with item="Start_of_week_3" format="%A, %B %-d"}.
```

The course-wide default format is the top-level `replace_date_with_format` key
of `course_settings.toml`, which `import` and `upgrade` write:

```toml
# Date format (strftime) for [text]{.replace_date_with} placeholders that give no format=
replace_date_with_format = "%A, %B %-d by %-I:%M %p"
```

That gives `Tuesday, October 27 by 11:59 PM`. Without the key, the same default
applies. `%-d`, `%-m`, `%-H`, `%-I`, `%-M` and `%-j` drop the leading zero on
every platform. The date is shown in the clock time and UTC offset written in
`due_dates`, with no time-zone conversion: `2026-10-27T23:59:00-07:00` is shown
as 11:59 PM on October 27. Everything `generate-due-dates` writes is in the term
file's time zone, so that is the course's local time.

A placeholder that cannot be filled in is an error: no entry with that name, a
name shared by several entries without `type=`, a missing `item` in a file that
has no entry of its own, a field set to `NONE`, `KEEP`, `CREATE_NONE_THEN_KEEP`
or `""`, a value that is not a date, or an unknown attribute. `update` does not
upload that file, keeps going with the others, and exits with an error at the
end. `publish` lists every such error and builds nothing. Placeholders inside
code (fenced blocks or `` `inline code` ``) are left alone. Placeholders are
replaced in the bodies of pages, assignments, discussions, announcements, the
syllabus, quizzes and question files, in module files, and in snippets those
include. They are not replaced in frontmatter.

In a module file a placeholder can go in a heading, a text-header list line, or
a link's text, and since a module has no `due_dates` entry of its own it must
give `item`:

```markdown
## Week 6: [FIRST_DAY]{.replace_date_with item="Academic Skill Lab #1: Reflection" format="%A, %B %-d"}
```

Module item titles are plain text in Canvas, so the date goes in exactly as the
format produces it (in other files it is Markdown-escaped first). `publish`
replaces placeholders written in the module file itself, but not ones that come
from a snippet the module file includes, because `publish` does not yet expand
snippets in module files (a known bug).

When a quoted date changes (you edit `due_dates`, run `generate-due-dates`,
flip a flag that changes which entries apply, or change
`replace_date_with_format`), the next `update` re-uploads exactly the files whose
quoted text changed, even though the files themselves did not change. The
manifest records each file's quoted dates for this (`dates_used`). These
re-uploads go through the usual [overwrite protection](#canvas-overwrite-protection).

`generate-due-dates` also checks every placeholder against the dates it is about
to write, and [`cp`](#copying-content-between-courses-cp) warns about
placeholders that name an entry the destination's `due_dates` lacks.

#### Pinned resources (`pinned_resources`)

Re-syncing a quiz **deletes and re-creates every question**, which disconnects
existing student submissions from the questions. Once students have started a
quiz, you usually never want the tool to touch it again. The top-level
`pinned_resources` array freezes content so it is **never uploaded**:

```toml
pinned_resources = [
    "quizzes/01-getting-to-know-you",           # a folder pins everything inside it
    "pages/exam-instructions.md",               # or pin a single file
]
```

Paths are **relative to the repo root**. A folder entry covers every file
under it (for a quiz: the quiz `.md` and all its question files); pinning the
quiz's `.md` file directly works too. Any content type can be pinned — pages,
assignments, discussions, quizzes, question banks, modules, assets, the
syllabus.

While a resource is pinned:

* **It is never uploaded.** The pin wins over `--force-uploads` and over
  naming the file explicitly with `-t`/`-s`. The *only* way to sync it again
  is to remove it from `pinned_resources`.
* **You get a soft warning, not an error.** When the resource has local
  changes that would otherwise upload, `update` prints
  `WARNING: … pinned (pinned_resources in course_settings.toml); NOT uploaded`,
  lists the skipped resources in an end-of-run summary, and continues; the run
  still succeeds. An up-to-date pinned resource stays silent.
* **`prune` won't delete or unpublish it**, even if you delete the local file
  (`prune --manifest`, which never contacts Canvas, is exempt).
* **`mv` keeps the pin attached**: moving or renaming a pinned resource
  rewrites its `pinned_resources` entry along with the manifest and links.
* **`update --check-as-new-course` skips it too**, unless you add
  [`--ignore-pinned-resources`](#checking-pinned-content---ignore-pinned-resources).

A `pinned_resources` entry that matches nothing in the repo produces a warning
(typo protection); it is not an error, since a pin may deliberately outlive
its local file to keep `prune` away from the Canvas object.

**You cannot pin an individual quiz question.** A quiz (or question bank)
syncs as a single unit, so a pin on a file inside its folder — e.g.
`"quizzes/my-quiz/questions/q1.md"` — could not be honored: the quiz would
still sync and still delete/re-create that question. Rather than silently
ignore the pin, the tool treats it as a config error and **stops the entire
update immediately** (before anything is uploaded), telling you to pin the
whole quiz folder instead. Only the quiz folder or its main `.md` file (the
bank folder or its main `.toml`) are valid pin targets under `quizzes/` and
`question_banks/`.

#### Group sets/group categories (`group_categories`)

Canvas's UI calls these **group sets** (People → Groups); its API and course
exports call them **group categories**. A group set/group category holds the
groups of a course, and each group holds some of its students. A discussion
attached to one becomes a **group discussion**: Canvas gives each group its own
copy that only that group's members can see. An assignment attached to one
becomes a **group assignment**.

List the course's group sets/group categories by name in the top-level
`group_categories` array:

```toml
group_categories = ["Project Groups", "Study Buddies"]
```

and name one in a discussion's or assignment's frontmatter with
`group_category_id` (see [Discussion](#discussion-discussions) and
[Assignment](#assignment-assignments)):

```yaml
group_category_id: "Project Groups"
```

* **`update` creates the missing ones.** Before uploading any content, a full
  `update` compares the list with the Canvas course and creates each listed
  group set/group category that the course does not have, printing
  `Created group set/group category: …`. It creates it **empty**: put
  students into groups in Canvas (People → Groups). It never renames, changes or
  deletes a group set/group category, including ones on Canvas that are not
  listed. A targeted `update` (`-t`/`-s`) creates a listed one only when a file
  it uploads needs it. `update --check-as-new-course` reports what it would create and
  does not contact Canvas.
* **Every name must be listed**, even when the group set/group category
  already exists on Canvas. A discussion or assignment whose `group_category_id`
  names one that is not listed is **not uploaded** (neither created nor
  updated); `update` prints an error naming the file and the missing name, lists
  it in the end-of-run error summary, and exits non-zero. Other files still
  sync. This is deliberate: uploading the file without the setting would create
  a whole-class discussion (or an individual assignment), and Canvas may not let
  you convert it once students have posted. `update --check-as-new-course` reports the same
  error, so a typo is caught offline.
* **Names are resolved per Canvas course.** The same repo file gets the right
  ID in every course it is synced to (for example two sections with separate
  `canvas.toml` files), because `update` looks the name up in the course it is
  syncing. It does this with one request per run (only when `group_categories`
  is not empty); the IDs are not stored in the manifest.
* **A numeric `group_category_id`** (an ID copied from Canvas) is sent as it is,
  without a lookup and without needing to be listed. It only works in the
  course it came from, so prefer names.
* If Canvas has two group sets/group categories with the same name, files that
  use that name are not uploaded until you rename or delete one in Canvas.
* **Student work is protected.** When the discussion or assignment already
  exists on Canvas, `update`:
  * does not send the group set/group category at all when Canvas already has
    that one, so re-syncing a group discussion after students have posted is
    safe;
  * adds one to an existing whole-class discussion or individual assignment only
    if it has no replies or submissions yet;
  * never switches an item from one group set/group category to another.

  In the refused cases the file is not uploaded and `update` prints an error
  naming the group set/group category on Canvas and the one the file asks for.
  To resolve it, either change `group_category_id` in the file to match Canvas
  (or remove it, for an item that has no group set/group category yet), or make
  the change yourself in Canvas: edit the discussion and use "This is a Group
  Discussion" under Options, or edit the assignment and use "This is a Group
  Assignment" and Group Set under Group Assignment. Then run `update` again.
  Canvas may itself refuse to change the group set once students have work
  there; then make a new discussion or assignment instead.
* **Removing `group_category_id` does not un-group an item.** When the key is
  absent, `update` sends no group setting, so a group discussion stays a group
  discussion on Canvas (and a group assignment stays a group assignment). To turn
  one back into a whole-class discussion or individual assignment, change it in
  Canvas.

`import` writes `group_categories` for you (an empty `[]` when the export has
none), `cp` adds the names that copied files use, and `upgrade` adds an empty list
to repos created before format version 7. `update` checks the list when it
starts: a value that is not an array of names, an empty name, or a name listed
twice stops the run before anything is sent to Canvas.

### Syllabus (`course_settings/syllabus.md`)

The Markdown body of this file is uploaded as the course's **syllabus** (the
Canvas "Syllabus" page). Frontmatter is optional and ignored — only the body is
used. Cross-links to other local files are rewritten to Canvas URLs, just like in
pages.

```markdown
---
title: "Syllabus"   # optional and ignored — only the Markdown body below is uploaded
---

# Welcome to CS 101

Class meets MWF 10–11 in Room 200.

See the [Week 1 Assignment](../assignments/week1.md) and the
[grading policy](../snippets/grading-policy.md).
```

### Rubrics (`course_settings/rubrics.toml`)

Optional. Defines reusable grading rubrics for the course. Read during the same
course-settings sync as `course_settings.toml`. Rubrics are matched **by title** —
a rubric whose title already exists in Canvas is **updated in place** (reported as
`Updated rubric: …`); missing rubrics are created (`Created rubric: …`).

Change detection is per rubric: when `rubrics.toml` changes, only the rubrics whose
content actually changed are re-sent (each rubric's content hash is cached in
the manifest); use `--force-uploads` to re-send all of them.

**If a rubric is deleted on Canvas, the tool repairs it automatically.** Canvas
deletes a rubric as soon as its last association is removed, and a deleted rubric
disappears from the API's rubric list *even though the course's Rubrics page still
shows it* — so this looks like the tool failing to find a rubric that is plainly
there. Every run compares `rubrics.toml` against the rubrics Canvas actually lists;
a rubric that has gone missing is reported and re-created:

```text
  NOTICE: rubric '01 Coding Exercise Rubric' is in rubrics.toml but no longer on Canvas (deleted there); re-creating it
Syncing rubrics...
  Created rubric: 01 Coding Exercise Rubric
Repairing rubric associations...
  Re-associated rubric '01 Coding Exercise Rubric': assignments/01-b-unit-worksheets.md
```

The re-created rubric gets a **new** Canvas id (Canvas does not restore the deleted
one), so every assignment and graded discussion whose frontmatter names that rubric
is re-associated with it — including files that were up to date and therefore
skipped. Files referencing a rubric by numeric id instead of title are left
alone; there is no title to re-resolve, so fix those by hand.

```toml
# course_settings/rubrics.toml — array-of-tables, one [[rubrics]] block per rubric.

[[rubrics]]
title = "Essay Rubric"   # matched by title; updated in place if it already exists
reusable = true          # share one rubric across assignments (default: not sent)
read_only = false        # allow instructors to edit the rubric (default: not sent)

# One [[rubrics.criteria]] block per row of the rubric:
[[rubrics.criteria]]
description = "Thesis"
long_description = "Evaluates the clarity and strength of the thesis statement."
points = 5
# One [[rubrics.criteria.ratings]] block per rating level (highest first):
[[rubrics.criteria.ratings]]
description = "Clear and arguable"
long_description = "Thesis is specific, debatable, and well-positioned."
points = 5
[[rubrics.criteria.ratings]]
description = "Present but weak"
points = 3
[[rubrics.criteria.ratings]]
description = "Missing"
points = 0

[[rubrics.criteria]]
description = "Evidence"
points = 5
[[rubrics.criteria.ratings]]
description = "Well supported"
points = 5
[[rubrics.criteria.ratings]]
description = "Unsupported"
points = 0
```

`long_description` is optional at both criterion and rating levels. When present,
it is sent to Canvas as the extended description (visible when expanding a rubric
row). When absent or empty, only `description` and `points` are sent.

`reusable` and `read_only` are optional rubric-level flags sent to Canvas when
present. `reusable = true` means Canvas shares one rubric instance across all
assignments that reference it (instead of copying per assignment). `read_only =
false` (the default the `import` command writes) lets instructors edit the rubric
in the Canvas UI.

When writing a rubric from scratch, only `title`, `description`, `points`, and
`ratings` are required. A minimal rubric looks like:

```toml
[[rubrics]]
title = "My Rubric"

[[rubrics.criteria]]
description = "Quality"
points = 5

[[rubrics.criteria.ratings]]
description = "Excellent"
points = 5

[[rubrics.criteria.ratings]]
description = "Poor"
points = 0
```

> The `import` command also writes metadata to each rubric and criterion
> (`identifier`, `points_possible`, `criterion_id`, rating `id`, etc.). Those
> extra fields are preserved in the file but **ignored on upload** — you do not
> need them when creating rubrics by hand, and `import` writes them **commented
> out** so you can see at a glance which fields are live. (Rating `id`s are the
> one exception: they sit inside inline `ratings = [...]` tables and so cannot
> be commented out individually. They are still ignored on upload.) The
> `import` command always sets
> `read_only = false` and `reusable = true`, regardless of the values in the
> IMSCC export, so that imported rubrics are editable and shared.

### Other `course_settings/` files (import-only)

The `import` command also produces the two files below. They are **not yet
uploaded** by the sync (no Canvas upload path exists for them yet — see `TODO.md`);
they are written so the data survives an import and is available for a future
release. Documented here for completeness.

**`course_settings/events.md`** — course calendar events, one per `##` heading:

```markdown
---
title: "Course Events"
---

## Midterm Exam

**Date:** 2025-02-14T10:00:00-08:00

Bring a pencil and your student ID.

## Spring Break (no class)

**Date:** 2025-03-24 (all day)
```

**`course_settings/files_meta.toml`** — per-file and per-folder visibility metadata
(locking, hiding, display names). `import` writes a banner at the top of this
file saying that nothing in it is uploaded:

```toml
# course_settings/files_meta.toml — import-only.
#
# Every setting in this file is recorded for round-trip fidelity with the
# original cartridge. markdown-to-canvas does not upload any of it, so
# editing this file has no effect on Canvas.

[[folders]]
path = "course files/handouts"
hidden = false                       # true = hidden from students

[[files]]
identifier  = "gabc123"              # IMSCC resource id (from the export)
display_name = "Worksheet 1.docx"
locked      = false                  # true = locked
hidden      = false                  # true = hidden from students
unlock_at   = "2025-02-01T00:00:00-08:00"   # available to students from this time
```

### Page (`pages/`)

```markdown
---
title: "Syllabus"        # defaults to the filename if omitted
editing_roles: teachers  # who may edit in Canvas: teachers | students
                         #   | "teachers,students" | members | public
published: true          # true = visible to students; false = draft (the default)
---

## Course Syllabus

Welcome to the course. See [Week 1 Assignment](../assignments/week1.md).
```

Pages are updated in place on Canvas when re-synced.

**Images in Markdown:**  Pandoc turns a standalone image paragraph into a `<figure>` with a visible caption. Use the trailing-backslash trick to suppress the caption, or leave the alt text empty for decorative images:

| Goal | Markdown |
| --- | --- |
| Image with alt text, no visible caption | `![Alt text](image.svg)\` (trailing `\`) |
| Decorative image (no alt, no caption) | `![](image.svg)` |
| Image with visible caption | `![Caption text](image.svg)` (standalone paragraph) |

**Accessibility (decorative images):** an image whose alt text is empty (or only spaces) is automatically marked as decorative in the uploaded HTML — it gets `alt=""` and `role="presentation"`, the same markup the Canvas editor produces when you tick "Decorative image". This keeps the Canvas accessibility checker happy and tells screen readers to skip the image. Images with real alt text are left alone, so every image is accessible either way: give meaningful images alt text, and leave the alt text empty for purely decorative ones.

**WARNING:**  Make sure that you start your headers at H2.  **DO NOT USE H1 HEADERS!!!**  
Canvas will translate the H1 headers into styled normal paragraphs so it looks right but
will not work correctly with screen readers!!

### Assignment (`assignments/`)

Assignments are updated in place on Canvas when re-synced.

```markdown
---
title: "Week 1 Problem Set"   # defaults to the filename if omitted
published: true               # true = visible to students; false = draft (the default)
points_possible: 50
grading_type: "points"        # points | percent | letter_grade | gpa_scale
                              #   | pass_fail | not_graded
submission_types: ["online_upload"]  # one or more of: online_upload,
                              #   online_text_entry, online_url, online_quiz,
                              #   media_recording, student_annotation,
                              #   on_paper, external_tool, none
allowed_extensions: ["pdf", "docx"]  # file types students may upload; only
                              #   meaningful when submission_types includes
                              #   online_upload; omit to allow any file type
annotatable_attachment: "assets/rubric.pdf"  # asset to annotate; required when
                              #   submission_types includes student_annotation;
                              #   path relative to repo root — asset must be
                              #   synced before (or in the same run as) this
                              #   assignment
allowed_attempts: -1          # -1 = unlimited (default); positive integer
                              #   limits the number of submission attempts
due_at:    "2025-02-01T23:59:00-05:00"   # graded as late after this
unlock_at: "2025-01-27T00:00:00-05:00"   # becomes available at this time
lock_at:   "2025-02-08T23:59:00-05:00"   # no submissions accepted after this

# ── Assignment group (grading category) ───────────────────────────────────
assignment_group_id: "Labs"              # name of an assignment group defined in
                                         #   course_settings.toml, or a numeric
                                         #   Canvas ID; controls which grade bucket
                                         #   this assignment falls under
omit_from_final_grade: true              # true = "Do not count this assignment
                                         #   towards the final grade"

# ── Rubric ────────────────────────────────────────────────────────────────
rubric: "Essay Rubric"                   # title of a rubric defined in
                                         #   course_settings/rubrics.toml, or a
                                         #   numeric Canvas rubric ID; creates a
                                         #   rubric association on the assignment
use_for_grading: true                    # use the rubric score as the assignment
                                         #   grade (default: true); set to false
                                         #   for feedback-only rubrics

# ── Group assignment ──────────────────────────────────────────────────────
group_category_id: "Project Groups"      # name of a group set/group category
                                         #   listed in course_settings.toml
                                         #   (see note below); makes this a
                                         #   group assignment
grade_group_students_individually: false # true = "assign grades to each
                                         #   student individually"

# ── Anonymous grading ─────────────────────────────────────────────────────
anonymous_grading: false                 # hide student identities while grading

# ── Moderated grading ─────────────────────────────────────────────────────
moderated_grading: false                 # allow multiple provisional graders
grader_count: 2                          # required when moderated_grading is on
final_grader_id: 567                      # user ID who picks the final grade
grader_comments_visible_to_graders: true
graders_anonymous_to_graders: false
grader_names_visible_to_final_grader: true

# ── Peer reviews ──────────────────────────────────────────────────────────
peer_reviews: false                      # enable peer reviews
automatic_peer_reviews: false            # Canvas assigns reviewers automatically
peer_review_count: 1                     # reviews each student must complete
peer_reviews_assign_at: "2025-02-03T00:00:00-05:00"  # when auto-assignment runs
anonymous_peer_reviews: false
intra_group_peer_reviews: false          # allow reviews within the same group
---
# Week 1 Problem Set

Description goes here
Submit a PDF of your solutions by the deadline.
```

**Assignment group, rubric, group assignments, anonymous/moderated grading, and
peer reviews** are all settable from the frontmatter above. A few caveats:

* **Assignment group:** `assignment_group_id` accepts either the group name as a
  string (e.g. `"Labs"`) or a numeric Canvas ID. When a name is given the tool
  resolves it to the Canvas ID using the groups defined in `course_settings.toml`.
  If the name is not found a warning is printed and the field is skipped. This
  field works the same way on every graded content type — assignments, quizzes
  (see [Quiz](#quiz-quizzes)), and graded discussions (see
  [Discussion](#discussion-discussions)).
* **Rubric:** `rubric` accepts either a rubric title (string) or numeric Canvas
  rubric ID. When a title is given the tool resolves it to the Canvas ID using
  rubrics defined in `course_settings/rubrics.toml`. A rubric association is
  created (or updated) on each assignment sync. Graded discussions accept the
  same two keys (see [Discussion](#discussion-discussions)). `use_for_grading` defaults to
  `true`; set it to `false` for advisory-only (feedback without grade impact)
  rubrics. If the rubric cannot be attached (for example the title is not in
  `rubrics.toml` yet), `update` reports it and uploads the file again on every
  run until the rubric attaches.
* **Group set/group category:** `group_category_id` names a group set/group
  category listed in `group_categories` in `course_settings.toml`; `update`
  creates it on Canvas if the course lacks it and sends the course's own ID. A
  name that is not listed stops this file from being uploaded. A numeric Canvas
  ID also works but only in the course it came from. See
  [Group sets/group categories](#group-setsgroup-categories-group_categories),
  including what `update` will and won't change once students have submitted.
* **Moderated grading:** Canvas requires `grader_count` (and usually
  `final_grader_id`) when `moderated_grading` is `true`. `final_grader_id` is a
  Canvas **user** ID.
* **`published: false` after students have submitted:** Canvas will not
  unpublish an assignment that has student submissions (including ones made with
  "View As Student"), and it will not unpublish a graded discussion that has
  replies. `update` then uploads the file's other changes, leaves the item
  published, and reports an error telling you to set `published: true` or
  remove the submissions in Canvas. The error repeats on every `update` until
  one of those is done; the rest of the run is not affected.

### Discussion (`discussions/`)

Discussions are updated in place on Canvas when re-synced.

A discussion is **ungraded** unless you add the grading fields (`points_possible`,
`due_at`, `lock_at`, `unlock_at`, `assignment_group_id`). Including any of them
attaches a Canvas assignment and makes the discussion graded; omit them all for
an ungraded discussion.

```markdown
---
title: "Week 1 Discussion"   # defaults to the filename if omitted
published: true              # true = visible to students; false = draft (the default)
require_initial_post: true   # students must post before they can see classmates' replies

# Grading fields — include these to make the discussion graded; delete them
# all for a plain, ungraded discussion:
points_possible: 10
due_at:    "2025-02-01T23:59:00-05:00"
unlock_at: "2025-01-27T00:00:00-05:00"
lock_at:   "2025-02-08T23:59:00-05:00"
assignment_group_id: "Labs"  # name of an assignment group defined in
                             #   course_settings.toml, or a numeric Canvas ID
omit_from_final_grade: true  # true = do not count towards the final grade
rubric: "Discussion Rubric"  # graded discussions only: title of a rubric in
                             #   course_settings/rubrics.toml, or a numeric
                             #   Canvas rubric ID
use_for_grading: true        # use the rubric score as the grade (default: true)

# Group discussion — include this to give each student group its own copy:
group_category_id: "Project Groups"  # a group set/group category listed in
                                     #   course_settings.toml
---

Post your initial response by Wednesday, then reply to two classmates.
```

**Rubrics.** `rubric` and `use_for_grading` work as they do on an
[assignment](#assignment-assignments): Canvas keeps a graded discussion's rubric
on the discussion's underlying assignment, and `update` attaches it there.
Removing the `rubric` line removes the rubric from the discussion on the next
upload. An ungraded discussion cannot have a rubric, so a `rubric` line on one
is not uploaded and `update` prints a warning; add `points_possible` to make the
discussion graded.

**Group discussions.** With `group_category_id`, Canvas splits the discussion
into one copy per group in that group set/group category, and each student sees
only their own group's copy. It works for graded and ungraded discussions. The
name must be listed in `group_categories` in `course_settings.toml`, or the
discussion is not uploaded; `update` creates the group set/group category on
Canvas if needed, but you put students into its groups in Canvas. Deleting the
`group_category_id` line later does not turn it back into a whole-class
discussion. See
[Group sets/group categories](#group-setsgroup-categories-group_categories).

#### Discussion checkpoints

Canvas can split a graded discussion into two graded parts, called
checkpoints, each with its own points and due date: the student's reply to the
topic, and a number of replies to other students' posts. Give the discussion a
`checkpoints` block:

```markdown
---
title: "Unit 02 Forum"
published: true
assignment_group_id: "Discussion Forums"
rubric: "Forum Rubric"
unlock_at: "2026-10-06T00:00:00-07:00"   # shared by both checkpoints
lock_at:   "2026-10-14T23:59:00-07:00"
checkpoints:
    reply_to_topic:
        points_possible: 1
        due_at: "2026-10-10T23:59:00-07:00"
    # reply_to_others: each student's replies to other students' posts
    reply_to_others:
        points_possible: 1
        replies_required: 2      # how many replies each student must post
        due_at: "2026-10-12T23:59:00-07:00"
---
```

- The discussion's points are the sum of the two `points_possible` values, and
  it has no due date of its own. A top-level `points_possible` or `due_at`
  next to `checkpoints` is an error, and the discussion is not uploaded.
  Without `checkpoints`, those two keys work as before.
- `unlock_at` and `lock_at` stay at the top level and apply to both
  checkpoints.
- Each `due_at` is optional, and is usually set centrally instead: a
  checkpointed discussion's `due_dates` entry uses `reply_to_topic_due_at` and
  `reply_to_others_due_at` in place of `due_at` (see
  [Centralized due dates](#centralized-due-dates)).
- `reply_to_others` is what Canvas calls "Required Replies" (its API calls it
  `reply_to_entry`). Canvas shows the two parts as "Unit 02 Forum Reply to
  Topic" and "Unit 02 Forum Required Replies (2)".
- `rubric`, `group_category_id`, `require_initial_post` and the other
  discussion settings work as they do on any graded discussion. Canvas keeps
  the rubric on the discussion as a whole; it does not fill in the checkpoint
  grades from rubric scores.
- Removing the `checkpoints` block (and adding `points_possible`) turns
  checkpoints off on the next `update`, leaving a plain graded discussion. The
  tool will not do this once students have replied, and Canvas does not allow
  checkpoints to be added to a discussion that already has replies; in both
  cases `update` reports an error and leaves the discussion alone.
- `checkpoints` is only for discussions. On an assignment, page or quiz it is
  an error.

**Not every course can use checkpoints.** Checkpoints are a Canvas feature
that a college turns on per account, so some courses do not have them. Before
uploading a checkpointed discussion, `update` checks; when the course does not
have the feature, it does not upload the discussion and prints an error that
suggests the alternative: comment out the `checkpoints` block and use
`points_possible` (the combined points), `due_at` (the reply-to-others date, or
`due_at` in the `due_dates` entry) and `require_initial_post: true`, and write
the earlier reply-to-topic deadline into the discussion's text, for example
with a [date placeholder](#quoting-due-dates-in-text-replace_date_with) quoting
a [virtual entry](#virtual-entries-named-dates).

### Announcement (`announcements/`)

Files in `announcements/` become Canvas **announcements** (internally a discussion
topic with `is_announcement=true`). They are updated in place on Canvas when
re-synced.

The key difference from other content: **Canvas has no "draft" state for
announcements** — creating one posts it immediately. So `published` controls
whether the announcement is sent to Canvas *at all*:

* `published: false` → **not posted.** `update` skips the file and it stays
  staged in your repo. Its `Processing:` line in the output ends with
  `(skipped because published: false)`. This lets you keep a set of announcements
  ready and release each one when the time is right (e.g. the midterm reminder).
* `published: true` → **posted now** (or scheduled, if you set `delayed_post_at`
  or [schedule it from the term dates](#scheduling-announcements-from-the-term-dates)).

To release a staged announcement, change its `published` to `true` and run
`update`. Announcements cannot be graded, so grading/due-date fields do not apply.

#### Scheduling announcements from the term dates

To prepare reminders before the term starts, give the announcement a posting
date relative to the term, not a fixed `delayed_post_at`. Add an item with
`type = "announcement"` to a table of
[`[relative_due_dates]`](#the-relative_due_dates-section):

```toml
[relative_due_dates]
default_post_time = "08:00"     # optional; a table may set it too

[relative_due_dates.tables.default]
items = [
    { name = "Midterm", type = "quiz", relative_to = { type = "START_OF_QUARTER" }, offsets = ["+40 CALENDAR_DAY"] },
    { name = "Midterm Reminder", type = "announcement",
      relative_to = { type = "ASSIGNMENT", assignment_name = "Midterm" },
      offsets = ["-7 CALENDAR_DAY"], lock_offset = "+10 CALENDAR_DAY" },
]
```

Then run `generate-due-dates`, which writes this `due_dates` entry, and then
`update`, which sends it to Canvas:

```toml
{ name = "Midterm Reminder", type = "announcement", delayed_post_at = "2026-11-02T08:00:00-08:00", lock_at = "2026-11-12T08:00:00-08:00" }
```

Rules for the item:

* `type = "announcement"` is required. An item or entry without it never
  matches an announcement. An announcement may have the same title as a quiz or
  assignment; `relative_to` that names the title counts from the quiz or
  assignment.
* The posting time is the item's `ABS_TIME` offset, else `default_post_time`,
  else the term file's `default_due_time`.
* A posting date before `first_day` is allowed (a welcome message). One after
  `last_day` is an error.
* `lock_offset` is optional and counts from the posting date. Without it,
  `lock_at` is `KEEP`. `lock_relative_default` and
  `clamp_lock_at_to_last_day_of_term` do not apply.
* `unlock_offset`, `virtual`, `reply_to_topic_offsets` and `NO_DUE_DATE` are not
  allowed.

Rules for the entry and for `update`:

* `delayed_post_at` must be a date with a UTC offset. `lock_at` also accepts
  `NONE`, `KEEP` and `CREATE_NONE_THEN_KEEP`.
* The entry overrides `delayed_post_at` and `lock_at` in the frontmatter.
  `published: false` still means "not sent".
* A changed entry is sent even when the file did not change.
* An announcement that is not on Canvas yet is **not posted** when its posting
  time has passed. `update` prints a warning on every run. To post it, give the
  entry a future date; to silence the warning, set `published: false`.
* An announcement that is not on Canvas yet is **not posted** when a relative
  table has an item for it but `due_dates` has no entry. `update` reports an
  error: run `generate-due-dates`.
* A **posted** announcement never gets a new posting date (Canvas would hide it
  from students again). `update` prints a notice instead. This also applies to a
  `delayed_post_at` in the frontmatter.
* A **scheduled** announcement that gets a passed date is posted at once.
  `update` prints a notice; check with `update --noop` first.

Date placeholders ignore announcement entries. `cp` does not copy them, and
warns you.

Other content can link to an announcement. If the announcement hasn't been posted
yet, the link has nothing on Canvas to point to, so `update` uploads the linking
file with the link text left as plain text and prints a warning. That file is
retried on every `update` until the announcement is posted, and the retry after it
posts turns the text back into a working link. A targeted `-s`/`-t` run of only
the announcement does not retry the linking files; the next full `update` does.

```markdown
---
title: "Midterm Reminder"    # defaults to the filename if omitted
published: false             # false = staged, not posted (default); true = post it now

# Optional Canvas announcement settings (all omittable):
delayed_post_at: "2025-10-13T08:00:00-07:00"  # schedule automatic posting at this time
lock_at: "2025-10-20T23:59:00-07:00"          # stop accepting comments at this time
locked: true                 # lock the announcement (no comments)
discussion_type: threaded    # "threaded" or "side_comment"
require_initial_post: true   # readers must comment before seeing others' comments
allow_rating: true           # let users "like" comments
---

The midterm is **next week** — review the study guide and come prepared.
```

The optional settings above are forwarded to Canvas only when present. (There is
no ordering field: Canvas always lists announcements newest-first by post date,
so `position` has no effect and is not used.)

Any *other* frontmatter field — a typo, or a Canvas setting the tool doesn't
support — is **not** sent silently: `update` prints a `WARNING: … ignoring
frontmatter field '…'` when it processes the file and repeats the full list in a
summary at the end of the run, so you always know exactly what was skipped.

When you import a Canvas export, announcements are written here automatically with
`published: false`, and the original export metadata is preserved as commented-out
frontmatter — uncomment any of the supported settings above to apply it on the
next `update` (see [IMSCC import](#imscc-import)).

### Module (`modules/`)

Module files don't have a body that becomes HTML. The body lists content items and text headers (SubHeaders). Links to local `.md` files become Canvas content items; absolute URLs become ExternalUrl items.

**Sync behavior:** When a module is synced, the module itself is updated in place on Canvas, but all of its items (content links, SubHeaders, ExternalUrls) are deleted and re-created from the module file.

```markdown
---
title: "Week 1: Introduction"          # defaults to the filename if omitted
published: true                        # true = visible to students; false = draft (the default)
unlock_at: "2025-01-20T00:00:00-05:00" # module stays locked until this time
require_sequential_progress: false     # true = students must complete items in order
---

## Readings                            <!-- a "## heading" becomes a SubHeader at indent 0 -->

- [Syllabus](../pages/syllabus.md)                  <!-- link to a local .md → content item -->
- [Course Website](https://example.com)              <!-- absolute URL → ExternalUrl item -->

## Work

- [Week 1 Assignment](../assignments/week1.md)
- [Week 1 Discussion](../discussions/week1-intro.md)
- [Week 1 Quiz](../quizzes/week-1-quiz/week-1-quiz.md)
- Please read the instructions carefully    <!-- plain-text list item → SubHeader at indent 1 -->
```

The module body uses four kinds of lines:

* A `## heading` becomes a **SubHeader** item at indent level 0.
* A **plain-text list item** (no link) becomes a **SubHeader** item starting at indent level 1. Indenting with leading spaces increases the level (2 spaces per level).
* A bullet linking to a local `.md` file becomes a **content item** (Page,
  Assignment, Discussion, or Quiz — inferred from the target's folder).
* A bullet linking to an absolute `http(s)://` URL becomes an **ExternalUrl** item.

Link text may contain one level of square brackets, as in
`- [Reflection: Part 1 [beginning of the quarter]](../assignments/p1.md)`.
A bullet that looks like a link but can't be read as one (deeper bracket
nesting, for example) becomes a text SubHeader, and `update` prints a warning
naming the line.

The first time `update` syncs a module file, it checks whether Canvas already
has a module with the same title (ignoring case and surrounding spaces). If
one exists, the module file is not synced and the run reports an error, so
the course doesn't end up with two copies. Resolve it by renaming either
module, or by linking the file to the existing Canvas module with
`markdown-to-canvas fix-manifest --force-pair modules/<file>.md=<module id> --apply`
(the error message prints this command with the id filled in), or with
`fix-manifest --pair-canvas-with-local`.

ExternalUrl items default to `new_tab: true` (Canvas opens the link in a new window). Add `<!-- target="_self" -->` after the link to embed in an iframe instead.

**Per-item published state:** By default every item in a module is published (visible to students). To mark an individual item as unpublished, add `<!-- published="false" -->` after the link:

```markdown
- [Visible Page](../pages/intro.md)
- [Hidden Draft](../pages/draft.md) <!-- published="false" -->
- [Hidden Link](https://example.com) <!-- published="false" -->
```

This sets the Canvas module item's published state — the item still appears in Canvas for instructors but is hidden from students. Multiple attributes can be combined in a single comment: `<!-- target="_self" published="false" -->`.

> **Known Canvas limitation:** The Canvas API returns a server error (500) when
> trying to set `published=false` on **File-type** module items (e.g. `.docx`,
> `.pdf`, or other non-Markdown assets linked directly in a module). Pages,
> assignments, discussions, quizzes, and external URLs all work correctly. For
> File items the tool prints a summary at the end listing which items you need
> to unpublish manually in the Canvas web UI.

Unpublished items are also excluded from the `publish` subcommand's static website (including any assets reachable only through unpublished links).

**Module-level `published` controls only the module.** A module's own
frontmatter (`published: true` / `published: false`) publishes or unpublishes
the module itself, the same as the Canvas web UI's "Publish module only" /
"Unpublish module only". The items inside it keep their own published state:
each page, assignment, discussion or quiz follows its own `published:`
frontmatter, and each external link or other item follows its
`<!-- published="..." -->` comment. So you can set a module to
`published: false` while you work on it, and setting it back to
`published: true` later shows students the module with its items as they were.

Students can't see an unpublished module, but they can still reach published
content inside it by a direct link, or through the Pages or Assignments lists
if those are in the course navigation. To hide a piece of content completely,
set `published: false` on the content file itself.

Courses synced with older versions of the tool: unpublishing a module used to
unpublish everything in it, in Canvas. If you published such a module again
and its content is still unpublished, run `update --force-uploads` once to
re-apply each file's own `published:` setting.

The `import` subcommand preserves per-item published state from the Canvas export — unpublished items in the original course get the `<!-- published="false" -->` comment automatically.

**Item indentation:** Indent list items with leading spaces to set their Canvas indentation level. Every 2 spaces of indentation adds one indent level. Canvas supports indent levels 0-5; deeper indentation is clamped to 5 with a warning.

```markdown
## Welcome                                          <!-- SubHeader indent 0 -->

- [Course Overview](../pages/overview.md)           <!-- indent 0 (flush left) -->

## Useful Links                                     <!-- SubHeader indent 0 -->

  - [Grading Guide](../pages/grading.md)            <!-- indent 1 (2 spaces) -->
  - [Zoom Links](../pages/zoom.md)                  <!-- indent 1 -->
    - [Zoom Etiquette](../pages/zoom-etiquette.md)  <!-- indent 2 (4 spaces) -->
  - Important reminder about Zoom                   <!-- SubHeader indent 2 -->
    - Another note                                  <!-- SubHeader indent 3 -->
```

Top-level `## headings` always appear at indent level 0. Plain-text list items start at indent 1 (flush `- text`) and increase with nesting. The same indentation is preserved in the published website.

**Module display order** is controlled by `course_settings/module_order.toml`. Without this file, modules are synced in alphabetical filename order. Create the file to assign explicit Canvas positions:

```toml
# course_settings/module_order.toml
# Lists modules in the order they should appear in Canvas (position 1 = top).
# An entry ending in .md is a file in the modules/ directory; any other entry
# is the name of a module that exists only on Canvas.
# Modules not listed here are placed after all listed ones by Canvas.
order = [
    "week-1.md",
    "week-2.md",
    "final-exam.md",
]
```

When this file is modified, the tool repositions the listed modules on Canvas without re-syncing their content. If a listed module isn't found locally or hasn't been synced to Canvas yet, a warning is printed and the run reports failure. This file is also generated automatically by the `import` subcommand, preserving the module order from the original Canvas export.

#### Ordering modules that exist only on Canvas

Some modules in your course are not yours to manage — a college-wide orientation module dropped into every shell, for instance. You can still control where they sit relative to your own modules by listing them **by their Canvas name**:

```toml
order = [
    "Getting Started at Cascadia",   # created on Canvas, no local file
    "week-1.md",
    "week-2.md",
]
```

How an entry is resolved:

* Ends in `.md` → a file in `modules/`. Missing on disk, or never synced to Canvas, is a warning and a failed run.
* Anything else → the name of a module on Canvas. The name is matched ignoring capitalization and surrounding whitespace.

The tool never creates, edits, deletes, or unpublishes a module it knows only by name — it only sets its position.

Two cases are errors (warning printed, run reports failure, that one entry is left where it is):

* **No Canvas module has that name.** Also what you get from a typo in a filename that lost its `.md`.
* **Two or more Canvas modules share that name.** The tool will not guess which one you meant; rename one on Canvas.

An empty string in `order` is rejected outright, since it names nothing.

Once resolved, the module's Canvas ID is cached in the manifest so later runs skip the lookup:

```toml
["canvas_modules/Getting Started at Cascadia"]
canvas_id = 4213
canvas_type = "external_module"
```

If the college later deletes or renames that module, the cached ID stops working; the tool notices, looks the name up again, and refreshes the cache. These cache entries have no local file by design, and `prune` ignores them — it will never offer to delete the college's module.

### Quiz (`quizzes/`)

Each quiz lives in its own sub-folder. The folder name becomes the quiz slug.

**Sync behavior:** When a quiz is synced, the quiz itself is updated in place on Canvas, but all of its questions are deleted and re-created from the question files. The publish state is applied after the questions, so a quiz that becomes published during the sync goes live with its new questions — no manual step needed.

> **Once students have started a quiz, pin it.** Deleting and re-creating the
> questions disconnects existing submissions from them. Add the quiz folder to
> [`pinned_resources`](#pinned-resources-pinned_resources) in
> `course_settings.toml` and the tool will never touch it again (warning you
> if it otherwise would have), no matter what flags you pass.

> **Updating an already-published quiz:** Canvas holds question changes to a
> published quiz as a pending draft — students keep seeing the old questions,
> and the quiz page shows an "unsaved changes" banner. The Canvas API offers no
> way to accept those changes programmatically, so the tool prints a warning
> with a link to the quiz: open it and click **Save It Now**. (Unpublishing and
> re-publishing would work around it, but Canvas forbids that once students have
> submissions and it re-sends notifications, so the tool doesn't do it.)

```text
quizzes/
└── week-1-quiz/
    ├── week-1-quiz.md          ← quiz settings + ordered question list
    └── questions/
        ├── what-is-2-plus-2.md
        └── explain-gravity.md
```

**Quiz-level file** — frontmatter holds settings; the body is an optional description followed by a numbered list of links to question files (order = Canvas question order):

```markdown
---
title: "Week 1 Quiz"      # defaults to the folder name if omitted
published: true           # true = visible to students; false = draft (the default)
quiz_type: assignment     # assignment | practice_quiz | graded_survey | survey
points_possible: 10
time_limit: 30            # minutes; omit for no time limit
allowed_attempts: 1       # -1 = unlimited attempts
shuffle_answers: false    # randomize answer order per student
show_correct_answers: true  # reveal correct answers after submitting
assignment_group_id: "Labs"  # name of an assignment group defined in
                             #   course_settings.toml, or a numeric Canvas ID;
                             #   only affects grading for graded quiz_type values
                             #   (assignment, graded_survey) — see note below
omit_from_final_grade: true  # true = do not count towards the final grade
                             #   (graded quiz_type values only)
---

Read each question carefully.   <!-- optional description; everything that isn't a
                                     numbered question link becomes the quiz body -->

1. [What is 2+2?](questions/what-is-2-plus-2.md)
2. [Explain gravity](questions/explain-gravity.md)
```

**Commenting out questions:** wrap question links in a
[course-flag conditional](#course-flags--conditional-content-if--elif--else--endif)
and they are skipped when the branch is false — not uploaded, not shown in the
description. The numbers on the remaining links don't need to be renumbered;
question order comes from list order, not the numbers.

```markdown
1. [What is 2+2?](questions/what-is-2-plus-2.md)
<!-- #if include_gravity -->
2. [Explain gravity](questions/explain-gravity.md)
<!-- #endif -->
3. [Explain magnets](questions/explain-magnets.md)
```

**Assignment group:** `assignment_group_id` works the same way as it does for
[assignments](#assignment-assignments) — a group name resolved via
`course_settings.toml`, or a numeric Canvas ID. Canvas only uses it for grading
when `quiz_type` is `assignment` or `graded_survey`; it has no effect for
`practice_quiz` or `survey` since those aren't graded.

**Question files** — each question is a separate `.md` file. Every question type shares these fields:

| Field             | Default if omitted | Notes                                |
| ----------------- | ------------------ | ------------------------------------ |
| `title`           | filename stem      | Shown as the question name in Canvas |
| `question_type`   | `essay_question`   | See types below                      |
| `points_possible` | `0`                |                                      |

**Question file sections.** A question file's body is split into sections at
H1 (`#`) headings. Only four are recognized: `# Question`, `# Answers`,
`# Feedback` and `# Sample Solution` (case doesn't matter). The section headings
themselves are never sent to Canvas. The question text is the `# Question`
section, or, when there is none, the text above the first `#` heading, and it
can use `##` and deeper headings like any other content. Inside `# Feedback` the
subsections are `## General`, `## Correct`, `## Incorrect` and `## Per-answer`,
so headings inside feedback text must be `###` or deeper.

Text in an unrecognized `#` section is ignored. `update` and `publish` print a
warning for:

- each unrecognized `#` heading (saying so when the question ends up with no
  text at all);
- text above the first heading when a `# Question` section makes it unused;
- a `##` heading named like a section (`## Answers`, the layout before format
  version 6), which is now ordinary content, and a `###` heading named like a
  feedback subsection inside `# Feedback`;
- an unrecognized `##` heading inside `# Feedback`, whose text is ignored.

Before format version 6 the sections were `##` and the feedback subsections
`###`, and any other `##` heading started an ignored section. Canvas question
text often starts with an `<h2>`, which `import` wrote as a `##` line, so many
imported questions uploaded with no text. `upgrade` converts old files (see
[Upgrading a repo](#upgrading-a-repo-upgrade)).

**Supported question types and their required fields:**

> **Note:** None of these fields are required for the *sync to succeed* — a question with missing fields will upload without errors. However, the question will be ungradable in Canvas until the fields are provided.

| Question type                | Fields needed to be gradable                                                         |
| ---------------------------- | ------------------------------------------------------------------------------------ |
| `multiple_choice_question`   | `correct` (1-based index of the right answer) + `# Answers` section listing choices  |
| `true_false_question`        | `correct: true` or `correct: false`                                                  |
| `multiple_answers_question`  | `correct` (list of 1-based indices, e.g. `[1, 3]`) + `# Answers` section             |
| `fill_in_blank_question`     | `answers` list in frontmatter (accepted strings)                                     |
| `pattern_match_question`     | `answers` list in frontmatter (accepted patterns)                                    |
| `essay_question`             | — (manually graded; no`correct` needed)                                             |

> `multiple_answers_question` is Canvas's checkbox question: students tick any
> number of choices. In a survey there are no right answers, so leave out
> `correct`. Before format version 5 this type was called
> `multiple_response_question`; `upgrade` renames it, and `update` stops with an
> error on a question that still uses the old name.

> `fill_in_blank_question` and `pattern_match_question` are both uploaded to Canvas
> as a *Short Answer* question. For `pattern_match_question`, only the **first**
> entry in `answers` is used.

Example MCQ question file (the `# Answers` list numbering is ignored — choices are
read in order, and `correct` is the 1-based position of the right one):

```markdown
---
title: "What is 2+2?"              # defaults to the filename if omitted
question_type: multiple_choice_question
points_possible: 1
correct: 2                        # 1-based index into the # Answers list below
---

What is the result of adding 2 and 2?

# Answers

1. 3
2. 4
3. 5
```

Example multiple-answers (checkbox) question file (`correct` is a list of 1-based indices):

```markdown
---
title: "Which are prime numbers?"
question_type: multiple_answers_question
points_possible: 2
correct: [1, 3]                   # answers 2 and 4 are wrong
---

Select all of the prime numbers.

# Answers

1. 2
2. 4
3. 5
4. 6
```

Example true/false question file:

```markdown
---
title: "The sky is blue"
question_type: true_false_question
points_possible: 1
correct: true                     # true or false
---

The sky appears blue during the day due to Rayleigh scattering.
```

Example fill-in-the-blank question file (any listed string counts as correct):

```markdown
---
title: "Capital of France"
question_type: fill_in_blank_question
points_possible: 1
answers: ["Paris", "paris"]       # accepted answers (case matters in Canvas)
---

The capital of France is ____.
```

Example pattern-match question file (only the first pattern is used):

```markdown
---
title: "Name a primary color"
question_type: pattern_match_question
points_possible: 1
answers: ["red"]                  # accepted as a substring match
match_type: substring             # optional; written by `import`
---

Type one primary color.
```

Example essay question file (manually graded — no `correct`/`answers` needed):

```markdown
---
title: "Explain gravity"
question_type: essay_question
points_possible: 5
---

In 3–5 paragraphs, explain the concept of gravity.
```

**Optional feedback and sample solutions** — any question type may add a
`# Feedback` section with up to four subsections, and essay questions may add a
`# Sample Solution`:

```markdown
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

# Feedback

## General

Shown to every student regardless of their answer.

## Correct

Shown when the student answers correctly.

## Incorrect

Shown when the student answers incorrectly.

## Per-answer

For MCQ, multiple-answers, and true/false questions only — feedback shown when
the student picks one specific answer, keyed by the answer's 1-based position in
`# Answers` (or `1`/`2` for True/False, matching `True` then `False`). The word
`answer` is matched case-insensitively (`import` always writes it lowercase, as
shown below):

```markdown
## Per-answer

- answer 1: Feedback shown if the student picks answer 1.
- answer 2: Feedback shown if the student picks answer 2.
```

A line after an `- answer N:` item that isn't itself a new `- answer M:` item is
treated as a continuation of that item's feedback (a second paragraph, etc.).

# Sample Solution

For essay-type questions, this text is uploaded as the question's neutral
(general) comment. Ignored if a `# Feedback` → `## General` block is also present.
```

> The `import` command may also emit a commented-out `# original_answer_ids:`
> line in a question's frontmatter. It's preserved for round-tripping but is
> never sent to Canvas on upload — nothing consumes it.

### Question banks (`question_banks/`)

A question bank is a reusable pool of questions (not attached to a single quiz).
Each bank lives in its own sub-folder under `question_banks/`; the folder holds a
`.toml` settings file (named after the folder) and a `questions/` directory.

```text
question_banks/
└── midterm-pool/
    ├── midterm-pool.toml       ← bank settings
    └── questions/
        ├── what-is-2-plus-2.md
        └── explain-gravity.md
```

The bank's `.toml` file holds just the bank title:

```toml
# question_banks/midterm-pool/midterm-pool.toml
bank_title = "Midterm Pool"   # defaults to the folder name if omitted
```

The question files use the **exact same format** as quiz question files (see
[Quiz (`quizzes/`)](#quiz-quizzes) above) — all question types, the `# Answers`
section, and the `# Feedback` / `# Sample Solution` sections all work the same way.

> Question banks **cannot be uploaded to Canvas**. Canvas's public API has no way
> to create or update a question bank (its question-bank endpoints are read-only),
> so `update` checks each bank's question files for errors, prints a warning, and
> skips the upload. To stop the warning, add `question_banks/**` to `.canvasignore`
> (the `.canvasignore` written by `import` already does this). Banks imported from
> a Canvas export are useful as a local reference copy; edits to them have to be
> made in Canvas by hand.

### Snippets

Any Markdown link whose target resolves inside `snippets/` is replaced with the snippet's content before conversion. Snippets are expanded in all Markdown file types — pages, assignments, discussions, modules, quizzes, question files, and question banks. Useful for office hours, shared policies, etc.

> **Editing a snippet propagates automatically on the next full `update`/`publish` run.** The tool tracks which snippets each file references and treats that file as stale if any referenced snippet changed since it was last synced — you don't need `--force-uploads` or to `touch` anything. The one exception: a narrow `-s`/`-t` run stays strictly scoped to the files you named. If you run `-s assignments/week1.md` and a snippet shared with `assignments/week2.md` changed, only `week1.md` re-syncs — `week2.md` picks up the change on the next full `update`/`publish`.

```markdown
<!-- in pages/syllabus.md -->
[My Office Hours](../snippets/office-hours.md)
```

```markdown
<!-- snippets/office-hours.md -->
Office hours are Tuesdays 2–4 pm in Building 7, Room 201.
```

**Links inside a snippet are written relative to the snippet file**, the same
way as in any other file, so they work when you click them in your editor.
When the snippet is pasted into a file, each relative link and image path is
rewritten to point at the same file from the including file's folder. A snippet
can therefore be included from files at any depth:

```markdown
<!-- snippets/lab-header.md -->
![Lab logo](../assets/lab-logo.png) See the [lab rules](../pages/lab-rules.md).
```

Included from `pages/week3/lab.md`, this is pasted as
`![Lab logo](../../assets/lab-logo.png) See the [lab rules](../lab-rules.md).`

The rewriting covers Markdown links and images (including the `<path with
spaces>` form and link titles) and the `src` of `<img>` and `href` of `<a>` tags
written as raw HTML. These are pasted unchanged: URLs with a scheme (`https:`,
`mailto:`, `data:`, ...), `#anchor` links, paths starting with `/`, links that
contain an inline `$...$` snippet reference, anything inside a fenced code
block, and the content of inline `$...$` snippets. A relative link that points
outside the course repo when read from the snippet's folder is an error: `update`
skips the including file (other files still upload), `update --check-as-new-course` exits
non-zero, and `publish` stops before building the site. Repos created before
format version 4 wrote snippet links relative to the including files; `upgrade`
converts them (see [Upgrading a repo](#upgrading-a-repo-upgrade)).

**Snippets can include other snippets**, in either form, up to 10 levels deep.
A reference inside a snippet is relative to that snippet file:

```markdown
<!-- snippets/block/footer.md -->
Questions? Ask [INSTRUCTOR NAME](../inline/instructor_name.md).
[Grades]($../inline/CANVAS_COURSE_REFERENCE.md$/grades)
```

Course flags are applied inside every snippet. Deeper nesting, which is what
happens when a snippet includes itself, is an error that names the chain of
snippets. A block include pastes the file exactly, including its final newline,
so a one-word snippet included mid-sentence leaves a line break there, which
the browser shows as a space (`Ask Mike .`). Save such a snippet without a
final newline, or include it inline as `$...$`, which strips surrounding
whitespace.

#### Inline snippets and the `CANVAS_COURSE_REFERENCE` snippet

Snippets can also be embedded *inline* using a dollar-sign-fenced path:

```text
$path/to/snippet.md$
```

The path is relative to the file that contains the reference. Before conversion the tool replaces the whole `$…$` token with the snippet's content (whitespace-stripped), making it safe to embed inside a Markdown link URL or anywhere else in text.

The most common use is `snippets/inline/CANVAS_COURSE_REFERENCE.md`, which builds the Canvas course base URL (protocol, institution hostname, and course ID). Links that point into your own course can reference it, keeping the institution name in one place and the course ID in `canvas.toml`:

```markdown
<!-- in pages/overview.md -->
Go through the list of your [Grades]($../snippets/inline/CANVAS_COURSE_REFERENCE.md$/grades "Grades") here in Canvas.
```

```markdown
<!-- snippets/inline/CANVAS_COURSE_REFERENCE.md -->
https://cascadia.instructure.com/courses/
<!--
Only the first line of this file is used. ...
-->
```

This snippet is handled differently from every other snippet. Only its first line is used, and the tool appends the `course_id` from `course_settings/canvas.toml` (or from the file given with `--config`) to it. Everything after the first line is ignored, so the rest of the file can hold a comment explaining this. If the first line does not end with `/`, the tool adds one and prints a warning. With `course_id = 2735320` in `canvas.toml`, `$../snippets/inline/CANVAS_COURSE_REFERENCE.md$` is replaced before conversion, producing:

```markdown
Go through the list of your [Grades](https://cascadia.instructure.com/courses/2735320/grades "Grades") here in Canvas.
```

Because the course ID comes from the config, the same repo produces links into whichever course you are updating: `update --config course_settings/canvas-sandbox.toml` makes these links point into the sandbox course. Only the file at exactly `snippets/inline/CANVAS_COURSE_REFERENCE.md` gets this treatment; a file with the same name anywhere else is an ordinary snippet. `publish` uses the `course_id` of the `canvas.toml` it reads, and warns if there is none (the links then have no course ID).

The snippet file name is written in ALL CAPS to make it visually distinct from regular (lowercase) snippet files.

> **Note on `$` in links** — Inside a Markdown link URL, `$` has no special meaning and is valid in HTML `href` attributes (RFC 3986 sub-delimiter). The preprocessing step runs before Pandoc, so there is no conflict with Pandoc's `$…$` math syntax. The link will appear broken in a Markdown editor preview, but the Markdown structure itself is unaffected.

**The `import` subcommand creates this snippet automatically.** When you import a `.imscc` file, the tool reads the institution hostname and course ID from the export metadata and writes `snippets/inline/CANVAS_COURSE_REFERENCE.md` with the base URL up to and including `/courses/`, followed by the explanatory comment, and records the course ID in `canvas.toml`. Every Markdown link whose URL starts with that base URL is rewritten to use the `$path$` snippet reference, with the link text added as a hover title.

#### Shared frontmatter via `PASTE_SNIPPET_INTO_FRONTMATTER`

The two snippet forms above only reuse **body** content. To reuse **frontmatter** values — e.g. every "worksheet" assignment sharing the same `points_possible` and `rubric` — lead the body with one or more links of the form:

```markdown
---
title: "Worksheet 1"
canvas_type: assignment
published: true
---
[PASTE_SNIPPET_INTO_FRONTMATTER](../snippets/worksheet-defaults.md)
[PASTE_SNIPPET_INTO_FRONTMATTER](../snippets/another-snippet.md)

Do the worksheet...
```

```yaml
<!-- snippets/worksheet-defaults.md -->
points_possible: 50
rubric: "Worksheet Rubric"
submission_types: [online_upload]
```

Each referenced file must be a plain YAML mapping (not Markdown prose) — its keys are merged into the file's own frontmatter before the rest of processing. Rules:

* The link text must be exactly `PASTE_SNIPPET_INTO_FRONTMATTER` (case-sensitive) — this is what makes the reference visually distinct and lets you Ctrl+click it in VS Code to jump straight to the shared defaults file.
* These lines must be the **first thing in the body** — only blank/whitespace-only lines may precede or separate them. The scan stops at the first line that isn't blank and isn't a `PASTE_SNIPPET_INTO_FRONTMATTER` link; everything from there on is treated as ordinary body content.
* Multiple references are merged in order, later snippets overriding earlier ones for any keys they share.
* The file's own frontmatter always wins over snippet values, so a single file can still override one or two fields from a shared default.
* Nested includes (a frontmatter snippet referencing another snippet) are not supported.

This is a different tool than the centralized `due_dates` table in `course_settings.toml` (see [Centralized due dates](#course_settingstoml)): `due_dates` is for fields that should mostly be *unique per item* but reviewed in one place; `PASTE_SNIPPET_INTO_FRONTMATTER` is for fields that should be *identical* across many files, edited once and reflected everywhere that includes the snippet (after a re-sync — see the staleness caveat above).

### Course flags — conditional content (`#if` / `#elif` / `#else` / `#endif`)

If you teach the same course in multiple variants (in-person vs. online,
different quarters), course flags let one repo produce different Canvas content
per offering. Define boolean flags once in `course_settings.toml`:

```toml
# course_settings/course_settings.toml
[course_flags]
in_person_class = true
hybrid          = false
```

then gate regions of any Markdown body with HTML-comment directives, each alone
on its own line:

```markdown
<!-- #if in_person_class -->
Bring your laptop to Room 302.

We will pair up during the first hour.
<!-- #elif hybrid -->
Attend in person **or** on Zoom — your choice this week.
<!-- #else -->
Join the Zoom link posted in the module.
<!-- #endif -->
```

Switching offerings is then a one-line change in `course_settings.toml`
followed by an `update` run.

**Per-section values.** A `canvas.toml` may carry its own `[course_flags]`
table, which overrides the same-named flags in `course_settings.toml` for runs
that use that config (`--config`); flags defined in only one of the two files
are kept. That is how one repo drives several sections that differ — see
[Several Canvas courses from one repo](#several-canvas-courses-from-one-repo).
An invalid flag name or non-boolean value is a fatal config error in either
file, and the error message names the file it came from.

**Condition syntax.** `#if`/`#elif` take exactly one flag name, optionally
preceded by the word `not` (`<!-- #if not in_person_class -->`). There is no
`and`/`or`/parentheses and no `!` operator. `#if flag` is true when the flag is
defined **and** `true`; `#if not flag` when defined and `false`. A flag that is
not defined in `[course_flags]` is a **hard error** in both forms — there is no
"undefined means false" — so a typo'd flag name can never silently hide
content. The file with the error is skipped (not uploaded / not staged) and the
run reports the error. Nesting is supported; `#elif`/`#else`/`#endif` bind to
the innermost open `#if`.

**Where it works.** Directives are evaluated in the body of every Markdown file
the tool processes: pages, assignments, discussions, announcements, the
syllabus, quizzes (description **and** the numbered question list — so a whole
question can be conditional), question files, question banks, module files (so
a module item can be conditional), and snippets. Excluding a quiz question or
module item behaves exactly as if you had deleted that line: the question /
module item is removed from Canvas on the next sync. Frontmatter is never
processed — flags gate body content only. `publish` applies the **same** flag
values, so the static site matches the Canvas variant.

**Blank lines matter.** Directive lines are removed entirely (no blank line
left behind), so adjacent text can merge into one paragraph — which is exactly
what keeps a conditional list item inside a single tight list:

```markdown
- Always shown
<!-- #if in_person_class -->
- In-person only item
<!-- #endif -->
- Also always shown
```

If you want the conditional text to be its own paragraph, put blank lines
*inside* the branch.

**Notes and gotchas:**

* In GitHub/VSCode *preview*, **all** branches render — nothing evaluates the
  flags there. The markers themselves are invisible in preview and show as
  grey comments in the editor; the enclosed content stays fully
  highlighted/rendered Markdown.
* Directives inside fenced code blocks are literal example text; the block as
  a whole is kept or dropped by the surrounding conditional.
* Other HTML comments (`<!-- #region -->`, `<!-- published:false -->`,
  ordinary comments) pass through untouched. The misspellings `#ifdef`,
  `#ifndef`, `#elseif`, `#elsif`, and `#fi` are caught with a
  "did you mean" error.
* Directives must be balanced within each file, and within each snippet file
  independently (an `#if` opened in a page can't be closed inside an included
  snippet).
* The flag values each file used are cached in the manifest
  (`flags_used`), so flipping a flag re-syncs **only** the files whose output
  could change — not the whole course. With `-v` the tool prints why:
  `re-syncing: flag 'in_person_class' changed true → false`.
* A flag defined in `[course_flags]` but used by no content file produces a
  warning (never an error). Deleting a flag that files still reference makes
  those files re-sync and fail loudly with the undefined-flag error.
* A file whose entire body is excluded still exists on Canvas, just with an
  empty body — whole-resource exclusion is a possible future feature (see
  TODO.md).

#### `published_if`: gating a whole item by flag

For the common case of hiding a whole page/assignment/discussion/quiz from
one offering rather than conditionally emptying its body, set `published_if`
in frontmatter instead of a literal `published:`:

```yaml
---
title: "Lab 3 (in-person only)"
published_if: in_person_class   # or: published_if: not hybrid
---
```

`published_if` computes the effective `published` value from a course flag —
same condition syntax as `#if` (one flag name, optionally preceded by `not`).
An undefined flag is a hard error, same as `#if`; combining `published_if`
with a literal `published:` key on the same file is also a hard error
(ambiguous — remove one). The content stays synced and visible to
instructors either way; only its Canvas publish state toggles, so flipping
the flag and re-running `update` unpublishes/republishes it. **Announcements
are excluded** — Canvas has no way to un-post one once created, so
`published_if` on an announcement is a hard error; use a literal `published:`
there.

Like body directives, the flag `published_if` referenced is recorded in
`flags_used`, so flipping it re-syncs exactly the files that need it. A
module item with no explicit `{published:false}` override still defers to
the referenced file's own `published`/`published_if` frontmatter, exactly as
it does today for a literal `published:`.

#### `only_if`: excluding a `due_dates` entry by flag

A `due_dates` entry (see [Centralized due dates](#centralized-due-dates)) can
carry an optional `only_if` key so a date override only applies to one
offering:

```toml
due_dates = [
    { name = "Lab 3", due_at = "2025-03-01T23:59:00", unlock_at = "KEEP", lock_at = "KEEP", only_if = "in_person_class" },
]
```

`only_if` takes the same `flag_name` / `not flag_name` syntax and is
evaluated once, right after the `due_dates` table is loaded — an entry whose
condition is false is dropped before anything else sees it (no API call, and
it won't produce a "changed" cache update). An undefined flag or malformed
condition is a whole-run configuration error, same as an invalid
`[course_flags]` entry. The due-dates coverage warning ("no due_dates entry
for …") is not affected by `only_if` on its own — but an item that is itself
excluded via `published_if` for this offering is treated as expected to have
no `due_dates` entry, so it doesn't produce a spurious warning.

---

## Manifest file

The tool creates a manifest in your course repo, named after the `canvas.toml`
it is syncing with: `course_settings/canvas.toml` → `.manifest-canvas.toml`,
`course_settings/canvas-sec-a.toml` → `.manifest-canvas-sec-a.toml`. The
manifest is local to your machine and must never be committed: it records the
Canvas IDs of one Canvas course, and `import`'s default `.gitignore` excludes
`.manifest-*.toml`. (Repos written by an older version have a single
`.canvas-manifest.toml`; `upgrade` renames it to `.manifest-canvas.toml`.)

Each manifest holds a reserved `_repo_format` entry that records the repo
format version it was written in (see [Upgrading a repo](#upgrading-a-repo-upgrade)).

```toml
# .manifest-canvas.toml — local; never commit this file

[_repo_format]
format_version = 2

["pages/syllabus.md"]
canvas_id   = 11111
canvas_type = "page"
canvas_url  = "syllabus"
last_synced = "2025-02-01T10:00:00+00:00"

["assignments/week1.md"]
canvas_id   = 98765
canvas_type = "assignment"
last_synced = "2025-02-01T10:01:00+00:00"

["modules/week-1.md"]
canvas_id        = 55555
canvas_type      = "module"
last_synced      = "2025-02-01T10:02:00+00:00"
canvas_item_ids  = {"pages/syllabus.md" = 201, "assignments/week1.md" = 202}
```

The `last_synced` field is used to skip files that haven't changed since they were last uploaded — a file is re-uploaded only when its local modification time is newer than `last_synced`. Use `--force-uploads` to bypass this check.

If the manifest is lost you can re-run the tool against a fresh Canvas course, or re-create it manually from Canvas IDs.

### Deleting a file in Canvas

The tool does **not** detect Canvas-side deletions during `update`. If you delete an item in Canvas (e.g. an image in Canvas Files) but the local file is unchanged, the next `update` run will silently skip it — the local mtime is still older than `last_synced`, so `needs_sync` returns false and no upload occurs. The manifest entry remains, pointing at a now-dead Canvas ID. Any pages that embed the deleted file will show broken links.

To fix this, run `fix-manifest --clean --apply` and then `update` (see "Checking and repairing the manifest"). That removes the dead entry, marks the pages that link to it for re-sync, and the `update` uploads the file again and re-renders those pages with its new ID.

For a single known file you can also touch it and the files that link to it, then run `update`:

```bash
touch assets/Images/path/to/file.png pages/page-that-shows-it.md
markdown-to-canvas update .
```

`--force-uploads` alone is not enough for this: for a file that is unchanged locally, the Canvas copy's `updated_at` is later than the local mtime, so the Canvas overwrite protection skips it unless `--force-overwrite` is also given.

## Upgrading a repo (`upgrade`)

The files in a course repo change format as the tool changes. To detect a repo
written for a different format, `course_settings/course_settings.toml` records
an integer `format_version` as its first key, and every manifest records the
version it was written in. A repo with no `format_version` is version 0, which
is every repo created before this feature existed.

`update`, `mv`, `publish`, `prune`, `fix-manifest`, `find-local-orphans`,
`find-canvas-orphans`, `list-titles` and `generate-due-dates` check both the repo and every
`.manifest-*.toml` in it before they read content, write a file or change
anything on Canvas. If a version differs from the tool's, the command stops and
changes nothing:

```text
Error: This course repo is format version 0 but this tool (markdown-to-canvas 0.2.1) uses format version 11. Run `markdown-to-canvas upgrade` first.
Error: course_settings/course_settings.toml is format version 12 but this tool (markdown-to-canvas 0.2.1) only understands format version 11. Update markdown-to-canvas.
```

A manifest that is older than the repo is named in the message. This happens
when another machine upgraded the repo and you pulled it, because manifests are
local and are not upgraded by the pull. `import`, `setup`, `emit-workflow`,
`install-completion` and `create-tool-aliases` do not read a course repo and do
not check.

```bash
# See what would change, without writing anything
markdown-to-canvas upgrade --noop

# Upgrade the course you are in (or pass a path or a registry key)
markdown-to-canvas upgrade [COURSE_DIR]
```

`upgrade` applies each migration from the repo's version (the lowest of
`course_settings.toml` and all manifests) up to the tool's version, in order,
and prints each change. It edits `course_settings.toml` in place, so comments,
key order and layout are kept. It never contacts Canvas and runs whether or not
the git working tree is clean. Review the result with `git diff` and commit
`course_settings.toml`. If a migration cannot proceed it stops with an error and
leaves `format_version` at the last step that finished; running `upgrade` again
resumes from there.

Each run that changes `format_version` appends one entry to the `upgraded_by`
array, in the form `"<tool version> on <date>: <from> -> <to>"`. `created_by`
records the tool version that ran `import` and is never changed. None of the
three keys is sent to Canvas, and editing them does not make `update` resend
course settings.

Manifests are local, so run `upgrade` on every machine that has one. On a machine
whose `course_settings.toml` is already current, it upgrades only the manifests
and adds no `upgraded_by` entry.

Migration 0 to 1 renames a legacy `.canvas-manifest.toml` to
`.manifest-canvas.toml` (when that name is free; if both exist, it warns that
the legacy file is unused and leaves it), and records version 1 in every
manifest. `update`, `prune` and `fix-manifest` no longer rename the legacy
manifest themselves.

Migration 1 to 2 adds an empty `[relative_due_dates.tables.default]` table at
the end of `course_settings.toml` (see
[Generating due dates from offsets](#generating-due-dates-from-offsets-generate-due-dates)),
unless the file already has a `relative_due_dates` key, and records version 2 in
every manifest. It does not create a term file.

Migration 2 to 3 goes with the removal of `relative_table` from the term file
(see [The term file](#the-term-file)): a table is now chosen with `--table`,
else the table named `default`. It removes an uncommented `relative_table` line
from `course_settings/term_dates.toml` when the repo has that file, and it
renames the relative-due-dates table to `default` when that is unambiguous: a
lone table with another name, or the one table that has items when the only other
table is the empty `default` that migration 1 to 2 added. With several real tables
it changes nothing and prints a notice that `--table NAME` is needed. Term files
you keep outside the repo (for example in `~/.config/markdown-to-canvas/terms/`)
are not touched, so delete a `relative_table` line from those by hand.

Migration 3 to 4 goes with the change to how links inside snippets are read
(see [Snippets](#snippets)): they are now relative to the snippet file instead
of to each file that includes it. For each relative link in a snippet, the
migration looks at every `.md` file that includes the snippet as a block
(`.canvasignore`d files included, hidden folders and `snippets/` excluded):

* If every including file that resolved the link to an existing file resolved
  it to the same one, the link is rewritten to name that file from the
  snippet's folder, and the change is printed. Including files that resolved
  the link to nothing were already showing a broken link; the rewrite fixes
  them too. When the link already names that file from the snippet's folder,
  nothing changes.
* If no including file resolved the link to an existing file but it names one
  from the snippet's folder, it is left as it is.
* Otherwise (including files resolved it to different existing files, or
  nothing exists at any of the paths) the link is left as it is and a
  `NOTICE:` line lists the snippet, the link, and what each including file
  resolved it to. Fix these by hand.

References to other snippets inside a snippet (`[text](other-snippet.md)` and
`$other-snippet.md$`) are converted by the same rules. Before format 4 they were
never expanded; from format 4 they are, relative to the snippet.

A snippet that no file includes is left as it is, with a notice for each link
that does not name an existing file. Only the rewritten paths change; the rest
of each snippet file is kept byte for byte. Links inside fenced code blocks and
the other forms that are never rebased are not touched. Review the result with
`git diff snippets/`.

Migration 4 to 5 renames the checkbox question type from
`multiple_response_question` (the IMS Common Cartridge name) to
`multiple_answers_question` (Canvas's name), which is what `update` now sends to
Canvas and what `import` writes. It rewrites the `question_type:` line in the
frontmatter of every `.md` file outside hidden folders, and in frontmatter
snippets under `snippets/`. Only that value changes; quoting, comments and the
rest of each file are kept. A file that still sets the old type in a form the
migration cannot rewrite (for example a `{...}` flow mapping) gets a `NOTICE:`
line; change those by hand. Before this change `import` also skipped every
checkbox question in a Canvas export, so re-import a course if you need them.

Migration 5 to 6 changes question files so that their section headings are H1
(see the question-file sections under [Quiz (`quizzes/`)](#quiz-quizzes)):
`## Question`, `## Answers`, `## Feedback` and `## Sample Solution` become `#`,
and `### General`, `### Correct`, `### Incorrect` and `### Per-answer` under
Feedback become `##`. A question file is every file a quiz lists, plus every
`.md` in a `questions/` folder of a quiz or question bank (hidden folders
excluded). Every other `##` heading is left as it is, so from now on it and the
text under it are part of the question instead of being dropped; this is what
restores imported questions whose text started with a heading. Headings inside
fenced code are not touched. The migration prints a `NOTICE:` for:

- a `##` heading under `## Answers`, `## Feedback` or `## Sample Solution`: its
  text was ignored before and is now read as part of that section (a numbered
  list under it would become extra answer choices, for example), so move it
  under `# Question` or delete it;
- an existing H1 in a question file's text, which would now start an
  (unrecognized) section: change it to `##` by hand.

Quizzes whose files changed are uploaded again by the next `update`, and their
question text on Canvas changes to what the files now say.

Migration 6 to 7 goes with `group_category_id` accepting a group set/group
category name (see
[Group sets/group categories](#group-setsgroup-categories-group_categories)).
It adds an empty top-level `group_categories = []` to `course_settings.toml`,
above the first section header, unless the file already has a
`group_categories` key, and records version 7 in every manifest. No content file
changes: a numeric `group_category_id` keeps working. An older tool would
silently drop a named `group_category_id` from a discussion, which is why the
version changes.

Migration 7 to 8 goes with the new handling of
`snippets/inline/CANVAS_COURSE_REFERENCE.md` (see
[Inline snippets and the `CANVAS_COURSE_REFERENCE` snippet](#inline-snippets-and-the-canvas_course_reference-snippet)),
whose course ID now comes from `canvas.toml` or `--config`. A file holding a
single URL ending in `/courses/<number>` is rewritten to the URL ending in
`/courses/`, followed by the same explanatory comment `import` writes. If
`course_settings/canvas.toml` names a different `course_id` than the one
removed, a `NOTE:` says so, because links built on the snippet will now point
to the `canvas.toml` course. A file whose first line already ends in
`/courses/` is left as it is, and a repo without the file is unaffected. Any
other content (for example `#if` course-flag conditionals choosing between
URLs, or a URL that does not end in a course number) stops the upgrade with a
message showing the file's content. Edit the file so its first line is the
course URL ending in `/courses/`, then run `upgrade` again; the earlier
migrations are not repeated. Every manifest records version 8.

Migration 8 to 9 goes with the new `dont_reschedule_dates_before` setting (see
[Not rescheduling past dates](#not-rescheduling-past-dates-dont_reschedule_dates_before))
and with the default unlock and lock times (see "Unlock and lock times" under
[Offsets](#offsets)). It
adds, directly under the `[relative_due_dates]` header of
`course_settings.toml`, the cutoff commented out with a short explanation, and
`default_unlock_time = "00:00"` and `default_lock_time = "23:59"` as real
settings. Each is left out (with a message) when the section already has it; a
cutoff mentioned only in a comment counts. A repo whose section has only
`[relative_due_dates.tables.…]` headers (as migration 1 to 2 wrote it) gets a
`[relative_due_dates]` header with these lines under it, just before the first
of them. A file with no `[relative_due_dates]` section at all gets a `NOTICE:`
and no change. Every manifest records version 9. Because the default times are
real values, the next `generate-due-dates` shows every unlock moving to 00:00
(and locks computed from a due time other than 23:59 moving to 23:59); unlocks
on or before `dont_reschedule_dates_before` are kept. An older tool would stop
with "unknown key" on these settings, which is why the version changes.

Migration 9 to 10 goes with [date placeholders](#quoting-due-dates-in-text-replace_date_with).
It adds `replace_date_with_format = "%A, %B %-d by %-I:%M %p"` to
`course_settings.toml`, with a one-line comment above it, as a top-level key just
above `due_dates` (or above the first section header when there is no
`due_dates`). A file that already sets the key keeps its value, with a message.
No other file changes, and every manifest records version 10. Nothing in an
older repo needed rewriting; the version changes so that an older tool refuses
a repo with placeholders instead of uploading the span text as it is.

Migration 10 to 11 goes with [virtual dates](#virtual-dates-virtual--true) in
relative tables. It changes no file content; `course_settings.toml` and every
manifest record version 11. The version changes because an older tool stops
with "unknown key" on `virtual = true`.

Migration 11 to 12 goes with [virtual entries](#virtual-entries-named-dates) in
`due_dates`. It changes no file content; `course_settings.toml` and every
manifest record version 12. The version changes because an older tool would
treat a virtual entry as the dates of an assignment, warning on every `update`
that it matches no content.

Migration 12 to 13 goes with
`clamp_lock_at_to_last_day_of_term` (see "Lock dates and the end of the term"
under [Offsets](#offsets)). It adds the setting, commented out with a short
explanation, directly under the `[relative_due_dates]` header, unless a line of
the section already mentions it. Missing sections are handled as in migration 8
to 9: a section with only `[relative_due_dates.tables.…]` headers gets a header
with the line under it, and a file with no section gets a `NOTICE:` and no
change. Every manifest records version 13. The version changes because an older
tool stops with "unknown key" once the setting is turned on.

Migration 14 to 15 goes with
[`last_generated_hash`](#noticing-an-edited-table-last_generated_hash). It
changes no file content and does not record a fingerprint, because only
`generate-due-dates` can tell whether `due_dates` matches the table. Every
manifest records version 15. When a table in `[relative_due_dates]` has items,
it prints a `NOTICE:` saying to run `generate-due-dates`; until you do, `update`
and `publish` warn that the fingerprint is missing. The version changes because
an older tool stops with "unknown key" on `last_generated_hash`.

Migration 15 to 16 goes with
[discussion checkpoints](#discussion-checkpoints). It changes no file content;
every manifest records version 16. The version changes because an older tool
would upload a discussion that has a `checkpoints` block as a plain graded
discussion with no due date.

Migration 16 to 17 goes with
[scheduled announcements](#scheduling-announcements-from-the-term-dates). It
adds a commented-out `default_post_time` line to `[relative_due_dates]`, and
every manifest records version 17. The version changes because an older tool
rejects `type = "announcement"` and the new key.

`upgrade` also checks that `tab_configuration` is a top-level key. The tool
only reads it there, so when it is nested under a section
(`[default_post_policy]`, for example) `upgrade` moves it to the top level,
before the first section header, and a notice names where it came from. A key
present in both places is an error. `upgrade --noop` reports the problem
without editing the file. Other commands never move it: a repo at the current
format version is taken to be set up correctly, so a `tab_configuration` you
nest by hand later is not applied and not repaired (run `upgrade` to move it).

### Which tool version am I running?

`uv tool list` shows the installed version of `markdown-to-canvas`. The version
comes from git tags (the build uses `hatch-vcs`), so a checkout or install from
a commit after tag `v0.2.0` reports something like `0.2.1.dev3+gabc1234`.
`created_by` and `upgraded_by` in `course_settings.toml` record the versions
that imported and upgraded the repo.

## IMSCC import

Import an existing Canvas course export (`.imscc` file) into a local Markdown repo:

```bash
markdown-to-canvas import course-export.imscc ./my-course-repo
```

This converts pages, assignments, discussions, announcements, quizzes, question banks, modules, and course settings to local files ready for use with this tool. A `canvas.toml` skeleton is written with the Canvas domain and course ID pre-filled from the export metadata.

`import` does not write a manifest. If you will sync the imported repo back to the course it was exported from (or to a copy of it), run `fix-manifest --pair-canvas-with-local` before the first `update`. Otherwise `update` creates a duplicate of every item (see "Checking and repairing the manifest").

`import` also writes an empty `[relative_due_dates.tables.default]` section at the end of `course_settings.toml` (with the shared settings, `dont_reschedule_dates_before` and `clamp_lock_at_to_last_day_of_term` commented out, every allowed value listed, and `default_unlock_time = "00:00"` and `default_lock_time = "23:59"` set) and, unless the file is already there, a fully commented-out `course_settings/term_dates.toml` that shows the [term file](#the-term-file) format. See [Generating due dates from offsets](#generating-due-dates-from-offsets-generate-due-dates).

Every top-level folder the tool recognizes (`pages/`, `assignments/`, `discussions/`, `announcements/`, `quizzes/`, `question_banks/`, `modules/`, `snippets/`, `assets/`, `course_settings/`) is created even if the course has nothing to put in it, so the repo layout always matches [How it works](#how-it-works) and there's an obvious place to add new content later. A starter `.gitignore` and `.canvasignore` are also written — both cover common OS/editor/Office junk files, plus commented-out examples of course-specific patterns (per-term-only material, feedback drafts) you can uncomment or adapt as the course grows. `.canvasignore` also actively excludes `course_definition/**` — instructor reference material (scope-and-sequence docs, curriculum outcome guides) that should never be uploaded to Canvas — and `question_banks/**`, since Canvas's API cannot create or update question banks. If the export contains any question banks, `import` prints a warning saying they cannot be re-uploaded.

**Front page.** If the export marks a page as the course home page, `import` writes `front_page = "pages/<slug>.md"` into `course_settings/course_settings.toml`. Canvas stores this on the page itself rather than in its course-settings file, so `default_view` alone does not say *which* page is the home page. Keeping the key matters for more than `update`: a home page is in no module and nothing links to it, so `front_page` is the only thing marking it as referenced — without it, `find-local-orphans` reports your landing page as unused. Imports made before 2026-09 are missing the key; if your home page went missing after an orphan cleanup, recover it from git and add the key by hand.

**Group sets/group categories.** A Canvas export names the group set/group category of each group discussion and group assignment, but does not contain the group sets/group categories themselves or their groups (those are roster data). `import` writes `group_category_id: "<name>"` into each such discussion's and assignment's frontmatter and lists every name once in `group_categories` in `course_settings.toml` (written as `group_categories = []` when the course has none). The first `update` into a course that lacks them creates them, empty; put students into groups in Canvas. See [Group sets/group categories](#group-setsgroup-categories-group_categories).

**Announcements** are imported into an `announcements/` folder, one Markdown file per announcement. Only the announcement itself is imported — any student replies, likes, or comments are not part of a Canvas export, so there is nothing to import. Each file gets `published: false`, which means `update` leaves it **staged (not posted)** until you set `published: true` — handy for re-posting announcements when the time is right (e.g. a midterm reminder the week before the midterm). The frontmatter keeps `title` and `published` as active fields; the original export's other metadata (post date, workflow state, etc.) is preserved as commented-out lines you can uncomment to apply (see [Announcement](#announcement-announcements)).

> **Heading levels:** Canvas already strips H1s from the content it exports, so imported headings normally keep their original levels — an H2 stays an H2. As a safety net, if a converted file *does* still contain an H1 (which Canvas would silently turn into an inaccessible styled paragraph; see the H1 warning above), the import shifts every heading in that file down one level so the H1 becomes an H2. Files without an H1 are left untouched.
>
> **Links to missing content:** When a page links to a Canvas item that isn't in the export (usually a link copied from an older course whose target was never brought over), import keeps the link text as plain text, drops the link, and prints a warning naming the file and link text. Links to graded quizzes and graded discussions, which Canvas records by their assignment ID, resolve to the imported quiz or discussion file.

> **Tables:** Tables are imported as pipe tables (`| a | b |` rows with a `| --- | --- |` line under the header), which stay correct however the columns line up. A table that a pipe table can't represent — a cell holding more than one paragraph, a list or a heading, or merged cells — is imported as an HTML `<table>` block instead. Repos imported with older versions may contain grid tables (`+-----+` borders) whose columns no longer line up; those render as one merged cell per row. `fix-markdown` converts them (see [Cleaning Word debris out of Markdown](#cleaning-word-debris-out-of-markdown-fix-markdown)).

> **Attribute cleanup:** Pandoc attaches curly-brace attribute blocks (e.g. `## Heading {#id .class style="..."}`) to headings, links, images, spans, and fenced divs during HTML→Markdown conversion. Import strips these down to just `id` (kept in case a table of contents links to it) and `style` (kept as user-authored formatting) — classes and other Canvas-internal attributes are dropped. If nothing is left, the `{...}` is removed entirely, and an emptied fenced div (`:::`) is unwrapped rather than left as an empty wrapper.
>
> **Nested span collapsing:** Pandoc writes an HTML `<span>`/`<div>` as `[content]{#id .class}`, and Canvas wraps exported content in several of these. Once the attribute cleanup above drops the meaningless `{.class}` blocks, what is left is a run of bare nested brackets that carry no formatting at all:
>
> ```text
> [[[[[[[[[text]]]]]]]{#module_sequence_footer_container}]]
> ```
>
> Import collapses each run to only the pairs that still mean something — a link, a reference, or a surviving attribute block — so the example above becomes `[text]{#module_sequence_footer_container}`.
>
> This is not just tidiness. Pandoc parses nested bracketed spans by backtracking exponentially, at roughly 3x per level: three levels take 0.07s, seven take 4.9s, and nine take *minutes* on a file of a few hundred bytes — every time anything converts that file. A course imported before this pass existed can still contain such runs; `find-local-orphans` will name the file and tell you to check for nested `[]`s.
>
> Only *contiguous* runs of two or more `[` are collapsed. A lone `[text]` and ordinary prose like `the value at position [0]` are left alone, as are escaped brackets (`\[`), fenced code blocks, and inline code spans — `a[i][j]` is real content in a programming course. Pandoc escapes author-typed literal brackets when it writes Markdown, so an *unescaped* run is always its own span markup, never something the author wrote.

### Verifying the import

After importing, run the coverage checker to spot-check that content from the IMSCC made it into the Markdown repo.  This script is **not** part of the automated test suite — run it manually after an import:

```bash
python scripts/check_imscc_coverage.py course-export.imscc ./my-course-repo
```

Options:

| Flag                | Default                                            | Description                                                      |
| ------------------- | -------------------------------------------------- | ---------------------------------------------------------------- |
| `--min-words N`     | 10                                                 | Minimum fragment length; increase to reduce coincidental matches |
| `--seed N`          | 42                                                 | Random seed — change to sample different fragments               |
| `--categories LIST` | `announcement,assignment,discussion,page,syllabus` | Comma-separated types to check                                   |

Example output:

```text
Parsing IMSCC manifest...
Building Markdown corpus from: ./my-course-repo

Checking 47 resources...

  [ OK ] assignment: 'Week 1 Problem Set'
  [ OK ] page: 'Syllabus'
  [MISS] discussion: 'Introduce Yourself'
  [SKIP] syllabus: 'Syllabus'  (< 10 words)
  ...

============================================================
Results: 44 OK  |  1 MISSING  |  2 skipped (too short)  |  47 total checked
============================================================

1 MISSING fragment(s):

  Type:    discussion
  Title:   Introduce Yourself
  Source:  g_discussion_1.xml
  Output:  discussions/introduce-yourself.md
  Context: ...Tell us your >>>>name, your background, and what you hope<<<< to get from...
```

Exit code 0 means all sampled fragments were found. Exit code 1 means at least one was missing.

## Listing content titles (`list-titles`)

The `list-titles` subcommand prints every assignment, discussion, and quiz (and
every announcement that has a `due_dates` entry, under its posting date) in
the repo along with its due date (if any) and file path. Items are sorted by
due date (earliest first); items without a due date are listed last,
alphabetically by title.

```bash
markdown-to-canvas list-titles path/to/course-repo
markdown-to-canvas list-titles 142            # a registry key, or omit it inside the course
```

Example output:

```text
Week 1 Problem Set  2025-02-01 23:59  assignments/week1.md
Introduce Yourself  2025-02-01 23:59  discussions/week1-intro.md
Midterm Quiz        2025-03-01 23:59  quizzes/midterm/midterm.md
A Quiz                                quizzes/a-quiz/a-quiz.md
```

This is useful when setting up the centralized `due_dates` table in
`course_settings.toml` — you can see all available titles at a glance.
Due dates shown reflect centralized overrides when present. A
[checkpointed discussion](#discussion-checkpoints) is listed under its
reply-to-others date, its overall due date.

---

## Generating due dates from offsets (`generate-due-dates`)

A course usually has the same schedule every term: "Problem Set 1 is due four
class days after the term starts, and locks a week later". `generate-due-dates`
lets you write that schedule once, as offsets, and turns it into the absolute
dates of the [`due_dates`](#centralized-due-dates) table at the start of each
term. After that `due_dates` is yours: edit any date by hand and run `update` as
usual. The command changes only your local `course_settings.toml`; it never
contacts Canvas.

```bash
# Show what would change, without writing anything
markdown-to-canvas generate-due-dates --term course_settings/term_dates.toml --noop

# Compute the dates, show the changes, and ask before writing them
markdown-to-canvas generate-due-dates [COURSE_DIR] [--term TERM_FILE] [--table NAME]

# Both may be short names from the registry and the terms directory
markdown-to-canvas generate-due-dates 142 --term 2026Fall

# Without --term: the registry's current_term (see "The current term")
markdown-to-canvas generate-due-dates 142

# Then send them to Canvas as usual
markdown-to-canvas update
```

It works from two inputs: a **term file** that holds what changes each term
(dates, holidays, time zone), and a **relative table** in `course_settings.toml`
that holds the schedule. The term file comes from `--term`, or from the
registry's [`current_term`](#the-current-term) when `--term` is left out, so a
new term needs a new term file and no edit to the schedule.

### The term file

A TOML file, named on the command line by its path or by a term name (see
[Term names](#term-names)). `import` writes
a fully commented-out example, `course_settings/term_dates.toml`, if there is not
one already. Remove the leading `# ` from the lines you want and fill in your
values:

```toml
first_day = 2026-09-30
last_day = 2026-12-18
time_zone = "America/Los_Angeles"    # an IANA name, so daylight-saving time is handled
default_due_time = "23:59"
noninstructional_days = [
  { title = "Veterans Day", date = 2026-11-11 },
  { title = "Thanksgiving", date = 2026-11-26 },
]
```

All keys except `noninstructional_days` are required, and a misspelled key is an
error. The term file does not say which relative table to use: pass `--table`
(below). A term file that still has a `relative_table` key is rejected with a
message saying so; `upgrade` removes the line from the copy in
`course_settings/`, and you delete it from other copies by hand.

### The `[relative_due_dates]` section

All the settings live in one section of `course_settings.toml`, so they stay out
of the top-level keys. `import` writes an empty one, and `upgrade` adds one to
older repos.

```toml
[relative_due_dates]
# Shared by every table below (a table may set its own to override):
days_of_week = ["Mon", "Wed"]              # Mon Tue Wed Thu Fri Sat Sun, in any order
class_on_noninstructional_days = false     # default false
unlock_relative_default = "NONE"           # see "Lock and unlock dates" below
lock_relative_default = "+7 CALENDAR_DAY"
default_unlock_time = "00:00"              # see "Lock and unlock dates" below
default_lock_time = "23:59"
clamp_lock_at_to_last_day_of_term = true   # default false; see "Lock dates and the end of the term"
# Section-wide only (a table may not set it); see "Not rescheduling past dates":
dont_reschedule_dates_before = "2026-10-21"
# Written by generate-due-dates; do not edit. See "Noticing an edited table":
last_generated_hash = "27353b3807b597fe"

[relative_due_dates.tables.quarter11]      # one table per schedule
ignore = ["Week 10 Problem Set"]           # optional: titles that don't exist in this schedule
items = [
    { name = "Introduce Yourself", relative_to = { type = "FIRST_CLASS_OF_QUARTER" } },
    { name = "Week 1 Problem Set", relative_to = { type = "START_OF_QUARTER" }, offsets = ["+2 CLASS_DAY"] },
    { name = "Week 1 Discussion", type = "discussion", relative_to = { type = "ASSIGNMENT", assignment_name = "Week 1 Problem Set" }, offsets = ["-1 CALENDAR_DAY"], unlock_offset = "NONE" },
    { name = "Midterm Quiz", type = "quiz", relative_to = { type = "NO_DUE_DATE" } },
    { name = "Final Project", relative_to = { type = "ABSOLUTE_DATE", date = "2026-12-04" } },
]

[relative_due_dates.tables.summer8]        # e.g. a shorter summer term
days_of_week = ["Mon", "Tue", "Wed", "Thu"]
items = [ ... ]
```

Each item has:

| Key | Meaning |
| --- | --- |
| `name` | The title of an assignment, discussion or quiz, matched the way `due_dates` entries are. |
| `type` | Optional: `assignment`, `discussion` or `quiz`. Needed only when two items share a title. |
| `relative_to` | Where counting starts: `{ type = "START_OF_QUARTER" }` (the term's `first_day`), `{ type = "FIRST_CLASS_OF_QUARTER" }` (the first class day on or after it), `{ type = "NO_DUE_DATE" }` (the item gets `due_at = "NONE"`), or `{ type = "ASSIGNMENT", assignment_name = "Other item" }` (the other item's due *date*; the time of day starts again at `default_due_time`), or `{ type = "ABSOLUTE_DATE", date = "2026-09-28" }` (a fixed date, at `default_due_time`; offsets count from it, and other items may be relative to it). An item can be relative only to another item of the same table that has a due date. |
| `offsets` | A list of offsets applied in order (below). May be empty. |
| `unlock_offset`, `lock_offset` | Optional. How far from the item's own due date it unlocks or locks. |
| `virtual` | Optional, `true` or `false` (the default). `true` makes the item a name for a date rather than an assignment, discussion or quiz; see [Virtual dates](#virtual-dates-virtual--true). |
| `reply_to_topic_offsets` | Only for a [checkpointed discussion](#discussion-checkpoints). Offsets from the item's due date (its reply-to-others date) to its reply-to-topic date, for example `["-2 CALENDAR_DAY"]`; see below. |

Tables are named, and one run uses one of them: the one named by `--table`, else
the table named `default`. If there is no `default` table and none is chosen, the
command lists the table names and stops. That is how one repo can carry both an
11-week and an 8-week schedule: keep the usual one as `default` and pick the other
with `--table summer8`. The `ignore` list quiets
the warnings below for titles that belong to another table.

**Checkpointed discussions.** For a checkpointed discussion, the item's
`relative_to` and `offsets` give its overall due date, which is the date the
replies to other students are due. `reply_to_topic_offsets` count from that date
to the earlier date the student's own post is due:

```toml
{ name = "Unit 02 Forum", type = "discussion", relative_to = { type = "ASSIGNMENT", assignment_name = "Hybrid Participation: Week 02" }, offsets = ["-1 CALENDAR_DAY"], reply_to_topic_offsets = ["-2 CALENDAR_DAY"] },
```

`generate-due-dates` then writes `reply_to_topic_due_at` and
`reply_to_others_due_at` into the item's `due_dates` entry instead of `due_at`
(removing a `due_at` the entry had, and the reverse when the key is taken off
an item). The offsets work as below; an `ABS_TIME` among them sets the earlier
date's time. A reply-to-topic date after the overall date, or outside the term,
is an error. `unlock_offset` and `lock_offset` count from the overall date, an
item relative to the discussion counts from its overall date, and
`dont_reschedule_dates_before` applies to each of the two dates separately.

### Offsets

| Offset | Meaning |
| --- | --- |
| `"+7 CALENDAR_DAY"`, `"-2 CALENDAR_DAY"` | Move that many calendar days. |
| `"+1 CLASS_DAY"`, `"-1 CLASS_DAY"` | Move to the next or previous day in `days_of_week`, skipping the term file's `noninstructional_days` unless `class_on_noninstructional_days` is true. Counting from a day that is not a class day lands on the first class day. |
| `"Fri NEAREST_CALENDAR_DAY"` | Move to the closest date, earlier or later, that is a Friday (any weekday abbreviation). A date already on a Friday does not move. |
| `"17:00 ABS_TIME"` | Set the time of day; the date stays. |

Every item starts at `default_due_time` on its starting date, so
`["+3 CALENDAR_DAY"]` alone means "three days later at 23:59". The time stays the
same clock time all term: 23:59 remains 23:59 on both sides of a daylight-saving
change, and each date gets the UTC offset in force on that day.

**Lock and unlock dates.** `unlock_offset` and `lock_offset` use the same
offsets, counted from the item's own due date (so `"-7 CALENDAR_DAY"` unlocks a
week before it is due). Each may be one string or a list, for example
`["+7 CALENDAR_DAY", "08:00 ABS_TIME"]`. The value `"NONE"` clears the date;
"unlock everything at the start of the quarter" is `unlock_relative_default =
"NONE"`. An item with no `unlock_offset` or `lock_offset` of its own uses the
table's `unlock_relative_default` / `lock_relative_default`, then the shared
ones; with none at all, the entry gets `"KEEP"` (leave the Canvas value alone).
An item with no due date that has an offset rule for lock or unlock gets `"KEEP"`
and a warning.

**Unlock and lock times.** Counting from the due date keeps the due date's time
of day, so an item due at 23:59 would also unlock at 23:59. `default_unlock_time`
and `default_lock_time` (`"HH:MM"`; shared, and a table may set its own) give
the time of day for unlock and lock dates instead. `import` writes
`default_unlock_time = "00:00"` and `default_lock_time = "23:59"`. A time
chosen explicitly wins over them:

* An item whose own `offsets` set its due time (for example
  `["+1 CLASS_DAY", "17:00 ABS_TIME"]`) unlocks and locks at that time: due at
  17:00 with `"+7 CALENDAR_DAY"` locks at 17:00 a week later.
* An `ABS_TIME` in the unlock or lock rule (the item's own or a default rule)
  sets that date's time.

Without the two settings, unlock and lock dates keep the due date's time.
`NONE`, `KEEP` and items with no due date are not affected.

**Lock dates and the end of the term.** An item due near the end of the term
with `"+7 CALENDAR_DAY"` would lock after the term is over, and a `NONE` lock
rule leaves an item open for good. With
`clamp_lock_at_to_last_day_of_term = true` (shared, and a table may set its
own; default false), `generate-due-dates` writes the term file's `last_day` at
23:59, in the term's time zone, as `lock_at` for:

* every item whose computed lock date is later than that, and
* every item whose lock rule is `NONE`, with or without a due date.

The comparison uses the final lock date, after `default_lock_time` and any
`ABS_TIME`. Earlier lock dates are unchanged. An item with no lock rule
(`"KEEP"`) is left alone, so a lock date written by hand in `due_dates` stays as
it is, and unlock and due dates are never changed. `import` writes the setting
commented out, so removing the `# ` turns it on. The run reports how many lock
dates were set this way (see [Running it](#running-it)).

### Virtual dates (`virtual = true`)

An item with `virtual = true` gives a name to a date, such as the start of a
week, so that other items can be relative to it and
[date placeholders](#quoting-due-dates-in-text-replace_date_with) can quote it.
Its date is computed like any other item's and written to `due_dates` as a
[virtual entry](#virtual-entries-named-dates), which `update` never sends to
Canvas. It does not need to match any content.

This is useful because counting class days from the start of the term is not
the same as counting calendar weeks. "+5 CLASS_DAY" moves by one whenever a
non-instructional day falls in the first weeks. To say "due on the second class
day of week 3", name the start of week 3 and count from it:

```toml
[relative_due_dates.tables.default]
items = [
    { name = "Start_of_week_3", virtual = true, relative_to = { type = "START_OF_QUARTER" }, offsets = ["+14 CALENDAR_DAY"] },
    { name = "Lab 3", relative_to = { type = "ASSIGNMENT", assignment_name = "Start_of_week_3" }, offsets = ["-1 CALENDAR_DAY", "+2 CLASS_DAY"] },
]
```

`"-1 CALENDAR_DAY", "+2 CLASS_DAY"` means "the second class day on or after
that date". A non-instructional day in week 1 or 2 does not move Lab 3; one in
week 3 moves it to the next class day, as for any `CLASS_DAY` offset. Items
refer to a virtual item with the usual `ASSIGNMENT` anchor, and a virtual item
may itself be relative to another virtual item (for example `Start_of_week_4`
seven days after `Start_of_week_3`). As with every `ASSIGNMENT` anchor, only
the date carries over; the time of day starts again at `default_due_time`.

Rules for virtual items, each checked before anything is written:

* A virtual item may not have `type`, `unlock_offset` or `lock_offset`, and may
  not be relative to `NO_DUE_DATE`: it always has a date and has no lock dates.
* Its date must fall inside the term, like a due date. A virtual date before
  `first_day` or after `last_day` is listed in the same out-of-term error.
* Its name may not be the same as another item's in the table, nor the title of
  an assignment, discussion or quiz in the repo (titles in the table's `ignore`
  list count too). The error names the content file.

`generate-due-dates` writes each virtual item to `due_dates` as
`{ name = "Start_of_week_3", virtual = true, due_at = "2026-10-14T23:59:00-07:00" }`
and lists it with the other changes, marked as virtual:

```text
Start_of_week_3 (virtual) (new entry):
	due_at: 2026-10-14T23:59:00-07:00
```

A changed virtual date counts as a change like any other: the command asks
before writing it, and `dont_reschedule_dates_before` keeps a virtual date at or
before the cutoff as it does a due date. Virtual items are not warned about as
titles that match no content. A virtual entry the table no longer produces (you
removed or renamed the item) is left in `due_dates` and listed among the entries
the table did not produce; delete it by hand if nothing quotes it.

The kind of an item and of its entry must agree. If `due_dates` still has an
ordinary entry for a name that is now a virtual item (for example one with
`unlock_at` and `lock_at`, written before you marked the item virtual), the
command stops with an error naming it and writes nothing: delete the entry, or
make it `virtual = true` with only `name` and `due_at`. The same error is
reported for an ordinary item whose name is a virtual entry's.

### Running it

`generate-due-dates` calculates every date first and shows what would change,
in yellow for real changes. Fields are listed alphabetically, and when both the old
and new value are dates they are printed on two lines with the values in the same
columns, so you can see which part changed:

```text
Course dir: /home/me/cs142
Not rescheduling dates: no cutoff (dont_reschedule_dates_before is not set)
Relative table: default
Week 1 Problem Set:
	due_at: 2026-01-01T00:00:00-08:00
	     -> 2026-10-05T23:59:00-07:00
	lock_at: KEEP -> 2026-10-12T23:59:00-07:00
Week 1 Discussion (discussion) (new entry):
	due_at: 2026-10-07T23:59:00-07:00
	lock_at: 2026-10-14T23:59:00-07:00
	unlock_at: NONE
41 unchanged entries
Write these dates into due_dates? [y/N]:
```

Nothing is written until you answer yes. With `--noop` it shows the changes and
stops. Without a terminal (a script) it refuses unless you pass `--yes`, which
skips the question but still prints the changes. If nothing would change it says
so and does not ask. A run that finishes without errors also records
`last_generated_hash` (see
[Noticing an edited table](#noticing-an-edited-table-last_generated_hash)).

For each item of the table, an existing `due_dates` entry with the same `name`
(and `type`, when both give one) gets its `due_at`, `unlock_at` and `lock_at`
replaced; other keys of the entry, such as `only_if`, are kept. An item with no
entry gets a new one. Entries the table has no item for are left alone, and
comments and formatting elsewhere in the file are kept. The command always
computes every item and never looks at course flags: `update` applies `only_if`
afterwards, as it does for hand-written entries. Because a run overwrites the
three dates of every item in the table, hand edits made since the last run show
up in the changes as `old -> new`; run it once at the start of a term rather
than after you start editing. To run it again during the term without moving
dates that have already passed, set
[`dont_reschedule_dates_before`](#not-rescheduling-past-dates-dont_reschedule_dates_before).

It prints warnings, each naming the table or tables responsible:

* An item that matches no assignment, discussion or quiz (in the relative
  table, and in `due_dates` too if it has an entry there).
* An assignment, discussion or quiz that is in neither the relative table nor
  `due_dates`, or that has a `due_dates` entry but no item in the table.
* A notice listing `due_dates` entries the table did not produce (for example
  left from another table), which stay as they are.

It also checks every [date placeholder](#quoting-due-dates-in-text-replace_date_with)
in the repo against `due_dates` as it will be after the run (snippets expanded,
every `#if` branch checked, `only_if` not applied). Each one that will not
resolve is printed in red with the other errors. The dates are still written
when you confirm, but the command exits with an error, because `update` would
refuse to upload those files.

When `clamp_lock_at_to_last_day_of_term` set any lock dates to the end of the
term, a line counts them and says why, for example:

```text
4 lock dates set to the term's last day (Fri Dec 18, 2026 11:59 PM PST): 3 were later, 1 was NONE
```

It is printed on every run where it applies, including runs where nothing
changes and `--noop` runs, so it explains a lock date that is not where the lock
rule alone would put it. With `--verbose`, each of those items is listed under
it with `later` or `was NONE`. A lock date kept by
[`dont_reschedule_dates_before`](#not-rescheduling-past-dates-dont_reschedule_dates_before)
is not counted.

Titles in the table's `ignore` list are not reported. A problem in the settings,
such as an unknown key, an unreadable offset, an item relative to a missing
item, or a circular chain, stops the run with an error naming it before anything
is written.

An item whose computed due date falls before the term file's `first_day` or
after its `last_day` is also an error. The run stops before showing any changes,
nothing is written (with `--yes` or `--noop` too), and the error lists every
such item. Only `due_at` is checked; lock and unlock dates often fall outside
the term on purpose. When the item's date comes from an `ABSOLUTE_DATE` anchor,
the error names that date, and for an item counted from another item's
`ABSOLUTE_DATE` it names that item too.

This makes `ABSOLUTE_DATE` safe for a one-term exception. To give one item a
different date this term without losing its usual schedule, change its
`relative_to` to `ABSOLUTE_DATE` and keep the usual line in a comment beside it:

```toml
items = [
    # Usual schedule; put this back next term:
    # { name = "Lab 3", relative_to = { type = "START_OF_QUARTER" }, offsets = ["+5 CLASS_DAY"] },
    { name = "Lab 3", relative_to = { type = "ABSOLUTE_DATE", date = "2026-10-20" } },
]
```

Next term that date is before the new `first_day`, so `generate-due-dates`
stops with an error until you restore the commented line. Items relative to
`Lab 3` follow the absolute date this term, and are named in the same error
next term.

The arithmetic is a port of the calculation in MikesGradingTool, with these
differences. Counting across a daylight-saving change
keeps the clock time (the grading tool's dates drift by an hour there). `-N
CLASS_DAY` goes to the previous class day even with three or more class days a
week. An item relative to an item with no due date is an error. To bring an
existing grading-tool course over, `scripts/harvest_relative_due_dates.py
CONFIG.json COURSE` prints its schedule as a `[relative_due_dates]` section to
paste into `course_settings.toml` (the table is named after the course, so pass it
with `--table COURSE` when generating), and `... CONFIG.json --term` prints
the matching term file (first and last day, time zone, default due time and
holidays) to save as `course_settings/term_dates.toml`. The script needs only
[`uv`](https://docs.astral.sh/uv/) (it declares its one dependency inline), so
you can copy it anywhere on your `PATH`, run `chmod +x` on it, and run it by
name.

### Noticing an edited table (`last_generated_hash`)

`update` and `publish` read only `due_dates`. If you edit `[relative_due_dates]`
and forget to run `generate-due-dates`, they keep using the old dates. To catch
this, `generate-due-dates` records a fingerprint of the section when it brings
`due_dates` in line with it:

```toml
[relative_due_dates]
# Written by generate-due-dates; do not edit.
last_generated_hash = "27353b3807b597fe"
```

The fingerprint covers every setting and every table in `[relative_due_dates]`
(tables you did not generate from and `dont_reschedule_dates_before` included),
except `last_generated_hash` itself. Comments and formatting do not affect it.
`due_dates` and the term file are not part of it.

`generate-due-dates` writes it on every run that finishes without errors:

* When you confirm the changes, it is written together with the dates.
* When nothing would change, and the fingerprint is missing or out of date, it
  writes only `last_generated_hash`, without asking (also without a terminal or
  `--yes`), and prints
  `Recorded last_generated_hash in [relative_due_dates]; due_dates already matches.`

It is not written with `--noop`, when you answer no, or when the run ends with an
error: a due date outside the term, an entry left unchanged because of
[`dont_reschedule_dates_before`](#not-rescheduling-past-dates-dont_reschedule_dates_before),
or a date placeholder that does not resolve. In the last two cases the other
dates are still written, but the fingerprint is not, so the warning below stays
until the problem is fixed and the command is run again.

`update` (including `-t`/`-s`, `--noop` and `--check-as-new-course`) and
`publish` compare the fingerprint with the section. When they differ they print,
in yellow:

```text
WARNING: [relative_due_dates] has changed since generate-due-dates last wrote due_dates. Run generate-due-dates to update due_dates.
```

When there is no `last_generated_hash` at all they print:

```text
WARNING: [relative_due_dates] has no fingerprint, so it is assumed to have changed since generate-due-dates last wrote due_dates. Run generate-due-dates to update due_dates and record a fingerprint.
```

The warning is printed twice: near the start (for `update`, right under the
course header and any `Flags:` lines; for `publish`, before staging) and again
after the command's last line ("Update successful" and the like, or "Built
static site: ..."). It does not stop the command or change its exit status, and
the dates in `due_dates` are used as they are. Nothing is printed when no table
in the section has an item, so a course that does not use relative due dates
(such as one with only the empty table `import` writes) never sees it.

An edit that changes no date, such as one to a table you do not use or to the
cutoff, still triggers the warning. Running `generate-due-dates` then finds
nothing to change, records the new fingerprint, and the warning goes away.

Two kinds of change are not noticed: edits to the term file (a new holiday, a
different `last_day`), and hand edits to `due_dates`. Run `generate-due-dates`
yourself after editing the term file.

### Not rescheduling past dates (`dont_reschedule_dates_before`)

Partway through a term you may need to regenerate the schedule, for example
after adding a closure to the term file or changing an offset, without moving
dates that students have already passed. Set a cutoff in `[relative_due_dates]`:

```toml
[relative_due_dates]
dont_reschedule_dates_before = "2026-10-21"         # the end of Oct 21: 23:59:59
# dont_reschedule_dates_before = "2026-10-21 08:00" # or an exact time
# dont_reschedule_dates_before = ""                 # no cutoff
```

The value is `"YYYY-MM-DD"`, meaning the end of that day, or
`"YYYY-MM-DD HH:MM"`, read in the term file's `time_zone`. `""` or leaving the
key out means no cutoff. Any other form, including a UTC offset, a `T`
separator or an unquoted TOML date, is an error. The key applies to every table
and cannot be set on one. `import` writes it commented out.

`generate-due-dates` still computes every date, then decides each of
`unlock_at`, `due_at` and `lock_at` separately for each existing `due_dates`
entry:

* A field whose **current** value in `due_dates` is a date on or before the
  cutoff is left as it is. A current date without a UTC offset is read in the
  term's time zone.
* Any other field is written as computed, even when the new date falls before
  the cutoff. `NONE`, `KEEP`, `CREATE_NONE_THEN_KEEP`, an empty value and a
  missing field have no date to protect, so they are written as computed.
* An item with no `due_dates` entry gets a new entry with all three dates.

So an assignment that is open (unlocked, not yet due) keeps its `unlock_at` and
gets its new `due_at` and `lock_at`.

The cutoff must fall inside the term: from 00:00 on the term file's `first_day`
through the end of its `last_day`. Otherwise the command stops with an error,
before computing or writing anything. This catches a cutoff left over from last
term: `due_dates` still holds last term's dates at that point, so an old cutoff
would freeze most or all of them. At the start of each term, set the key to
`""` or to a date in the new term.

Keeping some dates and changing others can leave an entry out of order:
`unlock_at` after `due_at`, `due_at` after `lock_at`, or `unlock_at` after
`lock_at`. Canvas would reject those dates. Such an entry is reported as an
error and none of its dates change. The other entries are written as usual, and
the command exits with status 1, also with `--noop` or when you answer no. Fix
that entry by hand.

The first line after the course directory always states the cutoff. When any
item had a date kept that would otherwise have changed, a line counts them,
even when nothing else changes. `--verbose` (`-v`) lists them, with the fields
that were kept:

```text
Course dir: /home/me/cs142
Not rescheduling dates on or before: Wed Oct 21, 2026 11:59 PM PDT (dont_reschedule_dates_before)
Relative table: default
Week 6 Problem Set:
	due_at: 2026-11-02T23:59:00-08:00
	     -> 2026-11-04T23:59:00-08:00
  ERROR: Week 4 Lab: keeping the dates on or before 2026-10-21 puts unlock_at (kept, 2026-10-20T23:59:00-07:00) after due_at (computed, 2026-10-19T23:59:00-07:00). None of its dates were changed; fix the entry by hand.
12 resources were not rescheduled because of dont_reschedule_dates_before date of Wed Oct 21, 2026 11:59 PM PDT
	Week 1 Problem Set: unlock_at, due_at, lock_at
	Week 4 Discussion (discussion): unlock_at
	...
30 unchanged entries
Write these dates into due_dates? [y/N]:
```

Only `generate-due-dates` reads the key; `update` sends `due_dates` as it
always does. An entry whose dates did not change makes no Canvas call. When
some of an entry's dates change, `update` sends all of that entry's dates,
kept ones included. A date you changed by hand in Canvas (not in `due_dates`)
is then set back to the `due_dates` value, as with any edited entry.

One `due_dates` array is shared by every section of a repo that drives several
Canvas courses, so a run produces one set of dates. Sections that need different
term lengths need separate repos, or hand-edited entries.

## Resolving external-tool labels (`create-tool-aliases`)

Canvas does not export the names of external tools that are used only in course
navigation, so after `import` the `tab_configuration` in
`course_settings/course_settings.toml` has empty `label = ""` placeholders for
those tools. The `create-tool-aliases` subcommand fills in these labels by
reading the navigation tabs from a live Canvas course.

### Workflow

1. Import the `.imscc` file into an empty Canvas course (via the Canvas UI:
   Settings → Import Course Content).
2. Run `create-tool-aliases`, passing any URL from that course:

   ```bash
   markdown-to-canvas create-tool-aliases https://school.instructure.com/courses/12345
   ```

   Any URL containing `/courses/<id>` works — you can paste whatever page you
   happen to have open (e.g. `.../courses/12345/rubrics`).

3. The subcommand prints a complete `tab_configuration` block to stdout with
   tool labels filled in:

   ```toml
   tab_configuration = [
       { id = "home" },
       { id = "modules" },
       { id = "assignments" },
       { label = "Zoom", id = "context_external_tool_gd9568f5b0d2a343486654adb2ae69aac" },
       { label = "Panopto Recordings", id = "context_external_tool_g67e4019c6ea3ce88e6856319395ed4e4" },
       { id = "grades" },
       { id = "people" },
   ]
   ```

4. Compare this output with the `tab_configuration` in your working course's
   `course_settings/course_settings.toml` and fill in (or replace) the labels.

The API token is read from the `CANVAS_API_TOKEN` environment variable. The
base URL is extracted from the course URL, so no `canvas.toml` is needed for
this subcommand.

> **Note:** The tool order in the output should match the order in the imported
> course's navigation sidebar. If the order differs from your working course's
> `tab_configuration`, rearrange the entries manually — sync matches tabs by
> label, not by position or id.
