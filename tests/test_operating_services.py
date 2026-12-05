import fcntl
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from scripts.operating_services import AGENT, SERVICES, Jobs, ServiceError, release_summary

DOMAIN = "gui/501"


class FakeLaunchctl:
    def __init__(self, loaded: set[str]) -> None:
        self.loaded = set(loaded)
        self.disabled: set[str] = set()
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> int:
        self.calls.append(args)
        verb, target = args[0], args[-1]
        label = Path(target).stem if verb == "bootstrap" else target.split("/")[-1]
        if verb == "print":
            return 0 if label in self.loaded else 113
        if verb == "bootout":
            self.loaded.discard(label)
        elif verb == "disable":
            self.disabled.add(label)
        elif verb == "enable":
            self.disabled.discard(label)
        elif verb == "bootstrap":
            if label in self.disabled:
                return 5
            self.loaded.add(label)
        return 0


def jobs(tmp_path: Path, fake: FakeLaunchctl) -> Jobs:
    config: dict[str, Any] = {
        "workspace": str(tmp_path / "workspace"),
        "services": {"api": {"version_url": "http://api/version"}},
    }
    agents = tmp_path / "LaunchAgents"
    agents.mkdir(exist_ok=True)
    for label in (AGENT, *SERVICES):
        (agents / f"{label}.plist").write_text("")
    return Jobs(config, agents, run=fake, domain=DOMAIN)


def test_stop_unloads_and_disables_agent_first(tmp_path: Path) -> None:
    fake = FakeLaunchctl({AGENT, *SERVICES})
    jobs(tmp_path, fake).stop(timeout=1)
    assert fake.loaded == set()
    assert fake.disabled == {AGENT, *SERVICES}
    bootouts = [call[1] for call in fake.calls if call[0] == "bootout"]
    assert bootouts[0] == f"{DOMAIN}/{AGENT}"


def test_stop_is_idempotent(tmp_path: Path) -> None:
    fake = FakeLaunchctl(set())
    jobs(tmp_path, fake).stop(timeout=1)
    assert fake.disabled == {AGENT, *SERVICES}
    assert not [call for call in fake.calls if call[0] == "bootout"]


def test_stop_refuses_while_a_release_cycle_holds_the_lock(tmp_path: Path) -> None:
    fake = FakeLaunchctl({AGENT, *SERVICES})
    subject = jobs(tmp_path, fake)
    subject.lock_path.parent.mkdir(parents=True)
    with subject.lock_path.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(ServiceError, match="still running"):
            subject.stop(timeout=0)
    assert fake.loaded == {AGENT, *SERVICES}
    assert fake.disabled == set()


def test_stop_waits_for_the_cycle_to_finish(tmp_path: Path) -> None:
    fake = FakeLaunchctl({AGENT, *SERVICES})
    subject = jobs(tmp_path, fake)
    subject.lock_path.parent.mkdir(parents=True)
    held = subject.lock_path.open("a")
    fcntl.flock(held, fcntl.LOCK_EX)
    release = threading.Timer(0.2, held.close)
    release.start()
    with subject.cycle_lock(timeout=5, poll=0.05):
        assert held.closed
    release.join()


def test_start_restores_what_stop_turned_off(tmp_path: Path) -> None:
    fake = FakeLaunchctl({AGENT, *SERVICES})
    subject = jobs(tmp_path, fake)
    subject.stop(timeout=1)
    subject.start(timeout=1, fetch=lambda url: {"release_id": "r1"})
    assert fake.loaded == {AGENT, *SERVICES}
    assert fake.disabled == set()
    bootstraps = [Path(call[2]).stem for call in fake.calls if call[0] == "bootstrap"]
    assert bootstraps[-1] == AGENT


def test_start_changes_nothing_when_a_property_list_is_missing(tmp_path: Path) -> None:
    fake = FakeLaunchctl(set())
    subject = jobs(tmp_path, fake)
    subject.plist(AGENT).unlink()
    with pytest.raises(ServiceError, match="Missing launchd property lists"):
        subject.start(timeout=1, fetch=lambda url: {})
    assert fake.calls == []


def test_start_reports_a_service_that_never_answers(tmp_path: Path) -> None:
    def down(url: str) -> dict[str, Any]:
        raise OSError("connection refused")

    with pytest.raises(ServiceError, match="did not answer"):
        jobs(tmp_path, FakeLaunchctl(set())).start(timeout=0, fetch=down)


def test_release_summary_separates_remote_pending_and_deployed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #448: services-status names the merge seen, why it waits and what serves."""
    # The workspace is no checkout, even when tmp_path lies inside one.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    workspace = tmp_path / "workspace"
    state = workspace / ".local" / "release-agent"
    state.mkdir(parents=True)
    config = tmp_path / "release-agent.json"
    config.write_text(json.dumps({"workspace": str(workspace)}))
    records = [
        {"sha": "a" * 40, "state": "FAILED", "outcome": "old history"},
        {"sha": "b" * 40, "state": "SUCCEEDED"},
        {"sha": "c" * 40, "state": "SUPERSEDED"},
        {"sha": "d" * 40, "state": "BLOCKED", "blocked_reason": "No backup destination."},
        {"sha": "e" * 40, "state": "PREPARING"},
    ]
    (state / "state.json").write_text(
        json.dumps(
            {
                "running": {"sha": "b" * 40, "release_id": "r1"},
                "agent": {"remote": "AVAILABLE", "last_cycle_at": "t"},
                "releases": records,
            }
        )
    )
    lines = release_summary(config)
    assert lines[0] == f"  deployed: {'b' * 12} (r1)"
    assert lines[1].startswith(f"  latest merge seen on main: {'e' * 12}")
    assert lines[2] == "  local checkout (not used for releases): unknown"
    assert lines[3:] == [
        f"  {'d' * 12}: BLOCKED — No backup destination.",
        f"  {'e' * 12}: PREPARING",
    ]


def test_release_summary_shows_the_open_backup_phase(tmp_path: Path) -> None:
    """Issue #465: BACKING_UP names its measured phase instead of only the state."""
    workspace = tmp_path / "workspace"
    state = workspace / ".local" / "release-agent"
    state.mkdir(parents=True)
    config = tmp_path / "release-agent.json"
    config.write_text(json.dumps({"workspace": str(workspace)}))
    progress = {
        "started_at": "2026-11-22T05:32:41Z",
        "phase": "RESTORE_REHEARSAL",
        "phase_started_at": "2026-11-22T05:53:00Z",
        "completed": [
            {"phase": "CLEANUP", "seconds": 2.6},
            {"phase": "DUMP_AND_UPLOAD", "seconds": 935.4},
        ],
    }
    records = [
        {"sha": "b" * 40, "state": "SUCCEEDED", "backup_progress": progress | {"finished_at": "t"}},
        {
            "sha": "c" * 40,
            "state": "BACKING_UP",
            "step": "BACKUP",
            "step_started_at": "2026-11-22T05:32:41Z",
            "backup_progress": progress,
        },
    ]
    (state / "state.json").write_text(
        json.dumps({"running": {"sha": "a" * 40}, "agent": {}, "releases": records})
    )
    assert release_summary(config)[3:] == [
        f"  {'b' * 12}: SUCCEEDED",
        f"  {'c' * 12}: BACKING_UP",
        "    BACKUP step started 2026-11-22T05:32:41Z",
        "    backup phase RESTORE_REHEARSAL since 2026-11-22T05:53:00Z"
        " (done: CLEANUP 3 s, DUMP_AND_UPLOAD 935 s)",
    ]


def test_release_summary_reports_the_worker_and_open_operations(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    state = workspace / ".local" / "release-agent"
    (state / "operation-status").mkdir(parents=True)
    config = tmp_path / "release-agent.json"
    config.write_text(json.dumps({"workspace": str(workspace)}))
    activation = {"serving_sha": "a" * 40, "cutoff": "2026-11-22T06:21:37Z"}
    (state / "state.json").write_text(
        json.dumps(
            {
                "running": {"sha": "a" * 40},
                "agent": {},
                "releases": [],
                "operation_activation": {
                    "done": activation,
                    "cases": activation,
                    "ledger": activation,
                },
                "operation_progress": {"done": {"status": "COMPLETED"}},
            }
        )
    )
    (state / "operation-status/cases.json").write_text(
        json.dumps({"status": "BLOCKED", "reason": "Migrations verified."})
    )
    lines = release_summary(config)
    assert lines[3:] == [
        "  operation worker: no report yet (the supervisor has not started it)",
        "  operation cases: BLOCKED — Migrations verified.",
        "  operation ledger: PENDING — No worker has checked it yet.",
    ]
    (state / "operation-worker.json").write_text(
        json.dumps(
            {
                "worker": "RUNNING",
                "checked_at": "t",
                "consecutive_failures": 0,
                "reason": "Running.",
            }
        )
    )
    assert (
        release_summary(config)[3]
        == "  operation worker: RUNNING (checked t, failures 0) — Running."
    )
