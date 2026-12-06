"""Owner duplicate submissions: Mark as Duplicate (V3 F10/F11).

The owner selects two to twelve fixtures, from any dates and competitions, that
describe one real match; no automatic duplicate case is needed. The backend follows
the ties the existing reconciliation records (a member's served fixture, copies with
both teams at a member's kickoff, same-event clusters) to at most ``CLUSTER_LIMIT``
members, adding a fixture only when it adds no contradiction.

The owner's confirmation never stands in for occurrence evidence. Every member must
be tied to the others by the same slot (same or schedule-corroborated teams), the
same numbered round of one competition root, or proof the match moved (a provider
native observed at the other kickoff, or the reschedule rule pairing the copies).
Kickoffs more than 60 days apart need that proof; beyond 150 days only the
provider's own move counts. Contradictions always block: different final scores,
rounds, seasons, competition roots or team categories, teams that have met or play
apart, a reversed pairing, another meeting of the same teams between the kickoffs,
a team with another fixture at a member's kickoff, a member served by a fixture
outside the cluster, a provider listing separate matches.

Applying writes ``DUPLICATE_RESOLVED`` rows (version ``OwnerFixtureDuplicateV1:<request>``).
Source rows, mappings, forecasts, external predictions, settlements and history stay
where they are: ``product_fixture_successors`` routes them to the survivor, hidden
finals are carried onto it, provider natives keep updating it and the live view reads
the hidden copies' events and statistics, so synchronization cannot recreate the
duplicate. Names become owner aliases only for schedule-corroborated teams. Each
hidden record is closed in the cleanup ledger with ``CONSOLIDATED_DUPLICATE_V1`` and
its ``retention`` at that moment: a record that append-only evidence or published
predictions refer to is kept for now, because deleting it would destroy them; the
governed cleanup (#883) reassesses it. Every submission is an
append-only Resolution Center event; ``reverse`` restores exactly what one changed."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import combinations
from typing import Any, cast
from uuid import UUID

from psycopg import Connection, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.product.domain import normalize_team_name, sha256_json
from football.product.fixture_reschedule import assess as reschedule_assess
from football.product.fixture_same_event import (
    _MEMBERS,
    CORROBORATED,
    FINAL_STATUSES,
    IDENTICAL,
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
    clusters,
    corroborated,
    markers,
    member_records,
    representative,
    retry_deadlocks,
    same_event_edges,
    scores_agree,
    side_link,
)
from football.product.resolution_cases import append_event
from football.product.resolution_dispositions import fixture_reconstruction, record_disposition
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
MIN_FIXTURES, MAX_FIXTURES = 2, 12
# Members the backend may add by following ties from the selection, and how many
# rounds of ties it follows.
CLUSTER_LIMIT, CLUSTER_ROUNDS = 48, 6
# Kickoffs further apart need proof that the match moved (a provider native observed
# at the other kickoff, or the reschedule rule pairing the copies); beyond the reschedule
# rule's span no proof suffices.
UNPROVEN_KICKOFF_GAP = timedelta(days=60)
MAX_KICKOFF_GAP = timedelta(days=150)
CLEANUP_RULE = "CONSOLIDATED_DUPLICATE_V1"
REOPEN_RULE = "NEW_EVIDENCE_REOPEN_V1"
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
    """One Resolution Center case per exact cluster; members are listed in event details."""
    return CASE_PREFIX + sha256_json(sorted(str(item) for item in ids))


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
       football.product_competition_root(f.competition_id) AS competition_root,
       m.season_id,
       r.canonical_real_fixture_id,r.resolution_version
FROM football.product_fixtures f
JOIN football.matches m ON m.id=f.fixture_id
LEFT JOIN football.fixture_identity_resolutions r
  ON r.member_fixture_id=f.fixture_id AND r.active
WHERE f.fixture_id=ANY(%s::uuid[])
"""

# A provider native of one member observed at another member's kickoff: the provider
# moved the match, so the kickoff difference is a verified reschedule.
_NATIVE_MOVES = """
SELECT DISTINCT mm.match_id,o.kickoff_at
FROM football.match_provider_mappings mm
JOIN football.providers p ON p.id=mm.provider_id
JOIN football.product_provider_fixture_observations o
  ON o.provider_code=p.code AND o.provider_match_id=mm.provider_match_id
WHERE mm.match_id=ANY(%s::uuid[]) AND o.kickoff_at=ANY(%s::timestamptz[])
"""

# Other served meetings of the same orientation between two members' kickoffs.
_MEETINGS_BETWEEN = """
SELECT DISTINCT f.fixture_id FROM football.product_serving_fixtures f
WHERE (f.home_team_id,f.away_team_id) IN (SELECT * FROM unnest(%s::uuid[],%s::uuid[]))
  AND f.kickoff_at>%s AND f.kickoff_at<%s AND f.fixture_id<>ALL(%s::uuid[])
"""

# Fixtures the backend already ties to the selection: the fixture a member is served
# through, and other copies with both team IDs of a member at its kickoff.
_TIED = """
SELECT r.representative_fixture_id,'SERVES_SELECTED_FIXTURE'
FROM football.fixture_identity_resolutions r
WHERE r.member_fixture_id=ANY(%(ids)s::uuid[]) AND r.active
  AND r.resolution_status='DUPLICATE_RESOLVED' AND r.representative_fixture_id<>r.member_fixture_id
UNION
SELECT other.fixture_id,'SAME_TEAMS_AND_KICKOFF'
FROM football.product_fixtures f
JOIN football.product_fixtures other
  ON other.kickoff_at=f.kickoff_at AND other.home_team_id=f.home_team_id
 AND other.away_team_id=f.away_team_id AND other.fixture_id<>f.fixture_id
WHERE f.fixture_id=ANY(%(ids)s::uuid[])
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


def _candidates(connection: Connection[Any], ids: Sequence[UUID]) -> dict[UUID, str]:
    """Fixtures the existing reconciliation backend ties to the selection."""
    found: dict[UUID, str] = {}
    for fixture, reason in connection.execute(_TIED, {"ids": list(ids)}):
        found.setdefault(fixture, reason)
    for group in clusters(same_event_edges(connection, fixture_ids=list(ids))):
        if set(group) & set(ids):
            for fixture in group:
                found.setdefault(fixture, "SAME_EVENT_CLUSTER")
    return {fixture: reason for fixture, reason in found.items() if fixture not in set(ids)}


@dataclass
class Evidence:
    """The members of one candidate cluster and the facts judged about them."""

    members: list[Member]
    support: dict[UUID, dict[str, Any]]
    facts: Facts
    moved: set[tuple[UUID, datetime]]
    meetings: set[UUID]
    reschedules: dict[UUID, UUID]


def _evidence(connection: Connection[Any], ids: Sequence[UUID]) -> Evidence:
    found = load_members(connection, ids)
    missing = [str(item) for item in ids if item not in found]
    if missing:
        raise _not_found("fixtures no longer exist: " + ", ".join(missing))
    members = [found[item] for item in ids]
    kickoffs = sorted({member.kickoff_at for member in members})
    moved: set[tuple[UUID, datetime]] = set()
    meetings: set[UUID] = set()
    reschedules: dict[UUID, UUID] = {}
    if len(kickoffs) > 1:
        moved = {
            (row[0], row[1]) for row in connection.execute(_NATIVE_MOVES, (list(ids), kickoffs))
        }
        orientations = sorted({(m.home_team_id, m.away_team_id) for m in members}, key=str)
        meetings = {
            row[0]
            for row in connection.execute(
                _MEETINGS_BETWEEN,
                (
                    [pair[0] for pair in orientations],
                    [pair[1] for pair in orientations],
                    kickoffs[0],
                    kickoffs[-1],
                    list(ids),
                ),
            )
        }
        unfinished = [m.fixture_id for m in members if m.status not in FINAL_STATUSES]
        if unfinished:
            reschedules = {
                decision.member: decision.representative
                for decision in reschedule_assess(connection, fixture_ids=unfinished)
                if decision.representative is not None
            }
    return Evidence(
        members, _support(connection, ids), _facts(connection, [members]), moved, meetings,
        reschedules,
    )  # fmt: skip


def _pair_proofs(evidence: Evidence, left: Member, right: Member) -> set[str]:
    """Evidence that two members record one occurrence, beyond being close in time.

    The same slot needs each side to be the same team or a schedule-corroborated one;
    the same numbered round of one competition root needs the same, or a shared slot;
    a provider native observed at the other kickoff, or the reschedule rule pairing
    the copies, proves the match moved.
    """
    proofs = set()
    sides = all(
        side_link(evidence.facts, left, right, side) in (IDENTICAL, CORROBORATED)
        for side in ("home", "away")
    )
    same_slot = left.kickoff_at == right.kickoff_at
    if same_slot and sides:
        proofs.add("SAME_SLOT")
    root = evidence.support[left.fixture_id]["competition_root"]
    # Only a numbered round names one meeting: "Regular Season" or "Final" alone can
    # repeat an orientation (leagues with more than two meetings, replays).
    if (
        left.round_name
        and re.search(r"\d", left.round_name)
        and left.round_name == right.round_name
        and root == evidence.support[right.fixture_id]["competition_root"]
        and (sides or same_slot)
    ):
        proofs.add("SAME_ROUND")
    if (left.fixture_id, right.kickoff_at) in evidence.moved or (
        right.fixture_id,
        left.kickoff_at,
    ) in evidence.moved:
        proofs.add("PROVIDER_MOVED_THE_MATCH")
    if evidence.reschedules.get(left.fixture_id) == right.fixture_id or (
        evidence.reschedules.get(right.fixture_id) == left.fixture_id
    ):
        proofs.add("RESCHEDULE_RULE")
    return proofs


def _kickoff_proof(evidence: Evidence) -> tuple[list[str], list[str]]:
    """Blockers and proofs: every member must be tied to the others by occurrence evidence."""
    members = evidence.members
    proofs: set[str] = set()
    edges = []
    for left, right in combinations(members, 2):
        found = _pair_proofs(evidence, left, right)
        proofs |= found
        if found:
            edges.append((left.fixture_id, right.fixture_id))
    blockers = []
    linked = clusters(edges)
    if len(members) > 1 and not any(len(group) == len(members) for group in linked):
        blockers.append("OCCURRENCE_UNPROVEN")
    first = min(member.kickoff_at for member in members)
    last = max(member.kickoff_at for member in members)
    ids = {member.fixture_id for member in members}
    blockers += [f"ANOTHER_MEETING_BETWEEN_KICKOFFS:{item}" for item in evidence.meetings - ids]
    moved = "PROVIDER_MOVED_THE_MATCH" in proofs
    if last - first > MAX_KICKOFF_GAP and not moved:
        # Beyond the reschedule rule's span only the provider's own move is proof.
        blockers.append("KICKOFFS_MORE_THAN_150_DAYS_APART")
    elif last - first > UNPROVEN_KICKOFF_GAP and not (moved or "RESCHEDULE_RULE" in proofs):
        blockers.append("KICKOFF_DIFFERENCE_UNPROVEN")
    if "KICKOFF_DIFFERENCE_UNPROVEN" in blockers or "KICKOFFS_MORE_THAN_150_DAYS_APART" in blockers:
        blockers = [item for item in blockers if item != "OCCURRENCE_UNPROVEN"]
    return blockers, sorted(proofs - {"SAME_SLOT"})


def _blockers(evidence: Evidence) -> list[str]:
    """Contradictions no owner confirmation can override."""
    members, facts = evidence.members, evidence.facts
    reasons = list(_season_conflicts(members))
    if _round_conflict(members):
        reasons.append("ROUND_CONFLICT")
    # Forecasts, external predictions and results follow a decision only within one
    # season of one competition root (product_fixture_successor_chain).
    if len({evidence.support[m.fixture_id]["season_id"] for m in members}) > 1:
        reasons.append("DIFFERENT_SEASONS")
    if len({evidence.support[m.fixture_id]["competition_root"] for m in members}) > 1:
        reasons.append("DIFFERENT_COMPETITION_ROOTS")
    reasons += _team_blockers(members, facts) + _pair_blockers(members)
    reasons += _placement_blockers(members, facts) + _kickoff_proof(evidence)[0]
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


def _same_pair(member: Member, others: Sequence[Member]) -> bool:
    return any(
        (member.home_team_id, member.away_team_id) == (other.home_team_id, other.away_team_id)
        for other in others
    )


def _eligible(members: Sequence[Member]) -> list[Member]:
    """Members that may survive: verified ones, and provisional copies with their teams."""
    verified = [member for member in members if member.identity_status == "VERIFIED"]
    if not verified:
        return list(members)
    return verified + [
        member
        for member in members
        if member.identity_status != "VERIFIED" and _same_pair(member, verified)
    ]


def _recommend(members: Sequence[Member]) -> Member:
    """The final, history-holding copy among the members allowed to survive."""
    accepted = representative(members)
    ids = {member.fixture_id for member in members}
    if any(
        m.resolution_status == "DUPLICATE_RESOLVED" and m.representative_fixture_id in ids
        for m in members
    ):
        return accepted
    eligible = _eligible(members)
    owned = [member for member in eligible if member.holds_predictions]
    return min(
        eligible,
        key=lambda m: (
            m.status not in FINAL_STATUSES,
            not m.has_history,
            m.identity_status != "VERIFIED",
            len(owned) == 1 and not m.holds_predictions,
            -len(m.providers),
            str(m.fixture_id),
        ),
    )


def _survivor_blockers(chosen: Member, evidence: Evidence) -> list[str]:
    members, support = evidence.members, evidence.support
    others = [member for member in members if member is not chosen]
    reasons: list[str] = []
    if not support[chosen.fixture_id]["servable"]:
        reasons.append("SURVIVOR_CANNOT_BE_SERVED")
    finals = [m for m in others if m.status in FINAL_STATUSES]
    if chosen.status not in FINAL_STATUSES and finals:
        # A final at the survivor's kickoff is carried onto it; one at another kickoff
        # would be lost, and one only on a split-team copy needs the teams merged first.
        if all(m not in _eligible(members) for m in finals):
            reasons.append("RESULT_ONLY_ON_SPLIT_TEAM_COPY")
        elif any(m.kickoff_at != chosen.kickoff_at for m in finals):
            reasons.append("SURVIVOR_LACKS_FINAL_RESULT")
    if not chosen.has_history and any(m.has_history for m in others):
        reasons.append("SURVIVOR_LACKS_HISTORY")
    if chosen not in _eligible(members):
        reasons.append("SURVIVOR_NOT_VERIFIED")
    if chosen.identity_status != "VERIFIED" and any(m.external_prediction_ids for m in others):
        # External predictions follow only a verified successor.
        reasons.append("EXTERNAL_PREDICTIONS_NEED_VERIFIED_SURVIVOR")
    return reasons


def _alias_plan(chosen: Member, evidence: Evidence) -> dict[str, list[dict[str, Any]]]:
    """Owner aliases only for schedule-corroborated team identities.

    A split identity the schedules do not corroborate is reported as a candidate for
    team identity review and never written, so a name cannot join the wrong team.
    """
    plan: dict[str, list[dict[str, Any]]] = {"aliases": [], "alias_candidates": []}
    for member in evidence.members:
        for side in ("home", "away"):
            team = getattr(member, side + "_team_id")
            target = getattr(chosen, side + "_team_id")
            if team == target:
                continue
            entry = {
                "fixture_id": str(member.fixture_id),
                "side": side,
                "name": getattr(member, side),
                "team_id": str(target),
                "source_team_id": str(team),
            }
            safe = corroborated(evidence.facts, team, target, chosen.kickoff_at) and markers(
                member, side
            ) == markers(chosen, side)
            plan["aliases" if safe else "alias_candidates"].append(entry)
    return plan


def _cluster(
    connection: Connection[Any], selected: Sequence[UUID]
) -> tuple[list[UUID], list[dict[str, str]], list[str]]:
    """The selection plus fixtures the backend ties to it that add no contradiction.

    The owner selects at most ``MAX_FIXTURES``; the backend follows the ties to at most
    ``CLUSTER_LIMIT`` members so a large cluster is settled in one decision. Candidates
    left beyond the limit are returned so the cluster stays visibly unresolved.
    """
    ids = sorted(selected, key=str)
    added: list[dict[str, str]] = []
    base = set(_blockers(_evidence(connection, ids)))
    tried: set[UUID] = set()
    overflow: set[UUID] = set()
    for _ in range(CLUSTER_ROUNDS):
        grown = False
        for fixture, reason in sorted(
            _candidates(connection, ids).items(), key=lambda i: str(i[0])
        ):
            if fixture in tried:
                continue
            if len(ids) >= CLUSTER_LIMIT:
                overflow.add(fixture)
                continue
            tried.add(fixture)
            trial = sorted([*ids, fixture], key=str)
            blockers = set(_blockers(_evidence(connection, trial)))
            if not blockers <= base:
                continue
            ids, base = trial, blockers
            added.append({"fixture_id": str(fixture), "reason": reason})
            grown = True
        if not grown:
            break
    return ids, added, sorted(str(item) for item in overflow - set(ids))


def assess(
    connection: Connection[Any], selected: Sequence[UUID], preferred: UUID | None = None
) -> dict[str, Any]:
    """The comparison, recommendation and verdict the owner reviews before submitting."""
    ids, added, overflow = _cluster(connection, selected)
    evidence = _evidence(connection, ids)
    members = evidence.members
    found = {member.fixture_id: member for member in members}
    if preferred is not None and preferred not in found:
        raise invalid_request("the preferred survivor must be one of the selected fixtures")
    recommended = _recommend(members)
    chosen = found[preferred] if preferred is not None else recommended
    blockers = _blockers(evidence)
    if overflow:
        blockers.append(f"CLUSTER_EXCEEDS_LIMIT:{len(overflow)}")
    survivor_blockers = _survivor_blockers(chosen, evidence)
    support = evidence.support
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
        "selected_fixture_ids": [str(item) for item in sorted(selected, key=str)],
        "fixture_ids": [str(item) for item in ids],
        "added_fixtures": added,
        "unexamined_fixture_ids": overflow,
        "status": status,
        "recommended_survivor_id": str(recommended.fixture_id),
        "survivor_id": str(chosen.fixture_id),
        "preferred_survivor_id": str(preferred) if preferred else None,
        "blockers": blockers + survivor_blockers,
        "warnings": _warnings(members),
        "kickoff_proof": _kickoff_proof(evidence)[1],
        **_alias_plan(chosen, evidence),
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
                "fixture_ids": current["fixture_ids"],
                "survivor_id": current["survivor_id"],
                "blockers": current["blockers"],
                "assessment": current,
                "recorded_at": datetime.now(UTC).isoformat(),
            }
            action = "REQUEST_EVIDENCE" if current["status"] == "BLOCKED" else "REVALIDATE"
            append_event(connection, {**event, "action": action}, actor, digest, outcome)
            return outcome
        outcome = retry_deadlocks(
            connection, lambda: _consolidate(connection, current, request_id, actor)
        )
        outcome["assessment"] = current
        append_event(connection, {**event, "action": "RESOLVE_DUPLICATE"}, actor, digest, outcome)
        return outcome


def _consolidate(
    connection: Connection[Any], assessment: dict[str, Any], request_id: str, actor: str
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
    aliases, refused = _record_aliases(connection, assessment["aliases"])
    before = _result(connection, survivor)
    finals = _consolidate_finals(connection, survivor)
    verification = verify(connection, survivor, [UUID(item) for item in hidden])
    if verification["status"] != "VERIFIED":
        raise ValueError("consolidation did not verify: " + ", ".join(verification["failures"]))
    preserved = {
        "forecasts": sum(int(r["forecasts"]) for r in assessment["members"]),
        "external_predictions": sum(
            len(r["external_prediction_ids"]) for r in assessment["members"]
        ),
        "provider_mappings": sum(len(r["mappings"]) for r in assessment["members"]),
    }
    cleanup = _enqueue_cleanup(
        connection, survivor, [UUID(item) for item in hidden], request_id, actor, preserved
    )
    return {
        "status": "CONSOLIDATED",
        "fixture_ids": assessment["fixture_ids"],
        "added_fixtures": assessment["added_fixtures"],
        "survivor_id": str(survivor),
        "survivor_result_before": before,
        "alias_candidates": assessment["alias_candidates"] + refused,
        "cleanup": cleanup,
        "hidden_fixture_ids": hidden,
        "superseded_resolutions": superseded,
        "aliases": aliases,
        "finals": finals,
        "preserved": preserved,
        "verification": verification,
        "blockers": [],
        "recorded_at": datetime.now(UTC).isoformat(),
    }


def _record_aliases(
    connection: Connection[Any], planned: Sequence[dict[str, Any]]
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Store corroborated names as aliases of the survivor's teams.

    A name another team already answers to is refused and reported, never written.
    """
    written: list[dict[str, str]] = []
    refused: list[dict[str, Any]] = []
    for entry in planned:
        normalized = normalize_team_name(entry["name"])
        if not normalized:
            continue
        taken = connection.execute(
            """SELECT 1 FROM football.product_team_aliases
               WHERE normalized_name=%s AND team_id<>%s LIMIT 1""",
            (normalized, entry["team_id"]),
        ).fetchone()
        if taken is not None:
            refused.append({**entry, "refusal": "NAME_BELONGS_TO_ANOTHER_TEAM"})
            continue
        row = connection.execute(
            """INSERT INTO football.product_team_aliases
                   (provider_code,provider_team_id,normalized_name,team_id)
               VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING provider_team_id""",
            (ALIAS_PROVIDER, entry["source_team_id"], normalized, entry["team_id"]),
        ).fetchone()
        if row is not None:
            written.append(
                {"team_id": entry["team_id"], "alias_of": entry["source_team_id"],
                 "name": normalized}
            )  # fmt: skip
    return written, refused


def _result(connection: Connection[Any], fixture: UUID) -> list[Any]:
    row = connection.execute(
        """SELECT status,home_score,away_score,result_score_basis
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (fixture,),
    ).fetchone()
    assert row is not None
    return list(row)


def _latest_disposition(connection: Connection[Any], key: str) -> tuple[str, str] | None:
    row = connection.execute(
        """SELECT d.disposition,d.rule FROM football.resolution_case_dispositions d
           WHERE d.case_key=%s AND NOT EXISTS (
               SELECT 1 FROM football.resolution_case_dispositions n
               WHERE n.supersedes=d.disposition_id)""",
        (key,),
    ).fetchone()
    return (row[0], row[1]) if row is not None else None


def _enqueue_cleanup(
    connection: Connection[Any],
    survivor: UUID,
    hidden: Sequence[UUID],
    request_id: str,
    actor: str,
    preserved: dict[str, int],
) -> list[dict[str, Any]]:
    """Record each hidden record as a consolidated duplicate awaiting governed deletion.

    The disposition keeps a reconstruction receipt; deleting the record still needs a
    deletion rule, a rehearsed manifest and the owner's confirmation of it.
    """
    if not _rule_exists(connection, CLEANUP_RULE):
        return [{"fixture_id": str(f), "status": "RULE_NOT_INSTALLED"} for f in hidden]
    entries = []
    for fixture in hidden:
        key = f"fixture_record:{fixture}"
        latest = _latest_disposition(connection, key)
        if latest is not None and latest[0] != "REOPENED":
            entries.append({"fixture_id": str(fixture), "status": latest[0], "rule": latest[1]})
            continue
        references = connection.execute(
            """SELECT jsonb_build_object(
                   'mappings',(SELECT count(*) FROM football.match_provider_mappings
                               WHERE match_id=%(f)s AND valid_to IS NULL),
                   'forecasts',(SELECT count(*) FROM football.product_forecasts
                                WHERE fixture_id=%(f)s),
                   'successor',(SELECT successor_fixture_id
                                FROM football.product_fixture_successors
                                WHERE member_fixture_id=%(f)s))""",
            {"f": fixture},
        ).fetchone()
        assert references is not None
        kept = retention(connection, fixture)
        evidence = {
            "survivor_id": str(survivor),
            "retention": kept,
            "identity_proof": {"policy_version": POLICY, "request_id": request_id},
            "references_migrated_sha256": sha256_json(references[0]),
            "references": references[0],
            "preserved": preserved,
        }
        disposition = record_disposition(
            connection,
            case_key=key,
            rule=CLEANUP_RULE,
            actor=actor,
            reason=f"Consolidated into {survivor} by owner duplicate decision {request_id}",
            evidence=evidence,
            reconstruction=fixture_reconstruction(connection, fixture),
        )
        entries.append(
            {"fixture_id": str(fixture), "status": "TERMINAL_REJECTED", "rule": CLEANUP_RULE,
             "disposition_id": str(disposition), "retention": kept["status"]}
        )  # fmt: skip
    return entries


# Every foreign key to a fixture, whether its table is append-only evidence, and
# whether the reference can be checked cheaply (indexed and readable by this role).
_REFERENCES = """
SELECT con.conrelid::regclass::text,a.attname,
       EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
               WHERE t.tgrelid=con.conrelid AND NOT t.tgisinternal AND (t.tgtype & 16)<>0
                 AND p.proname ~ '(reject|append_only|immutable)'),
       EXISTS (SELECT 1 FROM pg_index i
               WHERE i.indrelid=con.conrelid AND i.indkey[0]=con.conkey[1])
       AND has_table_privilege(con.conrelid,'SELECT')
FROM pg_constraint con
JOIN pg_attribute a ON a.attrelid=con.conrelid AND a.attnum=con.conkey[1]
WHERE con.contype='f' AND con.confdeltype<>'c'
  AND con.confrelid IN ('football.matches'::regclass,'football.product_fixtures'::regclass)
  AND con.conrelid NOT IN ('football.product_fixtures'::regclass,
                           'football.fixture_identity_resolutions'::regclass,
                           'football.product_fixture_successors'::regclass)
ORDER BY 1,2
"""
# Published predictions and history are evidence even where no trigger guards them.
EVIDENCE_TABLES = frozenset(
    {"product_forecasts", "baseline_forecasts", "product_team_match_history", "team_elo_history"}
)


def retention(connection: Connection[Any], fixture: UUID) -> dict[str, Any]:
    """Why a consolidated record is kept now, or that nothing but its own rows refers to it.

    Physical deletion would destroy append-only evidence and published predictions
    that still refer to the record, so such a record is retained for now: hidden,
    routed to its survivor and terminal in the cleanup ledger. This is a point-in-time
    assessment; the governed cleanup (#883) reassesses it before any deletion. References the
    database cannot check through an index are reported as unverified and also keep
    the record.
    """
    evidence: list[str] = []
    mutable: list[str] = []
    unverified: list[str] = []
    for table, column, append_only, indexed in connection.execute(_REFERENCES).fetchall():
        relation = table.rsplit(".", 1)[-1]
        name = f"{relation}.{column}"
        if not indexed:
            unverified.append(name)
            continue
        found = connection.execute(
            sql.SQL("SELECT 1 FROM {} WHERE {}=%s LIMIT 1").format(
                sql.Identifier("football", relation), sql.Identifier(column)
            ),
            (fixture,),
        ).fetchone()
        if found is None:
            continue
        if append_only or relation in EVIDENCE_TABLES:
            evidence.append(name)
        else:
            mutable.append(name)
    status = (
        "RETAINED_EVIDENCE"
        if evidence
        else "RETAINED_UNVERIFIED_REFERENCES"
        if unverified
        else "DELETION_ELIGIBLE"
    )
    return {"status": status, "evidence": evidence, "mutable": mutable, "unverified": unverified}


def _rule_exists(connection: Connection[Any], rule: str) -> bool:
    return bool(
        connection.execute(
            "SELECT 1 FROM football.resolution_disposition_rules WHERE rule=%s", (rule,)
        ).fetchone()
    )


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
            return _undo(connection, original, detail, reason, request_id, actor)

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


def _undo(
    connection: Connection[Any],
    original: str,
    detail: dict[str, Any],
    reason: str,
    request_id: str,
    actor: str,
) -> dict[str, Any]:
    """Restore resolutions, results, aliases and cleanup state one consolidation changed."""
    hidden = [UUID(item) for item in detail.get("hidden_fixture_ids", [])]
    for fixture in hidden:
        latest = _latest_disposition(connection, f"fixture_record:{fixture}")
        if latest is not None and latest[0] == "DELETED":
            raise ValueError(
                f"fixture {fixture} was deleted by governed cleanup; reinstate it first"
            )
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
                                 WHERE a.member_fixture_id=r.member_fixture_id AND a.active)""",
            (item["canonical_real_fixture_id"], item["member_fixture_id"],
             item["resolution_version"]),
        ).rowcount  # fmt: skip
    aliases = 0
    for alias in detail.get("aliases", []):
        aliases += connection.execute(
            """DELETE FROM football.product_team_aliases
               WHERE provider_code=%s AND provider_team_id=%s AND team_id=%s""",
            (ALIAS_PROVIDER, alias["alias_of"], alias["team_id"]),
        ).rowcount
    survivor = UUID(detail["survivor_id"])
    result = _restore_result(connection, survivor, detail)
    reopened = []
    for fixture in hidden:
        key = f"fixture_record:{fixture}"
        if _latest_disposition(connection, key) == ("TERMINAL_REJECTED", CLEANUP_RULE):
            record_disposition(
                connection,
                case_key=key,
                rule=REOPEN_RULE,
                actor=actor,
                reason=reason,
                evidence={"new_evidence": {"reverses_request_id": original,
                                           "request_id": request_id}},
            )  # fmt: skip
            reopened.append(str(fixture))
    verification = _verify_reversal(connection, detail)
    if verification["status"] != "VERIFIED":
        raise ValueError("reversal did not verify: " + ", ".join(verification["failures"]))
    return {
        "status": "REVERSED",
        "fixture_ids": detail.get("fixture_ids", []),
        "survivor_id": str(survivor),
        "reverses_request_id": original,
        "deactivated_members": removed,
        "restored_resolutions": restored,
        "removed_aliases": aliases,
        "restored_result": result,
        "reopened_cleanup": reopened,
        "verification": verification,
        "recorded_at": datetime.now(UTC).isoformat(),
    }


def _restore_result(
    connection: Connection[Any], survivor: UUID, detail: dict[str, Any]
) -> list[Any] | None:
    """Undo a final carried onto the survivor unless its own provider reported it since."""
    before = detail.get("survivor_result_before")
    carried = [item for item in detail.get("finals", []) if item.get("applied")]
    if not carried or before is None or before[0] in FINAL_STATUSES:
        return None
    current = _result(connection, survivor)
    if current[:3] != carried[0]["result"][:3]:
        return None
    own = connection.execute(
        """SELECT 1 FROM football.product_provider_fixture_observations
           WHERE canonical_fixture_id=%s AND canonical_status=%s
             AND home_score IS NOT DISTINCT FROM %s AND away_score IS NOT DISTINCT FROM %s
           LIMIT 1""",
        (survivor, current[0], current[1], current[2]),
    ).fetchone()
    if own is not None:
        return None
    connection.execute(
        """UPDATE football.product_fixtures
              SET status=%s,home_score=%s,away_score=%s,result_score_basis=%s,
                  updated_at=clock_timestamp()
            WHERE fixture_id=%s""",
        (*before, survivor),
    )
    return list(before)


def _verify_reversal(connection: Connection[Any], detail: dict[str, Any]) -> dict[str, Any]:
    """Members served before the decision serve again and no longer route to the survivor."""
    members = detail.get("assessment", {}).get("members", [])
    was_served = [UUID(m["fixture_id"]) for m in members if m.get("served")]
    hidden = [UUID(item) for item in detail.get("hidden_fixture_ids", [])]
    failures = []
    served = {
        row[0]
        for row in connection.execute(
            "SELECT fixture_id FROM football.product_serving_fixtures "
            "WHERE fixture_id=ANY(%s::uuid[])",
            (was_served,),
        )
    }
    if set(was_served) - served:
        failures.append("MEMBER_NOT_SERVED_AGAIN")
    if _successors_ready(connection) and hidden:
        still = connection.execute(
            """SELECT 1 FROM football.product_fixture_successors s
               WHERE s.member_fixture_id=ANY(%s::uuid[]) AND s.successor_fixture_id=%s
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                                 WHERE r.member_fixture_id=s.member_fixture_id AND r.active
                                   AND r.resolution_status='DUPLICATE_RESOLVED')
               LIMIT 1""",
            (hidden, UUID(detail["survivor_id"])),
        ).fetchone()
        if still is not None:
            failures.append("PREDICTION_LINEAGE_STILL_ROUTED")
    return {"status": "VERIFIED" if not failures else "FAILED", "failures": failures}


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
        sql = sql.replace("/*FILTER*/", "AND detail->'fixture_ids' ? %s")
        params.append(str(fixture))
    params.append(20)
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(sql, params).fetchall()
    reversed_ids = {
        row["detail"].get("reverses_request_id") for row in rows if row["action"] == "CORRECT"
    }
    items = []
    for row in rows:
        detail = row["detail"]
        ids = [UUID(item) for item in detail.get("fixture_ids", [])]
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
