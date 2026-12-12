"""On-demand and system-wide fixture date correction for one local matchday.

Examines every served canonical fixture assigned to a selected local matchday,
identifies fixtures placed on the wrong date using stored evidence first (and
bounded, permission-checked provider lookups only when evidence is missing or
conflicting), and applies conclusively verified relocations canonically:

1. Reschedule twins (``fixture_reschedule``): stale ``SCHEDULED`` or ``POSTPONED``
   fixtures whose match was already played on another date consolidate into their
   verified final twin instead of staying on the wrong matchday.
2. Kickoff authority (``fixture_kickoff_authority``): evaluates official schedule
   corrections, governed corrections, Soccerway (primary authority), and corroborated
   provider observations. Where the destination matchday already holds the same
   canonical fixture, existing duplicate consolidation runs instead of creating a
   duplicate.
3. Verified result and status recovery: where verified provider observations at the
   fixture's verified kickoff already hold a final score or non-played status
   without conflict or quarantine, recovers it under ``fixture_attribution``.
4. Governance and containment: missing results alone never move a fixture; postponed
   fixtures without a confirmed replacement date are never guessed; genuinely
   unresolved cases are recorded idempotently for Resolution Center re-evaluation
   and separated into awaiting-evidence vs owner-intervention counts.
"""

from __future__ import annotations

import os
import time as clock
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
from psycopg import Connection
from psycopg.errors import CheckViolation
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.product import fixture_kickoff_authority as kickoff_authority
from football.product import fixture_reschedule, matchday_integrity
from football.product.domain import sha256_json
from football.product.fixture_attribution import fixture_attribution
from football.product.fixture_requalification import PRIORITY_TIER_SQL
from football.product.fixture_same_day import SERVED
from football.product.provider_admission import ProviderSuspendedError, provider_permission
from football.product.score_refresh import matchday_window, resolve_competition_root
from football.storage.locks import (
    FIXTURE_CROSSWALK_LOCK,
    IDENTITY_ADMISSION_LOCK,
    bounded_critical_section,
)

POLICY = "FixtureDateCorrectionV1"
ACTOR = "system:matchday-date-correction"
SETTLE_GRACE = matchday_integrity.SETTLE_GRACE
LIVE_STALE_GRACE = matchday_integrity.RESULT_OVERDUE_AFTER
OBSERVATION_TOLERANCE = matchday_integrity.OBSERVATION_TOLERANCE
PROVIDER_FRESHNESS = timedelta(minutes=30)
DEFAULT_PROVIDER_BUDGET_SECONDS = 30.0
VALID_SCORE_BASES = frozenset({"REGULATION_90", "EXTRA_TIME", "PENALTY_SHOOTOUT"})
NON_PLAYED_STATUSES = frozenset({"POSTPONED", "CANCELLED", "ABANDONED"})
OWNER_REASONS = frozenset(
    {
        "CONFLICTING_GOVERNED_KICKOFFS",
        "WITNESS_FINAL_SCORE_DISAGREES",
        "SCORE_CONFLICT",
        "PREVIOUSLY_REVERSED_DECISION",
        "BACKSTOP_REFUSED",
    }
)
MAX_DETAIL_ITEMS = 100
IMPOSSIBLE_SCHEDULE_VERSION = "FixtureDateCorrectionV1:ImpossibleSchedule"
IMPOSSIBLE_SCHEDULE_REASON = "IMPOSSIBLE_SCHEDULE_UNCORROBORATED_PLACEHOLDER"
SCHEDULE_CONFLICT_WINDOW = timedelta(hours=36)
TWIN_LOOKAHEAD_WINDOW = timedelta(days=30)

_MATCHDAY_FIXTURES = """
SELECT f.fixture_id,f.kickoff_at,f.status,f.home_score,f.away_score,f.result_score_basis,
       f.competition_id,f.home_team_id,f.away_team_id,f.round_name,f.identity_status,
       c.name AS competition_name,home.name AS home_name,away.name AS away_name,
       s.start_date AS season_start,s.end_date AS season_end,
       EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id=f.fixture_id AND q.released_at IS NULL) AS quarantined,
       EXISTS (SELECT 1 FROM football.official_result_in_force(f.fixture_id)) AS official_in_force,
       EXISTS (SELECT 1 FROM (
                   SELECT DISTINCT ON (k.fixture_id) k.status
                   FROM football.fixture_kickoff_corrections k
                   WHERE k.fixture_id=f.fixture_id AND k.reversed_at IS NULL
                   ORDER BY k.fixture_id,k.created_at DESC,k.correction_id DESC
               ) latest_k WHERE latest_k.status='UNRESOLVED') AS has_unresolved_kickoff,
       ARRAY(SELECT r.member_fixture_id FROM football.fixture_identity_resolutions r
             WHERE r.representative_fixture_id=f.fixture_id AND r.active
               AND r.resolution_status='DUPLICATE_RESOLVED'
               AND r.member_fixture_id<>f.fixture_id
             ORDER BY r.member_fixture_id) AS absorbed
FROM football.product_fixtures f
JOIN football.matches m ON m.id=f.fixture_id
JOIN football.seasons s ON s.id=m.season_id
JOIN football.product_competitions c ON c.competition_id=f.competition_id
JOIN football.product_teams home ON home.team_id=f.home_team_id
JOIN football.product_teams away ON away.team_id=f.away_team_id
WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s AND {served}
  AND (%(competition_root)s::uuid IS NULL
       OR football.product_competition_root(f.competition_id)=%(competition_root)s)
ORDER BY {priority},f.kickoff_at,f.fixture_id
""".format(served=SERVED.format(f="f"), priority=PRIORITY_TIER_SQL.format(f="f"))

_LATEST_OBS = """
SELECT DISTINCT ON (o.provider_code,o.provider_match_id)
       o.provider_code,o.provider_match_id,o.kickoff_at,o.canonical_status,
       o.home_score,o.away_score,o.result_score_basis,o.observed_at,o.source_snapshot_id
FROM football.match_provider_mappings mp
JOIN football.providers p ON p.id=mp.provider_id
JOIN football.product_provider_fixture_observations o
  ON o.provider_code=p.code AND o.provider_match_id=mp.provider_match_id
WHERE mp.match_id=ANY(%s::uuid[]) AND mp.valid_to IS NULL
ORDER BY o.provider_code,o.provider_match_id,o.observed_at DESC,o.observation_id DESC
"""


@dataclass
class _Summary:
    fixtures_examined: int = 0
    awaiting_results_examined: int = 0
    suspicious_detected: int = 0
    incorrectly_dated_identified: int = 0
    relocated: int = 0
    duplicates_consolidated: int = 0
    unconfirmed_resolved: int = 0
    missing_results_recovered: int = 0
    statuses_corrected: int = 0
    confirmed_correct: int = 0
    inconclusive_unverified: int = 0
    awaiting_evidence: int = 0
    owner_intervention_required: int = 0
    deferred_work: int = 0
    remediated_ids: set[UUID] = field(default_factory=set)
    awaiting_ids: set[UUID] = field(default_factory=set)
    awaiting_resolved_ids: set[UUID] = field(default_factory=set)
    relocations: list[dict[str, Any]] = field(default_factory=list)
    unresolved_cases: list[dict[str, Any]] = field(default_factory=list)
    affected_dates: set[str] = field(default_factory=set)
    provider_errors: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def mark_remediated(self, fixture_id: UUID, identity_status: str | None = None) -> None:
        self.remediated_ids.add(fixture_id)
        if fixture_id in self.awaiting_ids:
            self.awaiting_resolved_ids.add(fixture_id)
        if identity_status and identity_status != "VERIFIED":
            self.unconfirmed_resolved += 1


def _local_day(moment: datetime, zone: ZoneInfo) -> str:
    return moment.astimezone(zone).date().isoformat()


def _idle(connection: Connection[Any]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def _load_matchday_fixtures(
    connection: Connection[Any],
    start: datetime,
    end: datetime,
    competition_root: UUID | None = None,
) -> list[dict[str, Any]]:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            _MATCHDAY_FIXTURES,
            {"start": start, "end": end, "competition_root": competition_root},
        ).fetchall()
        if competition_root is None:
            return rows
        seen = {row["fixture_id"] for row in rows}
        # Bounded adjacent-day discovery for fixtures missing from this matchday
        # because their stored kickoff sits on an adjacent day while provider
        # evidence places them inside [start, end).
        adj_start = start - timedelta(days=2)
        adj_end = end + timedelta(days=2)
        adj_ids = [
            r["fixture_id"]
            for r in cursor.execute(
                f"""SELECT DISTINCT f.fixture_id
                    FROM football.product_fixtures f
                    JOIN football.match_provider_mappings mp
                      ON mp.match_id=f.fixture_id AND mp.valid_to IS NULL
                    JOIN football.providers p ON p.id=mp.provider_id
                    JOIN football.product_provider_fixture_observations o
                      ON o.provider_code=p.code AND o.provider_match_id=mp.provider_match_id
                    WHERE football.product_competition_root(f.competition_id)=%(competition_root)s
                      AND f.kickoff_at>=%(adj_start)s AND f.kickoff_at<%(adj_end)s
                      AND (f.kickoff_at<%(start)s OR f.kickoff_at>=%(end)s)
                      AND o.kickoff_at>=%(start)s AND o.kickoff_at<%(end)s
                      AND {SERVED.format(f="f")}""",
                {
                    "competition_root": competition_root,
                    "adj_start": adj_start,
                    "adj_end": adj_end,
                    "start": start,
                    "end": end,
                },
            ).fetchall()
            if r["fixture_id"] not in seen
        ]
        if not adj_ids:
            return rows
        extra = cursor.execute(
            _MATCHDAY_FIXTURES.replace(
                "WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s AND",
                "WHERE f.fixture_id=ANY(%(fixture_ids)s::uuid[]) AND",
            ),
            {"fixture_ids": adj_ids, "competition_root": competition_root},
        ).fetchall()
        return [*rows, *extra]


def _has_kickoff_conflict(ruling: dict[str, Any]) -> bool:
    return bool(ruling["differs"]) or ruling["authority"] in {
        "CONFLICTING_EVIDENCE",
        "CONFLICTING_GOVERNED_KICKOFFS",
    }


def _signals(row: dict[str, Any], ruling: dict[str, Any], now: datetime) -> list[str]:
    """Identify why a fixture may be placed on the wrong date or stuck awaiting results."""
    reasons: list[str] = []
    kickoff: datetime = row["kickoff_at"]
    status: str = row["status"]
    if _has_kickoff_conflict(ruling):
        reasons.append("PROVIDER_KICKOFF_DISAGREEMENT")
    if matchday_integrity.is_awaiting_result(status, kickoff, now):
        if status == "SCHEDULED" and kickoff <= now - SETTLE_GRACE:
            reasons.append("STALE_SCHEDULED")
        else:
            reasons.append("STUCK_AWAITING_RESULT")
    if status == "POSTPONED":
        reasons.append("POSTPONED")
    if row["identity_status"] != "VERIFIED":
        reasons.append("UNCONFIRMED_IDENTITY")
    if kickoff_authority.placeholder(kickoff):
        reasons.append("DATE_ONLY_PLACEHOLDER")
    utc_day = kickoff.astimezone(UTC).date()
    if (row["season_start"] and utc_day < row["season_start"]) or (
        row["season_end"] and utc_day > row["season_end"]
    ):
        reasons.append("OUTSIDE_SEASON_BOUNDS")
    if row["has_unresolved_kickoff"]:
        reasons.append("UNRESOLVED_KICKOFF_CORRECTION")
    return reasons


def _consolidate_reassigned_orphans(
    connection: Connection[Any],
    rows: Sequence[dict[str, Any]],
    zone: ZoneInfo,
    apply: bool,
    summary: _Summary,
) -> set[UUID]:
    """Consolidate served fixtures with 0 active mappings whose historical mapping moved."""
    if not rows:
        return set()
    by_id = {row["fixture_id"]: row for row in rows}
    entries = matchday_integrity.consolidate_reassigned_orphans(
        connection, fixture_ids=list(by_id), apply=apply, actor=ACTOR
    )
    consolidated_ids: set[UUID] = set()
    for entry in entries:
        member_id: UUID = entry["member_fixture_id"]
        row = by_id.get(member_id)
        if row is None or not entry["applied"]:
            continue
        old_day = _local_day(entry["old_kickoff_at"], zone)
        new_day = _local_day(entry["new_kickoff_at"], zone)
        consolidated_ids.add(member_id)
        summary.incorrectly_dated_identified += 1
        summary.duplicates_consolidated += 1
        summary.mark_remediated(member_id, row["identity_status"])
        summary.affected_dates.update({old_day, new_day})
        if len(summary.relocations) < MAX_DETAIL_ITEMS:
            summary.relocations.append(
                {
                    "fixture_id": str(member_id),
                    "representative_fixture_id": str(entry["representative_fixture_id"]),
                    "home": row["home_name"],
                    "away": row["away_name"],
                    "competition": row["competition_name"],
                    "old_kickoff_at": entry["old_kickoff_at"].isoformat(),
                    "new_kickoff_at": entry["new_kickoff_at"].isoformat(),
                    "old_matchday": old_day,
                    "new_matchday": new_day,
                    "authority": matchday_integrity.ORPHAN_RESOLUTION_VERSION,
                    "action": "CONSOLIDATED",
                }
            )
    return consolidated_ids


def _consolidate_reschedule_twins(
    connection: Connection[Any],
    rows: Sequence[dict[str, Any]],
    zone: ZoneInfo,
    apply: bool,
    summary: _Summary,
) -> set[UUID]:
    """Consolidate stale SCHEDULED/POSTPONED fixtures whose played twin exists elsewhere."""
    stale_rows = {
        row["fixture_id"]: row
        for row in rows
        if row["status"] in {"SCHEDULED", "POSTPONED"} and row["home_score"] is None
    }
    if not stale_rows:
        return set()
    _idle(connection)
    with connection.transaction():
        decisions = fixture_reschedule.assess(
            connection, fixture_ids=list(stale_rows), limit=len(stale_rows)
        )
    eligible = [d for d in decisions if d.representative is not None]
    if not eligible:
        return set()
    consolidated_ids: set[UUID] = set()
    if apply:
        _idle(connection)
        fixture_reschedule.resolve_reschedules(
            connection, fixture_ids=[d.member for d in eligible], limit=len(eligible)
        )
    for decision in eligible:
        row = stale_rows[decision.member]
        rep_kickoff = datetime.fromisoformat(decision.evidence["representative_kickoff_at"])
        old_day = _local_day(row["kickoff_at"], zone)
        new_day = _local_day(rep_kickoff, zone)
        consolidated_ids.add(decision.member)
        summary.incorrectly_dated_identified += 1
        summary.duplicates_consolidated += 1
        summary.mark_remediated(decision.member, row["identity_status"])
        summary.affected_dates.update({old_day, new_day})
        summary.relocations.append(
            {
                "fixture_id": str(decision.member),
                "representative_fixture_id": str(decision.representative),
                "home": row["home_name"],
                "away": row["away_name"],
                "competition": row["competition_name"],
                "old_kickoff_at": row["kickoff_at"].isoformat(),
                "new_kickoff_at": rep_kickoff.isoformat(),
                "old_matchday": old_day,
                "new_matchday": new_day,
                "authority": fixture_reschedule.RESOLUTION_VERSION,
                "action": "CONSOLIDATED",
            }
        )
    return consolidated_ids


def _needs_provider_refresh(
    assessments: Sequence[tuple[dict[str, Any], dict[str, Any], list[str]]],
) -> bool:
    """Only query external providers when suspicious fixtures lack conclusive DB evidence."""
    for _row, ruling, signals in assessments:
        if not signals:
            continue
        if ruling["status"] == kickoff_authority.ACCEPTED:
            continue
        if ruling["status"] == kickoff_authority.INCONCLUSIVE or any(
            s in {"STALE_SCHEDULED", "STUCK_AWAITING_RESULT", "DATE_ONLY_PLACEHOLDER"}
            for s in signals
        ):
            return True
    return False


def _soccerway_recently_fetched(connection: Connection[Any], day: date) -> bool:
    """Return True if a validated Soccerway snapshot for ``day`` is already fresh."""
    row = connection.execute(
        """SELECT 1 FROM football.product_provider_refresh_state
           WHERE provider_code = 'soccerway' AND match_date = %s
             AND last_succeeded_at >= statement_timestamp() - %s
           LIMIT 1""",
        (day, PROVIDER_FRESHNESS),
    ).fetchone()
    return row is not None


def _can_refresh_soccerway(
    connection: Connection[Any],
    data_root: Path | None,
    summary: _Summary,
) -> float:
    """Return remaining provider budget in seconds (<= 0 means do not refresh)."""
    if data_root is None or os.environ.get("MATCHFORGE_SOCCERWAY_ENABLED") != "true":
        return 0.0
    budget_s = float(
        os.environ.get(
            "MATCHFORGE_DATE_CORRECTION_PROVIDER_BUDGET_SECONDS",
            str(DEFAULT_PROVIDER_BUDGET_SECONDS),
        )
    )
    if budget_s <= 0:
        return 0.0
    _idle(connection)
    try:
        with connection.transaction():
            permission = provider_permission(connection, "soccerway", "FETCH", channel="MANUAL")
            if not permission.allows("STAGING_ONLY"):
                return 0.0
            return budget_s
    except ProviderSuspendedError:
        return 0.0
    except Exception as error:  # noqa: BLE001
        summary.provider_errors["soccerway"] = f"{type(error).__name__}: {error}"[:300]
        return 0.0


def _refresh_missing_evidence(
    connection: Connection[Any],
    day: date,
    data_root: Path | None,
    summary: _Summary,
) -> bool:
    """Bounded, freshness-checked Soccerway evidence read for ``day`` and adjacent dates."""
    budget_s = _can_refresh_soccerway(connection, data_root, summary)
    if budget_s <= 0:
        return False
    assert data_root is not None
    started = clock.monotonic()
    refreshed = False
    try:
        from football.product.cli import _soccerway_sync
        from football.product.soccerway_recovery import read_soccerway_listing_evidence

        sync, client = _soccerway_sync(connection, data_root)
        for target_day in (day, day - timedelta(days=1), day + timedelta(days=1)):
            if clock.monotonic() - started >= budget_s:
                summary.deferred_work += 1
                break
            _idle(connection)
            with connection.transaction():
                if _soccerway_recently_fetched(connection, target_day):
                    continue
            # Evidence only: date correction never admits a competition or fixture.
            result = read_soccerway_listing_evidence(sync, client, target_day)
            refreshed = True
            errors = result.get("errors")
            if isinstance(errors, dict):
                for key, message in errors.items():
                    summary.provider_errors[f"soccerway:{key}"] = str(message)[:300]
        return refreshed
    except Exception as error:  # noqa: BLE001
        if connection.info.transaction_status != TransactionStatus.IDLE:
            connection.rollback()
        summary.provider_errors["soccerway"] = f"{type(error).__name__}: {error}"[:300]
        return refreshed


_UNCORROBORATED_SCHEDULE_CONFLICTS = f"""
WITH targets AS MATERIALIZED (
    SELECT f.fixture_id, f.kickoff_at, f.status, f.competition_id,
           football.product_competition_root(f.competition_id) AS root,
           football.product_team_merge_at(f.home_team_id, statement_timestamp()) AS home,
           football.product_team_merge_at(f.away_team_id, statement_timestamp()) AS away
    FROM football.product_fixtures f
    WHERE f.fixture_id = ANY(%(fixture_ids)s::uuid[])
      AND f.status IN ('SCHEDULED', 'POSTPONED')
      AND f.home_score IS NULL
      AND {SERVED.format(f="f")}
      AND NOT EXISTS (
          SELECT 1 FROM football.match_provider_mappings mp
          JOIN football.providers p ON p.id = mp.provider_id
          WHERE mp.match_id = f.fixture_id AND mp.valid_to IS NULL AND p.code = 'soccerway'
      )
)
SELECT t.fixture_id,
       EXISTS (
           SELECT 1 FROM football.product_fixtures sw
           JOIN football.match_provider_mappings mp
             ON mp.match_id = sw.fixture_id AND mp.valid_to IS NULL
           JOIN football.providers p ON p.id = mp.provider_id AND p.code = 'soccerway'
           WHERE football.product_competition_root(sw.competition_id) = t.root
             AND sw.kickoff_at BETWEEN t.kickoff_at - %(window)s AND t.kickoff_at + %(window)s
             AND {SERVED.format(f="sw")}
       ) AS soccerway_covered,
       twin.fixture_id AS twin_id,
       twin.kickoff_at AS twin_kickoff_at,
       conflict.fixture_id AS conflict_id,
       conflict.kickoff_at AS conflict_kickoff_at,
       (
           EXISTS (SELECT 1 FROM football.product_forecasts pf WHERE pf.fixture_id = t.fixture_id)
           OR EXISTS (SELECT 1 FROM football.external_predictions ep
                      WHERE ep.fixture_id = t.fixture_id AND ep.match_status = 'MATCHED')
           OR EXISTS (SELECT 1 FROM football.external_prediction_bindings eb
                      WHERE eb.fixture_id = t.fixture_id AND eb.match_status = 'MATCHED')
       ) AS has_dependents
FROM targets t
LEFT JOIN LATERAL (
    SELECT o.fixture_id, o.kickoff_at
    FROM football.product_fixtures o
    JOIN football.match_provider_mappings mp ON mp.match_id = o.fixture_id AND mp.valid_to IS NULL
    JOIN football.providers p ON p.id = mp.provider_id AND p.code = 'soccerway'
    WHERE football.product_competition_root(o.competition_id) = t.root
      AND o.fixture_id <> t.fixture_id
      AND o.status IN ('SCHEDULED', 'FINISHED', 'AWARDED')
      AND o.kickoff_at BETWEEN t.kickoff_at - %(twin_window)s AND t.kickoff_at + %(twin_window)s
      AND football.product_team_merge_at(o.home_team_id, statement_timestamp()) = t.home
      AND football.product_team_merge_at(o.away_team_id, statement_timestamp()) = t.away
      AND {SERVED.format(f="o")}
    ORDER BY abs(extract(epoch FROM (o.kickoff_at - t.kickoff_at))), o.fixture_id
    LIMIT 1
) twin ON true
LEFT JOIN LATERAL (
    SELECT c.fixture_id, c.kickoff_at
    FROM football.product_fixtures c
    JOIN football.match_provider_mappings mp ON mp.match_id = c.fixture_id AND mp.valid_to IS NULL
    JOIN football.providers p ON p.id = mp.provider_id AND p.code = 'soccerway'
    WHERE football.product_competition_root(c.competition_id) = t.root
      AND c.fixture_id <> t.fixture_id
      AND c.kickoff_at BETWEEN t.kickoff_at - %(window)s AND t.kickoff_at + %(window)s
      AND (
          football.product_team_merge_at(c.home_team_id, statement_timestamp()) IN (t.home, t.away)
          OR football.product_team_merge_at(c.away_team_id, statement_timestamp())
             IN (t.home, t.away)
      )
      AND NOT (
          football.product_team_merge_at(c.home_team_id, statement_timestamp()) = t.home
          AND football.product_team_merge_at(c.away_team_id, statement_timestamp()) = t.away
      )
      AND {SERVED.format(f="c")}
    ORDER BY abs(extract(epoch FROM (c.kickoff_at - t.kickoff_at))), c.fixture_id
    LIMIT 1
) conflict ON true
"""


def _quarantine_impossible_schedule(
    connection: Connection[Any],
    row: dict[str, Any],
    conflict_id: UUID,
    conflict_kickoff: datetime,
) -> None:
    fixture_id: UUID = row["fixture_id"]
    evidence = {
        "policy_version": IMPOSSIBLE_SCHEDULE_VERSION,
        "reason": IMPOSSIBLE_SCHEDULE_REASON,
        "fixture_id": str(fixture_id),
        "kickoff_at": row["kickoff_at"].isoformat(),
        "conflicting_soccerway_fixture_id": str(conflict_id),
        "conflicting_kickoff_at": conflict_kickoff.isoformat(),
    }
    _idle(connection)
    with bounded_critical_section(
        connection,
        (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK),
        operation="fixture_date_correction_impossible_schedule",
    ):
        connection.execute(
            """UPDATE football.fixture_identity_resolutions
               SET active = false
               WHERE member_fixture_id = %s AND active AND resolution_status = 'UNIQUE'""",
            (fixture_id,),
        )
        connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id, member_fixture_id, representative_fixture_id,
                   resolution_status, selected_competition_id, resolution_reason, evidence_json,
                   evidence_sha256, resolution_version, active, created_at)
               SELECT %s, %s, %s, 'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED', %s, %s, %s, %s, %s, true,
                      clock_timestamp()
               WHERE NOT EXISTS (
                   SELECT 1 FROM football.fixture_identity_resolutions
                   WHERE member_fixture_id = %s AND active
               )""",
            (
                fixture_id,
                fixture_id,
                fixture_id,
                row["competition_id"],
                IMPOSSIBLE_SCHEDULE_REASON,
                Jsonb(evidence),
                sha256_json(evidence),
                IMPOSSIBLE_SCHEDULE_VERSION,
                fixture_id,
            ),
        )
        kickoff_authority.record_unresolved(
            connection,
            {
                "status": kickoff_authority.INCONCLUSIVE,
                "authority": IMPOSSIBLE_SCHEDULE_REASON,
                "survivor_kickoff_at": row["kickoff_at"].isoformat(),
                "recommended_kickoff_at": None,
                "differs": False,
                "rejected_kickoffs": [],
                "evidence": [],
            },
            fixture_id,
            str(uuid4()),
            POLICY,
            ACTOR,
        )


def _postpone_impossible_schedule(
    connection: Connection[Any],
    row: dict[str, Any],
) -> None:
    fixture_id: UUID = row["fixture_id"]
    _idle(connection)
    with connection.transaction():
        connection.execute(
            """UPDATE football.product_fixtures
               SET status = 'POSTPONED', updated_at = clock_timestamp()
               WHERE fixture_id = %s AND status = 'SCHEDULED'""",
            (fixture_id,),
        )
        kickoff_authority.record_unresolved(
            connection,
            {
                "status": kickoff_authority.INCONCLUSIVE,
                "authority": IMPOSSIBLE_SCHEDULE_REASON,
                "survivor_kickoff_at": row["kickoff_at"].isoformat(),
                "recommended_kickoff_at": None,
                "differs": False,
                "rejected_kickoffs": [],
                "evidence": [],
            },
            fixture_id,
            str(uuid4()),
            POLICY,
            ACTOR,
        )


def _consolidate_impossible_twin(
    connection: Connection[Any],
    row: dict[str, Any],
    twin_id: UUID,
    twin_kickoff: datetime,
    zone: ZoneInfo,
    apply: bool,
    summary: _Summary,
) -> bool:
    fid: UUID = row["fixture_id"]
    old_day = _local_day(row["kickoff_at"], zone)
    new_day = _local_day(twin_kickoff, zone)
    if apply:
        consolidated, _ = kickoff_authority._consolidate_with_destination_twin(
            connection, fid, [twin_id], ACTOR
        )
        if not consolidated:
            return False
    else:
        from football.product import fixture_duplicate_reports as reports
        from football.product.fixture_matchday_duplicates import ACCEPTED_WARNINGS

        record = reports._automatic(connection, [fid, twin_id], False, ACCEPTED_WARNINGS, ACTOR)
        if record.get("refusal") is not None:
            return False
    summary.incorrectly_dated_identified += 1
    summary.duplicates_consolidated += 1
    summary.mark_remediated(fid, row["identity_status"])
    summary.affected_dates.update({old_day, new_day})
    if len(summary.relocations) < MAX_DETAIL_ITEMS:
        summary.relocations.append(
            {
                "fixture_id": str(fid),
                "representative_fixture_id": str(twin_id),
                "home": row["home_name"],
                "away": row["away_name"],
                "competition": row["competition_name"],
                "old_kickoff_at": row["kickoff_at"].isoformat(),
                "new_kickoff_at": twin_kickoff.isoformat(),
                "old_matchday": old_day,
                "new_matchday": new_day,
                "authority": IMPOSSIBLE_SCHEDULE_REASON,
                "action": "CONSOLIDATED",
            }
        )
    return True


def _remediate_one_schedule_conflict(
    connection: Connection[Any],
    row: dict[str, Any],
    item: dict[str, Any],
    zone: ZoneInfo,
    apply: bool,
    summary: _Summary,
) -> bool:
    if item["twin_id"] is not None:
        return _consolidate_impossible_twin(
            connection, row, item["twin_id"], item["twin_kickoff_at"], zone, apply, summary
        )
    if row["status"] != "SCHEDULED" or not item["soccerway_covered"] or item["conflict_id"] is None:
        return False
    fid: UUID = item["fixture_id"]
    old_day = _local_day(row["kickoff_at"], zone)
    summary.incorrectly_dated_identified += 1
    summary.statuses_corrected += 1
    summary.mark_remediated(fid, row["identity_status"])
    action = "POSTPONED" if item["has_dependents"] else "QUARANTINED"
    if apply:
        if item["has_dependents"]:
            _postpone_impossible_schedule(connection, row)
        else:
            _quarantine_impossible_schedule(
                connection, row, item["conflict_id"], item["conflict_kickoff_at"]
            )
    if len(summary.relocations) < MAX_DETAIL_ITEMS:
        summary.relocations.append(
            {
                "fixture_id": str(fid),
                "home": row["home_name"],
                "away": row["away_name"],
                "competition": row["competition_name"],
                "old_kickoff_at": row["kickoff_at"].isoformat(),
                "new_kickoff_at": row["kickoff_at"].isoformat(),
                "old_matchday": old_day,
                "new_matchday": old_day,
                "authority": IMPOSSIBLE_SCHEDULE_REASON,
                "action": action,
            }
        )
    if item["has_dependents"]:
        summary.awaiting_evidence += 1
        if len(summary.unresolved_cases) < MAX_DETAIL_ITEMS:
            summary.unresolved_cases.append(
                {
                    "fixture_id": str(fid),
                    "home": row["home_name"],
                    "away": row["away_name"],
                    "competition": row["competition_name"],
                    "kickoff_at": row["kickoff_at"].isoformat(),
                    "disposition": "AWAITING_EVIDENCE",
                    "reason": IMPOSSIBLE_SCHEDULE_REASON,
                }
            )
    return True


def _remediate_uncorroborated_schedule_conflicts(
    connection: Connection[Any],
    rows: Sequence[dict[str, Any]],
    zone: ZoneInfo,
    apply: bool,
    summary: _Summary,
) -> set[UUID]:
    """Identify uncorroborated fixtures whose teams play Soccerway-verified matches nearby."""
    candidates = {
        row["fixture_id"]: row
        for row in rows
        if row["status"] in {"SCHEDULED", "POSTPONED"}
        and row["home_score"] is None
        and not row["quarantined"]
        and not row["official_in_force"]
    }
    if not candidates:
        return set()
    _idle(connection)
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        found = cursor.execute(
            _UNCORROBORATED_SCHEDULE_CONFLICTS,
            {
                "fixture_ids": list(candidates),
                "window": SCHEDULE_CONFLICT_WINDOW,
                "twin_window": TWIN_LOOKAHEAD_WINDOW,
            },
        ).fetchall()
    handled: set[UUID] = set()
    for item in found:
        fid: UUID = item["fixture_id"]
        if _remediate_one_schedule_conflict(
            connection, candidates[fid], item, zone, apply, summary
        ):
            handled.add(fid)
    return handled


def _assess_rows(
    connection: Connection[Any],
    rows: Sequence[dict[str, Any]],
    now: datetime,
) -> list[tuple[dict[str, Any], dict[str, Any], list[str]]]:
    """Evaluate kickoff authority in batch and sort by Awaiting Results priority."""
    if not rows:
        return []
    all_ids = [fid for row in rows for fid in (row["fixture_id"], *(row.get("absorbed") or ()))]
    _idle(connection)
    with connection.transaction():
        member_rows = {m.fixture_id: m for m in kickoff_authority.members(connection, all_ids)}
        groups = [
            (
                [
                    member_rows[fid]
                    for fid in (row["fixture_id"], *(row.get("absorbed") or ()))
                    if fid in member_rows
                ],
                member_rows[row["fixture_id"]],
            )
            for row in rows
        ]
        rulings = kickoff_authority.decide_batch(connection, groups)

    evaluated: list[tuple[dict[str, Any], dict[str, Any], list[str]]] = []
    for row, ruling in zip(rows, rulings, strict=True):
        evaluated.append((row, ruling, _signals(row, ruling, now)))

    def _sort_key(
        item: tuple[dict[str, Any], dict[str, Any], list[str]],
    ) -> tuple[int, int, datetime, UUID]:
        row, ruling, signals = item
        tier = matchday_integrity.classify_priority(
            row["status"],
            row["kickoff_at"],
            row["identity_status"],
            now,
            home_score=row["home_score"],
            away_score=row["away_score"],
            has_conflict=_has_kickoff_conflict(ruling) or bool(row["has_unresolved_kickoff"]),
            has_suspicious=bool(signals),
        )
        actionable_rank = 0 if ruling["status"] == kickoff_authority.ACCEPTED else 1
        return (tier, actionable_rank, row["kickoff_at"], row["fixture_id"])

    evaluated.sort(key=_sort_key)
    return evaluated


def _disposition_for(reason: str) -> str:
    code = reason.split(":")[0]
    return "OWNER_DECISION" if code in OWNER_REASONS else "AWAITING_EVIDENCE"


def _record_unresolved_case(
    connection: Connection[Any],
    row: dict[str, Any],
    ruling: dict[str, Any],
    reason: str,
    apply: bool,
    summary: _Summary,
    *,
    persist_ledger: bool,
) -> None:
    disposition = _disposition_for(reason)
    if disposition == "OWNER_DECISION":
        summary.owner_intervention_required += 1
    else:
        summary.awaiting_evidence += 1
    if persist_ledger and apply:
        _idle(connection)
        with connection.transaction():
            kickoff_authority.record_unresolved(
                connection,
                {**ruling, "authority": reason},
                row["fixture_id"],
                str(uuid4()),
                POLICY,
                ACTOR,
            )
    if len(summary.unresolved_cases) < MAX_DETAIL_ITEMS:
        summary.unresolved_cases.append(
            {
                "fixture_id": str(row["fixture_id"]),
                "home": row["home_name"],
                "away": row["away_name"],
                "competition": row["competition_name"],
                "kickoff_at": row["kickoff_at"].isoformat(),
                "disposition": disposition,
                "reason": reason,
            }
        )


def _choose_recovered_final(matching: Sequence[tuple[Any, ...]]) -> tuple[Any, ...] | None:
    finals = [
        item
        for item in matching
        if item[3] == "FINISHED"
        and item[4] is not None
        and item[5] is not None
        and item[6] in VALID_SCORE_BASES
    ]
    if not finals or len({(item[4], item[5]) for item in finals}) != 1:
        return None
    return next(
        (item for item in finals if item[0] == kickoff_authority.PRIMARY_AUTHORITY),
        finals[0],
    )


def _choose_recovered_non_played(matching: Sequence[tuple[Any, ...]]) -> tuple[Any, ...] | None:
    if any(item[3] in kickoff_authority.PLAYED for item in matching):
        return None
    not_played = [item for item in matching if item[3] in NON_PLAYED_STATUSES]
    if len({item[3] for item in not_played}) != 1:
        return None
    has_primary = any(item[0] == kickoff_authority.PRIMARY_AUTHORITY for item in not_played)
    if not has_primary and len({item[0] for item in not_played}) < 2:
        return None
    return next(
        (item for item in not_played if item[0] == kickoff_authority.PRIMARY_AUTHORITY),
        not_played[0],
    )


def _recover_verified_result_or_status(
    connection: Connection[Any],
    row: dict[str, Any],
    verified_kickoff: datetime,
    now: datetime,
    apply: bool,
    summary: _Summary,
) -> None:
    """Recover verified final score or non-played status from stored observations at kickoff."""
    if row["quarantined"] or row["official_in_force"]:
        return
    if row["status"] in {"FINISHED", "AWARDED"} and row["home_score"] is not None:
        return
    ids = [row["fixture_id"], *(row.get("absorbed") or ())]
    with connection.transaction():
        obs = connection.execute(_LATEST_OBS, (ids,)).fetchall()
        denied = kickoff_authority._denied_canonical_providers(
            connection, [str(item[0]) for item in obs]
        )
    matching = [
        item
        for item in obs
        if str(item[0]) not in denied
        and item[2] is not None
        and abs(item[2] - verified_kickoff) <= OBSERVATION_TOLERANCE
    ]
    if not matching:
        return
    if chosen := _choose_recovered_final(matching):
        if apply:
            _write_recovered_final(connection, row, chosen)
        summary.missing_results_recovered += 1
        summary.mark_remediated(row["fixture_id"], row["identity_status"])
        if row["status"] != "FINISHED":
            summary.statuses_corrected += 1
        return
    if row["status"] != "SCHEDULED" or verified_kickoff > now - SETTLE_GRACE:
        return
    if chosen := _choose_recovered_non_played(matching):
        if apply:
            _write_recovered_status(connection, row["fixture_id"], str(chosen[3]), chosen[8])
        summary.statuses_corrected += 1
        summary.mark_remediated(row["fixture_id"], row["identity_status"])


def _write_recovered_final(
    connection: Connection[Any], row: dict[str, Any], chosen: tuple[Any, ...]
) -> None:
    _idle(connection)
    with connection.transaction(), fixture_attribution(connection, chosen[8]):
        connection.execute(
            """UPDATE football.product_fixtures
               SET status='FINISHED',home_score=%s,away_score=%s,
                   result_score_basis=%s,updated_at=clock_timestamp()
               WHERE fixture_id=%s AND status NOT IN ('FINISHED','AWARDED')""",
            (chosen[4], chosen[5], chosen[6], row["fixture_id"]),
        )


def _write_recovered_status(
    connection: Connection[Any], fixture_id: UUID, new_status: str, snapshot_id: UUID
) -> None:
    _idle(connection)
    with connection.transaction(), fixture_attribution(connection, snapshot_id):
        connection.execute(
            """UPDATE football.product_fixtures
               SET status=%s,updated_at=clock_timestamp()
               WHERE fixture_id=%s AND status='SCHEDULED'""",
            (new_status, fixture_id),
        )


def _apply_relocation(
    connection: Connection[Any],
    row: dict[str, Any],
    ruling: dict[str, Any],
    zone: ZoneInfo,
    now: datetime,
    apply: bool,
    summary: _Summary,
    *,
    competition_root: UUID | None = None,
) -> None:
    fixture_id: UUID = row["fixture_id"]
    ids = [fixture_id, *(row.get("absorbed") or ())]
    recommended = ruling["recommended_kickoff_at"]
    assert recommended is not None
    target = datetime.fromisoformat(recommended)
    with connection.transaction():
        if kickoff_authority._score_disagrees(connection, ids, recommended):
            _record_unresolved_case(
                connection,
                row,
                ruling,
                "WITNESS_FINAL_SCORE_DISAGREES",
                apply,
                summary,
                persist_ledger=True,
            )
            return
        twins = kickoff_authority.destination_twins(connection, fixture_id, target)
    if twins and _try_consolidate_destination(
        connection, row, ruling, twins, target, zone, apply, summary
    ):
        return
    old_day = _local_day(row["kickoff_at"], zone)
    new_day = _local_day(target, zone)
    if apply:
        try:
            _idle(connection)
            with bounded_critical_section(
                connection,
                (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK),
                operation="fixture_date_correction_relocate",
            ):
                connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents IMMEDIATE")
                kickoff_authority.apply(
                    connection,
                    {**ruling, "differs": True},
                    fixture_id,
                    str(uuid4()),
                    POLICY,
                    ACTOR,
                )
                connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
        except (CheckViolation, ValueError) as error:
            if connection.info.transaction_status != TransactionStatus.IDLE:
                connection.rollback()
            reason = (
                "BACKSTOP_REFUSED"
                if isinstance(error, CheckViolation)
                else "KICKOFF_CHANGED_CONCURRENTLY"
            )
            summary.errors.append(f"{fixture_id}: {str(error).splitlines()[0][:200]}")
            _record_unresolved_case(
                connection, row, ruling, reason, apply, summary, persist_ledger=True
            )
            return
    summary.relocated += 1
    summary.mark_remediated(fixture_id, row["identity_status"])
    summary.affected_dates.update({old_day, new_day})
    if len(summary.relocations) < MAX_DETAIL_ITEMS:
        summary.relocations.append(
            {
                "fixture_id": str(fixture_id),
                "home": row["home_name"],
                "away": row["away_name"],
                "competition": row["competition_name"],
                "old_kickoff_at": row["kickoff_at"].isoformat(),
                "new_kickoff_at": target.isoformat(),
                "old_matchday": old_day,
                "new_matchday": new_day,
                "authority": ruling["authority"],
                "action": "RELOCATED",
            }
        )
    _recover_verified_result_or_status(connection, row, target, now, apply, summary)
    if apply:
        _consolidate_relocated_duplicates(
            connection, fixture_id, summary, competition_root=competition_root
        )


def _consolidate_relocated_duplicates(
    connection: Connection[Any],
    fixture_id: UUID,
    summary: _Summary,
    *,
    competition_root: UUID | None = None,
) -> None:
    """Re-evaluate duplicate candidates around the relocated fixture's new kickoff."""
    for item in matchday_integrity.consolidate_awaiting_same_day_twins(
        connection, [fixture_id], competition_root=competition_root, apply=True, actor=ACTOR
    ):
        survivor = UUID(str(item["survivor_id"])) if item.get("survivor_id") else None
        for member_id in item.get("fixture_ids", []):
            if member_id != survivor:
                summary.duplicates_consolidated += 1
                summary.mark_remediated(member_id)


def _try_consolidate_destination(
    connection: Connection[Any],
    row: dict[str, Any],
    ruling: dict[str, Any],
    twins: Sequence[UUID],
    target: datetime,
    zone: ZoneInfo,
    apply: bool,
    summary: _Summary,
) -> bool:
    """Attempt duplicate consolidation when destination matchday already holds this match.

    Returns True when handled (consolidated or escalated), False when proven distinct so
    relocation may proceed.
    """
    if not apply:
        summary.duplicates_consolidated += 1
        summary.mark_remediated(row["fixture_id"], row["identity_status"])
        old_day, new_day = _local_day(row["kickoff_at"], zone), _local_day(target, zone)
        summary.affected_dates.update({old_day, new_day})
        return True
    _idle(connection)
    consolidated, refusal = kickoff_authority._consolidate_with_destination_twin(
        connection, row["fixture_id"], twins, ACTOR
    )
    if consolidated:
        old_day, new_day = _local_day(row["kickoff_at"], zone), _local_day(target, zone)
        summary.duplicates_consolidated += 1
        summary.mark_remediated(row["fixture_id"], row["identity_status"])
        summary.affected_dates.update({old_day, new_day})
        if len(summary.relocations) < MAX_DETAIL_ITEMS:
            summary.relocations.append(
                {
                    "fixture_id": str(row["fixture_id"]),
                    "home": row["home_name"],
                    "away": row["away_name"],
                    "competition": row["competition_name"],
                    "old_kickoff_at": row["kickoff_at"].isoformat(),
                    "new_kickoff_at": target.isoformat(),
                    "old_matchday": old_day,
                    "new_matchday": new_day,
                    "authority": ruling["authority"],
                    "action": "CONSOLIDATED",
                }
            )
        return True
    if refusal == "DISTINCT_MATCH":
        return False
    _record_unresolved_case(
        connection,
        row,
        ruling,
        f"DESTINATION_TWIN:{refusal}",
        apply,
        summary,
        persist_ledger=True,
    )
    return True


def _process_assessed_fixture(
    connection: Connection[Any],
    row: dict[str, Any],
    ruling: dict[str, Any],
    signals: list[str],
    zone: ZoneInfo,
    now: datetime,
    apply: bool,
    summary: _Summary,
    *,
    competition_root: UUID | None = None,
) -> None:
    if ruling["status"] == kickoff_authority.ACCEPTED:
        summary.incorrectly_dated_identified += 1
        _apply_relocation(
            connection,
            row,
            ruling,
            zone,
            now,
            apply,
            summary,
            competition_root=competition_root,
        )
        return
    if ruling["status"] == kickoff_authority.CONFIRMED:
        if apply and row["has_unresolved_kickoff"]:
            _idle(connection)
            with connection.transaction():
                kickoff_authority.apply(
                    connection,
                    {**ruling, "differs": True},
                    row["fixture_id"],
                    str(uuid4()),
                    POLICY,
                    ACTOR,
                )
        summary.confirmed_correct += 1
        _recover_verified_result_or_status(connection, row, row["kickoff_at"], now, apply, summary)
        return
    # INCONCLUSIVE: never count as confirmed_correct; distinguish unverified vs actionable.
    if not signals:
        summary.inconclusive_unverified += 1
        _recover_verified_result_or_status(connection, row, row["kickoff_at"], now, apply, summary)
        return
    if _has_kickoff_conflict(ruling):
        summary.incorrectly_dated_identified += 1
        _record_unresolved_case(
            connection,
            row,
            ruling,
            str(ruling["authority"]),
            apply,
            summary,
            persist_ledger=True,
        )
        return
    # Missing results or postponed status alone never move a fixture or create a conflict.
    before_remediated = len(summary.remediated_ids)
    _recover_verified_result_or_status(connection, row, row["kickoff_at"], now, apply, summary)
    if len(summary.remediated_ids) > before_remediated:
        return
    reason = (
        "POSTPONED_NO_REPLACEMENT_DATE"
        if "POSTPONED" in signals
        else "MISSING_RESULT_NO_ALTERNATE_DATE"
        if any(s in {"STALE_SCHEDULED", "STUCK_AWAITING_RESULT"} for s in signals)
        else signals[0]
    )
    _record_unresolved_case(connection, row, ruling, reason, apply, summary, persist_ledger=False)


def _run_assessed(
    connection: Connection[Any],
    assessed: Sequence[tuple[dict[str, Any], dict[str, Any], list[str]]],
    zone: ZoneInfo,
    now: datetime,
    apply: bool,
    summary: _Summary,
    *,
    competition_root: UUID | None = None,
) -> None:
    for row, ruling, signals in assessed:
        try:
            _process_assessed_fixture(
                connection,
                row,
                ruling,
                signals,
                zone,
                now,
                apply,
                summary,
                competition_root=competition_root,
            )
        except (ValueError, psycopg.errors.OperationalError) as error:
            if connection.info.transaction_status != TransactionStatus.IDLE:
                connection.rollback()
            summary.errors.append(f"{row['fixture_id']}: {str(error).splitlines()[0][:200]}")
            summary.awaiting_evidence += 1


def correct_matchday_dates(
    connection: Connection[Any],
    day: date,
    timezone: str = "UTC",
    *,
    competition_id: UUID | None = None,
    apply: bool = True,
    query_providers: bool = True,
    data_root: Path | None = None,
    progress: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Identify and relocate conclusively wrong-dated fixtures on ``day`` in ``timezone``."""
    started = clock.monotonic()
    zone = ZoneInfo(timezone)
    start, end = matchday_window(day, timezone)
    competition_root = resolve_competition_root(connection, competition_id)
    report = progress or (lambda _stage, _detail: None)
    summary = _Summary(affected_dates={day.isoformat()})

    rows = _load_matchday_fixtures(connection, start, end, competition_root)
    now = datetime.now(UTC)
    summary.fixtures_examined = len(rows)
    summary.awaiting_ids = {
        row["fixture_id"]
        for row in rows
        if matchday_integrity.is_awaiting_result(row["status"], row["kickoff_at"], now)
    }
    summary.awaiting_results_examined = len(summary.awaiting_ids)
    report(
        "loaded",
        {
            "fixtures_examined": len(rows),
            "awaiting_results_examined": summary.awaiting_results_examined,
        },
    )

    orphans = _consolidate_reassigned_orphans(connection, rows, zone, apply, summary)
    remaining = [row for row in rows if row["fixture_id"] not in orphans]
    same_day_twins: set[UUID] = set()
    awaiting_remaining = [
        row["fixture_id"] for row in remaining if row["fixture_id"] in summary.awaiting_ids
    ]
    for item in matchday_integrity.consolidate_awaiting_same_day_twins(
        connection,
        awaiting_remaining,
        competition_root=competition_root,
        apply=apply,
        actor=ACTOR,
    ):
        survivor = UUID(str(item["survivor_id"])) if item.get("survivor_id") else None
        for fid in item["fixture_ids"]:
            if fid != survivor and fid in summary.awaiting_ids:
                same_day_twins.add(fid)
                summary.duplicates_consolidated += 1
                summary.mark_remediated(fid)
    remaining = [row for row in remaining if row["fixture_id"] not in same_day_twins]
    consolidated = _consolidate_reschedule_twins(connection, remaining, zone, apply, summary)
    remaining = [row for row in remaining if row["fixture_id"] not in consolidated]
    impossible = _remediate_uncorroborated_schedule_conflicts(
        connection, remaining, zone, apply, summary
    )
    remaining = [row for row in remaining if row["fixture_id"] not in impossible]
    report(
        "reschedule_twins",
        {
            "orphans_consolidated": len(orphans),
            "same_day_twins_consolidated": len(same_day_twins),
            "reschedule_consolidated": len(consolidated),
            "impossible_schedule_remediated": len(impossible),
        },
    )

    # DB-first: evaluate in batch and apply all immediately verified corrections BEFORE any
    # external provider call so verified fixes commit fast and never wait on slow fetches.
    assessed = _assess_rows(connection, remaining, now)
    summary.suspicious_detected = (
        sum(1 for _r, _u, sigs in assessed if sigs)
        + len(orphans)
        + len(consolidated)
        + len(impossible)
    )
    immediate = [
        item
        for item in assessed
        if item[1]["status"] in {kickoff_authority.ACCEPTED, kickoff_authority.CONFIRMED}
    ]
    deferred_candidates = [
        item
        for item in assessed
        if item[1]["status"] not in {kickoff_authority.ACCEPTED, kickoff_authority.CONFIRMED}
    ]
    _run_assessed(
        connection, immediate, zone, now, apply, summary, competition_root=competition_root
    )

    if (
        query_providers
        and _needs_provider_refresh(deferred_candidates)
        and _refresh_missing_evidence(connection, day, data_root, summary)
    ):
        deferred_ids = {row["fixture_id"] for row, _r, _s in deferred_candidates}
        refreshed_rows = [
            r
            for r in _load_matchday_fixtures(connection, start, end, competition_root)
            if r["fixture_id"] in deferred_ids
        ]
        new_orphans = _consolidate_reassigned_orphans(
            connection, refreshed_rows, zone, apply, summary
        )
        refreshed_rows = [r for r in refreshed_rows if r["fixture_id"] not in new_orphans]
        new_resched = _consolidate_reschedule_twins(
            connection, refreshed_rows, zone, apply, summary
        )
        refreshed_rows = [r for r in refreshed_rows if r["fixture_id"] not in new_resched]
        deferred_candidates = _assess_rows(connection, refreshed_rows, datetime.now(UTC))
        report("provider_refresh", {"provider_errors": len(summary.provider_errors)})

    _run_assessed(
        connection,
        deferred_candidates,
        zone,
        datetime.now(UTC),
        apply,
        summary,
        competition_root=competition_root,
    )

    _idle(connection)
    remaining_actionable = summary.awaiting_evidence + summary.owner_intervention_required
    return {
        "status": "COMPLETED",
        "policy_version": POLICY,
        "applied": apply,
        "date": day.isoformat(),
        "timezone": timezone,
        "window": [start.isoformat(), end.isoformat()],
        "fixtures_examined": summary.fixtures_examined,
        "awaiting_results_examined": summary.awaiting_results_examined,
        "awaiting_results_resolved": len(summary.awaiting_resolved_ids),
        "suspicious_detected": summary.suspicious_detected,
        "incorrectly_dated_identified": summary.incorrectly_dated_identified,
        "relocated": summary.relocated,
        "duplicates_consolidated": summary.duplicates_consolidated,
        "unconfirmed_resolved": summary.unconfirmed_resolved,
        "missing_results_recovered": summary.missing_results_recovered,
        "statuses_corrected": summary.statuses_corrected,
        "confirmed_correct": summary.confirmed_correct,
        "inconclusive_unverified": summary.inconclusive_unverified,
        "awaiting_evidence": summary.awaiting_evidence,
        "owner_intervention_required": summary.owner_intervention_required,
        "remaining_actionable": remaining_actionable,
        "deferred_work": summary.deferred_work,
        "unique_fixtures_remediated": len(summary.remediated_ids),
        "duration_ms": round((clock.monotonic() - started) * 1000),
        "relocations": summary.relocations,
        "unresolved_cases": summary.unresolved_cases,
        "affected_dates": sorted(summary.affected_dates),
        "provider_errors": summary.provider_errors,
        "errors": summary.errors[:20],
        **({"competition_id": str(competition_root)} if competition_root is not None else {}),
    }
