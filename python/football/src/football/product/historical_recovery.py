"""One-time comprehensive historical recovery across MatchForge (#471).

The run orchestrates the existing owners of historical data; it adds no
writer of its own:

1. ``INVENTORY_BEFORE``: count and classify historical gaps (read-only).
2. ``PLAN``: the owners' own dry runs: history re-qualification in a rolled-back
   transaction, external settlement in audit-only mode, the due recovery work
   per provider, the same-event identity census (read-only) and the official
   history windows. The run proceeds only when every dry run completes. A plan
   made by an earlier dry run is made again when execution starts, so the run
   acts on, and compares against, the state it finds.
3. ``PROVIDER_HISTORY``: offer FotMob and PitchAPI the dates of unresolved
   recent fixtures that no successful sync of theirs ever covered (they were
   connected after those matches), through the routine ``fotmob-sync`` and
   ``pitchapi-sync`` owners, one day at a time.
4. ``IDENTITY_SAME_EVENT``: resolve the fixtures split by an unlinked team that
   ``fixture_same_event`` classifies AUTO_ELIGIBLE; every other cluster stays
   for review or a team-merge decision.
5. ``OFFICIAL_HISTORY``: read every runnable date-windowed official scope back
   over ``OFFICIAL_HISTORY_DAYS`` in page-safe windows and reconcile each window
   (``official_sources.acquire_windows``). Scheduled acquisition reads only the
   window around today, so earlier matches were never reconciled.
6. ``OFFICIAL_REPARSE``: re-extract and reconcile every runnable official
   scope's retained snapshots. Decisions are recorded; canonical writes stay
   behind the G1/G2 gates in ``official_sources.canonical_writes``.
7. ``REQUALIFY``: replay retained API-Football responses through reconciliation
   and qualification (``history_requalification``; checkpointed per snapshot).
8. ``RESULT_RECOVERY``: run result recovery pass after pass until no provider
   selects a date. Provider windows, quotas and per-fixture backoff stay with
   ``result_recovery``, so dates a provider cannot serve are not requested.
9. ``EXTERNAL_SETTLEMENT``: re-settle external predictions against recovered
   results (append-only settlement revisions).
10. ``INVENTORY_AFTER``: the same inventory, for the before/after comparison.

Each stage's summary is checkpointed in ``football.historical_recovery_runs``;
an interrupted run resumes at its first unfinished stage. An advisory lock keeps
one executor at a time, and a unique index lets exactly one run of a kind
complete: asking again reports that run and changes nothing.

The same ledger runs other programmes (``PROGRAMMES``). ``result-recovery-drain``
is the post-deployment programme a release operation declares when a change
lets result recovery reach fixtures it could not reach before (#492): it
measures, drains result recovery with the deployed providers, re-settles
external predictions and measures again, once per ``--kind``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

KIND = "COMPREHENSIVE_HISTORY_471"
STAGES = (
    "INVENTORY_BEFORE",
    "PLAN",
    "PROVIDER_HISTORY",
    "IDENTITY_SAME_EVENT",
    "OFFICIAL_HISTORY",
    "OFFICIAL_REPARSE",
    "REQUALIFY",
    "RESULT_RECOVERY",
    "EXTERNAL_SETTLEMENT",
    "INVENTORY_AFTER",
)
# pg_advisory_lock key: one executor of the historical recovery at a time.
LOCK_KEY = 471_000_471
MAX_RECOVERY_PASSES = 400
RECOVERY_DATES_PER_PASS = 8
OVERDUE_GRACE = "6 hours"
TOP_GROUPS = 25
# The current and the previous season of a league.
OFFICIAL_HISTORY_DAYS = 400
# Seasons a scope whose URL names its season is stepped back, and the time one
# run spends on a scope before leaving the rest to the next run (settled rounds
# are reused, so each run reaches further back).
OFFICIAL_HISTORY_SEASONS = 10
OFFICIAL_SEASON_BUDGET = timedelta(minutes=20)
_FIRST_EXECUTED = "PROVIDER_HISTORY"
KIND_PATTERN = r"[A-Z][A-Z0-9_]{0,99}"
# How far back an unresolved fixture's date is offered to a daily-match provider.
PROVIDER_HISTORY_DAYS = 90
PROVIDER_SYNCS = {"fotmob": "FOTMOB_SYNC", "pitchapi": "PITCHAPI_SYNC"}

_GAPS = {
    # Past fixtures that never reached a terminal status.
    "overdue_unresolved": f"""status IN ('SCHEDULED','LIVE','HALF_TIME')
        AND kickoff_at < statement_timestamp() - interval '{OVERDUE_GRACE}'""",
    # Postponed more than a week ago and never rescheduled or played.
    "stale_postponed": """status = 'POSTPONED'
        AND kickoff_at < statement_timestamp() - interval '7 days'""",
    "finished_without_score": "status = 'FINISHED' AND (home_score IS NULL OR away_score IS NULL)",
    # A finished result that never qualified into team history (forecast input).
    "finished_without_history": """status = 'FINISHED' AND NOT EXISTS (
        SELECT 1 FROM football.product_team_match_history h WHERE h.fixture_id = f.fixture_id)""",
    "finished_provisional_identity": "status = 'FINISHED' AND identity_status = 'PROVISIONAL'",
    "finished_unknown_score_basis": "status = 'FINISHED' AND result_score_basis IS NULL",
}


def gap_inventory(connection: Connection[Any]) -> dict[str, Any]:
    """Historical gaps, each with totals, date range and the largest competitions (read-only)."""
    inventory: dict[str, Any] = {"measured_at": datetime.now(UTC).isoformat(), "gaps": {}}
    with connection.cursor(row_factory=dict_row) as cursor:
        for name, predicate in _GAPS.items():
            totals = cursor.execute(
                f"""SELECT count(*) AS fixtures, min(kickoff_at) AS first, max(kickoff_at) AS last
                    FROM football.product_fixtures f WHERE {predicate}"""
            ).fetchone()
            groups = cursor.execute(
                # Competition rows carry one season label for every year, so the
                # kickoff year stands for the season.
                f"""SELECT c.name AS competition, c.country,
                           extract(year FROM f.kickoff_at)::int AS year, count(*) AS fixtures,
                           min(f.kickoff_at)::date AS first, max(f.kickoff_at)::date AS last
                    FROM football.product_fixtures f
                    JOIN football.product_competitions c USING (competition_id)
                    WHERE {predicate}
                    GROUP BY 1, 2, 3 ORDER BY 4 DESC, 1, 3 LIMIT {TOP_GROUPS}"""
            ).fetchall()
            assert totals is not None
            by_year = cursor.execute(
                f"""SELECT extract(year FROM kickoff_at)::int AS year, count(*) AS fixtures
                    FROM football.product_fixtures f WHERE {predicate} GROUP BY 1 ORDER BY 1"""
            ).fetchall()
            inventory["gaps"][name] = {
                "by_year": {str(row["year"]): row["fixtures"] for row in by_year},
                "fixtures": totals["fixtures"],
                "first": _iso(totals["first"]),
                "last": _iso(totals["last"]),
                "largest": [{key: _iso(value) for key, value in row.items()} for row in groups],
            }
        inventory["history_kickoff_date_only"] = _scalar(
            cursor,
            """SELECT count(*) AS n FROM football.product_team_match_history
               WHERE source_kickoff_precision <> 'EXACT'""",
        )
        inventory["recovery_state"] = cursor.execute(
            """SELECT provider_code, outcome, count(*) AS fixtures,
                      count(*) FILTER (WHERE next_check_at <= statement_timestamp()) AS due
               FROM football.product_result_recovery_state GROUP BY 1, 2 ORDER BY 1, 3 DESC"""
        ).fetchall()
        inventory["open_result_reviews"] = _scalar(
            cursor, "SELECT count(*) AS n FROM football.product_result_review_status WHERE open"
        )
        inventory["external_predictions"] = {
            "unsettled_pending": _scalar(
                cursor,
                """SELECT count(*) AS n FROM football.external_prediction_current_results
                   WHERE settlement_state = 'PENDING'""",
            ),
            "without_result": _scalar(
                cursor,
                """SELECT count(*) AS n FROM football.external_prediction_current c
                   WHERE NOT EXISTS (SELECT 1 FROM football.external_prediction_current_results r
                                     WHERE r.prediction_id = c.prediction_id)""",
            ),
        }
        inventory["official_decisions"] = cursor.execute(
            """SELECT outcome, count(*) AS decisions FROM football.official_result_decisions
               GROUP BY 1 ORDER BY 2 DESC"""
        ).fetchall()
        # Official finals that name no MatchForge fixture: matches MatchForge lacks
        # (or names differently). Distinct official matches, latest decision each.
        inventory["official_unmatched_matches"] = _scalar(
            cursor,
            """SELECT count(*) AS n FROM (
                 SELECT DISTINCT ON (publisher_code, scope_code, official_match_key) outcome
                   FROM football.official_result_decisions
                  ORDER BY publisher_code, scope_code, official_match_key, decided_at DESC) d
               WHERE outcome IN ('UNMATCHED','AMBIGUOUS')""",
        )
        inventory["official_sources"] = cursor.execute(
            """SELECT s.status, count(*) AS scopes,
                      count(*) FILTER (WHERE EXISTS (
                          SELECT 1 FROM football.official_source_snapshots n
                           WHERE (n.publisher_code, n.scope_code) = (s.publisher_code, s.scope_code)
                             AND n.results > 0)) AS with_results,
                      count(*) FILTER (WHERE EXISTS (
                          SELECT 1 FROM football.official_source_snapshots n
                           WHERE (n.publisher_code, n.scope_code)
                                 = (s.publisher_code, s.scope_code))) AS with_snapshots
                 FROM football.official_source_scopes s GROUP BY 1 ORDER BY 2 DESC"""
        ).fetchall()
    return inventory


def _scalar(cursor: Any, sql: str) -> int:
    row = cursor.execute(sql).fetchone()
    return int(row["n"]) if row else 0


def _iso(value: object) -> object:
    return value.isoformat() if hasattr(value, "isoformat") else value


# --- Owners -------------------------------------------------------------------


@dataclass
class Owners:
    """The existing owners each stage calls; replaced by fakes in tests."""

    requalify: Callable[[bool, Path], dict[str, Any]]
    settle: Callable[[Connection[Any], bool], dict[str, Any]]
    recover_pass: Callable[[Connection[Any]], dict[str, Any]]
    official_reparse: Callable[[Connection[Any]], dict[str, Any]]
    due_recovery: Callable[[Connection[Any]], dict[str, Any]] = field(
        default=lambda connection: _due_recovery(connection)
    )
    # (connection, apply) -> same-event census summary
    same_event: Callable[[Connection[Any], bool], dict[str, Any]] = field(
        default=lambda _connection, _apply: {"skipped": "not configured"}
    )
    # (connection, execute) -> the provider dates planned or synced
    provider_history: Callable[[Connection[Any], bool], dict[str, Any]] = field(
        default=lambda _connection, _execute: {"providers": {}}
    )
    # (connection, execute) -> the official history windows planned or read
    official_history: Callable[[Connection[Any], bool], dict[str, Any]] = field(
        default=lambda _connection, _execute: {"scopes": 0}
    )


def _due_recovery(connection: Connection[Any]) -> dict[str, Any]:
    rows = connection.execute(
        """SELECT provider_code, count(*) FROM football.product_result_recovery_state
           WHERE next_check_at <= statement_timestamp()
             AND outcome NOT IN ('RECOVERED','CORRECTED','VERIFIED_UNCHANGED')
           GROUP BY 1"""
    ).fetchall()
    return {str(provider): int(count) for provider, count in rows}


def default_owners(database_url: str, data_root: Path) -> Owners:
    """Bind the stages to MatchForge's existing historical-data owners."""
    import argparse

    from football.product import cli, history_requalification, official_sources
    from football.product.external_prediction_recovery import (
        SettlementScope,
        reconcile_external_predictions,
    )

    def requalify(dry_run: bool, checkpoint: Path) -> dict[str, Any]:
        state: dict[str, Any] = {}
        # A real run commits per snapshot and stops at its time limit; repeat until complete.
        for _attempt in range(1 if dry_run else 100):
            state = history_requalification.run(
                database_url, data_root, checkpoint, dry_run=dry_run, time_limit=30 * 60
            )
            if state.get("complete"):
                break
        return state

    def settle(connection: Connection[Any], audit_only: bool) -> dict[str, Any]:
        scope = SettlementScope(from_date=None, to_date=None, source=None)
        now = datetime.now(UTC)
        if audit_only:
            with connection.transaction(force_rollback=True):
                return dict(
                    reconcile_external_predictions(connection, now, audit_only=True, scope=scope)
                )
        return dict(reconcile_external_predictions(connection, now, scope=scope))

    def recover_pass(connection: Connection[Any]) -> dict[str, Any]:
        args = argparse.Namespace(
            limit=RECOVERY_DATES_PER_PASS,
            date=None,
            fixture_id=None,
            data_root=data_root,
            database_url=database_url,
        )
        return dict(cli._recover_results(connection, args))

    def official_reparse(connection: Connection[Any]) -> dict[str, Any]:
        scopes = connection.execute(
            """SELECT publisher_code, scope_code FROM football.official_source_scopes
               WHERE status IN ('ADMITTED','ENABLED','PAUSED') ORDER BY 1, 2"""
        ).fetchall()
        connection.commit()
        summary: dict[str, Any] = {"scopes": len(scopes), "results": {}}
        for publisher, scope in scopes:
            try:
                result = official_sources.reparse_scope(
                    connection, publisher, scope, data_root, run_id=None
                )
            except (ValueError, OSError) as error:
                result = {"error": str(error)[:300]}
            summary["results"][f"{publisher}/{scope}"] = {
                key: result.get(key)
                for key in ("snapshots", "extractions_created", "official_results", "error")
                if key in result
            }
        return summary

    return Owners(
        requalify,
        settle,
        recover_pass,
        official_reparse,
        same_event=lambda connection, apply: same_event(connection, data_root, apply=apply),
        official_history=lambda connection, execute: official_history_windows(
            connection, data_root, execute=execute
        ),
        provider_history=lambda connection, execute: provider_history(
            connection, database_url, data_root, execute=execute
        ),
    )


def provider_history_dates(connection: Connection[Any]) -> dict[str, list[date]]:
    """Per provider, the dates of unresolved recent fixtures its syncs never covered.

    A fixture is unresolved when it is overdue or finished without team history.
    A provider's coverage starts at the earliest date a successful sync of it read
    (a sync reads from its from_date up to the day it ran).
    """
    import os

    dates: dict[str, list[date]] = {}
    unresolved = f"({_GAPS['overdue_unresolved']}) OR ({_GAPS['finished_without_history']})"
    with connection.transaction():
        for provider, sync_type in PROVIDER_SYNCS.items():
            if os.environ.get(f"MATCHFORGE_{provider.upper()}_ENABLED") != "true":
                continue
            rows = connection.execute(
                f"""WITH covered AS (
                       SELECT min((parameters->>'from_date')::date) AS first
                         FROM football.product_sync_runs
                        WHERE sync_type=%s AND status='SUCCEEDED'
                          AND parameters ? 'from_date')
                    SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date AS day
                      FROM football.product_fixtures f, covered
                     WHERE f.kickoff_at >= statement_timestamp() - make_interval(days => %s)
                       AND ({unresolved})
                       AND (covered.first IS NULL
                            OR (f.kickoff_at AT TIME ZONE 'UTC')::date < covered.first)
                     ORDER BY 1""",
                (sync_type, PROVIDER_HISTORY_DAYS),
            ).fetchall()
            dates[provider] = [row[0] for row in rows]
    return dates


def provider_history(
    connection: Connection[Any], database_url: str, data_root: Path, *, execute: bool
) -> dict[str, Any]:
    """Plan, or run, the routine provider syncs for the dates they never covered."""
    import contextlib
    import io

    from football.product import cli

    planned = provider_history_dates(connection)
    summary: dict[str, Any] = {
        "providers": {p: [d.isoformat() for d in days] for p, days in planned.items()}
    }
    if not execute:
        return summary
    results: dict[str, dict[str, Any]] = {}
    for provider, days in planned.items():
        for day in days:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli.main(
                    [
                        "--database-url",
                        database_url,
                        f"{provider}-sync",
                        "--from-date",
                        day.isoformat(),
                        "--date",
                        day.isoformat(),
                        "--data-root",
                        str(data_root),
                    ]
                )
            try:
                result = json.loads(output.getvalue().strip().splitlines()[-1])
            except (IndexError, ValueError):
                result = {}
            results.setdefault(provider, {})[day.isoformat()] = {
                "exit": code,
                **{
                    key: result.get(key)
                    for key in ("status", "fixtures", "results", "matches", "errors")
                    if key in result
                },
            }
    return summary | {"results": results}


def same_event(connection: Connection[Any], data_root: Path, *, apply: bool) -> dict[str, Any]:
    """The same-event census (rolled back), or with ``apply`` its AUTO_ELIGIBLE resolutions."""
    from football.product import fixture_same_event

    report_dir = data_root / "history-recovery"
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    path = report_dir / f"same-event-{'apply' if apply else 'dry-run'}-{stamp}.jsonl"
    # Applying commits batch by batch (each under the identity locks); the dry run
    # is rolled back as a whole.
    with (
        path.open("x", encoding="utf-8") as output,
        nullcontext() if apply else connection.transaction(force_rollback=True),
    ):
        summary = fixture_same_event.census(
            connection, output, start=None, end=None, apply=apply, batch_size=200
        )
    return {
        key: summary.get(key)
        for key in ("classifications", "clusters", "member_rows_written", "mode")
    } | {"report": str(path.relative_to(data_root))}


def official_history_windows(
    connection: Connection[Any],
    data_root: Path,
    *,
    execute: bool,
    today: date | None = None,
    reader: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Plan, or read and reconcile, the history of every runnable date-windowed scope."""
    from football.product import official_source_repair, official_sources

    today = today or datetime.now(UTC).date()
    begin = today - timedelta(days=OFFICIAL_HISTORY_DAYS)
    with connection.transaction():
        rows = connection.execute(
            """SELECT publisher_code, scope_code, url FROM football.official_source_scopes
               WHERE status IN ('ADMITTED','ENABLED','PAUSED')
                 AND coalesce(acquisition_method, '') <> 'BROWSER' ORDER BY 1, 2"""
        ).fetchall()
    summary: dict[str, Any] = {
        "from": begin.isoformat(),
        "to": today.isoformat(),
        "scopes": 0,
        "not_windowed": [],
        "results": {},
    }
    summary["seasons"] = {}
    for publisher, scope, url in rows:
        key = f"{publisher}/{scope}"
        # A scope read round by round names its season in its route, not its URL.
        url = official_source_repair.season_route(publisher, scope, today) or url
        if official_source_repair.date_window(url) is None:
            summary["not_windowed"].append(key)
            if official_source_repair.previous_season(url) is not None:
                summary["seasons"][key] = _official_seasons(
                    connection, data_root, publisher, scope, url, execute=execute, reader=reader
                )
            continue
        summary["scopes"] += 1
        if not execute:
            days = (today - begin).days + 1
            summary["results"][key] = {"windows": -(-days // official_sources.MAX_WINDOW_DAYS)}
            continue
        try:
            result = official_sources.acquire_windows(
                connection,
                publisher,
                scope,
                data_root,
                begin=begin,
                end=today,
                run_id=None,
                scheduled=False,
                history=True,
                **({"reader": reader} if reader else {}),
            )
        except (ValueError, OSError) as error:
            # Each window is its own transaction; a failed scope leaves the others to run.
            result = {"status": "FAILED", "issue": str(error)[:300]}
        windows = result.get("windows") or []
        summary["results"][key] = {
            "status": result.get("status", "COMPLETED"),
            "issue": result.get("issue"),
            "windows": len(windows),
            "stored": sum(1 for item in windows if "snapshot_id" in item),
            "new_snapshots": sum(1 for item in windows if item.get("snapshot") == "NEW"),
            "fixtures": result.get("fixtures"),
            "results": result.get("results"),
            "outcomes": (result.get("official_results") or {}).get("outcomes"),
            "unread_windows": result.get("unread_windows"),
        }
    return summary


def _official_seasons(
    connection: Connection[Any],
    data_root: Path,
    publisher: str,
    scope: str,
    url: str,
    *,
    execute: bool,
    reader: Callable[[str], Any] | None,
) -> dict[str, Any]:
    """Read earlier seasons of a scope whose URL names its season, newest first.

    Stops at the first season the publisher no longer serves (no matches, not
    found) and after the per-run budget; each season is its own snapshot, so
    an unchanged season adds nothing.
    """
    from football.product import official_source_repair, official_sources

    seasons: list[str] = []
    earlier = official_source_repair.previous_season(url)
    while earlier is not None and len(seasons) < OFFICIAL_HISTORY_SEASONS:
        seasons.append(earlier)
        earlier = official_source_repair.previous_season(earlier)
    if not execute:
        return {"planned": len(seasons)}
    started = datetime.now(UTC)
    read: list[dict[str, Any]] = []
    stop = None
    for season_url in seasons:
        if datetime.now(UTC) - started > OFFICIAL_SEASON_BUDGET:
            stop = "BUDGET"
            break
        settled = connection.execute(
            """SELECT fixtures FROM football.official_source_snapshots
               WHERE publisher_code=%s AND scope_code=%s AND url=%s
                 AND fixtures > 0 AND results >= fixtures
               ORDER BY acquired_at DESC LIMIT 1""",
            (publisher, scope, season_url),
        ).fetchone()
        if settled is not None:
            # A past season whose every fixture has a result is not read again.
            read.append({"url": season_url, "status": "SETTLED", "fixtures": settled[0]})
            continue
        try:
            result = official_sources.acquire_season(
                connection,
                publisher,
                scope,
                data_root,
                season_url,
                **({"reader": reader} if reader else {}),
            )
        except (ValueError, OSError) as error:
            result = {"status": "FAILED", "issue": str(error)[:300]}
        read.append(
            {
                "url": season_url,
                "status": result.get("status", "COMPLETED"),
                "snapshot": result.get("snapshot"),
                "fixtures": result.get("fixtures"),
                "results": result.get("results"),
                "issue": result.get("issue"),
            }
        )
        if result.get("status") == "FAILED" or not result.get("fixtures"):
            stop = "SEASON_UNAVAILABLE"
            break
    return {"planned": len(seasons), "read": read, "stopped": stop}


# --- Run ----------------------------------------------------------------------


@dataclass(frozen=True)
class Programme:
    """A staged run in the ledger: its kind, stages and first writing stage."""

    kind: str
    stages: tuple[str, ...]
    first_executed: str
    # A programme that must leave no provider with a selectable date fails
    # its recovery stage (and resumes there) when the pass limit is reached.
    require_drained: bool = False


COMPREHENSIVE = Programme(KIND, STAGES, _FIRST_EXECUTED)
DRAIN_STAGES = ("INVENTORY_BEFORE", "RESULT_RECOVERY", "EXTERNAL_SETTLEMENT", "INVENTORY_AFTER")


def result_recovery_drain(kind: str) -> Programme:
    """Post-deployment result recovery with the deployed providers (#492)."""
    if not re.fullmatch(KIND_PATTERN, kind) or kind == KIND:
        raise ValueError(f"invalid recovery programme kind {kind!r}")
    return Programme(kind, DRAIN_STAGES, "RESULT_RECOVERY", require_drained=True)


PROGRAMMES: dict[str, Callable[[str], Programme]] = {
    "result-recovery-drain": result_recovery_drain,
}


def _run(connection: Connection[Any], kind: str = KIND) -> dict[str, Any] | None:
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """SELECT * FROM football.historical_recovery_runs WHERE kind=%s
               ORDER BY (status='COMPLETED') DESC, created_at DESC LIMIT 1""",
            (kind,),
        ).fetchone()


def _save(connection: Connection[Any], run_id: Any, **values: Any) -> None:
    assignments = ", ".join(f"{key}=%s" for key in values)
    connection.execute(
        f"""UPDATE football.historical_recovery_runs SET {assignments},
              updated_at=statement_timestamp() WHERE run_id=%s""",
        (*[Jsonb(v) if isinstance(v, dict) else v for v in values.values()], run_id),
    )
    connection.commit()


def recover(
    connection: Connection[Any],
    owners: Owners,
    data_root: Path,
    *,
    execute: bool,
    programme: Programme = COMPREHENSIVE,
) -> dict[str, Any]:
    """Plan (and with ``execute``, run or resume) one run of ``programme``.

    Every programme shares one advisory lock: their recovery stages drive the
    same providers, so one executor at a time.
    """
    if not connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:  # type: ignore[index]
        connection.commit()
        return {"status": "ALREADY_RUNNING"}
    connection.commit()
    try:
        return _recover(connection, owners, data_root, execute=execute, programme=programme)
    finally:
        connection.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        connection.commit()


def _recover(
    connection: Connection[Any],
    owners: Owners,
    data_root: Path,
    *,
    execute: bool,
    programme: Programme,
) -> dict[str, Any]:
    kind, stages_order, first = programme.kind, programme.stages, programme.first_executed
    run = _run(connection, kind)
    if run is not None and run["status"] == "COMPLETED":
        return {
            "status": "ALREADY_COMPLETED",
            "run_id": str(run["run_id"]),
            "finished_at": _iso(run["finished_at"]),
        }
    if run is None:
        created = connection.execute(
            "INSERT INTO football.historical_recovery_runs (kind, status) VALUES (%s,'PLANNED') "
            "RETURNING run_id",
            (kind,),
        ).fetchone()
        assert created is not None
        connection.commit()
        run = _run(connection, kind)
        assert run is not None
    run_id, stages = run["run_id"], dict(run["stages"] or {})
    if execute and run["status"] == "PLANNED":
        # The dry run's inventory and plan describe the state when it ran; the
        # executed run measures and plans again so its before/after compare
        # against the state it acts on.
        stages = {}
        _save(connection, run_id, stages=stages)
    for stage in stages_order:
        if (stages.get(stage) or {}).get("status") == "COMPLETED":
            continue
        if stage == first and not execute:
            planned = _run(connection, kind)
            assert planned is not None
            return {"status": "PLANNED", "run_id": str(run_id), "plan": planned["plan"]}
        executing = execute and stages_order.index(stage) >= stages_order.index(first)
        if executing and run["status"] != "RUNNING":
            _save(
                connection,
                run_id,
                status="RUNNING",
                started_at=run["started_at"] or datetime.now(UTC),
                error=None,
            )
            run["status"] = "RUNNING"
        stages[stage] = {"status": "RUNNING", "started_at": datetime.now(UTC).isoformat()}
        _save(connection, run_id, stages=stages)
        try:
            summary = _stage(stage, connection, owners, data_root, run_id)
            if programme.require_drained and stage == "RESULT_RECOVERY" and not summary["drained"]:
                raise RuntimeError("Result recovery reached its pass limit; resume continues it")
        except Exception as error:
            connection.rollback()
            stages[stage] |= {"status": "FAILED", "error": repr(error)[:500]}
            _save(connection, run_id, stages=stages, status="FAILED", error=repr(error)[:500])
            raise
        stages[stage] = stages[stage] | {
            "status": "COMPLETED",
            "finished_at": datetime.now(UTC).isoformat(),
            "summary": summary,
        }
        _save(connection, run_id, stages=stages)
    _save(connection, run_id, status="COMPLETED", finished_at=datetime.now(UTC))
    final = _run(connection, kind)
    assert final is not None
    return {"status": "COMPLETED", "run_id": str(run_id), "report": report(final)}


class PlanRefused(RuntimeError):
    """A dry run did not complete, so nothing is changed."""


def _stage(
    stage: str, connection: Connection[Any], owners: Owners, data_root: Path, run_id: Any
) -> dict[str, Any]:
    checkpoint = data_root / "history-recovery" / f"{run_id}-requalification.json"
    if stage == "INVENTORY_BEFORE":
        inventory = gap_inventory(connection)
        connection.commit()
        _save(connection, run_id, inventory_before=_json(inventory))
        return {"gaps": {k: v["fixtures"] for k, v in inventory["gaps"].items()}}
    if stage == "PLAN":
        plan = {
            "requalification": owners.requalify(True, checkpoint),
            "external_settlement": owners.settle(connection, True),
            "due_recovery": owners.due_recovery(connection),
            "provider_history": owners.provider_history(connection, False),
            "same_event": owners.same_event(connection, False),
            "official_history": owners.official_history(connection, False),
        }
        connection.commit()
        if not plan["requalification"].get("complete"):
            raise PlanRefused("The re-qualification dry run did not complete")
        _save(connection, run_id, plan=_json(plan))
        return {
            "due_recovery": plan["due_recovery"],
            "same_event": plan["same_event"].get("classifications"),
            "official_history_scopes": plan["official_history"].get("scopes"),
        }
    executed = {
        "PROVIDER_HISTORY": lambda: owners.provider_history(connection, True),
        "IDENTITY_SAME_EVENT": lambda: owners.same_event(connection, True),
        "OFFICIAL_HISTORY": lambda: owners.official_history(connection, True),
        "OFFICIAL_REPARSE": lambda: owners.official_reparse(connection),
    }
    if stage in executed:
        result = executed[stage]()
        connection.commit()
        return result
    if stage == "REQUALIFY":
        state = owners.requalify(False, checkpoint)
        if not state.get("complete"):
            raise RuntimeError("Re-qualification stopped before completing; resume continues it")
        return {
            key: state.get(key)
            for key in ("snapshots", "finished_rows", "qualified", "identity_conflicts")
        }
    if stage == "RESULT_RECOVERY":
        return _recovery_passes(connection, owners)
    if stage == "EXTERNAL_SETTLEMENT":
        result = owners.settle(connection, False)
        connection.commit()
        return {"counts": result.get("counts", {})}
    inventory = gap_inventory(connection)
    connection.commit()
    _save(connection, run_id, inventory_after=_json(inventory))
    return {"gaps": {k: v["fixtures"] for k, v in inventory["gaps"].items()}}


def _recovery_passes(connection: Connection[Any], owners: Owners) -> dict[str, Any]:
    """Result recovery until no provider selects a date (or every one defers)."""
    totals: dict[str, int] = {}
    passes, drained = 0, False
    for passes in range(1, MAX_RECOVERY_PASSES + 1):  # noqa: B007
        summary = owners.recover_pass(connection)
        connection.commit()
        providers = summary.get("providers") or {}
        selected = sum(
            int(item.get("selected_dates") or 0)
            for item in providers.values()
            if isinstance(item, Mapping)
        )
        for key in ("recovered", "corrected", "verified_unchanged", "unresolved"):
            totals[key] = totals.get(key, 0) + int(summary.get(key) or 0)
        if selected == 0:
            errors = summary.get("errors") or {}
            if errors:
                routes = ", ".join(sorted(errors))
                raise RuntimeError(f"Result recovery could not verify provider routes {routes}")
            drained = True
            break
    return {"passes": passes, "drained": drained, **totals}


def _json(value: Any) -> dict[str, Any]:
    return dict(json.loads(json.dumps(value, default=str)))


def report(run: Mapping[str, Any]) -> dict[str, Any]:
    """Before/after gap counts and stage summaries of a run."""
    before = (run.get("inventory_before") or {}).get("gaps", {})
    after = (run.get("inventory_after") or {}).get("gaps", {})
    return {
        "run_id": str(run["run_id"]),
        "status": run["status"],
        "gaps": {
            name: {
                "before": before.get(name, {}).get("fixtures"),
                "after": after.get(name, {}).get("fixtures"),
            }
            for name in _GAPS
        },
        "stages": {
            name: {"status": item.get("status"), "summary": item.get("summary")}
            for name, item in (run.get("stages") or {}).items()
        },
    }
