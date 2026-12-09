# Proposal

## Why

An instructor wants to prepare reminders such as "the midterm is in 7 days" before the term starts. Today the posting date is a hand-written `delayed_post_at` in each announcement's frontmatter, so it must be edited every term.

## What Changes

- A `[relative_due_dates]` item can have `type = "announcement"`. Its `relative_to` and `offsets` give the posting date.
- Such an item can have `lock_offset`, counted from the posting date. Table lock defaults do not apply to it.
- New optional setting `default_post_time` (section or table): the time of day for posting dates that no `ABS_TIME` sets.
- `generate-due-dates` writes a `due_dates` entry `{ name, type = "announcement", delayed_post_at, lock_at }`.
- `update` sends those dates to Canvas, on upload and in the dates-only pass.
- `update` does not first-post an announcement whose scheduled time has passed (warning), or one that has a relative-table item but no `due_dates` entry (error).
- **BREAKING** (file format): repo format version 16 -> 17 with a migration, because an older tool rejects or misreads the new type and keys.

## Existing mechanisms

| Mechanism | What it covers | Relation to this change |
| --- | --- | --- |
| Frontmatter `delayed_post_at`, `lock_at` | Scheduling with fixed dates | Stays. A `due_dates` value overrides it. |
| Virtual items | Compute a date relative to the term | Can be an anchor. Cannot reach `delayed_post_at`. |
| Date placeholders | Quote a date in body text | Already work in announcements with `item=`. Unchanged. |
| `published: false` | Hold an announcement back | Unchanged. It still wins over a scheduled date. |

## Capabilities

### New Capabilities
- `scheduled-announcements`: relative posting dates for announcements, the `due_dates` entry, and how `update` applies it safely.

### Modified Capabilities
- `relative-due-dates`: items can have `type = "announcement"`.
- `generate-due-dates-command`: the entry written and the title warnings differ for announcement items.

## Impact

- Code: `relative_dates.py`, `generate_due_dates.py`, `sync.py`, `canvas_api.py`, `dryrun.py`, `repo_format.py`, `date_placeholders.py`, `cp.py`, `imscc_import.py`.
- Core subcommands:
  - `update`: sends and guards the dates.
  - `import`: new help comments and format version. It still writes imported `delayed_post_at` as a commented frontmatter line.
  - `publish`: no behaviour change, because it does not stage announcements. It must tolerate the new entries.
  - `mv`: no change expected, because entries match by title and not by path.
- TODO.md: no item is implemented. The "Announcements: possible follow-ups" section needs a check.
- BUGS.md: the offset-less imported date bug also affects imported `delayed_post_at`. This change does not fix it.
