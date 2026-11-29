# record-canvas-urls Specification

## Purpose

Lets a person who edits a Markdown source file see the live Canvas URL of the
item that the file makes, one URL for each course section that the repo feeds.

## Requirements

### Requirement: URL comment line format

A Canvas URL comment line SHALL have the form
`    # URL for <label>: <url>`: four spaces, `#`, one space, `URL for `, the
label, `: `, and the absolute URL. The tool SHALL treat a frontmatter line as
a URL comment line only when, after leading whitespace, it is `#`, optional
whitespace, `URL for `, a label, `: ` and a value that starts with `http://`
or `https://`. Other comment lines SHALL NOT be changed.

#### Scenario: Line written for a page
- **WHEN** the run's label is `OL3`, the config's `base_url` is `https://canvas.example.edu`, the course ID is `111`, and `pages/week-1.md` has the page slug `week-1`
- **THEN** the file's frontmatter has the line `    # URL for OL3: https://canvas.example.edu/courses/111/pages/week-1`

#### Scenario: Other comments are not touched
- **WHEN** the frontmatter has the line `    # delayed_post_at: 2026-01-05`
- **THEN** that line is unchanged after the run

### Requirement: Which files get a URL line

When the feature is on, `update` SHALL write a URL line into each Markdown
file that has a manifest entry with a Canvas item, for these types: page
(including the front page), assignment, discussion, announcement, quiz (the
quiz's main `.md` file only), module (`modules/*.md`) and the syllabus
(`course_settings/syllabus.md`). The URL SHALL be:

- page: `<base_url>/courses/<course_id>/pages/<slug>`
- assignment: `<base_url>/courses/<course_id>/assignments/<id>`
- discussion and announcement: `<base_url>/courses/<course_id>/discussion_topics/<id>`
- quiz: `<base_url>/courses/<course_id>/quizzes/<id>`
- module: `<base_url>/courses/<course_id>/modules#module_<id>`
- syllabus: `<base_url>/courses/<course_id>/assignments/syllabus`

The tool SHALL NOT write URL lines into assets, snippets, quiz question files,
question-bank files, or files matched by `.canvasignore`. A file with no
manifest entry (for example an announcement with `published: false` that was
never posted) SHALL get no line.

#### Scenario: Quiz main file only
- **WHEN** `quizzes/quiz-1/quiz-1.md` is synced with its questions
- **THEN** `quiz-1.md` has a URL line ending in `/quizzes/<id>` and no file in `quizzes/quiz-1/questions/` is changed

#### Scenario: Unposted announcement
- **WHEN** `announcements/midterm.md` has `published: false` and no manifest entry
- **THEN** the file is not changed

#### Scenario: Syllabus
- **WHEN** `course_settings/syllabus.md` has a manifest entry
- **THEN** it has a URL line ending in `/courses/<course_id>/assignments/syllabus`

### Requirement: Placement and order of URL lines

The tool SHALL update an existing URL line for the run's label in place,
wherever it is in the frontmatter. When the file has no line for the run's
label, the tool SHALL add one: into the group of adjacent URL lines that holds
the first URL line, in natural-sort order of labels (`OL3` before `OL4` before
`OL10`; digits before letters); when the frontmatter has no URL line, directly
after the opening `---`. A file with no frontmatter SHALL get a new
frontmatter block that holds only the URL line. Lines for other labels SHALL
NOT be changed, moved or removed.

#### Scenario: Second section added in sorted position
- **WHEN** the frontmatter starts with `    # URL for OL4: <url4>` and the run's label is `OL3`
- **THEN** the line `    # URL for OL3: <url3>` is added directly above the `OL4` line

#### Scenario: Moved line stays where it is
- **WHEN** the user moved the `OL3` line below `title:` and the page's slug changed
- **THEN** the `OL3` line keeps its position and shows the new URL

#### Scenario: File without frontmatter
- **WHEN** `pages/notes.md` starts with `Some text` and has a manifest entry
- **THEN** the file starts with `---`, the URL line, `---`, followed by the unchanged original text

#### Scenario: Old section kept
- **WHEN** the frontmatter has a line for `OL2`, a label that is no longer in the registry
- **THEN** that line is unchanged

### Requirement: Writing a URL line does not cause an upload

When the tool changes a file to add or update URL lines, it SHALL set the
file's modification time back to its value before the write. A file whose URL
lines are already correct SHALL NOT be written. Thus writing URL lines SHALL
NOT make the file stale for any manifest of the repo, and SHALL NOT change any
manifest.

#### Scenario: No re-upload in the same section
- **WHEN** a full `update` for `OL3` uploads `pages/week-1.md` and adds its URL line, and then a second full `update` for `OL3` runs with no other change
- **THEN** the second run does not upload `pages/week-1.md`

#### Scenario: No re-upload in another section
- **WHEN** `pages/week-1.md` was synced to `OL4` and not changed since, and then an `update` for `OL3` adds the `OL3` line
- **THEN** the next `update` for `OL4` does not upload `pages/week-1.md`

#### Scenario: A real edit is still uploaded
- **WHEN** the user edits `pages/week-1.md` after its last sync to `OL4`, and an `update` for `OL3` then adds the `OL3` line
- **THEN** the next `update` for `OL4` uploads `pages/week-1.md`

### Requirement: Which run writes URL lines

A full `update` SHALL write URL lines for every qualifying file that has a
manifest entry at the end of the run, including files not uploaded in this
run. A targeted `update` (`-t`, `-s`) SHALL write URL lines only for the files
in its target set. `update --noop` and `update --check-as-new-course` SHALL
NOT write URL lines. The lines SHALL be written also when the run had errors,
for each entry that has a Canvas ID.

#### Scenario: Backfill
- **WHEN** a full `update` runs on a repo whose files were all synced before this feature existed and nothing needs upload
- **THEN** every qualifying tracked file gets its URL line and nothing is uploaded

#### Scenario: Targeted run
- **WHEN** `update -s pages/week-1.md` runs
- **THEN** only `pages/week-1.md` can get a URL line

#### Scenario: Noop
- **WHEN** `update --noop` runs
- **THEN** no file under the repo is changed

### Requirement: The label comes from the course registry

The label SHALL be the course-registry key whose directory and effective
config file are the same as those of the run. A registry entry without
`config` SHALL count as `course_settings/canvas.toml`. Group entries SHALL NOT
count. The lookup SHALL be done the same way when the course was given as a
key, as a path, or found by walking up from the current directory. When no key
matches, `update` SHALL write no URL lines and SHALL print one notice that
says why and how to register the course.

#### Scenario: Walk-up finds the key
- **WHEN** the registry has `142 = "~/courses/142"` and `gg update` runs inside `~/courses/142` with no argument
- **THEN** the label is `142`

#### Scenario: Group member
- **WHEN** `gg update 101` runs, and `101 = ["OL3", "OL4"]`
- **THEN** the run for the first member uses the label `OL3` and the run for the second uses `OL4`

#### Scenario: No matching key
- **WHEN** `gg update ~/courses/new-course` runs and no registry entry has that directory
- **THEN** no file gets a URL line and one notice is printed

### Requirement: The feature can be turned off

`course_settings/course_settings.toml` SHALL accept an optional top-level
boolean `record_canvas_urls`. When it is absent or `true`, the feature SHALL be
on. When it is `false`, `update` SHALL NOT write or change URL lines and
SHALL NOT print the no-key notice. A value that is not a boolean SHALL be an
error that stops the run before Canvas is changed. A change to this key SHALL
NOT be sent to Canvas as course metadata.

#### Scenario: Turned off
- **WHEN** `course_settings.toml` has `record_canvas_urls = false`
- **THEN** a full `update` changes no URL line

#### Scenario: Bad value
- **WHEN** `course_settings.toml` has `record_canvas_urls = "yes"`
- **THEN** `update` stops with an error that names the key, before it changes Canvas

### Requirement: Files that cannot be changed safely are skipped

The tool SHALL skip a file, and print a warning that names it, when the file
starts with `---` but its frontmatter cannot be split off (for example no
closing `---` line followed by a newline, or Windows line endings), when the
file is not valid UTF-8, or when the write fails. A skipped file SHALL NOT
stop the run or make it exit non-zero. The tool SHALL NOT write a file whose
modification time changed after the tool read it in this pass.

#### Scenario: Unclosed frontmatter
- **WHEN** `pages/broken.md` starts with `---` and has no closing `---` line
- **THEN** the file is not changed and a warning names it
