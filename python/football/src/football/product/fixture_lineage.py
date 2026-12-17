"""Canonical routing for fixtures hidden by a governed duplicate resolution.

A provider native stays bound to the copy it was first admitted to. When that copy is
absorbed into a served fixture (``football.product_fixture_successors``), the native's
later state belongs to the served fixture, so a result can never land only on a hidden
copy. Routing requires the observation to describe the served fixture's occurrence
(``SAME_OCCURRENCE``): its kickoff; the same UTC day with the same home and away teams
by canonical identity (one pair of teams cannot meet twice in a day); or the kickoff
the copy showed when a governed cross-kickoff decision proved it the same occurrence
(recorded in the decision's ``kickoff.member_kickoffs``). A native reporting any other
kickoff is not proven to be the same occurrence and stays on its copy.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.errors import CheckViolation

from football.product.fixture_attribution import fixture_attribution
from football.product.history_corrections import correct_stale_history

# The kickoff a governed cross-kickoff decision recorded for the hidden copy.
_DECIDED_AT = """EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions decided
    WHERE decided.member_fixture_id={member} AND decided.active
      AND decided.resolution_status='DUPLICATE_RESOLVED'
      AND (decided.evidence_json->'kickoff'->'member_kickoffs'->>({member}::text))::timestamptz
          ={kickoff})"""


# A team's canonical identity: the survivor of its current team merge, else itself (as
# football.product_team_merge_at). Only teams that were ever absorbed pay for the lookup,
# so a scan of every fixture stays cheap.
CANONICAL_TEAM = """(CASE WHEN {team} IN (SELECT d.absorbed_team_id
                                         FROM football.product_team_merge_decisions d)
         THEN football.product_team_merge_at({team},statement_timestamp()) ELSE {team} END)"""


def canonical_pairing(alias: str) -> tuple[str, str]:
    """SQL for the canonical home and away team of the fixture row ``alias``."""
    return (
        CANONICAL_TEAM.format(team=f"{alias}.home_team_id"),
        CANONICAL_TEAM.format(team=f"{alias}.away_team_id"),
    )


def _occurrence(target: str, member: str, kickoff: str) -> str:
    th, ta = canonical_pairing(target)
    mh, ma = canonical_pairing(member)
    return (
        f"({target}.kickoff_at={kickoff} OR "
        f"(({target}.kickoff_at AT TIME ZONE 'UTC')::date=({kickoff} AT TIME ZONE 'UTC')::date "
        f"AND (({target}.home_team_id,{target}.away_team_id)"
        f"=({member}.home_team_id,{member}.away_team_id) OR ({th},{ta})=({mh},{ma}))) "
        f"OR {_DECIDED_AT.format(member=f'{member}.fixture_id', kickoff=kickoff)})"
    )


# One real match (see the module docstring). Format with the target and member aliases.
SAME_OCCURRENCE = _occurrence("{t}", "{m}", "{m}.kickoff_at")

_SUCCESSOR_SERVED_SQL = f"""
SELECT s.successor_fixture_id FROM football.product_fixture_successors s
JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
JOIN football.product_fixtures member ON member.fixture_id=s.member_fixture_id
WHERE s.member_fixture_id=%(member)s
  AND {_occurrence("target", "member", "%(kickoff)s")}
"""


def served_fixture_sql(alias: str = "f", *, offset_zero: bool = True) -> str:
    """Authoritative SQL predicate selecting served, non-quarantined canonical fixtures."""
    suffix = "\n        OFFSET 0" if offset_zero else ""
    return f"""NOT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions r
        WHERE r.member_fixture_id={alias}.fixture_id AND r.active
          AND r.resolution_status<>'UNIQUE'
          AND NOT (r.resolution_status='DUPLICATE_RESOLVED'
                   AND r.representative_fixture_id={alias}.fixture_id){suffix})
    AND NOT EXISTS (
        SELECT 1 FROM football.product_result_quarantines q
        WHERE q.fixture_id={alias}.fixture_id AND q.released_at IS NULL{suffix})"""


SERVED_FIXTURE_SQL = served_fixture_sql("f")


def canonical_survivor_core_rank(
    *,
    final: bool,
    has_history: bool = False,
    verified: bool,
    holds_predictions: bool = False,
    single_owned_predictions: bool = False,
) -> tuple[bool, bool, bool, bool]:
    """Core evidence rank (elements [0:4] of ``canonical_survivor_rank``)."""
    return (
        not final,
        not has_history,
        not verified,
        single_owned_predictions and not holds_predictions,
    )


def canonical_survivor_rank(
    *,
    final: bool,
    verified: bool,
    has_history: bool = False,
    holds_predictions: bool = False,
    single_owned_predictions: bool = False,
    primary_authority: bool = False,
    provider_count: int = 0,
    has_round_name: bool = False,
    exact_kickoff: bool = True,
    extra_tie_breakers: tuple[Any, ...] = (),
    fixture_id: Any = None,
) -> tuple[Any, ...]:
    """Single authoritative survivor-ranking key across fixture duplicate resolvers.

    Lower tuple wins (use with ``min``). Preserves final results, existing history,
    verified identity, prediction ownership, Soccerway primary authority, and stable ID.
    Any ``extra_tie_breakers`` (such as status priority and ``updated_at``) are evaluated
    immediately before the final deterministic ``fixture_id`` tie-breaker.
    """
    return (
        *canonical_survivor_core_rank(
            final=final,
            has_history=has_history,
            verified=verified,
            holds_predictions=holds_predictions,
            single_owned_predictions=single_owned_predictions,
        ),
        not exact_kickoff,
        not primary_authority,
        -provider_count,
        not has_round_name,
        *extra_tie_breakers,
        str(fixture_id),
    )


def served_fixture_for(connection: Connection[Any], fixture_id: UUID, kickoff: datetime) -> UUID:
    """The served fixture a hidden copy's observation at ``kickoff`` updates."""
    row = connection.execute(
        _SUCCESSOR_SERVED_SQL, {"member": fixture_id, "kickoff": kickoff}
    ).fetchone()
    return row[0] if row is not None else fixture_id


# A hidden copy holding a final its served occurrence lacks: the
# copy's newest final observation is the evidence. Open quarantines and recorded
# result conflicts on either fixture keep the case for review.
_HIDDEN_FINALS = f"""
SELECT s.member_fixture_id, s.successor_fixture_id, member.status, member.home_score,
       member.away_score, member.result_score_basis, evidence.source_snapshot_id,
       evidence.provider_code
FROM football.product_fixture_successors s
JOIN football.product_fixtures member ON member.fixture_id=s.member_fixture_id
JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
JOIN LATERAL (
    SELECT o.source_snapshot_id, o.provider_code
    FROM football.product_provider_fixture_observations o
    WHERE o.canonical_fixture_id=member.fixture_id AND o.kickoff_at=member.kickoff_at
      AND o.canonical_status=member.status
      AND (o.home_score,o.away_score)=(member.home_score,member.away_score)
    ORDER BY o.observed_at DESC,o.observation_id DESC LIMIT 1
) evidence ON true
WHERE member.status IN ('FINISHED','AWARDED')
  AND member.home_score IS NOT NULL AND member.away_score IS NOT NULL
  AND target.status NOT IN ('FINISHED','AWARDED','CANCELLED','ABANDONED')
  AND {SAME_OCCURRENCE.format(t="target", m="member")}
  AND (%(fixtures)s::uuid[] IS NULL OR s.successor_fixture_id=ANY(%(fixtures)s::uuid[])
       OR s.member_fixture_id=ANY(%(fixtures)s::uuid[]))
  AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                  WHERE q.fixture_id IN (member.fixture_id,target.fixture_id)
                    AND q.released_at IS NULL)
  AND NOT EXISTS (SELECT 1 FROM football.product_source_result_conflicts c
                  WHERE c.canonical_match_id IN (member.fixture_id,target.fixture_id))
ORDER BY s.successor_fixture_id,s.member_fixture_id
"""


def consolidate_hidden_finals(
    connection: Connection[Any], *, fixture_ids: list[UUID] | None = None, apply: bool = True
) -> list[dict[str, Any]]:
    """Carry each hidden copy's final onto its unfinished served fixture.

    Attributed to the snapshot that observed the final, so the effect journal and the
    provider write guard treat it as that provider's result. A served fixture with
    finals from two copies that disagree is left for review.
    """
    rows = connection.execute(_HIDDEN_FINALS, {"fixtures": fixture_ids}).fetchall()
    by_target: dict[UUID, list[tuple[Any, ...]]] = {}
    for row in rows:
        by_target.setdefault(row[1], []).append(row)
    decisions = []
    for target, finals in by_target.items():
        results = {(row[2], row[3], row[4], row[5]) for row in finals}
        member, _, status, home, away, basis, snapshot, provider = finals[0]
        decision = {
            "served_fixture_id": str(target),
            "hidden_fixture_ids": [str(row[0]) for row in finals],
            "result": [status, home, away, basis],
            "source_snapshot_id": str(snapshot),
            "provider": provider,
            "applied": False,
            "refusal": "HIDDEN_FINALS_DISAGREE" if len(results) > 1 else None,
        }
        if apply and decision["refusal"] is None:
            with fixture_attribution(connection, snapshot):
                updated = connection.execute(
                    """UPDATE football.product_fixtures
                          SET status=%s,home_score=%s,away_score=%s,result_score_basis=%s,
                              updated_at=clock_timestamp()
                        WHERE fixture_id=%s
                          AND status NOT IN ('FINISHED','AWARDED','CANCELLED','ABANDONED')""",
                    (status, home, away, basis, target),
                ).rowcount
            decision["applied"] = bool(updated)
            if updated:
                correct_stale_history(connection, target)
        decisions.append(decision)
    if apply:
        decisions += reveal_unconsolidated_finals(connection, fixture_ids=fixture_ids)
    return decisions


# A hidden copy holding the only final that consolidation cannot carry: lineage does not
# reach a served fixture of the copy's occurrence (another day or teams, or none). The
# served fixture's unplayed occurrence contradicts the copy's played one, so the copy
# is shown again rather than hiding the result. Same evidence as consolidation; open
# quarantines and recorded conflicts stay in review.
_UNCONSOLIDATED_FINALS = f"""
{{scope}}
SELECT r.member_fixture_id, served.fixture_id, member.status, member.home_score,
       member.away_score, member.result_score_basis
FROM football.fixture_identity_resolutions r
JOIN football.product_fixtures member ON member.fixture_id=r.member_fixture_id
LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id=r.member_fixture_id
JOIN football.product_fixtures served
  ON served.fixture_id=COALESCE(s.successor_fixture_id,r.representative_fixture_id)
WHERE r.active AND r.resolution_status='DUPLICATE_RESOLVED'
  AND r.member_fixture_id<>r.representative_fixture_id
  AND member.status IN ('FINISHED','AWARDED')
  AND member.home_score IS NOT NULL AND member.away_score IS NOT NULL
  AND served.status NOT IN ('FINISHED','AWARDED')
  AND (s.member_fixture_id IS NULL OR NOT {SAME_OCCURRENCE.format(t="served", m="member")})
  AND EXISTS (
      SELECT 1 FROM football.product_provider_fixture_observations o
      WHERE o.canonical_fixture_id=member.fixture_id AND o.kickoff_at=member.kickoff_at
        AND o.canonical_status=member.status
        AND (o.home_score,o.away_score)=(member.home_score,member.away_score))
  {{filter}}
  AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                  WHERE q.fixture_id IN (member.fixture_id,served.fixture_id)
                    AND q.released_at IS NULL)
  AND NOT EXISTS (SELECT 1 FROM football.product_source_result_conflicts c
                  WHERE c.canonical_match_id IN (member.fixture_id,served.fixture_id))
ORDER BY r.member_fixture_id
"""

_TEAM_MERGE_CTES = """
WITH canonical_root AS MATERIALIZED (
    SELECT DISTINCT ON (d.absorbed_team_id)
           d.absorbed_team_id AS team_id,
           d.survivor_team_id AS root_id,
           d.disposition
    FROM football.product_team_merge_decisions d
    WHERE d.decided_at <= statement_timestamp()
    ORDER BY d.absorbed_team_id, d.decided_at DESC, d.decision_id DESC
),
merged_root AS (
    SELECT team_id, root_id
    FROM canonical_root
    WHERE disposition = 'MERGED'
),
team_members AS (
    SELECT root_id, array_agg(team_id) || ARRAY[root_id] AS member_ids
    FROM merged_root
    GROUP BY root_id
)
"""

_ALL_FINALS = (
    _TEAM_MERGE_CTES
    + """,
unfinished AS MATERIALIZED (
    SELECT fixture_id, kickoff_at, home_team_id, away_team_id
    FROM football.product_fixtures
    WHERE status NOT IN ('FINISHED', 'AWARDED')
),
candidate_links AS (
    SELECT r.member_fixture_id, u.fixture_id AS served_fixture_id,
           u.kickoff_at AS served_kickoff_at, u.home_team_id AS served_home_team_id,
           u.away_team_id AS served_away_team_id, true AS has_successor
    FROM unfinished u
    JOIN football.product_fixture_successors s ON s.successor_fixture_id = u.fixture_id
    JOIN football.fixture_identity_resolutions r
      ON r.member_fixture_id = s.member_fixture_id
     AND r.active AND r.resolution_status = 'DUPLICATE_RESOLVED'
     AND r.member_fixture_id <> r.representative_fixture_id
    UNION ALL
    SELECT r.member_fixture_id, u.fixture_id AS served_fixture_id,
           u.kickoff_at AS served_kickoff_at, u.home_team_id AS served_home_team_id,
           u.away_team_id AS served_away_team_id, false AS has_successor
    FROM unfinished u
    JOIN football.fixture_identity_resolutions r
      ON r.representative_fixture_id = u.fixture_id
     AND r.active AND r.resolution_status = 'DUPLICATE_RESOLVED'
     AND r.member_fixture_id <> r.representative_fixture_id
     AND NOT EXISTS (SELECT 1 FROM football.product_fixture_successors s2
                     WHERE s2.member_fixture_id = r.member_fixture_id)
),
candidate_members AS MATERIALIZED (
    SELECT cl.*, member.status, member.home_score, member.away_score,
           member.result_score_basis, member.kickoff_at, member.home_team_id, member.away_team_id
    FROM candidate_links cl
    JOIN football.product_fixtures member ON member.fixture_id = cl.member_fixture_id
    WHERE member.status IN ('FINISHED', 'AWARDED')
      AND member.home_score IS NOT NULL AND member.away_score IS NOT NULL
)
SELECT cm.member_fixture_id, cm.served_fixture_id, cm.status, cm.home_score, cm.away_score,
       cm.result_score_basis
FROM candidate_members cm
LEFT JOIN merged_root scr_h ON scr_h.team_id = cm.served_home_team_id
LEFT JOIN merged_root scr_a ON scr_a.team_id = cm.served_away_team_id
LEFT JOIN merged_root mcr_h ON mcr_h.team_id = cm.home_team_id
LEFT JOIN merged_root mcr_a ON mcr_a.team_id = cm.away_team_id
WHERE (NOT cm.has_successor OR NOT (
        cm.served_kickoff_at = cm.kickoff_at
        OR ((cm.served_kickoff_at AT TIME ZONE 'UTC')::date
            = (cm.kickoff_at AT TIME ZONE 'UTC')::date
            AND ((cm.served_home_team_id, cm.served_away_team_id)
                 = (cm.home_team_id, cm.away_team_id)
                 OR (COALESCE(scr_h.root_id, cm.served_home_team_id),
                     COALESCE(scr_a.root_id, cm.served_away_team_id))
                    = (COALESCE(mcr_h.root_id, cm.home_team_id),
                       COALESCE(mcr_a.root_id, cm.away_team_id))))
        OR EXISTS (
            SELECT 1 FROM football.fixture_identity_resolutions decided
            WHERE decided.member_fixture_id = cm.member_fixture_id AND decided.active
              AND decided.resolution_status = 'DUPLICATE_RESOLVED'
              AND (decided.evidence_json->'kickoff'->'member_kickoffs'->>(
                  cm.member_fixture_id::text))::timestamptz = cm.kickoff_at)))
  AND EXISTS (
      SELECT 1 FROM football.product_provider_fixture_observations o
      WHERE o.canonical_fixture_id = cm.member_fixture_id AND o.kickoff_at = cm.kickoff_at
        AND o.canonical_status = cm.status
        AND (o.home_score, o.away_score) = (cm.home_score, cm.away_score))
  AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                  WHERE q.fixture_id IN (cm.member_fixture_id, cm.served_fixture_id)
                    AND q.released_at IS NULL)
  AND NOT EXISTS (SELECT 1 FROM football.product_source_result_conflicts c
                  WHERE c.canonical_match_id IN (cm.member_fixture_id, cm.served_fixture_id))
ORDER BY cm.member_fixture_id
"""
)

# Scoped to fixtures: the resolutions that can name one of them as served or hidden
# copy are found through the member, representative and successor indexes first, so a
# consolidation under the identity locks no longer scans every resolution (#931).
_SCOPED_FINALS = _UNCONSOLIDATED_FINALS.format(
    scope="""WITH scoped AS MATERIALIZED (
    SELECT member_fixture_id FROM football.fixture_identity_resolutions
    WHERE active AND member_fixture_id=ANY(%(fixtures)s::uuid[])
    UNION SELECT member_fixture_id FROM football.fixture_identity_resolutions
    WHERE active AND representative_fixture_id=ANY(%(fixtures)s::uuid[])
    UNION SELECT member_fixture_id FROM football.product_fixture_successors
    WHERE successor_fixture_id=ANY(%(fixtures)s::uuid[]))""",
    filter="""AND r.member_fixture_id IN (SELECT member_fixture_id FROM scoped)
  AND (served.fixture_id=ANY(%(fixtures)s::uuid[])
       OR member.fixture_id=ANY(%(fixtures)s::uuid[]))""",
)


# A served copy holding a final, hidden behind a copy that is no product fixture (a
# history-only archive row): nothing serves the final, so the copy is shown again. Its
# final is proven by the eligible history of that copy (same kickoff and score) or by a
# provider observation; a served copy of the same occurrence, open quarantines and
# recorded conflicts leave it in review (77 production copies on 7 December 2026, from
# RealFixtureIdentityV1 and team merges before the #869 backstop refused the pattern).
_UNSERVED_REPRESENTATIVE = (
    _TEAM_MERGE_CTES
    + """,
unserved AS MATERIALIZED (
    SELECT r.member_fixture_id, r.representative_fixture_id,
           member.status, member.home_score, member.away_score, member.result_score_basis,
           member.kickoff_at, member.home_team_id, member.away_team_id
    FROM football.fixture_identity_resolutions r
    JOIN football.product_fixtures member ON member.fixture_id = r.member_fixture_id
    WHERE r.active AND r.resolution_status = 'DUPLICATE_RESOLVED'
      AND r.member_fixture_id <> r.representative_fixture_id
      AND (%(fixtures)s::uuid[] IS NULL OR r.member_fixture_id = ANY(%(fixtures)s::uuid[])
           OR r.representative_fixture_id = ANY(%(fixtures)s::uuid[]))
      AND NOT EXISTS (SELECT 1 FROM football.product_fixtures t
                      WHERE t.fixture_id = r.representative_fixture_id)
      AND member.status IN ('FINISHED', 'AWARDED')
      AND member.home_score IS NOT NULL AND member.away_score IS NOT NULL
)
SELECT u.member_fixture_id, u.representative_fixture_id, u.status, u.home_score,
       u.away_score, u.result_score_basis
FROM unserved u
LEFT JOIN merged_root cr_h ON cr_h.team_id = u.home_team_id
LEFT JOIN merged_root cr_a ON cr_a.team_id = u.away_team_id
LEFT JOIN team_members hm ON hm.root_id = COALESCE(cr_h.root_id, u.home_team_id)
LEFT JOIN team_members am ON am.root_id = COALESCE(cr_a.root_id, u.away_team_id)
WHERE (EXISTS (SELECT 1 FROM football.product_eligible_fixture_history_at(
                   statement_timestamp(), ARRAY[u.representative_fixture_id]) h
               WHERE h.kickoff_at = u.kickoff_at
                 AND (h.home_goals, h.away_goals) = (u.home_score, u.away_score))
       OR EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                  WHERE o.canonical_fixture_id = u.member_fixture_id AND o.kickoff_at = u.kickoff_at
                    AND o.canonical_status = u.status
                    AND (o.home_score, o.away_score) = (u.home_score, u.away_score)))
  AND NOT EXISTS (
      SELECT 1 FROM football.product_fixtures other
      WHERE other.fixture_id <> u.member_fixture_id
        AND other.kickoff_at BETWEEN u.kickoff_at - interval '2 days'
                                 AND u.kickoff_at + interval '2 days'
        AND (other.kickoff_at AT TIME ZONE 'UTC')::date
            = (u.kickoff_at AT TIME ZONE 'UTC')::date
        AND other.home_team_id = ANY(COALESCE(hm.member_ids, ARRAY[u.home_team_id]))
        AND other.away_team_id = ANY(COALESCE(am.member_ids, ARRAY[u.away_team_id]))
        AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions x
                        WHERE x.member_fixture_id = other.fixture_id AND x.active
                          AND x.resolution_status = 'DUPLICATE_RESOLVED'
                          AND x.representative_fixture_id <> x.member_fixture_id))
  AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                  WHERE q.fixture_id = u.member_fixture_id AND q.released_at IS NULL)
  AND NOT EXISTS (SELECT 1 FROM football.product_source_result_conflicts c
                  WHERE c.canonical_match_id = u.member_fixture_id)
ORDER BY u.member_fixture_id
"""
)


def reveal_unconsolidated_finals(
    connection: Connection[Any], *, fixture_ids: list[UUID] | None = None
) -> list[dict[str, Any]]:
    """Show again each hidden copy whose late final consolidation cannot carry.

    The hiding resolution is deactivated, so the copy and its final are served; so is a
    served copy hidden behind a copy that is no product fixture. The
    dependents backstop is checked inside a savepoint: a reveal it refuses (it would
    unserve an upstream copy's forecasts) is rolled back alone and left for review.
    """
    if fixture_ids is not None and not fixture_ids:
        return []
    query = _ALL_FINALS if fixture_ids is None else _SCOPED_FINALS
    rows = connection.execute(query, {"fixtures": fixture_ids}).fetchall()
    decisions = _reveal(connection, rows, "REVEAL_UNCONSOLIDATED_FINAL")
    rows = connection.execute(_UNSERVED_REPRESENTATIVE, {"fixtures": fixture_ids}).fetchall()
    return decisions + _reveal(connection, rows, "REVEAL_UNSERVED_REPRESENTATIVE_FINAL")


def _reveal(
    connection: Connection[Any], rows: list[tuple[Any, ...]], action: str
) -> list[dict[str, Any]]:
    """Deactivate each row's hiding resolution, checking the backstop per copy."""
    decisions = []
    for member, served, status, home, away, basis in rows:
        decision = {
            "served_fixture_id": str(served),
            "hidden_fixture_ids": [str(member)],
            "result": [status, home, away, basis],
            "action": action,
            "applied": False,
            "refusal": None,
        }
        try:
            with connection.transaction():
                connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents IMMEDIATE")
                connection.execute(
                    """UPDATE football.fixture_identity_resolutions SET active=false
                       WHERE member_fixture_id=%s AND active
                         AND resolution_status='DUPLICATE_RESOLVED'
                         AND representative_fixture_id<>member_fixture_id""",
                    (member,),
                )
                connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
            decision["applied"] = True
        except CheckViolation as error:
            decision["refusal"] = f"BACKSTOP_REFUSED:{error.diag.message_primary}"
        finally:
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
        decisions.append(decision)
    return decisions
