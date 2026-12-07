"""Universal post-deployment operations: adoption, detached jobs, recovery and evidence.

The release agent registers and activates operations (including reviewed
adoptions of work earlier merges could not declare) and refuses a release that
would strand unfinished work. The operations service's worker starts, follows,
resumes and verifies ledger-backed command jobs, and reports to linked issues.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from football.product import historical_recovery

from scripts import release_operation_reports as reports
from scripts import release_operations as operations
from scripts.release_agent import Agent, launchd_jobs
from scripts.release_operation_worker import Worker
from tests.test_release_agent import ADDITIVE, Harness
from tests.test_release_operations import NOW, StubAgent, serving_state

LEDGER = "20261122160000"
NONE = '{"version":1,"classification":"NONE","operations":[]}'
# The Git fixtures stand in for a release's registry; the guard reads handler names.
REGISTRY = '# "historical-recovery@1" "result-recovery-drain@1" "verify-migration-ledger@1"\n'
ROOT = Path(__file__).resolve().parents[1]


def drain(**overrides: Any) -> dict[str, Any]:
    return {
        "id": "soccerway-recovery-492",
        "handler": "result-recovery-drain@1",
        "classification": "AUTOMATIC",
        "purpose": "Drain result recovery with Soccerway enabled.",
        "environment": "operating",
        "database": "football",
        "migrations": [LEDGER],
        "depends_on": [],
        "issues": [492],
    } | overrides


def history(**overrides: Any) -> dict[str, Any]:
    return (
        drain(id="historical-recovery-486", handler="historical-recovery@1", issues=[486, 471])
        | overrides
    )


def adoption(sha: str, *entries: dict[str, Any], pull: int = 300) -> str:
    return json.dumps(
        {
            "version": 1,
            "operations": [
                {"merge_sha": sha, "pull_request": pull, "reason": "Reviewed.", "operation": entry}
                for entry in entries
            ],
        }
    )


def declared(name: str) -> dict[str, str]:
    return {f"{operations.DECLARATIONS}/{name}.json": NONE}


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


# -- contracts -----------------------------------------------------------------


def test_the_repository_adoptions_parse_and_join_the_declared_graph() -> None:
    def run(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True, cwd=ROOT).strip()

    migrations = operations.git_migrations(run, "HEAD") | {LEDGER}
    adopted = operations.parse_adopted((ROOT / operations.ADOPTED_PATH).read_text(), migrations)
    # Later PRs append adoptions; the first ones stay fixed.
    assert {entry["id"]: entry["source_pr"] for entry in adopted[:3]} == {
        "historical-recovery-486": 488,
        "soccerway-recovery-492": 498,
        "openfootball-model-input-holds-v2": 731,
    }
    assert adopted[1]["depends_on"] == ["historical-recovery-486"]
    assert operations.command(adopted[1])[-1] == "OPERATION_SOCCERWAY_RECOVERY_492"
    assert operations.ledger_kind(adopted[0]) == "COMPREHENSIVE_HISTORY_471"


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        ({"merge_sha": "abc"}, "full merge SHA"),
        ({"pull_request": 0}, "pull request"),
        ({"reason": " "}, "reviewed reason"),
        ({"operation": drain(issues=[])}, "issue numbers"),
        ({"operation": {k: v for k, v in drain().items() if k != "issues"}}, "GitHub issues"),
        ({"operation": drain(handler="nope@1")}, "Unsupported handler"),
        ({"operation": drain(migrations=["20990101000000"])}, "migrations present"),
    ],
)
def test_invalid_adoptions_fail_closed(entry: dict[str, Any], reason: str) -> None:
    base = json.loads(adoption("a" * 40, drain()))
    base["operations"][0] |= entry
    with pytest.raises(ValueError, match=reason):
        operations.parse_adopted(json.dumps(base), {LEDGER})


def test_declarations_may_name_issues_but_not_invalid_ones() -> None:
    raw = json.dumps({"version": 1, "classification": "REQUIRED", "operations": [drain()]})
    assert operations.parse_manifest(raw, {LEDGER})[0]["issues"] == [492]
    bad = json.dumps(
        {"version": 1, "classification": "REQUIRED", "operations": [drain(issues=[1, 1])]}
    )
    with pytest.raises(ValueError, match="issue numbers"):
        operations.parse_manifest(bad, {LEDGER})


def test_a_registry_that_drops_an_open_handler_is_detected() -> None:
    assert operations.unregistered([drain()], REGISTRY) == []
    assert operations.unregistered([drain()], "# nothing\n") == ["soccerway-recovery-492"]


# -- the release agent ------------------------------------------------------------


def test_adoption_registers_activates_and_wakes_once_without_resetting_progress(
    harness: Harness,
) -> None:
    origin = harness.merge(
        {
            "scripts/release_operations.py": REGISTRY,
            f"infrastructure/migrations/{LEDGER}_ledger.sql": ADDITIVE,
        }
        | declared("origin")
    )
    harness.cycle()
    assert harness.record(origin)["rollout_state"] == "ROLLOUT_COMPLETE"
    adopting = harness.merge(
        {operations.ADOPTED_PATH: adoption(origin, history(), drain(depends_on=[history()["id"]]))}
        | declared("adopting")
    )
    assert harness.cycle()["running"]["sha"] == adopting
    # The next cycle reads the serving release's adoptions.
    state = harness.cycle()
    for key in ("historical-recovery-486", "soccerway-recovery-492"):
        assert state["operations"][key]["merge_sha"] == origin
        assert state["operations"][key]["issues"]
        assert state["operation_activation"][key]["adopted"] is True
    # The adopting merge's own release has nothing; the origin's rollout reopens.
    record = harness.record(origin)
    assert record["operation_ids"] == ["historical-recovery-486", "soccerway-recovery-492"]
    assert record["rollout_state"] == "SERVICE_DEPLOYED"
    assert (harness.config.state_dir / "operation-wake").exists()
    # Progress is never reset by a later cycle.
    worker = Worker(harness.agent(), {})
    worker.save("historical-recovery-486", {"status": "COMPLETED", "completed_at": "x"})
    worker.save("soccerway-recovery-492", {"status": "RUNNING"})
    activation = dict(harness.cycle()["operation_activation"])
    status = operations.read_status(harness.config.state_dir, "soccerway-recovery-492")
    assert status["status"] == "RUNNING"
    assert harness.cycle()["operation_activation"] == activation
    events = [
        line
        for line in (harness.config.state_dir / "ledger.jsonl").read_text().splitlines()
        if "OPERATION_ADOPTED" in line
    ]
    assert len(events) == 2


def test_an_adoption_of_a_merge_the_release_does_not_contain_blocks(harness: Harness) -> None:
    harness.merge(
        {
            "scripts/release_operations.py": REGISTRY,
            f"infrastructure/migrations/{LEDGER}_ledger.sql": ADDITIVE,
            operations.ADOPTED_PATH: adoption("f" * 40, drain()),
        }
        | declared("foreign")
    )
    harness.cycle()
    state = harness.cycle()
    assert "does not contain" in state["agent"]["message"]
    assert "soccerway-recovery-492" not in state.get("operations", {})


def test_a_release_cannot_strand_an_unfinished_operation(harness: Harness) -> None:
    origin = harness.merge(
        {
            "scripts/release_operations.py": REGISTRY,
            f"infrastructure/migrations/{LEDGER}_ledger.sql": ADDITIVE,
        }
        | declared("origin")
    )
    harness.cycle()
    harness.merge({operations.ADOPTED_PATH: adoption(origin, drain())} | declared("adopt"))
    harness.cycle()
    assert "soccerway-recovery-492" in harness.cycle()["operations"]
    dropping = harness.merge({"scripts/release_operations.py": "# none\n"} | declared("drop"))
    harness.cycle()
    record = harness.record(dropping)
    assert record["state"] == "BLOCKED"
    assert "soccerway-recovery-492" in record["blocked_reason"]
    # Once the operation is settled the same release proceeds.
    Worker(harness.agent(), {}).save(
        "soccerway-recovery-492", {"status": "COMPLETED", "completed_at": "x"}
    )
    harness.cycle()
    assert harness.cycle()["running"]["sha"] == dropping


def test_the_agent_installs_and_loads_the_operations_service_once(
    harness: Harness, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    loaded: set[str] = set()
    refused: list[bool] = []

    def launchctl(arguments: list[str]) -> int:
        calls.append(arguments)
        if arguments[0] == "print":
            return 0 if loaded else 113
        if refused:
            return 5
        if arguments[0] == "bootstrap":
            loaded.add(arguments[-1])
        return 0

    def agent() -> Agent:
        built = Harness.agent(harness)
        built.config_path = tmp_path / "agent.json"
        built.launch_agents = tmp_path / "LaunchAgents"
        built.launchctl = launchctl
        return built

    harness.agent = agent  # type: ignore[method-assign]
    state = harness.cycle()
    plist = tmp_path / "LaunchAgents/com.matchforge.operations.plist"
    assert plist.is_file() and state["agent"]["operation_service"]["status"] == "LOADED"
    assert [call[0] for call in calls] == ["print", "bootstrap"]
    job = launchd_jobs(harness.config, tmp_path / "agent.json")["operations"]
    assert job["KeepAlive"] is True
    assert job["ProgramArguments"][1].endswith("current/scripts/run_operation_worker.sh")
    calls.clear()
    harness.cycle()
    assert calls == [["print", f"gui/{os.getuid()}/com.matchforge.operations"]]
    # A disabled job (make services-stop) is reported and never stops releases.
    loaded.clear()
    refused.append(True)
    service = harness.cycle()["agent"]["operation_service"]
    assert service["status"] == "UNAVAILABLE" and "bootstrap" in service["reason"]


# -- the worker: detached ledger-backed commands -----------------------------------


class Jobs:
    """Ledger and job fakes; ``launch_job`` and ``read_ledger`` are the I/O edges."""

    def __init__(self, worker: Worker, monkeypatch: pytest.MonkeyPatch) -> None:
        self.worker = worker
        self.launched: list[str] = []
        self.ledger: dict[str, Any] | None = None
        self.lock: dict[str, Any] | None = None
        self.alive = False
        monkeypatch.setattr(worker, "check_migrations", lambda running, op: None)
        monkeypatch.setattr(worker, "launch_job", self.launch)
        monkeypatch.setattr(worker, "read_ledger", lambda kind: (self.ledger, self.lock))
        monkeypatch.setattr(worker, "job_alive", lambda job: self.alive)
        monkeypatch.setattr(worker, "stop_job", lambda job: self.launched.append("stopped"))

    def launch(self, key: str, operation: dict[str, Any], running: dict[str, Any]) -> Any:
        self.launched.append(key)
        self.alive = True
        job = {
            "job_id": f"j{len(self.launched)}",
            "pid": 4242,
            "started_at": NOW.isoformat(),
            "release_sha": running["sha"],
            "exit_file": str(self.worker.job_directory(key) / "exit.json"),
        }
        self.worker.job_directory(key).mkdir(parents=True, exist_ok=True)
        (self.worker.job_directory(key) / "job.json").write_text(json.dumps(job))
        os.chmod(self.worker.job_directory(key) / "job.json", 0o600)
        return job

    def status(self, key: str = "soccerway-recovery-492") -> dict[str, Any]:
        return operations.read_status(self.worker.directory, key)


def completed_run(*stages: str, drained: bool = True) -> dict[str, Any]:
    return {
        "run_id": "r1",
        "status": "COMPLETED",
        "stages": {
            stage: {"status": "COMPLETED", "summary": {"drained": drained}} for stage in stages
        },
        "inventory_before": {"gaps": {"overdue_unresolved": {"fixtures": 40}}},
        "inventory_after": {"gaps": {"overdue_unresolved": {"fixtures": 7}}},
        "finished_at": NOW,
        "error": None,
    }


@pytest.fixture
def jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Jobs:
    operation = operations.bind_origin(drain(), "b" * 40, 498)
    worker = Worker(StubAgent(tmp_path, serving_state(operation, releases=[])), {})  # type: ignore[arg-type]
    worker.agent.config.max_attempts = 3  # type: ignore[attr-defined]
    worker.agent.config.retry_seconds = 300  # type: ignore[attr-defined]
    return Jobs(worker, monkeypatch)


def run(jobs: Jobs) -> None:
    jobs.worker.run_next(jobs.worker.agent.load())


def test_a_job_is_launched_once_and_followed_never_doubled(jobs: Jobs) -> None:
    run(jobs)
    assert jobs.launched == ["soccerway-recovery-492"]
    assert jobs.status()["status"] == "RUNNING" and jobs.status()["launches"] == 1
    jobs.ledger = {"run_id": "r1", "status": "RUNNING", "stages": {"INVENTORY_BEFORE": {}}}
    run(jobs)
    run(jobs)
    assert jobs.launched == ["soccerway-recovery-492"]
    status = jobs.status()
    assert status["status"] == "RUNNING" and status["stages"] == {"INVENTORY_BEFORE": {}}
    assert status["ledger_kind"] == "OPERATION_SOCCERWAY_RECOVERY_492"


def test_a_crashed_job_retries_with_backoff_then_resumes_from_the_ledger(jobs: Jobs) -> None:
    run(jobs)
    jobs.alive = False  # killed, or the host restarted: no exit record
    jobs.ledger = {"run_id": "r1", "status": "RUNNING", "stages": {}, "error": None}
    run(jobs)
    status = jobs.status()
    assert status["status"] == "RETRY_SCHEDULED" and "no exit record" in status["reason"]
    assert status["last_job"]["exit_code"] is None
    assert not (jobs.worker.job_directory("soccerway-recovery-492") / "job.json").exists()
    run(jobs)
    assert jobs.launched == ["soccerway-recovery-492"]  # still backing off
    jobs.worker.now = lambda: NOW + timedelta(minutes=10)  # type: ignore[method-assign]
    run(jobs)
    assert jobs.launched == ["soccerway-recovery-492"] * 2
    assert jobs.status()["launches"] == 2


def test_a_failed_job_keeps_the_ledger_error(jobs: Jobs) -> None:
    run(jobs)
    jobs.alive = False
    exit_file = Path(jobs.worker.current_job("soccerway-recovery-492")["exit_file"])  # type: ignore[index]
    exit_file.write_text(json.dumps({"exit_code": 1, "finished_at": "t"}))
    jobs.ledger = {"run_id": "r1", "status": "FAILED", "stages": {}, "error": "provider outage"}
    run(jobs)
    assert "exit 1" in jobs.status()["reason"] and "provider outage" in jobs.status()["reason"]


def test_another_executor_is_followed_not_duplicated(jobs: Jobs) -> None:
    """The comprehensive run started by hand on 22 November is adopted this way."""
    jobs.ledger = {"run_id": "r0", "status": "RUNNING", "stages": {"PLAN": {"status": "COMPLETED"}}}
    jobs.lock = {"backend_pid": 746601, "application": "", "since": "2026-11-22T16:51:49Z"}
    run(jobs)
    status = jobs.status()
    assert jobs.launched == [] and status["status"] == "WAITING_FOR_EXECUTOR"
    assert status["executor"]["backend_pid"] == 746601 and status["next_attempt_at"]
    # The executor finished its run: verify, never re-run.
    jobs.lock = None
    jobs.ledger = completed_run(*historical_recovery.DRAIN_STAGES)
    jobs.worker.now = lambda: NOW + timedelta(minutes=10)  # type: ignore[method-assign]
    run(jobs)
    status = jobs.status()
    assert jobs.launched == [] and status["status"] == "COMPLETED"
    assert status["measurements"]["overdue_unresolved"] == {"before": 40, "after": 7}
    assert "40 before, 7 after" in status["verification"]
    evidence = (
        jobs.worker.directory / "operation-evidence/soccerway-recovery-492/ledger-report.json"
    )
    assert json.loads(evidence.read_text())["kind"] == "OPERATION_SOCCERWAY_RECOVERY_492"


@pytest.mark.parametrize(
    ("stages", "drained", "reason"),
    [
        (("INVENTORY_BEFORE", "RESULT_RECOVERY", "EXTERNAL_SETTLEMENT"), True, "INVENTORY_AFTER"),
        (("INVENTORY_BEFORE", "RESULT_RECOVERY", "EXTERNAL_SETTLEMENT", "INVENTORY_AFTER"), False,
         "selected no date"),
    ],
)  # fmt: skip
def test_completion_needs_every_stage_and_a_drained_recovery(
    jobs: Jobs, stages: tuple[str, ...], drained: bool, reason: str
) -> None:
    jobs.ledger = completed_run(*stages, drained=drained)
    run(jobs)
    status = jobs.status()
    assert status["status"] == "BLOCKED" and reason in status["reason"]
    assert "completed_at" not in status


def test_an_overdue_job_is_stopped_and_retried(jobs: Jobs) -> None:
    run(jobs)
    jobs.worker.now = lambda: NOW + timedelta(hours=25)  # type: ignore[method-assign]
    run(jobs)
    assert jobs.launched[-1] == "stopped"
    assert jobs.status()["status"] == "RETRY_SCHEDULED"


def test_dependencies_wait_for_verified_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = operations.bind_origin(history(), "a" * 40, 488)
    second = operations.bind_origin(drain(depends_on=[first["id"]]), "b" * 40, 498)
    worker = Worker(StubAgent(tmp_path, serving_state(second, first, releases=[])), {})  # type: ignore[arg-type]
    fake = Jobs(worker, monkeypatch)
    run(fake)
    assert fake.launched == ["historical-recovery-486"]
    assert fake.status()["status"] == "WAITING_FOR_PREREQUISITES"


def test_a_handler_the_serving_release_lacks_blocks_visibly(jobs: Jobs) -> None:
    jobs.worker.agent.state["operations"]["soccerway-recovery-492"]["handler"] = "retired@1"
    run(jobs)
    assert jobs.status()["status"] == "BLOCKED" and "retired@1" in jobs.status()["reason"]


# -- real detached processes -------------------------------------------------------


def test_the_job_wrapper_records_exit_and_a_killed_job_leaves_none(tmp_path: Path) -> None:
    from scripts import release_operation_job

    finished = tmp_path / "done.exit.json"
    assert (
        release_operation_job.main(["--exit-file", str(finished), "--", "/bin/sh", "-c", "exit 3"])
        == 3
    )
    assert json.loads(finished.read_text())["exit_code"] == 3

    exit_file = tmp_path / "long.exit.json"
    process = subprocess.Popen(
        [sys.executable, "-m", "scripts.release_operation_job", "--exit-file", str(exit_file),
         "--", "/bin/sleep", "30"],
        cwd=ROOT,
        start_new_session=True,
    )  # fmt: skip
    job = {"pid": process.pid, "exit_file": str(exit_file)}
    deadline = time.monotonic() + 10
    while not Worker.job_alive(job) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert Worker.job_alive(job)
    # A recycled PID running something else is not this job.
    assert not Worker.job_alive({"pid": os.getpid(), "exit_file": str(exit_file)})
    os.killpg(process.pid, signal.SIGKILL)
    process.wait(timeout=10)
    assert not Worker.job_alive(job) and not exit_file.exists()


# -- issue evidence ------------------------------------------------------------------


class FakeIssues:
    def __init__(self) -> None:
        self.comments: dict[int, list[dict[str, Any]]] = {}
        self.fail = False

    def __call__(self, method: str, path: str, payload: dict[str, Any] | None) -> Any:
        if self.fail:
            raise subprocess.CalledProcessError(1, "gh")
        issue = int(path.split("/issues/")[1].split("/")[0])
        comments = self.comments.setdefault(issue, [])
        if method == "GET":
            return [comments]
        assert payload is not None
        comment = {"body": payload["body"], "html_url": f"https://x/{issue}#{len(comments)}"}
        comments.append(comment)
        return comment


def test_evidence_is_posted_once_per_outcome_and_survives_a_lost_checkpoint() -> None:
    operation = operations.bind_origin(history(), "a" * 40, 488)
    progress = {
        "status": "COMPLETED",
        "verification": "Ledger run r1 completed every stage.",
        "measurements": {"overdue_unresolved": {"before": 40, "after": 7}},
    }
    api = FakeIssues()
    assert reports.publish(api, "o/r", operation, progress, [5])
    assert sorted(api.comments) == [471, 486]
    assert "| `overdue_unresolved` | 40 | 7 |" in api.comments[486][0]["body"]
    assert not reports.publish(api, "o/r", operation, progress, [5])
    # The worker crashed before saving: the marker finds the posted comment.
    lost = {key: value for key, value in progress.items() if key != "issue_reports"}
    assert reports.publish(api, "o/r", operation, lost, [5])
    assert [len(api.comments[n]) for n in (471, 486)] == [1, 1]
    # A new outcome is a new comment; nothing is reported while work is in flight.
    assert not reports.publish(api, "o/r", operation, {"status": "RUNNING"}, [5])
    failed = {"status": "FAILED", "reason": "provider outage"}
    api.fail = True
    assert reports.publish(api, "o/r", operation, failed, [5])
    assert failed["issue_report_error"].startswith("#486")
    api.fail = False
    assert reports.publish(api, "o/r", operation, failed, [5])
    assert "issue_report_error" not in failed and len(api.comments[486]) == 2


def test_reports_render_flat_count_measurements() -> None:
    operation = operations.bind_origin(history(), "a" * 40, 488)
    progress = {
        "status": "COMPLETED",
        "verification": "Done.",
        "measurements": {"remaining": 376, "gap": {"before": 3, "after": 1}},
    }
    text = reports.body(operation, progress, "COMPLETED-x")
    assert "| `remaining` | 376 |" in text and "| `gap` | 3 | 1 |" in text


def test_the_worker_publishes_reports_after_its_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    operation = operations.bind_origin(drain(), "b" * 40, 498)
    worker = Worker(StubAgent(tmp_path, serving_state(operation, releases=[])), {})  # type: ignore[arg-type]
    worker.agent.config.repository = "o/r"  # type: ignore[attr-defined]
    api = FakeIssues()
    monkeypatch.setattr(worker, "github_api", api)
    worker.save(operation["id"], {"status": "COMPLETED", "verification": "done"})
    worker.publish_reports(worker.agent.load())
    status = operations.read_status(worker.directory, operation["id"])
    assert status["issue_reports"]["492"]["url"] == "https://x/492#0"


def test_a_ledger_read_failure_never_fails_a_live_job(
    jobs: Jobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Operating evidence (23 Nov): ConnectionTimeout while following the drain marked it FAILED."""
    import psycopg

    run(jobs)

    def unreachable(kind: str) -> Any:
        raise psycopg.errors.ConnectionTimeout("connection timeout expired")

    monkeypatch.setattr(jobs.worker, "read_ledger", unreachable)
    for _ in range(5):
        run(jobs)
    status = jobs.status()
    assert status["status"] == "RUNNING" and "retry_attempts" not in status
    assert status["observation_error"].startswith("ConnectionTimeout")
    assert jobs.launched == ["soccerway-recovery-492"]
    # A FAILED checkpoint left by such reads is followed again while the job lives.
    jobs.worker.save(
        "soccerway-recovery-492",
        status | {"status": "FAILED", "reason": "ConnectionTimeout", "retry_token": "t"},
    )
    monkeypatch.setattr(
        jobs.worker, "read_ledger", lambda kind: ({"status": "RUNNING", "stages": {}}, None)
    )
    run(jobs)
    status = jobs.status()
    assert status["status"] == "RUNNING" and "retry_token" not in status
    assert jobs.launched == ["soccerway-recovery-492"]
    # A FAILED operation whose job is gone stays failed until a retry, as before.
    jobs.alive = False
    jobs.worker.save(
        "soccerway-recovery-492", {"status": "FAILED", "reason": "x", "retry_token": "t"}
    )
    run(jobs)
    assert jobs.status()["status"] == "FAILED"


def test_transient_failures_between_successful_steps_never_add_up_to_failed(
    jobs: Jobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1 December 2026: three lock timeouts hours apart, each followed by progress,
    made V3 R08_ID FAILED and needed the owner. Attempts count consecutive failures.
    Lock timeouts now wait without spending a retry (72a98470), so a deadlock stands
    in for the transient failure."""
    import psycopg

    outcomes: list[bool] = []

    def execute(operation: Any, activation: Any, progress: dict[str, Any], running: Any) -> bool:
        if outcomes.pop(0):
            raise psycopg.errors.DeadlockDetected("deadlock detected")
        progress.update(status="RUNNING", reason="step done")
        jobs.worker.save(operation["id"], progress)
        return False

    def at(hours: int) -> datetime:
        return NOW + timedelta(hours=hours)

    monkeypatch.setattr(jobs.worker, "execute", execute)
    for minutes, fails in enumerate([True, False, True, False, True, False], start=1):
        outcomes.append(fails)
        monkeypatch.setattr(jobs.worker, "now", partial(at, minutes))
        run(jobs)
        status = jobs.status()
        if fails:
            assert status["status"] == "RETRY_SCHEDULED" and status["retry_attempts"] == 1
        else:
            assert status["status"] == "RUNNING" and "retry_attempts" not in status
    outcomes.extend([True, True, True])
    for minutes in (10, 20, 30):
        monkeypatch.setattr(jobs.worker, "now", partial(at, minutes))
        run(jobs)
    assert jobs.status()["status"] == "FAILED"
