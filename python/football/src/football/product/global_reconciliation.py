"""Checkpointed, resumable global post-deployment fixture reconciliation.

Reuses the canonical V3 matchday services (``fixture_date_correction.correct_matchday_dates``
and ``fixture_matchday_duplicates.resolve_matchday``) across all competitions, countries,
divisions, and seasons without introducing separate matching or merge rules.
"""

from __future__ import annotations

import json
import os
import time as clock
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg import Connection
from psycopg.pq import TransactionStatus

from football.product import (
    fixture_date_correction,
    fixture_matchday_duplicates,
)
from football.product.resolution_errors import ResolutionError

POLICY = "GlobalFixtureReconciliationV1"
DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_LOOKAHEAD_DAYS = 14
DEFAULT_BATCH_DAYS = 10


def _idle(connection: Connection[Any]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def discover_candidate_days(
    connection: Connection[Any],
    *,
    today: date | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    lookahead_days: int = DEFAULT_LOOKAHEAD_DAYS,
) -> list[date]:
    """Return candidate UTC matchdays ordered current/upcoming first, then recent history."""
    anchor = today or datetime.now(UTC).date()
    first = anchor - timedelta(days=max(0, lookback_days))
    last = anchor + timedelta(days=max(0, lookahead_days))
    days = set(fixture_matchday_duplicates.candidate_days(connection, first, last))
    for offset in (-1, 0, 1, 2):
        days.add(anchor + timedelta(days=offset))
    return fixture_matchday_duplicates.sweep_order(days, anchor)


def reconcile_matchday(
    connection: Connection[Any],
    day: date,
    *,
    apply: bool = True,
    query_providers: bool = False,
) -> dict[str, Any]:
    """Run date correction and duplicate resolution for one UTC matchday."""
    dates_result = fixture_date_correction.correct_matchday_dates(
        connection,
        day,
        "UTC",
        apply=apply,
        query_providers=query_providers,
    )
    dups_result = fixture_matchday_duplicates.resolve_matchday(
        connection,
        day,
        "UTC",
        apply=apply,
        prerequisites=False,
    )
    errors = list(dates_result.get("errors", [])) + list(dups_result.get("cluster_errors", []))
    return {
        "date": day.isoformat(),
        "fixtures_examined": int(dates_result.get("fixtures_examined", 0)),
        "incorrectly_dated_identified": int(dates_result.get("incorrectly_dated_identified", 0)),
        "relocated": int(dates_result.get("relocated", 0)),
        "date_duplicates_consolidated": int(dates_result.get("duplicates_consolidated", 0)),
        "statuses_corrected": int(dates_result.get("statuses_corrected", 0)),
        "duplicates_resolved": int(dups_result.get("resolved", 0)),
        "dispositions": dict(dups_result.get("dispositions", {})),
        "remaining_count": len(dups_result.get("remaining", [])),
        "errors": errors[:20],
    }


def _load_checkpoint(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists():
        return {
            "policy_version": POLICY,
            "completed_days": [],
            "totals": {},
            "day_results": {},
            "started_at": datetime.now(UTC).isoformat(),
        }
    return dict(json.loads(path.read_text(encoding="utf-8")))


def _save_checkpoint(path: Path | None, state: dict[str, Any]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True, default=str), encoding="utf-8")
    tmp.replace(path)


def run_global_reconciliation(
    connection: Connection[Any],
    *,
    checkpoint_path: Path | None = None,
    batch_days: int = DEFAULT_BATCH_DAYS,
    apply: bool = True,
    verify: bool = False,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    lookahead_days: int = DEFAULT_LOOKAHEAD_DAYS,
    query_providers: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """Run bounded, checkpointed, idempotent global reconciliation across candidate days."""
    started = clock.monotonic()
    effective_apply = False if verify else apply
    state = (
        _load_checkpoint(checkpoint_path)
        if effective_apply
        else {
            "policy_version": POLICY,
            "completed_days": [],
            "totals": {},
            "day_results": {},
            "started_at": datetime.now(UTC).isoformat(),
        }
    )
    completed: list[str] = list(state.get("completed_days", []))
    completed_set = set(completed)
    candidates = discover_candidate_days(
        connection,
        today=today,
        lookback_days=lookback_days,
        lookahead_days=lookahead_days,
    )
    pending = [day for day in candidates if day.isoformat() not in completed_set]
    batch = pending[: max(1, batch_days)]

    totals: Counter[str] = Counter(state.get("totals", {}))
    batch_results: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []

    for day in batch:
        try:
            _idle(connection)
            summary = reconcile_matchday(
                connection, day, apply=effective_apply, query_providers=query_providers
            )
            _idle(connection)
        except (psycopg.Error, ValueError, ResolutionError) as error:
            if connection.info.transaction_status != TransactionStatus.IDLE:
                connection.rollback()
            failed.append({"date": day.isoformat(), "error": str(error)[:300]})
            continue

        batch_results.append(summary)
        for key in (
            "fixtures_examined",
            "incorrectly_dated_identified",
            "relocated",
            "date_duplicates_consolidated",
            "statuses_corrected",
            "duplicates_resolved",
            "remaining_count",
        ):
            totals[key] += int(summary[key])
        if effective_apply:
            key = day.isoformat()
            completed.append(key)
            completed_set.add(key)
            state["completed_days"] = completed
            state["totals"] = dict(sorted(totals.items()))
            state.setdefault("day_results", {})[key] = summary
            state["updated_at"] = datetime.now(UTC).isoformat()
            _save_checkpoint(checkpoint_path, state)

    remaining_days = [day.isoformat() for day in pending[len(batch) :]]
    status = (
        "COMPLETED_WITH_FAILURES"
        if failed
        else "COMPLETED"
        if not remaining_days
        else "IN_PROGRESS"
    )
    return {
        "status": status,
        "policy_version": POLICY,
        "applied": effective_apply,
        "verified": verify,
        "candidate_days": len(candidates),
        "batch_processed": len(batch_results),
        "completed_days": len(completed),
        "remaining_days": len(remaining_days),
        "next_days": remaining_days[:10],
        "totals": dict(sorted(totals.items())),
        "days": batch_results,
        "failed_days": failed,
        "duration_ms": round((clock.monotonic() - started) * 1000),
    }
