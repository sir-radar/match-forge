"""Resolution Center overview: authoritative counts and prioritized next actions.

Every number comes from the same owners as the tabs. Each section has its own
read-only transaction. The overview reports slow or failing sections as
unavailable while returning the completed counts.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Any

import psycopg
from psycopg import Connection

from football.product.resolution_cases import fixture_cases, identity_cases
from football.product.resolution_dispositions import terminal_counts, with_dispositions
from football.product.resolution_errors import classify
from football.product.resolution_external import EXTERNAL_CASES
from football.product.resolution_migration import migration_page
from football.product.resolution_recurrence import recurrence_metrics
from football.product.resolution_results import RESULT_CASES
from football.product.result_recovery import RECOVERY_PROVIDERS

EMPTY = {"provider": "", "status": "", "kind": "", "q": "", "case_key": ""}
# Leave room below the 25s API deadline for bridge startup and response handling.
SECTION_TIMEOUT_SECONDS = 15
# Work already running at the response deadline can finish on this pool. Reuse it
# across requests so repeated reads cannot start unbounded file scans or queries.
OVERVIEW_EXECUTOR = ThreadPoolExecutor(max_workers=10, thread_name_prefix="resolution-overview")
# The last value each section answered with in this serving process, with when it
# was read. A section that fails or is slow shows that value, labelled stale,
# rather than nothing (V3 R13 bounded last-good sections).
LAST_GOOD: dict[str, tuple[Any, str]] = {}
LAST_GOOD_LOCK = Lock()


def status_counts(connection: Connection[Any], cte: str, closed: bool = False) -> dict[str, int]:
    """Counts per status of the open cases; ``closed`` also counts closed records."""
    params = {**EMPTY, "closed": closed, "recovery_providers": list(RECOVERY_PROVIDERS)}
    rows = connection.execute(
        with_dispositions(connection, cte) + "SELECT status,count(*) FROM filtered GROUP BY status",
        params,
    ).fetchall()
    return {status: count for status, count in rows}


def work_counts(connection: Connection[Any]) -> dict[str, int]:
    tables = [
        table
        for table in (
            "resolution_recovery_work",
            "resolution_file_recovery_work",
            "resolution_parity_work",
            "resolution_stage_work",
        )
        if connection.execute("SELECT to_regclass(%s)", ("football." + table,)).fetchone()
        != (None,)
    ]
    owned = " UNION ALL ".join(f"SELECT work_id FROM football.{table}" for table in tables)
    row = connection.execute(
        f"""SELECT
            (SELECT count(*) FROM ({owned}) b JOIN football.work_items w USING(work_id)
             WHERE w.state IN ('PENDING','RUNNING','RETRY_WAIT')),
            (SELECT count(*) FROM ({owned}) b JOIN football.work_items w USING(work_id)
             WHERE w.state IN ('BLOCKED','FAILED')),
            (SELECT count(*) FROM football.product_sync_run_lane_claims lane
             JOIN football.product_sync_runs r USING(run_id)
             WHERE lane.lane='RESULT_RECOVERY' AND r.sync_type='RESULT_RECOVERY'),
            (SELECT count(*) FROM football.product_forecast_refresh_work
             WHERE generation>completed_generation),
            (SELECT count(*) FROM football.product_report_refresh_work
             WHERE generation>completed_generation),
            (SELECT count(*) FROM football.external_prediction_refresh_work
             WHERE generation>completed_generation),
            (SELECT count(*) FROM football.product_result_recovery_state
             WHERE outcome IN ('RECOVERED','CORRECTED'))"""
        if owned
        else "SELECT 0,0,0,0,0,0,0"
    ).fetchone()
    assert row is not None
    keys = (
        "resolution_work_active",
        "resolution_work_blocked",
        "result_recovery_runs_active",
        "forecast_refresh_pending",
        "report_refresh_pending",
        "external_refresh_pending",
        "results_recovered",
    )
    return dict(zip(keys, row, strict=True))


def quarantined_counts(connection: Connection[Any]) -> dict[str, Any]:
    """Counts of intentionally quarantined records from SUSPENDED providers (e.g. OpenFootball)."""
    has_admission = connection.execute(
        "SELECT to_regclass('football.provider_admission_current') IS NOT NULL"
    ).fetchone()
    if not (has_admission and has_admission[0]):
        return {"total": 0, "result_quarantines": 0, "fixture_quarantines": 0, "providers": []}
    providers = [
        row[0]
        for row in connection.execute(
            """SELECT DISTINCT provider_code FROM football.provider_admission_current
               WHERE kind='TRUST' AND scope_kind='PROVIDER' AND state='SUSPENDED'
               ORDER BY provider_code"""
        ).fetchall()
    ]
    if not providers:
        return {"total": 0, "result_quarantines": 0, "fixture_quarantines": 0, "providers": []}
    has_rq = connection.execute(
        "SELECT to_regclass('football.product_result_quarantines') IS NOT NULL"
    ).fetchone()
    result_holds = 0
    if has_rq and has_rq[0]:
        row = connection.execute(
            """SELECT count(DISTINCT q.quarantine_id)
               FROM football.product_result_quarantines q
               JOIN football.match_provider_mappings m
                 ON m.match_id=q.fixture_id AND m.valid_to IS NULL
               JOIN football.providers p ON p.id=m.provider_id
               WHERE q.released_at IS NULL AND p.code = ANY(%s)""",
            (providers,),
        ).fetchone()
        result_holds = int(row[0]) if row else 0
    row_fix = connection.execute(
        """SELECT count(DISTINCT f.fixture_id)
           FROM football.product_fixtures f
           LEFT JOIN football.fixture_identity_resolutions r
             ON r.member_fixture_id=f.fixture_id AND r.active
           JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id AND m.valid_to IS NULL
           JOIN football.providers p ON p.id=m.provider_id
           WHERE p.code = ANY(%s)
             AND (f.identity_status='QUARANTINED'
                  OR r.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                             'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED'))""",
        (providers,),
    ).fetchone()
    fixture_holds = int(row_fix[0]) if row_fix else 0
    return {
        "total": result_holds + fixture_holds,
        "result_quarantines": result_holds,
        "fixture_quarantines": fixture_holds,
        "providers": providers,
    }


def missing_counts(connection: Connection[Any], root: Path) -> dict[str, int]:
    from football.product.resolution_data import missing_cases

    items = missing_cases(connection, root)
    kinds: dict[str, int] = {}
    for item in items:
        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
    return {"total": len(items), **kinds}


def migration_counts(connection: Connection[Any], repo: Path) -> dict[str, Any]:
    parity = migration_page(repo, "parity", {"page": 1, "page_size": 100}, connection)
    cutover = migration_page(repo, "cutover", {"page": 1, "page_size": 100}, connection)
    return {
        "parity": parity["counts"],
        "cutover": cutover["counts"],
        "production_cutover": parity.get("production_cutover"),
        "blockers": len(parity.get("blockers") or []),
    }


def section(
    connect: Callable[[], Connection[Any]], read: Callable[[Connection[Any]], Any]
) -> tuple[Any, dict[str, Any] | None]:
    try:
        with connect() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            connection.execute(f"SET LOCAL statement_timeout='{SECTION_TIMEOUT_SECONDS}s'")
            return read(connection), None
    except (psycopg.Error, ValueError, OSError) as error:
        failure, _ = classify(error)
        return None, {k: failure[k] for k in ("code", "error", "retryable")}


def _remember(name: str, future: Future[tuple[Any, Any]], *, generated: str) -> None:
    if future.cancelled() or future.exception() is not None:
        return
    value, error = future.result()
    with LAST_GOOD_LOCK:
        if error is None and (name not in LAST_GOOD or LAST_GOOD[name][1] < generated):
            LAST_GOOD[name] = (value, generated)


def overview(connect: Callable[[], Connection[Any]], repo: Path, root: Path) -> dict[str, Any]:
    """Read each section concurrently on its own read-only connection."""
    reads: dict[str, Callable[[Connection[Any]], Any]] = {
        # Identity also counts VERIFIED mappings for the "Verified" category.
        "identity": lambda c: status_counts(c, identity_cases(c), closed=True),
        "fixtures": lambda c: status_counts(c, fixture_cases(c)),
        "external": lambda c: status_counts(c, EXTERNAL_CASES),
        "results": lambda c: status_counts(c, RESULT_CASES),
        "missing": lambda c: missing_counts(c, root),
        "work": work_counts,
        "migration": lambda c: migration_counts(c, repo),
        "terminal": terminal_counts,
        "quarantined": quarantined_counts,
        "recurrence": recurrence_metrics,
    }
    generated = datetime.now(UTC).isoformat()
    futures = {
        OVERVIEW_EXECUTOR.submit(section, connect, read): name for name, read in reads.items()
    }
    done, pending = wait(futures, timeout=SECTION_TIMEOUT_SECONDS)
    for future in pending:
        if not future.cancel():
            # Already running: keep its answer as the section's last good value.
            future.add_done_callback(partial(_remember, futures[future], generated=generated))
    sections: dict[str, Any] = {}
    errors: dict[str, Any] = {}
    stale: dict[str, Any] = {}
    for future, name in futures.items():
        if future not in done:
            error: dict[str, Any] | None = {
                "code": "timeout",
                "error": "This overview section did not finish in time. Retry to check again.",
                "retryable": True,
            }
        else:
            value, error = future.result()
        with LAST_GOOD_LOCK:
            if error is None:
                sections[name] = value
                if name not in LAST_GOOD or LAST_GOOD[name][1] < generated:
                    LAST_GOOD[name] = (value, generated)
            elif name in LAST_GOOD:
                sections[name], checked_at = LAST_GOOD[name]
                stale[name] = {"checked_at": checked_at, **error}
            else:
                errors[name] = error
    return {
        "generated_at": generated,
        "scope": "ALL_CURRENT_CASES; each section is read in its own snapshot at generated_at",
        "sections": sections,
        "errors": errors,
        "stale": stale,
        "categories": categories(sections),
        "priorities": priorities(sections),
        "recurrence": sections.get("recurrence"),
    }


def total(counts: dict[str, int] | None, *statuses: str) -> int:
    return sum((counts or {}).get(status, 0) for status in statuses)


def categories(s: dict[str, Any]) -> list[dict[str, Any]]:
    identity, fixtures = s.get("identity"), s.get("fixtures")
    external, results = s.get("external"), s.get("results")
    work, missing, migration = s.get("work"), s.get("missing"), s.get("migration")
    terminal, quarantined = s.get("terminal"), s.get("quarantined")

    def known(*names: str) -> bool:
        return all(name in s for name in names)

    rows = [
        (
            "needs_attention",
            "Needs attention",
            known("identity", "fixtures", "external", "results"),
            total(identity, "NEEDS_REVIEW", "CONTRADICTORY", "UNRESOLVED")
            + total(fixtures, "CONTRADICTORY", "REVIEW_REQUIRED", "NEEDS_REVIEW")
            + total(external, "NEEDS_REVIEW", "UNMATCHED")
            + total(results, "NEEDS_ADMIN_REVIEW"),
            "Open identity, fixture, prediction and disputed-result cases.",
        ),
        (
            "ready_for_review",
            "Proposed matches ready for review",
            known("identity"),
            total(identity, "NEEDS_REVIEW"),
            "Mappings with retained admission evidence awaiting an owner decision.",
        ),
        (
            "awaiting_evidence",
            "Awaiting evidence",
            known("identity"),
            total(identity, "BLOCKED"),
            "Mappings blocked until provider evidence proves them.",
        ),
        (
            "recoverable",
            "Missing results due and files to check",
            known("results", "missing"),
            total(results, "NOT_YET_CHECKED", "RECHECK_DUE") + (missing or {}).get("total", 0),
            "Missing results due for a provider check, and unavailable registered files.",
        ),
        (
            "in_progress",
            "Recovery running or queued",
            known("work"),
            (work or {}).get("resolution_work_active", 0)
            + (work or {}).get("result_recovery_runs_active", 0),
            "Approved recovery work and result-recovery runs not yet finished.",
        ),
        (
            "awaiting_downstream",
            "Pending downstream refreshes",
            known("work"),
            sum(
                (work or {}).get(name, 0)
                for name in (
                    "forecast_refresh_pending",
                    "report_refresh_pending",
                    "external_refresh_pending",
                )
            ),
            "Pending forecast, report and settlement queues across MatchForge.",
        ),
        (
            "verified",
            "Verified",
            known("identity", "work"),
            total(identity, "VERIFIED") + (work or {}).get("results_recovered", 0),
            "Verified mappings and recovered or corrected results.",
        ),
        (
            "unresolvable",
            "Blocked with known reasons",
            known("fixtures", "results", "migration"),
            total(fixtures, "BLOCKED")
            + total(
                results,
                "CAPABILITY_UNSUPPORTED",
                "GENUINELY_UNAVAILABLE",
                "PROVIDER_WINDOW_EXPIRED",
                "RESULT_CONFLICT",
                "EVIDENCE_UNQUALIFIED",
            )
            + total((migration or {}).get("cutover"), "BLOCKED"),
            "Cases that cannot progress until a named blocker is cleared.",
        ),
        (
            "terminal",
            "Closed by terminal disposition",
            known("terminal"),
            total(terminal, "TERMINAL_REJECTED", "TERMINAL_IRRECOVERABLE", "DELETED"),
            "Cases a registered rule closed as invalid, irrecoverable or deleted, each with a "
            "reconstruction receipt. They are listed in History and reopen on new evidence.",
        ),
        (
            "quarantined",
            "Quarantined (excluded)",
            known("quarantined"),
            (quarantined or {}).get("total", 0),
            "Intentionally quarantined records from suspended providers (e.g. OpenFootball). "
            "Preserved for integrity and excluded from actionable counts.",
        ),
    ]
    return [
        {"key": key, "label": label, "count": count if ok else None, "description": text}
        for key, label, ok, count, text in rows
    ]


# Priorities the system resolves without the owner: a scheduled reconciler or recovery
# reassesses them when evidence or a dependency changes. Every other priority needs an
# owner decision and is listed first in the Resolution Center decision inbox.
AUTOMATIC = frozenset(
    {
        ("fixtures", "BLOCKED"),
        ("fixtures", "NEEDS_REVIEW"),
        ("identity", "BLOCKED"),
        ("results", "NOT_YET_CHECKED"),
        ("results", "RECHECK_DUE"),
        ("results", "IDENTITY_NOT_VERIFIED"),
        ("external", "UNMATCHED"),
    }
)


def priorities(s: dict[str, Any]) -> list[dict[str, Any]]:
    identity, fixtures = s.get("identity"), s.get("fixtures")
    results, missing = s.get("results"), s.get("missing")
    external, migration = s.get("external"), s.get("migration")
    candidates = [
        (
            1,
            "fixtures",
            {"status": "BLOCKED"},
            total(fixtures, "BLOCKED"),
            "Quarantined fixtures",
            "Inspect history qualification",
            (
                "Kept out of history and forecasts. Team identity reconciliation (Releases, "
                "v3-r08-id-"
                "team-reconciliation) re-checks them after each merge; a paused operation stops it."
            ),
        ),
        (
            1,
            "identity",
            {"status": "CONTRADICTORY"},
            total(identity, "CONTRADICTORY"),
            "Conflicting mappings",
            "Review conflicting mapping",
            "A provider entity points at more than one canonical identity.",
        ),
        (
            1,
            "results",
            {"status": "NEEDS_ADMIN_REVIEW"},
            total(results, "NEEDS_ADMIN_REVIEW"),
            "Disputed official results",
            "Review disputed result",
            "Sources contradict a served result; automatic correction waits for a decision.",
        ),
        (
            1,
            "results",
            {"status": "RESULT_CONFLICT"},
            total(results, "RESULT_CONFLICT"),
            "Conflicting scores",
            "Review conflicting scores",
            "Providers disagree on a final result.",
        ),
        (
            1,
            "missing",
            {},
            (missing or {}).get("total", 0),
            "Unavailable source files",
            "Review unavailable file",
            "Registered evidence cannot be read, so dependent data cannot be re-verified.",
        ),
        (
            2,
            "identity",
            {"status": "NEEDS_REVIEW"},
            total(identity, "NEEDS_REVIEW"),
            "Proposed matches",
            "Review proposed match",
            "Retained admission evidence proposes these mappings.",
        ),
        (
            2,
            "results",
            {"status": "NOT_YET_CHECKED"},
            total(results, "NOT_YET_CHECKED"),
            "Missing results never checked",
            "Recover missing result",
            "A verified fixture has an authorized provider route but was never checked.",
        ),
        (
            2,
            "results",
            {"status": "RECHECK_DUE"},
            total(results, "RECHECK_DUE"),
            "Missing results due for recheck",
            "Recover missing result",
            "The provider's retry window has passed.",
        ),
        (
            3,
            "fixtures",
            {"status": "REVIEW_REQUIRED"},
            total(fixtures, "REVIEW_REQUIRED"),
            "Provider fixtures awaiting identity review",
            "Review provider fixture match",
            "Grouped by provider and reason in Fixture Review.",
        ),
        (
            1,
            "fixtures",
            {"status": "CONTRADICTORY"},
            total(fixtures, "CONTRADICTORY"),
            "Conflicting provider fixtures",
            "Review conflicting provider fixture",
            "A provider fixture contradicts the canonical fixture it was matched to.",
        ),
        (
            3,
            "fixtures",
            {"status": "NEEDS_REVIEW"},
            total(fixtures, "NEEDS_REVIEW"),
            "Fixtures with provisional identity",
            "Review fixture identity",
            (
                "Waiting for a verified provider mapping: Soccerway backfill and team identity "
                "reconciliation verify them; most are FotMob-only copies of split teams."
            ),
        ),
        (
            3,
            "results",
            {"status": "IDENTITY_NOT_VERIFIED"},
            total(results, "IDENTITY_NOT_VERIFIED"),
            "Results blocked by identity",
            "Verify fixture identity first",
            "Result recovery starts on its own once the fixture identity is verified.",
        ),
        (
            4,
            "identity",
            {"status": "BLOCKED"},
            total(identity, "BLOCKED"),
            "Mappings awaiting provider evidence",
            "Find missing provider evidence",
            (
                "No retained source proves these mappings yet; the next acquisition of the "
                "provider "
                "re-checks them."
            ),
        ),
        (
            4,
            "external",
            {"status": "NEEDS_REVIEW"},
            total(external, "NEEDS_REVIEW"),
            "External predictions awaiting fixture review",
            "Review prediction fixture",
            "Settlement waits for an association; internal forecasts are not required.",
        ),
        (
            4,
            "external",
            {"status": "UNMATCHED"},
            total(external, "UNMATCHED"),
            "External predictions with no fixture found",
            "Re-run fixture matching",
            (
                "No recorded fixture fits yet; the nightly external reconciliation re-matches them "
                "after fixtures or identities change."
            ),
        ),
        (
            5,
            "parity",
            {},
            total((migration or {}).get("parity"), "BLOCKED", "FAIL", "NOT_RUN"),
            "Parity checks not passed",
            "Inspect migration blocker",
            "Cutover stays blocked until full production-scope parity and owner acceptance.",
        ),
    ]
    return [
        {
            "priority": rank,
            "tab": tab,
            "filters": filters,
            "count": count,
            "title": title,
            "action": label,
            "why": why,
            "decision": "AUTOMATIC" if (tab, filters.get("status")) in AUTOMATIC else "OWNER",
        }
        # Stable sort: priority first, then the order listed above.
        for rank, tab, filters, count, title, label, why in sorted(candidates, key=lambda c: c[0])
        if count
    ]
