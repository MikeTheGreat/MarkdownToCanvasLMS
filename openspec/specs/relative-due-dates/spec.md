# relative-due-dates Specification

## Purpose

Defines how a course repo describes due, unlock and lock dates as offsets from
the start of a term, and how those offsets resolve to absolute dates. It
covers the `[relative_due_dates]` section of `course_settings.toml`, the
per-term file, and the arithmetic.

## Requirements

### Requirement: Relative due dates live in one section of course_settings.toml

All relative-due-date settings SHALL be in a single top-level section named
`[relative_due_dates]` of `course_settings/course_settings.toml`. The section
SHALL hold these shared settings, each optional: `days_of_week` (list of
class-day abbreviations `Mon` .. `Sun`), `class_on_noninstructional_days`
(boolean, default `false`), `unlock_relative_default` and
`lock_relative_default` (an offset value as defined below), and
`default_unlock_time` and `default_lock_time` (`"HH:MM"`, see "Default unlock
and lock times"). It MAY also hold
`dont_reschedule_dates_before` (see "A cutoff for rescheduling"), which applies
to every table and which a table SHALL NOT set. It MAY also hold
`last_generated_hash`, written by `generate-due-dates` (see the
`stale-relative-due-dates-warning` capability), which is not a setting, does not
affect any calculation, and which a table SHALL NOT set. It SHALL also hold
named tables under `[relative_due_dates.tables.<name>]`. Each table SHALL have
an `items` array, MAY have an `ignore` array of content titles, and MAY
override any of the shared settings except `dont_reschedule_dates_before`. A
table's own setting wins over the shared one. No other top-level key of
`course_settings.toml` SHALL carry relative-due-date settings.

#### Scenario: Table overrides a shared setting
- **WHEN** the section sets `days_of_week = ["Mon", "Wed"]` and the table `summer8` sets `days_of_week = ["Mon", "Tue", "Wed", "Thu"]`
- **THEN** calculations for `summer8` use Monday through Thursday and calculations for any other table use Monday and Wednesday

#### Scenario: Setting absent everywhere
- **WHEN** neither the table nor the section sets `class_on_noninstructional_days`
- **THEN** it is `false`

#### Scenario: Missing class days
- **WHEN** a table contains an item whose offsets use `CLASS_DAY` (or an anchor of `FIRST_CLASS_OF_QUARTER`) and `days_of_week` is set neither on the table nor on the section
- **THEN** the calculation fails with an error naming the item and the missing setting, and nothing is written

#### Scenario: Table overrides a default time
- **WHEN** the section sets `default_unlock_time = "00:00"` and the table `summer8` sets `default_unlock_time = "08:00"`
- **THEN** unlock dates computed for `summer8` are at 08:00 and those for any other table at 00:00

#### Scenario: Cutoff set on a table
- **WHEN** the table `summer8` sets `dont_reschedule_dates_before = "2026-07-01"`
- **THEN** the command fails with an unknown-key error naming `dont_reschedule_dates_before` and the table, and nothing is written

#### Scenario: Fingerprint in the section
- **WHEN** the section has `last_generated_hash`
- **THEN** `generate-due-dates` accepts it and computes the same dates as without it

#### Scenario: Fingerprint set on a table
- **WHEN** the table `summer8` sets `last_generated_hash`
- **THEN** the command fails with an unknown-key error naming `last_generated_hash` and the table, and nothing is written

### Requirement: Items are keyed by content title

Each entry of a table's `items` array SHALL have a `name` (the title of an
assignment, discussion, quiz or announcement, as `due_dates` entries use, or, for a virtual
item, a name for a date; see "Virtual items"), MAY have a
`type` (`assignment`, `discussion`, `quiz` or `announcement`), used to tell apart two content items with the same title and required for an announcement (see the `scheduled-announcements` capability), SHALL have a `relative_to` table with a
`type` of `START_OF_QUARTER`, `FIRST_CLASS_OF_QUARTER`, `NO_DUE_DATE`,
`ASSIGNMENT` or `ABSOLUTE_DATE`, and MAY have `offsets`, `unlock_offset`,
`lock_offset` and `virtual`.
When `relative_to.type` is `ASSIGNMENT`, `relative_to.assignment_name` SHALL
name another item of the same table, virtual or not; an anchor never refers to
an item of a different table. An item with the same `name` and `type` (or,
without `type`, the same `name`) as another item in the same table is an error,
except that an item with `type = "announcement"` may share its name with an item that is not an announcement.

#### Scenario: Anchored to another item
- **WHEN** item "Topic Approval" has `relative_to = { type = "ASSIGNMENT", assignment_name = "Find Topics" }` and offsets `["+7 CALENDAR_DAY"]`
- **THEN** its due date is seven calendar days after the computed due date of "Find Topics"

#### Scenario: Anchor names a missing item
- **WHEN** `assignment_name` names an item that is not in the same table
- **THEN** the calculation fails for that item with an error naming both items, and nothing is written

#### Scenario: Anchored to an item with no due date
- **WHEN** item "B" is anchored to item "A" and "A" is anchored to `NO_DUE_DATE`
- **THEN** the calculation fails with an error naming "B" and "A", and nothing is written

#### Scenario: Circular anchors
- **WHEN** item A is anchored to B and B is anchored to A
- **THEN** the calculation fails with an error naming the cycle, and nothing is written

### Requirement: Unknown keys and unreadable values are errors

A key that this capability does not define, in the `[relative_due_dates]`
section, a table, an item, an item's `relative_to`, or the term file, SHALL be
reported as an error naming the key and the allowed keys, and nothing SHALL be
written. The same holds for an offset that does not follow the grammar, a
class-day abbreviation that is not `Mon` through `Sun` (case is ignored), and
a table or item of the wrong kind.

#### Scenario: Misspelled key
- **WHEN** an item has `lock_ofset = "+7 CALENDAR_DAY"`
- **THEN** the command fails with an error naming `lock_ofset` and listing the allowed keys

#### Scenario: Unreadable offset
- **WHEN** an item has the offset `"+7 WEEKS"`
- **THEN** the command fails with an error naming the item and the offset

### Requirement: Term file supplies the dates that change every term

A term file SHALL be a TOML file with: `first_day` and `last_day` (dates,
`YYYY-MM-DD`), `time_zone` (an IANA zone name such as `America/Los_Angeles`),
`default_due_time` (`HH:MM`), and `noninstructional_days` (array of tables, each
with `title` and `date`). A term file SHALL NOT name the table to use; the key
`relative_table` is not part of the format and SHALL be reported as an unknown
key like any other. The term file SHALL NOT be read from a fixed location; it is
named by an argument of the command, as a path or a term name (see the
`course-registry` capability). Emitted dates SHALL carry the UTC offset that
the time zone has on that date.

#### Scenario: Offset follows daylight-saving time
- **WHEN** the time zone is `America/Los_Angeles` and two due dates fall on 2026-10-30 and 2026-11-02 with a default due time of 23:59
- **THEN** they are written as `2026-10-30T23:59:00-07:00` and `2026-11-02T23:59:00-08:00`

#### Scenario: Unknown time zone
- **WHEN** `time_zone` is not a valid IANA name
- **THEN** the command fails with an error that names the value and the term file

#### Scenario: Required key missing
- **WHEN** the term file has no `first_day`
- **THEN** the command fails with an error that names the missing key and the term file

#### Scenario: Old relative_table key
- **WHEN** the term file has `relative_table = "quarter11"`
- **THEN** the command fails with an error that names `relative_table` and the term file, lists the allowed keys, says to use `--table`, and changes nothing

### Requirement: Anchors and offsets resolve as in MikesGradingTool

Every anchor and offset SHALL give the same date as MikesGradingTool's
relative-due-date calculation for the same inputs, with two deliberate
differences: the daylight-saving rule in the next requirement, and `-N
CLASS_DAY` (below). The anchors are: `START_OF_QUARTER`
(the term's first day), `FIRST_CLASS_OF_QUARTER` (the first class day on or
after the first day), `NO_DUE_DATE` (no due date), and `ASSIGNMENT` (the
computed due date of the named item). The default due time is applied to the
anchor's date before offsets run. Offsets are applied in list order. They are:
`+N CALENDAR_DAY` and `-N CALENDAR_DAY` (move N calendar days);
`+N CLASS_DAY` and `-N CLASS_DAY` (move to the Nth next or previous day
in `days_of_week`, skipping non-instructional days unless
`class_on_noninstructional_days` is true; the grading tool's backward move
only finds the previous class day when there are one or two class days a
week, so `-N CLASS_DAY` follows the stated meaning instead of copying that); `<Day> NEAREST_CALENDAR_DAY`
(move to the closest date, earlier or later, that falls on that weekday; a date
already on that weekday does not move); and `HH:MM ABS_TIME` (replace the time of day, keep the
date). An item anchored to `NO_DUE_DATE` has no due date. `days_of_week` is read as a
set of weekdays and used in week order, whatever order it is written in.

#### Scenario: Class-day offset
- **WHEN** the first day is Wednesday 2026-09-30, `days_of_week = ["Mon", "Wed"]`, and an item is anchored to `START_OF_QUARTER` with offsets `["+1 CLASS_DAY"]`
- **THEN** its due date is Monday 2026-10-05 at the default due time

#### Scenario: Class-day offset skips a non-instructional day
- **WHEN** 2026-10-21 (a Wednesday) is listed in `noninstructional_days`, `class_on_noninstructional_days` is false, and an item anchored to another item due Monday 2026-10-19 has offsets `["+1 CLASS_DAY"]`
- **THEN** its due date is Monday 2026-10-26

#### Scenario: Previous class day
- **WHEN** `days_of_week = ["Mon", "Wed", "Fri"]`, the first day is Wednesday 2026-09-30, and an item is anchored to `START_OF_QUARTER` with offsets `["-1 CLASS_DAY"]`
- **THEN** its due date is Monday 2026-09-28

#### Scenario: Class days written out of order
- **WHEN** `days_of_week = ["Fri", "Wed", "Mon"]` and an item counts `+1 CLASS_DAY` from Wednesday 2026-09-30
- **THEN** its due date is Friday 2026-10-02

#### Scenario: Nearest weekday
- **WHEN** an item's computed date is Wednesday 2026-10-07 and its next offset is `Fri NEAREST_CALENDAR_DAY`
- **THEN** its due date is Friday 2026-10-09

#### Scenario: Absolute time
- **WHEN** an item has offsets `["+3 CALENDAR_DAY", "17:00 ABS_TIME"]`
- **THEN** the date moves three days and the time of day is 17:00, not the default due time

#### Scenario: First class of the quarter
- **WHEN** the first day is Wednesday 2026-09-30, `days_of_week = ["Mon", "Wed"]`, and an item is anchored to `FIRST_CLASS_OF_QUARTER` with no offsets
- **THEN** its due date is 2026-09-30 at the default due time

### Requirement: Wall-clock time stays fixed across daylight-saving changes

Offsets SHALL be applied to local calendar dates in the term's time zone, and
the UTC offset SHALL be attached to the final local date and time. A due time
of 23:59 SHALL therefore stay 23:59 local time on both sides of a
daylight-saving change. (MikesGradingTool moves the local time by an hour when an
item's own offsets cross a change: an hour early counting forward, an hour late
counting backward, which can move a 23:59 due time to 00:59 on the next day.)

#### Scenario: Due time survives a DST change
- **WHEN** the time zone is `America/Los_Angeles`, the first day is 2026-09-30, the default due time is 23:59, and an item has offsets `["+60 CALENDAR_DAY"]`
- **THEN** its due date is `2026-11-29T23:59:00-08:00`

### Requirement: Lock and unlock offsets are measured from the item's due date

An item's `unlock_offset` and `lock_offset` SHALL each be a string or a list of
strings. Each string is either `NONE` or an offset in the grammar above
(including `HH:MM ABS_TIME`); the offsets of a list are applied in order,
starting from the item's own computed due date. `NONE` SHALL be the only
element when it is used. The result is the item's `unlock_at` or `lock_at`.
When an item has no `unlock_offset` (or `lock_offset`), the table's setting
`unlock_relative_default` (or `lock_relative_default`) applies, then the
shared one. When none is set, the field is `KEEP`. When an item has no due
date and the rule for lock or unlock is an offset (not `NONE`), the field is
`KEEP` and a warning naming the item is printed; a `NONE` rule needs no due
date.

#### Scenario: Lock a week after the due date
- **WHEN** `lock_relative_default = "+7 CALENDAR_DAY"` and an item due `2026-10-05T23:59:00-07:00` has no `lock_offset`
- **THEN** its lock date is `2026-10-12T23:59:00-07:00`

#### Scenario: Unlock at the start of the quarter
- **WHEN** an item's `unlock_offset` is `NONE`
- **THEN** its `unlock_at` is `NONE`

#### Scenario: List with an absolute time
- **WHEN** an item due 2026-10-05 has `lock_offset = ["+7 CALENDAR_DAY", "08:00 ABS_TIME"]`
- **THEN** its lock date is 2026-10-12 at 08:00 local time

#### Scenario: Item's rule wins over the default
- **WHEN** `lock_relative_default = "+7 CALENDAR_DAY"` and an item sets `lock_offset = "+2 CALENDAR_DAY"`
- **THEN** the item locks two days after its due date

#### Scenario: No rule anywhere
- **WHEN** neither the item nor the table nor the section sets a lock rule
- **THEN** the item's `lock_at` is `KEEP`

#### Scenario: Lock rule but no due date
- **WHEN** an item is anchored to `NO_DUE_DATE` and a lock rule applies to it
- **THEN** its `due_at` is `NONE`, its `lock_at` is `KEEP`, and a warning names the item

### Requirement: Selecting a table

The table used SHALL be the one named by `--table`, else the table named
`default`. When `--table` is not given and the section has no table named
`default`, the command SHALL fail with an error that lists the table names and
says to use `--table`, even when the section has exactly one other table. A name
that matches no table SHALL fail with an error that lists the table names.

#### Scenario: No selection
- **WHEN** the section has tables `default` and `summer8` and `--table` is not given
- **THEN** `default` is used

#### Scenario: One table, no selection
- **WHEN** the section has only `[relative_due_dates.tables.default]` and no table is named
- **THEN** that table is used

#### Scenario: Several tables, no selection
- **WHEN** the section has tables `quarter11` and `summer8` and `--table` is not given
- **THEN** the command fails with an error listing `quarter11` and `summer8`, telling the user to use `--table`, and changes nothing

#### Scenario: One table not named default
- **WHEN** the section has only `quarter11` and `--table` is not given
- **THEN** the command fails with an error listing `quarter11` and telling the user to use `--table`

#### Scenario: Command line wins
- **WHEN** the section has tables `default` and `summer8` and the user passes `--table summer8`
- **THEN** `summer8` is used

### Requirement: Relative due dates do not affect Canvas course settings

`relative_due_dates` SHALL NOT be sent to Canvas, and a change to it SHALL NOT
cause `update` to send course settings to Canvas. The section SHALL NOT change
what `update` does with `due_dates`.

#### Scenario: Update after editing the relative table
- **WHEN** only `[relative_due_dates]` changed in `course_settings.toml` since the last `update`
- **THEN** `update` makes no course-settings API call

### Requirement: Default unlock and lock times

`default_unlock_time` and `default_lock_time` SHALL each be a time `"HH:MM"`
(24-hour). An unreadable value SHALL be an error naming the key and the value,
and nothing SHALL be written. When `default_unlock_time` (or
`default_lock_time`) applies to an item's table, the item's computed
`unlock_at` (or `lock_at`) SHALL be the date that the rule's offsets give, at
that time of day, unless the item's due time is explicit or the rule sets a
time. The item's due time is explicit when the item's own `offsets` contain an
`HH:MM ABS_TIME` offset; the rule sets a time when the unlock or lock rule that
applies (the item's own or a default rule) contains one. In either of those
cases, and when the setting is absent, the result SHALL be as it is without
these settings: the rule's offsets applied to the due date, keeping its time
unless the rule's `ABS_TIME` replaces it. A `NONE` or `KEEP` result, and an
item with no due date, SHALL NOT be affected.

#### Scenario: Unlock at the start of the day
- **WHEN** `default_unlock_time = "00:00"` and an item due `2026-10-05T23:59:00-07:00` has the unlock rule `"-7 CALENDAR_DAY"`
- **THEN** its `unlock_at` is `2026-09-28T00:00:00-07:00`

#### Scenario: Lock at the end of the day
- **WHEN** `default_lock_time = "23:59"`, the default due time is 17:00, and an item with no `ABS_TIME` offset is due 2026-10-05 at 17:00 with the lock rule `"+7 CALENDAR_DAY"`
- **THEN** its `lock_at` is `2026-10-12T23:59:00-07:00`

#### Scenario: Explicit due time is kept
- **WHEN** `default_lock_time = "23:59"` and an item has offsets `["+1 CLASS_DAY", "17:00 ABS_TIME"]`, a due date of 2026-10-05 at 17:00, and the lock rule `"+7 CALENDAR_DAY"`
- **THEN** its `lock_at` is `2026-10-12T17:00:00-07:00`

#### Scenario: The rule's own time wins
- **WHEN** `default_lock_time = "23:59"` and an item's `lock_offset` is `["+7 CALENDAR_DAY", "08:00 ABS_TIME"]`
- **THEN** its lock time is 08:00

#### Scenario: Settings absent
- **WHEN** neither the table nor the section sets `default_unlock_time` or `default_lock_time`
- **THEN** every computed date is the same as without this requirement

#### Scenario: NONE and KEEP are unaffected
- **WHEN** `default_unlock_time = "00:00"` and an item's unlock rule is `NONE`, or no unlock rule applies
- **THEN** its `unlock_at` is `NONE`, or `KEEP`

#### Scenario: Unreadable time
- **WHEN** `default_lock_time = "25:00"`
- **THEN** the command fails with an error naming `default_lock_time` and the value, and nothing is written

### Requirement: A cutoff for rescheduling

`dont_reschedule_dates_before` in `[relative_due_dates]` SHALL be a string in
one of these forms:

- `""` (empty): there is no cutoff.
- `"YYYY-MM-DD"`: the cutoff is 23:59:59 on that date.
- `"YYYY-MM-DD HH:MM"` (24-hour time, one space between date and time): the
  cutoff is that time on that date.

An absent key SHALL mean the same as `""`. The date and time SHALL be read in
the term file's `time_zone`. Any other value, including a value with a UTC
offset, a `T` separator, seconds, a TOML date or datetime literal, or a
non-string, SHALL be an error that names the key, the value and the two
accepted forms, and nothing SHALL be written.

When a cutoff is set, it SHALL lie within the term: no earlier than 00:00 on
the term file's `first_day` and no later than 23:59:59 on its `last_day`, both
inclusive. A cutoff outside that range SHALL be an error naming the cutoff, the
term file and its first and last day. The error SHALL stop the command before
any date is computed or written.

#### Scenario: Date only means end of day
- **WHEN** the term's time zone is `America/Los_Angeles` and `dont_reschedule_dates_before = "2026-10-01"`
- **THEN** the cutoff is 2026-10-01 23:59:59 Pacific Daylight Time

#### Scenario: Date and time
- **WHEN** `dont_reschedule_dates_before = "2026-10-01 08:30"`
- **THEN** the cutoff is 2026-10-01 08:30:00 in the term's time zone

#### Scenario: Empty value
- **WHEN** `dont_reschedule_dates_before = ""`
- **THEN** there is no cutoff and every date is generated as if the key were absent

#### Scenario: Unreadable value
- **WHEN** `dont_reschedule_dates_before = "2026-10-01T00:00-07:00"`
- **THEN** the command fails with an error naming the key, the value and the two accepted forms, and nothing is written

#### Scenario: Cutoff from an earlier term
- **WHEN** `dont_reschedule_dates_before = "2026-12-18"` and the term file has `first_day = 2027-01-05` and `last_day = 2027-03-20`
- **THEN** the command fails before computing any date, the error names the cutoff, the term file, 2027-01-05 and 2027-03-20, and `course_settings.toml` is not modified

#### Scenario: Cutoff on the last day of the term
- **WHEN** `dont_reschedule_dates_before = "2026-12-18"` and the term's `last_day` is 2026-12-18
- **THEN** the cutoff is accepted

### Requirement: Virtual items

An item with `virtual = true` SHALL be a virtual item: a name for a date that
other items of the same table can count from. `virtual` SHALL be a boolean;
`false` or an absent key means an ordinary item, and any other value SHALL be
an error naming the item. A virtual item's date SHALL be computed from its
`relative_to` and `offsets` exactly as an ordinary item's due date is, and an
item anchored to it with `relative_to = { type = "ASSIGNMENT", assignment_name
= "<virtual name>" }` SHALL count from that date as it would from an ordinary
item's due date.

A virtual item SHALL NOT have `type`, `unlock_offset` or `lock_offset`, and its
`relative_to.type` SHALL NOT be `NO_DUE_DATE`; each of these SHALL be an error
naming the item and the key or anchor, and nothing SHALL be written.

A virtual item's date SHALL be checked against the term in the same way as an
ordinary item's due date: a date before the term file's `first_day` or after
its `last_day` SHALL be reported in the same out-of-term error, and nothing
SHALL be written.

A virtual item SHALL NOT have the same `name` as another item of the same
table, virtual or not; this is the duplicate-name error above.

#### Scenario: Week anchor
- **WHEN** the table has a virtual item `Start_of_week_3` with `relative_to = { type = "START_OF_QUARTER" }` and offsets `["+14 CALENDAR_DAY"]`, and an item "Lab 3" with `relative_to = { type = "ASSIGNMENT", assignment_name = "Start_of_week_3" }` and offsets `["-1 CALENDAR_DAY", "+2 CLASS_DAY"]`
- **THEN** "Lab 3" is due on the second class day on or after the date 14 calendar days after the term's `first_day`, at `default_due_time`

#### Scenario: Virtual anchored to virtual
- **WHEN** virtual item `Start_of_week_4` is anchored to virtual item `Start_of_week_3` with offsets `["+7 CALENDAR_DAY"]`
- **THEN** its date is seven calendar days after `Start_of_week_3`'s date, and items anchored to `Start_of_week_4` count from that date

#### Scenario: Virtual item with a lock rule
- **WHEN** a virtual item has `lock_offset = "+7 CALENDAR_DAY"`
- **THEN** the command fails with an error naming the item and `lock_offset`, and nothing is written

#### Scenario: Virtual item with a type
- **WHEN** a virtual item has `type = "assignment"`
- **THEN** the command fails with an error naming the item and `type`, and nothing is written

#### Scenario: Virtual item with no date
- **WHEN** a virtual item has `relative_to = { type = "NO_DUE_DATE" }`
- **THEN** the command fails with an error naming the item and `NO_DUE_DATE`, and nothing is written

#### Scenario: Not a boolean
- **WHEN** an item has `virtual = "yes"`
- **THEN** the command fails with an error naming the item and `virtual`, and nothing is written

#### Scenario: Virtual date outside the term
- **WHEN** a virtual item `Start_of_week_12` computes to a date after the term's `last_day`
- **THEN** the out-of-term error lists `Start_of_week_12` with its date, and nothing is written

#### Scenario: Same name as an ordinary item
- **WHEN** a table has an ordinary item "Week 3" and a virtual item "Week 3"
- **THEN** the command fails with the duplicate-name error, and nothing is written

### Requirement: Lock dates clamped to the term's last day

`clamp_lock_at_to_last_day_of_term` SHALL be an optional boolean setting of
`[relative_due_dates]`. A table (`[relative_due_dates.tables.NAME]`) MAY set it
too, and the table's value SHALL override the section's, as for the other
shared settings. When neither sets it, it SHALL be false. A value that is not
`true` or `false` SHALL be an error naming the key, and nothing SHALL be
written.

The end of the term is the term file's `last_day` at 23:59 in the term file's
time zone. When the setting is true for the selected table, each ordinary
(not virtual) item's `lock_at` SHALL be decided as follows, after the lock
rule, `default_lock_time` and any `ABS_TIME` have been applied:

- a computed lock date later than the end of the term SHALL become the end of
  the term;
- a computed lock date at or before the end of the term SHALL be unchanged;
- a `NONE` lock rule SHALL give the end of the term instead of `NONE`, whether
  or not the item has a due date;
- `KEEP` (no lock rule applies, or an offset rule on an item with no due date)
  SHALL be unchanged, so the field in `due_dates` is left as it is.

`unlock_at` and `due_at` SHALL NOT be affected. When the setting is false or
absent, every lock date SHALL be the same as without this requirement.

#### Scenario: Lock date past the term
- **WHEN** the setting is true, `last_day = 2026-12-18`, the time zone is `America/Los_Angeles`, and an item due `2026-12-15T23:59:00-08:00` has the lock rule `"+7 CALENDAR_DAY"`
- **THEN** its `lock_at` is `2026-12-18T23:59:00-08:00`

#### Scenario: Lock date inside the term
- **WHEN** the setting is true, `last_day = 2026-12-18`, and an item's computed lock date is `2026-12-10T23:59:00-08:00`
- **THEN** its `lock_at` is `2026-12-10T23:59:00-08:00`

#### Scenario: NONE becomes the last day
- **WHEN** the setting is true, `last_day = 2026-12-18`, and an item's lock rule is `NONE`
- **THEN** its `lock_at` is `2026-12-18T23:59:00-08:00`

#### Scenario: NONE on an item with no due date
- **WHEN** the setting is true and an item anchored to `NO_DUE_DATE` has the lock rule `NONE`
- **THEN** its `due_at` is `NONE` and its `lock_at` is the end of the term

#### Scenario: KEEP is untouched
- **WHEN** the setting is true and no lock rule applies to an item
- **THEN** its `lock_at` is `KEEP`

#### Scenario: Table overrides the section
- **WHEN** `[relative_due_dates]` sets the key to true, the table `[relative_due_dates.tables.evening]` sets it to false, and `--table evening` is used
- **THEN** no lock date is clamped

#### Scenario: Setting absent
- **WHEN** neither the section nor the table sets the key
- **THEN** an item whose lock rule gives a date after `last_day` keeps that date, and a `NONE` rule gives `NONE`

#### Scenario: Unreadable value
- **WHEN** `clamp_lock_at_to_last_day_of_term = "yes"`
- **THEN** the command fails with an error naming `clamp_lock_at_to_last_day_of_term`, and nothing is written

### Requirement: Reply-to-topic offsets for checkpointed discussions

An item of a `[relative_due_dates]` table MAY have `reply_to_topic_offsets`, a list of offset strings in the grammar used by `offsets` (an empty list is an error). An item with this key is a checkpointed-discussion item: its ordinary anchor and `offsets` SHALL compute its overall due date, which is the due date of its reply-to-others checkpoint, and `reply_to_topic_offsets` SHALL be applied, in order, to that date to give the due date of its reply-to-topic checkpoint. The arithmetic, time zone and daylight-saving rules SHALL be those of `offsets`, and an `HH:MM ABS_TIME` in `reply_to_topic_offsets` SHALL set that checkpoint's time of day. The item's `unlock_offset` and `lock_offset` SHALL apply to the overall due date. A virtual item, or an item whose `type` is given and is not `discussion`, SHALL NOT have the key; either is an error naming the item. A reply-to-topic date later than the overall due date SHALL be an error naming the item, and nothing SHALL be written. Like other computed due dates, the reply-to-topic date SHALL be checked against the term's range.

#### Scenario: Reply-to-topic date two days earlier
- **WHEN** an item's offsets give an overall due date of Tuesday 2026-11-03 23:59 and it has `reply_to_topic_offsets = ["-2 CALENDAR_DAY"]`
- **THEN** its reply-to-others date is 2026-11-03 23:59 and its reply-to-topic date is Sunday 2026-11-01 23:59

#### Scenario: Explicit time for the earlier checkpoint
- **WHEN** an item has `reply_to_topic_offsets = ["-1 CALENDAR_DAY", "17:00 ABS_TIME"]` and an overall due date of 2026-11-03 23:59
- **THEN** its reply-to-topic date is 2026-11-02 17:00

#### Scenario: Earlier checkpoint after the overall date
- **WHEN** an item has `reply_to_topic_offsets = ["+1 CALENDAR_DAY"]`
- **THEN** the command fails with an error naming the item, and nothing is written

#### Scenario: Virtual item with the key
- **WHEN** a virtual item has `reply_to_topic_offsets`
- **THEN** the command fails with an error naming the item, and nothing is written

### Requirement: Anchoring to a checkpointed discussion

An `ASSIGNMENT` anchor that names a checkpointed-discussion item SHALL count from that item's overall (reply-to-others) due date.

#### Scenario: Anchor on a checkpointed discussion
- **WHEN** item B has `relative_to = {type = "ASSIGNMENT", assignment_name = "Unit 02 Forum"}` and "Unit 02 Forum" has a reply-to-others date of 2026-11-03 and a reply-to-topic date of 2026-11-01
- **THEN** B's offsets count from 2026-11-03
