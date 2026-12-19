"""Provider-independent coverage gap recovery and Soccerway bidirectional loop."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg import Connection, Error
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from football.product.mapping_convergence import (
    converge_provider_mappings,
    replay_held_observations,
)
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.provider_admission import (
    PROVIDER_NOT_PERMITTED,
    ProviderSuspendedError,
    require_provider_permission,
    suspended_skip,
)
from football.product.provider_coverage_audit import CoverageAuditScope, run_coverage_audit

_MAX_STRATEGIES = 3
_NEGATIVE_EXPIRY = timedelta(days=7)


def _acquire_lock(connection: Connection[Any], provider: str) -> bool:
    row = connection.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
        (f"coverage-gap-repair:{provider}",),
    ).fetchone()
    connection.commit()
    return bool(row and row[0])


def _release_lock(connection: Connection[Any], provider: str) -> None:
    info = getattr(connection, "info", None)
    if info is not None and info.transaction_status != TransactionStatus.IDLE:
        connection.rollback()
    connection.execute(
        "SELECT pg_advisory_unlock(hashtextextended(%s, 0))",
        (f"coverage-gap-repair:{provider}",),
    )
    connection.commit()


def _record_gap_attempt(
    connection: Connection[Any],
    gap_id: Any,
    method: str,
    *,
    succeeded: bool,
    exhausted: bool = False,
    error_reason: str | None = None,
) -> None:
    if succeeded:
        return
    if error_reason:
        next_status = "COVERAGE_UNKNOWN"
    elif exhausted:
        next_status = "AWAITING_EVIDENCE"
    else:
        next_status = "RETRYING"
    connection.execute(
        """UPDATE football.product_provider_coverage_gaps
           SET status = %s,
               attempted_methods = CASE
                   WHEN %s = ANY(attempted_methods) THEN attempted_methods
                   ELSE array_append(attempted_methods, %s)
               END,
               attempt_count = attempt_count + 1,
               failure_reason = COALESCE(%s, failure_reason),
               next_attempt_at = clock_timestamp() + least(
                   interval '7 days',
                   interval '15 minutes' * power(2, least(attempt_count, 6))
               ),
               last_seen_at = clock_timestamp()
           WHERE gap_id = %s""",
        (next_status, method, method, error_reason, gap_id),
    )


def _record_learning(
    connection: Connection[Any],
    provider: str,
    *,
    kind: str,
    scope_key: str,
    payload: dict[str, Any],
    evidence: dict[str, Any],
    recovered_delta: int,
    requalified_delta: int,
    expires_at: datetime | None = None,
) -> None:
    connection.execute(
        """INSERT INTO football.product_provider_discovery_knowledge (
               provider_code, kind, scope_key, scope_kind, payload, evidence,
               status, requalified_count, recovered_count, expires_at
           ) VALUES (%s, %s, %s, 'COMPETITION', %s, %s, 'ACTIVE', %s, %s, %s)
           ON CONFLICT (provider_code, kind, scope_key) DO UPDATE SET
               payload = EXCLUDED.payload,
               evidence = EXCLUDED.evidence,
               status = 'ACTIVE',
               requalified_count = football.product_provider_discovery_knowledge.requalified_count
                   + EXCLUDED.requalified_count,
               recovered_count = football.product_provider_discovery_knowledge.recovered_count
                   + EXCLUDED.recovered_count,
               expires_at = EXCLUDED.expires_at,
               updated_at = clock_timestamp()""",
        (
            provider,
            kind,
            scope_key,
            Jsonb(payload),
            Jsonb(evidence),
            requalified_delta,
            recovered_delta,
            expires_at,
        ),
    )


def _requalify_sibling_gaps(
    connection: Connection[Any], provider: str, competition_ids: list[Any]
) -> int:
    if not competition_ids:
        return 0
    row = connection.execute(
        """WITH updated AS (
               UPDATE football.product_provider_coverage_gaps
               SET status = 'QUEUED',
                   next_attempt_at = clock_timestamp(),
                   next_action = 'REPLAY_WITH_NEW_EVIDENCE'
               WHERE provider_code = %s
                 AND resolved_at IS NULL
                 AND status IN ('AWAITING_EVIDENCE', 'RETRYING', 'COVERAGE_UNKNOWN')
                 AND canonical_competition_id = ANY(%s)
               RETURNING 1
           )
           SELECT count(*) FROM updated""",
        (provider, competition_ids),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def _discover_missing_days(
    sync: OperationalProviderSync,
    client: Any,
    day_gaps: dict[date, list[tuple[Any, list[str], Any]]],
    *,
    deadline: float,
) -> tuple[int, list[str]]:
    from football.product.history_requests import HistoryDeferred
    from football.product.soccerway_recovery import acquire_soccerway_fixtures

    days_fetched = 0
    errors: list[str] = []
    for day, items in sorted(day_gaps.items()):
        if time.monotonic() >= deadline:
            break
        untried = [item for item in items if "DATE_LISTING" not in item[1]]
        if not untried:
            continue
        try:
            acquire_soccerway_fixtures(sync, client, dates=(day, day), forced=False)
            days_fetched += 1
            for gap_id, attempted, _ in untried:
                _record_gap_attempt(
                    sync.connection,
                    gap_id,
                    "DATE_LISTING",
                    succeeded=False,
                    exhausted=len(attempted) + 1 >= _MAX_STRATEGIES,
                )
            sync.connection.commit()
        except HistoryDeferred as deferral:
            sync.connection.rollback()
            errors.append(f"deferred:{deferral}")
            break
        except (Error, OSError, ValueError, RuntimeError) as exc:
            sync.connection.rollback()
            err_msg = f"DATE_LISTING_ERROR:{type(exc).__name__}"
            errors.append(err_msg)
            for gap_id, attempted, _ in untried:
                _record_gap_attempt(
                    sync.connection,
                    gap_id,
                    "DATE_LISTING",
                    succeeded=False,
                    exhausted=len(attempted) + 1 >= _MAX_STRATEGIES,
                    error_reason=err_msg,
                )
            sync.connection.commit()
    return days_fetched, errors


def _discover_competition_routes(
    sync: OperationalProviderSync,
    client: Any,
    rows: list[tuple[Any, ...]],
    *,
    limit: int,
) -> tuple[int, list[str]]:
    from football.product.history_requests import HistoryDeferred
    from football.product.soccerway_recovery import recover_soccerway_results

    try:
        recover_soccerway_results(sync, client, limit=limit)
    except (HistoryDeferred, Error, OSError, ValueError, RuntimeError) as exc:
        sync.connection.rollback()
        return 0, [f"COMPETITION_ROUTE_ERROR:{type(exc).__name__}"]
    for gap_id, _matchday, _cid, attempted in rows:
        prior = list(attempted or [])
        if "COMPETITION_ROUTE" not in prior:
            _record_gap_attempt(
                sync.connection,
                gap_id,
                "COMPETITION_ROUTE",
                succeeded=False,
                exhausted=len(prior) + 1 >= _MAX_STRATEGIES,
            )
    sync.connection.commit()
    return 1, []


def _run_soccerway_alternate_discovery(
    sync: OperationalProviderSync,
    *,
    start: date,
    end: date,
    limit: int,
    deadline: float,
) -> dict[str, Any]:
    from football.product.cli import _soccerway_sync

    rows = sync.connection.execute(
        """SELECT gap_id, matchday, canonical_competition_id, attempted_methods
           FROM football.product_provider_coverage_gaps
           WHERE provider_code = 'soccerway'
             AND resolved_at IS NULL
             AND retry_eligible IS TRUE
             AND gap_type IN ('CANONICAL_MISSING_PROVIDER', 'LISTED_NOT_ACQUIRED')
             AND (matchday IS NULL OR matchday BETWEEN %s AND %s)
             AND (next_attempt_at IS NULL OR next_attempt_at <= clock_timestamp())
           ORDER BY
             CASE
               WHEN fixture_status IN ('LIVE', 'HALF_TIME', 'INTERRUPTED') THEN 1
               WHEN matchday = CURRENT_DATE THEN 2
               WHEN matchday > CURRENT_DATE THEN 3
               WHEN matchday >= CURRENT_DATE - 30 THEN 4
               ELSE 5
             END ASC,
             attempt_count ASC,
             first_seen_at ASC
           LIMIT %s""",
        (start, end, limit),
    ).fetchall()
    sync.connection.commit()
    if not rows:
        return {"attempted_gaps": 0, "days_fetched": 0, "competition_passes": 0, "errors": []}

    _, client = _soccerway_sync(sync.connection, sync.data_root)
    day_gaps: dict[date, list[tuple[Any, list[str], Any]]] = {}
    comp_ids: list[Any] = []
    for gap_id, matchday, comp_id, attempted in rows:
        if comp_id is not None:
            comp_ids.append(comp_id)
        if matchday is not None:
            day_gaps.setdefault(matchday, []).append((gap_id, list(attempted or []), comp_id))

    days_fetched, errors = _discover_missing_days(sync, client, day_gaps, deadline=deadline)
    competition_passes = 0
    if time.monotonic() < deadline and not errors:
        competition_passes, route_errors = _discover_competition_routes(
            sync, client, rows, limit=limit
        )
        errors.extend(route_errors)

    return {
        "attempted_gaps": len(rows),
        "days_fetched": days_fetched,
        "competition_passes": competition_passes,
        "competition_ids": list(dict.fromkeys(comp_ids)),
        "errors": errors,
    }


def _eligible_observation_providers(connection: Connection[Any]) -> list[str]:
    rows = connection.execute(
        """SELECT p.code
             FROM football.providers p
             LEFT JOIN football.product_provider_refresh_state r
               ON r.provider_code = p.code
              AND r.resource_name = 'convergence-run:' || p.code
            WHERE EXISTS (
                SELECT 1 FROM football.product_provider_fixture_observations o
                WHERE o.provider_code = p.code
            )
            ORDER BY (p.code = 'soccerway') DESC, r.last_attempt_at ASC NULLS FIRST, p.code"""
    ).fetchall()
    connection.commit()
    return [str(row[0]) for row in rows]


def _repair_all_providers(
    connection: Connection[Any],
    data_root: Path,
    *,
    from_date: date | None,
    to_date: date | None,
    limit: int,
    budget_seconds: int,
    retry_only: bool,
) -> dict[str, Any]:
    started = time.monotonic()
    providers = _eligible_observation_providers(connection)
    if not providers:
        return {
            "status": "SUCCEEDED",
            "provider": "all",
            "retry_only": retry_only,
            "providers": {},
            "errors": {},
            "verified_recovered": 0,
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }

    deadline = started + max(10, budget_seconds)
    results: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    total_recovered = 0
    for idx, code in enumerate(providers):
        remaining = max(10.0, deadline - time.monotonic())
        rem_count = len(providers) - idx
        if code == "soccerway" and rem_count > 1:
            slice_budget = max(10, int(max(remaining * 0.4, remaining / rem_count)))
        else:
            slice_budget = max(10, int(remaining / rem_count))
        try:
            entry = repair_provider_coverage_gaps(
                connection,
                data_root,
                provider=code,
                from_date=from_date,
                to_date=to_date,
                limit=limit,
                budget_seconds=slice_budget,
                retry_only=retry_only,
            )
        except Exception as error:  # noqa: BLE001 - isolate provider failure
            info = getattr(connection, "info", None)
            if info is not None and info.transaction_status != TransactionStatus.IDLE:
                connection.rollback()
            errors[code] = str(error)[:300]
            continue
        results[code] = entry
        total_recovered += int(entry.get("verified_recovered") or 0)

    if errors and results:
        status = "PARTIAL"
    elif errors:
        status = "FAILED"
    else:
        status = "SUCCEEDED"
    return {
        "status": status,
        "provider": "all",
        "retry_only": retry_only,
        "providers": results,
        "errors": errors,
        "verified_recovered": total_recovered,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def repair_provider_coverage_gaps(
    connection: Connection[Any],
    data_root: Path,
    *,
    provider: str = "soccerway",
    from_date: date | None = None,
    to_date: date | None = None,
    limit: int = 50,
    budget_seconds: int = 120,
    retry_only: bool = False,
) -> dict[str, Any]:
    """Run coverage audit, retained replay, optional bidirectional discovery, and verification."""
    if provider == "all":
        return _repair_all_providers(
            connection,
            data_root,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            budget_seconds=budget_seconds,
            retry_only=retry_only,
        )
    try:
        require_provider_permission(connection, provider, "CANONICAL")
        if not retry_only:
            require_provider_permission(connection, provider, "FETCH")
    except ProviderSuspendedError as error:
        return suspended_skip(error)

    if not _acquire_lock(connection, provider):
        return {"status": "SKIPPED_CONCURRENT_CLAIM", "provider": provider}

    started = time.monotonic()
    deadline = started + max(10, budget_seconds)
    scope = CoverageAuditScope(provider=provider, from_date=from_date, to_date=to_date)
    start, end = scope.normalized_dates()

    try:
        before_audit = run_coverage_audit(connection, scope, persist=True)
        sync = OperationalProviderSync(
            connection,
            data_root,
            provider_code=provider,
            season_calendar_inference=(provider == "soccerway"),
        )

        sw_repair: dict[str, Any] | None = None
        if provider == "soccerway":
            from football.product.soccerway_recovery import repair_soccerway_mappings

            sw_repair = dict(repair_soccerway_mappings(sync, SyncCounts(), limit=limit))

        convergence = converge_provider_mappings(sync, limit=max(limit * 4, 200))
        held_replay = replay_held_observations(sync, limit=max(limit * 4, 200))

        discovery: dict[str, Any] = {"skipped": True}
        if provider == "soccerway" and not retry_only and time.monotonic() < deadline:
            discovery = _run_soccerway_alternate_discovery(
                sync, start=start, end=end, limit=limit, deadline=deadline
            )

        after_audit = run_coverage_audit(connection, scope, persist=True)
        before_p = (before_audit.get("providers") or [{}])[0]
        after_p = (after_audit.get("providers") or [{}])[0]
        verified_recovered = int(after_p.get("recovered_count") or 0)
        comp_ids = discovery.get("competition_ids") or []
        requalified = (
            _requalify_sibling_gaps(connection, provider, comp_ids) if verified_recovered > 0 else 0
        )

        if verified_recovered > 0:
            _record_learning(
                connection,
                provider,
                kind="STRATEGY",
                scope_key=f"strategy:{provider}:bidirectional:{start.isoformat()}:{end.isoformat()}",
                payload={
                    "strategy": "RETRY_ONLY" if retry_only else "RETAINED_AND_ALTERNATE_ROUTE",
                    "before_mapped": before_p.get("canonical_mapped_count"),
                    "after_mapped": after_p.get("canonical_mapped_count"),
                },
                evidence={
                    "before_audit_id": before_audit.get("audit_id"),
                    "after_audit_id": after_audit.get("audit_id"),
                },
                recovered_delta=verified_recovered,
                requalified_delta=requalified,
            )
        elif discovery.get("errors"):
            _record_learning(
                connection,
                provider,
                kind="NEGATIVE_FINDING",
                scope_key=f"negative:{provider}:{start.isoformat()}:{end.isoformat()}",
                payload={"errors": discovery["errors"][:5]},
                evidence={"audit_id": after_audit.get("audit_id")},
                recovered_delta=0,
                requalified_delta=0,
                expires_at=datetime.now(UTC) + _NEGATIVE_EXPIRY,
            )
        connection.commit()

        return {
            "status": "SUCCEEDED",
            "provider": provider,
            "retry_only": retry_only,
            "scope_from": start.isoformat(),
            "scope_to": end.isoformat(),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "before": before_p,
            "after": after_p,
            "verified_recovered": verified_recovered,
            "sibling_requalified": requalified,
            "soccerway_repair": sw_repair,
            "convergence": convergence,
            "held_replay": held_replay,
            "discovery": discovery,
        }
    finally:
        _release_lock(connection, provider)


def _permission_refused_status() -> str:
    return PROVIDER_NOT_PERMITTED
