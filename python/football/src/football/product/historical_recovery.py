"""One-time comprehensive historical recovery across MatchForge (#471).

The run orchestrates the existing owners of historical data; it adds no
writer of its own:

1. ``INVENTORY_BEFORE``: count and classify historical gaps (read-only).
2. ``PLAN``: the owners' own dry runs: history re-qualification in a rolled-back
   transaction, external settlement in audit-only mode, and the due recovery
   work per provider. The run proceeds only when every dry run completes.
3. ``OFFICIAL_REPARSE``: re-extract and reconcile every runnable official
   scope's retained snapshots. Decisions are recorded; canonical writes stay
   behind the G1/G2 gates in ``official_sources.canonical_writes``.
4. ``REQUALIFY``: replay retained API-Football responses through reconciliation
   and qualification (``history_requalification``; checkpointed per snapshot).
5. ``RESULT_RECOVERY``: run result recovery pass after pass until no provider
   selects a date. Provider windows, quotas and per-fixture backoff stay with
   ``result_recovery``, so dates a provider cannot serve are not requested.
6. ``EXTERNAL_SETTLEMENT``: re-settle external predictions against recovered
   results (append-only settlement revisions).
7. ``INVENTORY_AFTER``: the same inventory, for the before/after comparison.

Each stage's summary is checkpointed in ``football.historical_recovery_runs``;
an interrupted run resumes at its first unfinished stage. An advisory lock keeps
one executor at a time, and a unique index lets exactly one run of a kind
complete: asking again reports that run and changes nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

KIND = "COMPREHENSIVE_HISTORY_471"
STAGES = (
    "INVENTORY_BEFORE",
    "PLAN",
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
                f"""SELECT c.name AS competition, c.season_label AS season, count(*) AS fixtures,
                           min(f.kickoff_at)::date AS first, max(f.kickoff_at)::date AS last
                    FROM football.product_fixtures f
                    JOIN football.product_competitions c USING (competition_id)
                    WHERE {predicate}
                    GROUP BY 1, 2 ORDER BY 3 DESC, 1 LIMIT {TOP_GROUPS}"""
            ).fetchall()
            assert totals is not None
            inventory["gaps"][name] = {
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

    return Owners(requalify, settle, recover_pass, official_reparse)


# --- Run ----------------------------------------------------------------------


def _run(connection: Connection[Any]) -> dict[str, Any] | None:
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """SELECT * FROM football.historical_recovery_runs WHERE kind=%s
               ORDER BY (status='COMPLETED') DESC, created_at DESC LIMIT 1""",
            (KIND,),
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
    connection: Connection[Any], owners: Owners, data_root: Path, *, execute: bool
) -> dict[str, Any]:
    """Plan (and with ``execute``, run or resume) the one-time historical recovery."""
    if not connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:  # type: ignore[index]
        connection.commit()
        return {"status": "ALREADY_RUNNING"}
    connection.commit()
    try:
        return _recover(connection, owners, data_root, execute=execute)
    finally:
        connection.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        connection.commit()


def _recover(
    connection: Connection[Any], owners: Owners, data_root: Path, *, execute: bool
) -> dict[str, Any]:
    run = _run(connection)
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
            (KIND,),
        ).fetchone()
        assert created is not None
        connection.commit()
        run = _run(connection)
        assert run is not None
    run_id, stages = run["run_id"], dict(run["stages"] or {})
    for stage in STAGES:
        if (stages.get(stage) or {}).get("status") == "COMPLETED":
            continue
        if stage == "OFFICIAL_REPARSE" and not execute:
            return {"status": "PLANNED", "run_id": str(run_id), "plan": _run(connection)["plan"]}  # type: ignore[index]
        executing = execute and STAGES.index(stage) >= STAGES.index("OFFICIAL_REPARSE")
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
    final = _run(connection)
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
        }
        connection.commit()
        if not plan["requalification"].get("complete"):
            raise PlanRefused("The re-qualification dry run did not complete")
        _save(connection, run_id, plan=_json(plan))
        return {"due_recovery": plan["due_recovery"]}
    if stage == "OFFICIAL_REPARSE":
        return owners.official_reparse(connection)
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
    passes = 0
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
            break
    return {"passes": passes, **totals}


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
