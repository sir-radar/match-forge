from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import install_release_bootstrap as bootstrap


def test_authorization_binds_commit_and_serving_release() -> None:
    message = bootstrap.message("a" * 40, "b" * 40)
    assert "release-agent-bootstrap" in message and "a" * 40 in message and "b" * 40 in message
    assert message != bootstrap.message("a" * 40, "c" * 40)


def release(root: Path, name: str, *, owner_merge: bool) -> Path:
    path = root / name
    (path / "scripts").mkdir(parents=True)
    (path / "scripts/pr_ci_window.py").write_text("CI_NONBLOCKING = 1\n")
    marker = 'OWNER_MERGE = "OWNER_MANUAL_MERGE"\n' if owner_merge else ""
    (path / "scripts/release_agent.py").write_text(marker)
    (path / "scripts/run_release_agent.sh").write_text('echo "supervisor $1 $2"\n')
    return path


def test_wrapper_runs_pinned_cycle_until_an_owner_merge_release_serves(tmp_path: Path) -> None:
    releases = tmp_path / "releases"
    old = release(releases, "old", owner_merge=False)
    source = tmp_path / "pinned"
    (source / ".venv/bin").mkdir(parents=True)
    python = source / ".venv/bin/python"
    python.write_text('#!/bin/sh\necho "pinned $*"\n')
    python.chmod(0o755)
    (releases / "current").symlink_to(old)
    script = tmp_path / "run.sh"
    script.write_text(bootstrap.wrapper(tmp_path / "agent.json", releases, source))

    def run() -> str:
        return subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True).stdout

    assert run().startswith("pinned -m scripts.release_agent --config")
    new = release(releases, "new", owner_merge=True)
    (releases / "current").unlink()
    (releases / "current").symlink_to(new)
    assert run().startswith("supervisor")


def test_repin_reads_the_saved_original_job(tmp_path: Path, monkeypatch: Any) -> None:
    import plistlib

    releases = tmp_path / "releases"
    serving = release(releases, "a" * 40, owner_merge=False)
    (releases / "current").symlink_to(serving)
    state = tmp_path / "state"
    (state / "agent-bootstrap").mkdir(parents=True)
    agent = ["/bin/sh", str(serving / "scripts/run_release_agent.sh"), "cfg.json", str(releases)]
    (state / "agent-bootstrap/original.plist").write_bytes(
        plistlib.dumps({"Label": bootstrap.LABEL, "ProgramArguments": agent})
    )
    wrapper_job = tmp_path / "agent.plist"
    wrapper_job.write_bytes(
        plistlib.dumps({"ProgramArguments": ["/bin/sh", str(state / "agent-bootstrap/run.sh")]})
    )
    monkeypatch.setattr(bootstrap, "PLIST", wrapper_job)
    monkeypatch.setattr(bootstrap, "owner_key", lambda _: None)
    with pytest.raises(SystemExit, match="OWNER_SIGNATURE_REQUIRED"):
        bootstrap.install("b" * 40, tmp_path / "none.sig", tmp_path, state, tmp_path)
    request = (state / "agent-bootstrap-request.txt").read_text()
    assert request == bootstrap.message("b" * 40, "a" * 40)
