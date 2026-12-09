"""Canvas upload logic via the canvasapi library."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from canvasapi import Canvas
from canvasapi.exceptions import BadRequest, CanvasException, Forbidden, ResourceDoesNotExist
from canvasapi.rubric import RubricAssociation
from canvasapi.util import combine_kwargs

from .config import Config


def get_course(config: Config):
    canvas = Canvas(config.base_url, config.api_token)
    return canvas.get_course(config.course_id)


# ---------------------------------------------------------------------------
# Course-level settings
# ---------------------------------------------------------------------------

_COURSE_METADATA_KEYS = {
    "title": "name",
    "course_code": "course_code",
    "start_at": "start_at",
    "conclude_at": "conclude_at",
    "default_view": "default_view",
    "license": "license",
    "is_public": "is_public",
    "is_public_to_auth_users": "is_public_to_auth_users",
    "public_syllabus": "public_syllabus",
    "public_syllabus_to_auth": "public_syllabus_to_auth",
    "grading_standard_enabled": "grading_standard_enabled",
    "hide_final_grade": "hide_final_grade",
    "hide_distribution_graphs": "hide_distribution_graphs",
    "allow_student_wiki_edits": "allow_student_wiki_edits",
    "allow_student_discussion_topics": "allow_student_discussion_topics",
    "allow_student_discussion_editing": "allow_student_discussion_editing",
    "allow_student_forum_attachments": "allow_student_forum_attachments",
    "lock_all_announcements": "lock_all_announcements",
    "restrict_student_future_view": "restrict_student_future_view",
    "restrict_student_past_view": "restrict_student_past_view",
    "restrict_enrollments_to_course_dates": "restrict_enrollments_to_course_dates",
    "syllabus_course_summary": "syllabus_course_summary",
    "show_announcements_on_home_page": "show_announcements_on_home_page",
    "home_page_announcement_limit": "home_page_announcement_limit",
    "usage_rights_required": "usage_rights_required",
    "open_enrollment": "open_enrollment",
    "self_enrollment": "self_enrollment",
    "enable_course_paces": "enable_course_paces",
}

_COURSE_METADATA_SKIP = {
    # grading_standard_id in the .toml is the *source* course's id, which is
    # meaningless (or worse, silently wrong) in the target course. The real id
    # reaches course.update() via update_course_metadata's grading_standard_id
    # parameter, resolved by sync_grading_standards against the live course.
    # Older repos still carry the imported value; skipping it here stops them
    # from flip-flopping the course's standard on metadata-only runs.
    "grading_standard_id",
    "storage_quota", "root_account_uuid", "image_identifier_ref",
    "last_modified", "copyright_restrictions", "copyright_description",
    "conditional_release", "content_library", "homeroom_course",
    "horizon_course", "career_learning_library_only",
    # nested sections handled separately:
    "default_post_policy", "late_policy", "grading_standards", "assignment_groups",
    # handled by upload_course_image:
    "dashboard_image",
}


def update_course_metadata(
    course, settings: dict[str, Any], grading_standard_id: int | None = None
) -> list[str]:
    """Apply flat course settings to Canvas via course.update().

    Returns the API field names Canvas refused on permission grounds (empty on a
    clean run). Canvas gates individual course fields on account-level role
    permissions -- a teacher who may not change, say, course visibility or term
    dates gets a blanket 403 for the whole PUT, with no indication of which field
    caused it. So on a 403 we re-send the fields one at a time: everything the
    account may set still gets applied, and the caller can name the rest.
    """
    params: dict[str, Any] = {}
    for toml_key, api_key in _COURSE_METADATA_KEYS.items():
        if toml_key in settings and toml_key not in _COURSE_METADATA_SKIP:
            params[api_key] = settings[toml_key]
    # Canvas only applies (and displays) assignment-group weights when the
    # course-level flag is on. The IMSCC export name is group_weighting_scheme
    # ("percent" = weighted); if it's absent, the presence of any group_weight
    # implies the user wants weighting.
    if "group_weighting_scheme" in settings:
        params["apply_assignment_group_weights"] = (
            settings["group_weighting_scheme"] == "percent"
        )
    elif any(
        "group_weight" in g for g in settings.get("assignment_groups", [])
    ):
        params["apply_assignment_group_weights"] = True
    if grading_standard_id is not None:
        params["grading_standard_id"] = grading_standard_id
    if not params:
        return []
    try:
        course.update(course=params)
    except Forbidden:
        refused: list[str] = []
        applied = 0
        for key, value in params.items():
            try:
                course.update(course={key: value})
                applied += 1
            except Forbidden:
                refused.append(key)
        if applied == 0:
            # Not a per-field gate: the account cannot edit this course at all.
            raise
        return refused
    return []


def _grading_scheme_entries(data_raw: list[Any]) -> list[dict[str, Any]]:
    """Convert TOML grading-standard rows into Canvas ``grading_scheme_entry`` dicts.

    Canvas is asymmetric here: reading a grading standard (and the ``data`` blob in an
    IMSCC export, which is what ``import`` writes into course_settings.toml) gives
    fractions in 0..1, but the *create* endpoint documents ``value`` as the lower bound
    on a 0..100 scale ("e.g. 93") and divides by 100 on the way in. Uploading 0.95
    verbatim therefore means "0.95%", so every student lands in the top band.

    So the .toml keeps fractions and we scale here. Values are only scaled when they
    all look like fractions (max <= 1.0); a hand-written file already using 0..100 is
    passed through unchanged.
    """
    rows = [row for row in data_raw if len(row) == 2]
    values = [row[1] for row in rows]
    scale = 100.0 if values and max(values) <= 1.0 else 1.0
    return [{"name": row[0], "value": row[1] * scale} for row in rows]


def _as_fractions(rows: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Normalize (name, value) rows to 0..1 fractions.

    The .toml may hold either scale (import writes fractions; a hand-written
    file may use 0..100), and Canvas reports both as ``value`` (fraction) and
    ``calculated_value`` (percent). Comparing requires one scale.
    """
    values = [v for _, v in rows]
    scale = 100.0 if values and max(values) > 1.0 else 1.0
    return [(name, round(value / scale, 6)) for name, value in rows]


def _toml_scheme(std: dict[str, Any]) -> list[tuple[str, float]]:
    rows = [(r[0], float(r[1])) for r in std.get("data", []) if len(r) == 2]
    return _as_fractions(rows)


def _canvas_scheme(gs: dict[str, Any]) -> list[tuple[str, float]]:
    rows = [
        (e.get("name", ""), float(e.get("value", 0)))
        for e in gs.get("grading_scheme", [])
    ]
    return _as_fractions(rows)


def _describe_standard(gs: dict[str, Any]) -> str:
    """Human-readable provenance, e.g. "account-level standard 569017 (account 102875)"."""
    ctx = gs.get("context_type", "?")
    kind = "account-level" if ctx == "Account" else "course-level"
    return f"{kind} standard {gs.get('id')} ({ctx.lower()} {gs.get('context_id')})"


def _scheme_differences(std: dict[str, Any], gs: dict[str, Any]) -> list[str]:
    """Every way the .toml standard differs from the live Canvas one.

    Empty list means they agree. Only fields the .toml actually specifies are
    compared, so an unset points_based/scaling_factor is not a difference.
    """
    diffs: list[str] = []
    want = _toml_scheme(std)
    have = _canvas_scheme(gs)
    if len(want) != len(have):
        diffs.append(
            f"row count: course_settings.toml has {len(want)}, Canvas has {len(have)}"
        )
    for i, (w, h) in enumerate(zip(want, have), start=1):
        w_name, w_val = w
        h_name, h_val = h
        if w_name != h_name:
            diffs.append(f"row {i} name: .toml {w_name!r} vs Canvas {h_name!r}")
        if abs(w_val - h_val) > 1e-6:
            diffs.append(
                f"row {i} {w_name!r} value: .toml {w_val * 100:g}% "
                f"vs Canvas {h_val * 100:g}%"
            )
    # Rows past the shorter list are unmatched entirely.
    for i, (name, val) in enumerate(want[len(have):], start=len(have) + 1):
        diffs.append(f"row {i} {name!r} ({val * 100:g}%) is in .toml but not on Canvas")
    for i, (name, val) in enumerate(have[len(want):], start=len(want) + 1):
        diffs.append(f"row {i} {name!r} ({val * 100:g}%) is on Canvas but not in .toml")
    for key in ("points_based", "scaling_factor"):
        if std.get(key) is not None and gs.get(key) is not None and std[key] != gs[key]:
            diffs.append(f"{key}: .toml {std[key]!r} vs Canvas {gs[key]!r}")
    return diffs


def _account_chain_ids(course) -> list[int]:
    """Account ids from the course's own account up to the root, nearest first."""
    ids: list[int] = []
    acct_id = getattr(course, "account_id", None)
    seen: set[int] = set()
    while acct_id and acct_id not in seen:
        seen.add(acct_id)
        ids.append(acct_id)
        try:
            resp = course._requester.request("GET", f"accounts/{acct_id}")
            acct_id = resp.json().get("parent_account_id")
        except Exception:
            break
    return ids


def _visible_grading_standards(course) -> list[dict[str, Any]]:
    """Standards usable by this course: course-owned first, then up the account chain.

    Canvas's ``GET /courses/:id/grading_standards`` returns ONLY course-owned
    standards — an account-level scheme the course actually uses is absent, and
    fetching it by id through the course context 404s (verified against Canvas
    2026-09). Without the account walk the tool never sees the institution's
    schemes and clones one into every course instead of reusing it.

    Accounts the token can't read are skipped rather than fatal: a teacher
    without account-read permission still gets the course-owned results.
    """
    found: list[dict[str, Any]] = []
    try:
        resp = course._requester.request(
            "GET", f"courses/{course.id}/grading_standards", per_page=100
        )
        found.extend(resp.json())
    except Exception:
        pass
    for acct_id in _account_chain_ids(course):
        try:
            resp = course._requester.request(
                "GET", f"accounts/{acct_id}/grading_standards", per_page=100
            )
            found.extend(resp.json())
        except Exception:
            continue
    return found


class GradingStandardSync(NamedTuple):
    """Result of a grading-standards pass.

    ``standard_id`` is what the course should be pointed at (None = leave the
    course's current standard alone). ``mismatches`` is non-empty when a live
    standard's scheme disagrees with course_settings.toml; the caller must not
    mark the section synced in that case, so the error repeats every run.
    """

    standard_id: int | None
    mismatches: list[str]


def sync_grading_standards(course, standards: list[dict[str, Any]]) -> GradingStandardSync:
    """Reuse an existing grading standard where one matches by title, else create it.

    Matching is by title against every standard visible to the course (its own
    plus the account chain). A title match is *verified* against the .toml's
    scheme before use: grades are too important to silently bind a course to a
    standard that grades differently from what the repo documents. On any
    difference nothing is changed and the difference is reported.
    """
    if not standards:
        return GradingStandardSync(None, [])
    visible = _visible_grading_standards(course)
    # Course-owned wins over account-level on a title tie, and _visible_...
    # already returns course-owned first, so keep the first of each title.
    by_title: dict[str, dict[str, Any]] = {}
    for gs in visible:
        by_title.setdefault(gs.get("title", ""), gs)

    first_id: int | None = None
    mismatches: list[str] = []
    for std in standards:
        title = std.get("title", "")
        match = by_title.get(title)
        if match is not None:
            diffs = _scheme_differences(std, match)
            if diffs:
                detail = "\n".join(f"      - {d}" for d in diffs)
                mismatches.append(
                    f"ERROR: grading standard {title!r} differs between "
                    f"course_settings.toml and Canvas.\n"
                    f"    Canvas: {_describe_standard(match)}\n"
                    f"    Differences:\n{detail}\n"
                    f"    The course's grading standard was NOT changed. Edit "
                    f"course_settings.toml or the\n"
                    f"    standard in Canvas so they agree; this error repeats on "
                    f"every update until they do."
                )
                continue
            gs_id = match["id"]
            print(
                f"  NOTICE: using {_describe_standard(match)} for {title!r} "
                f"— matches course_settings.toml"
            )
        else:
            scheme = _grading_scheme_entries(std.get("data", []))
            kwargs: dict[str, Any] = {"title": title, "grading_scheme_entry": scheme}
            if std.get("points_based") is not None:
                kwargs["points_based"] = std["points_based"]
            if std.get("scaling_factor") is not None:
                kwargs["scaling_factor"] = std["scaling_factor"]
            gs = course.add_grading_standards(**kwargs)
            gs_id = gs.id
            # Report the new id: a course-owned standard exists only in Canvas
            # (nothing in the repo records it), so this line is the instructor's
            # only pointer to the object that was just created on their behalf.
            print(
                f"  NOTICE: created course-level grading standard {title!r} "
                f"(id {gs_id}) in this course"
            )
        if first_id is None:
            first_id = gs_id
    # Any mismatch leaves the course's standard untouched, not just the
    # offending one: pointing the course at a *different* standard than the one
    # under dispute would be a silent grade change of its own.
    if mismatches:
        return GradingStandardSync(None, mismatches)
    return GradingStandardSync(first_id, [])


def _extract_drop_rules(group: dict[str, Any]) -> dict[str, Any]:
    """Build the Canvas ``rules`` dict (drop_lowest/drop_highest) for a group."""
    rules: dict[str, Any] = {}
    for r in group.get("rules", []):
        if r.get("drop_type") == "drop_lowest":
            rules["drop_lowest"] = r.get("drop_count", 0)
        elif r.get("drop_type") == "drop_highest":
            rules["drop_highest"] = r.get("drop_count", 0)
    return rules


def _is_drop_rule_count_error(exc: BadRequest) -> bool:
    """True if Canvas rejected drop rules only because the group currently has
    fewer assignments than the drop count (fixable once assignments are synced)."""
    return "number of assignments" in str(exc)


def _upsert_assignment_group(course, existing: dict, name: str, kwargs: dict[str, Any]) -> None:
    # The update endpoint only permits flat top-level params; anything nested
    # under assignment_group[...] is silently dropped by Canvas.
    if name in existing:
        existing[name].edit(name=name, **kwargs)
    else:
        course.create_assignment_group(name=name, **kwargs)


def sync_assignment_groups(course, groups: list[dict[str, Any]]) -> list[str]:
    """Create or update assignment groups in position order.

    Returns the names of groups whose drop rules could not be applied yet
    because Canvas reported the group has fewer assignments than the drop count.
    This is always the case on a fresh course, where assignment groups are
    created (during course-settings sync) before any assignments exist in them.
    The caller re-applies those rules via `apply_assignment_group_rules` once the
    content phase has populated the groups.
    """
    if not groups:
        return []
    existing = {ag.name: ag for ag in course.get_assignment_groups()}
    deferred: list[str] = []
    for group in sorted(groups, key=lambda g: g.get("position", 9999)):
        name = group.get("title", "")
        rules = _extract_drop_rules(group)
        kwargs: dict[str, Any] = {}
        if "group_weight" in group:
            kwargs["group_weight"] = group["group_weight"]
        if "position" in group:
            kwargs["position"] = group["position"]
        if rules:
            kwargs["rules"] = rules
        try:
            _upsert_assignment_group(course, existing, name, kwargs)
        except BadRequest as exc:
            if not (rules and _is_drop_rule_count_error(exc)):
                raise
            # Too few assignments in the group right now: create/update it
            # without the drop rules, and defer them until content is synced.
            print(
                f"  Deferring drop rules for assignment group {name!r} "
                "until its assignments are synced"
            )
            kwargs.pop("rules", None)
            _upsert_assignment_group(course, existing, name, kwargs)
            deferred.append(name)
    return deferred


def apply_assignment_group_rules(
    course, groups: list[dict[str, Any]], names: list[str] | None = None
) -> list[str]:
    """(Re)apply drop rules to assignment groups after their assignments exist.

    If ``names`` is given, only those groups are touched; otherwise every group
    that defines drop rules is. A group that still has too few assignments is
    warned about rather than aborting the sync.

    Returns the names of the groups whose rules could not be applied (Canvas
    rejected them, or the group is not on Canvas), so the caller can leave
    the assignment_groups section stale and retry on the next run.
    """
    wanted = set(names) if names is not None else None
    targets = [
        g for g in groups
        if _extract_drop_rules(g) and (wanted is None or g.get("title", "") in wanted)
    ]
    if not targets:
        return []
    existing = {ag.name: ag for ag in course.get_assignment_groups()}
    failed: list[str] = []
    for group in targets:
        name = group.get("title", "")
        ag = existing.get(name)
        if ag is None:
            failed.append(name)
            continue
        try:
            ag.edit(name=name, rules=_extract_drop_rules(group))
            print(f"  Applied drop rules for assignment group {name!r}")
        except BadRequest as exc:
            print(
                f"  WARNING: could not apply drop rules for assignment group "
                f"{name!r} (does it have enough assignments?): {exc}"
            )
            failed.append(name)
    return failed


def get_assignment_group_ids(course) -> dict[str, int]:
    """Return {name: canvas_id} for all assignment groups in the course."""
    return {ag.name: ag.id for ag in course.get_assignment_groups()}


def get_group_category_ids(course) -> dict[str, list[int]]:
    """Return {name: [canvas_id, ...]} for the course's group sets/group categories.

    Names are trimmed. A list holds more than one ID only when Canvas has
    several group sets/group categories with the same name; the caller decides
    what to do about that.
    """
    ids: dict[str, list[int]] = {}
    for category in course.get_group_categories():
        ids.setdefault(category.name.strip(), []).append(category.id)
    return ids


def create_group_category(course, name: str) -> int:
    """Create an empty group set/group category; return its Canvas ID."""
    return course.create_group_category(name).id


def update_late_policy(course, late_policy: dict[str, Any]) -> None:
    """Create or update the course late policy via raw API calls."""
    if not late_policy:
        return
    flat = [(f"late_policy[{k}]", v) for k, v in late_policy.items()]
    try:
        course._requester.request("GET", f"courses/{course.id}/late_policy")
        course._requester.request("PATCH", f"courses/{course.id}/late_policy", _kwargs=flat)
    except Exception:
        course._requester.request("POST", f"courses/{course.id}/late_policy", _kwargs=flat)


_SET_COURSE_POST_POLICY = """
mutation SetCoursePostPolicy($courseId: ID!, $postManually: Boolean!) {
  setCoursePostPolicy(input: {courseId: $courseId, postManually: $postManually}) {
    postPolicy { postManually }
    errors { attribute message }
  }
}
"""


def graphql(course, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    """Run a GraphQL query/mutation against /api/graphql and return the parsed JSON.

    canvasapi only exposes ``graphql()`` on the top-level ``Canvas`` object, but the
    shared requester is reachable from any object, so we issue it via ``course``.
    Raises on transport errors, GraphQL-level ``errors``, or mutation-payload errors
    (GraphQL returns HTTP 200 even when the operation failed).
    """
    response = course._requester.request(
        "POST",
        "graphql",
        headers={"Content-Type": "application/json"},
        _url="graphql",  # GraphQL lives at /api/graphql, not /api/v1/...
        json={"query": query, "variables": variables},
    )
    data = response.json()
    if data.get("errors"):
        raise RuntimeError(f"GraphQL error: {data['errors']}")
    return data


class CheckpointsDisabled(Exception):
    """Canvas refused checkpoints because the course's account has the
    Discussion Checkpoints feature off."""


class CheckpointChangeRefused(Exception):
    """Canvas (or the tool, on Canvas's behalf) will not add checkpoints to,
    or remove them from, a discussion that has replies.

    ``action`` is "add" or "remove".
    """

    def __init__(self, action: str) -> None:
        self.action = action
        if action == "add":
            text = (
                "Canvas does not allow checkpoints to be added to a discussion that "
                "already has replies"
            )
        else:
            text = (
                "checkpoints cannot be removed through the tool from a discussion "
                "that has replies"
            )
        super().__init__(text)


#: Feature-flag states that mean "on" for the course (see ARCHITECTURE.md,
#: "Discussion checkpoints"; only allowed_on has been observed).
_FLAG_ON_STATES = {"on", "allowed_on"}
_FLAG_OFF_STATES = {"off", "allowed"}


def discussion_checkpoints_enabled(course) -> bool | None:
    """Whether the course's account has the discussion_checkpoints feature on.

    The flag is account-level: the course-level flag URL returns 404, while
    ``GET /accounts/<course.account_id>/features/flags/discussion_checkpoints``
    works for a teacher token (measured 2026-11-02). Returns None when the
    state cannot be read (no account id, the request is refused, or an
    unknown state), so the caller falls back to Canvas's own refusal.
    """
    account_id = getattr(course, "account_id", None)
    if account_id is None:
        return None
    try:
        response = course._requester.request(
            "GET", f"accounts/{account_id}/features/flags/discussion_checkpoints"
        )
        state = response.json().get("state")
    except (CanvasException, ValueError, AttributeError):
        return None
    if state in _FLAG_ON_STATES:
        return True
    if state in _FLAG_OFF_STATES:
        return False
    return None


_UPDATE_DISCUSSION_TOPIC = """
mutation UpdateDiscussionTopic($input: UpdateDiscussionTopicInput!) {
  updateDiscussionTopic(input: $input) {
    discussionTopic { _id }
    errors { attribute message }
  }
}
"""


def _checkpoint_mutation(course, variables_input: dict[str, Any]) -> None:
    """Run updateDiscussionTopic, mapping Canvas's checkpoint refusals to exceptions."""
    try:
        data = graphql(course, _UPDATE_DISCUSSION_TOPIC, {"input": variables_input})
    except RuntimeError as exc:
        _raise_checkpoint_error(str(exc))
        raise
    payload = (data.get("data") or {}).get("updateDiscussionTopic") or {}
    if payload.get("errors"):
        text = str(payload["errors"])
        _raise_checkpoint_error(text)
        raise RuntimeError(f"updateDiscussionTopic failed: {text}")


def _raise_checkpoint_error(text: str) -> None:
    lowered = text.lower()
    if "discussion_checkpoints feature flag must be enabled" in lowered:
        raise CheckpointsDisabled(text)
    if "cannot be enabled after replies" in lowered:
        raise CheckpointChangeRefused("add")


def set_discussion_checkpoints(course, topic_id: int, checkpoints: list[dict[str, Any]]) -> None:
    """Give a discussion its two checkpoints (GraphQL; Canvas has no REST route).

    ``checkpoints`` is the mutation's ``checkpoints`` input (see
    checkpoints.graphql_checkpoints). Works on a plain graded discussion
    (converts it in place) and on a checkpointed one (replaces points, dates
    and the required-replies count, and resets the parent's points to the sum
    and its due date to none). Measured 2026-11-02.
    """
    _checkpoint_mutation(course, {
        "discussionTopicId": str(topic_id),
        "assignment": {"forCheckpoints": True},
        "checkpoints": checkpoints,
    })


def remove_discussion_checkpoints(course, topic_id: int, points_possible: float | None) -> None:
    """Turn a discussion's checkpoints off, leaving a plain graded discussion.

    Canvas then has ``points_possible`` (when given) and no due date; the
    caller sends the file's dates afterwards.
    """
    assignment: dict[str, Any] = {"forCheckpoints": False}
    if points_possible is not None:
        assignment["pointsPossible"] = float(points_possible)
    _checkpoint_mutation(course, {
        "discussionTopicId": str(topic_id),
        "setCheckpoints": False,
        "assignment": assignment,
    })


def update_post_policy(course, post_manually: bool) -> None:
    """Set the course default post policy via the GraphQL ``setCoursePostPolicy`` mutation.

    Post policies are a GraphQL-only feature in Canvas — there is no REST endpoint
    (the old ``PUT /courses/:id/post_policies`` route returns 404), so we issue the
    mutation directly.
    """
    data = graphql(
        course,
        _SET_COURSE_POST_POLICY,
        {"courseId": course.id, "postManually": post_manually},
    )
    payload = (data.get("data") or {}).get("setCoursePostPolicy") or {}
    if payload.get("errors"):
        raise RuntimeError(f"setCoursePostPolicy failed: {payload['errors']}")


TOOL_TAB_PREFIX = "context_external_tool_"

# The repo's `tab_configuration` uses the live Tabs API's string ids for built-in
# tabs ("assignments", "modules", ...). For backward compatibility we also accept
# Canvas's internal numeric tab constants (the form found in an IMSCC export's
# course_settings.xml) and translate them here.
NUMERIC_TAB_IDS: dict[int, str] = {
    0: "home",
    1: "syllabus",
    2: "pages",
    3: "assignments",
    4: "quizzes",
    5: "grades",
    6: "people",
    7: "groups",
    8: "discussions",
    9: "chat",
    10: "modules",
    11: "files",
    12: "conferences",
    13: "settings",
    14: "announcements",
    15: "outcomes",
    16: "collaborations",
    18: "collaborations",  # "new" collaborations tab; same live id as 16
}

# Canvas refuses to move or hide these (see canvasapi Tab.update docstring), so we
# skip update calls for them rather than emitting a warning on every sync.
UNMANAGEABLE_TABS: frozenset[str] = frozenset({"home", "settings"})


def _resolve_tab_entry(
    entry: dict[str, Any], by_id: dict, by_id_ci: dict, by_label: dict
) -> tuple[Any, str | None, str]:
    """Resolve one tab_configuration entry to ``(live_tab_or_None, dedup_key, desc)``.

    ``id`` and ``label`` are interchangeable: the user types a single human-readable
    name in either, and we don't make them know whether it's a built-in tab or an
    external tool. A non-empty ``label`` is used as the name when present, else ``id``.
    Resolution order for a plain name:

      1. a built-in tab id, matched exactly then case-insensitively
         (so ``"Assignments"`` finds the built-in ``"assignments"``);
      2. any tab's display label, case-insensitively (so ``"Panopto Recordings"`` or
         ``"BigBlueButton"`` find the external tool / built-in by its sidebar name).

    Legacy numeric ids and literal ``context_external_tool_…`` ids are also accepted.
    Returns ``(None, None, "")`` (after warning) for entries we can't interpret.
    """
    raw_id = entry.get("id")
    label = entry.get("label")

    if isinstance(raw_id, bool):  # guard: bool is a subclass of int
        print(f"  WARNING: course-navigation tab has non-id value {raw_id!r}; skipping")
        return None, None, ""

    # Legacy numeric built-in id (IMSCC export form).
    if isinstance(raw_id, int):
        api_id = NUMERIC_TAB_IDS.get(raw_id)
        if api_id is None:
            print(f"  WARNING: unknown course-navigation tab id {raw_id!r}; skipping")
            return None, None, ""
        tab = by_id.get(api_id)
        return tab, (tab.id if tab else api_id), repr(api_id)

    has_label = isinstance(label, str)
    label_text = label.strip() if has_label else ""
    id_is_tool = isinstance(raw_id, str) and raw_id.startswith(TOOL_TAB_PREFIX)

    # Importer's unfilled empty-label placeholder on an external-tool tab.
    if id_is_tool and has_label and not label_text:
        print(
            f"  WARNING: external-tool navigation tab {raw_id!r} has no label; add "
            'label = "<tool name>" in course_settings.toml to position it; skipping'
        )
        return None, None, ""

    # The name to match: a non-empty label wins, otherwise the id.
    name = label_text or (raw_id if isinstance(raw_id, str) else "")
    if not name:
        print("  WARNING: course-navigation entry has neither a usable id nor label; skipping")
        return None, None, ""

    # A literal external-tool id (provenance / legacy) only matches by exact id.
    if name.startswith(TOOL_TAB_PREFIX):
        tab = by_id.get(name)
        return tab, (tab.id if tab else name), f"external tool {name!r}"

    # A human name: built-in id (exact → case-insensitive), then any tab's label.
    tab = by_id.get(name) or by_id_ci.get(name.lower()) or by_label.get(name.lower())
    return tab, (tab.id if tab else name.lower()), repr(name)


def sync_tab_configuration(course, tab_config: list[dict[str, Any]]) -> None:
    """Apply course-navigation (left-sidebar) order/visibility from tab_configuration.

    Each entry is a dict in display order naming one tab via ``id`` or ``label`` (the
    two are interchangeable — built-in tabs and external tools are both matched by
    name, case-insensitively); ``hidden`` defaults to false. We can only reorder/hide
    tabs the course already exposes — entries that don't resolve to an existing tab
    (e.g. an external tool not installed in this course) are warned about and skipped,
    never created.
    """
    if not tab_config:
        return
    live = list(course.get_tabs())
    by_id = {tab.id: tab for tab in live}
    by_id_ci = {str(tid).lower(): tab for tid, tab in by_id.items()}
    by_label: dict[str, Any] = {}  # all live tabs, keyed by lowercased label
    for tab in live:
        label = (getattr(tab, "label", "") or "").strip().lower()
        if label:
            by_label.setdefault(label, tab)

    seen: set[str] = set()
    # Canvas pins Home at position 1 and rejects any other tab placed there
    # ("That tab location is invalid"), so movable tabs are numbered from 2 up.
    position = 1
    for entry in tab_config:
        hidden = bool(entry.get("hidden", False))
        tab, key, desc = _resolve_tab_entry(entry, by_id, by_id_ci, by_label)
        if key is None:
            continue  # _resolve_tab_entry already warned
        if key in seen:
            continue  # first occurrence wins
        seen.add(key)
        if key in UNMANAGEABLE_TABS:
            continue  # Canvas pins home/settings; nothing to do
        if tab is None:
            print(
                f"  WARNING: course-navigation {desc} is not present in this course "
                "(no built-in tab or installed tool by that name); skipping — it will "
                "not appear in the nav"
            )
            continue
        position += 1
        try:
            tab.update(position=position, hidden=hidden)
        except Exception as exc:
            print(f"  WARNING: could not update course-navigation {desc}: {exc}")


def read_tab_configuration(course) -> list[dict[str, Any]]:
    """Read live course tabs and return them as a ``tab_configuration`` list.

    For external-tool tabs the migration hash is computed so the output can be
    matched against IMSCC-derived settings on the same Canvas instance.
    """
    tabs = sorted(course.get_tabs(), key=lambda t: getattr(t, "position", 0))
    result: list[dict[str, Any]] = []
    for tab in tabs:
        out: dict[str, Any] = {}
        tab_id = str(tab.id)
        label = (getattr(tab, "label", "") or "").strip()

        if tab_id.startswith(TOOL_TAB_PREFIX):
            out["label"] = label
            g_hash = "g" + hashlib.md5(tab_id.encode()).hexdigest()
            out["id"] = TOOL_TAB_PREFIX + g_hash
        else:
            out["id"] = tab_id

        if getattr(tab, "hidden", False):
            out["hidden"] = True

        result.append(out)
    return result


# canvas_type → callable(course, key) returning the canvasapi object. The key is
# the page URL slug for pages and the canvas_id for every other type (see
# _object_key). Shared by get_canvas_updated_at, _get_object, and unpublish_content.
_GETTERS = {
    "page": lambda course, key: course.get_page(key),
    "assignment": lambda course, key: course.get_assignment(key),
    "discussion": lambda course, key: course.get_discussion_topic(key),
    # Announcements are discussion topics (is_announcement=true), so they are
    # fetched the same way.
    "announcement": lambda course, key: course.get_discussion_topic(key),
    "quiz": lambda course, key: course.get_quiz(key),
    "module": lambda course, key: course.get_module(key),
    "file": lambda course, key: course.get_file(key),
}


def _object_key(canvas_type: str, entry: dict[str, Any]):
    """The lookup key for a manifest entry: URL slug for pages, canvas_id otherwise."""
    return entry["canvas_url"] if canvas_type == "page" else entry["canvas_id"]


class CanvasObject(NamedTuple):
    """One pairable Canvas item, as fix-manifest lists it.

    ``title`` is what a local file is matched against: the title or name for
    content and modules, the path below "course files/" for files.
    ``canvas_url`` is the page slug for pages and the download URL for files.
    """

    canvas_type: str
    canvas_id: int
    title: str
    published: bool
    has_submissions: bool = False
    canvas_url: str | None = None
    size: int | None = None


class CourseListing(NamedTuple):
    # Every object id per manifest canvas_type (what fix-manifest --clean checks).
    ids: dict[str, set[int]]
    # Pairable items per canvas_type; the assignment list leaves out the
    # assignments that belong to graded discussions and quizzes.
    items: dict[str, list[CanvasObject]]


#: submission_types of an assignment that is really a graded discussion or quiz.
_NON_ASSIGNMENT_SUBMISSION_TYPES = {"discussion_topic", "online_quiz"}

COURSE_FILES_FOLDER = "course files"


def _canvas_file_path(folder_name: str, display_name: str) -> str:
    """A Canvas file's path as upload_asset lays it out: below "course files/"."""
    if folder_name == COURSE_FILES_FOLDER:
        return display_name
    if folder_name.startswith(COURSE_FILES_FOLDER + "/"):
        return f"{folder_name[len(COURSE_FILES_FOLDER) + 1:]}/{display_name}"
    return f"{folder_name}/{display_name}" if folder_name else display_name


def list_course_objects(course) -> CourseListing:
    """Every page, assignment, topic, quiz, module and file in the course.

    One paginated listing per type (plus the folder list, for file paths).
    Used by fix-manifest. Exceptions propagate on purpose: a failed listing
    must never be mistaken for "the course has none of these".
    """
    def obj(canvas_type, canvas_id, title, raw, **extra) -> CanvasObject:
        return CanvasObject(
            canvas_type,
            int(canvas_id),
            title or "",
            bool(getattr(raw, "published", False)),
            **extra,
        )

    pages = [
        obj("page", p.page_id, p.title, p, canvas_url=p.url) for p in course.get_pages()
    ]
    all_assignments = list(course.get_assignments())
    assignments = [
        obj(
            "assignment", a.id, a.name, a,
            has_submissions=bool(getattr(a, "has_submitted_submissions", False)),
        )
        for a in all_assignments
        if not _NON_ASSIGNMENT_SUBMISSION_TYPES
        & set(getattr(a, "submission_types", None) or [])
    ]
    discussions = [
        obj("discussion", t.id, t.title, t) for t in course.get_discussion_topics()
    ]
    announcements = [
        obj("announcement", t.id, t.title, t)
        for t in course.get_discussion_topics(only_announcements=True)
    ]
    quizzes = [obj("quiz", q.id, q.title, q) for q in course.get_quizzes()]
    modules = [obj("module", m.id, m.name, m) for m in course.get_modules()]
    folders = {f.id: f.full_name for f in course.get_folders()}
    files = [
        CanvasObject(
            "file",
            int(f.id),
            _canvas_file_path(folders.get(getattr(f, "folder_id", None), ""), f.display_name),
            not getattr(f, "locked", False),
            canvas_url=getattr(f, "url", None),
            size=getattr(f, "size", None),
        )
        for f in course.get_files()
    ]

    topic_ids = {t.canvas_id for t in discussions} | {t.canvas_id for t in announcements}
    module_ids = {m.canvas_id for m in modules}
    ids = {
        "page": {p.canvas_id for p in pages},
        "assignment": {a.id for a in all_assignments},
        # A topic's announcement flag can change on Canvas, so accept either list.
        "discussion": topic_ids,
        "announcement": topic_ids,
        "quiz": {q.canvas_id for q in quizzes},
        "module": module_ids,
        "external_module": module_ids,
        "file": {f.canvas_id for f in files},
    }
    items = {
        "page": pages,
        "assignment": assignments,
        "discussion": discussions,
        "announcement": announcements,
        "quiz": quizzes,
        "module": modules,
        "file": files,
    }
    return CourseListing(ids, items)


def get_syllabus_body(course) -> str:
    """Fetch the course syllabus_body HTML via a raw ``include[]`` request.

    Returns "" if the course has no syllabus. Callers wrap this in their own
    try/except so prune/find-canvas-orphans degrade gracefully when the request fails."""
    response = course._requester.request(
        "GET",
        f"courses/{course.id}",
        _kwargs=[("include[]", "syllabus_body")],
    )
    return response.json().get("syllabus_body", "") or ""


def update_syllabus_body(course, html: str) -> None:
    """Set the course syllabus_body HTML."""
    course.update(course={"syllabus_body": html})


def get_canvas_updated_at(course, canvas_type: str, identifier) -> datetime | None:
    """Return the updated_at datetime for an existing Canvas item, or None if unavailable.

    identifier is the page URL slug (str) for pages, canvas_id (int) for all other types.
    """
    getter = _GETTERS.get(canvas_type)
    if getter is None:
        return None
    try:
        obj = getter(course, identifier)
        val = getattr(obj, "updated_at", None)
        if val is None:
            return None
        if isinstance(val, datetime):
            return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    except Exception:
        return None


# Manifest types prune can act on. Other types (syllabus, course_settings,
# module_order, question_bank) have no standalone deletable/unpublishable object.
DELETABLE_TYPES = frozenset(
    {"page", "assignment", "discussion", "announcement", "quiz", "module", "file"}
)
UNPUBLISHABLE_TYPES = frozenset(
    {"page", "assignment", "discussion", "announcement", "quiz", "module"}
)

# canvas_type → callable(obj) that sets published=False. The edit-kwarg shape
# differs per type, and discussions/announcements use .update() instead of .edit().
_UNPUBLISHERS = {
    "page": lambda obj: obj.edit(wiki_page={"published": False}),
    "assignment": lambda obj: obj.edit(assignment={"published": False}),
    "discussion": lambda obj: obj.update(published=False),
    "announcement": lambda obj: obj.update(published=False),
    "quiz": lambda obj: obj.edit(quiz={"published": False}),
    # Module only: prune unpublishes orphaned content files on their own, and
    # a cascade would also unpublish content still used by other modules.
    "module": lambda obj: obj.edit(module={"published": False, "skip_content_tags": True}),
}


def _get_object(course, canvas_type: str, entry: dict[str, Any]):
    """Fetch the canvasapi object for a manifest entry, or None if unsupported.

    Pages are addressed by URL slug (canvas_url); everything else by canvas_id.
    """
    getter = _GETTERS.get(canvas_type)
    if getter is None:
        return None
    return getter(course, _object_key(canvas_type, entry))


# canvas_type → the attribute holding the item's title, as Canvas returns it.
_TITLE_ATTRS = {
    "page": "title",
    "assignment": "name",
    "discussion": "title",
    "announcement": "title",
    "quiz": "title",
    "module": "name",
    "file": "display_name",
}


class OrphanItem(NamedTuple):
    """What the unrecorded-move check needs to know about an orphan's Canvas item."""

    exists: bool
    title: str | None


def get_orphan_item(course, canvas_type: str, entry: dict[str, Any]) -> OrphanItem:
    """Whether a manifest entry's Canvas item still exists, and its title.

    A 404 (or a soft-deleted workflow_state) means gone. Any other Canvas error
    leaves the answer unknown, reported as existing with no title: the caller
    then still matches by file name, so an unreadable item errs toward stopping
    `update` instead of letting it create a duplicate.
    """
    getter = _GETTERS.get(canvas_type)
    if getter is None:
        return OrphanItem(True, None)
    key = entry.get("canvas_url") if canvas_type == "page" else None
    try:
        obj = getter(course, key or entry["canvas_id"])
    except ResourceDoesNotExist:
        return OrphanItem(False, None)
    except CanvasException:
        return OrphanItem(True, None)
    if getattr(obj, "workflow_state", None) == "deleted":
        return OrphanItem(False, None)
    title = getattr(obj, _TITLE_ATTRS[canvas_type], None)
    return OrphanItem(True, str(title) if title is not None else None)


def delete_content(course, canvas_type: str, entry: dict[str, Any]) -> bool:
    """Delete the Canvas object for an orphaned manifest entry.

    Returns True if a delete was actually issued against an existing object, and
    False if the object was already gone on Canvas (deleted manually or by a prior
    run). Either way the desired end state — the item absent from Canvas — is
    reached, so the caller can drop the stale manifest entry; the return value only
    lets it report which case happened. Callers must pre-filter to DELETABLE_TYPES.
    """
    if canvas_type not in DELETABLE_TYPES:
        return False
    try:
        obj = _get_object(course, canvas_type, entry)
        if obj is None:
            return False
        obj.delete()
    except ResourceDoesNotExist:
        return False
    return True


def unpublish_content(course, canvas_type: str, entry: dict[str, Any]) -> bool:
    """Set published=False on the Canvas object for an orphaned manifest entry.

    Returns True if an unpublish was actually issued against an existing object, and
    False if the object was already gone on Canvas (by definition no longer
    published). Either way the caller can drop the stale manifest entry; the return
    value only distinguishes the two for reporting. Callers must pre-filter to
    UNPUBLISHABLE_TYPES.
    """
    if canvas_type not in UNPUBLISHABLE_TYPES:
        return False
    try:
        obj = _get_object(course, canvas_type, entry)
        if obj is None:
            return False
        _UNPUBLISHERS[canvas_type](obj)
    except ResourceDoesNotExist:
        return False
    return True


def upload_course_image(course, local_path: Path) -> int:
    """Upload an image and set it as the course dashboard/card image.

    Returns the Canvas file ID of the uploaded image.
    """
    _success, response = course.upload(str(local_path), parent_folder_path="course files")
    file_id = response["id"]
    course.update(course={"image_id": file_id})
    return file_id


def upload_asset(course, local_path: Path, assets_root: Path) -> dict[str, Any]:
    """Upload a file to Canvas Files. Returns manifest entry.

    Passes on_duplicate="overwrite" so that re-uploading a changed asset replaces
    the existing file in-place, preserving its Canvas file ID and URL. Without this,
    Canvas renames the new upload (e.g. image-1.png), leaving every page/assignment
    that already links to the old file pointing at stale content.
    """
    rel = local_path.relative_to(assets_root)
    parent = rel.parent
    canvas_folder = "course files" if parent == Path(".") else f"course files/{parent}"
    _success, response = course.upload(
        str(local_path),
        parent_folder_path=canvas_folder,
        on_duplicate="overwrite",
    )
    return {
        "canvas_type": "file",
        "canvas_id": response["id"],
        "canvas_url": response["url"],
    }


def create_or_update_page(
    course, canvas_url: str | None, title: str, body: str, **kwargs
) -> dict[str, Any]:
    """Create or update a Canvas Page. `canvas_url` is the page URL slug."""
    if canvas_url is not None:
        try:
            page = course.get_page(canvas_url)
            page = page.edit(wiki_page={"title": title, "body": body, **kwargs})
        except ResourceDoesNotExist:
            print(f"  Canvas page '{canvas_url}' was deleted; re-creating")
            page = course.create_page(wiki_page={"title": title, "body": body, **kwargs})
    else:
        page = course.create_page(wiki_page={"title": title, "body": body, **kwargs})
    return {"canvas_type": "page", "canvas_id": page.page_id, "canvas_url": page.url, "html_url": page.html_url}


def set_front_page(course, page_url: str) -> None:
    """Designate an existing Canvas page as the course front page."""
    page = course.get_page(page_url)
    page.edit(wiki_page={"front_page": True})


_DATE_KEYS = ("unlock_at", "due_at", "lock_at")


def update_dates(
    course, canvas_type: str, canvas_id: int, date_fields: dict[str, Any]
) -> dict[str, Any]:
    """Update only the date fields on an existing Canvas item. Returns result dict."""
    obj = None  # bound before the try so the except handler can safely getattr it
    try:
        if canvas_type == "assignment":
            obj = course.get_assignment(canvas_id)
            obj.edit(assignment=date_fields)
        elif canvas_type == "discussion":
            obj = course.get_discussion_topic(canvas_id)
            obj.update(assignment=date_fields)
        elif canvas_type == "announcement":
            obj = course.get_discussion_topic(canvas_id)
            obj.update(**date_fields)
        elif canvas_type == "quiz":
            obj = course.get_quiz(canvas_id)
            obj.edit(quiz=date_fields)
        else:
            return {"error": f"unsupported type: {canvas_type}"}
        return {"html_url": obj.html_url}
    except BadRequest as exc:
        if "availability dates" not in str(exc) and "due_at" not in str(exc):
            raise
        return {"date_warning": str(exc), "html_url": getattr(obj, "html_url", None)}


def get_announcement_state(course, canvas_id: int) -> dict[str, Any] | None:
    """``{"delayed_post_at": str | None}`` of an announcement, None if it was deleted."""
    try:
        topic = course.get_discussion_topic(canvas_id)
    except ResourceDoesNotExist:
        return None
    return {"delayed_post_at": getattr(topic, "delayed_post_at", None)}


def _strip_top_level_dates(kwargs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if k not in _DATE_KEYS}


def _retry_without_dates(do_call, kwargs: dict[str, Any], strip_fn) -> dict[str, Any]:
    """Run ``do_call(**kwargs)``; if Canvas rejects the availability/due dates,
    strip them via ``strip_fn`` and retry, tagging the result with ``date_warning``.

    Other ``BadRequest`` errors propagate unchanged."""
    try:
        return do_call(**kwargs)
    except BadRequest as exc:
        if "availability dates" not in str(exc) and "due_at" not in str(exc):
            raise
        stripped = strip_fn(kwargs)
        print(f"  WARNING: Canvas rejected due dates; retrying without date fields ({exc})")
        result = do_call(**stripped)
        result["date_warning"] = str(exc)
        return result


class GroupCategoryChangeRefused(Exception):
    """Canvas already has student work under the item, or a different group
    set/group category; the tool leaves the change to the user in Canvas.

    ``reason`` is "switch" (Canvas has a different one) or "student_work"
    (Canvas has none, but the item has replies/submissions). ``current`` and
    ``wanted`` are Canvas group category IDs; sync.py turns them into names
    for the message it prints.
    """

    def __init__(self, what: str, reason: str, current: Any, wanted: Any) -> None:
        self.what = what
        self.reason = reason
        self.current = current
        self.wanted = wanted
        if reason == "switch":
            text = (
                f"the Canvas {what} already uses group set/group category {current}; "
                f"the tool will not switch it to {wanted}"
            )
        else:
            text = (
                f"the Canvas {what} has student work, so the tool will not make it "
                f"a group {what}"
            )
        super().__init__(text)


def _guard_group_category(
    kwargs: dict[str, Any], current: Any, has_student_work: Any, what: str
) -> dict[str, Any]:
    """Apply the group set/group category change rules to an update of an
    existing ``what`` ("discussion" or "assignment").

    Returns ``kwargs`` without ``group_category_id`` when Canvas already has
    that value, so it is never re-sent under student work. Raises
    GroupCategoryChangeRefused when the update would add one to an item with
    replies/submissions (``has_student_work`` missing counts as having some) or
    replace a different one.
    """
    wanted = kwargs["group_category_id"]
    if current == wanted:
        return {k: v for k, v in kwargs.items() if k != "group_category_id"}
    if current:
        raise GroupCategoryChangeRefused(what, "switch", current, wanted)
    if has_student_work is None or has_student_work:
        raise GroupCategoryChangeRefused(what, "student_work", current, wanted)
    return kwargs


def _retry_without_unpublish(do_call, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Run ``do_call(**kwargs)``; if Canvas refuses to unpublish the item
    because students have submitted or posted, retry without ``published`` so
    the other changes still go up, tagging the result with ``unpublish_refused``.

    Other ``BadRequest`` errors propagate unchanged."""
    try:
        return do_call(**kwargs)
    except BadRequest as exc:
        text = str(exc).lower()
        if kwargs.get("published") is not False or (
            "unpublish" not in text and "draft state" not in text
        ):
            raise
        result = do_call(**{k: v for k, v in kwargs.items() if k != "published"})
        result["unpublish_refused"] = str(exc)
        return result


def create_or_update_assignment(
    course, canvas_id: int | None, title: str, body: str, **kwargs
) -> dict[str, Any]:
    return _retry_without_unpublish(
        lambda **kw: _retry_without_dates(
            lambda **kw2: _do_assignment(course, canvas_id, title, body, **kw2),
            kw,
            _strip_top_level_dates,
        ),
        kwargs,
    )


def _do_assignment(
    course, canvas_id: int | None, title: str, body: str, **kwargs
) -> dict[str, Any]:
    if canvas_id is not None:
        try:
            assignment = course.get_assignment(canvas_id)
            if "group_category_id" in kwargs:
                kwargs = _guard_group_category(
                    kwargs,
                    getattr(assignment, "group_category_id", None),
                    getattr(assignment, "has_submitted_submissions", None),
                    "assignment",
                )
            assignment = assignment.edit(assignment={"name": title, "description": body, **kwargs})
        except ResourceDoesNotExist:
            print(f"  Canvas assignment {canvas_id} was deleted; re-creating")
            assignment = course.create_assignment(
                assignment={"name": title, "description": body, **kwargs}
            )
    else:
        assignment = course.create_assignment(
            assignment={"name": title, "description": body, **kwargs}
        )
    return {
        "canvas_type": "assignment",
        "canvas_id": assignment.id,
        "html_url": assignment.html_url,
        # Passed back so callers can detect and remove a stale rubric association
        # without an extra GET — the edit/create response already includes it.
        "rubric_settings": getattr(assignment, "rubric_settings", None),
    }


def _strip_discussion_dates(kwargs: dict[str, Any]) -> dict[str, Any]:
    # Discussion dates live inside the nested `assignment` dict.
    stripped = dict(kwargs)
    if "assignment" in stripped and isinstance(stripped["assignment"], dict):
        stripped["assignment"] = {
            k: v for k, v in stripped["assignment"].items() if k not in _DATE_KEYS
        }
    return stripped


def create_or_update_discussion(
    course, canvas_id: int | None, title: str, body: str,
    checkpoints_wanted: bool | None = None, **kwargs
) -> dict[str, Any]:
    """Create or update a discussion topic over REST.

    ``checkpoints_wanted`` (None for callers that do not manage checkpoints)
    says whether the file has a ``checkpoints`` block; see
    ``_apply_checkpoint_state`` for what it changes on an existing topic.
    """
    return _retry_without_unpublish(
        lambda **kw: _retry_without_dates(
            lambda **kw2: _do_discussion(
                course, canvas_id, title, body, checkpoints_wanted=checkpoints_wanted, **kw2
            ),
            kw,
            _strip_discussion_dates,
        ),
        kwargs,
    )


#: Parent-assignment keys REST must not send to a checkpointed topic: Canvas
#: accepts them and leaves the parent inconsistent with its checkpoints
#: (points no longer the sum, a parent due date). Measured 2026-11-02.
CHECKPOINT_PARENT_KEYS = ("points_possible", "due_at", "unlock_at", "lock_at")


def _without_parent_keys(kwargs: dict[str, Any]) -> dict[str, Any]:
    assignment = kwargs.get("assignment")
    if not isinstance(assignment, dict):
        return kwargs
    return {
        **kwargs,
        "assignment": {k: v for k, v in assignment.items() if k not in CHECKPOINT_PARENT_KEYS},
    }


def _checkpoint_state(topic) -> tuple[bool, bool]:
    """(is_checkpointed, has_replies) of a fetched discussion topic.

    A missing reply count counts as having replies, so nothing destructive
    happens on incomplete data.
    """
    assignment = getattr(topic, "assignment", None)
    is_checkpointed = getattr(topic, "is_checkpointed", None) is True or (
        isinstance(assignment, dict) and assignment.get("has_sub_assignments") is True
    )
    subentries = getattr(topic, "discussion_subentry_count", None)
    has_replies = True if not isinstance(subentries, int) or isinstance(subentries, bool) else subentries > 0
    return is_checkpointed, has_replies


def get_discussion_checkpoint_state(course, topic_id: int) -> tuple[bool, bool] | None:
    """(is_checkpointed, has_replies) of a Canvas discussion, None if it was deleted."""
    try:
        return _checkpoint_state(course.get_discussion_topic(topic_id))
    except ResourceDoesNotExist:
        return None


def _apply_checkpoint_state(
    course, topic, checkpoints_wanted: bool | None, kwargs: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Reconcile an existing topic's checkpoint state with the file before the REST update.

    Returns (kwargs to send, extra result keys). Raises CheckpointChangeRefused
    before anything is changed when checkpoints would be added to, or removed
    from, a topic with replies. When the file dropped its checkpoints, they
    are turned off here, first, so REST never writes parent points or dates
    onto a checkpointed topic.
    """
    if checkpoints_wanted is None:
        return kwargs, {}
    is_checkpointed, has_replies = _checkpoint_state(topic)
    if is_checkpointed and checkpoints_wanted:
        return _without_parent_keys(kwargs), {"was_checkpointed": True}
    if is_checkpointed and not checkpoints_wanted:
        if has_replies:
            raise CheckpointChangeRefused("remove")
        points = (kwargs.get("assignment") or {}).get("points_possible")
        remove_discussion_checkpoints(course, topic.id, points)
        return kwargs, {"was_checkpointed": True, "checkpoints_removed": True}
    if checkpoints_wanted and has_replies:
        raise CheckpointChangeRefused("add")
    return kwargs, {"was_checkpointed": False}


# Discussion-topic parameters that are meaningful for an announcement and may be
# set from its frontmatter (forwarded verbatim to create/update). Announcements
# cannot be graded, so grading / due-date / assignment-group params are excluded.
# `title`, `published`, and `is_announcement` are handled separately.
ANNOUNCEMENT_SETTABLE_FIELDS = (
    "delayed_post_at",
    "lock_at",
    "locked",
    "discussion_type",
    "require_initial_post",
    "allow_rating",
    "only_graders_can_rate",
    "sort_by_rating",
    "podcast_enabled",
    "pinned",
)


def create_or_update_announcement(
    course, canvas_id: int | None, title: str, body: str, **kwargs
) -> dict[str, Any]:
    """Create or update an announcement (a discussion topic with is_announcement).

    Announcements share the discussion-topic API; the only difference is the
    ``is_announcement=True`` flag and a ``canvas_type`` of ``announcement`` in
    the returned manifest entry.  Additional discussion-topic settings from the
    file's frontmatter (see ``ANNOUNCEMENT_SETTABLE_FIELDS``) are passed through
    in ``kwargs``.
    """
    kwargs["is_announcement"] = True
    return _retry_without_dates(
        lambda **kw: _do_discussion(course, canvas_id, title, body, canvas_type="announcement", **kw),
        kwargs,
        _strip_discussion_dates,
    )


def _do_discussion(
    course, canvas_id: int | None, title: str, body: str,
    canvas_type: str = "discussion", checkpoints_wanted: bool | None = None, **kwargs
) -> dict[str, Any]:
    checkpoint_info: dict[str, Any] = {}
    if canvas_id is not None:
        try:
            topic = course.get_discussion_topic(canvas_id)
            kwargs, checkpoint_info = _apply_checkpoint_state(
                course, topic, checkpoints_wanted, kwargs
            )
            if "group_category_id" in kwargs:
                subentries = getattr(topic, "discussion_subentry_count", None)
                kwargs = _guard_group_category(
                    kwargs,
                    getattr(topic, "group_category_id", None),
                    None if subentries is None else subentries > 0,
                    "discussion",
                )
            topic = topic.update(title=title, message=body, **kwargs)
        except ResourceDoesNotExist:
            print(f"  Canvas {canvas_type} {canvas_id} was deleted; re-creating")
            topic = course.create_discussion_topic(title=title, message=body, **kwargs)
    else:
        topic = course.create_discussion_topic(title=title, message=body, **kwargs)
    result: dict[str, Any] = {
        "canvas_type": canvas_type, "canvas_id": topic.id, "html_url": topic.html_url,
        **checkpoint_info,
    }
    if canvas_type == "discussion":
        # A graded discussion's rubric lives on its underlying assignment. The
        # create/update response nests that assignment, rubric_settings
        # included, so callers can attach or remove a rubric without a GET.
        # Ungraded discussions have assignment_id None and no nested assignment.
        nested = getattr(topic, "assignment", None)
        result["assignment_id"] = getattr(topic, "assignment_id", None)
        result["rubric_settings"] = (
            nested.get("rubric_settings") if isinstance(nested, dict) else None
        )
    return result


def get_discussion_assignment_id(course, topic_id: int) -> int | None:
    """The id of a discussion's underlying assignment, or None if ungraded."""
    return getattr(course.get_discussion_topic(topic_id), "assignment_id", None)


def create_stub(course, canvas_type: str, title: str) -> dict[str, Any]:
    """Create a minimal unpublished Canvas item. Returns manifest entry."""
    if canvas_type == "page":
        page = course.create_page(wiki_page={"title": title, "body": "", "published": False})
        return {"canvas_type": "page", "canvas_id": page.page_id, "canvas_url": page.url}
    if canvas_type == "assignment":
        assignment = course.create_assignment(
            assignment={"name": title, "description": "", "published": False}
        )
        return {"canvas_type": "assignment", "canvas_id": assignment.id}
    if canvas_type == "discussion":
        topic = course.create_discussion_topic(title=title, message="", published=False)
        return {"canvas_type": "discussion", "canvas_id": topic.id}
    # No "announcement" stub: Canvas posts an announcement the moment it is
    # created, so rewrite_links() leaves links to unposted ones unresolved.
    if canvas_type == "quiz":
        # Title only; _do_quiz() edits this stub by id when the quiz file is
        # processed, filling in quiz_type, settings and questions.
        quiz = course.create_quiz(quiz={"title": title, "published": False})
        return {"canvas_type": "quiz", "canvas_id": quiz.id}
    if canvas_type == "module":
        # Created the same way _sync_module creates a module, so the stub's
        # publish state matches a module that was never linked to.
        module = course.create_module(module={"name": title})
        return {"canvas_type": "module", "canvas_id": module.id}
    raise ValueError(f"Cannot create stub for canvas_type: {canvas_type!r}")


def get_quiz(course, quiz_id: int):
    return course.get_quiz(quiz_id)


def create_or_update_quiz(
    course, canvas_id: int | None, title: str, description: str, **kwargs
) -> dict[str, Any]:
    return _retry_without_dates(
        lambda **kw: _do_quiz(course, canvas_id, title, description, **kw),
        kwargs,
        _strip_top_level_dates,
    )


def _do_quiz(
    course, canvas_id: int | None, title: str, description: str, **kwargs
) -> dict[str, Any]:
    # omit_from_final_grade is an assignment field, not a quiz field: apply it
    # to the quiz's underlying assignment after the quiz itself is saved.
    omit = kwargs.pop("omit_from_final_grade", None)
    params = {"title": title, "description": description, **kwargs}
    if canvas_id is not None:
        try:
            quiz = course.get_quiz(canvas_id)
            quiz = quiz.edit(quiz=params)
        except ResourceDoesNotExist:
            print(f"  Canvas quiz {canvas_id} was deleted; re-creating")
            quiz = course.create_quiz(quiz=params)
    else:
        quiz = course.create_quiz(quiz=params)
    assignment_id = getattr(quiz, "assignment_id", None)
    if omit is not None and assignment_id:
        course.get_assignment(assignment_id).edit(
            assignment={"omit_from_final_grade": omit}
        )
    return {"canvas_type": "quiz", "canvas_id": quiz.id, "html_url": quiz.html_url}


def _build_question_params(q: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {
        "question_name": q["title"],
        "question_type": q["question_type"],
        "question_text": q["question_text"],
        "points_possible": q["points_possible"],
    }
    if q.get("answers"):
        params["answers"] = q["answers"]
    for key in ("neutral_comments", "correct_comments", "incorrect_comments"):
        if q.get(key):
            params[key] = q[key]
    return params


def sync_quiz_questions(
    course,
    quiz,
    questions: list[dict[str, Any]],
) -> dict[str, int]:
    """Delete all existing quiz questions and re-add in order.

    Returns a dict mapping each question's rel_path to its new Canvas question ID.
    """
    for existing_q in quiz.get_questions():
        existing_q.delete()
    result: dict[str, int] = {}
    for q in questions:
        canvas_q = quiz.create_question(question=_build_question_params(q))
        result[q["rel_path"]] = canvas_q.id
    return result


def finalize_quiz_publish_state(quiz, published: bool) -> bool:
    """Apply the desired publish state after the questions have been synced.

    Canvas only regenerates the question snapshot students see when a quiz
    transitions to published, so publishing *after* the questions are in
    place makes the transition pick them up with no manual save. For a quiz
    that was already published, the API offers no equivalent of the web UI's
    "Save It Now" button: question changes stay pending (and invisible to
    students) until someone clicks it. Returns True in that case so the
    caller can warn the user.
    """
    was_published = bool(getattr(quiz, "published", False))
    quiz.edit(quiz={"published": published, "notify_of_update": False})
    return was_published and published


class ModuleNameTaken(Exception):
    """A module would be created beside Canvas module(s) with the same name.

    ``ids`` are the Canvas ids of the module(s) that already have the name.
    """

    def __init__(self, ids: list[int]) -> None:
        super().__init__(f"Canvas already has a module with that name (id {ids})")
        self.ids = ids


def create_or_update_module(course, canvas_id: int | None, title: str, **kwargs):
    """Return the canvasapi Module object (created or updated).

    When ``canvas_id`` names a module that was deleted on Canvas, the module is
    re-created, unless Canvas has another module named ``title``: that raises
    ModuleNameTaken, because a second module with the same name is a duplicate
    and which one to keep is the user's decision.

    A ``published`` change applies to the module only. Without
    ``skip_content_tags`` Canvas cascades it to every item in the module and
    its underlying content (unpublishing a module would unpublish its pages,
    publishing it would publish content whose own frontmatter says
    ``published: false``). With it, each item keeps its own state, like the
    web UI's "Publish/Unpublish module only".
    """
    if "published" in kwargs:
        kwargs["skip_content_tags"] = True
    if canvas_id is not None:
        try:
            module = course.get_module(canvas_id)
        except ResourceDoesNotExist:
            same_name = find_module_ids_named(course, title)
            if same_name:
                raise ModuleNameTaken(same_name) from None
            print(f"  Canvas module {canvas_id} was deleted; re-creating")
        else:
            return module.edit(module={"name": title, **kwargs})
    # Canvas's create-module endpoint has no `published` parameter and always
    # creates the module unpublished, so publishing takes a follow-up edit.
    published = kwargs.pop("published", None)
    kwargs.pop("skip_content_tags", None)
    module = course.create_module(module={"name": title, **kwargs})
    if published:
        module.edit(module={"published": True, "skip_content_tags": True})
    return module


def get_module_ids_by_name(course) -> dict[str, list[int]]:
    """Map every module in the course by casefolded name to its Canvas id(s).

    Names are stripped and casefolded so a capitalization or padding change on
    the Canvas side does not break a module_order.toml entry. Canvas permits
    duplicate module names, so each name maps to a list; callers decide what an
    ambiguous name means.
    """
    by_name: dict[str, list[int]] = {}
    for module in course.get_modules():
        name = (getattr(module, "name", "") or "").strip().casefold()
        if not name:
            continue
        by_name.setdefault(name, []).append(module.id)
    return by_name


def find_module_ids_named(course, name: str) -> list[int]:
    """Canvas ids of every module whose name matches ``name`` (stripped, casefolded)."""
    return get_module_ids_by_name(course).get(name.strip().casefold(), [])


def reposition_module(course, canvas_id: int, position: int):
    """Set only the position of an existing module without re-syncing its content."""
    module = course.get_module(canvas_id)
    module.edit(module={"position": position})


_CANVAS_ITEM_TYPE = {
    "page": "Page",
    "assignment": "Assignment",
    "discussion": "Discussion",
    "quiz": "Quiz",
    "file": "File",
}


def clear_module_items(module) -> None:
    for item in module.get_module_items():
        item.delete()


def _set_module_item_published(module, mi, title: str, published: bool) -> str | None:
    """Set published state on a just-created module item.

    Canvas ignores the published flag during create_module_item, so we follow
    up with a PUT.  We use the module's requester directly (with JSON encoding)
    because create_module_item does not always populate module_id on the
    returned ModuleItem, which makes mi.edit() construct a broken URL.

    Canvas's API returns 500 for File-type module items — a known server-side
    bug.  For those we return a warning string; for all others we return None
    on success.
    """
    canvas_type = getattr(mi, "type", None)
    if canvas_type == "File":
        return title

    # Kept as a local import on purpose: this is the one raw-requests call in the
    # module (a deliberate workaround for a canvasapi/Canvas bug). tests/conftest.py
    # blocks real HTTP by monkeypatching the `requests.put` attribute; because this
    # binds the same `requests` module object, that patch still applies here.
    import requests as _requests

    req = module._requester
    full_url = "{}courses/{}/modules/{}/items/{}".format(
        req.base_url, module.course_id, module.id, mi.id
    )
    r = _requests.put(
        full_url,
        headers={"Authorization": "Bearer {}".format(req.access_token)},
        json={"module_item": {"published": published}},
    )
    if r.status_code >= 400:
        action = "publish" if published else "unpublish"
        print(f"  WARNING: could not {action} module item '{title}': HTTP {r.status_code}")
    return None


def add_module_item(
    module, item: dict[str, Any], manifest: dict
) -> tuple[int | None, str | None]:
    """Add one item to a Canvas module.

    Returns ``(canvas_item_id, unpublish_warning)``.  *unpublish_warning* is
    the item title when Canvas cannot unpublish it (File-type bug), else None.
    """
    indent = item.get("indent", 0)

    if item["type"] == "SubHeader":
        mi = module.create_module_item(
            module_item={"type": "SubHeader", "title": item["title"],
                         "indent": indent}
        )
        _set_module_item_published(module, mi, item["title"], True)
        return mi.id, None

    published = item.get("published", True)

    if item["type"] == "ExternalUrl":
        mi = module.create_module_item(
            module_item={
                "type": "ExternalUrl",
                "title": item["title"],
                "external_url": item["url"],
                "new_tab": item.get("new_tab", False),
                "indent": indent,
                "published": published,
            }
        )
        # Canvas creates ExternalUrl items unpublished whatever `published` says
        # (and whether or not the module is published), so set the state with
        # a follow-up PUT in both directions.
        warn = _set_module_item_published(module, mi, item["title"], published)
        return mi.id, warn

    local_path = item["local_path"]
    if local_path not in manifest:
        print(f"  WARNING: module item not in manifest (skipping): {local_path}")
        return None, None
    entry = manifest[local_path]
    canvas_type = _CANVAS_ITEM_TYPE.get(entry.get("canvas_type", ""))
    if canvas_type is None:
        print(f"  WARNING: unsupported canvas_type for module item (skipping): {local_path}")
        return None, None
    if canvas_type == "Page":
        module_item_params = {
            "type": canvas_type,
            "page_url": entry["canvas_url"],
            "title": item["title"],
            "indent": indent,
            "published": published,
        }
        stale_id = entry.get("canvas_url")
    else:
        module_item_params = {
            "type": canvas_type,
            "content_id": entry["canvas_id"],
            "title": item["title"],
            "indent": indent,
            "published": published,
        }
        stale_id = entry.get("canvas_id")
    try:
        mi = module.create_module_item(module_item=module_item_params)
    except (BadRequest, ResourceDoesNotExist) as exc:
        print(
            f"  WARNING: could not add module item '{item['title']}' ({local_path}): {exc}\n"
            f"  The Canvas ID {stale_id!r} may be stale or belong to a different course.\n"
            f"  Re-sync '{local_path}' first, then re-sync this module."
        )
        return None, None
    # Canvas ignores published=false on create; patch it afterwards.
    warn = _set_module_item_published(module, mi, item["title"], False) if not published else None
    return mi.id, warn


# ---------------------------------------------------------------------------
# Rubrics
# ---------------------------------------------------------------------------

def _build_criteria_dict(criteria: list[dict[str, Any]]) -> dict[str, dict]:
    result: dict[str, dict] = {}
    for i, c in enumerate(criteria):
        entry: dict[str, Any] = {
            "description": c.get("description", ""),
            "points": c.get("points", 0),
        }
        if c.get("long_description"):
            entry["long_description"] = c["long_description"]
        ratings: dict[str, dict] = {}
        for j, rat in enumerate(c.get("ratings", [])):
            r_entry: dict[str, Any] = {
                "description": rat.get("description", ""),
                "points": rat.get("points", 0),
            }
            if rat.get("long_description"):
                r_entry["long_description"] = rat["long_description"]
            ratings[str(j)] = r_entry
        entry["ratings"] = ratings
        result[str(i)] = entry
    return result


def get_rubric_ids(course) -> dict[str, int]:
    """Return {title: canvas_id} for all rubrics in the course."""
    return {r.title: r.id for r in course.get_rubrics()}


def sync_rubrics(
    course, rubrics: list[dict[str, Any]]
) -> tuple[dict[str, int], list[str], list[str], list[tuple[str, str]]]:
    """Create or update rubrics (matched by title).

    Returns (id_mapping, created, updated, failed): id_mapping is
    {title: canvas_id} covering every rubric Canvas lists for the course plus
    any created here; created and updated are the titles created vs. updated
    in place this call; failed is (title, error) pairs for rubrics whose API
    call failed — a failure doesn't abort the remaining rubrics.

    "Created" means Canvas didn't list the title at sync time. That's true for
    a genuinely new rubric, but also for one that was soft-deleted on Canvas
    (Canvas soft-deletes a rubric the moment its last association is
    destroyed). A soft-deleted rubric is NOT restored by creating the same
    title again — Canvas makes a brand-new rubric and leaves the old one
    deleted but still attached to whatever assignments referenced it, so
    callers must re-associate those assignments with the new id. See
    sync._repair_rubric_associations.
    """
    existing = {r.title: r.id for r in course.get_rubrics()}
    if not rubrics:
        return existing, [], [], []
    created: list[str] = []
    updated: list[str] = []
    failed: list[tuple[str, str]] = []
    for r in rubrics:
        title = r.get("title", "")
        criteria_dict = _build_criteria_dict(r.get("criteria", []))
        rubric_params: dict[str, Any] = {"title": title, "criteria": criteria_dict}
        if "reusable" in r:
            rubric_params["reusable"] = r["reusable"]
        if "read_only" in r:
            rubric_params["read_only"] = r["read_only"]
        try:
            if title in existing:
                flat = combine_kwargs(rubric=rubric_params)
                course._requester.request(
                    "PUT",
                    f"courses/{course.id}/rubrics/{existing[title]}",
                    _kwargs=flat,
                )
                updated.append(title)
            else:
                result = course.create_rubric(
                    rubric=rubric_params,
                    rubric_association={
                        "association_type": "Course",
                        "association_id": course.id,
                        # MUST be "bookmark", not "grading". Canvas forks a
                        # rubric on edit instead of updating it in place once
                        # more than one *grading* association exists, and a
                        # course-level "grading" association counts toward that
                        # total — so a rubric on even one assignment would fork
                        # on every sync, leaving an orphan copy titled "X (1)"
                        # while the real rubric kept its old criteria.
                        # Verified against Canvas 2026-08.
                        "purpose": "bookmark",
                    },
                )
                if "rubric" in result:
                    new_id = result["rubric"].id
                    existing[title] = new_id
                    # Canvas may restore a soft-deleted rubric with stale
                    # attributes; follow up with a PUT to force them.
                    # NOTE: as of 2026-06, this does not fix read_only —
                    # Canvas still ignores the flag on re-created rubrics.
                    # See TODO.md for details.
                    if "read_only" in r or "reusable" in r:
                        flat = combine_kwargs(rubric=rubric_params)
                        course._requester.request(
                            "PUT",
                            f"courses/{course.id}/rubrics/{new_id}",
                            _kwargs=flat,
                        )
                created.append(title)
        except Exception as exc:
            failed.append((title, str(exc)))
    return existing, created, updated, failed


def associate_rubric_with_assignment(
    course, rubric_id: int, assignment_id: int, use_for_grading: bool = True
) -> None:
    """Associate a rubric with an assignment."""
    course.create_rubric_association(
        rubric_association={
            "rubric_id": rubric_id,
            "association_id": assignment_id,
            "association_type": "Assignment",
            "purpose": "grading",
            "use_for_grading": use_for_grading,
        },
    )


def remove_rubric_from_assignment(course, assignment_id: int, rubric_id: int) -> bool:
    """Delete the rubric association between a rubric and an assignment.

    Canvas has no list-associations endpoint; instead we fetch the rubric with
    include[]=associations, find the association for this assignment, and delete it.
    Returns True if an association was deleted.
    """
    rubric = course.get_rubric(rubric_id, include=["associations"])
    raw_associations = getattr(rubric, "associations", None) or []
    deleted = False
    for assoc in raw_associations:
        if isinstance(assoc, dict):
            atype = assoc.get("association_type")
            aid = assoc.get("association_id")
            assoc_id = assoc.get("id")
        else:
            atype = getattr(assoc, "association_type", None)
            aid = getattr(assoc, "association_id", None)
            assoc_id = getattr(assoc, "id", None)
        if atype == "Assignment" and aid == assignment_id and assoc_id is not None:
            ra = RubricAssociation(course._requester, {"id": assoc_id, "course_id": course.id})
            ra.delete()
            deleted = True
    return deleted
