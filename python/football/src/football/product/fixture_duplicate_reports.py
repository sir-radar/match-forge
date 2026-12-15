"""Owner duplicate submissions: Mark as Duplicate (V3 F10/F11).

The owner selects two to twelve fixtures, from any dates and competitions, that
describe one real match; no automatic duplicate case is needed. The backend follows
the ties the existing reconciliation records (a member's served fixture, copies with
both teams at a member's kickoff, same-event clusters) to at most ``CLUSTER_LIMIT``
members, adding a fixture only when it adds no contradiction.

The owner's confirmation never stands in for occurrence evidence. Every member must
be tied to the others by the same slot (same or schedule-corroborated teams), the
same numbered round of one competition root, proof the match moved (a provider
native observed at the other kickoff, or the reschedule rule pairing the copies), or a
cross-kickoff occurrence: the same teams of one competition root and season within
``CROSS_KICKOFF_WINDOW`` (wrong time zones, stale schedules, date-only placeholders),
with no other meeting of the pairing within ``UNIQUE_MEETING_WINDOW`` and, outside a
league, an equal round or the same final score. A kickoff difference is a correctable
attribute, not an identity conflict. Kickoffs more than 60 days apart need proof the
match moved; beyond 150 days only the provider's own move counts. Contradictions
always block: different final scores, rounds, seasons, team categories or competition
roots (except for copies ``_one_competition`` ties), teams that have met or play apart, a
reversed pairing, another meeting of the same teams between the kickoffs, a team with
another fixture at a member's kickoff
(or at the corrected kickoff), a member served by a fixture outside the cluster, a
provider listing separate matches.

The preview recommends the survivor's kickoff (``fixture_kickoff_authority``: Soccerway
first, corroborated by the other providers); applying corrects it atomically, keeps the
prior kickoff in ``football.fixture_kickoff_corrections`` and leaves an inconclusive
kickoff unresolved there instead of inventing one. ``resolve_cross_kickoff`` applies the
same assessment automatically to served copies of one pairing listed at different
kickoffs, only when no warning needs the owner and no decision was reversed.

Applying writes ``DUPLICATE_RESOLVED`` rows (version ``OwnerFixtureDuplicateV1:<request>``,
or ``FixtureCrossKickoffV1:<request>`` for the automatic sweep).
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

import argparse
import json
import os
import re
from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial
from itertools import combinations
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg
from psycopg import Connection, errors, sql
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.identity.names import normalize_team_name, similar_names
from football.identity.resolver import IdentityResolver
from football.product import fixture_kickoff_authority as kickoff_authority
from football.product import pair_failures
from football.product.competition_identity import competition_markers
from football.product.domain import sha256_json
from football.product.fixture_attribution import fixture_attribution, undo_attribution
from football.product.fixture_lineage import canonical_pairing
from football.product.fixture_reschedule import _NATIVES, Native, _round_relation
from football.product.fixture_reschedule import assess as reschedule_assess
from football.product.fixture_same_day import REVERSED, SERVED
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
    development_markers_compatible,
    markers,
    markers_disagree,
    member_records,
    recommendation_reasons,
    retry_deadlocks,
    same_event_edges,
    scores_agree,
    side_link,
    survivor_core_rank,
    survivor_rank,
)
from football.product.history_corrections import admit_survivor_history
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
# Copies of one match listed at different times around one day: a time zone applied
# twice, a stale schedule, a date-only placeholder, a UTC date boundary.
CROSS_KICKOFF_WINDOW = timedelta(hours=36)
# No other meeting of the pairing may be listed this close to the copies; repeated
# league meetings and two-legged ties are weeks apart and reverse the pairing.
UNIQUE_MEETING_WINDOW = timedelta(days=14)
AUTOMATIC_POLICY = "FixtureCrossKickoffV1"
AUTOMATIC_ACTOR = "system:cross-kickoff-reconciliation"
AUTOMATIC_REASON = "Same teams, competition and season listed at different kickoffs"
AUTOMATIC_LOCK = LockRequest(LockClass.CONTROL, "resolution:fixture_duplicate:automatic")
# Warnings the automatic sweep accepts; any other one needs the owner.
AUTOMATIC_WARNINGS = frozenset({"DIFFERENT_KICKOFFS", "DATE_ONLY_KICKOFF",
                                "UNSETTLED_FIXTURE_STATUS"})  # fmt: skip
CLEANUP_RULE = "CONSOLIDATED_DUPLICATE_V1"
REOPEN_RULE = "NEW_EVIDENCE_REOPEN_V1"
ALIAS_PROVIDER = "owner_review"
SEARCH_LIMIT = 50
SEARCH_MAX_DAYS = 31
REASON = "Owner reported the same real match"
# Proofs that tie copies to one occurrence without relying on the copies' team IDs
# (AUTONOMOUS_DUPLICATE_PREREQUISITES_V1); with one, an alias candidate does not hold an
# automatic consolidation back (it is reported for team identity review, never written).
IDENTITY_FREE_PROOFS = frozenset({"PROVIDER_MOVED_THE_MATCH", "RESCHEDULE_RULE",
                                  "SHARED_TEAM_SAME_DAY", "SAME_ROUND"})  # fmt: skip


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
       (SELECT c.competition_type FROM football.product_competitions c
        WHERE c.competition_id=f.competition_id) AS competition_type,
       football.product_season_root(m.season_id) AS season_id,
       football.product_team_merge_at(f.home_team_id,statement_timestamp()) AS canonical_home,
       football.product_team_merge_at(f.away_team_id,statement_timestamp()) AS canonical_away,
       f.home_team_id AS stored_home,f.away_team_id AS stored_away,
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

# Served meetings of the members' pairings (effective team IDs) in their competition
# roots near the members' kickoffs, outside the selection.
_NEARBY_MEETINGS = """
WITH RECURSIVE aliases(raw, depth) AS (
    -- Every raw team ID that may resolve to a member's effective team (merge chains
    -- included); the serving view's effective IDs decide below.
    SELECT t.team_id, 0 FROM unnest(%(teams)s::uuid[]) AS t(team_id)
    UNION
    SELECT d.absorbed_team_id, a.depth + 1
    FROM aliases a
    JOIN football.product_team_merge_decisions d
      ON d.survivor_team_id=a.raw AND d.disposition='MERGED'
    WHERE a.depth < 8
), candidates AS MATERIALIZED (
    SELECT f.fixture_id FROM football.product_fixtures f
    JOIN aliases h ON h.raw=f.home_team_id
    JOIN aliases a ON a.raw=f.away_team_id
    WHERE f.kickoff_at BETWEEN %(start)s AND %(end)s AND f.fixture_id<>ALL(%(ids)s::uuid[])
)
SELECT DISTINCT s.fixture_id FROM football.product_serving_fixtures s
WHERE s.fixture_id IN (SELECT fixture_id FROM candidates)
  AND (s.home_team_id,s.away_team_id) IN (
          SELECT * FROM unnest(%(homes)s::uuid[],%(aways)s::uuid[]))
  AND football.product_competition_root(s.competition_id)=ANY(%(roots)s::uuid[])
"""

# Served fixtures of the survivor's teams at a corrected kickoff, outside the selection.
_KICKOFF_COLLISIONS = """
SELECT DISTINCT f.fixture_id FROM football.product_serving_fixtures f
WHERE f.kickoff_at=%(kickoff)s AND f.fixture_id<>ALL(%(ids)s::uuid[])
  AND (f.home_team_id=ANY(%(teams)s::uuid[]) OR f.away_team_id=ANY(%(teams)s::uuid[]))
"""

# Fixtures the backend already ties to the selection: the fixture a member is served
# through, other copies with both team IDs of a member at its kickoff, and copies with
# both team IDs within the cross-kickoff window.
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
UNION
SELECT other.fixture_id,'SAME_TEAMS_NEAR_KICKOFF'
FROM football.product_fixtures f
JOIN football.product_fixtures other
  ON other.home_team_id=f.home_team_id AND other.away_team_id=f.away_team_id
 AND other.kickoff_at BETWEEN f.kickoff_at-%(window)s AND f.kickoff_at+%(window)s
 AND other.kickoff_at<>f.kickoff_at AND other.fixture_id<>f.fixture_id
WHERE f.fixture_id=ANY(%(ids)s::uuid[])
"""

# Served fixtures in the same competition root and exact kickoff sharing one team ID
# while the other side has a different team ID whose name/aliases may match.
_SHARED_TEAM_SLOT = f"""
SELECT other.fixture_id,
       oh.name AS other_home, oa.name AS other_away,
       fh.name AS sel_home, fa.name AS sel_away,
       f.home_team_id = other.home_team_id AS same_home,
       other.home_team_id AS other_home_id, other.away_team_id AS other_away_id,
       f.home_team_id AS sel_home_id, f.away_team_id AS sel_away_id
FROM football.product_fixtures f
JOIN football.product_teams fh ON fh.team_id=f.home_team_id
JOIN football.product_teams fa ON fa.team_id=f.away_team_id
JOIN football.product_fixtures other
  ON other.kickoff_at=f.kickoff_at
 AND other.fixture_id<>f.fixture_id
 AND football.product_competition_root(other.competition_id)
     =football.product_competition_root(f.competition_id)
 AND ((other.home_team_id=f.home_team_id AND other.away_team_id<>f.away_team_id)
      OR (other.away_team_id=f.away_team_id AND other.home_team_id<>f.home_team_id))
JOIN football.product_teams oh ON oh.team_id=other.home_team_id
JOIN football.product_teams oa ON oa.team_id=other.away_team_id
WHERE f.fixture_id=ANY(%(ids)s::uuid[])
  AND other.fixture_id<>ALL(%(ids)s::uuid[])
  AND {SERVED.format(f="other")}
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
        rows = list(cursor.execute(_SUPPORT, (list(ids),)))
    names = IdentityResolver(connection).team_names(
        {team for row in rows for team in (row["stored_home"], row["stored_away"])}
    )
    for row in rows:
        row["home_aliases"] = names[row["stored_home"]]
        row["away_aliases"] = names[row["stored_away"]]
    return {row["fixture_id"]: row for row in rows}


def _candidates(connection: Connection[Any], ids: Sequence[UUID]) -> dict[UUID, str]:
    """Fixtures the existing reconciliation backend ties to the selection."""
    found: dict[UUID, str] = {}
    rows = connection.execute(_TIED, {"ids": list(ids), "window": CROSS_KICKOFF_WINDOW}).fetchall()
    # The strongest tie names the candidate: an exact kickoff before a near one.
    for fixture, reason in sorted(rows, key=lambda row: row[1] == "SAME_TEAMS_NEAR_KICKOFF"):
        found.setdefault(fixture, reason)
    for group in clusters(same_event_edges(connection, fixture_ids=list(ids))):
        if set(group) & set(ids):
            for fixture in group:
                found.setdefault(fixture, "SAME_EVENT_CLUSTER")
    with connection.cursor(row_factory=dict_row) as cursor:
        slots = list(cursor.execute(_SHARED_TEAM_SLOT, {"ids": list(ids)}))
    names = IdentityResolver(connection).team_names(
        {row[f"{who}_{side}_id"] for row in slots for who in ("sel", "other")
         for side in ("home", "away")}
    )  # fmt: skip
    for row in slots:
        side = "away" if row["same_home"] else "home"
        if similar_names(names[row[f"sel_{side}_id"]], names[row[f"other_{side}_id"]]):
            found.setdefault(row["fixture_id"], "SHARED_TEAM_SAME_SLOT")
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
    # Cross-kickoff evidence: other meetings of the pairing near the copies, and each
    # member's active provider natives with their newest observation.
    nearby: set[UUID] = field(default_factory=set)
    natives: dict[UUID, list[Native]] = field(default_factory=dict)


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
    support = _support(connection, ids)
    nearby, natives = _cross_kickoff_evidence(connection, members, support, kickoffs)
    return Evidence(
        members, support, _facts(connection, [members]), moved, meetings, reschedules,
        nearby, natives,
    )  # fmt: skip


def _cross_kickoff_evidence(
    connection: Connection[Any],
    members: Sequence[Member],
    support: dict[UUID, dict[str, Any]],
    kickoffs: Sequence[datetime],
) -> tuple[set[UUID], dict[UUID, list[Native]]]:
    """Other meetings of the pairing near the copies, and the members' provider natives."""
    if len(kickoffs) < 2 or kickoffs[-1] - kickoffs[0] > CROSS_KICKOFF_WINDOW:
        return set(), {}
    ids = [member.fixture_id for member in members]
    nearby = {
        row[0]
        for row in connection.execute(
            _NEARBY_MEETINGS,
            {
                "roots": sorted({support[i]["competition_root"] for i in ids}, key=str),
                "start": kickoffs[0] - UNIQUE_MEETING_WINDOW,
                "end": kickoffs[-1] + UNIQUE_MEETING_WINDOW,
                "ids": ids,
                "homes": [m.home_team_id for m in members],
                "aways": [m.away_team_id for m in members],
                "teams": sorted(
                    {t for m in members for t in (m.home_team_id, m.away_team_id)}, key=str
                ),
            },  # fmt: skip
        )
    }
    natives: dict[UUID, list[Native]] = {fixture: [] for fixture in ids}
    for fixture, code, native, status, kickoff, home, away in connection.execute(_NATIVES, (ids,)):
        natives[fixture].append(Native(code, native, status, kickoff, (home, away)))
    return nearby, natives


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
    if sides and _cross_kickoff_occurrence(evidence, left, right):
        proofs.add("CROSS_KICKOFF_OCCURRENCE")
    if _shared_team_same_day(evidence, left, right):
        proofs.add("SHARED_TEAM_SAME_DAY")
    return proofs


def _same_day_pairing(
    evidence: Evidence, left: Member, right: Member, left_at: datetime, right_at: datetime
) -> bool:
    """The same canonical (merge-root) home and away teams on one UTC day."""
    a, b = evidence.support[left.fixture_id], evidence.support[right.fixture_id]
    return left_at.astimezone(UTC).date() == right_at.astimezone(UTC).date() and (
        (a["canonical_home"], a["canonical_away"]) == (b["canonical_home"], b["canonical_away"])
    )


def _one_competition(
    evidence: Evidence, left: Member, right: Member, left_at: datetime, right_at: datetime
) -> bool:
    """CROSS_COMPETITION_COPIES_V1: two copies belong to one competition when their roots
    match, or, whatever competition identity each provider files the match under, when they
    list the same canonical teams on one UTC day or one same canonical team on the same
    side at one exact kickoff (a team plays one match at a time; the occurrence must still
    be proven, ``_kickoff_proof``). The competitions themselves stay apart: FotMob's
    "Highland / Lowland" holds both the Highland and the Lowland League.
    ``product_fixture_successor_chain`` carries forecasts and results on the same terms.
    Women's, youth and reserve markers of either competition still block the copies
    (``markers_disagree``), as do contradicting scores, rounds and provider listings.
    """
    a, b = evidence.support[left.fixture_id], evidence.support[right.fixture_id]
    return (
        a["competition_root"] == b["competition_root"]
        or _same_day_pairing(evidence, left, right, left_at, right_at)
        or (
            left_at == right_at
            and any(a[side] == b[side] for side in ("canonical_home", "canonical_away"))
        )
    )


def _one_season(
    evidence: Evidence, left: Member, right: Member, left_at: datetime, right_at: datetime
) -> bool:
    """PARALLEL_SEASON_ROWS_V1: providers keep separate season rows of one competition,
    so two rows of one competition root are one season for copies at one kickoff, or
    on one UTC day with the same canonical (merge-root) home and away teams, exactly as
    ``product_fixture_successor_chain`` carries forecasts and results between them
    (20261206120005); another day needs one row."""
    a, b = evidence.support[left.fixture_id], evidence.support[right.fixture_id]
    return _one_competition(evidence, left, right, left_at, right_at) and (
        a["season_id"] == b["season_id"]
        or left_at == right_at
        or _same_day_pairing(evidence, left, right, left_at, right_at)
    )


def _shared_team_same_day(evidence: Evidence, left: Member, right: Member) -> bool:
    """AUTONOMOUS_DUPLICATE_PREREQUISITES_V1: one team plays one match a day in one
    competition. Copies of one competition root and season on one UTC day with one side
    the same team, in the same position, record one occurrence (in a league, also within
    ``CROSS_KICKOFF_WINDOW`` across midnight) when the other side's
    two IDs carry a similar name, the same category markers and nothing that says they
    are two clubs: they never met, their schedules never contradict and no provider
    keys them apart. In the same slot (one exact kickoff) both sides may be such
    aliases (Mechelen II v RFC Wetteren and KV Mechelen 2 v Wetteren, 5 December 2026).
    Only the copies are tied; the team IDs stay for R08 to judge.
    """
    a, b = evidence.support[left.fixture_id], evidence.support[right.fixture_id]
    if not _one_season(evidence, left, right, left.kickoff_at, right.kickoff_at):
        return False
    # Across midnight only in a league (one home meeting per opponent in a round),
    # within the cross-kickoff window and with no other meeting of the pairing.
    across = left.kickoff_at.astimezone(UTC).date() != right.kickoff_at.astimezone(UTC).date()
    if across and not (
        abs(left.kickoff_at - right.kickoff_at) <= CROSS_KICKOFF_WINDOW
        and a["competition_type"] == b["competition_type"] == "LEAGUE"
        and not evidence.nearby
    ):
        return False
    if _separate_natives(evidence, left, right):
        return False
    same = [side for side in ("home", "away")
            if getattr(left, side + "_team_id") == getattr(right, side + "_team_id")]  # fmt: skip
    # Both sides may differ only in the same slot: one exact kickoff, both sides aliases.
    if len(same) != 1 and not (not same and left.kickoff_at == right.kickoff_at):
        return False
    return all(
        _alias_side(evidence, left, right, side) for side in ("home", "away") if side not in same
    )


def _side_names(evidence: Evidence, member: Member, side: str) -> set[str]:
    aliases = evidence.support.get(member.fixture_id, {}).get(f"{side}_aliases") or ()
    return {n for n in (normalize_team_name(getattr(member, side)), *aliases) if n}


def _alias_side(evidence: Evidence, left: Member, right: Member, side: str) -> bool:
    """The side's two IDs may be one club: never met, no contradicting schedule, not
    keyed apart, compatible category markers and a similar name."""
    teams = frozenset((getattr(left, side + "_team_id"), getattr(right, side + "_team_id")))
    schedule = evidence.facts.teams.get(teams)
    if teams in evidence.facts.met or (
        schedule is not None and (schedule.different or schedule.contradictions)
    ):
        return False
    names = (_side_names(evidence, left, side), _side_names(evidence, right, side))
    comp_markers = competition_markers(left.competition) | competition_markers(right.competition)
    return development_markers_compatible(
        markers(left, side), markers(right, side), comp_markers
    ) and similar_names(*names)


def _cross_kickoff_occurrence(evidence: Evidence, left: Member, right: Member) -> bool:
    """One unique occurrence listed at two kickoffs of about one day.

    The same teams (checked by the caller) of one competition root and season, no
    other meeting of the pairing near the copies, no provider listing them as two
    matches; outside a league, where one day can hold two meetings (friendly double
    headers, tournaments), also an equal round or the same final score.
    """
    gap = abs(left.kickoff_at - right.kickoff_at)
    if not timedelta(0) < gap <= CROSS_KICKOFF_WINDOW or evidence.nearby:
        return False
    a, b = evidence.support[left.fixture_id], evidence.support[right.fixture_id]
    if (a["competition_root"], a["season_id"]) != (b["competition_root"], b["season_id"]):
        return False
    if _separate_natives(evidence, left, right):
        return False
    if a["competition_type"] == "LEAGUE" and b["competition_type"] == "LEAGUE":
        return True
    return _round_relation(left.round_name, right.round_name) == "EQUAL" or (
        left.status in FINAL_STATUSES
        and right.status in FINAL_STATUSES
        and (left.home_score, left.away_score) == (right.home_score, right.away_score)
    )


def _separate_natives(evidence: Evidence, left: Member, right: Member) -> list[str]:
    """Providers listing both copies under different natives, both still to be played
    or played: the provider says they are two matches (or contradicts itself)."""

    def listed(member: Member) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for item in evidence.natives.get(member.fixture_id, []):
            if (item.status or member.status) not in kickoff_authority.NOT_PLAYED:
                found.setdefault(item.provider, set()).add(item.native)
        return found

    a, b = listed(left), listed(right)
    return sorted(
        provider
        for provider in (set(a) & set(b)) - NAME_KEYED_PROVIDERS
        if a[provider] != b[provider]
    )


def _kickoff_proof(evidence: Evidence) -> tuple[list[str], list[str]]:
    """Blockers and proofs: every member must be tied to the others by occurrence evidence."""
    members = evidence.members
    proofs: set[str] = set()
    edges = []
    gaps: set[str] = set()
    for left, right in combinations(members, 2):
        found = _pair_proofs(evidence, left, right)
        proofs |= found
        if found:
            edges.append((left.fixture_id, right.fixture_id))
        else:
            gaps |= _identity_gaps(left, right)
    blockers = []
    linked = clusters(edges)
    if len(members) > 1 and not any(len(group) == len(members) for group in linked):
        # Name what is missing: on one day with one side shared, only the other side's
        # team identity (R08) keeps the copies apart, not their kickoffs.
        blockers += ["OCCURRENCE_UNPROVEN", *sorted(gaps)]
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
        blockers = [
            item
            for item in blockers
            if item != "OCCURRENCE_UNPROVEN" and not item.startswith("TEAM_IDENTITY_UNPROVEN")
        ]
    return blockers, sorted(proofs - {"SAME_SLOT"})


def _identity_gaps(left: Member, right: Member) -> set[str]:
    """``TEAM_IDENTITY_UNPROVEN:<side>`` for two copies on one UTC day that share one
    side and differ only by the other side's team ID."""
    if left.kickoff_at.astimezone(UTC).date() != right.kickoff_at.astimezone(UTC).date():
        return set()
    differ = [side for side in ("home", "away")
              if getattr(left, side + "_team_id") != getattr(right, side + "_team_id")]  # fmt: skip
    return {f"TEAM_IDENTITY_UNPROVEN:{differ[0]}"} if len(differ) == 1 else set()


def _blockers(evidence: Evidence) -> list[str]:
    """Contradictions no owner confirmation can override."""
    members, facts = evidence.members, evidence.facts
    reasons = list(_season_conflicts(members))
    if _round_conflict(members):
        reasons.append("ROUND_CONFLICT")
    # Forecasts, external predictions and results follow a decision only within one
    # season of one competition root, across its parallel season rows at the same kickoff,
    # or for one canonical pairing on one UTC day (product_fixture_successor_chain).
    if any(
        not _one_season(evidence, left, right, left.kickoff_at, right.kickoff_at)
        for left, right in combinations(members, 2)
    ):
        reasons.append("DIFFERENT_SEASONS")
    if any(
        not _one_competition(evidence, left, right, left.kickoff_at, right.kickoff_at)
        for left, right in combinations(members, 2)
    ):
        reasons.append("DIFFERENT_COMPETITION_ROOTS")
    reasons += _team_blockers(members, facts) + _pair_blockers(members)
    reasons += _placement_blockers(members, facts) + _kickoff_proof(evidence)[0]
    for left, right in combinations(members, 2):
        types = {evidence.support[m.fixture_id]["competition_type"] for m in (left, right)}
        if types != {"LEAGUE"} and _separate_natives(evidence, left, right):
            # Outside a league one provider can list two meetings in one day.
            reasons.append("PROVIDER_LISTS_SEPARATE_MATCHES")
    return sorted(set(reasons))


def _team_blockers(members: Sequence[Member], facts: Facts) -> list[str]:
    reasons: list[str] = []
    for side in ("home", "away"):
        if markers_disagree(members, facts, side):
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


def _warnings(evidence: Evidence) -> list[str]:
    """Differences the owner's same-occurrence confirmation accepts."""
    members = evidence.members
    checks = {
        "PROVIDER_LISTS_BOTH_COPIES": any(
            _separate_natives(evidence, left, right) for left, right in combinations(members, 2)
        ),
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


def _prediction_blockers(chosen: Member, members: Sequence[Member]) -> list[str]:
    """Predictions the database routes only to a verified survivor (``enforce_fixture_dependents``):
    any copy's external predictions, and a verified copy's forecasts."""
    if chosen.identity_status == "VERIFIED":
        return []
    others = [member for member in members if member is not chosen]
    reasons = []
    if any(m.external_prediction_ids for m in others):
        reasons.append("EXTERNAL_PREDICTIONS_NEED_VERIFIED_SURVIVOR")
    if any(m.has_forecasts and m.identity_status == "VERIFIED" for m in others):
        reasons.append("FORECASTS_NEED_VERIFIED_SURVIVOR")
    return reasons


def _recommend(members: Sequence[Member]) -> Member:
    """The final, history-holding, Soccerway-aware copy among the members allowed to survive.

    An unverified copy's history is never a model input, so it cannot outweigh the
    verified copy when the predictions follow only a verified one.
    """
    best = _best(members, _eligible(members))
    verified = [member for member in members if member.identity_status == "VERIFIED"]
    if verified and _prediction_blockers(best, members):
        return _best(members, verified)
    return best


def _best(members: Sequence[Member], eligible: Sequence[Member]) -> Member:
    single_owned = sum(1 for member in eligible if member.holds_predictions) == 1
    best = min(eligible, key=lambda member: survivor_rank(member, single_owned))
    eligible_by_id = {member.fixture_id: member for member in eligible}
    for member in members:
        rep_id = member.representative_fixture_id
        if (
            member.resolution_status == "DUPLICATE_RESOLVED"
            and rep_id is not None
            and rep_id != member.fixture_id
            and rep_id in eligible_by_id
        ):
            existing = eligible_by_id[rep_id]
            if survivor_core_rank(existing, single_owned) <= survivor_core_rank(best, single_owned):
                return existing
    return best


def _survivor_blockers(
    chosen: Member, evidence: Evidence, kickoff: datetime | None = None
) -> list[str]:
    """``kickoff`` is the kickoff the survivor will show (a recommended correction)."""
    members, support = evidence.members, evidence.support
    target = kickoff or chosen.kickoff_at
    others = [member for member in members if member is not chosen]
    reasons: list[str] = []
    if not support[chosen.fixture_id]["servable"]:
        reasons.append("SURVIVOR_CANNOT_BE_SERVED")
    finals = [m for m in others if m.status in FINAL_STATUSES]
    if chosen.status not in FINAL_STATUSES and finals:
        # A final at the survivor's kickoff is carried onto it; one at another kickoff
        # would be lost. A final only on a split-team copy is carried by the decision's
        # member kickoffs when occurrence evidence ties that copy to the survivor
        # (AUTONOMOUS_DUPLICATE_PREREQUISITES_V1; verify checks it arrived); otherwise
        # the teams must be merged first.
        if all(m not in _eligible(members) for m in finals):
            if not all(_pair_proofs(evidence, m, chosen) for m in finals):
                reasons.append("RESULT_ONLY_ON_SPLIT_TEAM_COPY")
        elif any(m.kickoff_at != target for m in finals):
            reasons.append("SURVIVOR_LACKS_FINAL_RESULT")
    # History of a final the decision carries onto the survivor follows that final.
    carried = {m.fixture_id for m in finals if _pair_proofs(evidence, m, chosen)}
    if not chosen.has_history and any(
        m.has_history and m.fixture_id not in carried for m in others
    ):
        reasons.append("SURVIVOR_LACKS_HISTORY")
    if chosen not in _eligible(members):
        reasons.append("SURVIVOR_NOT_VERIFIED")
    return reasons + _prediction_blockers(chosen, members)


def _alias_plan(chosen: Member, evidence: Evidence) -> dict[str, list[dict[str, Any]]]:
    """Owner aliases only for schedule-corroborated team identities of one category
    (a reserve side listed without its marker counts as the reserve side).

    Teams that already resolve to the survivor's canonical team are already reconciled
    and are not sent to team review. A split identity the schedules do not corroborate
    is reported as a candidate for team identity review and never written, so a name
    cannot join the wrong team.
    """
    plan: dict[str, list[dict[str, Any]]] = {"aliases": [], "alias_candidates": []}
    chosen_support = evidence.support.get(chosen.fixture_id, {})
    for member in evidence.members:
        member_support = evidence.support.get(member.fixture_id, {})
        for side in ("home", "away"):
            team = getattr(member, side + "_team_id")
            target = getattr(chosen, side + "_team_id")
            if team == target:
                continue
            member_canonical = member_support.get(f"canonical_{side}")
            chosen_canonical = chosen_support.get(f"canonical_{side}")
            already_reconciled = (
                member_canonical is not None
                and chosen_canonical is not None
                and member_canonical == chosen_canonical
            )
            name = getattr(member, side)
            chosen_name = getattr(chosen, side)
            if already_reconciled:
                if normalize_team_name(name) == normalize_team_name(chosen_name):
                    continue
                plan["aliases"].append(
                    {
                        "fixture_id": str(member.fixture_id),
                        "side": side,
                        "name": name,
                        "team_id": str(target),
                        "source_team_id": str(team),
                    }
                )
                continue
            entry = {
                "fixture_id": str(member.fixture_id),
                "side": side,
                "name": name,
                "team_id": str(target),
                "source_team_id": str(team),
            }
            # RESERVE_ALIAS_V1: a corroborated reserve side may carry its own name.
            comp_markers = competition_markers(member.competition) | competition_markers(
                chosen.competition
            )
            safe = corroborated(evidence.facts, team, target, chosen.kickoff_at) and (
                (markers(member, side) ^ markers(chosen, side) <= {"RESERVE"})
                or development_markers_compatible(
                    markers(member, side), markers(chosen, side), comp_markers
                )
            )
            plan["aliases" if safe else "alias_candidates"].append(entry)
    return plan


def _cluster(
    connection: Connection[Any], selected: Sequence[UUID]
) -> tuple[list[UUID], list[dict[str, str]], list[str], Evidence]:
    """The selection plus fixtures the backend ties to it that add no contradiction.

    The owner selects at most ``MAX_FIXTURES``; the backend follows the ties to at most
    ``CLUSTER_LIMIT`` members so a large cluster is settled in one decision. Candidates
    left beyond the limit are returned so the cluster stays visibly unresolved.
    """
    ids = sorted(selected, key=str)
    added: list[dict[str, str]] = []
    current_evidence = _evidence(connection, ids)
    base = set(_blockers(current_evidence))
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
            trial_evidence = _evidence(connection, trial)
            blockers = set(_blockers(trial_evidence))
            if not blockers <= base:
                continue
            ids, base, current_evidence = trial, blockers, trial_evidence
            added.append({"fixture_id": str(fixture), "reason": reason})
            grown = True
        if not grown:
            break
    return ids, added, sorted(str(item) for item in overflow - set(ids)), current_evidence


def assess(
    connection: Connection[Any], selected: Sequence[UUID], preferred: UUID | None = None
) -> dict[str, Any]:
    """The comparison, recommendation and verdict the owner reviews before submitting."""
    ids, added, overflow, evidence = _cluster(connection, selected)
    members = evidence.members
    found = {member.fixture_id: member for member in members}
    if preferred is not None and preferred not in found:
        raise invalid_request("the preferred survivor must be one of the selected fixtures")
    recommended = _recommend(members)
    chosen = found[preferred] if preferred is not None else recommended
    blockers = _blockers(evidence)
    if overflow:
        blockers.append(f"CLUSTER_EXCEEDS_LIMIT:{len(overflow)}")
    kickoff = kickoff_authority.decide(connection, members, chosen)
    corrected = (
        datetime.fromisoformat(kickoff["recommended_kickoff_at"])
        if kickoff["status"] == kickoff_authority.ACCEPTED
        else None
    )
    if corrected is not None:
        blockers += [
            f"CORRECTED_KICKOFF_COLLIDES:{row[0]}"
            for row in connection.execute(
                _KICKOFF_COLLISIONS,
                {"kickoff": corrected, "ids": ids,
                 "teams": [chosen.home_team_id, chosen.away_team_id]},
            )
        ]  # fmt: skip
    # A corrected survivor kickoff must keep every parallel-season copy at its slot.
    if corrected is not None and any(
        not _one_season(evidence, member, chosen, member.kickoff_at, corrected)
        for member in members
        if member.fixture_id != chosen.fixture_id
    ):
        blockers.append("DIFFERENT_SEASONS")
    survivor_blockers = _survivor_blockers(chosen, evidence, corrected)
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
        "recommendation_reasons": recommendation_reasons(recommended, members),
        "survivor_id": str(chosen.fixture_id),
        "preferred_survivor_id": str(preferred) if preferred else None,
        "blockers": blockers + survivor_blockers,
        "warnings": _warnings(evidence),
        "kickoff_proof": _kickoff_proof(evidence)[1],
        "kickoff": kickoff,
        "nearby_meetings": sorted(str(item) for item in evidence.nearby),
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


LOCK_WAIT_SECONDS = 4


def _validate_owner(actor: Any) -> str:
    if not isinstance(actor, str) or not re.fullmatch(
        r"(?:owner:[a-f0-9]{16}|admin:(?:session|[a-f0-9]{16}))", actor
    ):
        raise invalid_request("authenticated administrator identity is required")
    return actor


def _describe_identity_lock_blocker(connection: Connection[Any]) -> str:
    """Inspect active advisory lock holders without blocking, for actionable feedback."""
    try:
        rows = connection.execute(
            """SELECT coalesce(nullif(a.application_name, ''), a.usename, 'background worker'),
                      EXTRACT(EPOCH FROM (now() - coalesce(a.xact_start, a.query_start)))::int
               FROM pg_locks l
               JOIN pg_stat_activity a ON a.pid = l.pid
               WHERE l.locktype = 'advisory' AND l.granted AND l.mode = 'ExclusiveLock'
                 AND a.pid <> pg_backend_pid()
               ORDER BY a.xact_start ASC NULLS LAST
               LIMIT 1"""
        ).fetchall()
    except Exception:
        rows = []
    if not rows:
        return "Another identity or synchronization operation is holding the canonical lock."
    holder, age = rows[0]
    if isinstance(age, int) and age >= 60:
        mins, secs = divmod(age, 60)
        return f"Waiting for active background operation ({holder}, running {mins}m {secs}s)."
    if isinstance(age, int) and age > 0:
        return f"Waiting for active background operation ({holder}, running {age}s)."
    return f"Waiting for active background operation ({holder})."


def _acquire_bounded_locks(
    connection: Connection[Any],
    requests: Sequence[LockRequest],
    lock_wait_seconds: int | None,
) -> None:
    if lock_wait_seconds is not None:
        connection.execute(f"SET LOCAL lock_timeout = '{int(lock_wait_seconds)}s'")
    acquire_locks(connection, requests)
    if lock_wait_seconds is not None:
        connection.execute("SET LOCAL lock_timeout = '0'")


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


def submit(
    connection: Connection[Any],
    request: dict[str, Any],
    actor: str,
    *,
    lock_wait_seconds: int | None = LOCK_WAIT_SECONDS,
) -> dict[str, Any]:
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
    try:
        with connection.transaction():
            _acquire_bounded_locks(
                connection,
                (LockRequest(LockClass.CONTROL, "resolution:" + key),),
                lock_wait_seconds,
            )
            if previous := _replayed(connection, request_id, digest):
                return previous
            _acquire_bounded_locks(
                connection,
                (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK),
                lock_wait_seconds,
            )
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
                state = (
                    "ALREADY_CONSOLIDATED"
                    if current["status"] == "ALREADY_RESOLVED"
                    else "IRREDUCIBLE_CONFLICT"
                )
                outcome = {
                    "status": current["status"],
                    "operation_state": state,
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
                connection, lambda: _consolidate(connection, current, request_id, actor, POLICY)
            )
            outcome["operation_state"] = "COMPLETED"
            outcome["assessment"] = current
            append_event(
                connection, {**event, "action": "RESOLVE_DUPLICATE"}, actor, digest, outcome
            )
            return outcome
    except errors.LockNotAvailable as error:
        blocker = _describe_identity_lock_blocker(connection)
        raise ResolutionError("lock_busy", blocker, 503, retryable=True) from error


def _consolidate(
    connection: Connection[Any],
    assessment: dict[str, Any],
    request_id: str,
    actor: str,
    policy: str,
) -> dict[str, Any]:
    survivor = UUID(assessment["survivor_id"])
    members = {UUID(record["fixture_id"]): record for record in assessment["members"]}
    version = f"{policy}:{request_id}"
    kickoff = assessment["kickoff"]
    evidence = {
        "policy_version": policy,
        "request_id": request_id,
        "case_key": assessment["case_key"],
        "survivor_id": str(survivor),
        "warnings_confirmed_by_owner": assessment["warnings"],
        "kickoff_proof": assessment["kickoff_proof"],
        # member_kickoffs routes each hidden copy's later results to the survivor.
        "kickoff": {key: kickoff[key] for key in (
            "status", "authority", "recommended_kickoff_at", "member_kickoffs",
            "rejected_kickoffs")},
        "members": assessment["members"],
    }  # fmt: skip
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
    correction = kickoff_authority.apply(connection, kickoff, survivor, request_id, version, actor)
    finals = _consolidate_finals(connection, survivor)
    history = admit_survivor_history(connection, survivor, [UUID(item) for item in hidden])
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
        "resolution_version": version,
        "fixture_ids": assessment["fixture_ids"],
        "added_fixtures": assessment["added_fixtures"],
        "survivor_id": str(survivor),
        "kickoff_correction": correction,
        "survivor_result_before": before,
        "alias_candidates": assessment["alias_candidates"] + refused,
        "cleanup": cleanup,
        "hidden_fixture_ids": hidden,
        "superseded_resolutions": superseded,
        "aliases": aliases,
        "finals": finals,
        "history_admitted": bool(history),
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
    # Every final a hidden copy holds is now the survivor's (consolidated or equal).
    lost = connection.execute(
        """SELECT m.fixture_id FROM football.product_fixtures m
           JOIN football.product_fixtures s ON s.fixture_id=%s
           WHERE m.fixture_id=ANY(%s::uuid[]) AND m.status IN ('FINISHED','AWARDED')
             AND m.home_score IS NOT NULL
             AND (s.status NOT IN ('FINISHED','AWARDED') OR s.home_score IS NULL)""",
        (survivor, list(hidden)),
    ).fetchall()
    if lost:
        failures.append("FINAL_RESULT_NOT_CARRIED")
    return {"status": "VERIFIED" if not failures else "FAILED", "failures": failures}


# -------------------------------------------------------------------------- reverse

REVERSE_FIELDS = {"submission_request_id", "reason", "request_id"}


def reverse(
    connection: Connection[Any],
    request: dict[str, Any],
    actor: str,
    *,
    lock_wait_seconds: int | None = LOCK_WAIT_SECONDS,
) -> dict[str, Any]:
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
    try:
        with connection.transaction():
            _acquire_bounded_locks(
                connection,
                (LockRequest(LockClass.CONTROL, "resolution:" + key),),
                lock_wait_seconds,
            )
            if previous := _replayed(connection, request_id, digest):
                return previous
            _acquire_bounded_locks(
                connection,
                (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK),
                lock_wait_seconds,
            )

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
    except errors.LockNotAvailable as error:
        blocker = _describe_identity_lock_blocker(connection)
        raise ResolutionError("lock_busy", blocker, 503, retryable=True) from error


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
            (detail.get("resolution_version") or f"{POLICY}:{original}",),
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
    kickoff = kickoff_authority.reverse(connection, original, request_id)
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
        "restored_kickoff": kickoff,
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
    with _restored_source(connection, survivor, current, before):
        connection.execute(
            """UPDATE football.product_fixtures
                  SET status=%s,home_score=%s,away_score=%s,result_score_basis=%s,
                      updated_at=clock_timestamp()
                WHERE fixture_id=%s""",
            (*before, survivor),
        )
    return list(before)


def _restored_source(
    connection: Connection[Any], survivor: UUID, current: Sequence[Any], before: Sequence[Any]
) -> AbstractContextManager[None]:
    """The journaled change being undone or, from before the journal, the survivor's own report."""
    effect = connection.execute(
        """SELECT effect_id FROM football.product_fixture_effects
           WHERE fixture_id=%s AND old_status IS NOT NULL
             AND (new_status,new_home_score,new_away_score,new_score_basis)
                 IS NOT DISTINCT FROM (%s::text,%s::int,%s::int,%s::text)
             AND (old_status,old_home_score,old_away_score,old_score_basis)
                 IS NOT DISTINCT FROM (%s::text,%s::int,%s::int,%s::text)
           ORDER BY effect_id DESC LIMIT 1""",
        (survivor, *current[:4], *before),
    ).fetchone()
    if effect is not None:
        return undo_attribution(connection, effect[0])
    source = connection.execute(
        """SELECT o.source_snapshot_id
           FROM football.product_provider_fixture_observations o
           WHERE o.canonical_fixture_id=%s AND o.canonical_status=%s
             AND o.home_score IS NOT DISTINCT FROM %s AND o.away_score IS NOT DISTINCT FROM %s
             AND football.provider_may_write_fixture(
                     o.provider_code,o.canonical_fixture_id,o.source_snapshot_id)
           ORDER BY o.observed_at DESC,o.observation_id DESC LIMIT 1""",
        (survivor, before[0], before[1], before[2]),
    ).fetchone()
    if source is None:
        raise ValueError("no journaled change or retained report supplies the restored result")
    return fixture_attribution(connection, source[0])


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
                "actor": row["actor"],
                "survivor_id": detail.get("survivor_id"),
                "kickoff_correction": detail.get("kickoff_correction"),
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


# ------------------------------------------------------------------- automatic sweep

# Served fixtures of one pairing (merged teams), competition root and season listed at
# different kickoffs within the cross-kickoff window.
# Copies of one pairing on one UTC day belong to the same-day rule
# (fixture_same_day, ProductFixtureSameDayV1); the sweep takes the rest of the window,
# such as a time-zone slip across midnight.
_CROSS_KICKOFF_PAIRS = """
WITH served AS MATERIALIZED (
    SELECT f.fixture_id,f.kickoff_at,m.season_id,
           football.product_competition_root(f.competition_id) AS root,
           football.product_team_merge_at(f.home_team_id,statement_timestamp()) AS home,
           football.product_team_merge_at(f.away_team_id,statement_timestamp()) AS away
    FROM football.product_serving_fixtures f
    JOIN football.matches m ON m.id=f.fixture_id
    WHERE f.kickoff_at BETWEEN %(start)s AND %(end)s
)
SELECT a.fixture_id,b.fixture_id
FROM served a
JOIN served b
  ON (b.home,b.away,b.root,b.season_id)=(a.home,a.away,a.root,a.season_id)
 AND b.fixture_id>a.fixture_id AND b.kickoff_at<>a.kickoff_at
 AND b.kickoff_at BETWEEN a.kickoff_at-%(window)s AND a.kickoff_at+%(window)s
WHERE (a.kickoff_at AT TIME ZONE 'UTC')::date<>(b.kickoff_at AT TIME ZONE 'UTC')::date
  AND (%(competition_root)s::uuid IS NULL
       OR a.root=%(competition_root)s OR b.root=%(competition_root)s)
ORDER BY 1,2
"""

# A member of a duplicate decision that was reversed (same-day, owner or automatic).
_REVERSED_DECISIONS = f"""
SELECT 1 FROM unnest(%s::uuid[]) member(fixture_id)
WHERE {REVERSED.format(f="member.fixture_id")}
LIMIT 1
"""

# Either team has another served fixture on a UTC day a copy is listed on: a data error
# the same-day rule leaves for review too.
_ELSEWHERE = """
SELECT 1 FROM football.product_fixtures f
CROSS JOIN LATERAL (SELECT {fh} AS home,{fa} AS away) canonical
CROSS JOIN LATERAL (
    SELECT canonical.home,canonical.away,
           ARRAY[canonical.home,canonical.away]
           || ARRAY(SELECT d.absorbed_team_id FROM football.product_team_merge_decisions d
                    WHERE d.survivor_team_id IN (canonical.home,canonical.away)) AS aliases
) team
JOIN football.product_fixtures o
  ON o.kickoff_at>=(((f.kickoff_at AT TIME ZONE 'UTC')::date)::timestamp AT TIME ZONE 'UTC')
 AND o.kickoff_at<(((f.kickoff_at AT TIME ZONE 'UTC')::date+1)::timestamp AT TIME ZONE 'UTC')
 AND (o.home_team_id=ANY(team.aliases) OR o.away_team_id=ANY(team.aliases))
 AND ({oh} IN (team.home,team.away) OR {oa} IN (team.home,team.away))
WHERE f.fixture_id=ANY(%(ids)s::uuid[]) AND o.fixture_id<>ALL(%(ids)s::uuid[])
  AND o.status NOT IN ('POSTPONED','CANCELLED','ABANDONED')
  AND {served}
LIMIT 1
""".format(
    fh=canonical_pairing("f")[0],
    fa=canonical_pairing("f")[1],
    oh=canonical_pairing("o")[0],
    oa=canonical_pairing("o")[1],
    served=SERVED.format(f="o"),
)


def _automatic_refusal(
    connection: Connection[Any],
    assessment: dict[str, Any],
    accepted: frozenset[str] = AUTOMATIC_WARNINGS,
) -> str | None:
    """Why the sweep leaves a cluster to the owner, or None when it may consolidate.

    Alias candidates do not hold a cluster back: consolidation reports them for review and
    never registers them, as it does for the owner. A split team identity is accepted
    only when ``accepted`` allows it and every split side is schedule-corroborated (no
    alias candidate), so a name alone never joins two teams.
    """
    if assessment["status"] != "QUALIFIED":
        return str(assessment["status"])
    owner = sorted(set(assessment["warnings"]) - accepted)
    if owner:
        return "NEEDS_OWNER:" + ",".join(owner)
    proven = bool(IDENTITY_FREE_PROOFS & set(assessment["kickoff_proof"]))
    if (
        "SPLIT_TEAM_IDENTITY" in assessment["warnings"]
        and assessment["alias_candidates"]
        and not proven
    ):
        return "NEEDS_OWNER:UNCORROBORATED_TEAM_ALIAS"
    # Copies with no verified member are merged only on occurrence evidence and a
    # kickoff the authority settles, never on proximity alone.
    if "NO_VERIFIED_MEMBER" in assessment["warnings"] and not (
        assessment["kickoff_proof"]
        and assessment["kickoff"]["status"]
        in (kickoff_authority.ACCEPTED, kickoff_authority.CONFIRMED)
    ):
        return "AWAITING_EVIDENCE:NO_VERIFIED_MEMBER"
    if connection.execute(_REVERSED_DECISIONS, (assessment["fixture_ids"],)).fetchone():
        return "PREVIOUSLY_REVERSED_DECISION"
    if connection.execute(_ELSEWHERE, {"ids": assessment["fixture_ids"]}).fetchone():
        return "TEAM_PLAYS_ANOTHER_FIXTURE_THAT_DAY"
    return None


def _automatic(
    connection: Connection[Any],
    ids: Sequence[UUID],
    apply: bool,
    accepted: frozenset[str] = AUTOMATIC_WARNINGS,
    actor: str = AUTOMATIC_ACTOR,
) -> dict[str, Any]:
    """Assess one cluster and, when eligible and ``apply``, consolidate it atomically.

    The first assessment holds no lock, so clusters left to the owner never stall
    ingestion; an eligible one is re-assessed under the identity locks (which also
    serialize the sweep with owner submissions) and applied only if nothing changed.
    """
    with connection.transaction():
        assessment = assess(connection, ids)
        refusal = _automatic_refusal(connection, assessment, accepted)
    report = {
        "fixture_ids": assessment["fixture_ids"],
        "survivor_id": assessment["survivor_id"],
        "kickoff": {k: assessment["kickoff"][k]
                    for k in ("status", "authority", "recommended_kickoff_at")},
        "blockers": assessment["blockers"],
        "warnings": assessment["warnings"],
        "aliases": assessment["aliases"],
        "alias_candidates": assessment["alias_candidates"],
        "refusal": refusal,
    }  # fmt: skip
    if refusal is not None or not apply:
        return report
    version = assessment["evidence_version"]
    key = assessment["case_key"]
    request_id = str(uuid5(NAMESPACE_URL, f"matchforge:{AUTOMATIC_POLICY}:{key}:{version}"))
    digest = sha256_json({"policy": AUTOMATIC_POLICY, "case_key": key, "evidence": version})
    with connection.transaction():
        acquire_locks(connection, (AUTOMATIC_LOCK, IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        if _replayed(connection, request_id, digest) is not None:
            return {**report, "refusal": "ALREADY_APPLIED"}
        current = assess(connection, ids)
        if current["evidence_version"] != version or _automatic_refusal(
            connection, current, accepted
        ):
            return {**report, "refusal": "CHANGED_DURING_SWEEP"}
        outcome = retry_deadlocks(
            connection,
            lambda: _consolidate(connection, current, request_id, actor, AUTOMATIC_POLICY),
        )
        outcome["assessment"] = current
        event = {"request_id": request_id, "case_key": key, "reason": AUTOMATIC_REASON,
                 "evidence_version": version, "action": "RESOLVE_DUPLICATE"}  # fmt: skip
        append_event(connection, event, actor, digest, outcome)
    return {**report, "request_id": request_id, "status": "CONSOLIDATED",
            "kickoff_correction": outcome["kickoff_correction"]}  # fmt: skip


def resolve_cross_kickoff(
    connection: Connection[Any],
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    competition_root: UUID | None = None,
    apply: bool = True,
    failures: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Consolidate served copies of one match listed at different kickoffs.

    Every cluster is assessed exactly as an owner submission is, in its own transaction
    under the identity locks; one that is QUALIFIED with no warning needing the owner,
    no alias candidate and no reversed decision is consolidated and its kickoff
    corrected (or recorded as unresolved). Returns one report per cluster. Inside a
    caller's transaction each cluster is a savepoint of it.
    With ``failures``, any other containable failure of one cluster (a database guard
    such as a provider permission or the dependents backstop) is classified there
    (``pair_failures``) and the cluster gets no report; the others still resolve.
    """
    owned = connection.info.transaction_status == TransactionStatus.IDLE
    rows = connection.execute(
        _CROSS_KICKOFF_PAIRS,
        {
            "start": start or datetime(1900, 1, 1, tzinfo=UTC),
            "end": end or datetime(2200, 1, 1, tzinfo=UTC),
            "window": CROSS_KICKOFF_WINDOW,
            "competition_root": competition_root,
        },
    ).fetchall()
    if owned:
        connection.commit()  # each cluster then runs in its own short transaction
    reports = []
    for group in clusters((row[0], row[1]) for row in rows):
        ids = sorted(group, key=str)
        if len(ids) > MAX_FIXTURES:
            reports.append({"fixture_ids": [str(i) for i in ids], "refusal": "TOO_MANY_COPIES"})
            continue
        if failures is None:
            reports.append(_cross_kickoff_cluster(connection, ids, apply))
            continue
        done, report = pair_failures.contain(
            connection, failures, "cross_kickoff", ids,
            partial(_cross_kickoff_cluster, connection, ids, apply),
        )  # fmt: skip
        if done and report is not None:
            reports.append(report)
    return reports


def _cross_kickoff_cluster(
    connection: Connection[Any], ids: list[UUID], apply: bool
) -> dict[str, Any]:
    """A refused assessment is reported and passed on to the matchday candidates."""
    try:
        return _automatic(connection, ids, apply)
    except (ValueError, ResolutionError) as error:
        return {"fixture_ids": [str(i) for i in ids], "refusal": f"ERROR:{error}"}


def main(argv: Sequence[str] | None = None) -> int:
    """Assess (default) or apply the automatic cross-kickoff sweep; prints JSON lines."""
    parser = argparse.ArgumentParser(description=resolve_cross_kickoff.__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--apply", action="store_true", help="consolidate eligible clusters")
    parser.add_argument("--from", dest="start", type=date.fromisoformat)
    parser.add_argument("--to", dest="end", type=date.fromisoformat)
    args = parser.parse_args(argv)
    start = datetime.combine(args.start, datetime.min.time(), UTC) if args.start else None
    end = datetime.combine(args.end, datetime.min.time(), UTC) if args.end else None
    with psycopg.connect(args.database_url) as connection:
        reports = resolve_cross_kickoff(connection, start=start, end=end, apply=args.apply)
    counts: dict[str, int] = {}
    for report in reports:
        key = report.get("status") or (report.get("refusal") or "ELIGIBLE").split(":")[0]
        counts[key] = counts.get(key, 0) + 1
    print(json.dumps({"clusters": len(reports), "outcomes": dict(sorted(counts.items()))}))
    for report in reports:
        print(json.dumps(report, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
