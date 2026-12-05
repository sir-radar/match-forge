"""Test controller-only launchd controls and sanitized operating output."""

from __future__ import annotations

import json
import os
import plistlib
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from scripts import operating_services, pr_controller_ops
from scripts.install_pr_delivery import configure, controller_path
from scripts.pr_controller_ops import LABEL, ControllerJobs, Installation, OpsError, logs
from scripts.pr_service_state import exclusive, write_state

PIN = "a" * 40


class Launchctl:
    def __init__(self) -> None:
        self.loaded = False
        self.disabled = False
        self.pid = 201
        self.commands: list[list[str]] = []
        self.on_bootstrap = lambda: None
        self.fail: str | None = None
        self.bootout_delay = 0
        self.unload_after: int | None = None  # print calls before bootout takes effect

    def settle_bootout(self) -> None:
        if self.unload_after == 0:
            self.loaded, self.unload_after = False, None
        elif self.unload_after is not None:
            self.unload_after -= 1

    def __call__(self, args: list[str]) -> CompletedProcess[str]:
        self.commands.append(args)
        command, target = args[:2]
        if command == self.fail:
            return CompletedProcess(args, 5, "", "sensitive config")
        if command == "print":
            self.settle_bootout()
            if not self.loaded:
                return CompletedProcess(args, 113, "", "Could not find service")
            state = "running" if self.pid > 0 else "waiting"
            return CompletedProcess(args, 0, f"\tstate = {state}\n\tpid = {self.pid}\n", "")
        if command == "print-disabled":
            state = "disabled" if self.disabled else "enabled"
            return CompletedProcess(args, 0, f'"{LABEL}" => {state}', "")
        if command == "enable":
            self.disabled = False
        if command == "disable":
            self.disabled = True
        if command == "bootstrap":
            assert not self.disabled and not self.loaded
            self.loaded = True
            self.pid += 1
            self.on_bootstrap()
        if command == "bootout":
            assert self.loaded and self.unload_after is None
            self.unload_after = self.bootout_delay
        assert target.startswith("gui/")
        return CompletedProcess(args, 0, "", "")


@pytest.fixture
def installed(tmp_path: Path) -> tuple[ControllerJobs, Launchctl, Installation]:
    root = tmp_path.resolve()
    state = root / "state"
    source = state / "deployments" / PIN
    (source / "scripts").mkdir(parents=True)
    (source / "scripts/pr_service.py").touch()
    launchctl = Launchctl()
    jobs = ControllerJobs(os.getuid(), root / "agents", launchctl)
    primary = root / "primary"
    # An existing disabled service can be refreshed without bootstrapping it.
    launchctl.disabled = True
    configure(
        jobs,
        state,
        root / "release/state.json",
        Path("/trusted/python"),
        primary,
        source,
        False,
        root / "ci-window",
    )
    args = plistlib.loads(jobs.plist.read_bytes())["ProgramArguments"]
    assert args[-4:] == ["--primary", str(primary), "--ci-window", str(root / "ci-window")]
    install = jobs.installation()
    assert install is not None and install.primary == primary
    launchctl.commands.clear()
    return jobs, launchctl, install


def test_start_stop_restart_and_idempotence(
    installed: tuple[ControllerJobs, Launchctl, Installation], capsys: pytest.CaptureFixture[str]
) -> None:
    jobs, launchctl, install = installed
    pause = install.state / "pause"
    pause.touch()
    jobs.operate("start", install)
    jobs.operate("start", install)
    assert [args[0] for args in launchctl.commands].count("bootstrap") == 1
    assert pause.exists()

    def heartbeat() -> None:
        import time

        write_state(
            install.state / "controller-status.json",
            {"pid": launchctl.pid, "pin": PIN, "heartbeat_at": time.time()},
        )

    launchctl.on_bootstrap = heartbeat
    jobs.operate("restart", install)
    jobs.status(install)
    assert "healthy" in capsys.readouterr().out
    assert pause.exists()
    jobs.operate("stop", install)
    jobs.operate("stop", install)
    assert not launchctl.loaded and launchctl.disabled
    jobs.status(install)
    output = capsys.readouterr().out
    assert "Automatic PR merges" in output
    assert "unloaded" in output and "paused" in output and "stopped" in output
    assert all(target in {jobs.domain, jobs.target} for _, target, *_ in launchctl.commands)


def test_inflight_reconcile_refuses_restart_and_reports_load_failures(
    installed: tuple[ControllerJobs, Launchctl, Installation],
) -> None:
    jobs, launchctl, install = installed
    jobs.operate("start", install)
    with exclusive(install.state / "reconcile.lock") as active:
        assert active
        with pytest.raises(OpsError, match="in flight"):
            jobs.operate("restart", install)
    assert launchctl.loaded
    assert not any(args[0] in {"bootout", "disable"} for args in launchctl.commands)
    launchctl.fail = "disable"
    with pytest.raises(OpsError, match="disable failed"):
        jobs.operate("stop", install)
    assert launchctl.loaded


def test_status_distinguishes_stale_process_and_sync(
    installed: tuple[ControllerJobs, Launchctl, Installation], capsys: pytest.CaptureFixture[str]
) -> None:
    jobs, launchctl, install = installed
    jobs.operate("start", install)
    write_state(
        install.state / "controller-status.json",
        {"pid": launchctl.pid, "pin": PIN, "heartbeat_at": 1, "last_error": "GitHub HTTP 503"},
    )
    write_state(
        install.state / "main-sync.json",
        {
            "outcome": "BLOCKED",
            "remote_sha": PIN,
            "local_sha": "b" * 40,
            "reason": "Release agent is busy.",
        },
    )
    jobs.status(install)
    output = capsys.readouterr().out
    assert "stale heartbeat" in output and "GitHub HTTP 503" in output
    assert "BLOCKED" in output and PIN in output
    launchctl.pid = 0
    jobs.status(install)
    assert "no running PID" in capsys.readouterr().out


def test_intentionally_stopped_controller_is_not_reported_as_a_repair(
    installed: tuple[ControllerJobs, Launchctl, Installation], capsys: pytest.CaptureFixture[str]
) -> None:
    # Issue #463: a stopped and disabled controller is the current policy, not a fault.
    jobs, launchctl, install = installed
    launchctl.disabled = True
    write_state(
        install.state / "controller-status.json",
        {"pid": 7, "pin": PIN, "heartbeat_at": 1, "last_error": "Blocked: OWNER_APPROVAL_REQUIRED"},
    )
    write_state(install.state / "main-sync.json", {"outcome": "BLOCKED", "reason": "stale"})
    jobs.status(install)
    output = capsys.readouterr().out
    assert "intentionally stopped" in output and "make agent-merge" in output
    for stale in ("Restore process health", "OWNER_APPROVAL_REQUIRED", "owner-approve", "BLOCKED"):
        assert stale not in output


def test_missing_plist_and_operating_status_only_read_launchd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launchctl = Launchctl()
    root = tmp_path.resolve()
    monkeypatch.setattr(operating_services, "run_launchctl", launchctl)
    monkeypatch.setattr(operating_services, "host_lines", lambda _config: [])
    state = root / "workspace" / ".local" / "release-agent"
    state.mkdir(parents=True)
    (state / "state.json").write_text("{}")
    config = root / "release-agent.json"
    config.write_text(json.dumps({"workspace": str(root / "workspace")}))
    assert operating_services.status(root, config) == 0
    assert "not installed" in capsys.readouterr().out
    assert launchctl.commands == [
        ["print", f"gui/{os.getuid()}/{label}"]
        for label in (
            *operating_services.SERVICES,
            operating_services.AGENT,
            operating_services.OPERATIONS,
        )
    ]


def test_unexpected_plist_is_rejected_and_logs_omit_raw_lines(
    installed: tuple[ControllerJobs, Launchctl, Installation], capsys: pytest.CaptureFixture[str]
) -> None:
    jobs, _, install = installed
    path = install.state / "service.log"
    path.write_text(
        f"2026-11-21 12:00:00,003 INFO Merged PR #12 at {PIN}.\n"
        "2026-11-21 12:00:00,004 ERROR private token or approval signature\n"
    )
    logs(install, jobs.uid, 2, False)
    output = capsys.readouterr().out
    assert "Merged PR #12" in output and "private token" not in output
    plist = plistlib.loads(jobs.plist.read_bytes())
    plist["EnvironmentVariables"]["PYTHONPATH"] = "/untrusted"
    jobs.plist.write_bytes(plistlib.dumps(plist))
    with pytest.raises(OpsError, match="Unexpected"):
        jobs.installation()
    del plist["EnvironmentVariables"]["PYTHONPATH"]
    plist["Label"] = "com.matchforge.api"
    jobs.plist.write_bytes(plistlib.dumps(plist))
    with pytest.raises(OpsError, match="Unexpected"):
        jobs.installation()


@pytest.mark.parametrize("ci_window", [False, True])
def test_legacy_refresh_requires_a_paused_and_explicitly_drained_job(
    installed: tuple[ControllerJobs, Launchctl, Installation], ci_window: bool
) -> None:
    jobs, launchctl, install = installed
    plist = plistlib.loads(jobs.plist.read_bytes())
    args = plist["ProgramArguments"]
    plist["ProgramArguments"] = args[:7] + (args[-2:] if ci_window else [])
    jobs.plist.write_bytes(plistlib.dumps(plist))
    legacy = jobs.installation()
    assert legacy and legacy.primary is None
    launchctl.loaded = True
    with pytest.raises(OpsError, match="Legacy"):
        jobs.unload(legacy, persist=False, legacy_drained=True)
    (install.state / "pause").touch()
    jobs.unload(legacy, persist=False, legacy_drained=True)
    assert not launchctl.loaded


def test_unload_waits_for_asynchronous_bootout(
    installed: tuple[ControllerJobs, Launchctl, Installation], monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs, launchctl, install = installed
    monkeypatch.setattr(pr_controller_ops.time, "sleep", lambda _: None)
    jobs.operate("start", install)
    launchctl.bootout_delay = 3
    jobs.operate("stop", install)
    assert not launchctl.loaded and launchctl.disabled


def test_unload_fails_closed_when_bootout_never_finishes(
    installed: tuple[ControllerJobs, Launchctl, Installation], monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs, launchctl, install = installed
    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(pr_controller_ops.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(pr_controller_ops.time, "sleep", sleep)
    jobs.operate("start", install)
    launchctl.bootout_delay = 10**6
    with pytest.raises(OpsError, match="still loaded"):
        jobs.operate("stop", install)
    assert launchctl.loaded
    assert clock[0] >= pr_controller_ops.UNLOAD_TIMEOUT


def test_controller_path_drops_the_installer_virtualenv(tmp_path: Path) -> None:
    worktree_venv = tmp_path / "worktree/.venv"
    other_venv = tmp_path / "other-venv"
    path = os.pathsep.join(
        [
            str(worktree_venv / "bin"),
            str(other_venv / "bin"),
            "/opt/homebrew/bin",
            str(tmp_path / "worktree/tools"),
            "/usr/bin",
        ]
    )
    environ = {"PATH": path, "VIRTUAL_ENV": str(worktree_venv)}
    expected = ["/opt/homebrew/bin", str(tmp_path / "worktree/tools"), "/usr/bin"]
    # VIRTUAL_ENV and the running interpreter's virtualenv are both removed.
    assert controller_path(environ, str(other_venv), "/base").split(os.pathsep) == expected
    # Outside a virtualenv only VIRTUAL_ENV-derived entries go.
    unchanged = controller_path({"PATH": path}, "/base", "/base")
    assert unchanged == path
    assert controller_path(environ, "/base", "/base").split(os.pathsep) == [
        str(other_venv / "bin"),
        *expected,
    ]


def test_configure_persists_path_without_the_worktree_virtualenv(
    installed: tuple[ControllerJobs, Launchctl, Installation], monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs, _, install = installed
    venv = install.state.parent / "worktree/.venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv / "bin"), "/usr/bin", "/bin"]))
    configure(
        jobs,
        install.state,
        install.state.parent / "release/state.json",
        Path("/trusted/python"),
        install.primary or Path("/primary"),
        install.state / "deployments" / PIN,
        False,
    )
    persisted = plistlib.loads(jobs.plist.read_bytes())["EnvironmentVariables"]["PATH"]
    assert persisted == os.pathsep.join(["/usr/bin", "/bin"])
