"""Owner duplicate submissions: Mark as Duplicate (V3 F10/F11).

The owner selects two or more fixtures, from any dates and competitions, that describe
one real match. The submission needs no automatic duplicate case. It is judged against
the same evidence the same-event resolver uses, with the owner's explicit same-occurrence
confirmation standing in only for the corroboration a different kickoff or a split team
identity cannot supply:

* contradictions always block: different final scores, rounds or team categories, teams
  that have met or play apart, a reversed pairing, a team with another fixture at a
  member's kickoff, kickoffs more than ``MAX_KICKOFF_GAP`` apart, a member already
  served by a fixture outside the selection, a provider listing separate matches;
* the surviving fixture is the strongest evidence-backed member (final result, history,
  predictions, providers). An owner preference is honoured unless it would hide a final
  result, history or a verified identity.

Applying writes ``DUPLICATE_RESOLVED`` rows (version ``OwnerFixtureDuplicateV1:<request>``)
for the other members. Source rows, provider mappings, forecasts, external predictions,
settlements and history stay where they are: ``product_fixture_successors`` routes them
to the survivor, hidden finals are carried onto it and provider natives keep updating it,
so synchronization and backfill cannot recreate the duplicate. Every submission, blocked
ones included, is an append-only Resolution Center event; ``reverse`` restores exactly
what a submission replaced.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from itertools import combinations
from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.product.domain import normalize_team_name, sha256_json
from football.product.fixture_same_event import (
    _MEMBERS,
    FINAL_STATUSES,
    NAME_KEYED_PROVIDERS,
    POLICY_VERSIONS,
    QUARANTINES,
    UNSETTLED_STATUSES,
    Facts,
    Member,
    _facts,
    _round_conflict,
    _season_conflicts,
    _team_pair_conflicts,
    markers,
    member_records,
    representative,
    retry_deadlocks,
    scores_agree,
)
from football.product.resolution_cases import append_event
from football.product.resolution_errors import ResolutionError, invalid_request
from football.storage.locks import (
    FIXTURE_CROSSWALK_LOCK,
    IDENTITY_ADMISSION_LOCK,
    LockClass,
    LockRequest,
    acquire_locks,
)

POLICY = "OwnerFixtureDuplicateV1"
CASE_PREFIX = "fixture_duplicate:"
MIN_FIXTURES, MAX_FIXTURES = 2, 6
MAX_KICKOFF_GAP = timedelta(days=60)
ALIAS_PROVIDER = "owner_review"
SEARCH_LIMIT = 50
SEARCH_MAX_DAYS = 31
REASON = "Owner reported the same real match"


def _not_found(message: str) -> ResolutionError:
    return ResolutionError("case_not_found", message, 404)


def parse_fixture_ids(value: Any) -> list[UUID]:
    if not isinstance(value, list) or not MIN_FIXTURES <= len(value) <= MAX_FIXTURES:
        raise invalid_request(f"select {MIN_FIXTURES} to {MAX_FIXTURES} fixtures")
    try:
        ids = sorted({UUID(str(item)) for item in value}, key=str)
    except ValueError as error:
        raise invalid_request("fixture IDs must be UUIDs") from error
    if len(ids) != len(value):
        raise invalid_request("a fixture is selected more than once")
    return ids


def case_key(ids: Sequence[UUID]) -> str:
    return CASE_PREFIX + ".".join(item.hex for item in sorted(ids, key=str))


def _ids_from_case(key: str) -> list[UUID]:
    return [UUID(part) for part in key.removeprefix(CASE_PREFIX).split(".")]


# --------------------------------------------------------------------------- search

_SEARCH = """
SELECT f.fixture_id,f.kickoff_at,f.status,f.home_score,f.away_score,f.identity_status,
       f.round_name,c.competition_id,c.name AS competition,c.country,
       f.home_team_id,home.name AS home,f.away_team_id,away.name AS away,
       EXISTS (SELECT 1 FROM football.product_serving_fixtures s
               WHERE s.fixture_id=f.fixture_id) AS served,
       r.resolution_status,r.representative_fixture_id,
       coalesce((SELECT array_agg(DISTINCT p.code ORDER BY p.code)
                 FROM football.match_provider_mappings mm
                 JOIN football.providers p ON p.id=mm.provider_id
                 WHERE mm.match_id=f.fixture_id AND mm.valid_to IS NULL),'{}') AS providers,
       EXISTS (SELECT 1 FROM football.product_forecasts pf
               WHERE pf.fixture_id=f.fixture_id) AS has_forecasts
FROM football.product_fixtures f
JOIN football.product_competitions c ON c.competition_id=f.competition_id
JOIN football.product_teams home ON home.team_id=f.home_team_id
JOIN football.product_teams away ON away.team_id=f.away_team_id
LEFT JOIN football.fixture_identity_resolutions r
  ON r.member_fixture_id=f.fixture_id AND r.active
WHERE (%(fixture)s::uuid IS NULL OR f.fixture_id=%(fixture)s)
  AND (%(start)s::timestamptz IS NULL OR f.kickoff_at>=%(start)s)
  AND (%(end)s::timestamptz IS NULL OR f.kickoff_at<%(end)s)
  AND (%(competition)s='' OR position(lower(%(competition)s) IN lower(c.name))>0)
  /*TERMS*/
ORDER BY f.kickoff_at,f.fixture_id
LIMIT %(limit)s
"""

# Teams whose name or a stored alias contains the term.
_TEAMS = """
SELECT team_id FROM football.product_teams WHERE position(%(term)s IN lower(name))>0
UNION
SELECT team_id FROM football.product_team_aliases WHERE position(%(alias)s IN normalized_name)>0
LIMIT 2000
"""


def _day(value: Any, field: str) -> date | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise invalid_request(f"{field} must be a date")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise invalid_request(f"{field} must be YYYY-MM-DD") from error


def search(connection: Connection[Any], query: dict[str, Any]) -> dict[str, Any]:
    """Fixtures by team name or alias, competition, date range or fixture ID."""
    if not isinstance(query, dict) or set(query) - {"q", "competition", "from", "to"}:
        raise invalid_request("unsupported search fields")
    text = str(query.get("q") or "").strip()
    competition = str(query.get("competition") or "").strip()
    if len(text) > 120 or len(competition) > 120:
        raise invalid_request("search text is limited to 120 characters")
    start, end = _day(query.get("from"), "from"), _day(query.get("to"), "to")
    fixture: UUID | None = None
    try:
        fixture = UUID(text)
        text = ""
    except ValueError:
        pass
    if start and end and end < start:
        raise invalid_request("the end date is before the start date")
    if (
        fixture is None
        and len(text) < 2
        and not (start and end and (end - start).days <= SEARCH_MAX_DAYS)
    ):
        raise invalid_request(
            "enter a team, alias or fixture ID, or a date range of at most 31 days"
        )
    params: dict[str, Any] = {
        "fixture": fixture,
        "start": datetime.combine(start, datetime.min.time(), UTC) if start else None,
        "end": datetime.combine(end + timedelta(days=1), datetime.min.time(), UTC) if end else None,
        "competition": competition,
        "limit": SEARCH_LIMIT + 1,
    }
    clauses = []
    for index, term in enumerate(text.lower().split()[:4]):
        teams = [
            row[0]
            for row in connection.execute(
                _TEAMS, {"term": term, "alias": normalize_team_name(term) or term}
            )
        ]
        params[f"t{index}"] = teams
        clauses.append(
            f"AND (f.home_team_id=ANY(%(t{index})s::uuid[]) "
            f"OR f.away_team_id=ANY(%(t{index})s::uuid[]))"
        )
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_SEARCH.replace("/*TERMS*/", "\n  ".join(clauses)), params)
        items = [_listing(row) for row in rows.fetchall()]
    return {"items": items[:SEARCH_LIMIT], "truncated": len(items) > SEARCH_LIMIT}


def _listing(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "fixture_id": str(row["fixture_id"]),
        "kickoff_at": row["kickoff_at"].isoformat(),
        "status": row["status"],
        "score": None if row["home_score"] is None else [row["home_score"], row["away_score"]],
        "identity_status": row["identity_status"],
        "round": row["round_name"],
        "competition": {
            "id": str(row["competition_id"]),
            "name": row["competition"],
            "country": row["country"],
        },
        "home": {"id": str(row["home_team_id"]), "name": row["home"]},
        "away": {"id": str(row["away_team_id"]), "name": row["away"]},
        "served": row["served"],
        "resolution_status": row["resolution_status"],
        "representative_fixture_id": str(row["representative_fixture_id"])
        if row["representative_fixture_id"]
        else None,
        "providers": list(row["providers"]),
        "has_forecasts": row["has_forecasts"],
    }


# ----------------------------------------------------------------------- assessment

_SUPPORT = """
SELECT f.fixture_id,
       EXISTS (SELECT 1 FROM football.product_serving_fixtures s
               WHERE s.fixture_id=f.fixture_id) AS served,
       f.identity_status<>'PROVISIONAL' OR EXISTS (
           SELECT 1 FROM football.match_provider_mappings mm
           WHERE mm.match_id=f.fixture_id AND mm.valid_to IS NULL) AS servable,
       (SELECT count(*) FROM football.product_forecasts pf
        WHERE pf.fixture_id=f.fixture_id) AS forecasts,
       coalesce((SELECT jsonb_agg(jsonb_build_object('provider',p.code,
                                                     'provider_match_id',mm.provider_match_id)
                                  ORDER BY p.code,mm.provider_match_id)
                 FROM football.match_provider_mappings mm
                 JOIN football.providers p ON p.id=mm.provider_id
                 WHERE mm.match_id=f.fixture_id AND mm.valid_to IS NULL),'[]') AS mappings,
       r.canonical_real_fixture_id,r.resolution_version
FROM football.product_fixtures f
LEFT JOIN football.fixture_identity_resolutions r
  ON r.member_fixture_id=f.fixture_id AND r.active
WHERE f.fixture_id=ANY(%s::uuid[])
"""


def load_members(connection: Connection[Any], ids: Sequence[UUID]) -> dict[UUID, Member]:
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_MEMBERS, (list(POLICY_VERSIONS), list(ids))).fetchall()
    return {
        row["fixture_id"]: Member(
            **{
                **row,
                "providers": tuple(row["providers"]),
                "external_prediction_ids": tuple(row["external_prediction_ids"]),
            }
        )
        for row in rows
    }


def _support(connection: Connection[Any], ids: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    with connection.cursor(row_factory=dict_row) as cursor:
        return {row["fixture_id"]: row for row in cursor.execute(_SUPPORT, (list(ids),))}


def _blockers(members: Sequence[Member], facts: Facts) -> list[str]:
    """Contradictions no owner confirmation can override."""
    reasons = list(_season_conflicts(members))
    kickoffs = [member.kickoff_at for member in members]
    if max(kickoffs) - min(kickoffs) > MAX_KICKOFF_GAP:
        reasons.append("KICKOFFS_MORE_THAN_60_DAYS_APART")
    if _round_conflict(members):
        reasons.append("ROUND_CONFLICT")
    reasons += _team_blockers(members, facts) + _pair_blockers(members)
    reasons += _placement_blockers(members, facts)
    return sorted(set(reasons))


def _team_blockers(members: Sequence[Member], facts: Facts) -> list[str]:
    reasons: list[str] = []
    for side in ("home", "away"):
        if len({markers(member, side) for member in members}) > 1:
            reasons.append("TEAM_CATEGORY_MARKERS_DISAGREE")
        teams: dict[UUID, list[Member]] = {}
        for member in members:
            teams.setdefault(getattr(member, side + "_team_id"), []).append(member)
        for left, right in combinations(sorted(teams, key=str), 2):
            reasons.extend(
                _team_pair_conflicts(facts, side, (left, teams[left]), (right, teams[right]))
            )
    return reasons


def _pair_blockers(members: Sequence[Member]) -> list[str]:
    reasons: list[str] = []
    for left, right in combinations(members, 2):
        if not scores_agree(left, right):
            reasons.append("SCORE_CONFLICT")
        if (left.home_team_id, left.away_team_id) == (right.away_team_id, right.home_team_id):
            reasons.append("REVERSED_PAIRING_IS_ANOTHER_MEETING")
        shared = (set(left.providers) & set(right.providers)) - NAME_KEYED_PROVIDERS
        if shared and (
            left.competition_id != right.competition_id
            or abs(left.kickoff_at - right.kickoff_at) > timedelta(days=7)
        ):
            reasons.append("PROVIDER_LISTS_SEPARATE_MATCHES")
    return reasons


def _placement_blockers(members: Sequence[Member], facts: Facts) -> list[str]:
    """Another fixture of a member's team at its kickoff, or a member served elsewhere."""
    reasons: list[str] = []
    ids = {member.fixture_id for member in members}
    for member in members:
        for team in (member.home_team_id, member.away_team_id):
            # Name the other fixture: a third copy belongs in the selection.
            reasons.extend(
                f"TEAM_PLAYS_ANOTHER_FIXTURE_AT_KICKOFF:{other}"
                for other in facts.elsewhere.get((team, member.kickoff_at), set()) - ids
            )
        if member.resolution_status == "DUPLICATE_RESOLVED" and (
            member.representative_fixture_id not in ids
            and member.representative_fixture_id != member.fixture_id
        ):
            reasons.append(
                f"ALREADY_SERVED_BY_FIXTURE_OUTSIDE_SELECTION:{member.representative_fixture_id}"
            )
    return reasons


def _warnings(members: Sequence[Member]) -> list[str]:
    """Differences the owner's same-occurrence confirmation accepts."""
    checks = {
        "DIFFERENT_KICKOFFS": len({m.kickoff_at for m in members}) > 1,
        "DIFFERENT_COMPETITIONS": len({m.competition_id for m in members}) > 1,
        "SPLIT_TEAM_IDENTITY": len({m.home_team_id for m in members}) > 1
        or len({m.away_team_id for m in members}) > 1,
        "DATE_ONLY_KICKOFF": any(m.kickoff_precision != "EXACT" for m in members),
        "UNSETTLED_FIXTURE_STATUS": any(m.status in UNSETTLED_STATUSES for m in members),
        "EXISTING_QUARANTINE": any(m.resolution_status in QUARANTINES for m in members),
        "PREVIOUSLY_REVERSED_DECISION": any(m.reversed for m in members),
        "NO_VERIFIED_MEMBER": not any(m.identity_status == "VERIFIED" for m in members),
    }
    return [reason for reason, applies in checks.items() if applies]


def _survivor_blockers(
    chosen: Member, members: Sequence[Member], support: dict[UUID, dict[str, Any]]
) -> list[str]:
    others = [member for member in members if member is not chosen]
    reasons: list[str] = []
    if not support[chosen.fixture_id]["servable"]:
        reasons.append("SURVIVOR_CANNOT_BE_SERVED")
    if chosen.status not in FINAL_STATUSES and any(m.status in FINAL_STATUSES for m in others):
        reasons.append("SURVIVOR_LACKS_FINAL_RESULT")
    if not chosen.has_history and any(m.has_history for m in others):
        reasons.append("SURVIVOR_LACKS_HISTORY")
    if chosen.identity_status != "VERIFIED" and any(
        m.identity_status == "VERIFIED" for m in others
    ):
        reasons.append("SURVIVOR_NOT_VERIFIED")
    return reasons


def assess(
    connection: Connection[Any], ids: Sequence[UUID], preferred: UUID | None = None
) -> dict[str, Any]:
    """The comparison, recommendation and verdict the owner reviews before submitting."""
    found = load_members(connection, ids)
    missing = [str(item) for item in ids if item not in found]
    if missing:
        raise _not_found("fixtures no longer exist: " + ", ".join(missing))
    if preferred is not None and preferred not in found:
        raise invalid_request("the preferred survivor must be one of the selected fixtures")
    members = [found[item] for item in ids]
    support = _support(connection, ids)
    facts = _facts(connection, [members])
    recommended = representative(members)
    chosen = found[preferred] if preferred is not None else recommended
    blockers = _blockers(members, facts)
    survivor_blockers = _survivor_blockers(chosen, members, support)
    resolved = all(
        member.fixture_id == chosen.fixture_id
        or (
            member.resolution_status == "DUPLICATE_RESOLVED"
            and member.representative_fixture_id == chosen.fixture_id
        )
        for member in members
    )
    status = (
        "ALREADY_RESOLVED"
        if resolved and support[chosen.fixture_id]["served"]
        else "BLOCKED"
        if blockers or survivor_blockers
        else "QUALIFIED"
    )
    records = member_records(members)
    for record, member in zip(records, members, strict=True):
        extra = support[member.fixture_id]
        record.update(
            competition=member.competition,
            kickoff_at=member.kickoff_at.isoformat(),
            has_history=member.has_history,
            served=extra["served"],
            forecasts=extra["forecasts"],
            mappings=extra["mappings"],
            resolution_status=member.resolution_status,
            resolution_version=extra["resolution_version"],
            representative_fixture_id=str(member.representative_fixture_id)
            if member.representative_fixture_id
            else None,
        )
    assessment = {
        "policy_version": POLICY,
        "case_key": case_key(ids),
        "fixture_ids": [str(item) for item in ids],
        "status": status,
        "recommended_survivor_id": str(recommended.fixture_id),
        "survivor_id": str(chosen.fixture_id),
        "preferred_survivor_id": str(preferred) if preferred else None,
        "blockers": blockers + survivor_blockers,
        "warnings": _warnings(members),
        "members": records,
    }
    assessment["evidence_version"] = sha256_json(assessment)
    return assessment


def preview(connection: Connection[Any], request: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(request, dict) or set(request) - {"fixture_ids", "preferred_fixture_id"}:
        raise invalid_request("unsupported preview fields")
    ids = parse_fixture_ids(request.get("fixture_ids"))
    preferred = _optional_uuid(request.get("preferred_fixture_id"))
    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    return assess(connection, ids, preferred)


def _optional_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except ValueError as error:
        raise invalid_request("the preferred survivor must be a fixture ID") from error


# --------------------------------------------------------------------------- submit

SUBMIT_FIELDS = {
    "fixture_ids",
    "preferred_fixture_id",
    "reason",
    "evidence_version",
    "request_id",
    "confirm_same_occurrence",
}


def _validate_owner(actor: Any) -> str:
    if not isinstance(actor, str) or not re.fullmatch(r"owner:[a-f0-9]{16}", actor):
        raise invalid_request("authenticated owner identity is required")
    return actor


def _request_id(value: Any) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError as error:
        raise invalid_request("a request ID is required") from error


def _reason(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 2000:
        raise invalid_request("a reason is required (maximum 2000 characters)")
    return value.strip()


def _replayed(connection: Connection[Any], request_id: str, digest: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT request_sha256,detail FROM football.resolution_review_events WHERE request_id=%s",
        (request_id,),
    ).fetchone()
    if row is None:
        return None
    if row[0] != digest:
        raise invalid_request("request ID is already bound to a different submission")
    return cast(dict[str, Any], {**row[1], "replayed": True})


def submit(connection: Connection[Any], request: dict[str, Any], actor: str) -> dict[str, Any]:
    """Re-assess under the identity locks, then consolidate or record the blockers."""
    actor = _validate_owner(actor)
    if not isinstance(request, dict) or set(request) - SUBMIT_FIELDS:
        raise invalid_request("unsupported submission fields")
    ids = parse_fixture_ids(request.get("fixture_ids"))
    preferred = _optional_uuid(request.get("preferred_fixture_id"))
    reason = _reason(request.get("reason"))
    request_id = _request_id(request.get("request_id"))
    if request.get("confirm_same_occurrence") is not True:
        raise invalid_request("confirm that the selected fixtures are the same real match")
    version = request.get("evidence_version")
    if not isinstance(version, str) or not re.fullmatch(r"[a-f0-9]{64}", version):
        raise invalid_request("preview evidence version is required")
    digest = sha256_json({"request": request, "actor": actor})
    if previous := _replayed(connection, request_id, digest):
        return previous
    key = case_key(ids)
    with connection.transaction():
        acquire_locks(connection, (LockRequest(LockClass.CONTROL, "resolution:" + key),))
        if previous := _replayed(connection, request_id, digest):
            return previous
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        current = assess(connection, ids, preferred)
        if current["evidence_version"] != version:
            raise ValueError("the fixtures changed since the preview; preview again")
        event = {
            "request_id": request_id,
            "case_key": key,
            "reason": reason,
            "evidence_version": version,
        }
        if current["status"] != "QUALIFIED":
            outcome = {
                "status": current["status"],
                "survivor_id": current["survivor_id"],
                "blockers": current["blockers"],
                "assessment": current,
                "recorded_at": datetime.now(UTC).isoformat(),
            }
            action = "REQUEST_EVIDENCE" if current["status"] == "BLOCKED" else "REVALIDATE"
            append_event(connection, {**event, "action": action}, actor, digest, outcome)
            return outcome
        outcome = retry_deadlocks(connection, lambda: _consolidate(connection, current, request_id))
        outcome["assessment"] = current
        append_event(connection, {**event, "action": "RESOLVE_DUPLICATE"}, actor, digest, outcome)
        return outcome


def _consolidate(
    connection: Connection[Any], assessment: dict[str, Any], request_id: str
) -> dict[str, Any]:
    survivor = UUID(assessment["survivor_id"])
    members = {UUID(record["fixture_id"]): record for record in assessment["members"]}
    version = f"{POLICY}:{request_id}"
    evidence = {
        "policy_version": POLICY,
        "request_id": request_id,
        "case_key": assessment["case_key"],
        "survivor_id": str(survivor),
        "warnings_confirmed_by_owner": assessment["warnings"],
        "members": assessment["members"],
    }
    competition = connection.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s", (survivor,)
    ).fetchone()
    assert competition is not None
    superseded = [
        {
            "canonical_real_fixture_id": str(row[0]),
            "member_fixture_id": str(row[1]),
            "resolution_version": row[2],
            "resolution_status": row[3],
        }
        for row in connection.execute(
            """UPDATE football.fixture_identity_resolutions SET active=false
               WHERE active AND member_fixture_id=ANY(%s::uuid[])
                 AND NOT (member_fixture_id<>%s AND resolution_status='DUPLICATE_RESOLVED'
                          AND representative_fixture_id=%s)
                 AND NOT (member_fixture_id=%s AND resolution_status='UNIQUE')
               RETURNING canonical_real_fixture_id,member_fixture_id,resolution_version,
                         resolution_status""",
            (list(members), survivor, survivor, survivor),
        )
    ]
    hidden = []
    for member in sorted(members, key=str):
        if member == survivor:
            continue
        row = connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,active,created_at)
               SELECT %s,%s,%s,'DUPLICATE_RESOLVED',%s,%s,%s,%s,%s,true,clock_timestamp()
               WHERE NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions
                                 WHERE member_fixture_id=%s AND active)
               RETURNING 1""",
            (
                survivor,
                member,
                survivor,
                competition[0],
                REASON,
                Jsonb(evidence),
                sha256_json(evidence),
                version,
                member,
            ),
        ).fetchone()
        already = members[member]["resolution_status"] == "DUPLICATE_RESOLVED" and members[member][
            "representative_fixture_id"
        ] == str(survivor)
        if row is None and not already:
            raise ValueError(f"fixture {member} could not be consolidated; nothing was changed")
        hidden.append(str(member))
    if not connection.execute(
        "SELECT 1 FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active",
        (survivor,),
    ).fetchone():
        connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,active,created_at)
               VALUES (%s,%s,%s,'UNIQUE',%s,%s,%s,%s,%s,true,clock_timestamp())""",
            (
                survivor,
                survivor,
                survivor,
                competition[0],
                REASON,
                Jsonb(evidence),
                sha256_json(evidence),
                version,
            ),
        )
    aliases = _record_aliases(connection, assessment, survivor)
    finals = _consolidate_finals(connection, survivor)
    verification = verify(connection, survivor, [UUID(item) for item in hidden])
    if verification["status"] != "VERIFIED":
        raise ValueError("consolidation did not verify: " + ", ".join(verification["failures"]))
    return {
        "status": "CONSOLIDATED",
        "survivor_id": str(survivor),
        "hidden_fixture_ids": hidden,
        "superseded_resolutions": superseded,
        "aliases": aliases,
        "finals": finals,
        "preserved": {
            "forecasts": sum(int(r["forecasts"]) for r in assessment["members"]),
            "external_predictions": sum(
                len(r["external_prediction_ids"]) for r in assessment["members"]
            ),
            "provider_mappings": sum(len(r["mappings"]) for r in assessment["members"]),
        },
        "verification": verification,
        "blockers": [],
        "recorded_at": datetime.now(UTC).isoformat(),
    }


def _record_aliases(
    connection: Connection[Any], assessment: dict[str, Any], survivor: UUID
) -> list[dict[str, str]]:
    """Store the other members' team names as aliases of the survivor's teams."""
    chosen = next(r for r in assessment["members"] if r["fixture_id"] == str(survivor))
    written = []
    for record in assessment["members"]:
        for side in ("home", "away"):
            team, name = record[side + "_team_id"], record[side]
            target = chosen[side + "_team_id"]
            normalized = normalize_team_name(name)
            if team == target or not normalized:
                continue
            row = connection.execute(
                """INSERT INTO football.product_team_aliases
                       (provider_code,provider_team_id,normalized_name,team_id)
                   VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING provider_team_id""",
                (ALIAS_PROVIDER, team, normalized, target),
            ).fetchone()
            if row is not None:
                written.append({"team_id": target, "alias_of": team, "name": normalized})
    return written


def _consolidate_finals(connection: Connection[Any], survivor: UUID) -> list[dict[str, Any]]:
    if not _successors_ready(connection):
        return []
    from football.product.fixture_lineage import consolidate_hidden_finals

    return consolidate_hidden_finals(connection, fixture_ids=[survivor])


def _successors_ready(connection: Connection[Any]) -> bool:
    row = connection.execute("SELECT to_regclass('football.product_fixture_successors')").fetchone()
    return bool(row and row[0])


def verify(connection: Connection[Any], survivor: UUID, hidden: Sequence[UUID]) -> dict[str, Any]:
    """Independent read-back: the survivor serves, every member routes to it."""
    failures = []
    served = {
        row[0]
        for row in connection.execute(
            "SELECT fixture_id FROM football.product_serving_fixtures "
            "WHERE fixture_id=ANY(%s::uuid[])",
            ([survivor, *hidden],),
        )
    }
    if survivor not in served:
        failures.append("SURVIVOR_NOT_SERVED")
    if served - {survivor}:
        failures.append("DUPLICATE_STILL_SERVED")
    if _successors_ready(connection) and hidden:
        routed = {
            row[0]
            for row in connection.execute(
                "SELECT member_fixture_id FROM football.product_fixture_successors "
                "WHERE member_fixture_id=ANY(%s::uuid[]) AND successor_fixture_id=%s",
                (list(hidden), survivor),
            )
        }
        if set(hidden) - routed:
            failures.append("PREDICTION_LINEAGE_NOT_ROUTED")
    return {"status": "VERIFIED" if not failures else "FAILED", "failures": failures}


# -------------------------------------------------------------------------- reverse

REVERSE_FIELDS = {"submission_request_id", "reason", "request_id"}


def reverse(connection: Connection[Any], request: dict[str, Any], actor: str) -> dict[str, Any]:
    """Governed reversal: restore exactly what one consolidation replaced."""
    actor = _validate_owner(actor)
    if not isinstance(request, dict) or set(request) - REVERSE_FIELDS:
        raise invalid_request("unsupported reversal fields")
    original = _request_id(request.get("submission_request_id"))
    reason = _reason(request.get("reason"))
    request_id = _request_id(request.get("request_id"))
    digest = sha256_json({"request": request, "actor": actor})
    if previous := _replayed(connection, request_id, digest):
        return previous
    row = connection.execute(
        """SELECT case_key,action,detail FROM football.resolution_review_events
           WHERE request_id=%s AND case_key LIKE 'fixture_duplicate:%%'""",
        (original,),
    ).fetchone()
    if row is None or row[1] != "RESOLVE_DUPLICATE":
        raise _not_found("no consolidated duplicate submission has that request ID")
    key, detail = row[0], row[2]
    with connection.transaction():
        acquire_locks(connection, (LockRequest(LockClass.CONTROL, "resolution:" + key),))
        if previous := _replayed(connection, request_id, digest):
            return previous
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))

        def work() -> dict[str, Any]:
            removed = [
                str(item[0])
                for item in connection.execute(
                    """UPDATE football.fixture_identity_resolutions SET active=false
                       WHERE active AND resolution_version=%s RETURNING member_fixture_id""",
                    (f"{POLICY}:{original}",),
                )
            ]
            if not removed:
                raise ValueError("this submission is already reversed or was superseded")
            restored = 0
            for item in detail.get("superseded_resolutions", []):
                restored += connection.execute(
                    """UPDATE football.fixture_identity_resolutions r SET active=true
                       WHERE canonical_real_fixture_id=%s AND member_fixture_id=%s
                         AND resolution_version=%s AND NOT active
                         AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions a
                                         WHERE a.member_fixture_id=r.member_fixture_id
                                           AND a.active)""",
                    (
                        item["canonical_real_fixture_id"],
                        item["member_fixture_id"],
                        item["resolution_version"],
                    ),
                ).rowcount
            aliases = 0
            for alias in detail.get("aliases", []):
                aliases += connection.execute(
                    """DELETE FROM football.product_team_aliases
                       WHERE provider_code=%s AND provider_team_id=%s AND team_id=%s""",
                    (ALIAS_PROVIDER, alias["alias_of"], alias["team_id"]),
                ).rowcount
            return {
                "status": "REVERSED",
                "reverses_request_id": original,
                "deactivated_members": removed,
                "restored_resolutions": restored,
                "removed_aliases": aliases,
                "recorded_at": datetime.now(UTC).isoformat(),
            }

        outcome = retry_deadlocks(connection, work)
        append_event(
            connection,
            {
                "request_id": request_id,
                "case_key": key,
                "action": "CORRECT",
                "reason": reason,
                "evidence_version": sha256_json(outcome),
            },
            actor,
            digest,
            outcome,
        )
        return outcome


# --------------------------------------------------------------------------- status

_EVENTS = """
SELECT request_id,case_key,action,actor,reason,detail,recorded_at
FROM football.resolution_review_events
WHERE case_key LIKE 'fixture_duplicate:%%' /*FILTER*/
ORDER BY recorded_at DESC LIMIT %s
"""


def submissions(connection: Connection[Any], query: dict[str, Any]) -> dict[str, Any]:
    """Recent submissions, or one by request ID, with each member's current state."""
    if not isinstance(query, dict) or set(query) - {"request_id", "fixture_id"}:
        raise invalid_request("unsupported status fields")
    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    params: list[Any] = []
    sql = _EVENTS
    if query.get("request_id"):
        sql = sql.replace("/*FILTER*/", "AND request_id=%s")
        params.append(_request_id(query["request_id"]))
    elif query.get("fixture_id"):
        fixture = _optional_uuid(query["fixture_id"])
        assert fixture is not None
        sql = sql.replace("/*FILTER*/", "AND position(%s IN case_key)>0")
        params.append(fixture.hex)
    params.append(20)
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(sql, params).fetchall()
    reversed_ids = {
        row["detail"].get("reverses_request_id") for row in rows if row["action"] == "CORRECT"
    }
    items = []
    for row in rows:
        detail = row["detail"]
        ids = _ids_from_case(row["case_key"])
        state = {
            str(r[0]): {
                "served": r[1],
                "resolution_status": r[2],
                "representative_fixture_id": str(r[3]) if r[3] else None,
            }
            for r in connection.execute(
                """SELECT f.fixture_id,
                          EXISTS (SELECT 1 FROM football.product_serving_fixtures s
                                  WHERE s.fixture_id=f.fixture_id),
                          r.resolution_status,r.representative_fixture_id
                   FROM football.product_fixtures f
                   LEFT JOIN football.fixture_identity_resolutions r
                     ON r.member_fixture_id=f.fixture_id AND r.active
                   WHERE f.fixture_id=ANY(%s::uuid[])""",
                (ids,),
            )
        }
        status = detail.get("status")
        if status == "CONSOLIDATED" and str(row["request_id"]) in reversed_ids:
            status = "REVERSED"
        items.append(
            {
                "request_id": str(row["request_id"]),
                "case_key": row["case_key"],
                "action": row["action"],
                "reason": row["reason"],
                "recorded_at": row["recorded_at"].isoformat(),
                "status": status,
                "survivor_id": detail.get("survivor_id"),
                "hidden_fixture_ids": detail.get("hidden_fixture_ids", []),
                "blockers": detail.get("blockers", []),
                "preserved": detail.get("preserved"),
                "aliases": detail.get("aliases", []),
                "finals": detail.get("finals", []),
                "reverses_request_id": detail.get("reverses_request_id"),
                "fixtures": state,
            }
        )
    return {"items": items}
