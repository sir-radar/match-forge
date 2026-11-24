from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts import worktree_services as ws

ROOT = Path(__file__).resolve().parents[1]
HOUR = 3600.0


def test_project_name_matches_the_shell_derivation(tmp_path: Path) -> None:
    folder = tmp_path / "Some_Task.Name-With-A-Very-Long-Suffix"
    folder.mkdir()
    physical = str(folder.resolve())
    shell = subprocess.run(
        [
            "sh",
            "-c",
            f'. "{ROOT}/scripts/compose-project.sh"; matchforge_worktree_project "$1"',
            "-",
            physical,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert ws.expected_project(physical) == shell


def evidence(**overrides: Any) -> ws.Evidence:
    values: dict[str, Any] = {
        "project": "mf-wt-x-0123456789ab",
        "working_dir": "/w/x",
        "worktree_exists": True,
        "owned": True,
        "running": 2,
        "stopped": 0,
        "sessions": 0,
        "row_changes": 100,
        "last_start": HOUR,
        "last_git": HOUR,
        "last_file": HOUR,
    }
    values.update(overrides)
    return ws.Evidence(**values)


def two_checks(first: ws.Evidence, second: ws.Evidence, gap: float) -> ws.Decision:
    _, record = ws.decide(first, None, 10 * HOUR, 5 * 3600)
    decision, _ = ws.decide(second, record, 10 * HOUR + gap, 5 * 3600)
    return decision


def test_idle_stack_is_stopped_only_after_a_second_unchanged_observation() -> None:
    first, _ = ws.decide(evidence(), None, 10 * HOUR, 5 * 3600)
    assert first.action == "KEEP" and "first observation" in first.reason
    assert two_checks(evidence(), evidence(), 900).action == "STOP"


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        (evidence(row_changes=101), "active"),  # PostgreSQL wrote rows between checks
        (evidence(sessions=1, use=["1 PostgreSQL client session(s)"]), "in use"),
        (evidence(processes=1, use=["1 process(es) in or naming the worktree"]), "in use"),
        (evidence(last_git=9 * HOUR), "active"),  # a commit or checkout an hour ago
        (evidence(last_file=8 * HOUR), "active"),
        (evidence(last_start=7 * HOUR), "active"),  # restarted recently
        (evidence(row_changes=None, postgres_unreadable=True), "could not be read"),
        (evidence(owned=False), "does not match"),
        (evidence(running=0), "no running containers"),
    ],
)
def test_any_recent_use_or_doubt_keeps_the_stack(second: ws.Evidence, reason: str) -> None:
    decision = two_checks(evidence(), second, 900)
    assert decision.action != "STOP" and reason in decision.reason


def test_window_never_drops_below_five_hours(tmp_path: Path) -> None:
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"lifecycle_cleanup": {"inactivity_seconds": 60}}))
    assert ws.inactivity_seconds(policy) == 5 * 3600
    policy.write_text(json.dumps({"lifecycle_cleanup": {"inactivity_seconds": 7 * 3600}}))
    assert ws.inactivity_seconds(policy) == 7 * 3600
    assert ws.inactivity_seconds(None) == 5 * 3600


class FakeDocker:
    """Docker, lsof, ps and git for a host with worktree, operating and CI stacks."""

    def __init__(self, worktree: Path) -> None:
        self.worktree = str(worktree)
        self.rows = 100
        self.sessions = 0
        self.stopped: list[list[str]] = []
        name = ws.expected_project(self.worktree)
        self.containers = [
            self.container("a1", name, "postgres", self.worktree),
            self.container("a2", name, "redis", self.worktree),
            self.container("b1", ws.OPERATING_PROJECT, "postgres", "/primary"),
            self.container("c1", "mf-wt-spoofed-000000000000", "postgres", self.worktree),
            self.container("d1", "matchforge-release-rehearsal", "postgres", "/r"),
        ]

    @staticmethod
    def container(cid: str, project: str, service: str, wd: str) -> dict[str, Any]:
        return {
            "Id": cid * 6,
            "Name": f"/{project}-{service}-1",
            "Config": {
                "Labels": {
                    "com.docker.compose.project": project,
                    "com.docker.compose.service": service,
                    "com.docker.compose.project.working_dir": wd,
                }
            },
            "State": {"Running": True, "StartedAt": "2026-11-20T00:00:00.000Z"},
        }

    def __call__(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        out = ""
        if args[:2] == ["docker", "ps"]:
            out = "\n".join(c["Id"] for c in self.containers)
        elif args[:2] == ["docker", "inspect"]:
            out = json.dumps(self.containers)
        elif args[:2] == ["docker", "exec"] and "printenv" in args:
            out = "football_test\n"
        elif args[:2] == ["docker", "exec"]:
            out = f"{self.sessions} {self.rows}\n"
        elif args[:2] == ["docker", "stop"]:
            self.stopped.append(list(args[2:]))
            for c in self.containers:
                if c["Id"][:12] in args:
                    c["State"]["Running"] = False
        return subprocess.CompletedProcess(list(args), 0, out, "")


@pytest.fixture
def host(tmp_path: Path) -> tuple[FakeDocker, Path]:
    worktree = tmp_path / "wt" / "task"
    worktree.mkdir(parents=True)
    old = 1_000_000.0
    (worktree / "file.txt").write_text("x")
    import os

    os.utime(worktree / "file.txt", (old, old))
    return FakeDocker(worktree.resolve()), tmp_path / "workspace"


def test_reap_stops_only_the_owned_idle_worktree_stack(host) -> None:
    docker, workspace = host
    clock = [2_000_000_000.0]
    first = ws.reap(workspace, None, runner=docker, now=lambda: clock[0])
    assert {d.action for d in first} == {"KEEP", "SKIP"} and not docker.stopped
    clock[0] += 900
    second = ws.reap(workspace, None, runner=docker, now=lambda: clock[0])
    assert docker.stopped == [["a1a1a1a1a1a1", "a2a2a2a2a2a2"]]
    assert [d.action for d in second if d.action == "STOP"] == ["STOP"]
    events = (workspace / ".local" / "worktree-services" / "events.jsonl").read_text().splitlines()
    assert json.loads(events[-1])["action"] == "STOP"
    # The operating, rehearsal and spoofed projects are never touched.
    assert all(
        c["State"]["Running"] for c in docker.containers if c["Id"][:2] in ("b1", "c1", "d1")
    )


def test_reap_keeps_a_stack_whose_database_was_written(host) -> None:
    docker, workspace = host
    clock = [2_000_000_000.0]
    ws.reap(workspace, None, runner=docker, now=lambda: clock[0])
    docker.rows += 5
    clock[0] += 900
    ws.reap(workspace, None, runner=docker, now=lambda: clock[0])
    assert not docker.stopped


def test_reap_honours_dry_run_and_min_interval(host) -> None:
    docker, workspace = host
    clock = [2_000_000_000.0]
    ws.reap(workspace, None, runner=docker, now=lambda: clock[0], min_interval=900)
    clock[0] += 60
    assert ws.reap(workspace, None, runner=docker, now=lambda: clock[0], min_interval=900) == []
    clock[0] += 900
    dry = ws.reap(workspace, None, runner=docker, now=lambda: clock[0], dry_run=True)
    assert not docker.stopped and any("dry run: would stop" in d.reason for d in dry)


def test_a_stack_without_timestamps_waits_five_hours_from_first_sight() -> None:
    blank = evidence(last_start=None, last_git=None, last_file=None, worktree_exists=False)
    assert two_checks(blank, blank, 900).action == "KEEP"
    assert two_checks(blank, blank, 5 * HOUR).action == "STOP"


def test_reap_rechecks_database_changes_at_stop(host) -> None:
    docker, workspace = host
    clock = [2_000_000_000.0]
    ws.reap(workspace, None, runner=docker, now=lambda: clock[0])
    clock[0] += 900
    probes = 0

    def changed_at_stop(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        nonlocal probes
        if args[:3] == ["docker", "exec", "a1a1a1a1a1a1"] and "psql" in args:
            probes += 1
            if probes == 2:
                docker.rows += 1
        return docker(args)

    decisions = ws.reap(workspace, None, runner=changed_at_stop, now=lambda: clock[0])
    owned = next(
        decision
        for decision in decisions
        if decision.project == ws.expected_project(docker.worktree)
    )
    assert not docker.stopped
    assert owned.action == "KEEP" and "active within" in owned.reason
    state = ws.load_state(ws.state_dir(workspace))
    assert state["projects"][owned.project]["row_changes"] == 101
    assert state["projects"][owned.project]["last_activity"] == clock[0]


def test_reap_keeps_stack_when_postgres_final_probe_times_out(host) -> None:
    docker, workspace = host
    clock = [2_000_000_000.0]
    ws.reap(workspace, None, runner=docker, now=lambda: clock[0])
    clock[0] += 900
    probes = 0

    def unreadable_at_stop(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        nonlocal probes
        if args[:3] == ["docker", "exec", "a1a1a1a1a1a1"] and "psql" in args:
            probes += 1
            if probes == 2:
                raise subprocess.TimeoutExpired(args, timeout=60)
        return docker(args)

    decisions = ws.reap(workspace, None, runner=unreadable_at_stop, now=lambda: clock[0])
    owned = next(
        decision
        for decision in decisions
        if decision.project == ws.expected_project(docker.worktree)
    )
    assert not docker.stopped
    assert owned.action == "KEEP" and "timed out" in owned.reason


def test_reap_continues_when_one_docker_stop_times_out(host, tmp_path: Path) -> None:
    docker, workspace = host
    other = tmp_path / "zzz"
    other.mkdir()
    first_name = ws.expected_project(docker.worktree)
    other_name = ws.expected_project(str(other))
    docker.containers.append(docker.container("e1", other_name, "postgres", str(other)))
    clock = [2_000_000_000.0]
    ws.reap(workspace, None, runner=docker, now=lambda: clock[0])
    clock[0] += 6 * 3600

    def slow_first_stop(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["docker", "stop"] and "a1a1a1a1a1a1" in args:
            raise subprocess.TimeoutExpired(args, timeout=60)
        return docker(args)

    decisions = {
        decision.project: decision
        for decision in ws.reap(
            workspace,
            None,
            runner=slow_first_stop,
            now=lambda: clock[0],
        )
    }
    assert decisions[first_name].action == "KEEP"
    assert "timed out" in decisions[first_name].reason
    assert decisions[other_name].action == "STOP"
    assert docker.stopped == [["e1e1e1e1e1e1"]]


def test_an_unreadable_sample_does_not_count_as_an_idle_observation() -> None:
    assert two_checks(evidence(activity_error="timed out"), evidence(), 900).action == "KEEP"


def test_reap_keeps_a_container_restarted_at_stop(host) -> None:
    docker, workspace = host
    clock = [2_000_000_000.0]
    ws.reap(workspace, None, runner=docker, now=lambda: clock[0])
    clock[0] += 900
    inspections = 0

    def restarted_at_stop(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        nonlocal inspections
        if args[:2] == ["docker", "inspect"]:
            inspections += 1
            if inspections == 2:
                docker.containers[0]["State"]["StartedAt"] = datetime.fromtimestamp(
                    clock[0], UTC
                ).isoformat()
        return docker(args)

    decisions = ws.reap(workspace, None, runner=restarted_at_stop, now=lambda: clock[0])
    owned = next(
        decision
        for decision in decisions
        if decision.project == ws.expected_project(docker.worktree)
    )
    assert not docker.stopped
    assert owned.action == "KEEP" and "active within" in owned.reason
