# Spec Delta

## MODIFIED Requirements

### Requirement: Conflicts abort the copy unless --overwrite is given

Before writing anything, `cp` SHALL determine, for every file it would write,
whether the destination file is absent, identical, or different. For a
Markdown file, the comparison SHALL ignore Canvas URL comment lines
(`# URL for <label>: <url>`, see the `record-canvas-urls` capability) in both
files; every other file SHALL be compared byte for byte. Identical files
SHALL be skipped. If any file is different and `--overwrite` was not given,
`cp` SHALL list every such file and exit with a non-zero status without
writing any file. With `--overwrite`, different files SHALL be replaced.
Snippet files pulled in as dependencies (not named as a `SRC`) are exempt:
when the destination already has a snippet at the same path, the
destination's version SHALL be kept (even with `--overwrite`) and reported,
and it SHALL NOT count as a conflict. Every file `cp` writes SHALL have a
modification time of the moment it was written, not the source file's
modification time.

#### Scenario: Conflicting asset aborts
- **WHEN** the copy would write `assets/img/diagram.png` and the destination already has a different `assets/img/diagram.png`
- **THEN** the command lists that file as a conflict, exits non-zero, and writes no file at all (including the non-conflicting ones)

#### Scenario: Overwrite
- **WHEN** the same conflict exists and `--overwrite` is given
- **THEN** the destination file is replaced with the source's content

#### Scenario: Identical file
- **WHEN** the destination already has an identical `assets/img/diagram.png`
- **THEN** it is not rewritten and is not reported as a conflict

#### Scenario: Only URL lines differ
- **WHEN** the source `pages/week-1.md` has the line `    # URL for 142: <url-a>`, and the destination `pages/week-1.md` is the same except that it has `    # URL for 143: <url-b>`
- **THEN** the file is treated as identical: it is not rewritten and is not reported as a conflict

#### Scenario: Destination snippet kept
- **WHEN** a copied page includes `snippets/inline/CANVAS_COURSE_ID.md` and the destination already has a different file at that path
- **THEN** the destination's snippet is left unchanged, the output reports it was kept, and the copy proceeds

#### Scenario: Snippet named as SRC
- **WHEN** the user runs `cp snippets/late-policy.md 143` and the destination has a different `snippets/late-policy.md`
- **THEN** it is reported as a conflict and nothing is written unless `--overwrite` is given

#### Scenario: Overwritten file is re-uploaded
- **WHEN** `--overwrite` replaces a destination file whose manifest entry has a `last_synced` later than the source file's modification time
- **THEN** the replaced file's modification time is later than that `last_synced`, so the next `update` uploads it

### Requirement: Course-specific values produce warnings

Copied files SHALL be written byte-identical to the source (frontmatter
included), except that every Canvas URL comment line (`# URL for <label>:
<url>`, see the `record-canvas-urls` capability) SHALL be removed from the
frontmatter of a copied Markdown file. When that leaves a frontmatter block
that held only URL lines, the empty block SHALL be removed too.
`cp` SHALL print a warning for each copied file that:
- has an `assignment_group_id` name not defined in the destination's `course_settings.toml`;
- has a numeric `group_category_id`, `final_grader_id` or `assignment_group_id`;
- uses a course flag (in `published_if` or an `#if`/`#elif` directive) that the destination does not define;
- has a title matching an entry in the source's `due_dates` table, or an item in the source's `relative_due_dates` tables, saying those dates were not copied;
- has the same title and content type as a different existing file in the destination;
- contains an absolute URL to the source course on Canvas (`/courses/<source course id>/`), when the source course id is known from the source repo's `canvas.toml`. Removed URL comment lines SHALL NOT cause this warning.

A `group_category_id` name is not warned about; it is merged into the destination
(see "Group sets/group categories are merged into the destination").

Warnings SHALL NOT stop the copy.

#### Scenario: Unknown assignment group
- **WHEN** a copied assignment has `assignment_group_id: "Labs"` and the destination defines no `Labs` group
- **THEN** the file is copied unchanged and a warning names the file and the group

#### Scenario: Numeric group set/group category ID
- **WHEN** a copied assignment has `group_category_id: 34`
- **THEN** a warning says 34 is a Canvas ID from the source course

#### Scenario: Centralized due date
- **WHEN** the source's `due_dates` has an entry titled `HW 1` and a copied assignment is titled `HW 1`
- **THEN** a warning says the due dates for `HW 1` live in the source's `course_settings.toml` and were not copied

#### Scenario: Title collision
- **WHEN** the destination already has `assignments/old-hw1.md` titled `HW 1` and the copied `assignments/hw1.md` is also titled `HW 1`
- **THEN** a warning names both files

#### Scenario: URL lines removed on copy
- **WHEN** a copied `pages/week-1.md` has the lines `    # URL for OL3: <url3>` and `    # URL for OL4: <url4>` at the top of its frontmatter
- **THEN** the destination file has neither line, every other byte is the same as the source, and no "absolute URL to the source course" warning is printed for those lines

#### Scenario: Frontmatter that held only URL lines
- **WHEN** a copied `pages/notes.md` has a frontmatter block with only a URL line
- **THEN** the destination file has no frontmatter block and starts with the body text
