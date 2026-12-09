# scheduled-announcements Specification

## Purpose

Lets a relative-due-dates table give an announcement a posting date, so that
reminders can be prepared before the term starts, and defines how `update`
sends the dates without posting an announcement early or late by accident.

## Requirements

### Requirement: Announcement items in a relative table
A `[relative_due_dates]` item with `type = "announcement"` SHALL compute a posting date from its `relative_to` and `offsets`. It MAY have `lock_offset`. It SHALL NOT have `unlock_offset`, `reply_to_topic_offsets` or `virtual = true`, and `relative_to.type` SHALL NOT be `NO_DUE_DATE`; each is an error naming the item, and nothing is written. Only an item or `due_dates` entry that states `type = "announcement"` SHALL match an announcement. An item or entry with no `type` SHALL NOT match one.

#### Scenario: Reminder before an exam
- **WHEN** an announcement item is relative to the item "Midterm" with offsets `["-7 CALENDAR_DAY"]` and "Midterm" is due 2026-11-10
- **THEN** its posting date is 2026-11-03

#### Scenario: Unlock rule on an announcement
- **WHEN** an announcement item has `unlock_offset`
- **THEN** the command fails with an error naming the item and the key, and writes nothing

#### Scenario: Same title as a quiz
- **WHEN** a table has an item "Midterm" with no `type` and an item "Midterm" with `type = "announcement"`
- **THEN** both are accepted, and an anchor naming "Midterm" counts from the item that is not an announcement

### Requirement: Posting time of day
`default_post_time` (`"HH:MM"`) SHALL be an optional setting of the section and of a table; the table's value wins. The posting time SHALL be: the item's own `ABS_TIME` when it has one, else `default_post_time`, else the term file's `default_due_time`. It SHALL NOT affect other items.

#### Scenario: Setting applies
- **WHEN** `default_post_time = "08:00"` and an announcement item has no `ABS_TIME`
- **THEN** it posts at 08:00

#### Scenario: Item time wins
- **WHEN** `default_post_time = "08:00"` and the item's offsets include `"17:00 ABS_TIME"`
- **THEN** it posts at 17:00

### Requirement: Announcement lock date
An announcement item's `lock_at` SHALL come only from its own `lock_offset`, counted from the posting date, with the existing `default_lock_time` and `ABS_TIME` rules. `lock_relative_default` and `clamp_lock_at_to_last_day_of_term` SHALL NOT apply. Without `lock_offset` the value is `KEEP`. A lock date earlier than the posting date SHALL be an error naming the item.

#### Scenario: Table default ignored
- **WHEN** `lock_relative_default = "+7 CALENDAR_DAY"` and an announcement item has no `lock_offset`
- **THEN** its `lock_at` is `KEEP`

### Requirement: Term range of posting dates
A posting date after the term's `last_day` SHALL be reported in the out-of-term error. A posting date before `first_day` SHALL be accepted.

#### Scenario: Welcome message
- **WHEN** an announcement posts 3 days before `first_day`
- **THEN** the date is written

### Requirement: The due_dates entry for an announcement
`generate-due-dates` SHALL write `{ name, type = "announcement", delayed_post_at, lock_at }`, without `unlock_at` or `due_at`. The cutoff `dont_reschedule_dates_before` and the date-order check SHALL apply to these two fields. In a `due_dates` entry, `delayed_post_at` MUST be a date with a UTC offset; `lock_at` accepts the usual values.

#### Scenario: New entry
- **WHEN** an announcement item has no entry
- **THEN** the plan lists a new entry with `delayed_post_at` and `lock_at`

#### Scenario: Sentinel as posting date
- **WHEN** an announcement entry has `delayed_post_at = "NONE"`
- **THEN** `update` reports an error naming the entry and does not upload the announcement

### Requirement: update sends scheduled dates
For an announcement with `published: true` and a matching entry, `update` SHALL send the entry's `delayed_post_at` and `lock_at`, which override frontmatter values. `published: false` SHALL still mean not sent. A changed entry for an unchanged file SHALL be applied by the dates-only pass. `update` SHALL NOT send `delayed_post_at` to an announcement that Canvas already shows as posted, and SHALL print a notice when the entry's date changed. `--noop` SHALL report the same decisions and change nothing.

#### Scenario: Scheduled upload
- **WHEN** the entry's posting date is in the future and the announcement is not on Canvas
- **THEN** it is created with that `delayed_post_at`

#### Scenario: Already posted
- **WHEN** the announcement is posted on Canvas and its entry now has a later date
- **THEN** the posting date on Canvas is not changed and a notice names the file

#### Scenario: Canvas rejects the dates
- **WHEN** Canvas rejects the create call
- **THEN** the announcement is not created without its posting date

### Requirement: A passed posting time is not first-posted
When an announcement is not yet on Canvas and its entry's `delayed_post_at` is at or before the current time, `update` SHALL NOT create it and SHALL print a warning with the file and the date. This SHALL NOT apply to a `delayed_post_at` written only in frontmatter.

#### Scenario: First upload in week 6
- **WHEN** the week 2 reminder is not on Canvas and its date has passed
- **THEN** it is not created and a warning is printed

### Requirement: A missing entry blocks first posting
When a `published: true` announcement is not yet on Canvas, some relative table has an announcement item with its title, and `due_dates` (after `only_if` filtering) has no announcement entry for it, `update` SHALL NOT create it and SHALL report an error that says to run `generate-due-dates`. An announcement with no relative item SHALL behave as before.

#### Scenario: generate-due-dates not run
- **WHEN** the item exists but no entry was written
- **THEN** the announcement is not posted and the run reports an error

### Requirement: Other commands treat announcement entries correctly
Coverage warnings SHALL report an announcement entry that matches no announcement, and SHALL NOT report an announcement that has no entry. Date placeholders SHALL ignore announcement entries. `list-titles` SHALL list announcements that have an entry. `cp` SHALL warn that a copied announcement's dates were not copied.

#### Scenario: Placeholder naming a shared title
- **WHEN** a quiz and an announcement are both titled "Midterm" and a placeholder has `item=Midterm`
- **THEN** it resolves to the quiz entry

### Requirement: Repo format version 17
The tool's format version SHALL be 17. `upgrade` SHALL add a commented-out `default_post_time` line with a short explanation to `[relative_due_dates]`, when the section exists and does not mention the key, and SHALL stamp the manifests. `import` SHALL write the same line and mention announcement items in its help comments.

#### Scenario: Upgrade
- **WHEN** `upgrade` runs on a format 16 repo
- **THEN** the repo and manifests are at 17 and no existing value changed
