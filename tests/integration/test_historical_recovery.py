"""One-time historical recovery: plan, checkpointed execution, resume and no repeat."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
import pytest
from football.product import historical_recovery as recovery


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    def clear(conn: psycopg.Connection[Any]) -> None:
        # Completed runs are permanent records; only this disposable test database
        # bypasses that guard to start each test from an empty ledger.
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("DELETE FROM football.historical_recovery_runs")
        conn.commit()

    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        clear(conn)
        yield conn
        conn.rollback()
        clear(conn)


class _Owners:
    def __init__(self, *, recovery_failures: int = 0, dry_run_complete: bool = True) -> None:
        self.calls: list[str] = []
        self.recovery_failures = recovery_failures
        self.dry_run_complete = dry_run_complete
        self.passes = 0

    def requalify(self, dry_run: bool, _checkpoint: Path) -> dict[str, Any]:
        self.calls.append("requalify:dry" if dry_run else "requalify")
        return {"complete": self.dry_run_complete or not dry_run, "qualified": 3}

    def settle(self, _connection: Any, audit_only: bool) -> dict[str, Any]:
        self.calls.append("settle:audit" if audit_only else "settle")
        return {"counts": {"SETTLED": 2}}

    def recover_pass(self, _connection: Any) -> dict[str, Any]:
        self.calls.append("recover")
        if self.recovery_failures:
            self.recovery_failures -= 1
            raise RuntimeError("provider outage")
        self.passes += 1
        selected = 1 if self.passes < 3 else 0
        return {"recovered": selected, "providers": {"fotmob": {"selected_dates": selected}}}

    def official_reparse(self, _connection: Any) -> dict[str, Any]:
        self.calls.append("official")
        return {"scopes": 0, "results": {}}

    def same_event(self, _connection: Any, apply: bool) -> dict[str, Any]:
        self.calls.append("same_event" if apply else "same_event:dry")
        return {"classifications": {"AUTO_ELIGIBLE": 1}}

    def official_history(self, _connection: Any, execute: bool) -> dict[str, Any]:
        self.calls.append("history" if execute else "history:plan")
        return {"scopes": 1}

    def bind(self) -> recovery.Owners:
        return recovery.Owners(
            self.requalify,
            self.settle,
            self.recover_pass,
            self.official_reparse,
            due_recovery=lambda _c: {},
            same_event=self.same_event,
            official_history=self.official_history,
        )


def test_planning_runs_only_dry_runs_and_changes_nothing(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    owners = _Owners()
    result = recovery.recover(connection, owners.bind(), tmp_path, execute=False)
    assert result["status"] == "PLANNED"
    assert owners.calls == ["requalify:dry", "settle:audit", "same_event:dry", "history:plan"]
    run = recovery._run(connection)
    assert run is not None and run["status"] == "PLANNED"
    assert set(run["stages"]) == {"INVENTORY_BEFORE", "PLAN"}
    assert set(run["inventory_before"]["gaps"]) == set(recovery._GAPS)
    planned_at = run["stages"]["INVENTORY_BEFORE"]["started_at"]

    # Executing measures and plans again: the before inventory is the state it acts on.
    owners.calls.clear()
    done = recovery.recover(connection, owners.bind(), tmp_path, execute=True)
    assert done["status"] == "COMPLETED"
    assert owners.calls[:6] == [
        "requalify:dry",
        "settle:audit",
        "same_event:dry",
        "history:plan",
        "same_event",
        "history",
    ]
    final = recovery._run(connection)
    assert final is not None
    assert final["stages"]["INVENTORY_BEFORE"]["started_at"] != planned_at
    assert set(final["stages"]) == set(recovery.STAGES)


def test_an_interrupted_run_resumes_at_its_unfinished_stage_and_never_repeats(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    owners = _Owners(recovery_failures=1)
    with pytest.raises(RuntimeError, match="provider outage"):
        recovery.recover(connection, owners.bind(), tmp_path, execute=True)
    failed = recovery._run(connection)
    assert failed is not None and failed["status"] == "FAILED"
    assert failed["stages"]["OFFICIAL_REPARSE"]["status"] == "COMPLETED"
    assert failed["stages"]["RESULT_RECOVERY"]["status"] == "FAILED"

    owners.calls.clear()
    done = recovery.recover(connection, owners.bind(), tmp_path, execute=True)
    assert done["status"] == "COMPLETED"
    # Completed stages are not repeated; recovery runs until no provider selects a date.
    assert owners.calls == ["recover", "recover", "recover", "settle"]
    stages = done["report"]["stages"]
    assert stages["RESULT_RECOVERY"]["summary"] == {
        "passes": 3,
        "drained": True,
        "recovered": 2,
        "corrected": 0,
        "verified_unchanged": 0,
        "unresolved": 0,
    }
    assert set(done["report"]["gaps"]) == set(recovery._GAPS)

    owners.calls.clear()
    again = recovery.recover(connection, owners.bind(), tmp_path, execute=True)
    assert again["status"] == "ALREADY_COMPLETED" and owners.calls == []
    # The database allows one completed comprehensive run.
    with pytest.raises(psycopg.errors.UniqueViolation):
        connection.execute(
            """INSERT INTO football.historical_recovery_runs
               (kind, status, finished_at, inventory_after) VALUES (%s,'COMPLETED',now(),'{}')""",
            (recovery.KIND,),
        )
    connection.rollback()


def test_a_dry_run_that_does_not_complete_refuses_the_plan(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    owners = _Owners(dry_run_complete=False)
    with pytest.raises(recovery.PlanRefused):
        recovery.recover(connection, owners.bind(), tmp_path, execute=True)
    assert "official" not in owners.calls and "recover" not in owners.calls


def test_only_one_executor_runs_at_a_time(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (recovery.LOCK_KEY,))
        result = recovery.recover(connection, _Owners().bind(), tmp_path, execute=True)
    assert result == {"status": "ALREADY_RUNNING"}


def test_provider_history_offers_only_dates_no_successful_sync_covered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.integration.test_official_sources import _seed

    monkeypatch.setenv("MATCHFORGE_FOTMOB_ENABLED", "true")
    monkeypatch.delenv("MATCHFORGE_PITCHAPI_ENABLED", raising=False)
    with (
        psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn,
        conn.transaction(force_rollback=True),
    ):
        _seed(conn)
        # Three overdue fixtures: 20, 10 and 3 days ago.
        conn.execute(
            """UPDATE football.product_fixtures f SET kickoff_at = statement_timestamp()
                 - make_interval(days => d.n)
               FROM (SELECT fixture_id, (ARRAY[20, 10, 3])[row_number() OVER
                       (ORDER BY fixture_id)] AS n FROM football.product_fixtures
                     WHERE kickoff_at = '2030-08-01T15:00Z') d
               WHERE f.fixture_id = d.fixture_id"""
        )
        # Sync-run rows are written in a transaction of their own.
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as runs:
            runs.execute(
                """INSERT INTO football.product_sync_runs
                   (sync_type, status, requested_at, started_at, finished_at, parameters)
                   VALUES ('FOTMOB_SYNC','SUCCEEDED',now(),now(),now(),
                           jsonb_build_object('from_date', (current_date - 12)::text))"""
            )
        dates = recovery.provider_history_dates(conn)
        assert set(dates) == {"fotmob"}
        assert [(date.today() - day).days for day in dates["fotmob"]] in ([20], [21])
        planned = recovery.provider_history(conn, "", tmp_path, execute=False)
        assert list(planned["providers"]) == ["fotmob"] and "results" not in planned


def test_a_result_recovery_drain_runs_once_per_kind_and_resumes_until_drained(
    connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A post-deployment drain (#492) uses the ledger, not a second runner."""
    programme = recovery.result_recovery_drain("OPERATION_SOCCERWAY_RECOVERY_492")
    owners = _Owners()
    # Two passes are not enough to drain: the run fails at recovery and resumes there.
    monkeypatch.setattr(recovery, "MAX_RECOVERY_PASSES", 2)
    with pytest.raises(RuntimeError, match="pass limit"):
        recovery.recover(connection, owners.bind(), tmp_path, execute=True, programme=programme)
    failed = recovery._run(connection, programme.kind)
    assert failed is not None and failed["status"] == "FAILED"
    assert failed["stages"]["INVENTORY_BEFORE"]["status"] == "COMPLETED"
    # Only the drain's stages run: no dry runs, identity, official or requalification work.
    assert owners.calls == ["recover", "recover"]

    monkeypatch.setattr(recovery, "MAX_RECOVERY_PASSES", 400)
    owners.calls.clear()
    done = recovery.recover(connection, owners.bind(), tmp_path, execute=True, programme=programme)
    assert done["status"] == "COMPLETED"
    assert owners.calls == ["recover", "settle"]
    assert set(done["report"]["stages"]) == set(recovery.DRAIN_STAGES)
    assert done["report"]["stages"]["RESULT_RECOVERY"]["summary"]["drained"] is True
    again = recovery.recover(connection, owners.bind(), tmp_path, execute=True, programme=programme)
    assert again["status"] == "ALREADY_COMPLETED"
    # The comprehensive run is a different kind and is unaffected.
    assert recovery._run(connection) is None


def test_zero_selected_dates_with_a_provider_error_does_not_drain(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    programme = recovery.result_recovery_drain("OPERATION_SOCCERWAY_RECOVERY_509")
    recorded = _Owners()
    owners = recorded.bind()
    providers = {"soccerway": {"selected_dates": 0}, "fotmob": {"selected_dates": 0}}
    owners.recover_pass = lambda _connection: {
        "providers": providers,
        "errors": {"soccerway": "provider outage"},
    }

    with pytest.raises(RuntimeError, match="soccerway"):
        recovery.recover(connection, owners, tmp_path, execute=True, programme=programme)
    failed = recovery._run(connection, programme.kind)
    assert failed is not None and failed["status"] == "FAILED"
    assert failed["stages"]["INVENTORY_BEFORE"]["status"] == "COMPLETED"
    assert failed["stages"]["RESULT_RECOVERY"]["status"] == "FAILED"
    assert recorded.calls == []

    owners.recover_pass = lambda _connection: {"providers": providers, "errors": {}}
    done = recovery.recover(connection, owners, tmp_path, execute=True, programme=programme)
    assert done["run_id"] == str(failed["run_id"])
    assert done["report"]["stages"]["RESULT_RECOVERY"]["summary"]["drained"] is True
    assert recorded.calls == ["settle"]


@pytest.mark.parametrize("kind", ["", "lower", recovery.KIND, "A" * 101])
def test_a_drain_needs_its_own_valid_kind(kind: str) -> None:
    with pytest.raises(ValueError, match="kind"):
        recovery.result_recovery_drain(kind)
