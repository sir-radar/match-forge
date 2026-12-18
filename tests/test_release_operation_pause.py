"""Admin pause and resume of post-deployment operations, and the failure evidence Admin shows."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from scripts import release_operations as operations
from scripts.release_agent import Block, write_private
from scripts.release_operation_worker import Prerequisite, Worker, declaration_digest
from tests.test_release_operation_service import Jobs, drain
from tests.test_release_operations import (
    NOW,
    StubAgent,
    ledger_operation,
    serving_state,
    stub_worker,
)


def request_pause(worker: Worker, key: str, **record: Any) -> Path:
    directory = worker.directory / operations.PAUSE_DIRECTORY
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{key}.json"
    write_private(path, {"operation_id": key, "requested_at": NOW.isoformat()} | record)
    return path


def request_resume(worker: Worker, key: str) -> None:
    (worker.directory / operations.PAUSE_DIRECTORY / f"{key}.json").unlink()


def status(worker: Worker, key: str) -> dict[str, Any]:
    return operations.read_status(worker.directory, key)


def recording_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *ops: dict[str, Any]
) -> tuple[Worker, list[str]]:
    worker = stub_worker(tmp_path, serving_state(*ops, releases=[]))
    worker.agent.config.max_attempts = 3  # type: ignore[attr-defined]
    worker.agent.config.retry_seconds = 300  # type: ignore[attr-defined]
    executed: list[str] = []

    def execute(operation: dict[str, Any], activation: Any, progress: Any, running: Any) -> bool:
        executed.append(operation["id"])
        progress.update(status="RUNNING")
        worker.save(operation["id"], progress)
        return True

    monkeypatch.setattr(worker, "execute", execute)
    return worker, executed


def test_a_pending_operation_pauses_so_another_runs_first_then_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = ledger_operation(id="first"), ledger_operation(id="second")
    worker, executed = recording_worker(tmp_path, monkeypatch, first, second)
    request_pause(worker, "first")
    worker.run_next(worker.agent.load())
    paused = status(worker, "first")
    assert paused["status"] == "PAUSED" and paused["paused_status"] == "PENDING"
    assert paused["paused_at"] and "Other operations run first" in paused["reason"]
    assert executed == ["second"]
    worker.run_next(worker.agent.load())
    assert executed == ["second", "second"]  # still skipped while paused

    request_resume(worker, "first")
    worker.agent.state["operation_progress"] = {"second": status(worker, "second")}
    worker.run_next(worker.agent.load())
    resumed = status(worker, "first")
    assert resumed["status"] == "RUNNING" and resumed["resumed_at"]
    assert "paused_status" not in resumed and "paused_at" not in resumed
    assert executed[-1] == "first"


@pytest.mark.parametrize(
    "before",
    [
        {"status": "RETRY_SCHEDULED", "retry_attempts": 1, "reason": "LockNotAvailable (55P03)",
         "next_attempt_at": (NOW + timedelta(hours=1)).isoformat()},
        {"status": "FAILED", "reason": "ValueError", "retry_token": "a" * 32},
        {"status": "BLOCKED", "reason": "Waiting for operator execution and verification."},
    ],
)  # fmt: skip
def test_resume_restores_the_exact_paused_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: dict[str, Any]
) -> None:
    worker, executed = recording_worker(tmp_path, monkeypatch, ledger_operation(id="op"))
    worker.save("op", dict(before))
    request_pause(worker, "op")
    worker.apply_pause_requests(worker.agent.load())
    paused = status(worker, "op")
    assert paused["status"] == "PAUSED" and paused["paused_reason"] == before["reason"]
    # A paused failure keeps its token, but nothing accepts a retry until it resumes.
    assert paused.get("retry_token") == before.get("retry_token")
    request_resume(worker, "op")
    worker.apply_pause_requests(worker.agent.load())
    resumed = status(worker, "op")
    for field, value in before.items():
        assert resumed[field] == value
    assert executed == []


def test_pauses_apply_while_a_cutover_defers_operations(tmp_path: Path) -> None:
    cutover = {"state": "DEPLOYING", "step": "DEPLOY", "operation_conflict": True}
    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="op"), releases=[cutover]))
    request_pause(worker, "op")
    worker.run_next(worker.agent.load())
    assert status(worker, "op")["status"] == "PAUSED"


def test_a_dependency_names_the_paused_operation_it_waits_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = ledger_operation(id="first")
    second = ledger_operation(id="second", depends_on=["first"])
    worker, executed = recording_worker(tmp_path, monkeypatch, first, second)
    request_pause(worker, "first")
    worker.run_next(worker.agent.load())
    waiting = status(worker, "second")
    assert waiting["status"] == "WAITING_FOR_PREREQUISITES"
    assert waiting["reason"] == "Waiting for dependency first (paused) to complete and verify."
    assert "failure" not in waiting and executed == []


def test_stale_and_invalid_requests_never_pause(tmp_path: Path) -> None:
    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="op"), releases=[]))
    unknown = request_pause(worker, "unknown-operation")
    wrong = request_pause(worker, "op", operation_id="other")
    worker.apply_pause_requests(worker.agent.load())
    assert not unknown.exists() and wrong.exists()
    assert status(worker, "op")["status"] == "PENDING"
    # Admin cannot write a shared-readable request, and the worker refuses one.
    path = request_pause(worker, "op")
    os.chmod(path, 0o644)
    worker.apply_pause_requests(worker.agent.load())
    assert status(worker, "op")["status"] == "PENDING"


@pytest.mark.parametrize("final", ["COMPLETED", "CANCELLED", "SUPERSEDED"])
def test_a_finished_operation_ignores_and_clears_its_pause_request(
    tmp_path: Path, final: str
) -> None:
    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="op"), releases=[]))
    worker.save("op", {"status": final, "reason": "done"})
    path = request_pause(worker, "op")
    worker.apply_pause_requests(worker.agent.load())
    assert not path.exists() and status(worker, "op")["status"] == final


def test_an_owner_disposition_still_settles_a_paused_operation(tmp_path: Path) -> None:
    operation = ledger_operation(id="op")
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    request_pause(worker, "op")
    worker.apply_pause_requests(state)
    directory = worker.agent.config.runtime_env.parent / "operation-dispositions"
    directory.mkdir(parents=True)
    record = {
        "status": "CANCELLED",
        "reference": "Owner decision 2026-12-02",
        "declaration_sha256": declaration_digest(operation, state["operation_activation"]["op"]),
    }
    write_private(directory / "op.json", record)
    worker.run_next(state)
    settled = status(worker, "op")
    assert settled["status"] == "CANCELLED" and "paused_status" not in settled
    worker.run_next(state)
    assert not (worker.directory / operations.PAUSE_DIRECTORY / "op.json").exists()


@pytest.fixture
def jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Jobs:
    operation = operations.bind_origin(drain(), "b" * 40, 498)
    worker = Worker(StubAgent(tmp_path, serving_state(operation, releases=[])), {})  # type: ignore[arg-type]
    worker.agent.config.max_attempts = 3  # type: ignore[attr-defined]
    worker.agent.config.retry_seconds = 300  # type: ignore[attr-defined]
    return Jobs(worker, monkeypatch)


def test_pausing_a_command_stops_its_job_and_resume_relaunches_without_a_failure(
    jobs: Jobs,
) -> None:
    key = "soccerway-recovery-492"
    worker = jobs.worker
    worker.run_next(worker.agent.load())
    assert jobs.launched == [key]
    jobs.ledger = {"run_id": "r1", "status": "RUNNING", "stages": {"INVENTORY_BEFORE": {}}}

    request_pause(worker, key)
    worker.run_next(worker.agent.load())
    paused = status(worker, key)
    assert jobs.launched == [key, "stopped"]
    assert paused["status"] == "PAUSED" and paused["paused_status"] == "RUNNING"
    assert paused["job_stopping"] is True and paused["stopped_job_id"] == "j1"

    jobs.alive = False  # the job exited after SIGTERM, without an exit record
    worker.run_next(worker.agent.load())
    assert status(worker, key)["job_stopping"] is False
    assert jobs.launched == [key, "stopped"]

    request_resume(worker, key)
    worker.run_next(worker.agent.load())
    resumed = status(worker, key)
    assert resumed["status"] == "RUNNING" and resumed["launches"] == 2
    assert resumed["last_job"]["stopped_for_pause"] is True
    assert "stopped_job_id" not in resumed and "failure" not in resumed
    assert jobs.launched == [key, "stopped", key]


def test_a_job_that_cannot_be_checked_is_reported_as_still_stopping(
    jobs: Jobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    key = "soccerway-recovery-492"
    jobs.worker.run_next(jobs.worker.agent.load())

    def unavailable(job: dict[str, Any]) -> bool:
        raise subprocess.TimeoutExpired(["ps"], 10)

    monkeypatch.setattr(jobs.worker, "job_alive", unavailable)
    request_pause(jobs.worker, key)
    jobs.worker.run_next(jobs.worker.agent.load())
    paused = status(jobs.worker, key)
    assert paused["status"] == "PAUSED" and paused["job_stopping"] is True


def test_failures_record_a_plain_summary_and_clear_after_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, _ = recording_worker(tmp_path, monkeypatch, ledger_operation(id="op"))
    progress: dict[str, Any] = {
        "status": "RUNNING",
        "stages": {"PLAN": {"status": "COMPLETED"}, "SETTLE": {"status": "FAILED"}},
    }
    worker.record_failure("op", progress, psycopg.errors.QueryCanceled())
    assert progress["status"] == "RETRY_SCHEDULED" and progress["max_attempts"] == 3
    failure = progress["failure"]
    assert failure["summary"].startswith("A database statement ran past its time limit")
    assert failure["error"] == "QueryCanceled (57014)" and failure["stage"] == "SETTLE"
    assert failure["at"].startswith("2026-11-19T01:04:40")

    blocked: dict[str, Any] = {"status": "RUNNING"}
    worker.record_failure("op", blocked, Block("The serving release changed this handler."))
    assert blocked["failure"]["summary"] == "The serving release changed this handler."

    waiting: dict[str, Any] = {"status": "PENDING"}
    worker.record_failure("op", waiting, Prerequisite("Waiting for readiness."))
    assert "failure" not in waiting

    worker.save("op", progress | {"next_attempt_at": None})
    worker.run_next(worker.agent.load())
    after = status(worker, "op")
    assert after["status"] == "RUNNING"
    assert "failure" not in after and "retry_attempts" not in after and "max_attempts" not in after


def test_failure_summaries_never_include_database_messages(tmp_path: Path) -> None:
    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="op"), releases=[]))
    progress: dict[str, Any] = {"status": "RUNNING"}
    worker.record_failure(
        "op", progress, psycopg.errors.UniqueViolation("Key (email)=(secret@example.com)")
    )
    assert progress["status"] == "FAILED"
    assert "secret" not in json.dumps(progress["failure"])
    assert progress["failure"]["summary"] == "A write would have duplicated an existing record."


def test_resuming_a_failed_command_whose_live_job_was_paused_continues_it(jobs: Jobs) -> None:
    key = "soccerway-recovery-492"
    worker = jobs.worker
    worker.run_next(worker.agent.load())
    progress = status(worker, key) | {"status": "FAILED", "retry_token": "a" * 32}
    worker.save(key, progress)
    request_pause(worker, key)
    worker.apply_pause_requests(worker.agent.load())
    paused = status(worker, key)
    assert paused["paused_status"] == "FAILED" and "job" not in paused
    assert paused["last_job"]["stopped_for_pause"] is True
    jobs.alive = False
    request_resume(worker, key)
    worker.apply_pause_requests(worker.agent.load())
    resumed = status(worker, key)
    assert resumed["status"] == "RUNNING" and "retry_token" not in resumed


def test_paused_time_does_not_count_against_an_idle_host_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, _ = recording_worker(tmp_path, monkeypatch, ledger_operation(id="op"))
    worker.save("op", {"status": "WAITING_FOR_RESOURCES", "waiting_since": NOW.isoformat()})
    request_pause(worker, "op")
    worker.apply_pause_requests(worker.agent.load())
    worker.now = lambda: NOW + timedelta(days=3)  # type: ignore[method-assign]
    request_resume(worker, "op")
    worker.apply_pause_requests(worker.agent.load())
    waiting_since = status(worker, "op")["waiting_since"]
    assert waiting_since.startswith("2026-11-22T01:04:40")


def test_a_wait_without_progress_keeps_the_last_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="op"), releases=[]))

    def wait(operation: dict[str, Any], activation: Any, progress: Any, running: Any) -> bool:
        progress.update(status="WAITING_FOR_EXECUTOR")
        worker.save(operation["id"], progress)
        return False

    monkeypatch.setattr(worker, "execute", wait)
    failure = {"at": NOW.isoformat(), "summary": "A database lock was held by other work."}
    worker.save("op", {"status": "PENDING", "failure": failure})
    worker.run_next(worker.agent.load())
    assert status(worker, "op")["failure"] == failure


def test_cutover_suspends_running_detached_job_and_resumes_after_deployment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = "soccerway-remediation-drain-1018"
    op = {
        "id": key,
        "handler": "result-recovery-drain@1",
        "classification": "AUTOMATIC",
        "purpose": "Drain recovery",
        "environment": "operating",
        "database": "football",
        "migrations": ["20261122160000"],
        "depends_on": [],
    }
    cutover = {"state": "DEPLOYING", "step": "DEPLOY", "operation_conflict": True}
    worker = stub_worker(tmp_path, serving_state(op, releases=[cutover]))
    jobs = Jobs(worker, monkeypatch)
    live_job = {
        "job_id": "job-1",
        "pid": 4242,
        "started_at": NOW.isoformat(),
        "release_sha": "a" * 40,
    }
    jobs.alive = True
    monkeypatch.setattr(worker, "current_job", lambda op_id: dict(live_job))
    worker.save(
        key,
        {
            "status": "RUNNING",
            "job": dict(live_job),
            "retry_attempts": 1,
            "stages": {"RECOVERY": {"status": "RUNNING"}},
        },
    )

    worker.run_next(worker.agent.load())
    suspended = status(worker, key)
    assert suspended["status"] == "WAITING_FOR_CUTOVER"
    assert suspended["suspended_for_cutover"] is True
    assert suspended["suspended_status"] == "RUNNING"
    assert suspended["last_job"]["stopped_for_cutover"] is True
    assert suspended["retry_attempts"] == 1
    assert suspended["stages"] == {"RECOVERY": {"status": "RUNNING"}}

    # Deployment finishes: worker automatically resumes from the preserved state.
    cutover["state"] = "SUCCEEDED"
    jobs.alive = False
    monkeypatch.setattr(worker, "current_job", lambda op_id: None)
    monkeypatch.setattr(worker, "run_operation", lambda *args: False)
    worker.run_next(worker.agent.load())
    resumed = status(worker, key)
    assert resumed["status"] == "RUNNING"
    assert "suspended_for_cutover" not in resumed
    assert resumed["resumed_after_cutover_at"]
    assert resumed["retry_attempts"] == 1
    assert resumed["stages"] == {"RECOVERY": {"status": "RUNNING"}}


def test_pausing_stops_the_operation_backup_and_its_end_spends_no_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """multilingual-competition-identity, 14 December 2026: a pause left the backup
    job running; it was killed by hand and its exit 143 counted as a failed attempt."""
    from scripts.release_agent import ResticBackups, Retry

    worker, _ = recording_worker(tmp_path, monkeypatch, ledger_operation(id="op"))
    worker.agent.backups = ResticBackups.__new__(ResticBackups)  # type: ignore[attr-defined]
    directory = worker.job_directory("op.backup")
    directory.mkdir(parents=True)
    identity = {"name": "football", "oid": 1, "system_identifier": "x"}
    job = {"job_id": "b1", "pid": 4242, "started_at": NOW.isoformat(), "log": "log",
           "exit_file": str(directory / "b1.exit.json"),
           "receipt": str(directory / "b1.receipt.json"), "database": identity}  # fmt: skip
    write_private(directory / "job.json", job)
    alive = {"value": True}
    stopped: list[str] = []
    monkeypatch.setattr(worker, "job_alive", lambda job: alive["value"])
    monkeypatch.setattr(worker, "stop_job", lambda job: stopped.append(job["job_id"]))
    monkeypatch.setattr(worker, "job_outcome", lambda job: {"exit_code": 143})
    worker.save("op", {"status": "WAITING_FOR_PREREQUISITES", "backup_job": job})

    request_pause(worker, "op")
    worker.apply_pause_requests(worker.agent.load())
    paused = status(worker, "op")
    assert stopped == ["b1"] and paused["status"] == "PAUSED"
    assert paused["job_stopping"] is True and paused["stopped_backup_job_id"] == "b1"

    alive["value"] = False
    worker.apply_pause_requests(worker.agent.load())
    assert status(worker, "op")["job_stopping"] is False

    request_resume(worker, "op")
    worker.apply_pause_requests(worker.agent.load())
    progress = status(worker, "op")
    with pytest.raises(Prerequisite, match="stopped by a pause"):
        worker.adopt_backup("op", identity, progress, job, directory / "job.json")
    assert "stopped_backup_job_id" not in progress and "retry_attempts" not in progress
    assert not (directory / "job.json").exists()  # the next step launches a new job

    # A backup that ends this way without a pause is still a failed attempt.
    write_private(directory / "job.json", job)
    with pytest.raises(Retry, match="without a verified"):
        worker.adopt_backup("op", identity, progress, job, directory / "job.json")


def test_run_operation_records_and_clears_active_operation_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="op"), releases=[]))
    active_file = worker.directory / operations.ACTIVE_OPERATION_FILE
    observed: list[dict[str, Any]] = []

    def execute(operation: dict[str, Any], activation: Any, progress: Any, running: Any) -> bool:
        observed.append(json.loads(active_file.read_text()))
        return True

    monkeypatch.setattr(worker, "execute", execute)
    worker.run_next(worker.agent.load())
    assert len(observed) == 1
    assert observed[0]["operation_id"] == "op"
    assert observed[0]["pid"] == os.getpid()
    assert not active_file.exists()

    def failing_execute(
        operation: dict[str, Any], activation: Any, progress: Any, running: Any
    ) -> bool:
        assert active_file.exists()
        raise Block("boom")

    monkeypatch.setattr(worker, "execute", failing_execute)
    worker.run_next(worker.agent.load())
    assert not active_file.exists()


def test_pausing_escalates_stubborn_command_and_backup_jobs_to_force_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as worker_mod

    cmd_handler = next(h for h, spec in operations.HANDLERS.items() if spec.command)
    worker, _ = recording_worker(
        tmp_path, monkeypatch, ledger_operation(id="op", handler=cmd_handler)
    )
    job_dir = worker.job_directory("op")
    job_dir.mkdir(parents=True)
    cmd_job = {"job_id": "c1", "pid": 1111, "exit_file": str(job_dir / "c1.exit.json")}
    write_private(job_dir / "job.json", cmd_job)

    backup_dir = worker.job_directory("op.backup")
    backup_dir.mkdir(parents=True)
    backup_job = {"job_id": "b1", "pid": 2222, "exit_file": str(backup_dir / "b1.exit.json")}
    write_private(backup_dir / "job.json", backup_job)

    stopped: list[str] = []
    forced: list[str] = []
    monkeypatch.setattr(worker, "job_alive", lambda job: True)
    monkeypatch.setattr(worker, "stop_job", lambda job: stopped.append(job["job_id"]))
    monkeypatch.setattr(worker, "force_stop_job", lambda job: forced.append(job["job_id"]))

    paused_at = (NOW - timedelta(seconds=worker_mod.JOB_STOP_GRACE_SECONDS + 5)).isoformat()
    worker.save(
        "op",
        {
            "status": "PAUSED",
            "paused_status": "RUNNING",
            "paused_at": paused_at,
            "job": cmd_job,
            "backup_job": backup_job,
        },
    )
    request_pause(worker, "op")
    worker.apply_pause_requests(worker.agent.load())
    assert stopped == []
    assert forced == ["c1", "b1"]
