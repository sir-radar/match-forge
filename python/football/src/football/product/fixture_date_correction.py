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

from football.product import fixture_kickoff_authority as kickoff_authority
from football.product import fixture_reschedule
from football.product.fixture_attribution import fixture_attribution
from football.product.fixture_requalification import PRIORITY_TIER_SQL
from football.product.fixture_same_day import SERVED
from football.product.provider_admission import ProviderSuspendedError, provider_permission
from football.product.score_refresh import matchday_window
from football.storage.locks import (
    FIXTURE_CROSSWALK_LOCK,
    IDENTITY_ADMISSION_LOCK,
    acquire_locks,
)

POLICY = "FixtureDateCorrectionV1"
ACTOR = "system:matchday-date-correction"
SETTLE_GRACE = timedelta(hours=3)
LIVE_STALE_GRACE = timedelta(hours=6)
OBSERVATION_TOLERANCE = timedelta(minutes=15)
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
    incorrectly_dated_identified: int = 0
    relocated: int = 0
    duplicates_consolidated: int = 0
    missing_results_recovered: int = 0
    statuses_corrected: int = 0
    confirmed_correct: int = 0
    awaiting_evidence: int = 0
    owner_intervention_required: int = 0
    relocations: list[dict[str, Any]] = field(default_factory=list)
    unresolved_cases: list[dict[str, Any]] = field(default_factory=list)
    affected_dates: set[str] = field(default_factory=set)
    provider_errors: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _local_day(moment: datetime, zone: ZoneInfo) -> str:
    return moment.astimezone(zone).date().isoformat()


def _idle(connection: Connection[Any]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def _load_matchday_fixtures(
    connection: Connection[Any], start: datetime, end: datetime
) -> list[dict[str, Any]]:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(_MATCHDAY_FIXTURES, {"start": start, "end": end}).fetchall()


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
    if status == "SCHEDULED" and kickoff <= now - SETTLE_GRACE:
        reasons.append("STALE_SCHEDULED")
    elif status in {"LIVE", "HALF_TIME"} and kickoff <= now - LIVE_STALE_GRACE:
        reasons.append("STUCK_AWAITING_RESULT")
    if status == "POSTPONED":
        reasons.append("POSTPONED")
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


def _refresh_missing_evidence(
    connection: Connection[Any],
    day: date,
    data_root: Path | None,
    summary: _Summary,
) -> bool:
    """Bounded, permission-checked Soccerway refresh for [day-1, day+1] when DB lacks evidence."""
    if data_root is None or os.environ.get("MATCHFORGE_SOCCERWAY_ENABLED") != "true":
        return False
    _idle(connection)
    try:
        with connection.transaction():
            permission = provider_permission(connection, "soccerway", "FETCH", channel="MANUAL")
        if not permission.allows("STAGING_ONLY"):
            return False
    except ProviderSuspendedError:
        return False
    except Exception as error:  # noqa: BLE001
        summary.provider_errors["soccerway"] = f"{type(error).__name__}: {error}"[:300]
        return False
    try:
        from football.product.cli import _soccerway_sync
        from football.product.soccerway_recovery import acquire_soccerway_fixtures

        sync, client = _soccerway_sync(connection, data_root)
        result = acquire_soccerway_fixtures(
            sync,
            client,
            dates=(day - timedelta(days=1), day + timedelta(days=1)),
            forced=False,
        )
        errors = result.get("errors")
        if isinstance(errors, dict):
            for key, message in errors.items():
                summary.provider_errors[f"soccerway:{key}"] = str(message)[:300]
        return True
    except Exception as error:  # noqa: BLE001
        if connection.info.transaction_status != TransactionStatus.IDLE:
            connection.rollback()
        summary.provider_errors["soccerway"] = f"{type(error).__name__}: {error}"[:300]
        return False


def _assess_rows(
    connection: Connection[Any],
    rows: Sequence[dict[str, Any]],
    now: datetime,
) -> list[tuple[dict[str, Any], dict[str, Any], list[str]]]:
    """Evaluate kickoff authority and anomaly signals for every fixture in batch."""
    if not rows:
        return []
    all_ids = [fid for row in rows for fid in (row["fixture_id"], *(row.get("absorbed") or ()))]
    _idle(connection)
    with connection.transaction():
        member_rows = {m.fixture_id: m for m in kickoff_authority.members(connection, all_ids)}
        evaluated: list[tuple[dict[str, Any], dict[str, Any], list[str]]] = []
        for row in rows:
            ids = [row["fixture_id"], *(row.get("absorbed") or ())]
            members = [member_rows[fid] for fid in ids if fid in member_rows]
            survivor = member_rows[row["fixture_id"]]
            ruling = kickoff_authority.decide(connection, members, survivor)
            evaluated.append((row, ruling, _signals(row, ruling, now)))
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
        if row["status"] != "FINISHED":
            summary.statuses_corrected += 1
        return
    if row["status"] != "SCHEDULED" or verified_kickoff > now - SETTLE_GRACE:
        return
    if chosen := _choose_recovered_non_played(matching):
        if apply:
            _write_recovered_status(connection, row["fixture_id"], str(chosen[3]), chosen[8])
        summary.statuses_corrected += 1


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
            with connection.transaction():
                acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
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
) -> None:
    if ruling["status"] == kickoff_authority.ACCEPTED:
        summary.incorrectly_dated_identified += 1
        _apply_relocation(connection, row, ruling, zone, now, apply, summary)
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
    # INCONCLUSIVE: distinguish missing-result/postponed without replacement from genuine conflicts.
    if not signals:
        summary.confirmed_correct += 1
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
    _recover_verified_result_or_status(connection, row, row["kickoff_at"], now, apply, summary)
    reason = (
        "POSTPONED_NO_REPLACEMENT_DATE"
        if "POSTPONED" in signals
        else "MISSING_RESULT_NO_ALTERNATE_DATE"
        if any(s in {"STALE_SCHEDULED", "STUCK_AWAITING_RESULT"} for s in signals)
        else signals[0]
    )
    _record_unresolved_case(connection, row, ruling, reason, apply, summary, persist_ledger=False)


def correct_matchday_dates(
    connection: Connection[Any],
    day: date,
    timezone: str = "UTC",
    *,
    apply: bool = True,
    query_providers: bool = True,
    data_root: Path | None = None,
    progress: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Identify and relocate conclusively wrong-dated fixtures on ``day`` in ``timezone``."""
    started = clock.monotonic()
    zone = ZoneInfo(timezone)
    start, end = matchday_window(day, timezone)
    report = progress or (lambda _stage, _detail: None)
    summary = _Summary(affected_dates={day.isoformat()})

    rows = _load_matchday_fixtures(connection, start, end)
    summary.fixtures_examined = len(rows)
    report("loaded", {"fixtures_examined": len(rows)})

    consolidated = _consolidate_reschedule_twins(connection, rows, zone, apply, summary)
    remaining = [row for row in rows if row["fixture_id"] not in consolidated]
    report("reschedule_twins", {"consolidated": len(consolidated)})

    now = datetime.now(UTC)
    assessed = _assess_rows(connection, remaining, now)
    if (
        query_providers
        and _needs_provider_refresh(assessed)
        and _refresh_missing_evidence(connection, day, data_root, summary)
    ):
        refreshed_rows = _load_matchday_fixtures(connection, start, end)
        refreshed_map = {row["fixture_id"]: row for row in refreshed_rows}
        remaining = [
            refreshed_map[row["fixture_id"]]
            for row in remaining
            if row["fixture_id"] in refreshed_map
        ]
        assessed = _assess_rows(connection, remaining, datetime.now(UTC))
        report("provider_refresh", {"provider_errors": len(summary.provider_errors)})

    for row, ruling, signals in assessed:
        try:
            _process_assessed_fixture(connection, row, ruling, signals, zone, now, apply, summary)
        except (ValueError, psycopg.errors.OperationalError) as error:
            if connection.info.transaction_status != TransactionStatus.IDLE:
                connection.rollback()
            summary.errors.append(f"{row['fixture_id']}: {str(error).splitlines()[0][:200]}")
            summary.awaiting_evidence += 1

    _idle(connection)
    return {
        "status": "COMPLETED",
        "policy_version": POLICY,
        "applied": apply,
        "date": day.isoformat(),
        "timezone": timezone,
        "window": [start.isoformat(), end.isoformat()],
        "fixtures_examined": summary.fixtures_examined,
        "incorrectly_dated_identified": summary.incorrectly_dated_identified,
        "relocated": summary.relocated,
        "duplicates_consolidated": summary.duplicates_consolidated,
        "missing_results_recovered": summary.missing_results_recovered,
        "statuses_corrected": summary.statuses_corrected,
        "confirmed_correct": summary.confirmed_correct,
        "awaiting_evidence": summary.awaiting_evidence,
        "owner_intervention_required": summary.owner_intervention_required,
        "duration_ms": round((clock.monotonic() - started) * 1000),
        "relocations": summary.relocations,
        "unresolved_cases": summary.unresolved_cases,
        "affected_dates": sorted(summary.affected_dates),
        "provider_errors": summary.provider_errors,
        "errors": summary.errors[:20],
    }
