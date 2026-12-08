"""The release agent and the operations service run as separate launchd jobs.

The agent's script runs release cycles only. The operations service
(run_operation_worker.sh) supervises the operation worker on its own, so a long
PREPARE (#465), a failed cycle or a stopped agent never holds operations back.
A fake release stands in for the agent and worker: its ``python`` sleeps for
the agent cycle and logs each worker run, so these tests time the real scripts
with short intervals.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

FAKE_PYTHON = """#!/bin/sh
log="$FAKE_LOG"
case "$1 $2" in
"-c "*) exec python3 "$@" ;;
"-m scripts.release_agent")
    echo "cycle start $(date +%s)" >> "$log"
    sleep "${FAKE_CYCLE_SECONDS:-1}"
    echo "cycle end $(date +%s)" >> "$log"
    if [ "$PWD" = "${FAKE_FAILED_RELEASE:-}" ]; then exit 1; fi
    ;;
"-m scripts.release_operation_worker")
    echo "worker $(date +%s)" >> "$log"
    sleep "${FAKE_WORKER_SECONDS:-0}"
    exit "${FAKE_WORKER_STATUS:-0}"
    ;;
esac
"""


class Supervisor:
    def __init__(self, tmp_path: Path, script: str) -> None:
        self.script = script
        self.releases = tmp_path / "releases"
        self.release = self.make_release("a" * 40)
        (self.releases / "current").symlink_to(self.release)
        (self.releases / "previous").symlink_to(self.release)
        workspace = tmp_path / "workspace"
        (workspace / ".local/release-agent").mkdir(parents=True)
        self.heartbeat = workspace / ".local/release-agent/operation-worker.json"
        self.config = tmp_path / "agent.json"
        self.config.write_text(json.dumps({"workspace": str(workspace)}))
        self.log = tmp_path / "fake.log"
        self.log.write_text("")
        self.process: subprocess.Popen[str] | None = None

    def make_release(self, sha: str) -> Path:
        release = self.releases / sha
        (release / "scripts").mkdir(parents=True)
        (release / ".venv/bin").mkdir(parents=True)
        python = release / ".venv/bin/python"
        python.write_text(FAKE_PYTHON)
        python.chmod(0o755)
        (release / "scripts/release_operation_worker.py").write_text("")
        for name in ("run_release_agent.sh", "run_operation_worker.sh"):
            (release / "scripts" / name).write_text((ROOT / "scripts" / name).read_text())
        return release

    def start(self, **env: str) -> None:
        self.process = subprocess.Popen(
            [
                "/bin/sh",
                str(self.release / "scripts" / self.script),
                str(self.config),
                str(self.releases),
            ],  # fmt: skip
            env={
                **os.environ,
                "FAKE_LOG": str(self.log),
                "MATCHFORGE_SUPERVISE_INTERVAL": "0.2",
                "MATCHFORGE_WORKER_INTERVAL": "1",
                "MATCHFORGE_CYCLE_INTERVAL": "0.2",
                **env,
            },
            stderr=subprocess.PIPE,
            text=True,
        )

    def stop(self) -> tuple[int, str]:
        assert self.process is not None
        self.process.send_signal(signal.SIGTERM)
        _, stderr = self.process.communicate(timeout=30)
        return self.process.returncode, stderr

    def lines(self, prefix: str) -> list[int]:
        return [
            int(line.split()[-1])
            for line in self.log.read_text().splitlines()
            if line.startswith(prefix)
        ]

    def state(self) -> dict[str, object]:
        value: dict[str, object] = json.loads(self.heartbeat.read_text())
        return value

    def cut_over(self) -> None:
        newer = self.make_release("b" * 40)
        (self.releases / "current").unlink()
        (self.releases / "current").symlink_to(newer)


@pytest.fixture
def supervisor(tmp_path: Path) -> Supervisor:
    """The operations service."""
    return Supervisor(tmp_path, "run_operation_worker.sh")


@pytest.fixture
def agent(tmp_path: Path) -> Supervisor:
    return Supervisor(tmp_path, "run_release_agent.sh")


def test_the_agent_runs_cycles_and_never_an_operation_worker(agent: Supervisor) -> None:
    """The deployment agent deploys and registers; it does not execute operations."""
    agent.start(FAKE_CYCLE_SECONDS="0.3")
    time.sleep(2)
    status, _ = agent.stop()
    assert status == 0
    assert len(agent.lines("cycle end")) >= 2
    assert agent.lines("worker") == []


def test_the_agent_exits_for_launchd_after_a_cutover(agent: Supervisor) -> None:
    agent.start(FAKE_CYCLE_SECONDS="1")
    time.sleep(0.3)
    agent.cut_over()
    assert agent.process is not None
    assert agent.process.wait(timeout=20) == 0


@pytest.mark.parametrize("compatible", [False, True])
def test_release_fallback_requires_pause_support(agent: Supervisor, compatible: bool) -> None:
    previous = agent.make_release("c" * 40)
    (agent.releases / "previous").unlink()
    (agent.releases / "previous").symlink_to(previous)
    (previous / "scripts/release_agent.py").write_text(
        'DEPLOYMENT_PAUSE = "deployment-paused.json"\n' if compatible else ""
    )
    agent.start(FAKE_CYCLE_SECONDS="0", FAKE_FAILED_RELEASE=str(agent.release))
    assert agent.process is not None
    _, stderr = agent.process.communicate(timeout=20)
    if compatible:
        assert agent.process.returncode == 0
        assert len(agent.lines("cycle end")) == 2
    else:
        assert agent.process.returncode == 1
        assert len(agent.lines("cycle end")) == 1
        assert "Previous agent does not support deployment pauses" in stderr


def test_workers_run_repeatedly_with_no_release_agent_at_all(supervisor: Supervisor) -> None:
    """The defect (#465 and since): operations depended on the agent's job being up."""
    supervisor.start()
    time.sleep(3.5)
    workers = supervisor.lines("worker")
    assert len(workers) >= 2, supervisor.log.read_text()
    assert supervisor.lines("cycle start") == []
    state = supervisor.state()
    assert state["worker"] in {"RUNNING", "WAITING"}
    assert state["service"] == "com.matchforge.operations"
    assert state["consecutive_failures"] == 0 and state["last_exit_status"] == 0
    status, _ = supervisor.stop()
    assert status == 0
    assert supervisor.state()["worker"] == "STOPPED"


def test_failed_worker_runs_back_off_and_are_reported(supervisor: Supervisor) -> None:
    supervisor.start(FAKE_WORKER_STATUS="3")
    time.sleep(6)
    runs = supervisor.lines("worker")
    status, stderr = supervisor.stop()
    assert status == 0
    # Without backoff a 1 s interval would give five or six runs.
    assert 2 <= len(runs) <= 3, runs
    assert runs[1] - runs[0] >= 2
    assert "exited with status 3" in stderr
    state = supervisor.state()
    assert state["last_exit_status"] == 3
    assert isinstance(state["consecutive_failures"], int) and state["consecutive_failures"] >= 2


def test_overdue_worker_is_stopped_and_recorded(supervisor: Supervisor) -> None:
    supervisor.start(
        FAKE_WORKER_SECONDS="30",
        MATCHFORGE_WORKER_TIMEOUT="2",
        MATCHFORGE_WORKER_BACKOFF_LIMIT="60",
    )
    time.sleep(5)
    state = supervisor.state()
    status, stderr = supervisor.stop()
    assert status == 0 and "exceeded 2 s" in stderr
    assert state["last_exit_status"] == 124 and state["worker"] == "BACKING_OFF"
    assert len(supervisor.lines("worker")) == 1


def test_the_service_hands_over_to_the_serving_release_copy(supervisor: Supervisor) -> None:
    """After a cutover it exits once the worker is idle; launchd's KeepAlive restarts it."""
    supervisor.cut_over()
    supervisor.start()
    assert supervisor.process is not None
    assert supervisor.process.wait(timeout=20) == 0
    assert supervisor.lines("worker") == []
    assert "new release's operations service" in str(supervisor.state()["reason"])


def test_a_running_worker_finishes_before_the_service_hands_over(supervisor: Supervisor) -> None:
    supervisor.start(FAKE_WORKER_SECONDS="2")
    # Cut over only once the worker runs; a fixed sleep raced the start on a loaded host.
    deadline = time.monotonic() + 10
    while not supervisor.lines("worker") and time.monotonic() < deadline:
        time.sleep(0.05)
    assert supervisor.lines("worker"), "the worker never started"
    supervisor.cut_over()
    assert supervisor.process is not None
    assert supervisor.process.wait(timeout=20) == 0
    assert supervisor.state()["last_exit_status"] == 0


def test_a_wake_request_starts_the_worker_before_its_interval(supervisor: Supervisor) -> None:
    """An activated or adopted operation starts at the next check, not the next interval."""
    supervisor.start(MATCHFORGE_WORKER_INTERVAL="600")
    time.sleep(1.5)
    assert len(supervisor.lines("worker")) == 1
    wake = supervisor.heartbeat.parent / "operation-wake"
    wake.touch()
    time.sleep(1.5)
    runs = supervisor.lines("worker")
    status, _ = supervisor.stop()
    assert status == 0
    assert len(runs) == 2, supervisor.log.read_text()
    assert not wake.exists()
