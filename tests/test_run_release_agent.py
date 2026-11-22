"""The release agent supervisor runs the operation worker beside long cycles (#465).

A fake release stands in for the agent and worker: its ``python`` sleeps for
the agent cycle (a long PREPARE) and logs each worker run, so these tests time
the real supervisor script with short intervals.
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
    ;;
"-m scripts.release_operation_worker")
    echo "worker $(date +%s)" >> "$log"
    sleep "${FAKE_WORKER_SECONDS:-0}"
    exit "${FAKE_WORKER_STATUS:-0}"
    ;;
esac
"""


class Supervisor:
    def __init__(self, tmp_path: Path) -> None:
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
        script = release / "scripts/run_release_agent.sh"
        script.write_text((ROOT / "scripts/run_release_agent.sh").read_text())
        return release

    def start(self, **env: str) -> None:
        self.process = subprocess.Popen(
            [
                "/bin/sh",
                str(self.release / "scripts/run_release_agent.sh"),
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


@pytest.fixture
def supervisor(tmp_path: Path) -> Supervisor:
    return Supervisor(tmp_path)


def test_worker_runs_repeatedly_while_one_long_cycle_is_still_preparing(
    supervisor: Supervisor,
) -> None:
    """The defect: the worker only started after a cycle, so a 40-minute PREPARE starved it."""
    supervisor.start(FAKE_CYCLE_SECONDS="6")
    time.sleep(5)
    assert supervisor.lines("cycle end") == []
    workers = supervisor.lines("worker")
    assert len(workers) >= 2, supervisor.log.read_text()
    assert supervisor.lines("cycle start")[0] <= workers[0] < workers[-1]
    state = supervisor.state()
    assert state["worker"] in {"RUNNING", "WAITING"}
    assert state["consecutive_failures"] == 0 and state["last_exit_status"] == 0
    status, _ = supervisor.stop()
    assert status == 0
    # TERM reaches the cycle (the agent stops its own build group) and the worker.
    assert supervisor.state()["worker"] == "STOPPED"


def test_failed_worker_runs_back_off_and_are_reported(supervisor: Supervisor) -> None:
    supervisor.start(FAKE_CYCLE_SECONDS="30", FAKE_WORKER_STATUS="3")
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
        FAKE_CYCLE_SECONDS="30",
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


def test_worker_waits_for_the_serving_release_supervisor(supervisor: Supervisor) -> None:
    newer = supervisor.make_release("b" * 40)
    (supervisor.releases / "current").unlink()
    (supervisor.releases / "current").symlink_to(newer)
    supervisor.start(FAKE_CYCLE_SECONDS="3")
    time.sleep(2)
    state = supervisor.state()
    supervisor.stop()
    assert supervisor.lines("worker") == []
    assert state["worker"] == "WAITING"
    assert "new release's supervisor" in str(state["reason"])


def test_supervisor_exits_for_launchd_after_a_cutover(supervisor: Supervisor) -> None:
    newer = supervisor.make_release("b" * 40)
    supervisor.start(FAKE_CYCLE_SECONDS="2")
    time.sleep(0.5)
    (supervisor.releases / "current").unlink()
    (supervisor.releases / "current").symlink_to(newer)
    assert supervisor.process is not None
    assert supervisor.process.wait(timeout=20) == 0
