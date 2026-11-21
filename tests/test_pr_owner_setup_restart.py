"""Installed authority code must be served: a running service restarts once."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import pr_owner_setup as setup
from scripts.pr_owner_cli import Paths


class Host:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, running: bool) -> None:
        self.sudo_calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(setup, "launchd_running", lambda _domain, _label: running)
        monkeypatch.setattr(setup, "sudo", self.sudo)
        monkeypatch.setattr(setup, "sh", lambda *_a, **_k: SimpleNamespace(stdout="token\n"))
        monkeypatch.setattr(setup.subprocess, "check_output", lambda *_a, **_k: b"code\n")
        monkeypatch.setattr(setup.Setup, "main_sha", lambda _self: "f" * 40)

    def sudo(self, *argv: str, input_text: str | None = None) -> str:
        self.sudo_calls.append(argv)
        return ""

    def restarts(self) -> list[tuple[str, ...]]:
        return [call for call in self.sudo_calls if call[:2] == ("launchctl", "kickstart")]


KICKSTART = ("launchctl", "kickstart", "-k", f"system/{setup.LABEL}")


@pytest.fixture
def runner(tmp_path: Path) -> setup.Setup:
    return setup.Setup(Paths(local=tmp_path / "local"))


@pytest.mark.parametrize(("running", "expected"), [(True, [KICKSTART]), (False, [])])
def test_new_code_restarts_a_running_authority(
    monkeypatch: pytest.MonkeyPatch, runner: setup.Setup, running: bool, expected: Any
) -> None:
    host = Host(monkeypatch, running=running)
    monkeypatch.setattr(setup.Setup, "runtime_current", lambda _self: True)
    runner.install_code()
    assert host.restarts() == expected


def test_a_pending_runtime_defers_the_restart_to_the_runtime_step(
    monkeypatch: pytest.MonkeyPatch, runner: setup.Setup
) -> None:
    host = Host(monkeypatch, running=True)
    monkeypatch.setattr(setup.Setup, "runtime_current", lambda _self: False)
    runner.install_code()
    assert host.restarts() == []
    setup.restart_authority()  # what install_runtime does after the lock matches
    assert host.restarts() == [KICKSTART]
