## MODIFIED Requirements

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
