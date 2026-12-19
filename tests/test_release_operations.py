"""Contracts and crash boundaries for post-deployment operation checkpoints."""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import external_fixture_reconciliation as external_fixtures
from football.product import provider_integrity_holds as provider_holds
from football.product import provider_kickoff_corrections as provider_kickoffs

from scripts import release_operations as operations
from scripts.pitr_archive import Gate
from scripts.release_agent import Block, ResticBackups, Retry, write_private
from scripts.release_operation_worker import Prerequisite, Worker, declaration_digest, retryable

VERSION = "20261118231118"
NOW = datetime(2026, 11, 19, 1, 4, 40, tzinfo=UTC)


def manifest(*entries: dict[str, Any]) -> str:
    return json.dumps(
        {
            "version": 1,
            "classification": "REQUIRED" if entries else "NONE",
            "operations": entries,
        }
    )


def ledger_operation(**overrides: Any) -> dict[str, Any]:
    return (
        operations.V4_DECLARATION
        | {
            "id": "verify-ledger",
            "handler": "verify-migration-ledger@1",
            "classification": "AUTOMATIC",
        }
        | overrides
    )


@pytest.mark.parametrize("classification", ["AUTOMATIC", "MANUAL"])
def test_read_only_registered_operation(classification: str) -> None:
    entries = operations.parse_manifest(
        manifest(ledger_operation(classification=classification)), {VERSION}
    )
    assert entries[0]["classification"] == classification


def test_none_and_v4_approval_classification() -> None:
    assert operations.parse_manifest(manifest(), set()) == []
    assert operations.parse_manifest(manifest(operations.V4_DECLARATION), {VERSION}) == [
        operations.V4_DECLARATION
    ]


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("{}", "Expected version"),
        ('{"version": 1, "version": 2}', "Duplicate JSON field"),
        (manifest(ledger_operation(handler="arbitrary-shell@1")), "Unsupported handler"),
        (manifest(ledger_operation(command="touch /tmp/file")), "Operation fields"),
        (manifest(ledger_operation(database="other")), "differs from"),
        (manifest(ledger_operation(migrations=["20000101000000"])), "requires migrations"),
        (manifest(operations.V4_DECLARATION | {"classification": "AUTOMATIC"}), "Unsupported"),
    ],
)
def test_invalid_manifests_fail_closed(value: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        operations.parse_manifest(value, {VERSION})


@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        ([ledger_operation(), ledger_operation()], "Duplicate"),
        ([ledger_operation(depends_on=["elsewhere"])], "Unknown"),
        ([ledger_operation(depends_on=["verify-ledger"])], "Cyclic"),
    ],
)
def test_invalid_graph(entries: list[dict[str, Any]], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        operations.validate_graph(entries)


def test_cross_pr_dependency_and_stable_merge_identity() -> None:
    a = ledger_operation(merge_sha="a" * 40, source_pr=1)
    b = ledger_operation(id="after", merge_sha="b" * 40, source_pr=2, depends_on=[a["id"]])
    known = operations.merge_definitions({}, [a, b])
    assert operations.merge_definitions(known, [a]) == known
    with pytest.raises(ValueError, match="conflicting"):
        operations.merge_definitions(known, [a | {"merge_sha": "c" * 40}])


@pytest.mark.parametrize(
    "diff",
    [
        "",
        "M\tinfrastructure/release/operations/valid.json",
        "A\tinfrastructure/release/operations/a.json\nD\tinfrastructure/release/operations/b.json",
        "A\tinfrastructure/release/operations/../a.json",
    ],
)
def test_missing_or_mutated_declaration_is_rejected(diff: str) -> None:
    with pytest.raises(ValueError, match="must add one"):
        operations.changed_manifests(lambda *args: diff, "base", "head")


def test_a_mother_pr_carries_one_declaration_per_merged_child() -> None:
    folder = "infrastructure/release/operations"
    diff = f"A\t{folder}/a.json\nA\t{folder}/b.json"
    assert operations.changed_manifests(lambda *args: diff, "base", "head") == [
        "infrastructure/release/operations/a.json",
        "infrastructure/release/operations/b.json",
    ]


def test_service_and_operation_completion_persist_independently(tmp_path: Path) -> None:
    at = "2026-11-19T01:04:40Z"
    another = "2026-11-19T01:06:40Z"
    backfill = {"service_deployed_at": at, "operation_ids": ["first"]}
    newer = {"service_deployed_at": another, "operation_ids": []}
    definition = ledger_operation()
    state = {"releases": [backfill, newer], "operations": {"first": dict(definition)}}
    operations.update_milestones(state, tmp_path)
    assert backfill["rollout_state"] == "SERVICE_DEPLOYED"
    assert newer["rollout_state"] == "ROLLOUT_COMPLETE"
    status = tmp_path / "operation-status"
    status.mkdir()
    write_private(status / "first.json", {"status": "BLOCKED", "reason": "approval"})
    operations.update_milestones(state, tmp_path)
    assert "operations_completed_at" not in backfill
    write_private(status / "first.json", {"status": "COMPLETED", "completed_at": another})
    operations.update_milestones(state, tmp_path)
    assert backfill["operations_completed_at"] == another
    assert backfill["rollout_state"] == "ROLLOUT_COMPLETE"
    # A finished operation is classified too; its definition, which approvals are
    # bound to by checksum, is not touched.
    operations.update_milestones(state, tmp_path)
    assert state["operation_progress"]["first"]["lifecycle"] == "TEMPORARY"
    assert state["operations"]["first"] == definition


def test_an_operation_without_a_registered_handler_is_never_guessed_temporary() -> None:
    unknown = ledger_operation(handler="retired-handler@9")
    assert operations.effective_operation_contract(unknown)["lifecycle"] == "UNCLASSIFIED"
    declared = unknown | {"lifecycle": "PERMANENT"}
    assert operations.effective_operation_contract(declared)["lifecycle"] == "PERMANENT"


def test_checkpoint_acknowledgement_replays_audit_without_duplicate_counts(tmp_path: Path) -> None:
    worker = object.__new__(Worker)
    worker.directory = tmp_path
    batch = {"number": 1, "prediction_ids": ["one", "two"]}
    claimed = {"batch": batch, "executing_sha": "a" * 40}
    committed = claimed.copy()
    worker.checkpoint(
        "example", committed, batch, {"DEFERRED": 1}, [("one", "audit", "UNMATCHED")], 1, 1
    )
    assert committed["changed"] == committed["processed"] == 1
    # The evidence file made it to disk but the status file still has the claim.
    restarted = claimed.copy()
    worker.checkpoint("example", restarted, batch, {}, [], 1, 2)
    assert restarted == committed
    assert (
        json.loads((tmp_path / "operation-evidence/example/batch-000001.json").read_text())[
            "seconds"
        ]
        == 1
    )


def test_approval_is_bound_to_cutoff_operation_and_database() -> None:
    activation = {"cutoff": NOW.isoformat(), "serving_sha": "a" * 40}
    operation = ledger_operation()
    original = declaration_digest(operation, activation)
    assert declaration_digest(operation | {"database": "scratch"}, activation) != original
    assert declaration_digest(operation, activation | {"serving_sha": "b" * 40}) != original


def test_lock_failures_retry_but_integrity_failures_do_not() -> None:
    assert retryable(psycopg.errors.LockNotAvailable())
    assert retryable(psycopg.errors.SerializationFailure())
    assert not retryable(psycopg.errors.UniqueViolation())
    assert not retryable(psycopg.errors.InsufficientPrivilege())


def test_retained_backup_requires_isolated_restore_and_identity() -> None:
    class Backups:
        def catalog(self) -> dict[str, Any]:
            return {"points": [{"snapshot_id": "a", "repository_id": "r", "sha256": "s"}]}

    with pytest.raises(Block, match="no longer verified"):
        Worker.retained_backup(
            Backups(),
            {  # type: ignore[arg-type]
                "snapshot_id": "a",
                "repository_id": "r",
                "sha256": "s",
                "database": {"name": "football"},
            },
            {"name": "football"},
        )


def test_operation_backup_runs_detached_and_survives_worker_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R08_ID, 6 December 2026: a 52 GB verified restore outlived the 3600 s worker
    run, so the inline backup was stopped and restarted on every run."""
    worker = stub_worker(tmp_path, {})
    identity = {"name": "football", "oid": 1, "system_identifier": "x"}
    point = {
        "snapshot_id": "a",
        "repository_id": "r",
        "sha256": "s",
        "verified_at": "2026-12-06T23:00:00Z",
        "restore_rehearsal": {"status": "PASS"},
    }
    backups = ResticBackups.__new__(ResticBackups)
    monkeypatch.setattr(backups, "catalog", lambda: {"points": [point]}, raising=False)
    worker.agent.backups = backups  # type: ignore[attr-defined]
    # The catalog check has its own test above.
    monkeypatch.setattr(Worker, "retained_backup", staticmethod(lambda _b, kept, _i: kept))
    launched: list[str] = []
    alive = {"value": True}
    exit_code = {"value": 0}

    def launch(key: str, database: dict[str, Any], captured_after: str | None) -> dict[str, Any]:
        assert captured_after is None  # no batch has run
        directory = worker.job_directory(f"{key}.backup")
        directory.mkdir(parents=True, exist_ok=True)
        job = {"job_id": f"j{len(launched)}", "pid": 1, "started_at": "2026-12-06T22:00:00Z",
               "exit_file": str(directory / "exit.json"), "log": "log",
               "receipt": str(directory / "receipt.json"), "database": database}  # fmt: skip
        write_private(directory / "job.json", job)
        launched.append(job["job_id"])
        return job

    monkeypatch.setattr(worker, "launch_backup_job", launch)
    monkeypatch.setattr(worker, "job_alive", lambda job: alive["value"])
    monkeypatch.setattr(worker, "job_outcome", lambda job: {"exit_code": exit_code["value"]})
    progress: dict[str, Any] = {}
    # Started once; a later worker run finds it still running and starts nothing.
    for _ in range(2):
        with pytest.raises(Prerequisite):
            worker.backup("op", identity, progress)
    assert launched == ["j0"] and progress["backup_job"]["job_id"] == "j0"
    # Ended without a verified receipt: retried, not adopted.
    alive["value"], exit_code["value"] = False, 1
    with pytest.raises(Retry, match="without a verified"):
        worker.backup("op", identity, progress)
    assert "backup_evidence" not in progress and "backup_job" not in progress
    # The retry starts one new job, whose verified receipt becomes the evidence.
    alive["value"], exit_code["value"] = True, 0
    with pytest.raises(Prerequisite):
        worker.backup("op", identity, progress)
    write_private(Path(progress["backup_job"]["receipt"]), point)
    alive["value"] = False
    evidence = worker.backup("op", identity, progress)
    assert launched == ["j0", "j1"] and evidence["snapshot_id"] == "a"
    assert progress["backup_evidence"]["restore"] == "PASS"
    # Kept evidence is reused: no further backup.
    assert worker.backup("op", identity, progress)["snapshot_id"] == "a" and len(launched) == 2


def test_a_new_operation_backup_waits_while_recovery_storage_is_critical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = stub_worker(tmp_path, {})
    worker.config_path = tmp_path / "agent.json"
    worker.agent.backups = ResticBackups.__new__(ResticBackups)  # type: ignore[attr-defined]
    worker.agent.archive_gate = lambda: Gate(True, False, hold="Recovery storage is critical.")  # type: ignore[method-assign]
    monkeypatch.setattr(worker, "launch_backup_job", lambda *_, **__: pytest.fail("started"))
    progress: dict[str, Any] = {}
    with pytest.raises(Prerequisite, match="storage is critical"):
        worker.backup("op", {"name": "football"}, progress)
    worker.start_early_backup("op", {"name": "football"}, progress)
    assert progress["pitr"]["relied_on"] is False and "backup_job" not in progress


@pytest.mark.parametrize(
    ("captured", "migrations", "adopted"),
    [
        (NOW - timedelta(minutes=90), [1, 2], True),
        (NOW - timedelta(hours=3), [1, 2], False),  # older than EARLY_BACKUP_MAX_AGE
        (NOW - timedelta(minutes=5), [1], False),  # a migration ran after the capture
    ],
)
def test_a_backup_started_during_planning_is_used_only_while_it_protects_the_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    captured: datetime,
    migrations: list[int],
    adopted: bool,
) -> None:
    from scripts import release_operation_worker as module

    worker = stub_worker(tmp_path, {})
    worker.config_path = tmp_path / "agent.json"
    identity = {"name": "football", "oid": 1, "system_identifier": "x"}
    backups = ResticBackups.__new__(ResticBackups)
    worker.agent.backups = backups  # type: ignore[attr-defined]
    worker.agent.database = SimpleNamespace(applied=lambda: [1, 2])  # type: ignore[attr-defined]
    monkeypatch.setattr(Worker, "retained_backup", staticmethod(lambda _b, kept, _i: kept))
    commands: list[list[str]] = []

    def spawn(
        directory: Path, _job: str, _release: Path, command: list[str], _environment: Any
    ) -> dict[str, Any]:
        commands.append(command)
        directory.mkdir(parents=True, exist_ok=True)
        return {"job_id": f"j{len(commands)}", "pid": 1, "started_at": module.iso(NOW),
                "exit_file": "exit.json", "log": "log"}  # fmt: skip

    monkeypatch.setattr(worker, "spawn", spawn)
    monkeypatch.setattr(worker, "job_alive", lambda job: False)
    monkeypatch.setattr(worker, "job_outcome", lambda job: {"exit_code": 0})
    progress: dict[str, Any] = {"batches": [{"at": "2026-12-01T00:00:00Z"}]}
    worker.start_early_backup("op", identity, progress)
    worker.start_early_backup("op", identity, progress)
    assert len(commands) == 1  # one job, however often the plan saves
    # The job may not reuse a point that predates the last batch.
    assert commands[0][commands[0].index("--captured-after") + 1] == "2026-12-01T00:00:00Z"
    # The plan's own replanning check reads this key; the early job must not set it.
    assert "backup_job" not in progress
    job = worker.current_job("op.backup")
    assert job is not None and job["early"]
    write_private(
        Path(job["receipt"]),
        {
            "snapshot_id": "a", "repository_id": "r", "sha256": "s",
            "captured_at": module.iso(captured), "verified_at": module.iso(NOW),
            "applied_migrations": migrations, "restore_rehearsal": {"status": "PASS"},
            "timings": {"dump_seconds": 1.0},
        },
    )  # fmt: skip
    if adopted:
        evidence = worker.backup("op", identity, progress)
        assert evidence["captured_at"] == module.iso(captured) and evidence["timings"]
        return
    with pytest.raises(Prerequisite, match="taking a new one before any merge"):
        worker.backup("op", identity, progress)
    assert "backup_evidence" not in progress
    with pytest.raises(Prerequisite, match="detached job j2"):
        worker.backup("op", identity, progress)
    fresh = worker.current_job("op.backup")
    assert fresh is not None and not fresh["early"]


@pytest.mark.parametrize(("after", "reused"), [(None, True), (59, True), (1, False)])
def test_a_recent_point_is_reused_only_when_it_holds_the_last_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: int | None, reused: bool
) -> None:
    from scripts import release_operation_worker as module

    captured = NOW - timedelta(minutes=30)
    backups = ResticBackups.__new__(ResticBackups)
    recent = {"snapshot_id": "recent", "captured_at": module.iso(captured)}
    monkeypatch.setattr(backups, "recent_verified_point", lambda **_: recent)
    monkeypatch.setattr(backups, "create", lambda *_: {"snapshot_id": "new"})
    agent = SimpleNamespace(
        backups=backups, database=SimpleNamespace(applied=lambda: [1]), clock=lambda: NOW
    )
    monkeypatch.setattr(module, "build_agent", lambda _config: agent)
    monkeypatch.setattr(module, "load_environment", lambda _path: {})
    monkeypatch.setattr(module.signal, "signal", lambda *_: None)
    config: Any = SimpleNamespace(state_dir=tmp_path, runtime_env=tmp_path / "runtime.env")
    last_batch = None if after is None else NOW - timedelta(minutes=after)
    receipt = tmp_path / "receipt.json"
    assert module.operation_backup(config, "op", receipt, last_batch) == 0
    assert json.loads(receipt.read_text())["snapshot_id"] == ("recent" if reused else "new")


@pytest.mark.parametrize(
    ("others", "backup_running", "lanes"),
    [(0, False, 3), (2, False, 2), (2, True, 1), (9, True, 1)],
)
def test_the_plan_uses_fewer_connections_when_the_database_is_busy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    others: int,
    backup_running: bool,
    lanes: int,
) -> None:
    worker = stub_worker(tmp_path, {})
    monkeypatch.setattr(worker, "current_job", lambda key: {"pid": 1} if backup_running else None)
    monkeypatch.setattr(worker, "job_alive", lambda job: True)
    db: Any = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: (others,)))
    own: Any = [SimpleNamespace(info=SimpleNamespace(backend_pid=pid)) for pid in (7, 8, 9)]
    assert worker.plan_lanes_allowed("op", db, own) == lanes


class StubAgent:
    """Just what Worker.run_next and execute read from the agent."""

    def __init__(self, tmp_path: Path, state: dict[str, Any]) -> None:
        self.state = state
        releases = tmp_path / "releases"
        (releases / ("a" * 40)).mkdir(parents=True)
        (releases / "current").symlink_to(releases / ("a" * 40))
        self.config = type(
            "Config",
            (),
            {
                "releases_root": releases,
                "runtime_env": tmp_path / "config/runtime.env",
                "state_dir": tmp_path / "state",
            },
        )()
        self.clock = lambda: NOW
        self.events: list[tuple[str, str]] = []

    def event(self, record: object, kind: str, detail: str, **_: Any) -> None:
        self.events.append((kind, detail))

    def release_dir(self, sha: str) -> Path:
        return Path(self.config.releases_root / sha).resolve()

    def load(self) -> dict[str, Any]:
        return self.state

    def probe_running(self, running: dict[str, Any]) -> dict[str, Any]:
        return {"api": {}, "web": {}}

    def archive_gate(self) -> Gate:
        return Gate(False, False)


def stub_worker(tmp_path: Path, state: dict[str, Any]) -> Worker:
    return Worker(StubAgent(tmp_path, state), {})  # type: ignore[arg-type]


def serving_state(*operations_: dict[str, Any], releases: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "running": {"sha": "a" * 40, "release_id": "r1", "verified": True},
        "releases": releases,
        "operations": {op["id"]: op for op in operations_},
        "operation_activation": {
            op["id"]: {"serving_sha": "a" * 40, "cutoff": NOW.isoformat()} for op in operations_
        },
        "operation_progress": {},
    }


def test_worker_from_previous_release_cannot_run_after_cutover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    worker = stub_worker(tmp_path, serving_state(releases=[]))
    releases = worker.agent.config.releases_root
    calls: list[str] = []
    monkeypatch.setattr(worker, "run_next", lambda state: calls.append("run"))
    monkeypatch.setattr(worker, "publish_reports", lambda state: calls.append("publish"))

    monkeypatch.setattr(module, "__file__", str(releases / ("b" * 40) / "scripts" / "worker.py"))
    worker.cycle()
    assert not calls

    monkeypatch.setattr(module, "__file__", str(releases / "current" / "scripts" / "worker.py"))
    worker.cycle()
    assert calls == ["run", "publish"]


def test_conflicting_cutover_reports_waiting_instead_of_a_silent_pending(
    tmp_path: Path,
) -> None:
    started = ledger_operation(id="started")
    fresh = ledger_operation(id="fresh")
    cutover = {"state": "DEPLOYING", "step": "DEPLOY", "operation_conflict": True}
    worker = stub_worker(tmp_path, serving_state(started, fresh, releases=[cutover]))
    worker.save("started", {"status": "RETRY_SCHEDULED", "retry_attempts": 1})
    worker.run_next(worker.agent.load())
    assert operations.read_status(worker.directory, "fresh")["status"] == "WAITING_FOR_CUTOVER"
    # Work already under way keeps its own checkpoint.
    assert operations.read_status(worker.directory, "started")["status"] == "RETRY_SCHEDULED"


def test_a_running_step_sees_a_waiting_cutover_at_its_next_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    worker = stub_worker(tmp_path, serving_state(releases=[]))
    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    assert not worker.cutover_waiting()
    blocked = {
        "state": "BLOCKED",
        "step": "MIGRATE",
        "operation_conflict": True,
        "fence_waiting_since": module.iso(NOW - timedelta(seconds=6)),
    }
    worker.agent.state["releases"].append(blocked)
    assert not worker.cutover_waiting()  # state is reread at most every 30 s
    clock[0] += module.CUTOVER_CHECK_SECONDS
    assert worker.cutover_waiting()
    # A yield is timed from when the release began to wait, detection delay included.
    worker.now = lambda: NOW  # type: ignore[method-assign]
    progress: dict[str, Any] = {"status": "RUNNING"}
    worker.record_yield("op", progress)
    assert progress["cutover_yields"]["last_seconds"] == 6
    assert "breaches" not in progress["cutover_yields"]
    late = NOW + timedelta(seconds=operations.YIELD_LIMIT_SECONDS)
    worker.now = lambda: late  # type: ignore[method-assign]
    for _ in range(3):
        worker.record_yield("op", progress)
    assert progress["cutover_yields"]["breaches"] == 3
    assert progress["cutover_yields"]["max_seconds"] > operations.YIELD_LIMIT_SECONDS
    assert "late" not in progress.get("reason", "")
    assert progress["failure"]["stage"] == "cutover"  # every third breach is a problem
    blocked["state"] = "SUCCEEDED"
    clock[0] += module.CUTOVER_CHECK_SECONDS
    assert not worker.cutover_waiting()


def test_only_handlers_with_unsettled_work_hold_a_release_back() -> None:
    soccerway = ["python/football/src/football/product/soccerway_recovery.py"]
    r08 = ["python/football/src/football/product/team_identity_reconciliation.py"]
    # #922: the settled contextual backfill's python/football/ prefix no longer blocks.
    assert operations.conflicts(soccerway, [])
    assert not operations.conflicts(soccerway, [], {operations.TEAM_IDENTITY_HANDLER})
    assert operations.conflicts(r08, [], {operations.TEAM_IDENTITY_HANDLER})
    assert not operations.conflicts(r08, [], set())
    assert operations.conflicts([], [20261207000000], set())  # migrations always fence


def test_every_handler_declares_how_it_yields_to_releases() -> None:
    from dataclasses import replace

    operations.check_handler_contract(operations.HANDLERS)
    ledger = operations.HANDLERS[operations.LEDGER_HANDLER]
    with pytest.raises(ValueError, match="must declare execution"):
        operations.check_handler_contract({"new@1": replace(ledger, execution="")})
    with pytest.raises(ValueError, match="DETACHED"):
        operations.check_handler_contract({"new@1": replace(ledger, execution="DETACHED")})
    oversized = replace(ledger, batch_limit=operations.MAX_BOUNDED_BATCH + 1)
    with pytest.raises(ValueError, match="BOUNDED_STEP"):
        operations.check_handler_contract({"new@1": oversized})


def test_a_partial_plan_expires_with_its_original_age(tmp_path: Path) -> None:
    from scripts import release_operation_worker as module

    worker = stub_worker(tmp_path, serving_state(releases=[]))
    path = tmp_path / "team-identity-plan-partial.jsonl"
    started = NOW - module.TEAM_PLAN_MAX_AGE + timedelta(minutes=5)
    expected: list[int] = []
    save = worker.plan_saver(path, started.isoformat(), {}, lambda: expected.append(1))
    save({"k": [{"status": "HELD"}]})
    assert not expected  # nothing to merge yet, so no backup
    with path.open("a") as handle:
        handle.write('{"key": "torn", "rec')  # the worker was killed while writing
    save({"k": [{"status": "HELD"}], "m": [{"status": "ELIGIBLE"}]})
    assert expected and path.read_text().count('"key": "k"') == 1  # appended, not rewritten
    resumed = {"k": [{"status": "HELD"}], "m": [{"status": "ELIGIBLE"}]}
    assert worker.partial_plan(path) == (resumed, started.isoformat())  # resumes, age kept
    worker.now = lambda: NOW + timedelta(minutes=10)  # type: ignore[method-assign]
    done, fresh = worker.partial_plan(path)
    assert done == {} and fresh == module.iso(NOW + timedelta(minutes=10))
    assert not path.exists()  # expired: discarded, never resumed
    path.write_text("{not json")
    assert worker.partial_plan(path)[0] == {}  # unreadable: discarded


def test_a_waiting_cutover_cancels_the_read_only_plan_and_keeps_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    worker = stub_worker(tmp_path, serving_state(releases=[]))
    monkeypatch.setattr(module, "CUTOVER_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(worker, "cutover_waiting", lambda: True)
    released = threading.Event()

    class PlanConnection(FakeConnection):
        def execute(self, *_: object) -> None:
            return None

        def cancel_safe(self) -> None:
            released.set()

        def rollback(self) -> None:
            return None

    def plan(db: object, step: Any, checkpoint: Any = None, **_: Any) -> dict[str, Any]:
        assert released.wait(5)
        raise psycopg.errors.QueryCanceled("canceling statement due to user request")

    monkeypatch.setattr(worker, "connect", lambda **_: PlanConnection())
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(module.team_identity, "plan", plan)
    progress: dict[str, Any] = {"status": "RUNNING", "team_prepared_at": NOW.isoformat()}
    for attempt in range(1, module.PLAN_YIELD_LIMIT + 1):
        released.clear()
        assert not worker.plan_prepared_team_identities("r08", tmp_path, progress, {})
        assert progress["team_prepared_at"] == NOW.isoformat()  # preparation is not redone
        assert progress["plan_yields"] == attempt

    # Past the limit with no saved plan, the next plan is not cancelled: it completes.
    def uncancelled(*_: object, **__: object) -> dict[str, Any]:
        assert not released.wait(0.1)
        raise RuntimeError("ran to completion")

    released.clear()
    monkeypatch.setattr(module.team_identity, "plan", uncancelled)
    with pytest.raises(RuntimeError, match="completion"):
        worker.plan_prepared_team_identities("r08", tmp_path, progress, {})
    progress["plan_yields"] = 0
    # A read-only plan cancelled for any other reason still fails the step.
    monkeypatch.setattr(worker, "cutover_waiting", lambda: False)
    monkeypatch.setattr(
        module.team_identity,
        "plan",
        lambda *_, **__: (_ for _ in ()).throw(psycopg.errors.QueryCanceled()),
    )
    with pytest.raises(psycopg.errors.QueryCanceled):
        worker.plan_prepared_team_identities("r08", tmp_path, progress, {})


class FakeConnection:
    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *_: object) -> None:
        return None


@pytest.mark.parametrize(
    ("classification", "status"), [("AUTOMATIC", "COMPLETED"), ("MANUAL", "BLOCKED")]
)
def test_ledger_check_completes_only_verification_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, classification: str, status: str
) -> None:
    """A verified migration never marks declared manual data work (#396) as done."""
    from scripts import release_operation_worker as module

    operation = ledger_operation(id="cases", classification=classification)
    worker = stub_worker(tmp_path, serving_state(operation, releases=[]))
    monkeypatch.setattr(worker, "check_migrations", lambda running, op: None)
    monkeypatch.setattr(worker, "connect", lambda **_: FakeConnection())
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    worker.run_next(worker.agent.load())
    progress = operations.read_status(worker.directory, "cases")
    assert progress["status"] == status
    if classification == "MANUAL":
        assert progress["migrations_verified_at"]
        assert "stays open" in progress["reason"]
        assert "completed_at" not in progress


def test_timeouts_retry_with_backoff_and_old_timeout_failures_recover(tmp_path: Path) -> None:
    import subprocess

    from scripts.release_agent import Config

    operation = ledger_operation(id="cases")
    worker = stub_worker(tmp_path, serving_state(operation, releases=[]))
    worker.agent.config.max_attempts = Config.max_attempts  # type: ignore[attr-defined]
    worker.agent.config.retry_seconds = 300  # type: ignore[attr-defined]
    progress: dict[str, Any] = {"status": "PENDING"}
    worker.record_failure("cases", progress, subprocess.TimeoutExpired(["git"], 120))
    assert progress["status"] == "RETRY_SCHEDULED" and progress["retry_attempts"] == 1
    # A checkpoint an earlier worker left as a final timeout failure is retried.
    stuck = {"status": "FAILED", "reason": "TimeoutExpired", "cutoff": NOW.isoformat()}
    worker.accept_retry("cases", stuck)
    assert stuck["status"] == "RETRY_SCHEDULED" and stuck["next_attempt_at"]
    assert operations.read_status(worker.directory, "cases")["status"] == "RETRY_SCHEDULED"
    # Other final failures are left for review.
    integrity = {"status": "FAILED", "reason": "UniqueViolation (23505)"}
    worker.accept_retry("cases", integrity)
    assert integrity["status"] == "FAILED"


def test_lock_contention_waits_without_spending_retries_and_stays_bounded(
    tmp_path: Path,
) -> None:
    """7 December 2026: R08 spent its retries behind a governed deletion batch."""
    from scripts.release_agent import Config
    from scripts.release_operation_worker import LOCK_WAIT_LIMIT

    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="r08"), releases=[]))
    worker.agent.config.max_attempts = Config.max_attempts  # type: ignore[attr-defined]
    worker.agent.config.retry_seconds = 300  # type: ignore[attr-defined]
    progress: dict[str, Any] = {"status": "RUNNING"}
    for wait in range(1, LOCK_WAIT_LIMIT + 1):
        worker.record_failure("r08", progress, psycopg.errors.LockNotAvailable())
        assert progress["status"] == "WAITING_FOR_RESOURCES" and progress["lock_waits"] == wait
        assert "retry_attempts" not in progress and progress["next_attempt_at"]
    # A lock never released stops looking like waiting: retries count again.
    worker.record_failure("r08", progress, psycopg.errors.LockNotAvailable())
    assert progress["status"] == "RETRY_SCHEDULED" and progress["retry_attempts"] == 1
    # Progress clears the wait count.
    progress["status"] = "RUNNING"
    worker.clear_recovered("r08", progress)
    assert "lock_waits" not in progress and "retry_attempts" not in progress


def test_connection_timeouts_during_a_detached_backup_wait_without_spending_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """13 December 2026: R08 backup-stage ConnectionTimeouts reached 2 of 3 retries."""
    from scripts.release_agent import Config

    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="r08"), releases=[]))
    worker.agent.config.max_attempts = Config.max_attempts  # type: ignore[attr-defined]
    worker.agent.config.retry_seconds = 300  # type: ignore[attr-defined]
    directory = worker.job_directory("r08.backup")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(directory / "job.json", {"job_id": "j1", "pid": 1})
    alive = {"value": True}
    monkeypatch.setattr(worker, "job_alive", lambda job: alive["value"])
    progress: dict[str, Any] = {"status": "WAITING_FOR_PREREQUISITES", "retry_attempts": 1}
    timeout = psycopg.errors.ConnectionTimeout("connection timeout expired")
    for wait in range(1, Config.max_attempts + 2):
        worker.record_failure("r08", progress, timeout, standing=True)
        assert progress["status"] == "WAITING_FOR_PREREQUISITES"
        assert progress["connection_waits"] == wait and progress["retry_attempts"] == 1
        assert "failure" not in progress and "j1" in progress["reason"]
    # A refused statement is not a connection failure and still counts.
    worker.record_failure("r08", progress, psycopg.errors.QueryCanceled(), standing=True)
    assert progress["retry_attempts"] == 2
    # Once the job has ended, connection failures count again.
    alive["value"] = False
    worker.record_failure("r08", progress, timeout, standing=True)
    assert progress["status"] == "FAILED" and progress["retry_attempts"] == 3
    # A step that succeeds clears the wait count.
    progress["status"] = "RUNNING"
    worker.clear_recovered("r08", progress)
    assert "connection_waits" not in progress


def test_r08_stages_show_the_running_step_and_survive_lock_waits(tmp_path: Path) -> None:
    """Admin showed R08 as PENDING for hours while it prepared and planned (#900)."""
    worker = stub_worker(tmp_path, serving_state(ledger_operation(id="r08"), releases=[]))
    progress: dict[str, Any] = {"status": "PENDING"}

    def statuses() -> list[str]:
        return [
            progress["stages"][name]["status"] for name in ("prepare", "plan", "backup", "batch")
        ]

    worker.team_stage("r08", progress, "prepare", "Preparing.")
    assert statuses() == ["RUNNING", "PENDING", "PENDING", "PENDING"]
    assert progress["status"] == "RUNNING"
    worker.team_stage("r08", progress, "plan", "Planning.")
    started = progress["stages"]["plan"]["started_at"]
    assert statuses() == ["COMPLETED", "RUNNING", "PENDING", "PENDING"]
    # A lock wait shows the stage waiting; resuming keeps its original start.
    worker.record_failure("r08", progress, psycopg.errors.LockNotAvailable())
    assert statuses()[1] == "WAITING"
    worker.team_stage("r08", progress, "plan", "Planning.")
    assert progress["stages"]["plan"] == {"status": "RUNNING", "started_at": started}
    # A detached backup still running reports as a prerequisite and stays running.
    worker.team_stage("r08", progress, "backup", "Backup.")
    worker.record_failure("r08", progress, Prerequisite("Backup job running."))
    assert statuses() == ["COMPLETED", "COMPLETED", "RUNNING", "PENDING"]
    worker.team_stage("r08", progress, "batch", "Merging.")
    worker.team_note("r08", progress, "Merged 5.", processed=371, remaining=1694)
    saved = json.loads((worker.directory / "operation-status" / "r08.json").read_text())
    assert (saved["reason"], saved["processed"], saved["remaining"]) == ("Merged 5.", 371, 1694)
    worker.record_failure("r08", progress, Block("Stopped."))
    assert statuses()[3] == "FAILED" and progress["failure"]["stage"] == "batch"
    # A new cycle starts from prepare with later stages pending again.
    worker.team_stage("r08", progress, "prepare", "Preparing.")
    assert statuses() == ["RUNNING", "PENDING", "PENDING", "PENDING"]


def test_new_declarations_cannot_use_ledger_only_for_manual_work() -> None:
    operation = ledger_operation(classification="MANUAL")
    with pytest.raises(ValueError, match="cannot verify manual work"):
        operations.validate_new_declaration(operation)
    operations.validate_new_declaration(
        ledger_operation(
            lifecycle="TEMPORARY",
            resources={"read": ["migration_ledger"], "write": []},
        )
    )


HOLD_MIGRATION = "20261202122241"


def hold_operation(handler: str) -> dict[str, Any]:
    return ledger_operation(
        id="holds-v2",
        handler=handler,
        migrations=[HOLD_MIGRATION],
        lifecycle="TEMPORARY",
        resources={"read": ["fixtures"], "write": ["fixture_observations"]},
    )


def test_declared_hold_manifest_must_ship_with_its_declaration() -> None:
    declaration = f"{operations.DECLARATIONS}/holds-v2.json"
    trees = {
        "infrastructure/migrations": f"infrastructure/migrations/{HOLD_MIGRATION}_admission.sql",
        operations.DECLARATIONS: declaration,
    }
    shipped: set[str] = set()

    def git(*args: str) -> str:
        if args[0] == "diff":
            return f"A\t{declaration}"
        if args[0] == "show":
            return manifest(hold_operation(operations.DECLARED_PROVIDER_HOLD_HANDLER))
        if args[:3] == ("ls-tree", "-r", "--name-only"):
            return trees[args[-1]]
        return args[-1] if args[-1] in shipped else ""

    with pytest.raises(ValueError, match="needs config/provider-integrity/holds-v2.json"):
        operations.check_pr(git, "base", "head")
    shipped.add("config/provider-integrity/holds-v2.json")
    operations.check_pr(git, "base", "head")


def test_adoption_of_an_exempted_declaration_is_one_operation() -> None:
    declared = f"{operations.DECLARATIONS}/holds-v2.json"
    added = f"{operations.DECLARATIONS}/adopt-holds-v2.json"
    operation = hold_operation(operations.DECLARED_PROVIDER_HOLD_HANDLER) | {"issues": [575]}
    adoption = {"merge_sha": "a" * 40, "pull_request": 731, "reason": "Exempted merge."}
    adopted = [operation]

    def git(*args: str) -> str:
        if args[0] == "diff":
            return f"A\t{added}"
        if args[:3] == ("ls-tree", "-r", "--name-only"):
            if args[-1] == operations.DECLARATIONS:
                return f"{added}\n{declared}"
            return f"infrastructure/migrations/{HOLD_MIGRATION}_admission.sql"
        if args[0] == "ls-tree":
            return args[-1]
        path = args[-1].partition(":")[2]
        if path == operations.ADOPTED_PATH:
            body = [adoption | {"operation": entry} for entry in adopted]
            return json.dumps({"version": 1, "operations": body})
        return manifest(operation) if path == declared else manifest()

    operations.check_pr(git, "base", "head")
    # A mother merge's declaration has no issues; its adoption must add them.
    operation.pop("issues")
    adopted[0] = operation | {"issues": [812]}
    operations.check_pr(git, "base", "head")
    contract = operations.effective_operation_contract(operation)
    operation.update(
        {key: contract[key] for key in ("lifecycle", "resources", "completion_condition")}
    )
    adopted[0] = {key: operation[key] for key in operations.V4_DECLARATION} | {"issues": [812]}
    operations.check_pr(git, "base", "head")
    adopted[0] = operation | {"issues": [812], "purpose": "A different operation, same ID."}
    with pytest.raises(ValueError, match="Duplicate operation ID"):
        operations.check_pr(git, "base", "head")


@pytest.mark.parametrize(
    ("handler", "relative"),
    [
        (operations.PROVIDER_HOLD_HANDLER, provider_holds.MANIFEST),
        (operations.DECLARED_PROVIDER_HOLD_HANDLER, "config/provider-integrity/holds-v2.json"),
    ],
)
def test_provider_holds_read_the_manifest_their_handler_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handler: str, relative: str
) -> None:
    from scripts import release_operation_worker as module

    operation = hold_operation(handler)
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    read: list[str] = []

    def reviewed_input(op: dict[str, Any], running: dict[str, Any], path: str) -> Path:
        read.append(path)
        reviewed = tmp_path / "holds.json"
        reviewed.write_text(
            json.dumps(
                {
                    "name": "holds-v2",
                    "owner_directive": "TEST",
                    "categories": {"UNCORROBORATED": "test"},
                    "hold_columns": ["fixture_id", "categories", "evidence_fixture"],
                    "holds": [[str(UUID(int=1)), "UNCORROBORATED", None]],
                }
            )
        )
        return reviewed

    previews = iter(
        [
            {"fixtures": 1, "with_history": 1, "held": 0, "eligible": 1},
            {"fixtures": 1, "with_history": 1, "held": 1, "eligible": 0},
        ]
    )
    applied: list[str] = []
    writes: list[str] = []

    class HoldConnection(FakeConnection):
        def commit(self) -> None:
            writes.append("commit")

    def apply(
        db: HoldConnection, manifest: dict[str, Any], actor: str, *, deadline: float, **_: Any
    ) -> provider_holds.HoldRun:
        assert isinstance(db, HoldConnection)
        assert writes == ["commit"]
        assert actor == "agent:release-operation"
        assert deadline > module.time.monotonic()
        applied.append(manifest["name"])
        return provider_holds.HoldRun(1, 1, True, 0, provider_holds.BATCH)

    monkeypatch.setattr(worker, "reviewed_input", reviewed_input)
    monkeypatch.setattr(
        worker,
        "connect",
        lambda *, read_only=True, **_: FakeConnection() if read_only else HoldConnection(),
    )
    monkeypatch.setattr(worker, "backup", lambda key, identity, progress: {})
    monkeypatch.setattr(worker, "require_reviewed_target", lambda running, op: None)
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(provider_holds, "preview", lambda db, manifest: next(previews))
    monkeypatch.setattr(provider_holds, "apply", apply)
    progress: dict[str, Any] = {}
    assert worker.apply_provider_holds(operation, progress, state["running"])
    assert read == [relative]
    assert applied == ["holds-v2"]
    assert progress["status"] == "COMPLETED"


def test_assessed_admission_waits_on_a_finding_then_admits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    admission = module.provider_assessed_admission
    operation = ledger_operation(
        id="admit-provider",
        handler=operations.PROVIDER_ADMISSION_HANDLER,
        migrations=["20261213114007"],
    )
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    reviewed = tmp_path / "admit-provider.json"
    decided = {"provider": "soccervital", "owner_decision": "Admit, full model use"}
    decided |= {"reason": "test", "canonical_level": "FULL", "model_input_level": "FULL"}
    reviewed.write_text(json.dumps(decided | {"version": 1}))
    policy = Path(module.integrity_policies.POLICY_V1).resolve()
    monkeypatch.setattr(
        worker,
        "reviewed_input",
        lambda op, running, path: policy if path.endswith("policy-v1.json") else reviewed,
    )

    class Connection(FakeConnection):
        def commit(self) -> None: ...

        def transaction(self) -> Any:
            return contextlib.nullcontext()

    states = ["NEW"]
    outcomes = [
        {"assessment_id": "a1", "findings": 1, "records": ["8000"], "decision_id": None},
        {"assessment_id": "a2", "findings": 0, "records": [], "decision_id": "d1"},
    ]
    clock = [datetime(2026, 12, 14, 3, 0, tzinfo=UTC)]
    monkeypatch.setattr(worker, "now", lambda: clock[0])
    monkeypatch.setattr(worker, "connect", lambda **_: Connection())
    monkeypatch.setattr(worker, "require_reviewed_target", lambda running, op: None)
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(module.integrity_policies, "register", lambda db, policy: None)
    monkeypatch.setattr(admission, "state", lambda *_: states[0])
    monkeypatch.setattr(admission, "admit", lambda *_: outcomes.pop(0))
    progress: dict[str, Any] = {}

    def step() -> bool:
        return worker.admit_assessed_provider(operation, progress, state["running"])

    # A finding admits nothing, names the record, and is not reassessed before its time.
    for _ in range(2):
        with pytest.raises(module.Prerequisite, match="1 open findings .* 8000"):
            step()
    assert len(outcomes) == 1
    clock[0] += module.REASSESS_AFTER
    assert step() and progress["status"] == "COMPLETED"
    assert progress["admission"]["decision_id"] == "d1"
    states[0] = "DECIDED"
    with pytest.raises(module.Block, match="it stands"):
        step()


def test_provider_kickoffs_continue_until_no_row_is_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    operation = ledger_operation(
        id="kickoffs-v1",
        handler=operations.PROVIDER_KICKOFF_HANDLER,
        migrations=["20261206120004"],
    )
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    done = {"fixtures": 3, "corrected": 1, "withdrawn": 2}
    stored = {"pending": 3}
    runs = iter(
        [
            provider_holds.HoldRun(2, 1, False, 0, 50),
            provider_holds.HoldRun(1, 1, True, 0, 50),
        ]
    )
    backups: list[str] = []

    class WriteConnection(FakeConnection):
        def commit(self) -> None: ...

    def apply(*_: Any, **__: Any) -> provider_holds.HoldRun:
        run = next(runs)
        stored["pending"] -= run.opened
        return run

    monkeypatch.setattr(worker, "reviewed_input", lambda op, running, path: Path(path))
    monkeypatch.setattr(worker, "connect", lambda *, read_only=True, **_: WriteConnection())
    monkeypatch.setattr(worker, "backup", lambda key, identity, progress: backups.append(key))
    monkeypatch.setattr(worker, "require_reviewed_target", lambda running, op: None)
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(provider_kickoffs, "load_manifest", lambda path: {"name": str(path)})
    monkeypatch.setattr(provider_kickoffs, "preview", lambda db, manifest: done | stored)
    monkeypatch.setattr(provider_kickoffs, "apply", apply)
    progress: dict[str, Any] = {}
    assert not worker.correct_provider_kickoffs(operation, progress, state["running"])
    assert progress["status"] == "RUNNING"
    assert worker.correct_provider_kickoffs(operation, progress, state["running"])
    assert progress["status"] == "COMPLETED"
    assert backups == ["kickoffs-v1", "kickoffs-v1"]
    evidence = worker.directory / "operation-evidence/kickoffs-v1/provider-kickoffs.json"
    assert json.loads(evidence.read_text()) == {
        "before": done | {"pending": 3},
        "after": done | {"pending": 0},
    }


@pytest.mark.parametrize("origin", operations.REVIEWED_LEGACY_OPERATIONS)
def test_exact_origin_switches_executor_once(tmp_path: Path, origin: tuple[str, str, int]) -> None:
    key, merge, pull = origin
    operation = ledger_operation(id=key, merge_sha=merge, source_pr=pull, classification="MANUAL")
    handler = operations.REVIEWED_LEGACY_OPERATIONS[origin]
    assert operations.execution_handler(operation) == handler
    assert (
        operations.execution_handler(operation | {"merge_sha": "b" * 40})
        == operations.LEDGER_HANDLER
    )
    worker = stub_worker(tmp_path, serving_state(operation, releases=[]))
    progress = {"status": "FAILED", "retry_token": "old", "retry_attempts": 3}
    worker.resume_reviewed_operation(operation, progress)
    assert progress["status"] == "PENDING"
    assert progress["reviewed_handler"] == handler
    assert "retry_token" not in progress
    progress.update(status="FAILED", retry_attempts=3)
    worker.resume_reviewed_operation(operation, progress)
    assert progress["status"] == "FAILED"
    assert progress["retry_attempts"] == 3


def test_kickoff_verification_keeps_blockers_and_waits_for_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    operation = ledger_operation(id="fixture-date-integrity")
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "connect", lambda **_: FakeConnection())
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    checks = {"decision": True, "date_events": True, "forecast_refresh": False}
    monkeypatch.setattr(module, "verify_kickoff", lambda *args, **kwargs: checks.copy())
    cases = [{"fixture_id": "one"}]
    progress: dict[str, Any] = {}
    assert not worker.verify_reviewed_kickoffs(
        operation["id"],
        cases,
        [{"fixture_id": "one", "status": "BLOCKED", "reason": "identity conflict"}],
        progress,
        state["running"],
    )
    assert progress["status"] == "BLOCKED"
    assert "identity conflict" in progress["reason"]
    checks["duplicate_resolution"] = True
    assert not worker.verify_reviewed_kickoffs(
        operation["id"],
        cases,
        [{"fixture_id": "one", "status": "BLOCKED", "reason": "identity conflict"}],
        progress,
        state["running"],
    )
    assert progress["status"] == "WAITING_FOR_PREREQUISITES"
    checks["forecast_refresh"] = True
    assert worker.verify_reviewed_kickoffs(operation["id"], cases, [], progress, state["running"])
    assert progress["status"] == "COMPLETED"


class _FakeEmptyResult:
    rowcount = 0

    def fetchall(self) -> list[object]:
        return []

    def fetchone(self) -> None:
        return None


class FakeWritableConnection(FakeConnection):
    closed = broken = False

    def execute(self, *_: object) -> _FakeEmptyResult:
        return _FakeEmptyResult()

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None


def test_team_identity_reconciliation_batches_after_backups_and_stops_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V3 R08_ID: 3 merges first, then 10, each batch after its own verified backup."""
    from football.product import competition_redirects, competition_rehoming, team_admission
    from football.product import team_identity_reconciliation as team_identity

    from scripts import release_operation_worker as module

    operation = ledger_operation(id="team-identity")
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "connect", lambda **_: FakeWritableConnection())
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(worker, "require_reviewed_target", lambda running, op: None)
    backups: list[int] = []

    def backup(key: str, identity: dict[str, Any], progress: dict[str, Any]) -> None:
        assert "backup_evidence" not in progress, "each batch needs a fresh backup"
        backups.append(1)
        progress["backup_evidence"] = {"snapshot_id": f"s{len(backups)}"}

    monkeypatch.setattr(worker, "backup", backup)
    monkeypatch.setattr(module.matchday_duplicates, "history_candidate_days", lambda db: [])
    monkeypatch.setattr(module.team_identity, "refold_aliases", lambda db: {"aliases": 0})
    monkeypatch.setattr(module, "refold_club_aliases", lambda db: 0)
    monkeypatch.setattr(module.season_identity, "reconcile_season_rows", lambda db: {"changed": 0})
    monkeypatch.setattr(module.matchday_duplicates, "days_for_teams", lambda db, teams: [])
    pairs = [team_identity.PairEvaluation((UUID(int=n), UUID(int=n + 100))) for n in range(12)]
    for pair in pairs:
        pair.status, pair.contract = "ELIGIBLE", team_identity.CONTINUITY_CONTRACT
        pair.survivor, pair.absorbed = pair.teams

    admission_stages: list[str] = []

    def planned(db: object, *_: Any, **__: Any) -> dict[str, Any]:
        admission_stages.append("plan")
        return {
            "planned_at": NOW.isoformat(),
            "pairs": len(pairs),
            "eligible": len(pairs),
            "counts": {},
            "held_reasons": {},
            "evaluations": list(pairs),
        }

    limits: list[int] = []

    def run_batch(
        db: object, eligible: list[Any], limit: int, budget: Any, *_: Any, **__: Any
    ) -> dict[str, Any]:
        limits.append(limit)
        applied = [
            item.record() | {"apply": {"applied": True}, "closed_contradictions": 2}
            for item in eligible[:limit]
        ]
        return {"applied": applied, "stopped": None}

    monkeypatch.setattr(team_identity, "plan", planned)
    monkeypatch.setattr(team_identity, "run_batch", run_batch)
    admitted: list[int] = []

    def reopen_placeholders(db: object) -> dict[str, int]:
        admission_stages.append("reopen")
        return {"reopened": 1, "refused": 0}

    def assess_due(db: object, now: datetime, budget: timedelta, **_: Any) -> list[object]:
        assert now == NOW and timedelta(0) < budget <= module.ADMISSION_BUDGET
        admission_stages.append("assess")
        return [object()]

    monkeypatch.setattr(team_admission, "reopen_legacy_placeholders", reopen_placeholders)
    monkeypatch.setattr(team_admission, "assess_due", assess_due)
    monkeypatch.setattr(competition_redirects, "plan", lambda db: [])
    monkeypatch.setattr(competition_rehoming, "run", lambda db, budget, **_: {"fixtures": 0})
    monkeypatch.setattr(competition_redirects, "record", lambda db, items: len(items))
    monkeypatch.setattr(
        team_admission, "record", lambda db, items: admitted.append(len(items)) or {"deferred": 1}
    )
    progress: dict[str, Any] = {}

    def run() -> None:
        assert not worker.reconcile_team_identities(operation, progress, state["running"])

    # Four saved phases, one per worker run: prepare, plan, backup, batch.
    run()
    assert progress["team_prepared_at"] and "team_cycle" not in progress
    run()
    assert progress["team_cycle"]["eligible"] == len(pairs) and not backups
    run()
    assert progress["backup_evidence"]
    run()
    # The plan is kept for the units the batch did not reach; only the backup is redone.
    assert progress["team_cycle"]["attempted"] == sorted(str(p.absorbed) for p in pairs[:3])
    assert "backup_evidence" not in progress and progress["remaining"] == 9
    run()  # backup
    run()  # batch over the 9 unattempted units exhausts the plan
    assert "team_cycle" not in progress and "backup_evidence" not in progress
    assert admission_stages == ["reopen", "assess", "plan"]
    assert progress["legacy_placeholders"] == {"reopened": 1, "refused": 0}
    assert admitted == [1] and progress["admission"]["deferred"] == 1
    assert limits == [3, 9] and len(backups) == 2
    assert progress["merged"] == 12 and progress["status"] == "RUNNING"
    assert [batch["backup"] for batch in progress["batches"]] == ["s1", "s2"]

    # #1163: an isolated reversal is quarantined and ledgered; R08 keeps running.
    reversal = {"reason": "G after-merge check failed: RESULTS_HIDDEN:1",
                "reversal_decision_ids": ["d1", "d2"]}  # fmt: skip
    monkeypatch.setattr(
        team_identity,
        "run_batch",
        lambda db, eligible, limit, budget, *_, **__: {
            "applied": [],
            "stopped": None,
            "reversals": [reversal],
        },  # fmt: skip
    )
    for _ in range(4):  # prepare, plan, backup, batch
        worker.reconcile_team_identities(operation, progress, state["running"])
    assert progress["status"] == "RUNNING"
    quarantined = [d for kind, d in worker.agent.events if kind == "TEAM_MERGE_QUARANTINED"]  # type: ignore[attr-defined]
    assert len(quarantined) == 2 and "RESULTS_HIDDEN:1" in quarantined[0]
    assert "reversed by decision d1" in quarantined[0] and "team-identity-batch-" in quarantined[0]
    assert progress["quarantine_logged"] == ["d1", "d2"]
    # Failures past the limit in one batch are a wider fault: the owner must review.
    monkeypatch.setattr(
        team_identity,
        "run_batch",
        lambda db, eligible, limit, budget, *_, **__: {
            "applied": [],
            "stopped": "3 merge units failed",
            "review_required": True,
            "reversals": [reversal] * 3,
        },  # fmt: skip
    )
    with pytest.raises(module.ReviewRequired, match="3 merge units failed"):  # noqa: PT012
        for _ in range(4):  # the kept plan's backup, then its batch
            worker.reconcile_team_identities(operation, progress, state["running"])
    monkeypatch.setattr(
        team_identity,
        "run_batch",
        lambda db, eligible, limit, budget, *_, **__: {"applied": [], "stopped": None},
    )

    pairs.clear()
    assert not worker.reconcile_team_identities(operation, progress, state["running"])  # prepare
    assert not worker.reconcile_team_identities(operation, progress, state["running"])  # plan
    assert progress["status"] == "WAITING_FOR_PREREQUISITES"
    assert progress["next_attempt_at"]
    # Nothing left to merge closes this permanent operation's cycle, not the operation.
    assert progress["progress"]["last_completed_cycle_at"]
    assert progress["progress"]["next_scheduled_at"] == progress["next_attempt_at"]


def _sweep_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, Any, dict[str, Any], dict[str, Any]]:
    from scripts import release_operation_worker as module

    operation = ledger_operation(
        id=module.DUPLICATE_SWEEP_ID, handler=operations.DUPLICATE_SWEEP_HANDLER
    )
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "connect", lambda **_: FakeWritableConnection())
    monkeypatch.setattr(worker, "now", lambda: NOW)
    monkeypatch.setattr(module.team_identity, "refold_aliases", lambda db: {"aliases": 0})
    monkeypatch.setattr(module, "refold_club_aliases", lambda db: 0)
    monkeypatch.setattr(module.season_identity, "reconcile_season_rows", lambda db: {"changed": 0})
    return module, worker, operation, state


def _register(worker: Any) -> dict[str, Any]:
    path = worker.duplicate_directory() / "duplicate-unresolved.json"
    return dict(json.loads(path.read_text())) if path.exists() else {}


PERMISSION = {"stage": "cross_kickoff", "class": "PERMISSION_REFUSED", "fixture_ids": ["f3", "f4"],
              "provider": "fotmob", "reason": "suspended", "retryable": True}  # fmt: skip


def test_the_history_sweep_runs_as_its_own_operation_whatever_r08_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """13 December 2026: R08's failing backup held the sweep; now it runs on its own."""
    module, worker, operation, state = _sweep_worker(tmp_path, monkeypatch)
    # R08's earlier register is carried over when the operation starts.
    legacy = worker.directory / "operation-evidence" / module.R08_OPERATION_ID
    legacy.mkdir(parents=True)
    held = {"fixture_ids": ["a1", "a2"], "disposition": "AWAITING_EVIDENCE",
            "refusal": None, "blockers": ["OCCURRENCE_UNPROVEN"]}  # fmt: skip
    module.write_private(legacy / "duplicate-unresolved.json", {"2026-10-01": [held]})
    days = [date(2026, 12, 6), date(2026, 12, 7), date(2020, 1, 1)]
    monkeypatch.setattr(module.matchday_duplicates, "history_candidate_days", lambda db: days)
    resolved: list[date] = []

    def resolve(db: object, day: date, zone: str, *, prerequisites: bool) -> dict[str, Any]:
        assert prerequisites is False  # team merges stay in R08's backup-gated batches
        resolved.append(day)
        if day.year == 2020:
            raise ValueError("cluster vanished")
        if day == date(2026, 12, 7) and resolved.count(day) == 1:
            raise psycopg.errors.LockNotAvailable("lock timeout")
        six = day == date(2026, 12, 6)
        remaining = [{"fixture_ids": ["f1", "f2"], "disposition": "AWAITING_EVIDENCE",
                      "refusal": None, "blockers": ["OCCURRENCE_UNPROVEN"]}]  # fmt: skip
        return {"dispositions": {"RESOLVED": 1, "AWAITING_EVIDENCE": 1},
                "remaining": remaining if six else [],
                "failures": [PERMISSION] if six else []}  # fmt: skip

    monkeypatch.setattr(module.matchday_duplicates, "resolve_matchday", resolve)
    progress: dict[str, Any] = {"status": "PENDING"}
    assert worker.sweep_duplicate_history(operation, progress, state["running"]) is False
    # The register's day is swept although discovery no longer names it; a lock
    # timeout is retried after the other days; another error fails only its day.
    assert resolved == [*days[:2], date(2026, 10, 1), days[2], date(2026, 12, 7)]
    sweep = progress["duplicate_sweep"]
    assert sweep["totals"] == {"RESOLVED": 3, "AWAITING_EVIDENCE": 3}
    assert list(sweep["failed_days"]) == ["2020-01-01"]
    assert sweep["failed_days"]["2020-01-01"]["first_failed_at"] == module.iso(NOW)
    register = _register(worker)
    # The held pair of 1 October was reassessed and is gone (the day settled).
    assert list(register) == ["2026-12-06"]
    failed = [entry for entry in register["2026-12-06"] if entry["disposition"] == "FAILED"]
    assert [(e["refusal"], e["failure"]["provider"], e["attempts"]) for e in failed] == [
        ("PERMISSION_REFUSED", "fotmob", 1)]  # fmt: skip
    assert (sweep["failed_pairs"], sweep["permission_refused_pairs"]) == (1, 1)
    # Standing: it waits for R08's requests and the next sweep, it never completes.
    assert progress["status"] == "WAITING_FOR_PREREQUISITES"
    assert progress["next_attempt_at"] == module.iso(NOW + module.DUPLICATE_IDLE_CHECK)
    assert "1 failed (1 refused by provider permission), 1 days failed" in progress["reason"]
    # Admin's report counts this sweep and the register now, never a running total.
    summary = progress["duplicate_sweep"]["summary"]
    assert summary["days"] == {"discovered": 3, "scheduled": 4, "done": 5, "left": 0, "failed": 1}
    assert summary["pairs"] | {} == {
        "resolved": 3, "dismissed": 0, "awaiting_evidence": 1, "owner_decision": 0, "failed": 1,
        "permission_refused": 1, "unconfirmed": 0, "recurring": 0, "recreated": 0,
    }  # fmt: skip
    assert summary["reasons"] == {"OCCURRENCE_UNPROVEN": 1, "PERMISSION_REFUSED": 1}
    assert summary["permission_refusals"] == {"fotmob": 1}
    assert summary["failure_classes"] == {"PERMISSION_REFUSED": 1}
    assert summary["completed_at"] == module.iso(NOW)
    due = module.iso(NOW + module.DUPLICATE_RESWEEP_AFTER)
    assert progress["progress"]["cycle_number"] == 2
    assert progress["progress"]["next_scheduled_at"] == due

    # R08 hands the days its merges settle to the sweep, which reassesses only those.
    resolved.clear()
    worker.request_duplicate_days(["2026-12-06"])
    assert worker.sweep_duplicate_history(operation, progress, state["running"]) is False
    assert resolved == [date(2026, 12, 6)]
    again = [e for e in _register(worker)["2026-12-06"] if e["disposition"] == "FAILED"]
    assert again[0]["attempts"] == 2 and again[0]["first_failed_at"] == module.iso(NOW)

    # A day later the whole history again, the failed day included; then nothing more.
    monkeypatch.setattr(worker, "now", lambda: NOW + module.DUPLICATE_RESWEEP_AFTER * 2)
    resolved.clear()
    assert worker.sweep_duplicate_history(operation, progress, state["running"]) is False
    assert set(resolved) == set(days)
    # The next sweep starts its counts afresh; pairs held since the last one recur.
    summary = progress["duplicate_sweep"]["summary"]
    assert summary["pairs"]["resolved"] == 2 and summary["days"]["done"] == 4
    assert summary["pairs"]["recurring"] == 2
    assert progress["duplicate_sweep"]["failed_days"]["2020-01-01"]["attempts"] == 2
    assert progress["progress"]["cycle_number"] == 3
    resolved.clear()
    assert worker.sweep_duplicate_history(operation, progress, state["running"]) is False
    assert resolved == []
    assert progress["progress"]["cycle_number"] == 3  # an idle check is not a cycle


@pytest.mark.parametrize(("served", "kept"), [(2, True), (1, False)])
def test_a_failed_pair_leaves_the_register_only_once_its_copies_are_not_both_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: int, kept: bool
) -> None:
    module, worker, operation, state = _sweep_worker(tmp_path, monkeypatch)
    module.write_private(
        worker.duplicate_directory() / "duplicate-unresolved.json",
        {"2026-12-06": [{"fixture_ids": ["f3", "f4"], "disposition": "FAILED",
                         "refusal": "PERMISSION_REFUSED", "blockers": [], "failure": PERMISSION,
                         "attempts": 1, "first_failed_at": "2026-12-01T00:00:00+00:00"}]},
    )  # fmt: skip
    monkeypatch.setattr(
        module.matchday_duplicates, "history_candidate_days", lambda db: [date(2026, 12, 6)]
    )
    monkeypatch.setattr(
        module.matchday_duplicates, "resolve_matchday",
        lambda *_, **__: {"dispositions": {}, "remaining": [], "failures": []},
    )  # fmt: skip
    monkeypatch.setattr(worker, "served_count", lambda db, ids: served)
    progress: dict[str, Any] = {"status": "PENDING"}
    worker.sweep_duplicate_history(operation, progress, state["running"])
    register = _register(worker)
    if kept:
        # Not listed by the reassessment, yet both copies still served: still visible.
        [entry] = register["2026-12-06"]
        assert entry["unconfirmed_since"] == module.iso(NOW) and entry["attempts"] == 1
        assert progress["duplicate_sweep"]["unconfirmed_failed_pairs"] == 1
    else:
        assert register == {} and progress["duplicate_sweep"]["failed_pairs"] == 0


def test_a_failed_stage_keeps_the_days_entries_and_its_day_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, worker, operation, state = _sweep_worker(tmp_path, monkeypatch)
    earlier = [{"fixture_ids": ["f3", "f4"], "disposition": "FAILED", "refusal":
                "PERMISSION_REFUSED", "blockers": [], "failure": PERMISSION, "attempts": 1,
                "first_failed_at": "2026-12-01T00:00:00+00:00"},
               {"fixture_ids": ["f5", "f6"], "disposition": "AWAITING_EVIDENCE",
                "refusal": None, "blockers": ["OCCURRENCE_UNPROVEN"]}]  # fmt: skip
    module.write_private(
        worker.duplicate_directory() / "duplicate-unresolved.json", {"2026-12-06": earlier}
    )
    monkeypatch.setattr(module.matchday_duplicates, "history_candidate_days", lambda db: [])
    stage = {"stage": "cross_kickoff", "class": "UNEXPECTED", "fixture_ids": [],
             "reason": "broke", "retryable": True}  # fmt: skip
    monkeypatch.setattr(
        module.matchday_duplicates, "resolve_matchday",
        lambda *_, **__: {"dispositions": {}, "remaining": [], "failures": [stage]},
    )  # fmt: skip
    monkeypatch.setattr(worker, "served_count", lambda db, ids: 0)
    progress: dict[str, Any] = {"status": "PENDING"}
    worker.sweep_duplicate_history(operation, progress, state["running"])
    assert _register(worker) == {"2026-12-06": earlier}
    failed_day = progress["duplicate_sweep"]["failed_days"]["2026-12-06"]
    assert failed_day["error"] == "cross_kickoff: UNEXPECTED: broke"
    assert progress["duplicate_sweep"]["failed"][0]["date"] == "2026-12-06"


def test_an_unreachable_database_only_delays_the_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, worker, operation, state = _sweep_worker(tmp_path, monkeypatch)

    def unreachable(**_: Any) -> Any:
        raise psycopg.OperationalError("connection timeout expired")

    monkeypatch.setattr(worker, "connect", unreachable)
    monkeypatch.setattr(worker, "refold_names", lambda: {})
    monkeypatch.setattr(worker, "reconcile_seasons", lambda: {})
    with pytest.raises(module.Prerequisite):
        worker.sweep_duplicate_history(operation, {"status": "PENDING"}, state["running"])


def test_r08_hands_merged_and_queued_days_to_the_history_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from football.product import team_identity_reconciliation as team_identity

    from scripts import release_operation_worker as module

    operation = ledger_operation(id="team-identity")
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "connect", lambda **_: FakeWritableConnection())
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(worker, "require_reviewed_target", lambda running, op: None)
    directory = worker.directory / "operation-evidence" / operation["id"]
    directory.mkdir(parents=True)
    merged = team_identity.PairEvaluation((UUID(int=1), UUID(int=2)))
    merged.status, merged.contract = "ELIGIBLE", team_identity.CONTINUITY_CONTRACT
    merged.survivor, merged.absorbed = UUID(int=1), UUID(int=2)
    (directory / "team-identity-plan.json").write_text(
        json.dumps({"evaluations": [merged.record()]})
    )
    monkeypatch.setattr(
        team_identity, "run_batch",
        lambda db, eligible, limit, budget, *_, **__: {
            "applied": [r.record() | {"apply": {"applied": True}} for r in eligible],
            "stopped": None},
    )  # fmt: skip
    teams: list[set[UUID]] = []
    monkeypatch.setattr(
        module.matchday_duplicates, "days_for_teams",
        lambda db, found: teams.append(set(found)) or [date(2026, 12, 6)],
    )  # fmt: skip
    # Days R08 queued before the sweep was its own operation are handed over too.
    progress: dict[str, Any] = {
        "team_cycle": {"planned_at": NOW.isoformat(), "eligible": 1,
                       "identity": {"database": "football"}},
        "backup_evidence": {"snapshot_id": "s1"},
        "duplicate_days": ["2026-11-30"],
        "duplicate_sweep": {"history_started_at": NOW.isoformat()},
    }  # fmt: skip
    assert not worker.reconcile_team_identities(operation, progress, state["running"])
    # The next step queues the merged teams' days for the sweep, then replans.
    monkeypatch.setattr(worker, "plan_team_identities", lambda *_: False)
    assert not worker.reconcile_team_identities(operation, progress, state["running"])
    assert teams == [{UUID(int=1), UUID(int=2)}]
    assert "duplicate_days" not in progress and "duplicate_sweep" not in progress
    requested = worker.duplicate_directory() / "duplicate-days-requested.json"
    assert json.loads(requested.read_text()) == ["2026-11-30", "2026-12-06"]


@pytest.mark.parametrize("prior_counted", [False, True])
def test_team_identity_receipt_failure_keeps_replay_count_unsaved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prior_counted: bool
) -> None:
    from scripts import release_operation_worker as module

    operation = ledger_operation(id="team-identity")
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    identity = {"database": "football"}
    monkeypatch.setattr(worker, "connect", lambda **_: FakeWritableConnection())
    monkeypatch.setattr(module, "operating_identity", lambda db: identity)
    monkeypatch.setattr(worker, "require_reviewed_target", lambda running, op: None)
    directory = worker.directory / "operation-evidence" / operation["id"]
    directory.mkdir(parents=True)
    module.write_private(directory / "team-identity-plan.json", {"evaluations": []})
    progress = {
        "team_cycle": {"planned_at": NOW.isoformat(), "eligible": 2, "identity": identity},
        "backup_evidence": {"snapshot_id": "s1"},
    }
    result = {
        "applied": [{"apply": {"status": "ALREADY_APPLIED", "applied": False}}] * 2,
        "stopped": None,
    }
    monkeypatch.setattr(module.team_identity, "run_batch", lambda *args, **_: result)

    def unwritable_receipt(path: Path, payload: object) -> None:
        raise OSError("cannot write batch receipt")

    with monkeypatch.context() as failing:
        failing.setattr(module, "write_private", unwritable_receipt)
        with pytest.raises(OSError, match="cannot write batch receipt"):
            worker.reconcile_team_identities(operation, progress, state["running"])
    assert progress["team_cycle"] and progress["backup_evidence"]
    assert "merged" not in progress and "batches" not in progress
    if prior_counted:
        progress.update(merged=2, batches=[{"backup": "s1", "applied": 2}])
        with pytest.raises(Block, match="already has counts for its backup"):
            worker.reconcile_team_identities(operation, progress, state["running"])
        assert progress["merged"] == 2 and progress["team_cycle"]
        return
    assert not worker.reconcile_team_identities(operation, progress, state["running"])
    assert "team_cycle" not in progress and "backup_evidence" not in progress
    assert progress["merged"] == 2
    batch = progress["batches"][-1]
    assert (batch["applied"], batch["replayed"], batch["refused"]) == (0, 2, 0)


def test_a_batch_whose_day_lookup_failed_is_finished_from_its_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8 December 2026: the post-batch day lookup timed out after the batch counts were
    saved, and every retry blocked R08 on the guard for older workers."""
    from scripts import release_operation_worker as module

    operation = ledger_operation(id="team-identity", handler=operations.TEAM_IDENTITY_HANDLER)
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    identity = {"database": "football"}
    monkeypatch.setattr(worker, "connect", lambda **_: FakeWritableConnection())
    monkeypatch.setattr(module, "operating_identity", lambda db: identity)
    monkeypatch.setattr(worker, "require_reviewed_target", lambda running, op: None)
    directory = worker.directory / "operation-evidence" / operation["id"]
    directory.mkdir(parents=True)
    module.write_private(directory / "team-identity-plan.json", {"evaluations": []})
    survivor, absorbed = str(uuid4()), str(uuid4())
    result = {
        "applied": [
            {
                "apply": {"status": "APPLIED", "applied": True},
                "survivor_team_id": survivor,
                "absorbed_team_id": absorbed,
            }
        ],
        "stopped": None,
    }
    monkeypatch.setattr(module.team_identity, "run_batch", lambda *args, **_: result)
    progress: dict[str, Any] = {
        "status": "RUNNING",
        "team_cycle": {"planned_at": NOW.isoformat(), "eligible": 2, "identity": identity},
        "backup_evidence": {"snapshot_id": "s1"},
    }
    lookups: list[set[str]] = []

    def timed_out(db: object, teams: list[Any]) -> list[date]:
        raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    monkeypatch.setattr(module.matchday_duplicates, "days_for_teams", timed_out)
    with pytest.raises(psycopg.errors.QueryCanceled):
        worker.reconcile_team_identities(operation, progress, state["running"])
    # The batch is recorded and closed before the lookup; its teams wait for it.
    saved = json.loads((worker.directory / "operation-status" / "team-identity.json").read_text())
    assert saved["merged"] == 1 and "backup_evidence" not in saved
    assert set(saved["duplicate_teams"]) == {survivor, absorbed}

    # A worker that stopped before that bookkeeping left the backup on the counted batch.
    stranded = saved | {
        "backup_evidence": {"snapshot_id": "s1"},
        "team_cycle": {"planned_at": NOW.isoformat(), "eligible": 2, "identity": identity},
    }
    stranded.pop("duplicate_teams")

    def found(db: object, teams: list[Any]) -> list[date]:
        lookups.append({str(team) for team in teams})
        return [NOW.date()]

    monkeypatch.setattr(module.matchday_duplicates, "days_for_teams", found)
    monkeypatch.setattr(worker, "backup", lambda *args: None)
    assert not worker.reconcile_team_identities(operation, stranded, state["running"])
    assert lookups == [{survivor, absorbed}]
    requested = worker.duplicate_directory() / "duplicate-days-requested.json"
    assert json.loads(requested.read_text()) == [NOW.date().isoformat()]
    assert "duplicate_teams" not in stranded and stranded["merged"] == 1
    assert stranded["team_cycle"]["attempted"] == [absorbed]

    # An operation that blocked on that guard is restarted by the next release.
    blocked = {
        "status": "BLOCKED",
        "following_sha": "a" * 40,
        "failure": {"error": module.RELEASE_HEALED_BLOCKS[0] + " Reconcile it.", "sha": "a" * 40},
    }
    worker.auto_recover(operation, blocked, {"sha": "b" * 40})
    assert blocked["status"] == "PENDING"
    other = {"status": "BLOCKED", "following_sha": "a" * 40, "reason": "Needs review."}
    worker.auto_recover(operation, other, {"sha": "b" * 40})
    assert other["status"] == "BLOCKED"


def test_stale_plan_does_not_preempt_backup_and_resweep_sets_timeout_and_prepare_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """9 December 2026: while a backup job ran, the plan crossed TEAM_PLAN_MAX_AGE, so
    reassess_duplicates preempted the backup, timed out at 15s on history_candidate_days,
    and attributed QueryCanceled (57014) to the still-running backup stage."""
    from scripts import release_operation_worker as module

    operation = ledger_operation(id="team-identity", handler=operations.TEAM_IDENTITY_HANDLER)
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    identity = {"name": "football"}
    stale_at = (NOW - module.TEAM_PLAN_MAX_AGE - timedelta(minutes=2)).isoformat()
    old_sweep = (NOW - module.DUPLICATE_RESWEEP_AFTER - timedelta(hours=1)).isoformat()

    # 1. An in-flight or finished backup_job is not preempted by a stale plan.
    adopted: list[str] = []

    def adopt_backup(key: str, ident: dict[str, Any], prog: dict[str, Any]) -> None:
        adopted.append(key)
        prog["backup_evidence"] = {"snapshot_id": "s1"}

    monkeypatch.setattr(worker, "backup", adopt_backup)
    progress: dict[str, Any] = {
        "status": "RUNNING",
        "team_cycle": {"planned_at": stale_at, "eligible": 2, "identity": identity},
        "backup_job": {"job_id": "j1"},
        "duplicate_sweep": {"history_started_at": old_sweep},
    }
    assert not worker.reconcile_team_identities(operation, progress, state["running"])
    assert adopted == ["team-identity"]

    # 2. The history sweep (its own operation now) opens its discovery connection with
    # a longer statement_timeout, and a timeout there is an ordinary retried failure.
    module, sweeper, sweep_operation, sweep_state = _sweep_worker(tmp_path / "sweep", monkeypatch)
    limits: list[str] = []

    def recording(**options: Any) -> FakeWritableConnection:
        limits.append(options.get("statement_timeout", "15s"))
        return FakeWritableConnection()

    monkeypatch.setattr(sweeper, "connect", recording)

    def fail_history(db: object) -> list[date]:
        assert limits[-1] == "10min", limits
        raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    monkeypatch.setattr(module.matchday_duplicates, "history_candidate_days", fail_history)
    with pytest.raises(psycopg.errors.QueryCanceled):
        sweeper.sweep_duplicate_history(
            sweep_operation, {"status": "PENDING"}, sweep_state["running"]
        )


@pytest.mark.parametrize("handler", ["team-identity-reconciliation@1", "verify-migration-ledger@1"])
def test_only_a_standing_handler_follows_a_release_that_changed_its_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    operation = ledger_operation(id="standing", handler=handler)
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    running = {"sha": "b" * 40, "release_id": "r2", "verified": True}
    executed: list[str] = []
    monkeypatch.setattr(worker, "compatible", lambda op, activation, live: False)
    monkeypatch.setattr(worker, "resume_conflicts", lambda *_: {"worker.py"})
    monkeypatch.setattr(
        "scripts.release_operation_resume.compare",
        lambda *_: {"missing_migrations": [1], "unexpected_migrations": []},
    )
    monkeypatch.setattr(worker, "reconcile_disposition", lambda op, activation, progress: False)
    for name in ("resume_reviewed_operation", "resume_live_job"):
        monkeypatch.setattr(worker, name, lambda op, progress: None)
    monkeypatch.setattr(worker, "accept_retry", lambda key, progress: None)
    monkeypatch.setattr(
        worker, "execute", lambda op, activation, progress, live: executed.append(live["sha"])
    )
    progress: dict[str, Any] = {"status": "BLOCKED", "reason": "earlier release"}
    worker.run_operation(operation, state["operation_activation"]["standing"], progress, running)
    if operations.HANDLERS[handler].follows_release:
        assert executed == ["b" * 40] and progress["following_sha"] == "b" * 40
        assert [entry["sha"] for entry in progress["followed_releases"]] == ["b" * 40]
    else:
        assert executed == [] and progress["status"] == "BLOCKED"
        assert "live Goose ledger requires review" in progress["reason"]
        assert len(progress["declaration_sha256"]) == 64


@pytest.mark.parametrize(
    ("change", "compatible"),
    [
        ("reviewed", True),
        ("unrelated change", True),
        ("missing review", False),
        ("invalid review", False),
        ("other activation", False),
        ("other operation", False),
        ("unreviewed dependency", False),
        ("changed blob", False),
        ("changed mode", False),
        ("changed extra dependency", False),
        ("later migration", False),
        ("unexpected applied version", False),
        ("missing applied version", False),
    ],
)
def test_reviewed_resume_is_bound_to_activation_code_and_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, compatible: bool
) -> None:
    from scripts import release_operation_worker as module

    operation = ledger_operation(id="example", handler=operations.EXTERNAL_FIXTURE_HANDLER)
    worker = stub_worker(tmp_path, serving_state(operation, releases=[]))
    base, live = "a" * 40, "b" * 40
    activation = {"serving_sha": base}
    path = "scripts/release_operation_worker.py"
    migration = "infrastructure/migrations/20261202011526_resolution_case_dispositions.sql"
    extra = "python/football/src/football/product/resolution_dispositions.py"
    entries = {
        path: "100644 " + "c" * 40,
        migration: "100644 " + "d" * 40,
        extra: "100644 " + "e" * 40,
    }
    review = {
        "version": 1,
        "declaration_sha256": module.declaration_digest(operation, activation),
        "paths": entries.copy(),
        "applied_only_migrations": [202610220100],
    }
    record_path = "infrastructure/release/operation-resumes/example.json"
    if change == "other activation":
        activation = {"serving_sha": "f" * 40}
    if change == "other operation":
        operation = {**operation, "id": "other"}
    addition = {
        "unrelated change": ["docs/README.md"],
        "unreviewed dependency": ["scripts/release_operations.py"],
        "later migration": ["infrastructure/migrations/20261203000000_other.sql"],
    }.get(change, [])
    paths = [path, migration, extra, *addition]
    entries.update(
        {
            "changed blob": {path: "100644 " + "f" * 40},
            "changed mode": {path: "100755 " + "c" * 40},
            "changed extra dependency": {extra: "100644 " + "f" * 40},
        }.get(change, {})
    )

    def git(*args: str) -> str:
        if args == ("diff", "--name-only", "--no-renames", "-z", activation["serving_sha"], live):
            return "\0".join(paths)
        assert args == (
            "--literal-pathspecs",
            "ls-tree",
            "--full-tree",
            "-z",
            live,
            "--",
            *sorted(entries),
        )
        return "\0".join(
            f"{mode} blob {blob}\t{filename}"
            for filename, value in entries.items()
            for mode, blob in [value.split()]
        )

    def show(commit: str, filename: str) -> str | None:
        assert commit == live
        if filename != record_path or change == "missing review":
            return None
        return "{}" if change == "invalid review" else json.dumps(review)

    applied = {
        "unexpected applied version": [202610220100, 20261202011526, 20261203000000],
        "missing applied version": [202610220100],
    }.get(change, [202610220100, 20261202011526])
    mirror = tmp_path / "mirror"
    monkeypatch.setattr(
        worker.agent, "git", SimpleNamespace(run=git, show=show, mirror=mirror), raising=False
    )
    monkeypatch.setattr(
        worker.agent, "database", SimpleNamespace(applied=lambda: applied), raising=False
    )
    monkeypatch.setattr(module, "migration_blobs", lambda *args: {20261202011526: "blob"})
    assert worker.compatible(operation, activation, {"sha": live}) == compatible


def test_a_terminal_failure_always_offers_the_owner_a_retry(tmp_path: Path) -> None:
    """30 November 2026: a ValueError left the team reconciliation FAILED without a
    retry token, so Admin showed no Retry and the operation could never resume."""
    operation = ledger_operation(id="any-failure")
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    progress: dict[str, Any] = {"status": "RUNNING"}
    worker.record_failure("any-failure", progress, ValueError("bad batch"))
    assert progress["status"] == "FAILED" and progress["retry_token"]
    # A failure recorded before tokens were issued gets one; nothing reruns by itself.
    legacy: dict[str, Any] = {"status": "FAILED", "reason": "ValueError"}
    worker.accept_retry("any-failure", legacy)
    assert legacy["status"] == "FAILED" and legacy["retry_token"]


def test_a_failed_standing_operation_recovers_once_per_release_with_bounded_retries(
    tmp_path: Path,
) -> None:
    """7 December 2026: one refused commit left R08 FAILED until a manual Retry."""
    from scripts.release_agent import Config
    from scripts.release_operation_worker import AUTO_RECOVERY_LIMIT

    operation = ledger_operation(id="r08", handler=operations.TEAM_IDENTITY_HANDLER)
    worker = stub_worker(tmp_path, serving_state(operation, releases=[]))
    worker.agent.config.max_attempts = Config.max_attempts  # type: ignore[attr-defined]
    worker.agent.config.retry_seconds = 300  # type: ignore[attr-defined]
    error = psycopg.errors.CheckViolation()
    # A standing operation retries any error from its checkpoint with bounded backoff.
    progress: dict[str, Any] = {"status": "RUNNING", "following_sha": "a" * 40}
    worker.record_failure("r08", progress, error, standing=True)
    assert progress["status"] == "RETRY_SCHEDULED" and progress["retry_attempts"] == 1
    progress["retry_attempts"] = Config.max_attempts - 1
    worker.record_failure("r08", progress, error, standing=True)
    assert progress["status"] == "FAILED" and progress["failure"]["sha"] == "a" * 40
    # The same release never restarts it; each later release restarts it once.
    worker.auto_recover(operation, progress, {"sha": "a" * 40})
    assert progress["status"] == "FAILED"
    for n in range(1, AUTO_RECOVERY_LIMIT + 1):
        sha = str(n) * 40
        worker.auto_recover(operation, progress, {"sha": sha})
        assert progress["status"] == "PENDING" and "retry_token" not in progress
        worker.auto_recover(operation, progress, {"sha": sha})  # no second restart
        progress["following_sha"] = sha
        # A transient failure after the restart is retried with backoff, not final.
        worker.record_failure("r08", progress, subprocess.TimeoutExpired("sh", 15), standing=True)
        assert progress["status"] == "RETRY_SCHEDULED" and progress["retry_attempts"] == 1
        progress["retry_attempts"] = Config.max_attempts - 1
        worker.record_failure("r08", progress, error, standing=True)
        assert progress["status"] == "FAILED" and progress["retry_token"]
    # The circuit breaker leaves it for the owner's Retry.
    worker.auto_recover(operation, progress, {"sha": "f" * 40})
    assert progress["status"] == "FAILED"
    assert len(progress["auto_recoveries"]) == AUTO_RECOVERY_LIMIT
    # One-time operations and owner pauses are never restarted.
    one_time = ledger_operation(id="once")
    failed = {"status": "FAILED", "following_sha": "a" * 40}
    worker.auto_recover(one_time, failed, {"sha": "b" * 40})
    assert failed["status"] == "FAILED"
    paused = {"status": operations.PAUSED, "following_sha": "a" * 40}
    worker.auto_recover(operation, paused, {"sha": "b" * 40})
    assert paused["status"] == operations.PAUSED


PLANNING = (
    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",
    "SET LOCAL statement_timeout = '5min'",
)


def test_external_replay_planning_alone_gets_the_longer_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read-only snapshot raises its statement limit; the write connection keeps 15 s."""
    from scripts import release_operation_worker as module

    operation = ledger_operation(id="v3-external-fixture-resolution")
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    prediction = UUID(int=1)
    audit = worker.directory / "operation-evidence" / operation["id"]
    audit.mkdir(parents=True)
    write_private(
        audit / "before.json",
        {"cases": [{"prediction_id": str(prediction)}], "database": {"database": "football"}},
    )
    sessions: list[tuple[bool, list[str]]] = []

    class Database(FakeConnection):
        def __init__(self, read_only: bool) -> None:
            self.statements: list[str] = []
            sessions.append((read_only, self.statements))

        def execute(self, sql: str, params: object = None) -> None:
            self.statements.append(sql)

        def transaction(self):
            return nullcontext()

    def apply(db, at, preview):
        assert sessions[-1][0] is False
        return {"outcomes": {}}

    monkeypatch.setattr(worker, "connect", lambda read_only=True: Database(read_only))
    monkeypatch.setattr(worker, "backup", lambda *args: None)
    monkeypatch.setattr(worker, "require_reviewed_target", lambda *args: None)
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(module, "check_v4_protections", lambda db: None)
    monkeypatch.setattr(external_fixtures, "replay_terminal_dispositions", lambda *args: {})
    monkeypatch.setattr(
        external_fixtures, "plan", lambda db, picks: {"cases": [], "evidence_sha256": "e" * 64}
    )
    monkeypatch.setattr(external_fixtures, "lock_replay_cases", lambda *args: {})
    monkeypatch.setattr(external_fixtures, "apply_batch", apply)
    monkeypatch.setattr(external_fixtures, "confirmed_duplicate_members", lambda *args: [])
    progress: dict[str, Any] = {"status": "PENDING"}
    activation = {"cutoff": NOW.isoformat()}
    assert worker.reconcile_external_fixtures(operation, activation, progress, state["running"])
    assert progress["next_prediction"] == 1
    (planning, planned), (writing, written) = sessions
    assert (planning, writing) == (True, False)
    assert tuple(planned) == PLANNING
    assert not any("statement_timeout" in sql for sql in written)


def test_external_fixture_replay_checkpoints_committed_batch_and_converges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    operation = ledger_operation(
        id="v3-external-fixture-resolution",
        handler=operations.EXTERNAL_FIXTURE_HANDLER,
        migrations=["20261201015741"],
    )
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    prediction = UUID(int=1)
    duplicate = UUID(int=2)
    events: list[str] = []
    calls = {"apply": 0, "inventory": 0}

    class Database(FakeConnection):
        def execute(self, command: str, params: tuple[Any, ...] = ()) -> Any:
            if command in PLANNING:
                return None
            assert "FROM football.fixture_identity_resolutions" in command
            versions = list(external_fixtures._DUPLICATE_RESOLUTION_VERSIONS)
            assert params == ([duplicate], versions, NOW)
            assert calls["apply"] > 0
            return self

        def fetchall(self) -> list[tuple[str]]:
            return [(str(duplicate),)]

        def transaction(self):
            return nullcontext()

    def inventory(db, picks):
        calls["inventory"] += 1
        assert picks == [prediction]
        return {"cases": [{"prediction_id": str(prediction)}], "counts": []}

    def plan(db, picks):
        events.append("dry run")
        duplicates = (
            []
            if calls["apply"]
            else [
                {
                    "classification": external_fixtures.AUTO_ELIGIBLE,
                    "fixtures": [str(duplicate)],
                }
            ]
        )
        return {"duplicates": duplicates, "evidence_sha256": "e" * 64}

    def apply(db, requested_at, preview):
        events.append("apply")
        calls["apply"] += 1
        return {"duplicate_resolutions": int(calls["apply"] == 1)}

    monkeypatch.setattr(worker, "connect", lambda **_: Database())
    monkeypatch.setattr(worker, "backup", lambda *args: events.append("backup"))
    monkeypatch.setattr(worker, "require_reviewed_target", lambda *args: None)
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(module, "check_v4_protections", lambda db: None)
    monkeypatch.setattr(external_fixtures, "open_cases", lambda db, cutoff: [prediction])
    monkeypatch.setattr(external_fixtures, "inventory", inventory)
    monkeypatch.setattr(external_fixtures, "plan", plan)
    monkeypatch.setattr(external_fixtures, "apply_batch", apply)
    monkeypatch.setattr(external_fixtures, "lock_replay_cases", lambda *args: {})
    monkeypatch.setattr(external_fixtures, "replay_terminal_dispositions", lambda *args: {})
    monkeypatch.setattr(
        worker,
        "verify_external_fixtures",
        lambda *args: events.append("verify") or True,
    )
    activation = {"cutoff": NOW.isoformat()}
    running = state["running"]
    original: dict[str, Any] = {"status": "PENDING"}

    def interrupt_receipt(path: Path, value: dict[str, Any]) -> None:
        if "applied" in value:
            raise OSError("interrupted before applied receipt")
        write_private(path, value)

    # The database commit can outlive the process even before the applied receipt.
    with monkeypatch.context() as interrupted:
        interrupted.setattr(module, "write_private", interrupt_receipt)
        with pytest.raises(OSError, match="before applied receipt"):
            worker.reconcile_external_fixtures(operation, activation, original.copy(), running)
    progress = original.copy()
    assert worker.reconcile_external_fixtures(operation, activation, progress, running)
    assert progress["confirmed_duplicate_members"] == [str(duplicate)]
    assert progress["duplicate_resolutions"] == 1
    assert progress["next_prediction"] == 1

    # Lose the cursor update after the applied receipt reached disk.
    progress = original.copy()
    assert worker.reconcile_external_fixtures(operation, activation, progress, running)
    assert calls == {"apply": 2, "inventory": 1}
    assert progress["confirmed_duplicate_members"] == [str(duplicate)]
    assert progress["duplicate_resolutions"] == 1
    assert progress["next_prediction"] == 1

    assert worker.reconcile_external_fixtures(operation, activation, progress, running)
    assert events == [
        "dry run",
        "backup",
        "apply",
        "dry run",
        "backup",
        "apply",
        "dry run",
        "verify",
    ]


def test_external_replay_skips_cases_terminalized_after_the_frozen_census(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    operation = ledger_operation(id="v3-external-fixture-resolution")
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    prediction = UUID(int=1)
    key = str(prediction)
    terminal = {key: "TERMINAL_REJECTED"}
    frozen = {"prediction_id": key}
    audit = worker.directory / "operation-evidence" / operation["id"]
    audit.mkdir(parents=True)
    write_private(audit / "before.json", {"cases": [frozen], "database": {"database": "football"}})

    class Database(FakeConnection):
        def execute(self, sql: str) -> None:
            assert sql in PLANNING

        def transaction(self):
            return nullcontext()

    def plan(db, picks):
        assert picks == []
        return {"cases": [], "duplicates": [], "evidence_sha256": "e" * 64}

    def apply(db, at, preview):
        assert preview["cases"] == [] and preview["duplicates"] == []
        assert preview["terminal_dispositions"] == terminal
        return {"outcomes": {}}

    monkeypatch.setattr(worker, "connect", lambda **_: Database())
    monkeypatch.setattr(worker, "backup", lambda *args: None)
    monkeypatch.setattr(worker, "require_reviewed_target", lambda *args: None)
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(module, "check_v4_protections", lambda db: None)
    monkeypatch.setattr(external_fixtures, "replay_terminal_dispositions", lambda *args: terminal)
    monkeypatch.setattr(external_fixtures, "plan", plan)
    monkeypatch.setattr(external_fixtures, "apply_batch", apply)
    progress = {"status": "PENDING"}
    activation = {"cutoff": NOW.isoformat()}
    monkeypatch.setattr(external_fixtures, "lock_replay_cases", lambda *args: {})
    with pytest.raises(module.Retry, match="disposition changed"):
        worker.reconcile_external_fixtures(operation, activation, progress, state["running"])
    assert "next_prediction" not in progress
    monkeypatch.setattr(external_fixtures, "lock_replay_cases", lambda *args: terminal)
    assert worker.reconcile_external_fixtures(operation, activation, progress, state["running"])
    assert progress["next_prediction"] == 1
    row = frozen | {
        "source_code": "test",
        "competition_text": "Test League",
        "effective_match_status": "UNMATCHED",
        "reason": "MULTIPLE_CANDIDATES",
    }
    dispositions = external_fixtures.dispositions(
        {"cases": [row]}, {"cases": [row], "terminal_dispositions": terminal}, []
    )
    assert dispositions[0]["disposition"] == "TERMINAL_REJECTED"


def test_external_fixture_verification_requires_a_fresh_policy_fixpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    key = "v3-external-fixture-resolution"
    operation = ledger_operation(id=key)
    worker = stub_worker(tmp_path, serving_state(operation, releases=[]))
    prediction = UUID(int=1)
    row = {
        "prediction_id": str(prediction),
        "source_code": "test",
        "competition_text": "Test League",
        "effective_match_status": "UNMATCHED",
        "classification": "NEEDS_REVIEW",
        "reason": "MULTIPLE_CANDIDATES",
        "queued": False,
    }
    before = {"cases": [row], "original_total": 1, "database": {"database": "football"}}
    audit = worker.directory / "operation-evidence" / key
    audit.mkdir(parents=True)
    monkeypatch.setattr(external_fixtures, "open_cases", lambda db, cutoff: [prediction])
    monkeypatch.setattr(external_fixtures, "verify_preservation", lambda *args: None)
    monkeypatch.setattr(external_fixtures, "replay_terminal_dispositions", lambda *args: {})
    monkeypatch.setattr(
        external_fixtures, "inventory", lambda db, picks: {"cases": [row], "counts": []}
    )
    verified_through = NOW + timedelta(minutes=10)
    database = FakeConnection()
    monkeypatch.setattr(
        database,
        "execute",
        lambda query: SimpleNamespace(fetchone=lambda: (verified_through,)),
        raising=False,
    )
    pending_days = ["2026-11-18"]
    monkeypatch.setattr(external_fixtures, "pending_work", lambda *args: (pending_days, []))
    case = {
        "prediction_id": str(prediction),
        "action_required": True,
        "reason": "UNIQUE_SAME_DAY",
        "target": str(UUID(int=2)),
    }
    monkeypatch.setattr(
        module.external_fixtures,
        "plan",
        lambda db, picks: {"cases": [case], "duplicates": [], "evidence_sha256": "a" * 64},
    )
    progress: dict[str, Any] = {"status": "PENDING", "next_prediction": 1}
    running = {"sha": "a" * 40}

    def verify() -> bool:
        return worker.verify_external_fixtures(
            database, key, before, [prediction], progress, running, NOW, 25
        )

    with pytest.raises(Prerequisite, match="1 external context days"):
        verify()
    pending_days.clear()
    assert verify()
    assert progress["verify_at"] == 25
    assert not (audit / "after.json").exists()

    assert verify()
    assert progress["status"] == "PENDING"
    assert progress["next_prediction"] == 0
    assert progress["measurements"]["safely_resolvable"] == 1

    progress["next_prediction"] = 1
    assert verify()
    with pytest.raises(Block, match="remain after reprocessing"):
        verify()

    row["reason"] = "CANONICAL_IDENTITY_UNRESOLVED"
    case.update(action_required=False, reason="CANONICAL_IDENTITY_UNRESOLVED", target=None)
    assert verify()
    assert verify()
    assert progress["status"] == "COMPLETED"
    assert progress["measurements"]["safely_resolvable"] == 0
    receipt = json.loads((audit / "after.json").read_text())
    assert receipt["open_cases"] == [case]
    assert receipt["verified_through"] == verified_through.isoformat()
    assert receipt["newly_opened_dispositions"] == []
    assert receipt["dispositions"] == [
        {
            "source": "test",
            "competition": "Test League",
            "reason": "CANONICAL_IDENTITY_UNRESOLVED",
            "disposition": "REMAINING",
            "count": 1,
        }
    ]


def test_external_fixture_replay_appends_a_post_activation_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    key = "v3-external-fixture-resolution"
    operation = ledger_operation(id=key, handler=operations.EXTERNAL_FIXTURE_HANDLER)
    worker = stub_worker(tmp_path, serving_state(operation, releases=[]))
    audit = worker.directory / "operation-evidence" / key
    original, arrival = UUID(int=1), UUID(int=2)
    baseline = {"prediction_id": str(original)}
    supplemental = {"prediction_id": str(arrival), "prediction_digest": "arrival digest"}
    verified_through = NOW + timedelta(minutes=10)
    arrival_collected = NOW + timedelta(minutes=1)
    planned: list[list[UUID]] = []

    class Database(FakeConnection):
        def execute(self, command: str) -> SimpleNamespace:
            if command in PLANNING:
                return SimpleNamespace()
            assert command == "SELECT transaction_timestamp()"
            return SimpleNamespace(fetchone=lambda: (verified_through,))

    def open_cases(db, cutoff):
        return [original, arrival] if cutoff >= arrival_collected else [original]

    def inventory(db, picks):
        return {
            "cases": [{original: baseline, arrival: supplemental}[pick] for pick in picks],
            "counts": [],
        }

    def plan(db, picks):
        planned.append(picks)
        return {"cases": [], "duplicates": [], "evidence_sha256": "e" * 64}

    def interrupted_backup(*args):
        raise InterruptedError

    monkeypatch.setattr(worker, "connect", lambda **_: Database())
    monkeypatch.setattr(module, "operating_identity", lambda db: {"database": "football"})
    monkeypatch.setattr(module, "check_v4_protections", lambda db: None)
    monkeypatch.setattr(module.external_fixtures, "open_cases", open_cases)
    monkeypatch.setattr(module.external_fixtures, "inventory", inventory)
    monkeypatch.setattr(module.external_fixtures, "verify_preservation", lambda *args: None)
    monkeypatch.setattr(module.external_fixtures, "pending_work", lambda *args: ([], []))
    monkeypatch.setattr(external_fixtures, "replay_terminal_dispositions", lambda *args: {})
    monkeypatch.setattr(module.external_fixtures, "plan", plan)
    monkeypatch.setattr(worker, "backup", interrupted_backup)

    # The first case was applied and its cursor persisted before the verifier ran.
    progress = {"next_prediction": 1}
    activation = {"cutoff": NOW.isoformat()}
    running = {"sha": "a" * 40}
    saved_progress = progress.copy()
    assert worker.reconcile_external_fixtures(operation, activation, progress, running)
    assert json.loads((audit / "before.json").read_text())["cases"] == [baseline]
    assert json.loads((audit / "discovered.json").read_text()) == [supplemental]
    assert progress["next_prediction"] == 1

    # Simulate losing the status write after the supplemental digests reached disk.
    with pytest.raises(InterruptedError):
        worker.reconcile_external_fixtures(operation, activation, saved_progress, running)
    assert planned == [[arrival]]


def test_detect_mother_pr_uses_authoritative_signals_and_rejects_ordinary_prs() -> None:
    ordinary = operations.detect_mother_pr(
        {"number": 100, "head_ref": "feat/ordinary", "labels": [], "body": "Regular PR"},
        registrations=[{"mode": "PRIMARY", "mother_pr": "", "integration_branch": ""}],
        child_merge_count=0,
    )
    assert ordinary["is_mother_pr"] is False
    assert ordinary["signals"] == []

    # Branch name alone without child merges or registration/label/body is not sufficient.
    uncorroborated = operations.detect_mother_pr(
        {"number": 101, "head_ref": "integration/999-test", "labels": [], "body": ""},
        registrations=[],
        child_merge_count=0,
    )
    assert uncorroborated["is_mother_pr"] is False

    # Programme registration + label + integration body + child merges.
    mother = operations.detect_mother_pr(
        {
            "number": 1019,
            "head_ref": "integration/1018-soccerway-integrity-perf-coverage",
            "labels": ["mother-pr"],
            "body": "Integration branch for task #1018. Child PRs merge here.",
        },
        registrations=[
            {
                "issue_number": 1018,
                "mode": "INTEGRATION",
                "mother_pr": "1019",
                "integration_branch": "integration/1018-soccerway-integrity-perf-coverage",
            }
        ],
        child_merge_count=3,
    )
    assert mother["is_mother_pr"] is True
    assert mother["task_issue"] == 1018
    assert set(mother["signals"]) == {
        "programme_registration",
        "mother_pr_label",
        "integration_body",
        "integration_branch_child_merges",
    }


def test_resolve_mother_pr_operations_filters_deduplicates_and_preserves_safeguards() -> None:
    drain_op = {
        "id": "soccerway-remediation-drain-1018",
        "handler": "result-recovery-drain@1",
        "classification": "AUTOMATIC",
        "lifecycle": "TEMPORARY",
        "purpose": "Run drain",
        "environment": "operating",
        "database": "football",
        "resources": {
            "read": [],
            "write": [
                "historical_recovery_ledger",
                "fixtures",
                "fixture_observations",
                "external_predictions",
            ],
        },
        "migrations": ["20261122160000"],
        "depends_on": [],
    }
    overlap_op = drain_op | {"id": "soccerway-remediation-drain-duplicate", "issues": [1018]}
    dependent_op = ledger_operation(
        id="after-drain",
        depends_on=["soccerway-remediation-drain-duplicate"],
        migrations=["20261122160000"],
        lifecycle="TEMPORARY",
        resources={"read": ["migration_ledger"], "write": []},
    )
    completed_op = ledger_operation(
        id="already-done",
        migrations=[VERSION],
        lifecycle="TEMPORARY",
        resources={"read": ["migration_ledger"], "write": []},
    )
    existing_defs = {completed_op["id"]: completed_op}
    existing_prog = {
        completed_op["id"]: {"status": "COMPLETED", "completed_at": "2026-12-01T00:00:00Z"}
    }

    manifests = [
        ("infrastructure/release/operations/child-none.json", manifest()),
        ("infrastructure/release/operations/completed.json", manifest(completed_op)),
        ("infrastructure/release/operations/drain.json", manifest(drain_op)),
        ("infrastructure/release/operations/overlap.json", manifest(overlap_op)),
        ("infrastructure/release/operations/dependent.json", manifest(dependent_op)),
    ]
    accepted, summary = operations.resolve_mother_pr_operations(
        "a" * 40,
        1019,
        manifests,
        {VERSION, "20261122160000"},
        existing_defs,
        existing_prog,
    )
    assert not summary["blockers"]
    assert summary["ignored_none_manifests"] == 1
    assert [op["id"] for op in accepted] == [
        "soccerway-remediation-drain-1018",
        "after-drain",
    ]
    # Dependent's depends_on was remapped to the canonical deduplicated ID.
    assert accepted[1]["depends_on"] == ["soccerway-remediation-drain-1018"]
    reasons = {item["id"]: item["reason"] for item in summary["skipped_operations"]}
    assert reasons == {
        "already-done": "ALREADY_COMPLETED",
        "soccerway-remediation-drain-duplicate": "OVERLAPPING_OPERATION",
    }

    # Malformed declarations are surfaced as blockers, never silently discarded.
    bad_accepted, bad_summary = operations.resolve_mother_pr_operations(
        "a" * 40,
        1019,
        [("infrastructure/release/operations/bad.json", "{not-json")],
        {VERSION},
        {},
        {},
    )
    assert bad_accepted == []
    assert bad_summary["blockers"][0]["code"] == "MALFORMED_DECLARATION"


def test_a_review_stop_is_not_rerun_restarted_or_replanned_until_the_owner_retries(
    tmp_path: Path,
) -> None:
    """#1163: a recorded "stays stopped until reviewed" was BLOCKED, which each run
    executes again, so the worker replanned the same failed work without review."""
    from scripts.release_operation_worker import ReviewRequired

    operation = ledger_operation(id="r08", handler=operations.TEAM_IDENTITY_HANDLER)
    worker = stub_worker(tmp_path, serving_state(operation, releases=[]))
    progress: dict[str, Any] = {"status": "RUNNING", "following_sha": "a" * 40}
    worker.record_failure("r08", progress, ReviewRequired("3 merge units failed"), standing=True)
    token = progress["retry_token"]
    assert progress["status"] == "FAILED" and progress["review_required"]
    assert progress["reason"].startswith("Review required: 3 merge units failed")
    assert {"FAILED"} <= operations.TERMINAL  # no run executes it again
    # No new release restarts it by itself.
    worker.auto_recover(operation, progress, {"sha": "b" * 40})
    assert progress["status"] == "FAILED" and progress["retry_token"] == token
    # Only the owner's Retry ends the review, and the ledger records it.
    requests = worker.directory / "requests"
    requests.mkdir(parents=True, mode=0o700)
    path = requests / f"operation-retry-{token}.json"
    path.write_text(json.dumps({"request_id": token, "operation_id": "r08"}))
    path.chmod(0o600)
    worker.accept_retry("r08", progress)
    assert progress["status"] == "PENDING" and "review_required" not in progress
    kinds = [kind for kind, _ in worker.agent.events]  # type: ignore[attr-defined]
    assert kinds == ["OPERATION_REVIEW_REQUIRED", "OPERATION_REVIEWED"]


def test_owner_releases_a_quarantined_merge_only_with_a_named_review(tmp_path: Path) -> None:
    """#1163: a release is a reviewed file per reversal decision; anything else holds."""
    from scripts.release_operation_worker import TEAM_MERGE_REVIEWS, release_team_merge

    worker = stub_worker(tmp_path, serving_state(releases=[]))
    assert worker.released_team_merges() == frozenset()
    decision = UUID(int=7)
    path = release_team_merge(worker.directory, decision, "  reviewed: AWARDED copy fixed  ")
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert json.loads(path.read_text())["reference"] == "reviewed: AWARDED copy fixed"
    # A file naming another decision, or with no reference, releases nothing.
    reviews = worker.directory / TEAM_MERGE_REVIEWS
    for name, body in ((UUID(int=8), {"reversal_decision_id": str(UUID(int=9))}),
                       (UUID(int=9), {"reversal_decision_id": str(UUID(int=9)),
                                      "outcome": "RELEASE", "reference": " "})):  # fmt: skip
        (reviews / f"{name}.json").write_text(json.dumps(body | {"outcome": "RELEASE"}))
        (reviews / f"{name}.json").chmod(0o600)
    assert worker.released_team_merges() == frozenset({decision})
    progress: dict[str, Any] = {}
    held = {"reversal_decision_id": "r1", "reason": "x after-merge check failed: Y",
            "reversed_at": NOW.isoformat()}  # fmt: skip
    worker.sync_quarantine("r08", progress, [held])
    worker.sync_quarantine("r08", progress, [held])  # each event once
    kinds = [kind for kind, _ in worker.agent.events]  # type: ignore[attr-defined]
    assert kinds == ["TEAM_MERGE_QUARANTINED", "TEAM_MERGE_RELEASED"]
    assert progress["quarantine"]["held"] == 1 and progress["quarantine"]["released"] == 1


def test_a_refused_pair_is_retried_once_each_time_its_provider_regains_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR D (#1201): no daily wait once access returns, and no retry while still refused."""
    module, worker, operation, state = _sweep_worker(tmp_path, monkeypatch)
    refused = {**PERMISSION, "operation": "CANONICAL", "level": "NONE"}
    entry = {"fixture_ids": ["f3", "f4"], "disposition": "FAILED",
             "refusal": "PERMISSION_REFUSED", "blockers": [], "failure": refused,
             "attempts": 1, "first_seen_at": module.iso(NOW)}  # fmt: skip
    module.write_private(
        worker.duplicate_directory() / "duplicate-unresolved.json", {"2026-12-06": [entry]}
    )
    # A sweep finished an hour ago: only the retry can bring the day back before tomorrow.
    progress: dict[str, Any] = {"status": "WAITING_FOR_PREREQUISITES", "duplicate_sweep": {
        "history_started_at": module.iso(NOW - timedelta(hours=1)),
        "completed_at": module.iso(NOW - timedelta(minutes=30))}}  # fmt: skip
    access = {"level": "NONE", "seq": 7}
    asked: list[tuple[str, str]] = []

    def permission(db: object, provider: str, operation_name: str) -> Any:
        asked.append((provider, operation_name))
        return module.provider_admission.ProviderPermission(
            provider, operation_name, access["level"], (), access["seq"]
        )

    monkeypatch.setattr(module.provider_admission, "provider_permission", permission)
    resolved: list[date] = []
    outcome: dict[str, Any] = {"failures": [refused]}

    def resolve(db: object, day: date, zone: str, *, prerequisites: bool) -> dict[str, Any]:
        resolved.append(day)
        return {"dispositions": {}, "remaining": [], **outcome}

    monkeypatch.setattr(module.matchday_duplicates, "resolve_matchday", resolve)
    sweep = partial(worker.sweep_duplicate_history, operation, progress, state["running"])

    sweep()  # still suspended: nothing is retried
    assert asked == [("fotmob", "CANONICAL")] and resolved == []

    access.update(level="FULL", seq=8)  # the owner restores FotMob
    sweep()
    assert resolved == [date(2026, 12, 6)]
    held = _register(worker)["2026-12-06"][0]
    assert (held["disposition"], held["attempts"], held["retried_at_seq"]) == ("FAILED", 2, 8)
    assert progress["duplicate_sweep"]["permission_retry"]["pairs"] == {"fotmob": 1}
    assert "Last permission retry" in progress["reason"]

    sweep()  # refused again under the same decision: it waits for the next one
    assert resolved == [date(2026, 12, 6)]

    access.update(seq=9)
    outcome["failures"] = []  # the next decision lets it through
    sweep()
    assert resolved == [date(2026, 12, 6)] * 2
    assert "2026-12-06" not in _register(worker)


def test_resolution_recovery_operation_handlers_and_dependency_sequence() -> None:
    from scripts.release_operations import (
        HANDLERS,
        RETRY_RECOVERABLE_MAPPINGS_HANDLER,
        SETTLE_EXTERNAL_PREDICTIONS_HANDLER,
        check_handler_contract,
        parse_manifest,
        validate_graph,
    )

    check_handler_contract(HANDLERS)
    assert RETRY_RECOVERABLE_MAPPINGS_HANDLER in HANDLERS
    assert SETTLE_EXTERNAL_PREDICTIONS_HANDLER in HANDLERS

    manifest = json.dumps(
        {
            "version": 1,
            "classification": "REQUIRED",
            "operations": [
                {
                    "id": "verify-resolution-missing-club-countries-and-divisions",
                    "handler": "verify-migration-ledger@1",
                    "classification": "AUTOMATIC",
                    "purpose": "Verify migration.",
                    "environment": "operating",
                    "database": "football",
                    "migrations": ["20261216070735"],
                    "depends_on": [],
                },
                {
                    "id": "retry-resolution-recoverable-mappings",
                    "handler": RETRY_RECOVERABLE_MAPPINGS_HANDLER,
                    "classification": "AUTOMATIC",
                    "purpose": "Refresh aliases and retry recoverable mappings.",
                    "environment": "operating",
                    "database": "football",
                    "migrations": [],
                    "depends_on": ["verify-resolution-missing-club-countries-and-divisions"],
                },
                {
                    "id": "settle-resolution-external-predictions",
                    "handler": SETTLE_EXTERNAL_PREDICTIONS_HANDLER,
                    "classification": "AUTOMATIC",
                    "purpose": "Settle newly matched external predictions.",
                    "environment": "operating",
                    "database": "football",
                    "migrations": [],
                    "depends_on": ["retry-resolution-recoverable-mappings"],
                },
            ],
        }
    )
    parsed = parse_manifest(manifest, {"20261216070735"})
    assert [op["id"] for op in parsed] == [
        "verify-resolution-missing-club-countries-and-divisions",
        "retry-resolution-recoverable-mappings",
        "settle-resolution-external-predictions",
    ]
    validate_graph(parsed)

    # Cyclic or unknown dependency is rejected.
    parsed[0]["depends_on"] = ["settle-resolution-external-predictions"]
    with pytest.raises(ValueError, match="Cyclic"):
        validate_graph(parsed)


def test_requalify_provisional_fixtures_worker_completes_when_drained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from football.product import fixture_requalification

    operation = ledger_operation(
        id="requalify-fixtures",
        handler=operations.REQUALIFY_PROVISIONAL_FIXTURES_HANDLER,
    )
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "connect", lambda **_: FakeWritableConnection())
    calls = iter([[uuid4(), uuid4()], []])
    monkeypatch.setattr(
        fixture_requalification,
        "requalify_provisional_unlocked",
        lambda *_args, **_kwargs: next(calls),
    )
    progress: dict[str, Any] = {}
    assert worker.requalify_provisional_fixtures(operation, progress, state["running"]) is True
    assert progress["status"] == "COMPLETED"
    assert progress["promoted"] == 2
    assert progress["batches"] == 2


def test_governed_duplicate_deletion_worker_completes_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from football.product import fixture_deletion

    operation = ledger_operation(
        id="delete-duplicates",
        handler=operations.GOVERNED_DUPLICATE_DELETION_HANDLER,
    )
    state = serving_state(operation, releases=[])
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "connect", lambda **_: FakeWritableConnection())
    monkeypatch.setattr(
        fixture_deletion,
        "run_cycle",
        lambda *_args, **_kwargs: {"status": "COMPLETED", "deleted": 15, "rounds": [1]},
    )
    progress: dict[str, Any] = {}
    assert worker.governed_duplicate_deletion(operation, progress, state["running"]) is True
    assert progress["status"] == "COMPLETED"
    assert progress["deleted"] == 15


def test_resolution_operation_handlers_request_writable_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from football.product import (
        competition_identity_aliases,
        external_match_recovery,
        external_prediction_recovery,
        fixture_deletion,
        fixture_requalification,
        mapping_convergence,
        provider_coverage_recovery,
    )

    connect_calls: list[dict[str, Any]] = []

    def fake_connect(**kwargs: Any) -> FakeWritableConnection:
        connect_calls.append(kwargs)
        return FakeWritableConnection()

    state = serving_state(ledger_operation(id="op"), releases=[])
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "connect", fake_connect)
    monkeypatch.setattr(competition_identity_aliases, "refresh_identity_aliases", lambda _db: {})
    monkeypatch.setattr(
        provider_coverage_recovery, "repair_provider_coverage_gaps", lambda *_a, **_kw: {}
    )
    monkeypatch.setattr(mapping_convergence, "converge_all_providers", lambda *_a, **_kw: {})
    monkeypatch.setattr(external_match_recovery, "recover", lambda *_a, **_kw: {})
    monkeypatch.setattr(
        external_prediction_recovery,
        "reconcile_external_predictions",
        lambda *_a, **_kw: {"counts": {}},
    )
    monkeypatch.setattr(
        fixture_requalification, "requalify_provisional_unlocked", lambda *_a, **_kw: []
    )
    monkeypatch.setattr(
        fixture_deletion, "run_cycle", lambda *_a, **_kw: {"status": "COMPLETED", "deleted": 0}
    )

    for handler, fn in (
        (operations.RETRY_RECOVERABLE_MAPPINGS_HANDLER, worker.retry_recoverable_mappings),
        (operations.SETTLE_EXTERNAL_PREDICTIONS_HANDLER, worker.settle_external_predictions),
        (operations.REQUALIFY_PROVISIONAL_FIXTURES_HANDLER, worker.requalify_provisional_fixtures),
        (operations.GOVERNED_DUPLICATE_DELETION_HANDLER, worker.governed_duplicate_deletion),
    ):
        op = ledger_operation(id=f"op-{handler}", handler=handler)
        assert fn(op, {}, state["running"]) is True

    assert len(connect_calls) == 4
    assert all(call.get("read_only") is False for call in connect_calls)


def test_execute_clears_stale_blocked_status_while_running_and_on_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    old_sha = "a" * 40
    new_sha = "b" * 40
    operation = ledger_operation(
        id="retry-mappings",
        handler=operations.RETRY_RECOVERABLE_MAPPINGS_HANDLER,
    )
    state = serving_state(operation, releases=[])
    state["running"]["sha"] = new_sha
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "check_migrations", lambda *_a, **_kw: None)
    monkeypatch.setattr(worker.agent, "probe_running", lambda _running: {"status": "ok"})

    observed_during_run: dict[str, Any] = {}

    def fake_handler(op: dict[str, Any], prog: dict[str, Any], running: dict[str, Any]) -> bool:
        status_path = worker.directory / "operation-status" / f"{op['id']}.json"
        observed_during_run.update(json.loads(status_path.read_text()))
        return worker.complete(op["id"], prog, running, "Recovered.")

    monkeypatch.setattr(worker, "retry_recoverable_mappings", fake_handler)

    progress: dict[str, Any] = {
        "status": "BLOCKED",
        "following_sha": old_sha,
        "reason": "Recoverable mapping retry failed: ReadOnlySqlTransaction",
        "error": f"{module.RELEASE_HEALED_BLOCKS[0]}: cannot execute INSERT",
        "failure": {
            "at": "2026-12-16T13:01:34Z",
            "error": f"{module.RELEASE_HEALED_BLOCKS[0]}: cannot execute INSERT",
            "sha": old_sha,
            "summary": "ReadOnlySqlTransaction",
        },
    }
    activation = state["operation_activation"][operation["id"]]
    assert worker.run_operation(operation, activation, progress, state["running"]) is True

    assert observed_during_run["status"] == "RUNNING"
    assert observed_during_run["executing_sha"] == new_sha
    assert observed_during_run["reason"] is None
    assert "error" not in observed_during_run
    assert "failure" not in observed_during_run

    final = json.loads((worker.directory / "operation-status" / "retry-mappings.json").read_text())
    assert final["status"] == "COMPLETED"
    assert final["verified_sha"] == new_sha
    assert final["reason"] is None
    assert "error" not in final
    assert "failure" not in final


def test_execute_records_new_failure_if_handler_blocks_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_operation_worker as module

    old_sha = "a" * 40
    new_sha = "b" * 40
    operation = ledger_operation(
        id="retry-mappings",
        handler=operations.RETRY_RECOVERABLE_MAPPINGS_HANDLER,
    )
    state = serving_state(operation, releases=[])
    state["running"]["sha"] = new_sha
    worker = stub_worker(tmp_path, state)
    monkeypatch.setattr(worker, "check_migrations", lambda *_a, **_kw: None)
    monkeypatch.setattr(worker.agent, "probe_running", lambda _running: {"status": "ok"})

    def failing_handler(
        _op: dict[str, Any], _prog: dict[str, Any], _running: dict[str, Any]
    ) -> bool:
        raise module.Block("New failure on new sha")

    monkeypatch.setattr(worker, "retry_recoverable_mappings", failing_handler)

    progress: dict[str, Any] = {
        "status": "BLOCKED",
        "following_sha": old_sha,
        "reason": "Old block",
        "error": f"{module.RELEASE_HEALED_BLOCKS[0]}: old error",
        "failure": {"at": "2026-12-16T13:01:34Z", "error": "old", "sha": old_sha},
    }
    activation = state["operation_activation"][operation["id"]]
    assert worker.run_operation(operation, activation, progress, state["running"]) is False

    final = json.loads((worker.directory / "operation-status" / "retry-mappings.json").read_text())
    assert final["status"] == "BLOCKED"
    assert final["reason"] == "New failure on new sha"
    assert final["failure"]["sha"] == new_sha
    assert final["failure"]["error"] == "New failure on new sha"


@pytest.mark.parametrize(
    ("method_name", "module_path", "handler_id"),
    [
        (
            "remediate_external_predictions_backlog",
            "football.product.external_prediction_backlog_remediation",
            operations.REMEDIATE_EXTERNAL_PREDICTIONS_BACKLOG_HANDLER,
        ),
        (
            "remediate_resolution_backlog",
            "football.product.resolution_backlog_remediation",
            operations.REMEDIATE_RESOLUTION_BACKLOG_HANDLER,
        ),
    ],
)
def test_backlog_remediation_handlers_yield_on_cutover_and_admin_pause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method_name: str,
    module_path: str,
    handler_id: str,
) -> None:
    import importlib

    module = importlib.import_module(module_path)
    op = ledger_operation(id="backlog-op", handler=handler_id)
    worker = stub_worker(tmp_path, serving_state(op, releases=[]))
    monkeypatch.setattr(worker, "connect", lambda **_: FakeConnection())
    monkeypatch.setattr(module, "dry_run_report", lambda _db: {"dry_run": True})

    captured: dict[str, Any] = {}

    def fake_run_remediation(*_args: Any, **kwargs: Any) -> dict[str, Any]:
        captured["time_budget_seconds"] = kwargs["time_budget_seconds"]
        captured["stop_cutover"] = kwargs["stop"]()
        monkeypatch.setattr(worker, "cutover_waiting", lambda: False)
        pause_dir = worker.directory / operations.PAUSE_DIRECTORY
        pause_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(pause_dir / "backlog-op.json", {"operation_id": "backlog-op"})
        captured["stop_pause"] = kwargs["stop"]()
        return {"completed": False, "rematched": 3}

    monkeypatch.setattr(module, "run_remediation", fake_run_remediation)
    monkeypatch.setattr(worker, "cutover_waiting", lambda: True)

    progress: dict[str, Any] = {"status": "RUNNING"}
    result = getattr(worker, method_name)(op, progress, {"sha": "a" * 40})
    assert result is False
    assert captured["time_budget_seconds"] <= 300.0
    assert captured["stop_cutover"] is True
    assert captured["stop_pause"] is True
    assert progress["remediation_state"] == {"completed": False, "rematched": 3}
    saved = operations.read_status(worker.directory, "backlog-op")
    assert saved["remediation_state"] == {"completed": False, "rematched": 3}
