"""Concurrency, locking, fairness, crash-recovery, and legacy-adoption tests (A-L)."""

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from scripts import release_operation_scheduler as scheduler_mod
from scripts import release_operations as operations
from tests.test_release_operations import NOW, VERSION, ledger_operation, serving_state, stub_worker


def _worktree_db_url() -> str | None:
    if url := os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL"):
        return url
    git_dir_file = Path(__file__).resolve().parents[1] / ".git"
    if git_dir_file.is_file():
        git_dir = Path(git_dir_file.read_text().strip().removeprefix("gitdir: "))
        env_file = git_dir / "matchforge-dev.env"
        if env_file.is_file():
            for line in env_file.read_text().splitlines():
                if line.startswith("DATABASE_URL="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


@pytest.fixture()
def pg_conn_factory() -> Any:
    url = _worktree_db_url()
    if not url:
        pytest.skip("No isolated worktree DATABASE_URL available.")
    conns: list[psycopg.Connection[Any]] = []
    # Clean any leftover test claims from prior aborted runs.
    with psycopg.connect(url) as cleanup:
        cleanup.execute("DELETE FROM football.release_operation_resource_claims")
        cleanup.commit()

    def _connect() -> psycopg.Connection[Any]:
        conn = psycopg.connect(url)
        conns.append(conn)
        return conn

    try:
        yield _connect
    finally:
        with psycopg.connect(url) as cleanup:
            cleanup.execute("DELETE FROM football.release_operation_resource_claims")
            cleanup.commit()
        for conn in conns:
            if not conn.closed:
                conn.close()


def test_a_conflicting_writers_wait_and_auto_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A: Two conflicting writers -> second waits (WAITING_FOR_RESOURCES) and auto-starts after first completes."""
    op1 = ledger_operation(
        id="writer-one",
        handler=operations.STANDINGS_RECOVERY_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": ["competition_identities"], "write": ["standings_snapshots"]},
    )
    op2 = ledger_operation(
        id="writer-two",
        handler=operations.STANDINGS_RECOVERY_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": ["competition_identities"], "write": ["standings_snapshots"]},
    )
    worker = stub_worker(tmp_path, serving_state(op1, op2, releases=[]))
    store = worker.scheduler.file_store
    # Simulate op1 holding its write claim in another worker/process.
    held = store.acquire(op1["id"], ["competition_identities"], ["standings_snapshots"], now=NOW)
    assert held.acquired and held.execution_token

    ran: list[str] = []

    def fake_execute(operation: Any, activation: Any, progress: Any, running: Any) -> bool:
        ran.append(operation["id"])
        return worker.complete(operation["id"], progress, running, "Done.")

    monkeypatch.setattr(worker, "execute", fake_execute)
    worker.run_next(worker.agent.load())

    op2_status = operations.read_status(worker.directory, "writer-two")
    assert op2_status["status"] == "WAITING_FOR_RESOURCES"
    assert op2_status["scheduling"]["blocking_operations"] == ["writer-one"]
    assert "standings_snapshots" in op2_status["scheduling"]["conflicting_resources"]
    assert ran == []

    # Mark op1 complete and release its claim -> op2 starts automatically on next cycle.
    worker.complete(op1["id"], operations.read_status(worker.directory, op1["id"]), worker.agent.load()["running"], "Done.")
    store.release(op1["id"], held.execution_token, now=NOW)
    worker.run_next(worker.agent.load())
    assert "writer-two" in ran
    assert operations.read_status(worker.directory, "writer-two")["status"] == "COMPLETED"


def test_b_independent_writers_run_concurrently(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B: Independent writers execute concurrently in the same worker cycle."""
    op1 = ledger_operation(
        id="standings-writer",
        handler=operations.STANDINGS_RECOVERY_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": [], "write": ["standings_snapshots"]},
    )
    op2 = ledger_operation(
        id="predictions-writer",
        handler=operations.SETTLE_EXTERNAL_PREDICTIONS_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": [], "write": ["external_predictions"]},
    )
    worker = stub_worker(tmp_path, serving_state(op1, op2, releases=[]))
    barrier = threading.Barrier(2, timeout=3.0)
    ran: list[str] = []

    def concurrent_execute(operation: Any, activation: Any, progress: Any, running: Any) -> bool:
        barrier.wait()
        ran.append(operation["id"])
        return worker.complete(operation["id"], progress, running, "Done.")

    monkeypatch.setattr(worker, "execute", concurrent_execute)
    worker.run_next(worker.agent.load())
    assert set(ran) == {"standings-writer", "predictions-writer"}


def test_c_d_shared_reads_and_exclusive_writes(tmp_path: Path) -> None:
    """C & D: Readers share resources concurrently; writers exclude readers and writers."""
    store = scheduler_mod.FileResourceLockStore(tmp_path)
    r1 = store.acquire("reader-1", ["fixtures"], [], now=NOW)
    r2 = store.acquire("reader-2", ["fixtures"], [], now=NOW)
    assert r1.acquired and r2.acquired

    w1 = store.acquire("writer-1", [], ["fixtures"], now=NOW)
    assert not w1.acquired
    assert set(w1.blocking_operations) == {"reader-1", "reader-2"}
    assert w1.conflicting_resources == ["fixtures"]

    store.release("reader-1", r1.execution_token or "", now=NOW)
    store.release("reader-2", r2.execution_token or "", now=NOW)

    w1_ok = store.acquire("writer-1", [], ["fixtures"], now=NOW)
    assert w1_ok.acquired
    r3 = store.acquire("reader-3", ["fixtures"], [], now=NOW)
    assert not r3.acquired
    assert r3.blocking_operations == ["writer-1"]


def test_e_three_operation_scheduling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """E: A runs, B (conflicting with A) waits, C (independent) runs concurrently."""
    op_a = ledger_operation(
        id="op-a",
        handler=operations.STANDINGS_RECOVERY_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": [], "write": ["standings_snapshots"]},
    )
    op_b = ledger_operation(
        id="op-b",
        handler=operations.STANDINGS_RECOVERY_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": [], "write": ["standings_snapshots"]},
    )
    op_c = ledger_operation(
        id="op-c",
        handler=operations.SETTLE_EXTERNAL_PREDICTIONS_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": [], "write": ["external_predictions"]},
    )
    worker = stub_worker(tmp_path, serving_state(op_a, op_b, op_c, releases=[]))
    ran: list[str] = []

    def fake_execute(operation: Any, activation: Any, progress: Any, running: Any) -> bool:
        ran.append(operation["id"])
        return worker.complete(operation["id"], progress, running, "Done.")

    monkeypatch.setattr(worker, "execute", fake_execute)
    worker.run_next(worker.agent.load())

    assert set(ran) == {"op-a", "op-c"}
    b_status = operations.read_status(worker.directory, "op-b")
    assert b_status["status"] == "WAITING_FOR_RESOURCES"
    assert b_status["scheduling"]["blocking_operations"] == ["op-a"]


def test_f_atomic_multi_resource_acquisition(tmp_path: Path) -> None:
    """F: No partial lock ownership when one of multiple requested resources conflicts."""
    store = scheduler_mod.FileResourceLockStore(tmp_path)
    held = store.acquire("holder", [], ["team_identities"], now=NOW)
    assert held.acquired

    attempted = store.acquire(
        "multi-requester",
        ["competition_identities"],
        ["team_identities", "fixtures"],
        now=NOW,
    )
    assert not attempted.acquired
    # Verify zero partial claims exist for multi-requester.
    claims = store.list_active_claims(now=NOW)
    assert all(c["operation_id"] == "holder" for c in claims)


def test_g_h_pg_cross_connection_locking_and_crash_recovery(pg_conn_factory: Any) -> None:
    """G & H: Real PostgreSQL multi-connection locking, stale lease expiry, and token fencing."""
    store = scheduler_mod.PostgresResourceLockStore()
    c1 = pg_conn_factory()
    c2 = pg_conn_factory()

    acq1 = store.acquire(
        c1, "pg-op-1", ["competition_identities"], ["standings_snapshots"], lease_seconds=60, now=NOW
    )
    assert acq1.acquired and acq1.execution_token

    # Independent connection c2 cannot acquire conflicting claim.
    acq2 = store.acquire(
        c2, "pg-op-2", [], ["standings_snapshots"], lease_seconds=60, now=NOW + timedelta(seconds=10)
    )
    assert not acq2.acquired
    assert acq2.blocking_operations == ["pg-op-1"]

    # After lease expires (crash), c2 reclaims safely and stale token heartbeat is rejected.
    later = NOW + timedelta(seconds=61)
    acq2_recovered = store.acquire(
        c2, "pg-op-2", [], ["standings_snapshots"], lease_seconds=60, now=later
    )
    assert acq2_recovered.acquired
    assert not store.heartbeat(c1, "pg-op-1", acq1.execution_token, now=later)

    assert store.release(c2, "pg-op-2", acq2_recovered.execution_token or "") == 1


def test_i_j_retry_reacquire_and_duplicate_start_protection(tmp_path: Path) -> None:
    """I & J: Retry reacquires claims safely; duplicate start with different token is blocked."""
    store = scheduler_mod.FileResourceLockStore(tmp_path)
    first = store.acquire("op-retry", [], ["fixtures"], now=NOW)
    assert first.acquired and first.execution_token

    dup = store.acquire("op-retry", [], ["fixtures"], now=NOW)
    assert not dup.acquired
    assert dup.blocking_operations == ["op-retry"]

    store.release("op-retry", first.execution_token, now=NOW)
    reacquired = store.acquire("op-retry", [], ["fixtures"], now=NOW)
    assert reacquired.acquired and reacquired.execution_token != first.execution_token


def test_k_fairness_prevents_starvation(tmp_path: Path) -> None:
    """K: Older waiting writer is not starved indefinitely by newer overlapping requests."""
    store = scheduler_mod.FileResourceLockStore(tmp_path)
    waiting_queue = [
        {
            "operation_id": "older-waiter",
            "read": [],
            "write": ["fixtures"],
            "waiting_since": "2026-11-19T01:00:00Z",
        }
    ]
    newer = store.acquire(
        "newer-reader", ["fixtures"], [], now=NOW, waiting_queue=waiting_queue
    )
    assert not newer.acquired
    assert newer.blocking_operations == ["older-waiter"]


def test_l_legacy_operation_adoption_prevents_bypass(tmp_path: Path) -> None:
    """L: Already-running legacy operation without declared resources gets conservative claim."""
    sched = scheduler_mod.OperationScheduler(tmp_path)
    legacy_op = {
        "id": "legacy-unknown",
        "handler": "unknown-legacy-handler@1",
        "classification": "AUTOMATIC",
    }
    adopted = sched.adopt_legacy_running([legacy_op])
    assert adopted == 1

    new_op = ledger_operation(
        id="new-standings",
        handler=operations.STANDINGS_RECOVERY_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": [], "write": ["standings_snapshots"]},
    )
    blocked = sched.evaluate_and_acquire(new_op)
    assert not blocked.acquired
    assert blocked.blocking_operations == ["legacy-unknown"]
    assert operations.CONSERVATIVE_WRITE_RESOURCE in blocked.conflicting_resources
