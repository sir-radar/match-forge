"""Read-only post-deployment verification for PR #1298 API-Football optimization."""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

BASELINE_MVP_SYNC_MIN_S = 7082.34
BASELINE_MVP_SYNC_MEAN_S = 8816.94
EXPECTED_DAILY_LIMIT = 100
EXPECTED_NORMAL_MAX = 90
EXPECTED_DAILY_RESERVE = 10
EXPECTED_MINUTE_LIMIT = 10


@dataclass(frozen=True, slots=True)
class SyncRunSnapshot:
    status: str
    started_at: datetime
    finished_at: datetime | None
    duration_s: float | None
    summary: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class BudgetRowSnapshot:
    window_date: str
    requests_used: int
    remaining_requests: int | None
    minute_remaining: int | None
    exhausted: bool
    last_error: str | None


def fetch_latest_post_deploy_sync(connection: Any, deployed_at: datetime) -> SyncRunSnapshot | None:
    """Read the latest post-deploy MVP_SYNC run (preferring the latest completed one)."""
    row = connection.execute(
        """SELECT status, started_at, finished_at,
                  CASE WHEN finished_at IS NOT NULL
                       THEN round(extract(epoch FROM (finished_at - started_at))::numeric, 2)::float
                       ELSE NULL END AS duration_s,
                  summary
             FROM football.product_sync_runs
            WHERE sync_type = 'MVP_SYNC'
              AND started_at >= %s
            ORDER BY (status = 'RUNNING') ASC, started_at DESC
            LIMIT 1""",
        (deployed_at,),
    ).fetchone()
    if row is None:
        return None
    summary = row[4] if isinstance(row[4], Mapping) else {}
    return SyncRunSnapshot(
        status=str(row[0]),
        started_at=row[1],
        finished_at=row[2],
        duration_s=float(row[3]) if row[3] is not None else None,
        summary=summary,
    )


def fetch_latest_budget(connection: Any) -> BudgetRowSnapshot | None:
    """Read today's UTC api_football row from football.provider_request_budgets."""
    row = connection.execute(
        """SELECT window_date::text, requests_used, remaining_requests,
                  minute_remaining, exhausted, last_error
             FROM football.provider_request_budgets
            WHERE provider_code = 'api_football'
              AND window_date = (clock_timestamp() AT TIME ZONE 'UTC')::date
            LIMIT 1"""
    ).fetchone()
    if row is None:
        return None
    return BudgetRowSnapshot(
        window_date=str(row[0]),
        requests_used=int(row[1]),
        remaining_requests=int(row[2]) if row[2] is not None else None,
        minute_remaining=int(row[3]) if row[3] is not None else None,
        exhausted=bool(row[4]),
        last_error=str(row[5]) if row[5] is not None else None,
    )


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _check_entry(name: str, verdict: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": verdict, "detail": detail}


def _evaluate_quota_checks(
    summary: Mapping[str, Any], budget_row: BudgetRowSnapshot | None
) -> list[dict[str, str]]:
    budget = _as_mapping(summary.get("budget"))
    daily_limit = budget.get("daily_limit")
    daily_reserve = budget.get("daily_reserve")
    consumed = budget.get("requests_consumed")
    used_db = budget_row.requests_used if budget_row is not None else None

    limit_ok = daily_limit == EXPECTED_DAILY_LIMIT
    reserve_ok = daily_reserve == EXPECTED_DAILY_RESERVE
    normal_ok = (
        (used_db is None or used_db <= EXPECTED_DAILY_LIMIT)
        and (consumed is None or int(consumed) <= EXPECTED_NORMAL_MAX)
        and (used_db is None or used_db <= EXPECTED_NORMAL_MAX or budget_row is None)
    )
    if budget_row is not None and budget_row.requests_used > EXPECTED_NORMAL_MAX:
        # Normal MVP_SYNC should not exceed 90; > 100 is always a hard failure.
        normal_ok = False

    minute_val = (
        budget_row.minute_remaining if budget_row is not None else budget.get("remaining_minute")
    )
    minute_ok = minute_val is None or (0 <= int(minute_val) <= EXPECTED_MINUTE_LIMIT)
    return [
        _check_entry(
            "daily_limit_100",
            "PASS" if limit_ok else "FAIL",
            f"reported daily_limit={daily_limit} (expected {EXPECTED_DAILY_LIMIT})",
        ),
        _check_entry(
            "daily_reserve_10",
            "PASS" if reserve_ok else "FAIL",
            f"reported daily_reserve={daily_reserve} (expected {EXPECTED_DAILY_RESERVE})",
        ),
        _check_entry(
            "normal_budget_le_90",
            "PASS" if normal_ok else "FAIL",
            f"db_requests_used={used_db}, run_requests_consumed={consumed} "
            f"(normal max {EXPECTED_NORMAL_MAX}, hard cap {EXPECTED_DAILY_LIMIT})",
        ),
        _check_entry(
            "minute_limit_10",
            "PASS" if minute_ok else "FAIL",
            f"minute_remaining={minute_val} (per-minute limit {EXPECTED_MINUTE_LIMIT})",
        ),
    ]


def _evaluate_telemetry_and_coverage(sync_row: SyncRunSnapshot) -> list[dict[str, str]]:
    summary = sync_row.summary
    telemetry = _as_mapping(summary.get("telemetry"))
    timings = _as_mapping(summary.get("timings_ms"))
    date_range = _as_mapping(summary.get("date_range"))

    vpn_keys = ("vpn_checks", "vpn_blocked", "vpn_check_ms")
    vpn_ok = all(key in telemetry for key in vpn_keys)
    timing_keys = ("total_ms", "fixtures_ms", "lock_wait_ms", "lock_acquisitions")
    timings_ok = all(key in timings for key in timing_keys)

    fixtures = int(summary.get("fixtures") or 0)
    fetched = date_range.get("fetched_dates") or []
    cached = date_range.get("cached_dates") or []
    coverage_ok = fixtures > 0 or bool(fetched) or bool(cached)

    duration_s = sync_row.duration_s
    if duration_s is not None:
        delta_min = round(duration_s - BASELINE_MVP_SYNC_MIN_S, 2)
        pct_min = round((delta_min / BASELINE_MVP_SYNC_MIN_S) * 100.0, 1)
        baseline_detail = (
            f"duration_s={duration_s:.2f} vs baseline_min={BASELINE_MVP_SYNC_MIN_S:.2f} "
            f"(delta={delta_min:+.2f}s, {pct_min:+.1f}%), "
            f"baseline_mean={BASELINE_MVP_SYNC_MEAN_S:.2f}"
        )
    else:
        baseline_detail = "duration_s unavailable"

    return [
        _check_entry(
            "vpn_telemetry_present",
            "PASS" if vpn_ok else "FAIL",
            f"vpn_checks={telemetry.get('vpn_checks')}, "
            f"vpn_blocked={telemetry.get('vpn_blocked')}, "
            f"vpn_check_ms={telemetry.get('vpn_check_ms')}",
        ),
        _check_entry(
            "stage_and_lock_timings_present",
            "PASS" if timings_ok else "FAIL",
            f"total_ms={timings.get('total_ms')}, fixtures_ms={timings.get('fixtures_ms')}, "
            f"lock_wait_ms={timings.get('lock_wait_ms')}, "
            f"lock_acquisitions={timings.get('lock_acquisitions')}",
        ),
        _check_entry(
            "fixture_coverage",
            "PASS" if coverage_ok else "FAIL",
            f"fixtures={fixtures}, fetched_dates={len(fetched)}, cached_dates={len(cached)}",
        ),
        _check_entry(
            "baseline_duration_comparison",
            "PASS" if duration_s is not None else "FAIL",
            baseline_detail,
        ),
    ]


def evaluate_verification(
    sync_row: SyncRunSnapshot | None,
    budget_row: BudgetRowSnapshot | None,
    *,
    deployed_at: datetime,
    now: datetime,
    timeout_expired: bool = False,
) -> dict[str, Any]:
    """Evaluate post-deployment MVP_SYNC & budget state into PASS/FAIL/PENDING."""
    if sync_row is None or sync_row.status == "RUNNING":
        state = "FAIL" if timeout_expired else "PENDING"
        reason = (
            "Timed out waiting for first post-deployment MVP_SYNC completion."
            if timeout_expired
            else "Waiting for first post-deployment MVP_SYNC execution to complete."
        )
        pending_checks = [_check_entry("mvp_sync_completed", state, reason)]
        return {
            "status": state,
            "deployed_at": deployed_at.isoformat(),
            "checked_at": now.isoformat(),
            "checks": pending_checks,
        }

    discovery_err = sync_row.summary.get("competition_discovery_error")
    sync_ok = sync_row.status == "SUCCEEDED" and discovery_err is None
    checks: list[dict[str, str]] = [
        _check_entry(
            "mvp_sync_completed",
            "PASS" if sync_ok else "FAIL",
            f"status={sync_row.status}, discovery_error={discovery_err!r}",
        ),
        *_evaluate_quota_checks(sync_row.summary, budget_row),
        *_evaluate_telemetry_and_coverage(sync_row),
    ]
    overall = "FAIL" if any(c["status"] == "FAIL" for c in checks) else "PASS"
    return {
        "status": overall,
        "deployed_at": deployed_at.isoformat(),
        "checked_at": now.isoformat(),
        "sync_started_at": sync_row.started_at.isoformat(),
        "sync_finished_at": sync_row.finished_at.isoformat() if sync_row.finished_at else None,
        "duration_s": sync_row.duration_s,
        "baseline_min_s": BASELINE_MVP_SYNC_MIN_S,
        "baseline_mean_s": BASELINE_MVP_SYNC_MEAN_S,
        "checks": checks,
    }


def format_report_markdown(report: Mapping[str, Any]) -> str:
    """Render a concise PASS/FAIL/PENDING verification report."""
    lines = [
        f"## PR #1298 Post-Deployment Verification: {report['status']}",
        "",
        f"- **Deployed at:** `{report['deployed_at']}`",
        f"- **Checked at:** `{report['checked_at']}`",
        "",
        "| Check | Status | Detail |",
        "|---|---|---|",
    ]
    for item in report["checks"]:
        lines.append(f"| `{item['name']}` | **{item['status']}** | {item['detail']} |")
    return "\n".join(lines)


def run_with_connection(
    connection: Any,
    *,
    deployed_at: datetime,
    now: datetime | None = None,
    timeout_expired: bool = False,
) -> dict[str, Any]:
    """Run read-only verification against an existing PostgreSQL connection."""
    checked_at = now or datetime.now(UTC)
    sync_row = fetch_latest_post_deploy_sync(connection, deployed_at)
    budget_row = fetch_latest_budget(connection)
    return evaluate_verification(
        sync_row,
        budget_row,
        deployed_at=deployed_at,
        now=checked_at,
        timeout_expired=timeout_expired,
    )


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployed-at", required=True, help="ISO-8601 UTC deployment timestamp")
    parser.add_argument("--poll-interval", type=int, default=30, help="Seconds between polls")
    parser.add_argument("--timeout", type=int, default=900, help="Max wait seconds")
    args = parser.parse_args(argv)
    if args.poll_interval <= 0 or args.timeout < 0:
        raise ValueError("poll-interval must be > 0 and timeout >= 0")

    from psycopg import connect

    from scripts.operating_access import read_url, session_options

    deployed_at = _parse_iso(args.deployed_at)
    deadline = time.monotonic() + args.timeout
    url = read_url()
    options = session_options(30)
    while True:
        now = datetime.now(UTC)
        timeout_expired = time.monotonic() >= deadline
        with connect(url, options=options, autocommit=True) as connection:
            report = run_with_connection(
                connection,
                deployed_at=deployed_at,
                now=now,
                timeout_expired=timeout_expired,
            )
        if report["status"] == "PASS":
            sys.stdout.write(format_report_markdown(report) + "\n")
            return 0
        if report["status"] == "FAIL":
            sys.stdout.write(format_report_markdown(report) + "\n")
            timed_out = timeout_expired and report["checks"][0]["name"] == "mvp_sync_completed"
            return 2 if timed_out else 1
        if time.monotonic() >= deadline:
            sys.stdout.write(format_report_markdown(report) + "\n")
            return 2
        time.sleep(min(args.poll_interval, max(1, int(deadline - time.monotonic()))))


if __name__ == "__main__":
    raise SystemExit(main())
