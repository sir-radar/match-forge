from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts import release_operations
from scripts.verify_api_football_deployment import (
    BudgetRowSnapshot,
    SyncRunSnapshot,
    evaluate_verification,
    format_report_markdown,
)


def _valid_sync(now: datetime, *, duration_s: float = 1200.0) -> SyncRunSnapshot:
    return SyncRunSnapshot(
        status="SUCCEEDED",
        started_at=now - timedelta(seconds=duration_s),
        finished_at=now,
        duration_s=duration_s,
        summary={
            "fixtures": 420,
            "budget": {
                "daily_limit": 100,
                "daily_reserve": 10,
                "requests_consumed": 12,
                "remaining_minute": 8,
            },
            "date_range": {"fetched_dates": ["2026-12-15"], "cached_dates": []},
            "telemetry": {"vpn_checks": 2, "vpn_blocked": 0, "vpn_check_ms": 410.5},
            "timings_ms": {
                "total_ms": duration_s * 1000.0,
                "fixtures_ms": 1500.0,
                "lock_wait_ms": 12.4,
                "lock_acquisitions": 4,
            },
        },
    )


def _valid_budget(used: int = 12) -> BudgetRowSnapshot:
    return BudgetRowSnapshot(
        window_date="2026-12-15",
        requests_used=used,
        remaining_requests=100 - used,
        minute_remaining=8,
        exhausted=False,
        last_error=None,
    )


def test_verification_passes_with_complete_telemetry_and_baseline_comparison() -> None:
    now = datetime(2026, 12, 15, 16, 30, tzinfo=UTC)
    deployed_at = now - timedelta(hours=1)
    report = evaluate_verification(
        _valid_sync(now, duration_s=1200.0),
        _valid_budget(12),
        deployed_at=deployed_at,
        now=now,
    )
    assert report["status"] == "PASS"
    by_name = {item["name"]: item for item in report["checks"]}
    assert by_name["daily_limit_100"]["status"] == "PASS"
    assert by_name["daily_reserve_10"]["status"] == "PASS"
    assert by_name["normal_budget_le_90"]["status"] == "PASS"
    assert by_name["minute_limit_10"]["status"] == "PASS"
    assert by_name["vpn_telemetry_present"]["status"] == "PASS"
    assert by_name["stage_and_lock_timings_present"]["status"] == "PASS"
    assert by_name["fixture_coverage"]["status"] == "PASS"
    assert by_name["baseline_duration_comparison"]["status"] == "PASS"
    md = format_report_markdown(report)
    assert "PASS" in md
    assert "7082.34" in md


def test_verification_waits_pending_until_timeout_expires() -> None:
    now = datetime(2026, 12, 15, 16, 30, tzinfo=UTC)
    deployed_at = now - timedelta(minutes=5)
    pending = evaluate_verification(
        None,
        _valid_budget(0),
        deployed_at=deployed_at,
        now=now,
        timeout_expired=False,
    )
    assert pending["status"] == "PENDING"
    assert pending["checks"][0]["status"] == "PENDING"

    running = evaluate_verification(
        SyncRunSnapshot("RUNNING", now - timedelta(minutes=1), None, None, {}),
        _valid_budget(1),
        deployed_at=deployed_at,
        now=now,
        timeout_expired=False,
    )
    assert running["status"] == "PENDING"

    timed_out = evaluate_verification(
        None,
        _valid_budget(0),
        deployed_at=deployed_at,
        now=now,
        timeout_expired=True,
    )
    assert timed_out["status"] == "FAIL"
    assert timed_out["checks"][0]["status"] == "FAIL"


def test_verification_flags_quota_telemetry_and_coverage_failures() -> None:
    now = datetime(2026, 12, 15, 16, 30, tzinfo=UTC)
    deployed_at = now - timedelta(hours=1)
    bad_sync = SyncRunSnapshot(
        status="FAILED",
        started_at=now - timedelta(minutes=10),
        finished_at=now,
        duration_s=600.0,
        summary={
            "fixtures": 0,
            "budget": {"daily_limit": 100, "daily_reserve": 20, "requests_consumed": 95},
            "date_range": {"fetched_dates": [], "cached_dates": []},
            "telemetry": {},
            "timings_ms": {},
            "competition_discovery_error": "blocked",
        },
    )
    report = evaluate_verification(
        bad_sync,
        _valid_budget(95),
        deployed_at=deployed_at,
        now=now,
    )
    assert report["status"] == "FAIL"
    by_name = {item["name"]: item["status"] for item in report["checks"]}
    assert by_name["mvp_sync_completed"] == "FAIL"
    assert by_name["daily_reserve_10"] == "FAIL"
    assert by_name["normal_budget_le_90"] == "FAIL"
    assert by_name["vpn_telemetry_present"] == "FAIL"
    assert by_name["stage_and_lock_timings_present"] == "FAIL"
    assert by_name["fixture_coverage"] == "FAIL"


def test_operation_declaration_and_handler_contract_are_valid() -> None:
    release_operations.check_handler_contract(release_operations.HANDLERS)
    path = Path("infrastructure/release/operations/api-football-quota-telemetry-1293.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["classification"] == "REQUIRED"
    assert len(data["operations"]) == 1
    op = data["operations"][0]
    assert op["handler"] == release_operations.API_FOOTBALL_VERIFY_HANDLER
    assert op["classification"] == "AUTOMATIC"
