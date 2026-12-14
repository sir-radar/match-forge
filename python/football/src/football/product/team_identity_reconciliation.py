"""V3 R08_ID: automatic team identity reconciliation.

Two owner-approved contracts settle duplicate canonical teams without a
per-merge decision:

* ``ProductTeamMergeAutomationPolicyV1.1`` for two IDs that store the same
  matches (the ``ProductTeamMergeV1`` gate, ``team_merge.apply_merge``);
* ``ProductTeamContinuityMergeV1`` for one club recorded under two IDs over
  consecutive periods, which share no stored match.

A contradiction caused only by the candidate pair is evidence for that pair
(``SCOPE_DUPLICATE_CAUSED_CONTRADICTIONS_V1``). Name similarity is supporting
evidence only. Anything a contract does not settle is held with its reason and
re-evaluated later, never guessed. See
``docs/operations/score-integrity-remediation-plans-2026-11-17.md``.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from psycopg import Connection
from psycopg.errors import CheckViolation, LockNotAvailable
from psycopg.types.json import Jsonb

from football.identity.names import TRANSLITERATION, normalize_team_name, similar_names
from football.product import (
    competition_redirects,
    schedule_corroboration,
    team_admission,
    team_merge,
    team_native_continuity,
)
from football.product.domain import stable_id
from football.product.fixture_same_event import FINAL_STATUSES
from football.product.schedule_corroboration import PAIR_WINDOW, category
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

SHARED_POLICY = "ProductTeamMergeAutomationPolicyV1.1"
SHARED_DECISION = "SCOPE_DUPLICATE_CAUSED_CONTRADICTIONS_V1"
CONTINUITY_CONTRACT = "ProductTeamContinuityMergeV1"
CONTINUITY_DECISION = "APPROVE_PRODUCT_TEAM_CONTINUITY_MERGE_V1"
INTERLEAVED_MODE = "INTERLEAVED_COVERAGE_V1"
INTERLEAVED_DECISION = "EXPAND_TEAM_IDENTITY_DISCOVERY_BEYOND_SHARED_HISTORY_V1"
OUTCOME_RULE = "team_identity_merge_resolved_v1"
GROUP_CONTRACT = "ProductTeamGroupMergeV1"
GROUP_DECISION = "APPROVE_TEAM_GROUP_MERGE_QUARANTINE_SCOPE_AND_SURVIVOR_TIEBREAK_V1"
LINEAGE_DECISION = "AMEND_TEAM_MERGE_POLICY_SUBSEQUENT_MERGES_V1"
TEAM_CONTRADICTION = "verified team_provider_mappings contradicts exact-name candidate"

# CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1 (owner instruction, 5 December 2026).
GATE_CORRECTION = "CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1"
# Quarantine categories that only mark a row as a copy of another fixture.
DUPLICATE_COPY_QUARANTINES = frozenset(
    {"DUPLICATE_OF_ELIGIBLE_TWIN", "DUPLICATE_OF_INELIGIBLE_TWIN", "INTERNAL_DUPLICATE_FULL_FILE"}
)
# EXTEND_TEAM_MERGE_GATES_FOR_UNRELIABLE_KICKOFFS_V1: a kickoff error beside one of them
# says nothing against the result; alone it still holds.
DUPLICATE_COPY_DETAILS = DUPLICATE_COPY_QUARANTINES | {team_merge.KICKOFF_ERROR}
# A fixture of another ID of the club within this window and competition could be the
# same match as fixture ``f``.
COUNTERPART_WINDOW = timedelta(hours=36)
# Another ID's fixture in the same competition within the window. Driven from each
# other ID, one branch per side, so each uses its (team, kickoff) index.
_COUNTERPART = """EXISTS (
    SELECT 1 FROM unnest(%(others)s::uuid[]) o(team)
    CROSS JOIN LATERAL (
        SELECT g.fixture_id,g.competition_id FROM football.product_fixtures g
        WHERE g.home_team_id=o.team
          AND g.kickoff_at BETWEEN f.kickoff_at-%(window)s AND f.kickoff_at+%(window)s
        UNION ALL
        SELECT g.fixture_id,g.competition_id FROM football.product_fixtures g
        WHERE g.away_team_id=o.team
          AND g.kickoff_at BETWEEN f.kickoff_at-%(window)s AND f.kickoff_at+%(window)s) g
    WHERE o.team NOT IN (f.home_team_id,f.away_team_id)
      AND g.fixture_id<>f.fixture_id
      AND football.product_competition_root(g.competition_id)
          =football.product_competition_root(f.competition_id))"""
MIN_SHARED_MATCHES = 5  # census threshold, owner-approved 17 November 2026
MIN_PAIRS_PER_SEASON = 3  # preview gate, owner-approved 17 November 2026
BOUNDARY_MATCHES = 3
MIN_PROVIDER_ALIGNED = 5
MIN_CORROBORATION_ALIGNED = 3  # Soccerway team admission minimum (schedule corroboration)
# Beyond this a connected chain of candidate pairs is held: it more likely links
# distinct clubs than one club under many IDs.
MAX_GROUP_SIZE = 8
# Providers whose trusted mappings feed scheduled and live sync.
SYNC_PROVIDERS = ("fotmob", "pitchapi", "soccerway", "api_football")
_FAMILY = {"soccerway": "livesport", "flashscore": "livesport"}
_GENERIC = frozenset({"fc", "cf", "sc", "ac", "afc", "club", "cd", "ud", "sd", "fk", "sk"})

_TEAM_ROOTS_CTE = """
team_merge_edges AS MATERIALIZED (
    SELECT DISTINCT ON (absorbed_team_id) absorbed_team_id, survivor_team_id, disposition
    FROM football.product_team_merge_decisions
    WHERE reverses_decision_id IS NULL AND decided_at <= statement_timestamp()
    ORDER BY absorbed_team_id, decided_at DESC, decision_id DESC
),
team_roots_walk AS (
    SELECT absorbed_team_id AS team_id, survivor_team_id AS root_id,
           ARRAY[absorbed_team_id] AS visited
    FROM team_merge_edges
    WHERE disposition = 'MERGED'
    UNION ALL
    SELECT w.team_id, e.survivor_team_id, w.visited || e.survivor_team_id
    FROM team_roots_walk w
    JOIN team_merge_edges e ON e.absorbed_team_id = w.root_id
    WHERE e.disposition = 'MERGED' AND NOT (e.survivor_team_id = ANY(w.visited))
),
team_roots AS MATERIALIZED (
    SELECT DISTINCT ON (team_id) team_id, root_id
    FROM team_roots_walk
    ORDER BY team_id, array_length(visited, 1) DESC
)
"""

# One provider team ID's observed matches against one canonical team's copies:
# kickoff within the pair window, the same side and a mapped opponent of the same
# merge group. A native already bound to a fixture of a third team is a conflict.
_ALIGNMENT = f"""
WITH RECURSIVE {_TEAM_ROOTS_CTE},
observed_raw AS (
    SELECT o.provider_match_id, o.kickoff_at, o.observed_at,
           true AS home, o.provider_away_team_id AS opponent_native
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code = %(provider)s AND o.provider_home_team_id = %(native)s
    UNION ALL
    SELECT o.provider_match_id, o.kickoff_at, o.observed_at,
           false AS home, o.provider_home_team_id AS opponent_native
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code = %(provider)s AND o.provider_away_team_id = %(native)s
      AND o.provider_home_team_id <> %(native)s
), observed AS (
    SELECT DISTINCT ON (provider_match_id) provider_match_id, kickoff_at, home, opponent_native
    FROM observed_raw
    ORDER BY provider_match_id, observed_at DESC
), copies AS (
    SELECT c.fixture_id, c.kickoff_at, c.home_team_id = %(team)s AS home,
           CASE WHEN c.home_team_id = %(team)s THEN c.away_team_id ELSE c.home_team_id END
               AS opponent
    FROM (__COPIES__) c
), aligned AS (
    SELECT o.provider_match_id, c.fixture_id
    FROM observed o
    JOIN copies c ON c.home = o.home
     AND c.kickoff_at BETWEEN o.kickoff_at - %(window)s AND o.kickoff_at + %(window)s
    JOIN football.providers p ON p.code = %(provider)s
    JOIN football.product_effective_team_mappings m
      ON m.provider_id = p.id AND m.provider_team_id = o.opponent_native AND m.valid_to IS NULL
    LEFT JOIN team_roots tr_m ON tr_m.team_id = m.effective_team_id
    LEFT JOIN team_roots tr_c ON tr_c.team_id = c.opponent
    WHERE coalesce(tr_m.root_id, m.effective_team_id) = coalesce(tr_c.root_id, c.opponent)
)
SELECT count(DISTINCT a.fixture_id),
       count(DISTINCT a.provider_match_id) FILTER (WHERE EXISTS (
           SELECT 1 FROM football.match_provider_mappings bound
           JOIN football.providers p ON p.id = bound.provider_id AND p.code = %(provider)s
           JOIN football.product_fixtures f ON f.fixture_id = bound.match_id
           WHERE bound.provider_match_id = a.provider_match_id AND bound.valid_to IS NULL
             AND NOT (%(team)s IN (f.home_team_id, f.away_team_id)
                      OR %(other)s IN (f.home_team_id, f.away_team_id))))
FROM aligned a
"""

_COPIES = team_merge._TEAM_COPIES  # serving fixtures plus eligible history-only copies


def _sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _family(provider: str) -> str:
    return _FAMILY.get(provider, provider)


@dataclass
class PairEvaluation:
    teams: tuple[UUID, UUID]
    contract: str | None = None
    status: str = "HELD"
    reasons: list[str] = field(default_factory=list)
    survivor: UUID | None = None
    absorbed: UUID | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    evidence_sha256: str | None = None
    natives: int = 0
    superseded: frozenset[str] = frozenset()
    group: str | None = None
    group_teams: tuple[UUID, ...] = ()
    # Live merges the survivor already holds (LINEAGE_DECISION), revalidated at apply.
    lineage: tuple[str, ...] = ()
    # JOINT_DEPENDENT_TEAM_MERGES: the closure applied with this merge in one
    # transaction, and the roots its merges give their teams (judged at apply).
    closure: str | None = None
    closure_plan: tuple[tuple[UUID, UUID], ...] = ()

    @property
    def eligible(self) -> bool:
        return self.status == "ELIGIBLE"

    def record(self) -> dict[str, Any]:
        return {
            "teams": [str(team) for team in self.teams],
            "contract": self.contract,
            "status": self.status,
            "reasons": sorted(set(self.reasons)),
            "survivor_team_id": str(self.survivor) if self.survivor else None,
            "absorbed_team_id": str(self.absorbed) if self.absorbed else None,
            "evidence_sha256": self.evidence_sha256,
            "contradicted_natives": self.natives,
            "group": self.group,
            "group_teams": [str(team) for team in self.group_teams],
            "superseded_quarantines": sorted(self.superseded),
            "merge_lineage": list(self.lineage),
            "closure": self.closure,
            "closure_plan": [[str(team), str(root)] for team, root in self.closure_plan],
        }

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> PairEvaluation:
        """A planned evaluation restored from its record. Applying it rebuilds and
        compares the evidence under the identity fence, so a stale plan is refused,
        never applied."""
        teams = tuple(UUID(team) for team in record["teams"])
        assert len(teams) == 2
        return cls(
            (teams[0], teams[1]),
            contract=record["contract"],
            status=record["status"],
            reasons=list(record["reasons"]),
            survivor=UUID(record["survivor_team_id"]) if record["survivor_team_id"] else None,
            absorbed=UUID(record["absorbed_team_id"]) if record["absorbed_team_id"] else None,
            evidence_sha256=record["evidence_sha256"],
            natives=record["contradicted_natives"],
            superseded=frozenset(record.get("superseded_quarantines", [])),
            group=record["group"],
            group_teams=tuple(UUID(team) for team in record.get("group_teams", [])),
            lineage=tuple(record.get("merge_lineage", [])),
            closure=record.get("closure"),
            closure_plan=tuple(
                (UUID(team), UUID(root)) for team, root in record.get("closure_plan", [])
            ),
        )


# Duplicate pairs behind open team-mapping contradictions: the provider team ID
# maps to one canonical team while the native matched a fixture of another.
_CONTRADICTION_PAIRS = f"""
WITH RECURSIVE {_TEAM_ROOTS_CTE},
contradicted AS MATERIALIZED (
    SELECT s.provider_code, s.provider_match_id, d.candidate_fixture_id
    FROM football.native_identity_states s
    JOIN football.product_provider_mapping_decisions d ON d.decision_id = s.open_contradiction_id
    WHERE s.state = 'CONTRADICTED' AND d.reason = %s
), latest_obs AS MATERIALIZED (
    SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
           o.provider_code, o.provider_match_id, o.provider_home_team_id, o.provider_away_team_id
    FROM football.product_provider_fixture_observations o
    JOIN contradicted c
      ON c.provider_code = o.provider_code AND c.provider_match_id = o.provider_match_id
    ORDER BY o.provider_code, o.provider_match_id, o.observed_at DESC
)
SELECT c.provider_code, c.provider_match_id, side.fixture_team, m.effective_team_id
FROM contradicted c
JOIN latest_obs obs
  ON obs.provider_code = c.provider_code AND obs.provider_match_id = c.provider_match_id
JOIN football.product_fixtures f ON f.fixture_id = c.candidate_fixture_id
JOIN LATERAL (VALUES (obs.provider_home_team_id, f.home_team_id),
                     (obs.provider_away_team_id, f.away_team_id)) side(native, fixture_team) ON true
JOIN football.providers p ON p.code = c.provider_code
JOIN football.product_effective_team_mappings m
  ON m.provider_id = p.id AND m.provider_team_id = side.native AND m.valid_to IS NULL
LEFT JOIN team_roots tr_m ON tr_m.team_id = m.effective_team_id
LEFT JOIN team_roots tr_f ON tr_f.team_id = side.fixture_team
WHERE m.effective_team_id <> side.fixture_team
  AND coalesce(tr_m.root_id, m.effective_team_id) <> coalesce(tr_f.root_id, side.fixture_team)
"""


def discover(
    connection: Connection[Any],
    census: dict[str, Any] | None = None,
    proposed: Iterable[tuple[UUID, UUID]] = (),
) -> dict[tuple[UUID, UUID], int]:
    """Candidate pairs: duplicates behind open contradictions, census candidates,
    crosswalks proposed by provisional team admission, and the other-side teams of
    duplicate resolutions and impossible-schedule quarantine twins.

    The value is the number of contradicted natives the pair explains.
    """
    natives: dict[tuple[UUID, UUID], set[tuple[str, str]]] = {}
    for provider, native, fixture_team, mapped_team in connection.execute(
        _CONTRADICTION_PAIRS, (TEAM_CONTRADICTION,)
    ):
        natives.setdefault(team_merge._team_pair(fixture_team, mapped_team), set()).add(
            (provider, native)
        )
    pairs = {pair: len(found) for pair, found in natives.items()}
    for candidate in (census or {}).get("candidates", []):
        left, right = map(UUID, candidate["teams"])
        pairs.setdefault(team_merge._team_pair(left, right), 0)
    for left, right in proposed:
        pairs.setdefault(team_merge._team_pair(left, right), 0)
    names: dict[UUID, str] | None = None
    found = [
        *connection.execute(_RESOLUTION_PAIRS, {"window": int(PAIR_WINDOW.total_seconds())}),
        *connection.execute(_QUARANTINE_TWIN_PAIRS),
    ]
    if found:
        names = _names(connection, {team for row in found for team in row})
    for left, right in found:
        # Category markers still separate women's, youth and reserve sides.
        if names is not None and category(names.get(left, "")) == category(names.get(right, "")):
            pairs.setdefault(team_merge._team_pair(left, right), 0)
    return merge_roots(connection, pairs)


def merge_roots(
    connection: Connection[Any], pairs: dict[tuple[UUID, UUID], int]
) -> dict[tuple[UUID, UUID], int]:
    """Candidate pairs restated between current merge roots.

    Census, admission and resolution candidates are found on stored team IDs, so a pair
    already merged by a live MERGED decision would otherwise come back as a hold
    (EARLIER_MERGE_DECISION) and hold its whole group. Such pairs are settled and are
    dropped; a pair naming an absorbed team is evaluated against that team's survivor.
    """
    teams = sorted({team for pair in pairs for team in pair})
    if not teams:
        return pairs
    root = dict(
        connection.execute(
            """SELECT t, football.product_team_merge_at(t, statement_timestamp())
               FROM unnest(%s::uuid[]) t""",
            (teams,),
        ).fetchall()
    )
    restated: dict[tuple[UUID, UUID], int] = {}
    for (left, right), count in pairs.items():
        left, right = root.get(left, left), root.get(right, right)
        if left == right:
            continue
        pair = team_merge._team_pair(left, right)
        restated[pair] = restated.get(pair, 0) + count
    return restated


def _names(connection: Connection[Any], teams: Iterable[UUID]) -> dict[UUID, str]:
    return team_merge._team_names(connection, set(teams))


def name_support(left: str | None, right: str | None) -> dict[str, Any]:
    """Name similarity is recorded as supporting evidence only; it never decides."""
    words = [
        {word for word in normalize_team_name(name or "").split() if word not in _GENERIC}
        for name in (left, right)
    ]
    shared = sorted(words[0] & words[1])
    union = words[0] | words[1]
    return {"shared_words": shared, "jaccard": round(len(shared) / len(union), 3) if union else 0}


def _copies(connection: Connection[Any], team: UUID) -> list[tuple[Any, ...]]:
    return sorted(
        (
            (fixture, competition, kickoff, home, away)
            for fixture, competition, kickoff, _, _, _, home, away in team_merge.team_copies(
                connection, team
            )
        ),
        key=lambda row: (row[2], str(row[0])),
    )


def _upcoming_verified(connection: Connection[Any], team: UUID) -> int:
    row = connection.execute(
        """SELECT (
               SELECT count(*) FROM football.product_fixtures
               WHERE home_team_id = %(team)s AND kickoff_at > statement_timestamp()
                 AND identity_status = 'VERIFIED' AND status IN ('SCHEDULED', 'LIVE')
           ) + (
               SELECT count(*) FROM football.product_fixtures
               WHERE away_team_id = %(team)s AND home_team_id <> %(team)s
                 AND kickoff_at > statement_timestamp()
                 AND identity_status = 'VERIFIED' AND status IN ('SCHEDULED', 'LIVE')
           )""",
        {"team": team},
    ).fetchone()
    return int(row[0]) if row else 0


# A fixture quarantined as an impossible schedule because the pair played one
# match twice: a twin at the same competition and kickoff with the same opponent
# on the same side and the other ID of the pair.
def _planned_root(team: str) -> str:
    """A team's merge root, or the root a planned dependent closure gives it."""
    now = f"football.product_team_merge_at({team}, statement_timestamp())"
    return (
        f"COALESCE((SELECT p.root FROM unnest(%(plan_teams)s::uuid[],%(plan_roots)s::uuid[])"
        f" p(team, root) WHERE p.team={now}), {now})"
    )


# A quarantined copy is explained by the club's own duplicate when another copy shares
# competition root, kickoff and the club's side, and the opponents on the other side
# are one club: the same merge root, or (JOINT_DEPENDENT_TEAM_MERGES) the root a
# dependent closure in the same plan gives them. The last two columns name the
# opponents' current roots, so a closure knows which other merges it relies on.
# The copy of the match under the other ID: the exact kickoff for an impossible-schedule
# quarantine; for a provisional provider-identity quarantine the same UTC day, since
# those providers list some kickoffs at another time (owner same-day rule, #888).
_TWIN_KICKOFF = """
     g.kickoff_at>=date_trunc('day',f.kickoff_at AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
 AND g.kickoff_at<(date_trunc('day',f.kickoff_at AT TIME ZONE 'UTC')
                  + interval '1 day') AT TIME ZONE 'UTC'
 AND (g.kickoff_at=f.kickoff_at OR r.resolution_status='AMBIGUOUS_QUARANTINED')"""

_EXPLAINED_QUARANTINES = f"""
SELECT DISTINCT f.fixture_id::text,
       football.product_team_merge_at(CASE WHEN side.home THEN f.away_team_id
                                           ELSE f.home_team_id END, statement_timestamp()),
       football.product_team_merge_at(CASE WHEN side.home THEN g.away_team_id
                                           ELSE g.home_team_id END, statement_timestamp())
FROM football.fixture_identity_resolutions r
JOIN football.product_fixtures f ON f.fixture_id=r.member_fixture_id
JOIN football.product_fixtures g
  ON g.fixture_id<>f.fixture_id
 AND football.product_competition_root(g.competition_id)
     = football.product_competition_root(f.competition_id)
 AND {_TWIN_KICKOFF}
CROSS JOIN LATERAL (VALUES (true), (false)) side(home)
WHERE r.active AND {team_merge.SUPERSEDABLE_QUARANTINES.replace("resolution_", "r.resolution_")}
  AND (f.home_team_id = ANY(%(teams)s) OR f.away_team_id = ANY(%(teams)s))
  -- RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1: the opponent is the same club when
  -- both copies resolve to one merge root (an opponent duplicate already merged).
  AND ((side.home AND g.home_team_id<>f.home_team_id
        AND g.home_team_id = ANY(%(teams)s) AND f.home_team_id = ANY(%(teams)s)
        AND {_planned_root("g.away_team_id")} = {_planned_root("f.away_team_id")})
    OR (NOT side.home AND g.away_team_id<>f.away_team_id
        AND g.away_team_id = ANY(%(teams)s) AND f.away_team_id = ANY(%(teams)s)
        AND {_planned_root("g.home_team_id")} = {_planned_root("f.home_team_id")}))
"""

# JOINT_DEPENDENT_TEAM_MERGES: while a plan judges dependent closures, the roots the
# closures being considered would give their teams, and the opponent pairs each
# explanation relied on.
_PLANNED: ContextVar[dict[UUID, UUID] | None] = ContextVar("planned_roots", default=None)
_RELIED_ON: ContextVar[set[tuple[UUID, UUID]] | None] = ContextVar("relied_on", default=None)


@contextmanager
def planned_roots(plan: dict[UUID, UUID]) -> Iterator[set[tuple[UUID, UUID]]]:
    """Judge quarantines as if ``plan``'s merges were applied; yields the opponent
    pairs the explanations relied on that are not one club today."""
    relied: set[tuple[UUID, UUID]] = set()
    tokens = (_PLANNED.set(plan), _RELIED_ON.set(relied))
    try:
        yield relied
    finally:
        _RELIED_ON.reset(tokens[1])
        _PLANNED.reset(tokens[0])


# RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1: an active fixture duplicate resolution
# already decided two fixtures are one match. When the copies share competition,
# kickoff and one side's club, the teams on the other side are copies of one club:
# a candidate pair (the gates still decide). This surfaces an ID of the club that
# no contradiction or census names, so its group forms whole.
_RESOLUTION_PAIRS = f"""
WITH RECURSIVE {_TEAM_ROOTS_CTE},
comp_roots AS MATERIALIZED (
    SELECT competition_id, root_competition_id
    FROM football.competition_identity_redirects
    WHERE reversed_at IS NULL
)
SELECT DISTINCT
       CASE WHEN m.home_team_id<>p.home_team_id THEN m.home_team_id ELSE m.away_team_id END,
       CASE WHEN m.home_team_id<>p.home_team_id THEN p.home_team_id ELSE p.away_team_id END
FROM football.fixture_identity_resolutions r
JOIN football.product_fixtures m ON m.fixture_id=r.member_fixture_id
JOIN football.product_fixtures p ON p.fixture_id=r.representative_fixture_id
LEFT JOIN comp_roots cm ON cm.competition_id = m.competition_id
LEFT JOIN comp_roots cp ON cp.competition_id = p.competition_id
LEFT JOIN team_roots mah ON mah.team_id = m.home_team_id
LEFT JOIN team_roots pah ON pah.team_id = p.home_team_id
LEFT JOIN team_roots maa ON maa.team_id = m.away_team_id
LEFT JOIN team_roots paa ON paa.team_id = p.away_team_id
WHERE r.active AND r.resolution_status='DUPLICATE_RESOLVED'
  AND r.member_fixture_id<>r.representative_fixture_id
  AND coalesce(cm.root_competition_id, m.competition_id)
      = coalesce(cp.root_competition_id, p.competition_id)
  AND abs(extract(epoch FROM m.kickoff_at-p.kickoff_at)) <= %(window)s
  AND ((coalesce(maa.root_id, m.away_team_id) = coalesce(paa.root_id, p.away_team_id)
        AND coalesce(mah.root_id, m.home_team_id) <> coalesce(pah.root_id, p.home_team_id))
    OR (coalesce(mah.root_id, m.home_team_id) = coalesce(pah.root_id, p.home_team_id)
        AND coalesce(maa.root_id, m.away_team_id) <> coalesce(paa.root_id, p.away_team_id)))
"""


# JOINT_DEPENDENT_TEAM_MERGES: an impossible-schedule quarantine names its own cause.
# When the quarantined fixture and another fixture share competition, exact kickoff
# and one side's club, the teams on the other side are copies of one club: a
# candidate pair (the gates still decide). Without it the quarantine holds the merges
# around that club while nothing ever proposes the merge that would settle it.
_QUARANTINE_TWIN_PAIRS = f"""
WITH RECURSIVE {_TEAM_ROOTS_CTE},
comp_roots AS MATERIALIZED (
    SELECT competition_id, root_competition_id
    FROM football.competition_identity_redirects
    WHERE reversed_at IS NULL
)
SELECT DISTINCT
       CASE WHEN home.same THEN f.away_team_id ELSE f.home_team_id END,
       CASE WHEN home.same THEN g.away_team_id ELSE g.home_team_id END
FROM football.fixture_identity_resolutions r
JOIN football.product_fixtures f ON f.fixture_id=r.member_fixture_id
JOIN football.product_fixtures g
  ON g.fixture_id<>f.fixture_id
 AND {_TWIN_KICKOFF}
LEFT JOIN comp_roots cf ON cf.competition_id = f.competition_id
LEFT JOIN comp_roots cg ON cg.competition_id = g.competition_id
LEFT JOIN team_roots fah ON fah.team_id = f.home_team_id
LEFT JOIN team_roots gah ON gah.team_id = g.home_team_id
LEFT JOIN team_roots faa ON faa.team_id = f.away_team_id
LEFT JOIN team_roots gaa ON gaa.team_id = g.away_team_id
CROSS JOIN LATERAL (VALUES (
    coalesce(fah.root_id, f.home_team_id) = coalesce(gah.root_id, g.home_team_id),
    coalesce(faa.root_id, f.away_team_id) = coalesce(gaa.root_id, g.away_team_id)
)) home(same, away_same)
WHERE r.active AND {team_merge.SUPERSEDABLE_QUARANTINES.replace("resolution_", "r.resolution_")}
  AND coalesce(cf.root_competition_id, f.competition_id)
      = coalesce(cg.root_competition_id, g.competition_id)
  AND home.same <> home.away_same
"""


# Explanations already read in this evaluation pass, by the club's IDs and the planned
# roots: every pair of a group asks about the same club. Never set while merging.
_EXPLAINED: ContextVar[dict[Any, list[tuple[Any, ...]]] | None] = ContextVar(
    "explained_quarantines", default=None
)


def explained_quarantines(connection: Connection[Any], teams: Sequence[UUID]) -> frozenset[str]:
    """Quarantines the duplicate itself caused (the owner's quarantine scope rule).

    ``teams`` are the IDs of one club: a pair, or every member of a group.
    """
    plan = _PLANNED.get() or {}
    known = _EXPLAINED.get()
    key = (frozenset(teams), frozenset(plan.items()))
    rows = known.get(key) if known is not None else None
    if rows is None:
        rows = connection.execute(
            _EXPLAINED_QUARANTINES,
            {"teams": list(teams), "plan_teams": list(plan), "plan_roots": list(plan.values())},
        ).fetchall()
        if known is not None:
            known[key] = rows
    relied = _RELIED_ON.get()
    if relied is not None:
        relied.update((left, right) for _, left, right in rows if left != right)
    return frozenset(row[0] for row in rows)


def _exclusions(
    connection: Connection[Any],
    teams: tuple[UUID, UUID],
    club: Sequence[UUID] = (),
) -> list[str]:
    """V1.1 exclusions shared by every contract; ``club`` is the group's IDs.

    Earlier merge decisions are checked by ``merge_lineage_holds``.
    """
    a, b = teams
    reasons: list[str] = []
    explained = explained_quarantines(connection, club or teams)
    others = {team: [other for other in (club or teams) if other != team] for team in teams}
    for team in teams:
        # CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1: a quarantine that only marks the row
        # as a duplicate copy of another fixture stays on that row and is unchanged by
        # a merge; every other quarantine (a disputed or corrupt result) still holds.
        # The copy may also carry a kickoff error (DUPLICATE_COPY_DETAILS).
        quarantined = connection.execute(
            """WITH team_fixtures AS (
                   SELECT fixture_id FROM football.product_fixtures WHERE home_team_id = %(team)s
                   UNION ALL
                   SELECT fixture_id FROM football.product_fixtures
                   WHERE away_team_id = %(team)s AND home_team_id <> %(team)s
               )
               SELECT 1 FROM team_fixtures f
               JOIN football.product_result_quarantines q ON q.fixture_id = f.fixture_id
               WHERE q.released_at IS NULL
                 AND NOT (q.reason='OPERATOR_HOLD'
                          AND coalesce(q.evidence->>'categories','') <> ''
                          AND string_to_array(q.evidence->>'categories','+')
                              && %(copies)s::text[]
                          AND string_to_array(q.evidence->>'categories','+')
                              <@ %(details)s::text[])
               LIMIT 1""",
            {
                "team": team,
                "copies": list(DUPLICATE_COPY_QUARANTINES),
                "details": list(DUPLICATE_COPY_DETAILS),
            },
        ).fetchone()
        if quarantined:
            reasons.append(f"QUARANTINED_RESULT:{team}")
        held = connection.execute(
            """WITH team_fixtures AS (
                   SELECT fixture_id FROM football.product_fixtures WHERE home_team_id = %(team)s
                   UNION ALL
                   SELECT fixture_id FROM football.product_fixtures
                   WHERE away_team_id = %(team)s AND home_team_id <> %(team)s
               )
               SELECT r.resolution_status FROM team_fixtures f
               JOIN football.fixture_identity_resolutions r ON r.member_fixture_id = f.fixture_id
               WHERE r.active
                 AND r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                 -- AUTONOMOUS_DUPLICATE_PREREQUISITES_V1: a provisional provider-identity
                 -- quarantine stays on its row and a merge leaves it unchanged; one on a
                 -- copy of a match the other ID holds is judged with the pair instead.
                 AND NOT (r.resolution_status='AMBIGUOUS_QUARANTINED'
                          AND r.resolution_reason='PROVISIONAL_PROVIDER_IDENTITY')
                 AND f.fixture_id::text <> ALL(%(explained)s) LIMIT 1""",
            {"team": team, "explained": list(explained)},
        ).fetchone()
        if held:
            reasons.append(f"ACTIVE_RESOLUTION:{held[0]}:{team}")
        # CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1: only a provisional fixture that could
        # be the same match as another ID's fixture is unresolved identity for the merge.
        provisional = connection.execute(
            # One branch per side, so each uses its (team, kickoff) index.
            f"""SELECT 1 FROM (
                    SELECT f.* FROM football.product_fixtures f
                    WHERE f.home_team_id=%(team)s AND f.kickoff_at > statement_timestamp()
                    UNION ALL
                    SELECT f.* FROM football.product_fixtures f
                    WHERE f.away_team_id=%(team)s AND f.kickoff_at > statement_timestamp()
                ) f
                WHERE f.identity_status<>'VERIFIED' AND {_COUNTERPART} LIMIT 1""",
            {"team": team, "others": others[team], "window": COUNTERPART_WINDOW},
        ).fetchone()
        if provisional:
            reasons.append(f"PROVISIONAL_UPCOMING_FIXTURE:{team}")
    # Unresolved fixture identity, minus contradictions this pair itself causes
    # (SCOPE_DUPLICATE_CAUSED_CONTRADICTIONS_V1).
    # CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1: an open review on an upcoming fixture
    # counts only when another ID of the club has a fixture that could be that match;
    # a kickoff question about a fixture only one ID plays leaves identity untouched.
    unrelated = connection.execute(
        f"""WITH pair_fixtures AS (
                SELECT fixture_id, home_team_id, away_team_id, competition_id, kickoff_at
                FROM football.product_fixtures
                WHERE home_team_id IN (%(a)s, %(b)s) AND kickoff_at > statement_timestamp()
                UNION
                SELECT fixture_id, home_team_id, away_team_id, competition_id, kickoff_at
                FROM football.product_fixtures
                WHERE away_team_id IN (%(a)s, %(b)s) AND kickoff_at > statement_timestamp()
            )
            SELECT count(*) FROM football.native_identity_states s
            JOIN pair_fixtures f ON f.fixture_id=s.candidate_fixture_id
            LEFT JOIN football.product_provider_mapping_decisions d
              ON d.decision_id=s.open_contradiction_id
            WHERE s.state IN ('CONTRADICTED','REVIEW_REQUIRED')
              AND NOT (s.state='CONTRADICTED' AND d.reason=%(reason)s
                       AND football.native_contradiction_explained_by(s.provider_code,
                               s.provider_match_id,%(a)s,%(b)s))
              AND (s.state='CONTRADICTED' OR {_COUNTERPART})""",
        {
            "a": a,
            "b": b,
            "reason": TEAM_CONTRADICTION,
            "others": [team for team in (club or teams)],
            "window": COUNTERPART_WINDOW,
        },
    ).fetchone()
    if unrelated and unrelated[0]:
        reasons.append(f"UNRESOLVED_UPCOMING_FIXTURE_IDENTITY:{unrelated[0]}")
    return reasons


# Matches the other team shares with an absorbed lineage member that the lineage root
# does not hold: the survivor gate pairs only the root's copies, so merging would
# leave the root with the match twice.
_UNPAIRED_MEMBER_MATCHES = f"""
SELECT count(*) FROM ({_COPIES.replace("%(team)s", "%(member)s")}) m
JOIN ({_COPIES.replace("%(team)s", "%(other)s")}) o
  ON o.competition_id=m.competition_id AND o.kickoff_at::date=m.kickoff_at::date
WHERE NOT EXISTS (
    SELECT 1 FROM ({_COPIES.replace("%(team)s", "%(root)s")}) r
    WHERE r.competition_id=m.competition_id AND r.kickoff_at::date=m.kickoff_at::date)
"""


def merge_lineage(
    connection: Connection[Any], team: UUID, own: Iterable[UUID] = ()
) -> list[tuple[str, UUID]] | None:
    """The live merges ``team`` survives, or None when its merge history blocks a merge.

    AMEND_TEAM_MERGE_POLICY_SUBSEQUENT_MERGES_V1: a current canonical team whose every
    decision is a MERGED it survived, each still in force, is a clean lineage root and
    may survive a later merge. A team that was absorbed, or that has a reversed or
    superseded decision, keeps EARLIER_MERGE_DECISION. ``own`` are the decisions of
    the group being applied.
    """
    rows = connection.execute(
        """SELECT d.decision_id::text, d.disposition, d.survivor_team_id, d.absorbed_team_id,
                  (football.product_team_merge_current(d.absorbed_team_id, 'infinity')).decision_id
                      = d.decision_id
           FROM football.product_team_merge_decisions d
           WHERE %s IN (d.survivor_team_id, d.absorbed_team_id)
             AND d.decision_id::text <> ALL(%s)
           ORDER BY d.decided_at, d.decision_id""",
        (team, [str(decision) for decision in own]),
    ).fetchall()
    if any(row[1] != "MERGED" or row[2] != team or not row[4] for row in rows):
        return None
    return [(row[0], row[3]) for row in rows]


def merge_lineage_holds(
    connection: Connection[Any],
    teams: tuple[UUID, UUID],
    survivor: UUID | None,
    own: Iterable[UUID] = (),
) -> tuple[list[str], tuple[str, ...]]:
    """Holds and lineage for a pair under AMEND_TEAM_MERGE_POLICY_SUBSEQUENT_MERGES_V1.

    A clean lineage root may only survive: merge chains are refused and existing
    redirects are never re-pointed. The other team is checked against every member
    the root absorbed, so a later merge cannot join clubs the earlier evidence never
    compared. Returns the reasons and the root's live decision IDs.
    """
    own = list(own)
    lineages = {team: merge_lineage(connection, team, own) for team in teams}
    reasons = [f"EARLIER_MERGE_DECISION:{team}" for team in teams if lineages[team] is None]
    roots = [team for team in teams if lineages[team]]
    if reasons or not roots:
        return reasons, ()
    if len(roots) > 1:
        return ["MULTIPLE_LINEAGE_ROOTS"], ()
    (root,) = roots
    lineage = lineages[root] or []
    other = teams[1] if root == teams[0] else teams[0]
    if survivor is not None and survivor != root:
        reasons.append(f"LINEAGE_ROOT_NOT_SURVIVOR:{root}")
    names = _names(connection, [other, *(member for _, member in lineage)])
    for _, member in lineage:
        meets = connection.execute(
            """SELECT count(*) FROM football.product_fixtures
               WHERE (home_team_id,away_team_id) IN ((%(a)s,%(b)s),(%(b)s,%(a)s))""",
            {"a": member, "b": other},
        ).fetchone()
        if meets and meets[0]:
            reasons.append(f"LINEAGE_MEMBERS_MEET:{member}:{other}")
        elif _same_day(connection, (member, other)):
            reasons.append(f"LINEAGE_MEMBERS_SAME_DAY:{member}:{other}")
        unpaired = connection.execute(
            _UNPAIRED_MEMBER_MATCHES, {"member": member, "other": other, "root": root}
        ).fetchone()
        if unpaired and unpaired[0]:
            reasons.append(f"LINEAGE_UNPAIRED_MEMBER_MATCH:{member}:{unpaired[0]}")
        if category(names.get(member, "")) != category(names.get(other, "")):
            reasons.append(f"LINEAGE_CATEGORY_MARKERS_DIFFER:{member}")
    return reasons, tuple(decision for decision, _ in lineage)


# Eligible history per team, computed once per evaluation pass. The history function
# is opaque PL/pgSQL, so a per-team filter recomputes every match's history decision
# (about a minute per call on the operating database).
_TEAM_HISTORY: ContextVar[dict[UUID, tuple[int, float]] | None] = ContextVar(
    "team_history", default=None
)
_TEAM_HISTORY_SQL = """
SELECT team, count(*),
       coalesce(extract(epoch FROM max(kickoff_at)-min(kickoff_at))/86400, 0)
FROM (SELECT DISTINCT h.fixture_id, side.team, h.kickoff_at
      FROM football.product_eligible_history_at(statement_timestamp()) h
      CROSS JOIN LATERAL (VALUES (h.home_team_id),(h.away_team_id)) side(team)) history
GROUP BY team
"""


@contextmanager
def team_history_pass(connection: Connection[Any]) -> Iterator[None]:
    """Serve tie-break history from one set-based read for the enclosed evaluation."""
    with shared_team_history(connection), team_merge.copies_pass():
        token = _EXPLAINED.set({})
        try:
            yield
        finally:
            _EXPLAINED.reset(token)


@contextmanager
def shared_team_history(connection: Connection[Any]) -> Iterator[None]:
    """One whole-history read (1-2 minutes) for every evaluation pass of one plan."""
    if _TEAM_HISTORY.get() is not None:
        yield
        return
    profiles = {
        team: (int(count), float(span))
        for team, count, span in connection.execute(_TEAM_HISTORY_SQL).fetchall()
    }
    token = _TEAM_HISTORY.set(profiles)
    try:
        yield
    finally:
        _TEAM_HISTORY.reset(token)


def _team_history(connection: Connection[Any], team: UUID) -> tuple[int, float]:
    cached = _TEAM_HISTORY.get()
    if cached is not None:
        return cached.get(team, (0, 0.0))
    row = connection.execute(
        """SELECT count(*), coalesce(extract(epoch FROM max(kickoff_at)-min(kickoff_at))/86400, 0)
           FROM football.product_eligible_team_history_at(
               statement_timestamp(),ARRAY[%s]::uuid[])""",
        (team,),
    ).fetchone()
    assert row is not None
    return int(row[0]), float(row[1])


def _tiebreak_profile(connection: Connection[Any], team: UUID) -> tuple[int, int, float, int]:
    """Verified identity, eligible history, continuous span (days), dependents."""
    history = _team_history(connection, team)
    dependents = connection.execute(
        """WITH team_fixtures AS (
               SELECT fixture_id FROM football.product_fixtures WHERE home_team_id = %(t)s
               UNION ALL
               SELECT fixture_id FROM football.product_fixtures
               WHERE away_team_id = %(t)s AND home_team_id <> %(t)s
           )
           SELECT (SELECT count(*) FROM team_fixtures)
                + (SELECT count(*) FROM football.product_forecasts fc
                   JOIN team_fixtures f ON f.fixture_id = fc.fixture_id)""",
        {"t": team},
    ).fetchone()
    assert dependents is not None
    verified = 0 if _provider_scoped(team, connection) else 1
    return verified, history[0], history[1], int(dependents[0])


def _tiebreak(connection: Connection[Any], teams: Sequence[UUID]) -> UUID | None:
    """APPROVE_TEAM_GROUP_MERGE_QUARANTINE_SCOPE_AND_SURVIVOR_TIEBREAK_V1, in order."""
    profiles = {team: _tiebreak_profile(connection, team) for team in teams}
    candidates = list(teams)
    for index in range(4):
        best = max(profiles[team][index] for team in candidates)
        candidates = [team for team in candidates if profiles[team][index] == best]
        if len(candidates) == 1:
            return candidates[0]
    return None


def _survivor(connection: Connection[Any], teams: Sequence[UUID]) -> tuple[UUID | None, list[str]]:
    """Survivor checks name the same ID or abstain; all abstaining uses the tie-break.

    A provisionally admitted team never survives a CONFIRMED one
    (AUTHORIZE_PROVISIONAL_TEAM_ADMISSION_V1): the canonical team already exists.
    A clean lineage root is a survivor check of its own (LINEAGE_DECISION).
    """
    admission = team_admission.states(connection, teams)
    confirmed = [team for team in teams if admission[team] == "CONFIRMED"]
    if len(confirmed) == 1 and len(teams) > 1:
        return confirmed[0], []
    votes: list[UUID] = []
    upcoming = {team: _upcoming_verified(connection, team) for team in teams}
    holders = [team for team, count in upcoming.items() if count]
    if len(holders) > 1:
        return None, ["SPLIT_UPCOMING_SCHEDULE"]
    if holders:
        votes.append(holders[0])
    feeding = {
        team: {
            code
            for (code,) in connection.execute(
                """SELECT DISTINCT p.code FROM football.team_provider_mappings m
                   JOIN football.providers p ON p.id=m.provider_id
                   WHERE m.team_id=%s AND m.valid_to IS NULL AND p.code = ANY(%s)
                     AND football.product_mapping_trusted('team', m.id, m.team_id)""",
                (team, list(SYNC_PROVIDERS)),
            )
        }
        for team in teams
    }
    with_feeds = [team for team, codes in feeding.items() if codes]
    if len(with_feeds) == 1:
        votes.append(with_feeds[0])
    # A clean lineage root keeps its earlier merges in force (LINEAGE_DECISION).
    roots = [team for team in teams if merge_lineage(connection, team)]
    if len(roots) > 1:
        return None, ["MULTIPLE_LINEAGE_ROOTS"]
    votes.extend(roots)
    if not votes:
        chosen = _tiebreak(connection, teams)
        if chosen is None:
            return None, ["SURVIVOR_TIE"]
        votes.append(chosen)
    if len(set(votes)) > 1:
        return None, ["SURVIVOR_CHECKS_DISAGREE"]
    if confirmed and votes[0] not in confirmed:
        return None, ["PROVISIONAL_SURVIVOR"]
    return votes[0], []


def _provider_scoped(team: UUID, connection: Connection[Any]) -> bool:
    return any(
        team == stable_id("provider-scoped-team", code, native)
        for code, native in connection.execute(
            """SELECT p.code,m.provider_team_id FROM football.team_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               WHERE m.team_id=%s AND m.valid_to IS NULL""",
            (team,),
        )
    )


def _alignment(
    connection: Connection[Any], provider: str, native: str, team: UUID, other: UUID
) -> tuple[int, int]:
    row = connection.execute(
        _ALIGNMENT.replace("__COPIES__", _COPIES),
        {
            "provider": provider,
            "native": native,
            "team": team,
            "other": other,
            "window": PAIR_WINDOW,
        },
    ).fetchone()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def _season_start(kickoff: datetime) -> int:
    return int(team_merge.football_season(kickoff)[:4])


def _boundary(
    earlier: list[tuple[Any, ...]], later: list[tuple[Any, ...]]
) -> tuple[dict[str, Any], list[str]]:
    """The last matches of the earlier ID and the first of the later share a competition."""
    left, right = earlier[-BOUNDARY_MATCHES:], later[:BOUNDARY_MATCHES]
    shared = {row[1] for row in left} & {row[1] for row in right}
    gap = _season_start(later[0][2]) - _season_start(earlier[-1][2])
    reasons = []
    if len(left) < BOUNDARY_MATCHES or len(right) < BOUNDARY_MATCHES or not shared or gap > 1:
        reasons.append("CONTINUITY_BOUNDARY_NOT_SHARED")
    return {
        "earlier_last_kickoff": earlier[-1][2].isoformat(),
        "later_first_kickoff": later[0][2].isoformat(),
        "shared_competitions": sorted(str(competition) for competition in shared),
        "season_gap": gap,
    }, reasons


def _provider_continuity(
    connection: Connection[Any], earlier: UUID, later: UUID
) -> tuple[list[dict[str, Any]], list[str]]:
    """Provider team IDs mapped to one side whose matches align with the other side.

    One family must align with at least ``MIN_PROVIDER_ALIGNED`` fixtures and a
    different family corroborate with at least ``MIN_CORROBORATION_ALIGNED``.
    """
    rows: list[dict[str, Any]] = []
    for mapped, other in ((earlier, later), (later, earlier)):
        for provider, native in connection.execute(
            """SELECT p.code,m.provider_team_id FROM football.team_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               WHERE m.team_id=%s AND m.valid_to IS NULL
                 AND football.product_mapping_trusted('team', m.id, m.team_id)""",
            (mapped,),
        ):
            aligned, conflicts = _alignment(connection, provider, native, other, mapped)
            if aligned:
                rows.append(
                    {
                        "provider": provider,
                        "family": _family(provider),
                        "provider_team_id": native,
                        "mapped_team_id": str(mapped),
                        "aligned_fixtures_of_other": aligned,
                        "conflicting_natives": conflicts,
                    }
                )
    clean = [row for row in rows if not row["conflicting_natives"]]
    primary = [row for row in clean if row["aligned_fixtures_of_other"] >= MIN_PROVIDER_ALIGNED]
    support = [
        row for row in clean if row["aligned_fixtures_of_other"] >= MIN_CORROBORATION_ALIGNED
    ]
    reasons = []
    if not primary:
        reasons.append("CONTINUITY_NO_PROVIDER_ALIGNMENT")
    elif not any(row["family"] != first["family"] for first in primary for row in support):
        reasons.append("CONTINUITY_NO_INDEPENDENT_CORROBORATION")
    if len(clean) != len(rows):
        reasons.append("CONTINUITY_PROVIDER_CLAIMS_THIRD_TEAM")
    return rows, reasons


def evaluate_continuity(
    connection: Connection[Any], teams: tuple[UUID, UUID], names: dict[UUID, str]
) -> PairEvaluation:
    """``ProductTeamContinuityMergeV1``: one club under two IDs in consecutive periods."""
    result = PairEvaluation(teams, contract=CONTINUITY_CONTRACT)
    copies = {team: _copies(connection, team) for team in teams}
    if not all(copies.values()):
        result.reasons.append("CONTINUITY_NO_HISTORY_ON_ONE_SIDE")
        return result
    earlier, later = sorted(teams, key=lambda team: copies[team][0][2])
    last_earlier = copies[earlier][-1][2]
    first_later = copies[later][0][2]
    if last_earlier >= first_later:
        return _evaluate_interleaved(connection, teams, names, copies, result)
    meets = connection.execute(
        """SELECT count(*) FROM football.product_fixtures
           WHERE (home_team_id,away_team_id) IN ((%(a)s,%(b)s),(%(b)s,%(a)s))""",
        {"a": earlier, "b": later},
    ).fetchone()
    if meets and meets[0]:
        result.reasons.append(f"TEAMS_MEET:{meets[0]}")
    boundary, boundary_reasons = _boundary(copies[earlier], copies[later])
    result.reasons.extend(boundary_reasons)
    markers = {str(team): sorted(category(names.get(team, ""))) for team in teams}
    if markers[str(teams[0])] != markers[str(teams[1])]:
        result.reasons.append("CATEGORY_MARKERS_DIFFER")
    for team in teams:
        if _provider_scoped(team, connection):
            result.reasons.append(f"PROVIDER_SCOPED_TEAM:{team}")

    continuity, continuity_reasons = _provider_continuity(connection, earlier, later)
    result.reasons.extend(continuity_reasons)

    result.evidence = {
        "contract": CONTINUITY_CONTRACT,
        "decision": CONTINUITY_DECISION,
        "survivor_team_id": str(later),
        "absorbed_team_id": str(earlier),
        "names": {"survivor": names.get(later), "absorbed": names.get(earlier)},
        "name_support": name_support(names.get(later), names.get(earlier)),
        "thresholds": {
            "boundary_matches": BOUNDARY_MATCHES,
            "min_provider_aligned": MIN_PROVIDER_ALIGNED,
            "min_corroboration_aligned": MIN_CORROBORATION_ALIGNED,
            "kickoff_window_minutes": int(PAIR_WINDOW / timedelta(minutes=1)),
        },
        "boundary": boundary,
        "category": markers,
        "provider_continuity": continuity,
        "gate": {"passed": not result.reasons, "failures": sorted(set(result.reasons))},
    }
    result.survivor, result.absorbed = later, earlier
    return result


def _evaluate_interleaved(
    connection: Connection[Any],
    teams: tuple[UUID, UUID],
    names: dict[UUID, str],
    copies: dict[UUID, list[tuple[Any, ...]]],
    result: PairEvaluation,
) -> PairEvaluation:
    """INTERLEAVED_COVERAGE_V1: one club whose providers cover different matches.

    EXPAND_TEAM_IDENTITY_DISCOVERY_BEYOND_SHARED_HISTORY_V1 (owner directive 6 December
    2026). A provider that covers only a club's European or cup matches mints a second ID
    whose history interleaves with the first and shares no stored match. The same
    provider evidence as a continuity merge then decides: a native mapped to one ID
    aligns with the other ID's matches, an independent provider family corroborates and
    no native claims a third team. Two sides never play on one day, never meet, carry
    the same category markers and similar names, so a reserve, youth or women's side or
    another club of one city is never joined.
    """
    reasons = ["CONTINUITY_HISTORIES_OVERLAP"]
    days = [{row[2].date() for row in copies[team]} for team in teams]
    shared_days = len(days[0] & days[1])
    if shared_days:
        reasons.append(f"INTERLEAVED_SAME_DAY:{shared_days}")
    meets = connection.execute(
        """SELECT count(*) FROM football.product_fixtures
           WHERE (home_team_id,away_team_id) IN ((%(a)s,%(b)s),(%(b)s,%(a)s))""",
        {"a": teams[0], "b": teams[1]},
    ).fetchone()
    if meets and meets[0]:
        reasons.append(f"TEAMS_MEET:{meets[0]}")
    markers = {str(team): sorted(category(names.get(team, ""))) for team in teams}
    if markers[str(teams[0])] != markers[str(teams[1])]:
        reasons.append("CATEGORY_MARKERS_DIFFER")
    labels = [{normalize_team_name(names.get(team) or "")} - {""} for team in teams]
    if not similar_names(labels[0], labels[1]):
        reasons.append("INTERLEAVED_NAMES_DIFFER")
    for team in teams:
        if _provider_scoped(team, connection):
            reasons.append(f"PROVIDER_SCOPED_TEAM:{team}")
    survivor, absorbed = sorted(teams, key=lambda team: (-len(copies[team]), str(team)))
    continuity, continuity_reasons = _provider_continuity(connection, absorbed, survivor)
    if not shared_days and not continuity_reasons and len(reasons) == 1:
        reasons = []  # the provider evidence settles the overlap
    reasons.extend(continuity_reasons)
    result.reasons.extend(reasons)
    result.evidence = {
        "contract": CONTINUITY_CONTRACT,
        "decision": CONTINUITY_DECISION,
        "mode": INTERLEAVED_MODE,
        "mode_decision": INTERLEAVED_DECISION,
        "survivor_team_id": str(survivor),
        "absorbed_team_id": str(absorbed),
        "names": {"survivor": names.get(survivor), "absorbed": names.get(absorbed)},
        "name_support": name_support(names.get(survivor), names.get(absorbed)),
        "thresholds": {
            "min_provider_aligned": MIN_PROVIDER_ALIGNED,
            "min_corroboration_aligned": MIN_CORROBORATION_ALIGNED,
            "kickoff_window_minutes": int(PAIR_WINDOW / timedelta(minutes=1)),
        },
        "history_copies": {str(team): len(copies[team]) for team in teams},
        "shared_days": shared_days,
        "category": markers,
        "provider_continuity": continuity,
        "gate": {"passed": not result.reasons, "failures": sorted(set(result.reasons))},
    }
    result.survivor, result.absorbed = survivor, absorbed
    return result


def evaluate_shared(
    connection: Connection[Any],
    teams: tuple[UUID, UUID],
    names: dict[UUID, str],
    survivor: UUID | None = None,
    club: tuple[UUID, ...] = (),
) -> PairEvaluation:
    """``ProductTeamMergeAutomationPolicyV1.1`` through the ``ProductTeamMergeV1`` gate."""
    result = PairEvaluation(teams, contract=SHARED_POLICY)
    if survivor is None:
        survivor, reasons = _survivor(connection, teams)
        result.reasons.extend(reasons)
    if survivor is None:
        return result
    absorbed = teams[1] if survivor == teams[0] else teams[0]
    if _provider_scoped(survivor, connection):
        result.reasons.append(f"PROVIDER_SCOPED_TEAM:{survivor}")
    planned = team_merge.preview(connection, survivor, absorbed, MIN_PAIRS_PER_SEASON)
    evidence = planned["evidence"]
    result.reasons.extend(evidence["gate"]["failures"])
    result.superseded = explained_quarantines(connection, club or teams)
    blocked, _ = team_merge._blocking_resolutions(connection, evidence["pairs"], result.superseded)
    result.reasons.extend(blocked)
    markers = {str(team): sorted(category(names.get(team, ""))) for team in teams}
    if markers[str(teams[0])] != markers[str(teams[1])]:
        result.reasons.append("CATEGORY_MARKERS_DIFFER")
    result.survivor, result.absorbed = survivor, absorbed
    result.evidence = evidence
    result.evidence_sha256 = planned["evidence_sha256"]
    return result


def _copy_days(connection: Connection[Any], team: UUID) -> set[tuple[Any, Any]]:
    """(competition root, kickoff date) of every copy, the date in the session time zone
    as ``kickoff_at::date`` gives it."""
    return {(row[1], row[2].date()) for row in team_merge.team_copies(connection, team)}


def _shares_stored_matches(connection: Connection[Any], teams: tuple[UUID, UUID]) -> bool:
    return bool(_copy_days(connection, teams[0]) & _copy_days(connection, teams[1]))


# A slot that was not played does not place its club anywhere that day.
_NOT_PLAYED = frozenset({"POSTPONED", "CANCELLED"})


def _same_day(connection: Connection[Any], teams: tuple[UUID, UUID]) -> bool:
    """Whether the two IDs played different matches of different competitions on one day.

    CROSS_COMPETITION_COPIES_V1: two rows are copies of one match, not a contradiction,
    when both list the club on the same side, at the same exact kickoff, against the same
    opponent (after merges), with no differing final score: the opponent cannot play two
    matches at once, so only the provider's competition differs. Without this a match
    split over two competition identities holds the team merge that would settle it.
    """
    days: dict[Any, list[tuple[Any, ...]]] = defaultdict(list)
    for row in team_merge.team_copies(connection, teams[1]):
        if row[3] not in _NOT_PLAYED:
            days[row[2].date()].append(row)
    crossed = [
        (left, right)
        for left in team_merge.team_copies(connection, teams[0])
        if left[3] not in _NOT_PLAYED
        for right in days.get(left[2].date(), ())
        if left[1] != right[1]
    ]
    if not crossed:
        return False
    roots = _roots(connection, {team for pair in crossed for row in pair for team in row[6:8]})
    return any(not _one_match(left, right, teams, roots) for left, right in crossed)


def _one_match(
    left: tuple[Any, ...],
    right: tuple[Any, ...],
    teams: tuple[UUID, UUID],
    roots: dict[UUID, UUID],
) -> bool:
    left_home, right_home = left[6] == teams[0], right[6] == teams[1]
    finals = {row[4:6] for row in (left, right) if row[3] in FINAL_STATUSES}
    return (
        left_home == right_home
        and left[2] == right[2]
        and roots[left[7 if left_home else 6]] == roots[right[7 if right_home else 6]]
        and len(finals) < 2
    )


def _components(
    pairs: Iterable[tuple[UUID, UUID]],
) -> list[tuple[set[UUID], list[tuple[UUID, UUID]]]]:
    """Connected groups of candidate pairs (union-find)."""
    parent: dict[UUID, UUID] = {}

    def find(team: UUID) -> UUID:
        parent.setdefault(team, team)
        while parent[team] != team:
            parent[team] = parent[parent[team]]
            team = parent[team]
        return team

    edges = sorted(pairs)
    for left, right in edges:
        parent[find(left)] = find(right)
    groups: dict[UUID, tuple[set[UUID], list[tuple[UUID, UUID]]]] = {}
    for left, right in edges:
        teams, members = groups.setdefault(find(left), (set(), []))
        teams.update((left, right))
        members.append((left, right))
    return sorted(groups.values(), key=lambda group: sorted(group[0]))


def _finish(
    connection: Connection[Any],
    result: PairEvaluation,
    group: str | None,
    club: tuple[UUID, ...] = (),
) -> None:
    result.group_teams = club
    if result.contract:
        result.reasons.extend(_exclusions(connection, result.teams, club))
        holds, result.lineage = merge_lineage_holds(connection, result.teams, result.survivor)
        result.reasons.extend(holds)
    if result.contract == CONTINUITY_CONTRACT and result.evidence:
        if result.lineage:
            result.evidence["merge_lineage"] = list(result.lineage)
        result.evidence["gate"] = {
            "passed": not result.reasons,
            "failures": sorted(set(result.reasons)),
        }
        result.evidence_sha256 = _sha256(result.evidence)
    result.group = group
    result.status = "ELIGIBLE" if result.contract and not result.reasons else "HELD"


def _evaluate_pair(
    connection: Connection[Any],
    pair: tuple[UUID, UUID],
    names: dict[UUID, str],
    survivor: UUID | None = None,
    club: tuple[UUID, ...] = (),
) -> PairEvaluation:
    if _same_day(connection, pair):
        return PairEvaluation(pair, reasons=["SAME_DAY_IN_DIFFERENT_COMPETITIONS"])
    if _shares_stored_matches(connection, pair):
        return evaluate_shared(connection, pair, names, survivor, club)
    result = evaluate_continuity(connection, pair, names)
    if "CONTINUITY_HISTORIES_OVERLAP" in result.reasons and not result.evidence:
        result.reasons.append("INTERLEAVED_WITHOUT_SHARED_MATCHES")
    if survivor is not None and result.survivor not in (None, survivor):
        result.reasons.append("CONTINUITY_SURVIVOR_DIFFERS_FROM_GROUP")
    return result


def _group_holds(
    connection: Connection[Any], ordered: list[UUID], names: dict[UUID, str]
) -> tuple[list[str], UUID | None]:
    """Group-wide holds and the one survivor every member is validated against."""
    if len(ordered) > MAX_GROUP_SIZE:
        return [f"GROUP_TOO_LARGE:{len(ordered)}"], None
    if len({tuple(sorted(category(names.get(team, "")))) for team in ordered}) > 1:
        return ["GROUP_CATEGORY_MARKERS_DIFFER"], None
    holds: list[str] = []
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            meets = connection.execute(
                """SELECT count(*) FROM football.product_fixtures
                   WHERE (home_team_id,away_team_id) IN ((%(a)s,%(b)s),(%(b)s,%(a)s))""",
                {"a": left, "b": right},
            ).fetchone()
            if meets and meets[0]:
                holds.append(f"GROUP_MEMBERS_MEET:{left}:{right}")
            elif _same_day(connection, (left, right)):
                holds.append(f"GROUP_MEMBERS_SAME_DAY:{left}:{right}")
    survivor, reasons = _survivor(connection, ordered)
    return holds + reasons, survivor


# Holds that only wait for evidence (a copy still to pair or settle, a season short of
# pairs, an open quarantine or upcoming fixture). Every other hold, such as a score,
# side or provider conflict or a meeting, may mean two clubs and holds the whole group.
PENDING_HOLDS = frozenset(
    {
        "PAIR_NOT_ONE_TO_ONE",
        "RESOLUTION_HELD",
        "UNSCORED_PAIR",
        "SEASON_BELOW_THRESHOLD",
        "UNPAIRED_SAME_DATE",
        "QUARANTINED_RESULT",
        "PROVISIONAL_UPCOMING_FIXTURE",
        "UNRESOLVED_UPCOMING_FIXTURE_IDENTITY",
    }
)


def _pending_only(reasons: Sequence[str]) -> bool:
    return bool(reasons) and all(reason.split(":")[0] in PENDING_HOLDS for reason in reasons)


def evaluate_group(
    connection: Connection[Any],
    teams: set[UUID],
    natives: dict[tuple[UUID, UUID], int],
    names: dict[UUID, str],
) -> list[PairEvaluation]:
    """``ProductTeamGroupMergeV1``: every member against one survivor, all or none."""
    group = _sha256(sorted(str(team) for team in teams))[:16]
    ordered = sorted(teams)
    shared, survivor = _group_holds(connection, ordered, names)
    if shared or survivor is None:
        return [
            PairEvaluation(pair, reasons=[*shared, "GROUP_HELD"], natives=count, group=group)
            for pair, count in sorted(natives.items())
        ]
    members: list[PairEvaluation] = []
    for member in ordered:
        if member == survivor:
            continue
        pair = team_merge._team_pair(survivor, member)
        result = _evaluate_pair(connection, pair, names, survivor, tuple(ordered))
        _finish(connection, result, group, tuple(ordered))
        result.natives = natives.get(pair, 0)
        members.append(result)
    held = [item for item in members if not item.eligible]
    if held and all(_pending_only(item.reasons) for item in held):
        # CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1: members held only for evidence still
        # to come say nothing against the others, which merge as their own group.
        merging = [item for item in members if item.eligible]
        absorbed = {item.absorbed for item in merging if item.absorbed is not None}
        subset = tuple(sorted({survivor, *absorbed}))
        for item in merging:
            item.group = _sha256([str(team) for team in subset])[:16]
            item.group_teams = subset
        for item in held:
            item.reasons.append("GROUP_MEMBER_PENDING")
    elif held:
        for item in members:
            item.status = "HELD"
            item.reasons.append("GROUP_MEMBER_HELD")
    # Natives on in-group pairs not checked against the survivor stay counted.
    covered = {item.teams for item in members}
    extra = sum(count for pair, count in natives.items() if pair not in covered)
    if members:
        members[0].natives += extra
    return members


@dataclass
class PlanCheckpoint:
    """Components evaluated so far, keyed by their exact member pairs and natives.

    Evaluations are read-only and judged again at apply (the evidence is rebuilt under
    the identity fence), so a resumed plan may reuse them; the worker discards a
    checkpoint older than the plan's own maximum age.
    """

    done: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    save: Callable[[dict[str, list[dict[str, Any]]]], None] = lambda _done: None
    every_seconds: float = 10.0
    # Checked between components: a cancel can land between queries, where no
    # statement is running for the server to cancel.
    stop: Callable[[], bool] = lambda: False
    # Extra read-only connections; without them one component is evaluated at a time.
    lanes: PlanLanes | None = None


@dataclass
class PlanLanes:
    """Read-only connections that evaluate independent components side by side."""

    connections: Sequence[Connection[Any]]
    # How many may work now; reread every ``check_seconds``, so a busy database slows
    # the plan instead of the plan slowing the database.
    allowed: Callable[[], int]
    check_seconds: float = 10.0
    throttled_seconds: float = 0.0


class PlanCancelled(Exception):
    """The plan stopped between components; its checkpoint is saved."""


def _component_key(members: list[tuple[UUID, UUID]], pairs: dict[tuple[UUID, UUID], int]) -> str:
    return _sha256(sorted([str(a), str(b), pairs[(a, b)]] for a, b in members))


def _saved(item: PairEvaluation) -> dict[str, Any]:
    # The gate in the evidence decides dependent holds after evaluation.
    return item.record() | {"evidence": json.loads(json.dumps(item.evidence, default=str))}


def _restored(record: dict[str, Any]) -> PairEvaluation:
    item = PairEvaluation.from_record(record)
    item.evidence = dict(record.get("evidence") or {})
    return item


def evaluate(
    connection: Connection[Any],
    pairs: dict[tuple[UUID, UUID], int],
    census: dict[str, Any],
    checkpoint: PlanCheckpoint | None = None,
) -> list[PairEvaluation]:
    """Classify every candidate pair or group under the contract its evidence fits."""
    names = _names(connection, {team for pair in pairs for team in pair})
    with team_history_pass(connection):
        return _evaluate_components(connection, pairs, names, checkpoint)


def _evaluate_component(
    connection: Connection[Any],
    pairs: dict[tuple[UUID, UUID], int],
    names: dict[UUID, str],
    teams: set[UUID],
    members: list[tuple[UUID, UUID]],
) -> list[PairEvaluation]:
    if len(teams) > 2:
        return evaluate_group(connection, teams, {pair: pairs[pair] for pair in members}, names)
    (pair,) = members
    result = _evaluate_pair(connection, pair, names)
    _finish(connection, result, None)
    result.natives = pairs[pair]
    return [result]


def _fill_checkpoint(
    pairs: dict[tuple[UUID, UUID], int],
    names: dict[UUID, str],
    checkpoint: PlanCheckpoint,
    lanes: PlanLanes,
) -> None:
    """Evaluate every component the checkpoint lacks, on several connections.

    Components share no team, so none reads what another decides. Only this thread
    writes the checkpoint. The caller then reads it in component order, so the plan
    does not depend on which lane finished first.
    """
    todo = [
        (key, teams, members)
        for teams, members in _components(pairs)
        if (key := _component_key(members, pairs)) not in checkpoint.done
    ]
    todo.reverse()
    idle = list(lanes.connections)
    running: dict[Future[list[PairEvaluation]], tuple[str, Connection[Any]]] = {}
    allowed, checked, saved_at = 1, float("-inf"), time.monotonic()

    def collect(timeout: float | None) -> None:
        for future in wait(running, timeout, FIRST_COMPLETED).done:
            key, lane = running.pop(future)
            idle.append(lane)
            checkpoint.done[key] = [_saved(item) for item in future.result()]

    with ThreadPoolExecutor(len(idle), thread_name_prefix="team-plan") as pool:
        try:
            while todo or running:
                if checkpoint.stop():
                    raise PlanCancelled
                now = time.monotonic()
                if now - checked >= lanes.check_seconds:
                    if allowed < len(lanes.connections) and checked > 0:
                        lanes.throttled_seconds += now - checked
                    allowed, checked = max(1, lanes.allowed()), now
                while todo and idle and len(running) < allowed:
                    key, teams, members = todo.pop()
                    lane = idle.pop()
                    # Lanes share this pass's caches of team history and copies.
                    work = copy_context().run
                    future = pool.submit(
                        work, _evaluate_component, lane, pairs, names, teams, members
                    )
                    running[future] = (key, lane)
                collect(1.0)
                if now - saved_at >= checkpoint.every_seconds:
                    checkpoint.save(checkpoint.done)
                    saved_at = now
        finally:
            # Keep what the other lanes finish; a cancelled or failed one is redone.
            while running:
                with suppress(Exception):
                    collect(None)
            checkpoint.save(checkpoint.done)


def _evaluate_components(
    connection: Connection[Any],
    pairs: dict[tuple[UUID, UUID], int],
    names: dict[UUID, str],
    checkpoint: PlanCheckpoint | None = None,
) -> list[PairEvaluation]:
    if checkpoint is not None and checkpoint.lanes is not None:
        _fill_checkpoint(pairs, names, checkpoint, checkpoint.lanes)
    results: list[PairEvaluation] = []
    saved_at = time.monotonic()
    for teams, members in _components(pairs):
        if checkpoint is not None and checkpoint.stop():
            checkpoint.save(checkpoint.done)
            raise PlanCancelled
        key = _component_key(members, pairs) if checkpoint is not None else ""
        if checkpoint is not None and key in checkpoint.done:
            results.extend(_restored(record) for record in checkpoint.done[key])
            continue
        found = _evaluate_component(connection, pairs, names, teams, members)
        results.extend(found)
        if checkpoint is not None:
            checkpoint.done[key] = [_saved(item) for item in found]
            if time.monotonic() - saved_at >= checkpoint.every_seconds:
                checkpoint.save(checkpoint.done)
                saved_at = time.monotonic()
    return results


# JOINT_DEPENDENT_TEAM_MERGES: holds a dependent closure can settle. A quarantine the
# club's own duplicate explains once the opponents' duplicate merges too, and the group
# holds that only follow from a member held that way. Every other hold stays.
MAX_CLOSURE_MERGES = 64


def _dependent_hold(reason: str) -> bool:
    kind = reason.split(":")[0]
    if kind == "ACTIVE_RESOLUTION":
        return reason.startswith("ACTIVE_RESOLUTION:IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED:")
    if kind == "RESOLUTION_HELD":
        return reason.rsplit(":", 1)[1] in team_merge.SUPERSEDABLE_STATUSES
    return kind in {"GROUP_MEMBER_HELD", "GROUP_MEMBER_PENDING"}


def _component_roots(components: list[set[UUID]], indexes: Iterable[int]) -> dict[UUID, UUID]:
    return {team: min(components[i]) for i in indexes for team in components[i]}


def _gate_passed(item: PairEvaluation) -> bool:
    """The merge's own owner-approved gate passed; only dependent holds remain.

    The gate pairs the two IDs' copies of each match on their own evidence (equal
    competition, kickoff, side and score), whatever IDs the opponents carry, so it never
    rests on another merge. Only the quarantine holds are released jointly, and only
    when every merge they rely on passes its own gate (no circular evidence)."""
    if item.survivor is None or item.absorbed is None:
        return False
    gate = item.evidence.get("gate") if item.contract == SHARED_POLICY else None
    return gate is None or bool(gate.get("passed"))


def _admit(
    connection: Connection[Any],
    pairs: dict[tuple[UUID, UUID], int],
    components: list[set[UUID]],
    candidates: set[int],
    eligible: set[int],
) -> dict[int, tuple[list[PairEvaluation], set[tuple[UUID, UUID]]]]:
    """The candidates whose holds the joint plan settles, judged together to a fixpoint:
    each round judges every remaining candidate as if all of them (and every eligible
    unit) were merged, and drops any it does not settle."""
    names = _names(connection, {team for pair in pairs for team in pair})
    component_of = {team: i for i, teams in enumerate(components) for team in teams}
    entering = set(candidates)
    while entering:
        joint = _component_roots(components, eligible | entering)
        settled: dict[int, tuple[list[PairEvaluation], set[tuple[UUID, UUID]]]] = {}
        for i in sorted(entering):
            own = {pair: n for pair, n in pairs.items() if component_of[pair[0]] == i}
            with planned_roots(joint) as relied:
                judged = _evaluate_components(connection, own, names)
            if judged and all(item.eligible for item in judged):
                settled[i] = (judged, set(relied))
        if len(settled) == len(entering):
            return settled
        entering = set(settled)
    return {}


def _closures(
    components: list[set[UUID]],
    admitted: dict[int, tuple[list[PairEvaluation], set[tuple[UUID, UUID]]]],
    eligible: set[int],
) -> list[list[int]]:
    """Admitted units linked by the merges they relied on, with any already-eligible
    unit they relied on; each list in apply order (eligible units first)."""
    component_of = {team: i for i, teams in enumerate(components) for team in teams}
    parent = {i: i for i in set(admitted) | eligible}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (_, relied) in admitted.items():
        for team in {team for pair in relied for team in pair}:
            other = component_of.get(team)
            if other is not None and other in parent:
                parent[find(other)] = find(i)
    linked: dict[int, list[int]] = {}
    for i in parent:
        linked.setdefault(find(i), []).append(i)
    return [
        sorted(group, key=lambda i: (i in admitted, i))
        for group in linked.values()
        if any(i in admitted for i in group)
    ]


def resolve_dependent_holds(
    connection: Connection[Any],
    pairs: dict[tuple[UUID, UUID], int],
    evaluations: list[PairEvaluation],
) -> tuple[list[PairEvaluation], dict[str, int]]:
    """JOINT_DEPENDENT_TEAM_MERGES: merge duplicates whose quarantines only another
    duplicate in the same plan explains: both clubs of a match split, a chain of
    clubs, or a whole league recorded under a second set of IDs.

    A unit is a candidate when every merge passes its own gate and only dependent
    holds remain. Candidates are judged together as if all were merged, dropping any
    not settled, until stable. Units that relied on one another apply as one closure
    in one transaction; a refusal or failed after-merge check (including a planned
    quarantine left unsettled) rolls back or reverses the whole closure.
    """
    components = [teams for teams, _ in _components(pairs)]
    component_of = {team: i for i, teams in enumerate(components) for team in teams}
    by_component: dict[int, list[PairEvaluation]] = {}
    for item in evaluations:
        by_component.setdefault(component_of[item.teams[0]], []).append(item)
    eligible = {i for i, items in by_component.items() if all(item.eligible for item in items)}
    candidates = {
        i
        for i, items in by_component.items()
        if i not in eligible
        and all(item.contract and _gate_passed(item) for item in items)
        and all(_dependent_hold(reason) for item in items for reason in item.reasons)
    }
    with team_history_pass(connection):
        admitted = _admit(connection, pairs, components, candidates, eligible)
    stats = {
        "candidates": len(candidates),
        "closures": 0,
        "closure_merges": 0,
        "settled_alone": 0,
        "held_too_large": 0,
    }
    replaced: dict[int, list[PairEvaluation]] = {}
    first: dict[int, int] = {}  # every closure member -> the closure's first component
    for order in _closures(components, admitted, eligible):
        units = [admitted[i][0] if i in admitted else by_component[i] for i in order]
        items = [item for unit in units for item in unit]
        if len(order) == 1 and not admitted[order[0]][1]:
            replaced[order[0]] = items  # settled on its own: an ordinary unit
            stats["settled_alone"] += 1
            continue
        if len(items) > MAX_CLOSURE_MERGES:
            stats["held_too_large"] += 1
            continue
        teams = sorted({team for i in order for team in components[i]})
        closure = _sha256([str(team) for team in teams])[:16]
        roots = tuple(sorted(_component_roots(components, order).items()))
        for item in items:
            item.closure, item.closure_plan = closure, roots
        replaced[min(order)] = items
        first.update((i, min(order)) for i in order)
        stats["closures"] += 1
        stats["closure_merges"] += len(items)
    # A closure is emitted whole, in its apply order, where its first unit stood.
    ordered = [
        replaced.get(i, by_component[i]) for i in sorted(by_component) if first.get(i, i) == i
    ]
    return [item for unit in ordered for item in unit], stats


# Held reasons that say the two IDs' records disagree about a shared match: native
# continuity does not look at shared matches, so these keep the pair held.
NATIVE_PRECEDENCE_VETOES = frozenset({"SCORE_CONFLICT", "SIDE_CONFLICT"})
NATIVE_FIRST = "NATIVE_CONTINUITY_FIRST"


def native_continuity_precedence(
    connection: Connection[Any],
    evaluations: list[PairEvaluation],
    orphans: dict[UUID, tuple[UUID | None, dict[str, Any]]],
) -> list[PairEvaluation]:
    """NATIVE_CONTINUITY_PRECEDENCE_V1: add each disconnected team's native continuity
    evaluation (AUTHORIZE_EVIDENCE_VERIFIED_TEAM_IDENTITY_RECONCILIATION_V1).

    A team no candidate pair names is judged as before. A team a pair names was left
    to that pair, whose name and schedule thresholds (SEASON_BELOW_THRESHOLD,
    PAIR_NOT_ONE_TO_ONE, ...) then held it although its own provider native moved to
    the other team: Sevilla 73327b37 was FotMob 8302 until 15 October and 8302 is
    c582622a now. When no pair of the orphan or of its native target is eligible in
    this plan, and no pair of the two records a score or side conflict, the native
    evidence decides under its own gates; the held pairs wait for it
    (NATIVE_CONTINUITY_FIRST) and are restated on the merge roots by the next plan.
    """
    by_team: dict[UUID, list[PairEvaluation]] = {}
    for item in evaluations:
        for team in set(item.teams):
            by_team.setdefault(team, []).append(item)
    result = list(evaluations)
    for team, (survivor, native) in sorted(orphans.items(), key=lambda entry: str(entry[0])):
        paired = by_team.get(team, []) + (by_team.get(survivor, []) if survivor else [])
        if not paired:
            result.append(team_native_continuity.evaluate(connection, team, survivor, native))
            continue
        if survivor is None or team not in by_team or any(item.eligible for item in paired):
            continue
        vetoed = any(
            set(item.teams) == {team, survivor}
            and {reason.split(":")[0] for reason in item.reasons} & NATIVE_PRECEDENCE_VETOES
            for item in paired
        )
        if vetoed:
            continue
        candidate = team_native_continuity.evaluate(connection, team, survivor, native)
        if not candidate.eligible:
            continue
        for item in paired:
            item.reasons.append(NATIVE_FIRST)
        result.append(candidate)
    return result


def plan(
    connection: Connection[Any],
    report: Callable[[str], None] | None = None,
    checkpoint: PlanCheckpoint | None = None,
    released: frozenset[UUID] = frozenset(),
) -> dict[str, Any]:
    """Read-only plan: every candidate pair, its contract and its outcome.

    ``released`` are quarantined reversals the owner has reviewed: their pairs are
    judged again like any other.

    ``report`` receives each step as it starts, so a long plan shows where it is.
    ``checkpoint`` keeps evaluated components, so a plan cancelled for a release
    resumes where it stopped instead of evaluating every pair again.
    """
    step = report or (lambda _: None)
    step("counting shared matches")
    census = team_merge.census(connection, MIN_SHARED_MATCHES)
    step("discovering candidate pairs")
    proposed = [
        *team_admission.proposals(connection),
        *competition_redirects.team_pairs(connection),
        *schedule_corroboration.split_team_pairs(connection),
    ]
    pairs = discover(connection, census, proposed)
    step(f"evaluating {len(pairs)} candidate pairs")
    with shared_team_history(connection):
        evaluated = evaluate(connection, pairs, census, checkpoint)
        step("judging dependent merges together")
        evaluations, joint = resolve_dependent_holds(connection, pairs, evaluated)
    # Teams a re-pointed provider mapping left disconnected.
    step("checking native-ID continuity")
    evaluations = native_continuity_precedence(
        connection, evaluations, team_native_continuity.discover(connection)
    )
    # Last, so no path above can make a quarantined club eligible again.
    step("holding quarantined merges")
    quarantine = hold_quarantined(connection, evaluations, released)
    hold_owner_pairs(connection, evaluations)
    counts = Counter((item.contract or "NONE", item.status) for item in evaluations)
    reasons = Counter(reason.split(":")[0] for item in evaluations for reason in set(item.reasons))
    return {
        "planned_at": datetime.now(UTC).isoformat(),
        "pairs": len(evaluations),
        "eligible": sum(item.eligible for item in evaluations),
        "counts": {f"{contract}:{status}": n for (contract, status), n in sorted(counts.items())},
        "held_reasons": dict(reasons.most_common()),
        "joint_dependent_merges": joint,
        "quarantine": [held.record() for held in quarantine],
        "evaluations": evaluations,
    }


# The quarantine twins of named teams only (AUTONOMOUS_DUPLICATE_PREREQUISITES_V1).
# A side counts as the same club when its two IDs are the same or a candidate pair, so
# a match whose both clubs are split names the opponents' pair too.
_TARGETED_TWIN_PAIRS = f"""
WITH club(a,b) AS MATERIALIZED (
    SELECT x,y FROM unnest(%(left)s::uuid[],%(right)s::uuid[]) p(x,y)
    UNION SELECT y,x FROM unnest(%(left)s::uuid[],%(right)s::uuid[]) p(x,y)
), quarantined AS MATERIALIZED (
    SELECT r.member_fixture_id,r.resolution_status FROM football.fixture_identity_resolutions r
    JOIN football.product_fixtures f ON f.fixture_id=r.member_fixture_id
    WHERE r.active AND {team_merge.SUPERSEDABLE_QUARANTINES.replace("resolution_", "r.resolution_")}
      AND (f.home_team_id IN (SELECT a FROM club) OR f.away_team_id IN (SELECT a FROM club))
)
SELECT DISTINCT
       CASE WHEN side.home THEN f.away_team_id ELSE f.home_team_id END,
       CASE WHEN side.home THEN g.away_team_id ELSE g.home_team_id END
FROM quarantined r
JOIN football.product_fixtures f ON f.fixture_id=r.member_fixture_id
JOIN football.product_fixtures g
  ON g.fixture_id<>f.fixture_id
 AND football.product_competition_root(g.competition_id)
     = football.product_competition_root(f.competition_id)
 AND {_TWIN_KICKOFF}
CROSS JOIN LATERAL (VALUES (true), (false)) side(home)
WHERE CASE WHEN side.home
           THEN f.home_team_id=g.home_team_id
                OR (f.home_team_id,g.home_team_id) IN (SELECT a,b FROM club)
           ELSE f.away_team_id=g.away_team_id
                OR (f.away_team_id,g.away_team_id) IN (SELECT a,b FROM club)
      END
  AND CASE WHEN side.home THEN f.away_team_id<>g.away_team_id
           ELSE f.home_team_id<>g.home_team_id END
"""
TARGETED_ROUNDS = 3
MAX_TARGETED_PAIRS = 48


def targeted_plan(
    connection: Connection[Any], seeds: Iterable[tuple[UUID, UUID]]
) -> dict[str, Any]:
    """The plan for the teams one duplicate cluster splits, without a global scan.

    AUTONOMOUS_DUPLICATE_PREREQUISITES_V1: Resolve Duplicates hands the split team
    pairs that block a fixture consolidation to the same contracts, gates and joint
    closures ``plan`` uses. Only the seeds and the other clubs their duplicate-caused
    quarantines name (both clubs of a match split) are discovered, a few rounds deep,
    so a matchday costs its own teams, not the whole history.
    """
    with team_history_pass(connection):
        return _targeted_plan(connection, seeds)


def _targeted_plan(
    connection: Connection[Any], seeds: Iterable[tuple[UUID, UUID]]
) -> dict[str, Any]:
    pairs = merge_roots(connection, {team_merge._team_pair(*seed): 0 for seed in seeds})
    names: dict[UUID, str] = {}
    for _ in range(TARGETED_ROUNDS):
        teams = sorted({team for pair in pairs for team in pair}, key=str)
        if not teams or len(pairs) >= MAX_TARGETED_PAIRS:
            break
        found = connection.execute(
            _TARGETED_TWIN_PAIRS,
            {"left": [pair[0] for pair in pairs], "right": [pair[1] for pair in pairs]},
        ).fetchall()
        names |= _names(connection, {team for row in found for team in row} - set(names))
        grown = dict(pairs)
        for left, right in found:
            if category(names.get(left, "")) == category(names.get(right, "")):
                grown.setdefault(team_merge._team_pair(left, right), 0)
        grown = merge_roots(connection, grown)
        if grown.keys() == pairs.keys():
            break
        pairs = dict(list(grown.items())[:MAX_TARGETED_PAIRS])
    if not pairs:
        return {"pairs": 0, "eligible": 0, "evaluations": [], "joint_dependent_merges": {}}
    evaluations, joint = resolve_dependent_holds(connection, pairs, evaluate(connection, pairs, {}))
    evaluations = native_continuity_precedence(
        connection,
        evaluations,
        team_native_continuity.discover_teams(connection, {t for pair in pairs for t in pair}),
    )
    # Only R08's own plan reads the owner's releases; here every quarantine holds.
    hold_quarantined(connection, evaluations)
    hold_owner_pairs(connection, evaluations)
    return {
        "pairs": len(evaluations),
        "eligible": sum(item.eligible for item in evaluations),
        "joint_dependent_merges": joint,
        "evaluations": evaluations,
    }


def _approval(evaluation: PairEvaluation) -> str:
    decision = SHARED_DECISION if evaluation.contract == SHARED_POLICY else CONTINUITY_DECISION
    reference = f"{evaluation.contract}:{decision}:{evaluation.evidence_sha256}"
    if evaluation.lineage:
        reference = f"{LINEAGE_DECISION}:{_sha256(list(evaluation.lineage))[:16]}:{reference}"
    if evaluation.group:
        return f"{GROUP_CONTRACT}:{GROUP_DECISION}:{evaluation.group}:{reference}"
    return reference


def apply(
    connection: Connection[Any],
    evaluation: PairEvaluation,
    group_decisions: Sequence[UUID] | None = None,
) -> dict[str, Any]:
    """Apply one eligible pair; the evidence is rebuilt under the identity fence.

    Inside a group (``group_decisions`` is the group's merges so far) each member
    is re-validated after the earlier members, so no planned digest is expected.
    """
    if not evaluation.eligible or evaluation.survivor is None or evaluation.absorbed is None:
        raise ValueError("only an eligible evaluation can be applied")
    in_group = group_decisions is not None
    owner_held = owner_hold_refusal(connection, evaluation.survivor, evaluation.absorbed)
    if owner_held is not None:
        return {
            "survivor_team_id": str(evaluation.survivor),
            "absorbed_team_id": str(evaluation.absorbed),
            "applied": False,
            "status": "REFUSED_OWNER_HOLD",
            "failures": [f"{OWNER_HOLD}:{owner_held.absorbed}", owner_held.reference],
        }
    if evaluation.contract == team_native_continuity.CONTRACT:
        return team_native_continuity.apply(connection, evaluation)
    if evaluation.contract == SHARED_POLICY:
        with connection.transaction() as transaction:
            acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
            # The lineage is revalidated under the fence the merge is recorded under.
            holds, lineage = merge_lineage_holds(
                connection, evaluation.teams, evaluation.survivor, group_decisions or ()
            )
            if holds or lineage != evaluation.lineage:
                transaction.force_rollback = True
                return {
                    "survivor_team_id": str(evaluation.survivor),
                    "absorbed_team_id": str(evaluation.absorbed),
                    "applied": False,
                    "status": "REFUSED_LINEAGE_CHANGED",
                    "failures": sorted(holds),
                }
            return team_merge.apply_merge(
                connection,
                evaluation.survivor,
                evaluation.absorbed,
                MIN_PAIRS_PER_SEASON,
                _approval(evaluation),
                confirm=True,
                expected_evidence_sha256=None if in_group else evaluation.evidence_sha256,
                superseded_quarantines=explained_quarantines(
                    connection, evaluation.group_teams or evaluation.teams
                ),
            )
    with connection.transaction() as transaction:
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        names = _names(connection, evaluation.teams)
        rebuilt = evaluate_continuity(connection, evaluation.teams, names)
        rebuilt.reasons.extend(_exclusions(connection, evaluation.teams, evaluation.group_teams))
        holds, rebuilt.lineage = merge_lineage_holds(
            connection, evaluation.teams, rebuilt.survivor, group_decisions or ()
        )
        rebuilt.reasons.extend(holds)
        if rebuilt.lineage:
            rebuilt.evidence["merge_lineage"] = list(rebuilt.lineage)
        rebuilt.evidence["gate"] = {
            "passed": not rebuilt.reasons,
            "failures": sorted(set(rebuilt.reasons)),
        }
        digest = _sha256(rebuilt.evidence)
        result = {
            "survivor_team_id": str(rebuilt.survivor),
            "absorbed_team_id": str(rebuilt.absorbed),
            "evidence_sha256": digest,
            "applied": False,
        }
        if rebuilt.reasons:
            transaction.force_rollback = True
            return result | {"status": "REFUSED_GATE", "failures": rebuilt.evidence["gate"]}
        if not in_group and digest != evaluation.evidence_sha256:
            transaction.force_rollback = True
            return result | {"status": "REFUSED_EVIDENCE_CHANGED"}
        row = connection.execute(
            """INSERT INTO football.product_team_merge_decisions (contract,disposition,
                   survivor_team_id,absorbed_team_id,evidence,evidence_sha256,approval_reference)
               VALUES (%s,'MERGED',%s,%s,%s,%s,%s) RETURNING decision_id""",
            (
                CONTINUITY_CONTRACT,
                rebuilt.survivor,
                rebuilt.absorbed,
                Jsonb(rebuilt.evidence),
                digest,
                _approval(evaluation),
            ),
        ).fetchone()
        assert row is not None
        return result | {"status": "APPLIED", "applied": True, "decision_id": str(row[0])}


def _forecast_digest(connection: Connection[Any], forecasts: Sequence[str] | None = None) -> str:
    """Digest of the forecast rows visible now, or of exactly ``forecasts``.

    A forecast transaction that began before the snapshot but commits during a batch
    carries an earlier ``created_at``; selecting by timestamp counted that new row
    as a change to a published forecast (a false PUBLISHED_FORECASTS_CHANGED that
    reversed a valid merge on 30 November 2026). The rows seen at the snapshot are
    compared by ID instead: one that is gone or whose payload changed is a change.
    """
    if forecasts is None:
        row = connection.execute(
            """SELECT count(*), coalesce(md5(string_agg(
                          f.forecast_id::text || ':' || f.payload_sha256, ','
                          ORDER BY f.forecast_id)), '')
               FROM football.product_forecasts f"""
        ).fetchone()
    else:
        row = connection.execute(
            """SELECT count(*), coalesce(md5(string_agg(
                          f.forecast_id::text || ':' || f.payload_sha256, ','
                          ORDER BY f.forecast_id)), '')
               FROM football.product_forecasts f WHERE f.forecast_id = ANY(%s::uuid[])""",
            (list(forecasts),),
        ).fetchone()
    assert row is not None
    return f"{row[0]}:{row[1]}"


_SCOPE_FIXTURES = """
WITH own AS (
    SELECT fixture_id FROM football.product_fixtures WHERE home_team_id = ANY(%(teams)s)
    UNION SELECT fixture_id FROM football.product_fixtures WHERE away_team_id = ANY(%(teams)s)
)
SELECT fixture_id FROM own
UNION SELECT r.representative_fixture_id
      FROM football.fixture_identity_resolutions r JOIN own o ON o.fixture_id=r.member_fixture_id
UNION SELECT r.member_fixture_id
      FROM football.fixture_identity_resolutions r
      JOIN own o ON o.fixture_id=r.representative_fixture_id
"""


def _settlements(
    connection: Connection[Any], predictions: Sequence[str] | None = None
) -> dict[str, tuple[Any, Any]]:
    where = "" if predictions is None else " AND prediction_id = ANY(%s::uuid[])"
    rows = connection.execute(
        f"""SELECT prediction_id::text, accepted_revision_id::text, accepted_state
           FROM football.external_settlement_integrity
           WHERE accepted_revision_id IS NOT NULL{where}""",
        () if predictions is None else (list(predictions),),
    ).fetchall()
    return {item[0]: (item[1], item[2]) for item in rows}


def snapshot(connection: Connection[Any], teams: Sequence[UUID] | None = None) -> dict[str, Any]:
    """Published forecasts and accepted settlements, which a merge must not change.

    Forecasts are append-only, so the rows that already exist are compared.
    Settlement refresh state (queued, requested_at) may move; accepted revisions may not.
    With ``teams`` only the rows a merge of those teams can reach are taken: forecasts
    and predictions on the teams' fixtures and on fixtures resolved with them. The
    whole-table snapshot cost about 100 s per merge in production (batch 24, 7 December
    2026), which held a 30-minute batch to 18 merges.
    """
    row = connection.execute("SELECT statement_timestamp()").fetchone()
    assert row is not None
    if teams is None:
        forecasts = [
            str(item[0])
            for item in connection.execute("SELECT forecast_id FROM football.product_forecasts")
        ]
        settlements = _settlements(connection)
    else:
        scope = {"teams": list(teams)}
        forecasts = [
            str(item[0])
            for item in connection.execute(
                f"""SELECT f.forecast_id FROM football.product_forecasts f
                   WHERE f.fixture_id IN ({_SCOPE_FIXTURES})""",
                scope,
            )
        ]
        predictions = [
            str(item[0])
            for item in connection.execute(
                f"""SELECT p.prediction_id FROM football.external_predictions p
                   WHERE p.fixture_id IN ({_SCOPE_FIXTURES})""",
                scope,
            )
        ]
        settlements = _settlements(connection, predictions)
    result: dict[str, Any] = {
        "cutoff": row[0],
        "forecast_ids": forecasts,
        "forecasts": _forecast_digest(connection, forecasts),
        "settlements": settlements,
    }
    if teams is not None:
        fixtures = [item[0] for item in connection.execute(_SCOPE_FIXTURES, scope)]
        result |= {"evidence_fixtures": fixtures, "evidence": result_evidence(connection, fixtures)}
    return result


_HIDDEN = """
WITH copies AS (
    SELECT fixture_id FROM football.product_fixtures
    WHERE home_team_id = ANY(%(teams)s) OR away_team_id = ANY(%(teams)s)
), hidden AS (
    SELECT r.member_fixture_id AS member,
           COALESCE(s.successor_fixture_id, r.representative_fixture_id) AS served,
           s.successor_fixture_id IS NOT NULL AS followed
    FROM football.fixture_identity_resolutions r
    JOIN copies c ON c.fixture_id=r.member_fixture_id
    LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id=r.member_fixture_id
    WHERE r.active AND r.resolution_status='DUPLICATE_RESOLVED'
      AND r.member_fixture_id<>r.representative_fixture_id
)
SELECT 'forecast', pf.forecast_id::text
FROM hidden h
JOIN football.product_forecasts pf ON pf.fixture_id=h.member
JOIN football.product_fixtures m ON m.fixture_id=h.member
LEFT JOIN football.product_fixtures p ON p.fixture_id=h.served
WHERE NOT h.followed
   OR (m.identity_status='VERIFIED' AND p.identity_status IS DISTINCT FROM 'VERIFIED')
UNION ALL
SELECT 'result', h.member::text
FROM hidden h
JOIN football.product_fixtures m ON m.fixture_id=h.member
JOIN football.product_fixtures p ON p.fixture_id=h.served
WHERE m.status='FINISHED' AND m.home_score IS NOT NULL
  AND (p.home_score IS NULL
       OR (p.home_score,p.away_score) IS DISTINCT FROM (m.home_score,m.away_score)
       OR (p.status<>'FINISHED' AND NOT (p.status='AWARDED' AND EXISTS (
           -- #1163: an AWARDED served copy with the same score keeps the FINISHED copy's
           -- claim when the served fixture's result review case lists it, attributed to
           -- its source. Without that record the claim is lost, and still hidden.
           SELECT 1 FROM football.product_result_review_cases rc
           CROSS JOIN LATERAL (
               SELECT rv.evidence FROM football.product_result_review_revisions rv
               WHERE rv.case_id=rc.case_id AND rv.origin='DETECTED'
               ORDER BY rv.recorded_at DESC,rv.revision_id DESC LIMIT 1) detected
           CROSS JOIN LATERAL jsonb_array_elements(detected.evidence->'conflicts') claim
           WHERE rc.fixture_id=p.fixture_id
             AND claim->>'kind'='RESULT_STATUS_CONFLICT'
             AND claim->>'fixture_id'=m.fixture_id::text AND claim->>'status'='FINISHED'
             AND (claim->>'home')::int=m.home_score AND (claim->>'away')::int=m.away_score
             AND claim->>'provider'<>'unattributed' AND claim->>'snapshot_id' IS NOT NULL))))
"""

# The final-result evidence a merge must keep (#1163): each provider observation of a
# final, with the fixture it is attached to and its source, and each fixture copy that
# states a final. Corrections are governed elsewhere; a merge only adds resolutions.
_EVIDENCE = """
SELECT 'observation:'||o.observation_id||':'||o.canonical_fixture_id||':'
       ||o.canonical_status||':'||coalesce(o.source_snapshot_id::text,'')
FROM football.product_provider_fixture_observations o
WHERE o.canonical_fixture_id=ANY(%(fixtures)s::uuid[])
  AND o.canonical_status IN ('FINISHED','AWARDED','ABANDONED','CANCELLED')
UNION ALL
SELECT 'copy:'||f.fixture_id FROM football.product_fixtures f
WHERE f.fixture_id=ANY(%(fixtures)s::uuid[])
  AND f.status IN ('FINISHED','AWARDED','ABANDONED','CANCELLED')
"""


def result_evidence(connection: Connection[Any], fixtures: Sequence[UUID]) -> frozenset[str]:
    """Final-result evidence attached to ``fixtures``; a merge may only add to it."""
    return frozenset(row[0] for row in connection.execute(_EVIDENCE, {"fixtures": list(fixtures)}))


def hidden(connection: Connection[Any], *teams: UUID) -> dict[str, frozenset[str]]:
    """Forecasts and final results of the teams' fixtures that no served copy shows.

    A forecast on a resolved copy is served through forecast lineage
    (``product_fixture_successors``); it is hidden when lineage does not follow the
    resolution, or follows it from a verified copy to an unverified one (no evaluation
    or settlement). A final result is hidden when its copy is resolved into a served
    fixture without that final score. The after-merge check compares these by ID, so
    a merge may never add one, and unrelated concurrent work cannot fail a merge.
    """
    found: dict[str, set[str]] = {"forecast": set(), "result": set()}
    for kind, key in connection.execute(_HIDDEN, {"teams": list(teams)}):
        found[kind].add(key)
    return {kind: frozenset(keys) for kind, keys in found.items()}


def duplicate_dates(connection: Connection[Any], team: UUID) -> set[tuple[Any, Any]]:
    """(competition, date) slots where ``team`` holds more than one eligible match.

    Read through the team-scoped history function. The whole-history one rebuilds every
    match's decision before a team filter applies (47-100 s against 1 s on 12 December
    2026), and one merge needs at least four of these reads.
    """
    return {
        (row[0], row[1])
        for row in connection.execute(
            """SELECT competition_id, kickoff_at::date FROM
                   football.product_eligible_team_history_at(
                       statement_timestamp(),ARRAY[%s]::uuid[])
               GROUP BY 1,2 HAVING count(*) > 1""",
            (team,),
        )
    }


def verify(
    connection: Connection[Any],
    survivor: UUID,
    absorbed: UUID,
    before: dict[str, Any],
    existing_duplicates: frozenset[tuple[Any, Any]] = frozenset(),
) -> list[str]:
    """The policy's after-merge checks; any failure reverses the merge.

    ``existing_duplicates`` are the slots either team already held twice before the
    merge (for example a placeholder-kickoff copy of one of its own matches). The
    merge did not create them, so only new duplicate slots fail the check; the old
    ones stay with the fixture-level duplicate review.
    """
    failures: list[str] = []
    twice = duplicate_dates(connection, survivor) - existing_duplicates
    if twice:
        failures.append(f"SURVIVOR_MATCH_TWICE:{len(twice)}")
    left = connection.execute(
        """SELECT count(*) FROM football.product_eligible_team_history_at(
               statement_timestamp(),ARRAY[%s]::uuid[])""",
        (absorbed,),
    ).fetchone()
    if left and left[0]:
        failures.append(f"ABSORBED_HISTORY_LEFT:{left[0]}")
    if _forecast_digest(connection, before["forecast_ids"]) != before["forecasts"]:
        failures.append("PUBLISHED_FORECASTS_CHANGED")
    earlier = before.get("hidden", {}).get(absorbed)
    if earlier is not None:
        now = hidden(connection, survivor, absorbed)
        for kind, code in (("forecast", "FORECASTS_HIDDEN"), ("result", "RESULTS_HIDDEN")):
            added = now[kind] - earlier[kind]
            if added:
                failures.append(f"{code}:{len(added)}")
    after = _settlements(connection, list(before["settlements"]))
    if any(
        after.get(prediction) != accepted for prediction, accepted in before["settlements"].items()
    ):
        failures.append("ACCEPTED_SETTLEMENTS_CHANGED")
    return failures


def close_resolved_contradictions(connection: Connection[Any], decision_id: UUID) -> int:
    """Close open contradictions the merge explains, as reconciliation outcomes."""
    merge = connection.execute(
        """SELECT survivor_team_id,absorbed_team_id FROM football.product_team_merge_decisions
           WHERE decision_id=%s AND disposition='MERGED'""",
        (decision_id,),
    ).fetchone()
    if merge is None:
        return 0
    survivor, absorbed = merge
    rows = connection.execute(
        """SELECT s.provider_code,s.provider_match_id,s.open_contradiction_id
           FROM football.native_identity_states s
           JOIN football.product_provider_mapping_decisions d
             ON d.decision_id=s.open_contradiction_id
           WHERE s.state='CONTRADICTED' AND d.reason=%s
             AND football.native_contradiction_explained_by(
                     s.provider_code,s.provider_match_id,%s,%s)""",
        (TEAM_CONTRADICTION, survivor, absorbed),
    ).fetchall()
    for provider, native, contradiction in rows:
        evidence = {
            "rule": OUTCOME_RULE,
            "team_merge_decision_id": str(decision_id),
            "contradiction_decision_id": str(contradiction),
            "survivor_team_id": str(survivor),
            "absorbed_team_id": str(absorbed),
        }
        connection.execute(
            """INSERT INTO football.identity_reconciliation_outcomes (
                   semantic_sha256,provider_code,provider_match_id,contradiction_decision_id,
                   outcome,rule,evidence)
               VALUES (%s,%s,%s,%s,'CLOSED',%s,%s) ON CONFLICT (semantic_sha256) DO NOTHING""",
            (_sha256(evidence), provider, native, contradiction, OUTCOME_RULE, Jsonb(evidence)),
        )
    return len(rows)


def reopen(connection: Connection[Any], decision_id: UUID, reason: str) -> int:
    """Reopen the contradictions a reversed merge had closed."""
    rows = connection.execute(
        """SELECT o.provider_code,o.provider_match_id,o.contradiction_decision_id
           FROM football.identity_reconciliation_outcomes o
           WHERE o.outcome='CLOSED' AND o.evidence->>'team_merge_decision_id'=%s""",
        (str(decision_id),),
    ).fetchall()
    for provider, native, contradiction in rows:
        evidence = {
            "rule": OUTCOME_RULE,
            "reopens_for_reversed_merge": str(decision_id),
            "contradiction_decision_id": str(contradiction),
            "reason": reason,
        }
        connection.execute(
            """INSERT INTO football.identity_reconciliation_outcomes (
                   semantic_sha256,provider_code,provider_match_id,contradiction_decision_id,
                   outcome,rule,evidence)
               VALUES (%s,%s,%s,%s,'REOPENED',%s,%s) ON CONFLICT (semantic_sha256) DO NOTHING""",
            (_sha256(evidence), provider, native, contradiction, OUTCOME_RULE, Jsonb(evidence)),
        )
    return len(rows)


class _GroupRefused(Exception):
    """A group member failed re-validation, so the whole group rolls back."""


# A merge reversed by its after-merge check is quarantined: no later plan or batch merges
# its two teams into one club again, by that pair or by any other route, until the owner
# has reviewed that reversal. The append-only REVERSED decision is the record, so the
# hold survives restarts and deployments, and every worker reads the same one.
QUARANTINE_REASON = "after-merge check failed"
QUARANTINE_HOLD = "QUARANTINED_AFTER_FAILED_MERGE"
# More reversals than this in one batch is no longer an isolated failure: the batch
# stops and its caller stops for review instead of going on.
QUARANTINE_REVIEW_LIMIT = 3


class _HeldPair(Protocol):
    @property
    def survivor(self) -> UUID: ...
    @property
    def absorbed(self) -> UUID: ...


@dataclass(frozen=True, slots=True)
class QuarantinedMerge:
    reversal: UUID
    survivor: UUID
    absorbed: UUID
    reason: str
    reversed_at: datetime

    def record(self) -> dict[str, Any]:
        return {
            "reversal_decision_id": str(self.reversal),
            "survivor_team_id": str(self.survivor),
            "absorbed_team_id": str(self.absorbed),
            "reason": self.reason,
            "reversed_at": self.reversed_at.isoformat(),
        }


def quarantined_merges(
    connection: Connection[Any], released: frozenset[UUID] = frozenset()
) -> list[QuarantinedMerge]:
    """Merges reversed by a failed after-merge check that the owner has not released."""
    rows = connection.execute(
        """SELECT r.decision_id, m.survivor_team_id, m.absorbed_team_id,
                  r.approval_reference, r.decided_at
           FROM football.product_team_merge_decisions r
           JOIN football.product_team_merge_decisions m ON m.decision_id = r.reverses_decision_id
           WHERE r.disposition = 'REVERSED' AND position(%s IN r.approval_reference) > 0
           ORDER BY r.decided_at, r.decision_id""",
        (QUARANTINE_REASON,),
    ).fetchall()
    return [QuarantinedMerge(*row) for row in rows if row[0] not in released]


def _unit_teams(unit: Sequence[PairEvaluation]) -> set[UUID]:
    teams = {team for member in unit for team in member.teams}
    return teams | {team for member in unit for pair in member.closure_plan for team in pair}


def _roots(connection: Connection[Any], teams: Iterable[UUID]) -> dict[UUID, UUID]:
    rows = connection.execute(
        """SELECT t, coalesce(football.product_team_merge_at(t, statement_timestamp()), t)
           FROM unnest(%s::uuid[]) t""",
        (sorted(set(teams)),),
    ).fetchall()
    return {team: root for team, root in rows}


def _joins_quarantined[Held: _HeldPair](
    roots: set[UUID], quarantine: Sequence[Held], root: dict[UUID, UUID]
) -> Held | None:
    """The quarantined merge whose two clubs ``roots`` would make one, if any."""
    for held in quarantine:
        left, right = root[held.survivor], root[held.absorbed]
        if left != right and left in roots and right in roots:
            return held
    return None


def hold_quarantined(
    connection: Connection[Any],
    evaluations: list[PairEvaluation],
    released: frozenset[UUID] = frozenset(),
) -> list[QuarantinedMerge]:
    """Hold every eligible unit that would bring a quarantined pair into one club.

    Units are joined as the plan would merge them, so a route through other teams (A
    into C, then C into B) is held as well as the pair itself. Each unit of such a club
    is held; every other unit stays eligible. Returns the quarantine in force.
    """
    quarantine = quarantined_merges(connection, released)
    _hold_joining(
        connection, evaluations, quarantine, lambda held: f"{QUARANTINE_HOLD}:{held.reversal}"
    )
    return quarantine


# Team pairs the owner has held (config/team-merge-holds.json): never one club, by that
# pair or by any route, until the owner removes the hold. Unlike a quarantine no merge
# preceded it, so it has no reversal decision; the versioned file is the record.
OWNER_HOLDS_PATH = Path(__file__).resolve().parents[5] / "config/team-merge-holds.json"
OWNER_HOLD = "OWNER_HELD_TEAM_PAIR"


@dataclass(frozen=True, slots=True)
class OwnerHeldPair:
    survivor: UUID  # either team; named as in QuarantinedMerge for the shared join check
    absorbed: UUID
    reference: str


def owner_held_pairs(path: Path | None = None) -> list[OwnerHeldPair]:
    """The owner's held team pairs; a malformed file fails closed (raises)."""
    document = json.loads((path or OWNER_HOLDS_PATH).read_text())
    if document.get("version") != 1:
        raise ValueError("unsupported team-merge-holds version")
    holds = []
    for hold in document["holds"]:
        left, right = (UUID(team) for team in hold["teams"])
        reference = str(hold["reference"]).strip()
        if left == right or not reference:
            raise ValueError(f"invalid team-merge hold: {hold}")
        holds.append(OwnerHeldPair(left, right, reference))
    return holds


def hold_owner_pairs(
    connection: Connection[Any],
    evaluations: list[PairEvaluation],
    holds: Sequence[OwnerHeldPair] | None = None,
) -> list[OwnerHeldPair]:
    """Hold every eligible unit that would bring an owner-held pair into one club."""
    held = owner_held_pairs() if holds is None else list(holds)
    _hold_joining(connection, evaluations, held, lambda pair: f"{OWNER_HOLD}:{pair.absorbed}")
    return held


def owner_hold_refusal(
    connection: Connection[Any],
    survivor: UUID,
    absorbed: UUID,
    holds: Sequence[OwnerHeldPair] | None = None,
) -> OwnerHeldPair | None:
    """The owner-held pair this merge would join, judged at apply on current roots, so
    a plan made before the hold was recorded is refused too."""
    held = owner_held_pairs() if holds is None else list(holds)
    if not held:
        return None
    teams = {survivor, absorbed} | {
        team for pair in held for team in (pair.survivor, pair.absorbed)
    }
    root = _roots(connection, teams)
    return _joins_quarantined({root[survivor], root[absorbed]}, held, root)


def _hold_joining(
    connection: Connection[Any],
    evaluations: list[PairEvaluation],
    blocked: Sequence[Any],
    reason: Callable[[Any], str],
) -> None:
    """Hold each unit whose club, as the plan would merge it, joins a ``blocked`` pair."""
    quarantine = blocked
    units = _units(evaluations)
    if not quarantine or not units:
        return
    teams = {team for held in quarantine for team in (held.survivor, held.absorbed)}
    root = _roots(connection, teams | {team for unit in units for team in _unit_teams(unit)})
    parent: dict[UUID, UUID] = {}

    def find(team: UUID) -> UUID:
        parent.setdefault(team, team)
        while parent[team] != team:
            parent[team] = parent[parent[team]]
            team = parent[team]
        return team

    for unit in units:
        first, *others = (root[team] for team in _unit_teams(unit))
        for other in others:
            parent[find(other)] = find(first)
    clubs: dict[UUID, set[UUID]] = {}
    for team_root in set(root.values()):
        clubs.setdefault(find(team_root), set()).add(team_root)
    for unit in units:
        club = clubs[find(root[next(iter(_unit_teams(unit)))])]
        held = _joins_quarantined(club, quarantine, root)
        if held is None:
            continue
        for member in unit:
            member.reasons.append(reason(held))
            member.status = "HELD"


def _unit_quarantine(
    connection: Connection[Any], unit: Sequence[PairEvaluation], quarantine: list[QuarantinedMerge]
) -> QuarantinedMerge | None:
    """Recheck before a unit is applied, against the merges this batch already made."""
    if not quarantine:
        return None
    teams = _unit_teams(unit)
    held_teams = {team for held in quarantine for team in (held.survivor, held.absorbed)}
    root = _roots(connection, teams | held_teams)
    connection.rollback()  # the unit is applied under the fence in its own transaction
    return _joins_quarantined({root[team] for team in teams}, quarantine, root)


def _read_quarantine(
    connection: Connection[Any], released: frozenset[UUID]
) -> list[QuarantinedMerge]:
    """The quarantine in force, read outside any unit's transaction."""
    quarantine = quarantined_merges(connection, released)
    connection.rollback()
    return quarantine


def _units(evaluations: list[PairEvaluation]) -> list[list[PairEvaluation]]:
    """Eligible pairs alone, eligible groups whole and dependent closures whole, in
    plan order."""
    units: list[list[PairEvaluation]] = []
    groups: dict[str, list[PairEvaluation]] = {}
    for item in evaluations:
        if not item.eligible:
            continue
        key = f"closure:{item.closure}" if item.closure else item.group
        if key is None:
            units.append([item])
        elif key not in groups:
            groups[key] = [item]
            units.append(groups[key])
        else:
            groups[key].append(item)
    return units


def unattempted(evaluations: list[PairEvaluation], attempted: set[str]) -> list[PairEvaluation]:
    """The eligible units of a kept plan that no earlier batch applied or refused; a
    unit with any attempted member is left out whole, so a group is never split."""
    return [
        member
        for unit in _units(evaluations)
        if not any(str(member.absorbed) in attempted for member in unit)
        for member in unit
    ]


def _complete_group(unit: list[PairEvaluation]) -> bool:
    first = unit[0]
    absorbed = {member.absorbed for member in unit}
    cohort = set(first.group_teams)
    return (
        first.survivor in cohort
        and first.group == _sha256(sorted(str(team) for team in cohort))[:16]
        and len(absorbed) == len(unit)
        and absorbed == cohort - {first.survivor}
        and all(
            member.survivor == first.survivor
            and member.group_teams == first.group_teams
            and set(member.teams) == {member.survivor, member.absorbed}
            for member in unit
        )
    )


def _replay_group(
    connection: Connection[Any], unit: list[PairEvaluation]
) -> list[dict[str, Any]] | None:
    """Recognize a fully committed saved group under both identity locks.

    The group, its fixture resolutions and verification commit together. Later
    fixture decisions can supersede those resolutions independently.
    """
    refusal = [{"status": "REFUSED_LINEAGE_CHANGED", "applied": False, "group_rolled_back": True}]
    if not _complete_group(unit):
        return refusal
    current = {
        row[0]: row[1:]
        for row in connection.execute(
            """SELECT d.absorbed_team_id,d.survivor_team_id,d.approval_reference,d.contract,
                      d.decision_id,d.evidence_sha256
               FROM unnest(%s::uuid[]) AS member(team_id)
               CROSS JOIN LATERAL football.product_team_merge_current(member.team_id,'infinity') d
               WHERE d.disposition = 'MERGED'""",
            ([member.absorbed for member in unit],),
        )
    }
    if not current:
        return None
    if any(
        current.get(member.absorbed, ())[:3]
        != (
            member.survivor,
            _approval(member),
            team_merge.CONTRACT if member.contract == SHARED_POLICY else CONTINUITY_CONTRACT,
        )
        for member in unit
    ):
        return refusal

    return [
        {
            "survivor_team_id": str(member.survivor),
            "absorbed_team_id": str(member.absorbed),
            "decision_id": str(current[member.absorbed][3]),
            "evidence_sha256": current[member.absorbed][4],
            "status": "ALREADY_APPLIED",
            "applied": False,
        }
        for member in unit
    ]


def _apply_unit(connection: Connection[Any], unit: list[PairEvaluation]) -> list[dict[str, Any]]:
    """Apply a pair, or every member of a group or dependent closure atomically (one
    transaction)."""
    if unit[0].closure:
        # Each member is revalidated after the earlier ones, judged with the closure's
        # planned roots; a refusal rolls every member back.
        with planned_roots(dict(unit[0].closure_plan)):
            return _apply_members(connection, unit, replay=False)
    if unit[0].group is None:
        return [apply(connection, unit[0])]
    return _apply_members(connection, unit, replay=True)


def _apply_members(
    connection: Connection[Any], unit: list[PairEvaluation], *, replay: bool
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    decisions: list[UUID] = []
    try:
        with connection.transaction() as transaction:
            acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
            replayed = _replay_group(connection, unit) if replay else None
            if replayed is not None:
                transaction.force_rollback = True
                return replayed
            for member in unit:
                result = apply(connection, member, decisions)
                results.append(result)
                if result.get("status") not in {"APPLIED", "ALREADY_APPLIED"}:
                    raise _GroupRefused
                decisions.append(UUID(result["decision_id"]))
    except _GroupRefused:
        return [result | {"applied": False, "group_rolled_back": True} for result in results]
    return results


def _closure_unsettled(connection: Connection[Any], unit: list[PairEvaluation]) -> list[str]:
    """The combined post-merge state: every quarantine the closure was planned to settle
    is settled, so no merge stands on an explanation that did not hold."""
    planned = sorted({fixture for member in unit for fixture in member.superseded})
    rows = connection.execute(
        f"""SELECT member_fixture_id::text FROM football.fixture_identity_resolutions
           WHERE active AND {team_merge.SUPERSEDABLE_QUARANTINES}
             AND member_fixture_id::text = ANY(%s)""",
        (planned,),
    ).fetchall()
    return [f"CLOSURE_QUARANTINE_UNSETTLED:{row[0]}" for row in rows]


def _unit_failures(
    connection: Connection[Any],
    unit: list[PairEvaluation],
    before: dict[str, Any],
    existing: dict[UUID, frozenset[tuple[Any, Any]]],
) -> list[str]:
    """Every member's after-merge checks, and a closure's combined post-merge state."""
    failures = [
        failure
        for member in unit
        if member.survivor is not None and member.absorbed is not None
        for failure in verify(
            connection, member.survivor, member.absorbed, before, existing[member.absorbed]
        )
    ]
    if unit[0].closure:
        failures.extend(_closure_unsettled(connection, unit))
    if "evidence" in before:
        lost = before["evidence"] - result_evidence(connection, before["evidence_fixtures"])
        if lost:
            failures.append(f"RESULT_EVIDENCE_LOST:{len(lost)}")
    return failures


def _commit_unit(
    connection: Connection[Any], records: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """Commit one unit; the refused records when a commit-time check refuses it.

    The commit-time dependents backstop (#869) can refuse a unit: COMMIT rolls back
    every write of this unit only, so it stays held and the batch goes on
    (7 December 2026: one RESULT_STRANDED refusal failed the whole operation).
    """
    try:
        connection.commit()
    except CheckViolation as error:
        connection.rollback()
        reason = str(error).splitlines()[0][:300]
        return [
            record
            | {
                "apply": record["apply"]
                | {"status": "REFUSED_AT_COMMIT", "applied": False, "reason": reason},
                "closed_contradictions": 0,
            }
            for record in records
        ]
    return None


def _timed(
    records: list[dict[str, Any]], unit_started: float, verify_seconds: float = 0.0
) -> list[dict[str, Any]]:
    """The unit's records with the seconds the whole unit and its after-merge checks took."""
    timing = {
        "unit_seconds": round(time.monotonic() - unit_started, 1),
        "verify_seconds": round(verify_seconds, 1),
    }
    return [record | timing for record in records]


def _batch_result(applied: list[dict[str, Any]], reversals: list[dict[str, Any]]) -> dict[str, Any]:
    """A batch's outcome; ``review_required`` once failures are no longer isolated."""
    review = len(reversals) >= QUARANTINE_REVIEW_LIMIT
    return {
        "applied": applied,
        "stopped": f"{len(reversals)} merge units failed their after-merge checks in one"
        f" batch (last: {reversals[-1]['reason']})"
        if review
        else None,
        "review_required": review,
        "reversals": reversals,
    }


def _held_records(unit: list[PairEvaluation], held: QuarantinedMerge) -> list[dict[str, Any]]:
    return [
        member.record()
        | {
            "apply": {
                "applied": False,
                "status": "HELD_QUARANTINED",
                "reversal_decision_id": str(held.reversal),
            },
            "closed_contradictions": 0,
        }
        for member in unit
    ]


def _reverse_unit(
    connection: Connection[Any],
    unit: list[PairEvaluation],
    results: list[dict[str, Any]],
    records: list[dict[str, Any]],
    reason: str,
) -> list[dict[str, Any]]:
    """Reverse every merge of a unit that failed its after-merge check, in one commit.

    The REVERSED decisions name the failed check, which quarantines the pairs
    (``quarantined_merges``). Merges of other units are untouched."""
    undone: dict[str, str] = {}
    for member, result in reversed(list(zip(unit, results, strict=True))):
        assert member.absorbed is not None
        reversal = team_merge.reverse_merge(connection, member.absorbed, reason, confirm=True)
        undone[str(member.absorbed)] = str(reversal.get("decision_id"))
        reopen(connection, UUID(result["decision_id"]), reason)
    connection.commit()
    return [
        record
        | {
            "reversed": True,
            "reversal_decision_id": undone.get(record["absorbed_team_id"]),
        }
        for record in records
    ]


def run_batch(
    connection: Connection[Any],
    evaluations: list[PairEvaluation],
    limit: int,
    budget: timedelta | None = None,
    report: Callable[[int], None] | None = None,
    stop: Callable[[], bool] | None = None,
    released: frozenset[UUID] = frozenset(),
) -> dict[str, Any]:
    """Apply up to ``limit`` merges; a group is never split. A failed check reverses
    every merge of that unit, which is then quarantined, and the batch goes on; at
    ``QUARANTINE_REVIEW_LIMIT`` reversals it stops (``review_required``). A unit that
    would rejoin a quarantined pair is held, not applied. ``report`` receives the
    merges committed so far after each unit; ``stop`` ends the batch between committed
    units (a release waiting to cut over)."""
    done = report or (lambda _: None)
    applied: list[dict[str, Any]] = []
    count = 0
    lock_waits = [0]
    started = datetime.now(UTC)
    # The longest committed unit bounds how long a waiting release can be held.
    longest = 0.0
    quarantine = _read_quarantine(connection, released)
    reversals: list[dict[str, Any]] = []
    for unit in _units(evaluations):
        unit_started = time.monotonic()
        # The limit and a time budget keep one batch, and the time since its backup,
        # bounded; the next batch takes a fresh backup and continues.
        # A waiting release cutover (``stop``) ends it at the same boundary.
        over = budget is not None and datetime.now(UTC) - started > budget
        reviewing = len(reversals) >= QUARANTINE_REVIEW_LIMIT
        if count and (
            count + len(unit) > limit or over or reviewing or (stop is not None and stop())
        ):
            break
        held = _unit_quarantine(connection, unit, quarantine)
        if held is not None:
            applied.extend(_held_records(unit, held))
            continue
        prepared = _prepare_and_apply(connection, unit, started, budget, lock_waits)
        if prepared is None:
            break
        before, existing, results = prepared
        # A rolled-back group returns results only up to the refused member.
        records = [
            member.record() | {"apply": result}
            for member, result in zip(unit, results, strict=False)
        ]
        if not all(result.get("status") in {"APPLIED", "ALREADY_APPLIED"} for result in results):
            longest = max(longest, time.monotonic() - unit_started)
            applied.extend(_timed(records, unit_started))
            continue
        if all(result.get("status") == "ALREADY_APPLIED" for result in results):
            # An earlier run (one stopped before it saved progress) applied and
            # verified this unit against this batch's backup and limit.
            count += len(unit)
            longest = max(longest, time.monotonic() - unit_started)
            applied.extend(_timed(records, unit_started))
            done(count)
            continue
        count += len(unit)
        checking = time.monotonic()
        failures = _unit_failures(connection, unit, before, existing)
        verified = time.monotonic() - checking
        if failures:
            contract = GROUP_CONTRACT if unit[0].group else unit[0].contract
            reason = f"{contract} after-merge check failed: {', '.join(sorted(set(failures)))}"
            reversed_records = _reverse_unit(
                connection, unit, results, [r | {"failures": failures} for r in records], reason
            )
            applied.extend(_timed(reversed_records, unit_started, verified))
            reversals.append(
                {
                    "reason": reason,
                    "reversal_decision_ids": sorted(
                        str(record["reversal_decision_id"]) for record in reversed_records
                    ),
                }
            )
            longest = max(longest, time.monotonic() - unit_started)
            # Reread, so the batch also holds any later unit that would rejoin this one.
            quarantine = _read_quarantine(connection, released)
            continue
        for record, result in zip(records, results, strict=True):
            record["closed_contradictions"] = close_resolved_contradictions(
                connection, UUID(result["decision_id"])
            )
        refused = _commit_unit(connection, records)
        if refused:
            count -= len(unit)
            longest = max(longest, time.monotonic() - unit_started)
            applied.extend(_timed(refused, unit_started, verified))
            continue
        longest = max(longest, time.monotonic() - unit_started)
        applied.extend(_timed(records, unit_started, verified))
        done(count)
    return _batch_result(applied, reversals) | {
        "lock_waits": lock_waits[0],
        "longest_unit_seconds": round(longest, 1),
    }


def _prepare_and_apply(
    connection: Connection[Any],
    unit: list[PairEvaluation],
    started: datetime,
    budget: timedelta | None,
    lock_waits: list[int],
) -> tuple[dict[str, Any], dict[UUID, frozenset[tuple[Any, Any]]], list[dict[str, Any]]] | None:
    """Snapshot, baseline and apply one unit; None when the budget ends first.

    Ingestion holds the identity admission lock in bursts that can outlast the
    batch's lock timeout (61 s seen on 1 December 2026). A timeout here leaves
    nothing of this unit committed, so it is rolled back and retried rather than
    ending the batch and discarding the record of every unit already merged.
    A timeout after the merge (verify, reversal) still ends the batch as before.
    """
    while True:
        try:
            before = snapshot(
                connection,
                sorted(
                    {
                        team
                        for member in unit
                        for team in (member.survivor, member.absorbed)
                        if team is not None
                    }
                ),
            )
            before["hidden"] = {
                member.absorbed: hidden(connection, member.survivor, member.absorbed)
                for member in unit
                if member.survivor is not None and member.absorbed is not None
            }
            existing = {
                member.absorbed: frozenset(
                    duplicate_dates(connection, member.survivor)
                    | duplicate_dates(connection, member.absorbed)
                )
                for member in unit
                if member.survivor is not None and member.absorbed is not None
            }
            return before, existing, _apply_unit(connection, unit)
        except LockNotAvailable:
            connection.rollback()
            lock_waits[0] += 1
            if budget is not None and datetime.now(UTC) - started > budget:
                return None


# --- UNIVERSAL_NAME_FOLD_V1: persisted names folded before transliteration -------------

_REFOLD_CANDIDATES = """
SELECT a.provider_code,a.provider_team_id,a.normalized_name,
       array_remove(ARRAY[o.name,t.name],NULL) AS names
FROM football.product_team_aliases a
JOIN football.product_teams t ON t.team_id=a.team_id
LEFT JOIN football.providers p ON p.code=a.provider_code
LEFT JOIN football.current_team_observations o
       ON o.provider_id=p.id AND o.provider_team_id=a.provider_team_id
WHERE t.name ~ %(letters)s OR o.name ~ %(letters)s
"""


def _legacy_name(name: str) -> str:
    """``normalize_team_name`` as it was before transliteration: letters NFKD cannot
    decompose ("ø", "ł", "æ") became word breaks."""
    blanked = "".join(" " if ord(c) in TRANSLITERATION else c for c in name.casefold())
    return normalize_team_name(blanked)


def refold_aliases(connection: Connection[Any], *, apply: bool = True) -> dict[str, Any]:
    """Rewrite stored alias names that the earlier fold produced from a name
    with letters NFKD cannot decompose ("s nderjyske" for "Sønderjyske"), from the
    provider's current observed name or the team's own name. Only a value the old fold
    produced from one of those names is rewritten, so a reviewed or hand-written alias
    stays. A rewritten name another team already holds (same country) is reported as a
    collision: both teams keep their rows and R08 judges them by schedules and
    provider evidence, never by the name. Idempotent; the caller commits."""
    letters = "[" + "".join(chr(code) for code in TRANSLITERATION) + "]"
    updates: list[tuple[str, str, str, str]] = []
    for code, native, stored, names in connection.execute(_REFOLD_CANDIDATES, {"letters": letters}):
        for name in names:
            folded = normalize_team_name(name)
            if folded and folded != stored and _legacy_name(name) == stored:
                updates.append((folded, code, native, stored))
                break
    collisions: list[dict[str, str]] = []
    for folded, code, native, _stored in updates:
        other = connection.execute(
            """SELECT b.team_id FROM football.product_team_aliases a
               JOIN football.product_team_aliases b
                 ON b.normalized_name=%s AND b.team_id<>a.team_id
                AND b.country IS NOT DISTINCT FROM a.country
               WHERE a.provider_code=%s AND a.provider_team_id=%s LIMIT 1""",
            (folded, code, native),
        ).fetchone()
        if other is not None:
            collisions.append({"provider": code, "native": native, "name": folded,
                               "other_team_id": str(other[0])})  # fmt: skip
    if apply and updates:
        connection.cursor().executemany(
            """UPDATE football.product_team_aliases SET normalized_name=%s
               WHERE provider_code=%s AND provider_team_id=%s AND normalized_name=%s""",
            updates,
        )
    return {"aliases": len(updates),
            "collisions": len(collisions), "collision_sample": collisions[:20]}  # fmt: skip
