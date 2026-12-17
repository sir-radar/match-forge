"""Resolve operational duplicate fixtures using explicit provider-ID crosswalks."""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.pq import TransactionStatus

from football.product.derived_standings import refresh_pending_standings
from football.product.domain import sha256_json
from football.product.fixture_lineage import canonical_survivor_rank, consolidate_hidden_finals
from football.product.fixture_requalification import requalify_provisional_fixtures
from football.product.fixture_same_event import resolve_same_event_fixtures, sync_window
from football.product.identity_crosswalks import OPERATIONAL_TEAM_CROSSWALKS
from football.storage.locks import (
    FIXTURE_CROSSWALK_LOCK,
    IDENTITY_ADMISSION_LOCK,
    acquire_locks,
    bounded_critical_section,
    ensure_bounded_timeouts,
)

# 25 fixtures keep each locked same-event reassessment batch around 2-3s instead of
# holding IDENTITY_ADMISSION_LOCK across hundreds of _PAIR_EVIDENCE lookups.
KICKOFF_REASSESSMENT_BATCH = 25
# Bounded drain budget per sync after its pass so backlogs clear over successive syncs
# without starving concurrent workers.
SAME_EVENT_DRAIN_BUDGET_SECONDS = 90.0


class FixtureNeighborhoodLimitError(ValueError):
    """The complete neighborhood exceeds the scoped reconciliation limit."""


def reconcile_product_fixtures(
    connection: Connection[Any], *, fixture_ids: tuple[UUID, ...] | None = None
) -> int:
    """Keep source rows; select one display fixture for verified duplicate pairs.

    Pairs come from explicit provider team crosswalks and, through
    ``resolve_same_event_fixtures``, from a shared trusted team at the same kickoff.
    """
    if fixture_ids is not None and (not fixture_ids or len(fixture_ids) > 32):
        raise ValueError("scoped reconciliation requires 1 to 32 fixture IDs")
    crosswalks = [
        dict(
            source_provider=source[0],
            source_id=source[1],
            target_provider=target[0],
            target_id=target[1],
        )
        for source, target in OPERATIONAL_TEAM_CROSSWALKS.items()
    ]
    if not (connection.autocommit and connection.info.transaction_status == TransactionStatus.IDLE):
        ensure_bounded_timeouts(connection)
    with connection.cursor() as cursor:
        # Mapping and history-decision triggers use this lock. Acquire it before
        # the fixture crosswalk lock, including when no mapping is being changed.
        acquire_locks(cursor, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        # Requalification promotes only the requested fixtures, never their neighbours.
        requested = fixture_ids
        if fixture_ids is not None:
            fixture_ids = fixture_neighborhood(connection, fixture_ids)
        cursor.execute(
            """WITH links AS (
                SELECT DISTINCT source.team_id source_team, target.team_id target_team
                  FROM jsonb_to_recordset(%s::jsonb) AS x(
                      source_provider text, source_id text, target_provider text, target_id text)
                  JOIN football.providers sp ON sp.code = x.source_provider
                  JOIN football.providers tp ON tp.code = x.target_provider
                  JOIN football.product_effective_team_mappings source
                    ON source.provider_id = sp.id AND source.provider_team_id = x.source_id
                   AND source.valid_to IS NULL
                   AND source.mapping_confidence = 1
                   AND football.product_mapping_trusted('team', source.id, source.effective_team_id)
                  JOIN football.product_effective_team_mappings target
                    ON target.provider_id = tp.id AND target.provider_team_id = x.target_id
                   AND target.valid_to IS NULL
                   AND target.mapping_confidence = 1
                   AND football.product_mapping_trusted('team', target.id, target.effective_team_id)
            )
            SELECT DISTINCT source.fixture_id, target.fixture_id,
                   source.competition_id, source.kickoff_at,
                   source.status, source.updated_at, target.status, target.updated_at,
                   EXISTS (SELECT 1 FROM football.product_team_match_history history
                           WHERE history.fixture_id = target.fixture_id) AS target_has_history
              FROM football.product_fixtures source
              JOIN links home ON home.source_team = source.home_team_id
              JOIN links away ON away.source_team = source.away_team_id
              JOIN football.product_fixtures target
                ON target.home_team_id = home.target_team
               AND target.away_team_id = away.target_team
               AND target.competition_id = source.competition_id
               AND target.kickoff_at = source.kickoff_at
               AND target.fixture_id <> source.fixture_id
               AND (home.source_team <> home.target_team
                    OR away.source_team <> away.target_team
                    OR source.fixture_id::text < target.fixture_id::text)
              JOIN football.matches sm ON sm.id = source.fixture_id
              JOIN football.matches tm ON tm.id = target.fixture_id
               AND football.product_season_root(tm.season_id)
                   = football.product_season_root(sm.season_id)
             WHERE (%s::uuid[] IS NULL OR source.fixture_id=ANY(%s::uuid[])
                    OR target.fixture_id=ANY(%s::uuid[]))
               AND NOT EXISTS (
                SELECT 1 FROM football.product_team_match_history history
                 WHERE history.fixture_id = source.fixture_id)
               AND (source.home_score IS NULL OR target.home_score IS NULL
                    OR (source.home_score = target.home_score
                        AND source.away_score = target.away_score))
               AND (source.status IN ('SCHEDULED', 'LIVE')
                    OR target.status IN ('SCHEDULED', 'LIVE') OR source.status = target.status)
               AND NOT EXISTS (
                SELECT 1 FROM football.fixture_identity_resolutions resolution
                 WHERE resolution.active
                   AND resolution.resolution_version <> 'ProductFixtureCrosswalkV1'
                   AND resolution.member_fixture_id IN (source.fixture_id, target.fixture_id)
                   AND (resolution.member_fixture_id = source.fixture_id
                        OR resolution.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                        OR resolution.representative_fixture_id <> target.fixture_id))
             ORDER BY source.fixture_id, target.fixture_id""",
            (
                json.dumps(crosswalks),
                list(fixture_ids) if fixture_ids is not None else None,
                list(fixture_ids or ()),
                list(fixture_ids or ()),
            ),
        )
        pairs = cursor.fetchall()
        membership = Counter(member for pair in pairs for member in pair[:2])
        pairs = [pair for pair in pairs if membership[pair[0]] == membership[pair[1]] == 1]
        pairs = _without_new_forecast_absorption(cursor, pairs)
        # Deactivate only crosswalk rows this run no longer asserts. Deactivating every
        # row and reactivating the same ones flipped each resolution twice per run,
        # and every flip re-queued settlement, reports, history and product events.
        desired = [
            (str(pair[1]), str(member))
            for pair in pairs
            for member in ((pair[0],) if pair[8] else (pair[0], pair[1]))
        ]
        cursor.execute(
            """UPDATE football.fixture_identity_resolutions SET active = false
               WHERE active AND resolution_version = 'ProductFixtureCrosswalkV1'
                 AND (%s::uuid[] IS NULL OR member_fixture_id=ANY(%s::uuid[])
                      OR representative_fixture_id=ANY(%s::uuid[])
                      OR evidence_json->>'source_fixture_id'=ANY(%s::text[])
                      OR evidence_json->>'target_fixture_id'=ANY(%s::text[]))
                 AND (canonical_real_fixture_id::text, member_fixture_id::text) NOT IN (
                     SELECT x->>0, x->>1 FROM jsonb_array_elements(%s::jsonb) x)""",
            (
                list(fixture_ids) if fixture_ids is not None else None,
                list(fixture_ids or ()),
                list(fixture_ids or ()),
                [str(key) for key in fixture_ids or ()],
                [str(key) for key in fixture_ids or ()],
                json.dumps(desired),
            ),
        )
        for pair in pairs:
            source, target, competition, kickoff, *_, target_has_history = pair
            representative = _crosswalk_representative(pair)
            evidence = {
                "source_fixture_id": str(source),
                "target_fixture_id": str(target),
                "competition_id": str(competition),
                "kickoff_at": kickoff.isoformat(),
                "provider_team_crosswalks": crosswalks,
            }
            for member in (source,) if target_has_history else (source, target):
                cursor.execute(
                    """INSERT INTO football.fixture_identity_resolutions (
                        canonical_real_fixture_id, member_fixture_id, representative_fixture_id,
                        resolution_status, selected_competition_id, resolution_reason,
                        evidence_json, evidence_sha256, resolution_version, active, created_at)
                    VALUES (%s, %s, %s, 'DUPLICATE_RESOLVED', %s,
                        'Explicit provider team IDs, identical competition, season and kickoff',
                        %s::jsonb, %s, 'ProductFixtureCrosswalkV1', true, %s)
                    ON CONFLICT (canonical_real_fixture_id, member_fixture_id, resolution_version)
                    DO UPDATE SET representative_fixture_id = EXCLUDED.representative_fixture_id,
                                  active = true
                    WHERE (football.fixture_identity_resolutions.representative_fixture_id,
                           football.fixture_identity_resolutions.active)
                          IS DISTINCT FROM (EXCLUDED.representative_fixture_id, true)""",
                    (
                        target,
                        member,
                        representative,
                        competition,
                        json.dumps(evidence),
                        sha256_json(evidence),
                        datetime.now(UTC),
                    ),
                )
        # Fixtures split by a team only one provider names are paired by the team they
        # share. The unscoped pass looks at recent and upcoming kickoffs; the
        # fixture-same-event backfill covers history.
        if fixture_ids is not None:
            same_event = resolve_same_event_fixtures(connection, fixture_ids=fixture_ids)
        else:
            start, end = sync_window(datetime.now(UTC))
            same_event = resolve_same_event_fixtures(connection, start=start, end=end)
            # Kickoffs corrected outside the window (history repairs, reschedules) are
            # queued by a trigger in the changing transaction and reassessed here.
            claimed = cursor.execute(
                "SELECT football.claim_fixture_same_event(%s)", (KICKOFF_REASSESSMENT_BATCH,)
            ).fetchone()
            if claimed is not None and claimed[0]:
                same_event += resolve_same_event_fixtures(connection, fixture_ids=claimed[0])
        # A copy absorbed before its result arrived must not keep the only final.
        consolidated: int = sum(
            bool(item["applied"])
            for item in consolidate_hidden_finals(
                connection, fixture_ids=list(fixture_ids) if fixture_ids is not None else None
            )
        )
        same_event += consolidated
        if fixture_ids is not None:
            repaired = cursor.execute(
                "SELECT football.reconcile_unknown_season_fixtures(%s::uuid[])",
                (list(fixture_ids),),
            ).fetchone()
            assert repaired is not None
            requalified = requalify_provisional_fixtures(connection, fixture_ids=requested)
            return len(pairs) + same_event + int(repaired[0]) + requalified
        cursor.execute("SELECT football.reconcile_unknown_season_fixtures()")
        repaired_unknown_season_result = cursor.fetchone()
        assert repaired_unknown_season_result is not None
        repaired_unknown_season_fixtures = int(repaired_unknown_season_result[0])
        # Unscoped requalification runs lock-free in reconcile_urgent_identities instead of
        # scanning provisional backlog under IDENTITY_ADMISSION_LOCK during every sync.
        requalified = 0
    return len(pairs) + same_event + repaired_unknown_season_fixtures + requalified


def drain_same_event_queue(
    connection: Connection[Any],
    *,
    budget_seconds: float = SAME_EVENT_DRAIN_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[int, int]:
    """Reassess queued fixtures in bounded batches, each in its own short transaction.

    Stops when the queue is empty or the time budget is spent, so a backlog drains over
    a few syncs without one transaction holding the identity locks for long. A failed
    batch rolls back and returns its fixtures to the queue. Returns (claimed, written).
    Inside an open transaction each batch would only be a savepoint holding the locks
    to the end, so nothing is drained there; the reconciliation pass claims one batch.
    """
    if connection.info.transaction_status != TransactionStatus.IDLE:
        return 0, 0
    deadline = clock() + budget_seconds
    claimed_total = written = 0
    while clock() < deadline:
        with (
            bounded_critical_section(
                connection,
                (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK),
                operation="drain_same_event_queue",
            ),
            connection.cursor() as cursor,
        ):
            row = cursor.execute(
                "SELECT football.claim_fixture_same_event(%s)", (KICKOFF_REASSESSMENT_BATCH,)
            ).fetchone()
            claimed = tuple(row[0]) if row is not None and row[0] else ()
            if not claimed:
                break
            claimed_total += len(claimed)
            written += resolve_same_event_fixtures(connection, fixture_ids=claimed)
    return claimed_total, written


def settle_fixture_identity(connection: Connection[Any]) -> tuple[int, int, int]:
    """Post-ingestion identity work every sync runs: same-event queue, reschedules, then
    same-day copies (one pairing on one UTC day at different kickoffs), then copies of
    one match listed across midnight in the sync window.

    Reschedule twins used to resolve only after a successful result recovery, so a
    failing recovery left stale copies served beside their finals for days.
    Returns (claimed, same-event written, reschedules and same-match copies written).
    """
    from football.product.fixture_duplicate_reports import resolve_cross_kickoff
    from football.product.fixture_kickoff_authority import settle_doubtful_kickoffs
    from football.product.fixture_reschedule import resolve_reschedules
    from football.product.fixture_same_day import settle_same_day

    claimed, written = drain_same_event_queue(connection)
    if connection.info.transaction_status != TransactionStatus.IDLE:
        return claimed, written, 0
    rescheduled = resolve_reschedules(connection)
    # Before any same-day work reads bindings: one active native per provider and fixture.
    from football.product.operational_identity import settle_reissued_natives

    settle_reissued_natives(connection)
    same_day = settle_same_day(connection)
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()
    start, end = sync_window(datetime.now(UTC))
    consolidated = sum(
        report.get("status") == "CONSOLIDATED"
        for report in resolve_cross_kickoff(connection, start=start, end=end)
    )
    # Kickoffs the evidence now decides: unresolved survivors and served fixtures their
    # in-play or final reports place elsewhere (#910).
    corrected = settle_doubtful_kickoffs(connection, datetime.now(UTC))
    # Derived standings whose history changed (merges, repairs, requalification), in
    # their own transaction: recalculated inside reconciliation they held the
    # identity-admission fence for minutes of season reads (7 December 2026).
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()
    with connection.transaction():
        refresh_pending_standings(connection)
    return claimed, written, rescheduled + same_day + consolidated + corrected


def fixture_neighborhood(
    connection: Connection[Any], fixture_ids: tuple[UUID, ...]
) -> tuple[UUID, ...]:
    rows = connection.execute(
        """SELECT f.fixture_id FROM football.product_fixtures f WHERE
           (f.competition_id,f.kickoff_at) IN (SELECT competition_id,kickoff_at
              FROM football.product_fixtures WHERE fixture_id=ANY(%s::uuid[]))
           ORDER BY f.fixture_id LIMIT 101""",
        (list(fixture_ids),),
    ).fetchall()
    if len(rows) > 100:
        raise FixtureNeighborhoodLimitError(
            "fixture neighborhood requires separate bounded review (maximum 100)"
        )
    if not rows:
        raise ValueError("fixture neighborhood contains no fixtures")
    return tuple(row[0] for row in rows)


_PRIORITY = {
    "SCHEDULED": 0,
    "LIVE": 1,
    "HALF_TIME": 1,
    "INTERRUPTED": 1,
    "SUSPENDED": 1,
    "FINISHED": 2,
    "POSTPONED": 2,
    "CANCELLED": 2,
    "ABANDONED": 2,
    "AWARDED": 2,
}


def _crosswalk_representative(pair: tuple[Any, ...]) -> Any:
    """The target when it holds history, otherwise the most advanced, newest copy."""
    source, target, _, _, source_status, source_at, target_status, target_at, history = pair
    if history:
        return target
    candidates = (
        (source, source_status, source_at),
        (target, target_status, target_at),
    )
    return min(
        candidates,
        key=lambda item: (
            *_crosswalk_rank(item[1], item[0]),
            -_PRIORITY[item[1]],
            -item[2].timestamp(),
        ),
    )[0]


def _crosswalk_rank(
    status: str, fixture_id: Any
) -> tuple[bool, bool, bool, bool, bool, bool, int, bool, str]:
    return canonical_survivor_rank(
        final=_PRIORITY[status] >= 2,
        verified=True,
        fixture_id=fixture_id,
    )


def _without_new_forecast_absorption(
    cursor: Any, pairs: list[tuple[Any, ...]]
) -> list[tuple[Any, ...]]:
    """Drop pairs whose resolution would leave a copy's forecasts or final unserved.

    Both copies share competition, season and kickoff, so forecast lineage (#869)
    serves a resolved copy's forecasts under the representative. Evaluation and
    settlement read only VERIFIED fixtures, so a verified forecast-bearing copy is never
    newly resolved into an unverified one; such a pair stays unresolved and both copies
    stay served. A copy's final must also be the representative's. A copy that already
    carries an active crosswalk resolution keeps it.
    """
    members = {pair[0] for pair in pairs} | {pair[1] for pair in pairs}
    if not members:
        return pairs
    rows = cursor.execute(
        """SELECT f.id,
                  EXISTS (SELECT 1 FROM football.product_forecasts pf WHERE pf.fixture_id=f.id)
                  AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                                  WHERE r.member_fixture_id=f.id AND r.active
                                    AND r.resolution_version='ProductFixtureCrosswalkV1'),
                  COALESCE(p.identity_status='VERIFIED', false),
                  CASE WHEN p.status IN ('FINISHED','AWARDED') AND p.home_score IS NOT NULL
                       THEN ARRAY[p.home_score,p.away_score] END
           FROM unnest(%s::uuid[]) AS f(id)
           LEFT JOIN football.product_fixtures p ON p.fixture_id=f.id""",
        (list(members),),
    ).fetchall()
    holds = {row[0]: bool(row[1]) for row in rows}
    verified = {row[0]: bool(row[2]) for row in rows}
    finals = {row[0]: row[3] for row in rows}

    def safe(pair: tuple[Any, ...]) -> bool:
        representative = _crosswalk_representative(pair)
        member = pair[1] if representative == pair[0] else pair[0]
        if holds[member] and verified[member] and not verified[representative]:
            return False
        # Never hide a final the representative lacks or contradicts: the database
        # refuses it (RESULT_STRANDED / RESULT_CONFLICT) and the sync would fail.
        return finals[member] is None or finals[member] == finals[representative]

    return [pair for pair in pairs if safe(pair)]
