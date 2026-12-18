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
from collections.abc import Callable
from datetime import datetime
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
    if [ -n "${FAKE_ACTIVE_OP:-}" ]; then
        python3 -c 'import json, os, sys
from pathlib import Path
p = Path(sys.argv[1])
p.write_text(json.dumps({"operation_id": sys.argv[2], "pid": os.getppid()}))
' "$FAKE_ACTIVE_FILE" "$FAKE_ACTIVE_OP"
    fi
    if [ -n "${FAKE_IGNORE_STOP:-}" ]; then trap "" TERM; fi
    sleep "${FAKE_WORKER_SECONDS:-0}"
    if [ -n "${FAKE_ACTIVE_FILE:-}" ]; then rm -f "$FAKE_ACTIVE_FILE"; fi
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
        MATCHFORGE_WORKER_TIMEOUT_RESTART="60",
    )
    time.sleep(5)
    state = supervisor.state()
    status, stderr = supervisor.stop()
    assert status == 0 and "exceeded 2 s" in stderr
    assert state["last_exit_status"] == 124 and state["worker"] == "BACKING_OFF"
    assert len(supervisor.lines("worker")) == 1


def wait_for(condition: Callable[[], bool], seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the expected state never came"
        time.sleep(0.1)


def test_a_worker_restarts_soon_after_its_limit_and_backs_off_when_limits_repeat(
    supervisor: Supervisor,
) -> None:
    """12 December 2026: one normal one-hour limit idled R08 for the 30-minute cap."""
    supervisor.start(
        FAKE_WORKER_SECONDS="10",
        MATCHFORGE_WORKER_TIMEOUT="1",
        MATCHFORGE_WORKER_TIMEOUT_RESTART="2",
        MATCHFORGE_WORKER_BACKOFF_LIMIT="60",
    )
    wait_for(lambda: len(supervisor.lines("worker")) >= 3)
    status, _ = supervisor.stop()
    assert status == 0
    runs = [
        json.loads(line)
        for line in (supervisor.heartbeat.parent / "operation-worker-runs.jsonl")
        .read_text()
        .splitlines()
    ]
    assert [run["exit_status"] for run in runs[:2]] == [124, 124]
    assert runs[0]["idle_before_seconds"] is None and runs[0]["seconds"] >= 1
    started = supervisor.lines("worker")
    ended = [int(datetime.fromisoformat(run["ended_at"]).timestamp()) for run in runs[:2]]
    assert 2 <= started[1] - ended[0] <= 3  # the short restart, not the 60 s cap
    assert started[2] - ended[1] >= 4  # twice in a row: the delay doubles
    assert runs[1]["idle_before_seconds"] == started[1] - ended[0]


def test_repeated_limits_are_escalated_in_the_heartbeat(supervisor: Supervisor) -> None:
    supervisor.start(
        FAKE_WORKER_SECONDS="10",
        MATCHFORGE_WORKER_TIMEOUT="1",
        MATCHFORGE_WORKER_TIMEOUT_RESTART="1",
    )
    wait_for(supervisor.heartbeat.exists)
    wait_for(lambda: "in a row" in str(supervisor.state()["reason"]))
    state = supervisor.state()
    status, _ = supervisor.stop()
    assert status == 0 and "Review the operation" in str(state["reason"])


def test_a_worker_that_ignores_the_stop_is_killed_before_the_next_starts(
    supervisor: Supervisor,
) -> None:
    supervisor.start(
        FAKE_WORKER_SECONDS="10",
        FAKE_IGNORE_STOP="1",
        MATCHFORGE_WORKER_TIMEOUT="1",
        MATCHFORGE_WORKER_STOP_GRACE="1",
        MATCHFORGE_WORKER_TIMEOUT_RESTART="1",
    )
    wait_for(lambda: len(supervisor.lines("worker")) >= 2)
    _, stderr = supervisor.stop()
    assert "ignored the stop" in stderr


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


def test_pausing_the_active_operation_stops_the_worker_immediately_without_backoff(
    supervisor: Supervisor,
) -> None:
    """An active in-process operation is stopped on pause instead of holding the lock."""
    state_dir = supervisor.heartbeat.parent
    active_file = state_dir / "operation-worker-active.json"
    pause_dir = state_dir / "operation-pauses"
    pause_dir.mkdir(parents=True)
    supervisor.start(
        FAKE_WORKER_SECONDS="30",
        FAKE_ACTIVE_OP="canonical-identity-consolidation-prod-20261218",
        FAKE_ACTIVE_FILE=str(active_file),
        MATCHFORGE_WORKER_TIMEOUT="600",
        MATCHFORGE_WORKER_PAUSE_STOP_GRACE="2",
    )
    wait_for(active_file.exists)
    pause_file = pause_dir / "canonical-identity-consolidation-prod-20261218.json"
    pause_file.write_text(
        json.dumps({"operation_id": "canonical-identity-consolidation-prod-20261218"})
    )
    pause_file.chmod(0o600)
    wait_for(lambda: len(supervisor.lines("worker")) >= 2, seconds=15)
    state = supervisor.state()
    status, stderr = supervisor.stop()
    assert status == 0 and "Active operation pause requested" in stderr
    assert state["consecutive_failures"] == 0
    assert state["worker"] != "BACKING_OFF"
    assert not active_file.exists()


def test_pausing_an_active_operation_that_ignores_term_force_kills_and_restarts(
    supervisor: Supervisor,
) -> None:
    state_dir = supervisor.heartbeat.parent
    active_file = state_dir / "operation-worker-active.json"
    pause_dir = state_dir / "operation-pauses"
    pause_dir.mkdir(parents=True)
    supervisor.start(
        FAKE_WORKER_SECONDS="30",
        FAKE_ACTIVE_OP="op-stubborn",
        FAKE_ACTIVE_FILE=str(active_file),
        FAKE_IGNORE_STOP="1",
        MATCHFORGE_WORKER_TIMEOUT="600",
        MATCHFORGE_WORKER_STOP_GRACE="1",
        MATCHFORGE_WORKER_PAUSE_STOP_GRACE="1",
    )
    wait_for(active_file.exists)
    pause_file = pause_dir / "op-stubborn.json"
    pause_file.write_text(json.dumps({"operation_id": "op-stubborn"}))
    pause_file.chmod(0o600)
    wait_for(lambda: len(supervisor.lines("worker")) >= 2, seconds=15)
    status, stderr = supervisor.stop()
    assert status == 0 and "ignored the stop for 1 s" in stderr
    assert not active_file.exists()
