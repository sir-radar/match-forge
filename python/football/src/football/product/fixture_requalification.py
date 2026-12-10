"""Promote provisional fixtures once every identity input is independently verified.

A provider fixture is admitted PROVISIONAL, under a provider-scoped ID, while its teams,
competition or season are unproven. Nothing used to revisit it after those inputs were
proven, so provisional admission became permanent. This rule closes that gap in place:
the fixture keeps its ID and every reference, and gains a UNIQUE resolution recording
the evidence that qualified it.

Grandfathered team confirmations (``PRE_ADMISSION_LEDGER_V1``) are not evidence. Those
teams include unreconciled duplicates, so their fixtures wait for team admission. An
evidenced team that shares a name with another club ID in the same competition also
waits, for the team identity reconciliation to merge or separate them.
"""

from __future__ import annotations

import json
import time as clock
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.pq import TransactionStatus

from football.product.domain import sha256_json, stable_id
from football.product.fixture_attribution import fixture_attribution
from football.product.provider_admission import ProviderSuspendedError, provider_permission
from football.storage.locks import IDENTITY_ADMISSION_LOCK, bounded_critical_section

RESOLUTION_VERSION = "ProvisionalFixtureRequalificationV1"
RESOLUTION_REASON = "Provisional fixture requalified: competition, season and teams verified"
BATCH = 500
PROMOTE_BATCH = 50
MAX_PAGES = 20
IN_LOCK_MAX_PAGES = 2
IN_LOCK_BUDGET_SECONDS = 2.0
# Any other fixture of either team this close is a duplicate or schedule conflict to settle
# first; it matches the window the schedule-conflict quarantine uses.
TWIN_WINDOW = "36 hours"
LIVE_WINDOW_PAST = timedelta(hours=4)
LIVE_WINDOW_FUTURE = timedelta(minutes=15)
IMMINENT_WINDOW = timedelta(hours=48)
OBSERVATION_KICKOFF_TOLERANCE = timedelta(minutes=15)
LIVE_STATUSES = frozenset({"LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED"})
OPEN_STATUSES = LIVE_STATUSES | {"SCHEDULED"}
VALID_SCORE_BASES = frozenset({"REGULATION_90", "EXTRA_TIME", "PENALTY_SHOOTOUT"})
CHECKS = (
    "COMPETITION_METADATA_VERIFIED",
    "SEASON_KNOWN",
    "TEAMS_ADMITTED_WITH_EVIDENCE",
    "TEAMS_NOT_ABSORBED_BY_A_MERGE",
    "NO_SAME_NAME_TEAM_IN_COMPETITION",
    "UNCONTRADICTED_NATIVE_EVIDENCE",
    "NO_FIXTURE_OF_EITHER_TEAM_WITHIN_WINDOW",
)

# Shared 6-tier investigation priority across live reconciliation, Scores,
# Resolve Duplicates, and Correct Fixture Dates:
# 1. Live fixtures with identity or score blockers
# 2. Awaiting Results (overdue) fixtures
# 3. Upcoming fixtures with imminent kickoff (<48h) and identity blockers
# 4. Unconfirmed and provisional records
# 5. Other known integrity conflicts (supplied by caller where applicable)
# 6. Remaining eligible fixtures
PRIORITY_TIER_SQL = """CASE
    WHEN {f}.status IN ('LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
     AND {f}.kickoff_at BETWEEN statement_timestamp()-interval '4 hours'
                            AND statement_timestamp()+interval '15 minutes'
     AND ({f}.identity_status<>'VERIFIED' OR {f}.home_score IS NULL OR {f}.away_score IS NULL)
    THEN 1
    WHEN {f}.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
     AND {f}.kickoff_at<statement_timestamp()-interval '4 hours'
    THEN 2
    WHEN {f}.status='SCHEDULED'
     AND {f}.kickoff_at BETWEEN statement_timestamp()-interval '4 hours'
                            AND statement_timestamp()+interval '48 hours'
     AND {f}.identity_status<>'VERIFIED'
    THEN 3
    WHEN {f}.identity_status<>'VERIFIED'
    THEN 4
    ELSE 6
END"""


def priority_tier(
    status: str,
    identity_status: str,
    kickoff_at: datetime,
    home_score: int | None,
    away_score: int | None,
    now: datetime,
    *,
    has_conflict: bool = False,
) -> int:
    """Shared 6-tier priority (1 = highest) for live, overdue, imminent and remaining fixtures."""
    in_play = status in LIVE_STATUSES and (
        now - LIVE_WINDOW_PAST <= kickoff_at <= now + LIVE_WINDOW_FUTURE
    )
    if in_play and (identity_status != "VERIFIED" or home_score is None or away_score is None):
        return 1
    if status in OPEN_STATUSES and kickoff_at < now - LIVE_WINDOW_PAST:
        return 2
    if (
        status == "SCHEDULED"
        and identity_status != "VERIFIED"
        and now - LIVE_WINDOW_PAST <= kickoff_at <= now + IMMINENT_WINDOW
    ):
        return 3
    if identity_status != "VERIFIED":
        return 4
    return 5 if has_conflict else 6


_TIER_EXPR = PRIORITY_TIER_SQL.format(f="f")

CANDIDATES = f"""
WITH RECURSIVE active_merges AS (
    SELECT absorbed_team_id, survivor_team_id, 1 AS depth
    FROM football.product_team_merge_decisions
    WHERE disposition = 'MERGED'
    UNION ALL
    SELECT am.absorbed_team_id, d.survivor_team_id, am.depth + 1
    FROM active_merges am
    JOIN football.product_team_merge_decisions d
      ON d.absorbed_team_id = am.survivor_team_id AND d.disposition = 'MERGED'
    WHERE am.depth < 8
), merge_root AS MATERIALIZED (
    SELECT DISTINCT ON (absorbed_team_id) absorbed_team_id, survivor_team_id AS root_id
    FROM active_merges
    ORDER BY absorbed_team_id, depth DESC
), team_aliases_by_root AS MATERIALIZED (
    SELECT root_id, array_agg(absorbed_team_id) AS absorbed_ids
    FROM merge_root
    GROUP BY root_id
), evidenced AS MATERIALIZED (
    SELECT a.team_id, a.rule, a.evidence_sha256,
           ARRAY[a.team_id] || COALESCE(ta.absorbed_ids, '{{}}'::uuid[]) AS member_ids
    FROM football.team_identity_admissions a
    LEFT JOIN merge_root mr ON mr.absorbed_team_id = a.team_id
    LEFT JOIN team_aliases_by_root ta ON ta.root_id = a.team_id
    WHERE a.state = 'CONFIRMED'
      AND mr.absorbed_team_id IS NULL
      AND (a.rule <> 'PRE_ADMISSION_LEDGER_V1'
           OR EXISTS (SELECT 1 FROM football.product_fixtures vf
                      WHERE vf.identity_status = 'VERIFIED'
                        AND (vf.home_team_id = a.team_id OR vf.away_team_id = a.team_id)))
)
SELECT f.fixture_id, f.competition_id, m.season_id, f.kickoff_at,
       home.team_id, home.rule, home.evidence_sha256,
       away.team_id, away.rule, away.evidence_sha256,
       native.provider_code, native.provider_match_id, state.state, state.latest_decision_id,
       {_TIER_EXPR} AS priority_tier
FROM football.product_fixtures f
JOIN football.matches m ON m.id = f.fixture_id
JOIN football.product_competitions c
  ON c.competition_id = f.competition_id AND c.metadata_status = 'VERIFIED'
LEFT JOIN merge_root hmr ON hmr.absorbed_team_id = f.home_team_id
LEFT JOIN merge_root amr ON amr.absorbed_team_id = f.away_team_id
JOIN evidenced home ON home.team_id = COALESCE(hmr.root_id, f.home_team_id)
JOIN evidenced away ON away.team_id = COALESCE(amr.root_id, f.away_team_id)
CROSS JOIN LATERAL (
    SELECT min(o.provider_code) AS provider_code, min(o.provider_match_id) AS provider_match_id,
           count(DISTINCT (o.provider_code, o.provider_match_id)) AS natives
    FROM football.product_provider_fixture_observations o
    WHERE o.canonical_fixture_id = f.fixture_id
) native
LEFT JOIN football.native_identity_states state
  ON state.provider_code = native.provider_code
 AND state.provider_match_id = native.provider_match_id
WHERE f.identity_status = 'PROVISIONAL'
  AND home.team_id <> away.team_id
  AND (%(ids)s::uuid[] IS NULL OR f.fixture_id = ANY(%(ids)s::uuid[]))
  AND (%(after_tier)s::int IS NULL
       OR ({_TIER_EXPR}, f.kickoff_at, f.fixture_id)
          > (%(after_tier)s::int, %(after_kickoff)s::timestamptz, %(after_id)s::uuid))
  AND native.natives >= 1
  AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                  WHERE r.member_fixture_id = f.fixture_id AND r.active)
  -- An open contradiction on any attached native outlives later review decisions.
  AND NOT EXISTS (
      SELECT 1 FROM football.product_provider_fixture_observations o
      JOIN football.native_identity_states s
        ON s.provider_code = o.provider_code AND s.provider_match_id = o.provider_match_id
      WHERE o.canonical_fixture_id = f.fixture_id
        AND (s.state = 'CONTRADICTED' OR s.open_contradiction_id IS NOT NULL))
  AND NOT EXISTS (
      SELECT 1 FROM football.product_provider_fixture_observations o
      JOIN football.native_latest_mapping_decisions d
        ON d.provider_code = o.provider_code AND d.provider_match_id = o.provider_match_id
      WHERE o.canonical_fixture_id = f.fixture_id AND d.disposition = 'CONTRADICTORY')
  -- An admitted team can still duplicate another club ID in the same competition (a
  -- new-club confirmation cannot see a twin with no verified fixture at its kickoffs).
  AND NOT EXISTS (
      SELECT 1 FROM football.product_team_aliases mine
      JOIN football.product_team_aliases other
        ON other.normalized_name = mine.normalized_name AND other.team_id <> mine.team_id
      LEFT JOIN merge_root omr ON omr.absorbed_team_id = other.team_id
      WHERE mine.team_id IN (home.team_id, away.team_id)
        AND COALESCE(omr.root_id, other.team_id) <> mine.team_id
        AND EXISTS (SELECT 1 FROM football.product_fixtures shared
                    WHERE shared.competition_id = f.competition_id
                      AND (shared.home_team_id = other.team_id
                           OR shared.away_team_id = other.team_id)))
  AND NOT EXISTS (
      SELECT 1 FROM football.product_fixtures o
      WHERE o.fixture_id <> f.fixture_id
        AND o.kickoff_at BETWEEN f.kickoff_at - interval '{TWIN_WINDOW}'
                             AND f.kickoff_at + interval '{TWIN_WINDOW}'
        AND (o.home_team_id = ANY(home.member_ids || away.member_ids)
             OR o.away_team_id = ANY(home.member_ids || away.member_ids)))
ORDER BY {_TIER_EXPR}, f.kickoff_at, f.fixture_id
LIMIT %(limit)s
"""


def find_candidates(
    connection: Connection[Any],
    *,
    fixture_ids: tuple[UUID, ...] | None = None,
    limit: int = BATCH,
    max_pages: int = MAX_PAGES,
    budget_seconds: float | None = None,
) -> list[tuple[Any, ...]]:
    """Discover qualifying provisional fixtures without holding any write lock."""
    found: list[tuple[Any, ...]] = []
    after: tuple[Any, Any, Any] = (None, None, None)
    deadline = clock.monotonic() + budget_seconds if budget_seconds is not None else None
    for _ in range(max_pages):
        if deadline is not None and clock.monotonic() >= deadline:
            break
        rows = connection.execute(
            CANDIDATES,
            {
                "ids": list(fixture_ids) if fixture_ids is not None else None,
                "limit": limit,
                "after_tier": after[0],
                "after_kickoff": after[1],
                "after_id": after[2],
            },
        ).fetchall()
        for row in rows:
            if row[2] != stable_id("season", row[1], "Unknown"):
                found.append(row)
        if len(rows) < limit or len(found) >= limit:
            break
        after = (rows[-1][14], rows[-1][3], rows[-1][0])
    return found[:limit]


def requalify_provisional_fixtures(
    connection: Connection[Any],
    *,
    fixture_ids: tuple[UUID, ...] | None = None,
    limit: int = BATCH,
    max_pages: int | None = None,
    budget_seconds: float | None = None,
) -> int:
    """Verify up to ``limit`` qualifying provisional fixtures; return how many changed."""
    return len(
        requalify_provisional_fixture_ids(
            connection,
            fixture_ids=fixture_ids,
            limit=limit,
            max_pages=max_pages,
            budget_seconds=budget_seconds,
        )
    )


def requalify_provisional_fixture_ids(
    connection: Connection[Any],
    *,
    fixture_ids: tuple[UUID, ...] | None = None,
    limit: int = BATCH,
    max_pages: int | None = None,
    budget_seconds: float | None = None,
) -> list[UUID]:
    """Verify up to ``limit`` qualifying provisional fixtures and return their IDs.

    When called inside an open transaction (caller already holds IDENTITY_ADMISSION_LOCK),
    caps unscoped scans to ``IN_LOCK_MAX_PAGES`` / ``IN_LOCK_BUDGET_SECONDS`` so no
    background sync can hold the shared lock for minutes. When called on an idle
    connection, discovers candidates read-only outside any lock and promotes in short
    bounded locked batches.
    """
    in_tx = connection.info.transaction_status != TransactionStatus.IDLE
    if not in_tx:
        return requalify_provisional_unlocked(connection, fixture_ids=fixture_ids, limit=limit)
    effective_pages = (
        max_pages
        if max_pages is not None
        else (MAX_PAGES if fixture_ids is not None else IN_LOCK_MAX_PAGES)
    )
    effective_budget = (
        budget_seconds
        if budget_seconds is not None
        else (None if fixture_ids is not None else IN_LOCK_BUDGET_SECONDS)
    )
    rows = find_candidates(
        connection,
        fixture_ids=fixture_ids,
        limit=limit,
        max_pages=effective_pages,
        budget_seconds=effective_budget,
    )
    promoted: list[UUID] = []
    for row in rows:
        if len(promoted) < limit and _promote(connection, row):
            promoted.append(row[0])
    return promoted


def requalify_provisional_unlocked(
    connection: Connection[Any],
    *,
    fixture_ids: tuple[UUID, ...] | None = None,
    limit: int = BATCH,
    batch_size: int = PROMOTE_BATCH,
) -> list[UUID]:
    """Discover candidates read-only outside locks, then promote in short bounded batches."""
    _idle(connection)
    candidates = find_candidates(connection, fixture_ids=fixture_ids, limit=limit)
    _idle(connection)
    if not candidates:
        return []
    promoted: list[UUID] = []
    for offset in range(0, len(candidates), batch_size):
        chunk = candidates[offset : offset + batch_size]
        with bounded_critical_section(
            connection, (IDENTITY_ADMISSION_LOCK,), operation="fixture_requalification"
        ):
            for row in chunk:
                if _promote(connection, row):
                    promoted.append(row[0])
    return promoted


def _promote(connection: Connection[Any], row: tuple[Any, ...]) -> bool:
    (
        fixture,
        competition,
        season,
        _kickoff,
        home,
        home_rule,
        home_evidence,
        away,
        away_rule,
        away_evidence,
        provider,
        native,
        native_state,
        native_decision,
        _tier,
    ) = row
    if season == stable_id("season", competition, "Unknown"):
        return False
    # Revalidate under IDENTITY_ADMISSION_LOCK so concurrent merges or resolutions
    # between read-only candidate discovery and locked promotion never write stale state.
    updated = connection.execute(
        """UPDATE football.product_fixtures f SET identity_status='VERIFIED'
           WHERE f.fixture_id=%s AND f.identity_status='PROVISIONAL'
             AND NOT EXISTS (
                 SELECT 1 FROM football.fixture_identity_resolutions r
                 WHERE r.member_fixture_id=f.fixture_id AND r.active)
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_team_merge_decisions md
                 WHERE md.absorbed_team_id IN (%s, %s) AND md.disposition='MERGED')""",
        (fixture, home, away),
    )
    if not updated.rowcount:
        return False
    evidence = {
        "rule": RESOLUTION_VERSION,
        "checks": list(CHECKS),
        "competition_id": str(competition),
        "season_id": str(season),
        "home_team": {
            "team_id": str(home),
            "admission_rule": home_rule,
            "admission_evidence_sha256": home_evidence,
        },
        "away_team": {
            "team_id": str(away),
            "admission_rule": away_rule,
            "admission_evidence_sha256": away_evidence,
        },
        "native": {
            "provider_code": provider,
            "provider_match_id": native,
            "identity_state": native_state,
            "latest_decision_id": str(native_decision) if native_decision else None,
        },
        "twin_window": TWIN_WINDOW,
    }
    connection.execute(
        """INSERT INTO football.fixture_identity_resolutions (
               canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
               resolution_status,selected_competition_id,resolution_reason,evidence_json,
               evidence_sha256,resolution_version,active,created_at)
           VALUES (%s,%s,%s,'UNIQUE',%s,%s,%s::jsonb,%s,%s,true,clock_timestamp())""",
        (
            fixture,
            fixture,
            fixture,
            competition,
            RESOLUTION_REASON,
            json.dumps(evidence),
            sha256_json(evidence),
            RESOLUTION_VERSION,
        ),
    )
    return True


def _idle(connection: Connection[Any]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def _urgent_provisional_targets(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None,
    window: tuple[datetime, datetime] | None,
    competition_root: UUID | None = None,
    now: datetime,
    limit: int,
) -> list[tuple[UUID, UUID, UUID]]:
    start, end = window if window is not None else (now - LIVE_WINDOW_PAST, now + IMMINENT_WINDOW)
    rows = connection.execute(
        f"""SELECT f.fixture_id,
                   football.product_team_merge_at(f.home_team_id,statement_timestamp()),
                   football.product_team_merge_at(f.away_team_id,statement_timestamp())
            FROM football.product_fixtures f
            WHERE f.identity_status='PROVISIONAL'
              AND (%(competition_root)s::uuid IS NULL
                   OR football.product_competition_root(f.competition_id)=%(competition_root)s)
              AND ((%(ids)s::uuid[] IS NOT NULL AND f.fixture_id=ANY(%(ids)s::uuid[]))
                   OR (%(ids)s::uuid[] IS NULL
                       AND f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s))
              AND NOT EXISTS (
                  SELECT 1 FROM football.fixture_identity_resolutions r
                  WHERE r.member_fixture_id=f.fixture_id AND r.active
                    AND r.representative_fixture_id<>f.fixture_id)
            ORDER BY {_TIER_EXPR},f.kickoff_at,f.fixture_id
            LIMIT %(limit)s""",
        {
            "ids": list(fixture_ids) if fixture_ids is not None else None,
            "start": start,
            "end": end,
            "competition_root": competition_root,
            "limit": limit,
        },
    ).fetchall()
    _idle(connection)
    return [(row[0], row[1], row[2]) for row in rows]


def _assess_urgent_teams(
    connection: Connection[Any], team_ids: Sequence[UUID], now: datetime, deadline: float
) -> tuple[int, set[tuple[UUID, UUID]]]:
    from football.product import team_admission

    due_teams = team_admission.due(connection, now, team_ids=team_ids)
    assessed = []
    for team_id, admitted_at in due_teams:
        if clock.monotonic() >= deadline:
            break
        assessed.append(team_admission.assess(connection, team_id, admitted_at, now))
    if assessed:
        team_admission.record(connection, assessed)
    team_set = set(team_ids)
    seeds = {
        (left, right)
        for left, right in team_admission.proposals(connection)
        if left in team_set or right in team_set
    }
    _idle(connection)
    return len(assessed), seeds


def _apply_targeted_merges(
    connection: Connection[Any], seeds: set[tuple[UUID, UUID]], max_merges: int
) -> int:
    if not seeds or max_merges <= 0:
        return 0
    from football.product import team_identity_reconciliation as team_identity

    plan = team_identity.targeted_plan(connection, seeds)
    _idle(connection)
    if not plan["eligible"]:
        return 0
    batch = team_identity.run_batch(connection, plan["evaluations"], max_merges)
    _idle(connection)
    return sum(
        1
        for item in batch["applied"]
        if item.get("apply", {}).get("status") == "APPLIED" and not item.get("reversed")
    )


def _permitted_providers(connection: Connection[Any], codes: set[str]) -> set[str]:
    allowed: set[str] = set()
    for code in sorted(codes):
        try:
            permission = provider_permission(connection, code, "CANONICAL")
        except ProviderSuspendedError:
            continue
        if permission.allows("CONFIRMED_ONLY"):
            allowed.add(code)
    return allowed


def _select_retained_score(
    rows: list[tuple[Any, ...]], allowed: set[str]
) -> tuple[str, int, int, str | None, UUID] | None:
    finals = [
        row
        for row in rows
        if row[0] in allowed
        and row[2] == "FINISHED"
        and row[3] is not None
        and row[4] is not None
        and row[5] in VALID_SCORE_BASES
    ]
    if finals:
        scores = {(row[3], row[4], row[5]) for row in finals}
        if len(scores) == 1:
            chosen = finals[0]
            return ("FINISHED", int(chosen[3]), int(chosen[4]), str(chosen[5]), chosen[6])
        return None
    live = [
        row
        for row in rows
        if row[0] in allowed
        and row[2] in LIVE_STATUSES
        and row[3] is not None
        and row[4] is not None
    ]
    if not live:
        return None
    live_scores = {(row[3], row[4]) for row in live}
    if len(live_scores) != 1:
        return None
    chosen = live[0]
    return (str(chosen[2]), int(chosen[3]), int(chosen[4]), None, chosen[6])


def _publish_retained_scores(connection: Connection[Any], fixture_ids: Sequence[UUID]) -> int:
    if not fixture_ids:
        return 0
    fixtures = connection.execute(
        """SELECT f.fixture_id,f.kickoff_at,f.status,f.home_score,f.away_score
           FROM football.product_fixtures f
           WHERE f.fixture_id=ANY(%s)
             AND f.identity_status='VERIFIED'
             AND f.status NOT IN ('FINISHED','AWARDED')
             AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                             WHERE q.fixture_id=f.fixture_id AND q.released_at IS NULL)""",
        (list(fixture_ids),),
    ).fetchall()
    if not fixtures:
        _idle(connection)
        return 0
    obs_rows = connection.execute(
        """SELECT DISTINCT ON (o.canonical_fixture_id,o.provider_code)
                  o.provider_code,o.kickoff_at,o.canonical_status,o.home_score,o.away_score,
                  o.result_score_basis,o.source_snapshot_id,o.canonical_fixture_id
           FROM football.product_provider_fixture_observations o
           JOIN football.source_snapshots s ON s.id=o.source_snapshot_id AND s.status='validated'
           WHERE o.canonical_fixture_id=ANY(%s)
             AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL
           ORDER BY o.canonical_fixture_id,o.provider_code,
                    o.observed_at DESC,o.observation_id DESC""",
        ([row[0] for row in fixtures],),
    ).fetchall()
    allowed = _permitted_providers(connection, {row[0] for row in obs_rows})
    _idle(connection)
    by_fixture: dict[UUID, list[tuple[Any, ...]]] = {}
    for obs in obs_rows:
        by_fixture.setdefault(obs[7], []).append(obs)
    published = 0
    for fixture_id, kickoff_at, _status, _home, _away in fixtures:
        matching = [
            obs
            for obs in by_fixture.get(fixture_id, [])
            if obs[1] is not None and abs(obs[1] - kickoff_at) <= OBSERVATION_KICKOFF_TOLERANCE
        ]
        chosen = _select_retained_score(matching, allowed)
        if chosen is None:
            continue
        new_status, home_score, away_score, basis, snapshot_id = chosen
        with connection.transaction(), fixture_attribution(connection, snapshot_id):
            updated = connection.execute(
                """UPDATE football.product_fixtures
                   SET status=%s,home_score=%s,away_score=%s,
                       result_score_basis=COALESCE(%s,result_score_basis),
                       updated_at=clock_timestamp()
                   WHERE fixture_id=%s AND identity_status='VERIFIED'
                     AND status NOT IN ('FINISHED','AWARDED')""",
                (new_status, home_score, away_score, basis, fixture_id),
            )
            if updated.rowcount:
                published += 1
    return published


def reconcile_urgent_identities(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    window: tuple[datetime, datetime] | None = None,
    competition_root: UUID | None = None,
    now: datetime | None = None,
    budget: timedelta = timedelta(seconds=15),
    max_fixtures: int = 64,
    max_merges: int = 8,
) -> dict[str, int]:
    """Bounded proactive and live identity reconciliation for urgent provisional fixtures.

    Assesses provisional teams behind live/overdue/imminent fixtures, executes eligible
    targeted R08 team merges, requalifies newly eligible fixtures in priority order, and
    publishes verified retained live/final scores under existing governance.
    """
    started = clock.monotonic()
    moment = now or datetime.now(UTC)
    deadline = started + max(budget.total_seconds(), 0.5)
    _idle(connection)
    targets = _urgent_provisional_targets(
        connection,
        fixture_ids=fixture_ids,
        window=window,
        competition_root=competition_root,
        now=moment,
        limit=max_fixtures,
    )
    if not targets:
        return {
            "examined": 0,
            "teams_assessed": 0,
            "team_merges": 0,
            "requalified": 0,
            "scores_published": 0,
            "duration_ms": round((clock.monotonic() - started) * 1000),
        }
    target_ids = tuple(row[0] for row in targets)
    team_ids = sorted({team for _, home, away in targets for team in (home, away)}, key=str)
    teams_assessed, seeds = _assess_urgent_teams(
        connection, team_ids, moment, started + max(budget.total_seconds() * 0.5, 0.25)
    )
    team_merges = (
        _apply_targeted_merges(connection, seeds, max_merges) if clock.monotonic() < deadline else 0
    )
    promoted = requalify_provisional_unlocked(
        connection, fixture_ids=target_ids, limit=len(target_ids)
    )
    scores_published = _publish_retained_scores(connection, promoted)
    return {
        "examined": len(targets),
        "teams_assessed": teams_assessed,
        "team_merges": team_merges,
        "requalified": len(promoted),
        "scores_published": scores_published,
        "duration_ms": round((clock.monotonic() - started) * 1000),
    }
