from __future__ import annotations

import subprocess
from pathlib import Path

from scripts import install_release_bootstrap as bootstrap


def test_authorization_binds_commit_and_serving_release() -> None:
    message = bootstrap.message("a" * 40, "b" * 40)
    assert "release-agent-bootstrap" in message and "a" * 40 in message and "b" * 40 in message
    assert message != bootstrap.message("a" * 40, "c" * 40)


def release(root: Path, name: str, *, nonblocking: bool) -> Path:
    path = root / name
    (path / "scripts").mkdir(parents=True)
    marker = "CI_NONBLOCKING = 1\n" if nonblocking else ""
    (path / "scripts/pr_ci_window.py").write_text(marker)
    (path / "scripts/run_release_agent.sh").write_text('echo "supervisor $1 $2"\n')
    return path


def test_wrapper_runs_pinned_cycle_until_a_nonblocking_release_serves(tmp_path: Path) -> None:
    releases = tmp_path / "releases"
    old = release(releases, "old", nonblocking=False)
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
    new = release(releases, "new", nonblocking=True)
    (releases / "current").unlink()
    (releases / "current").symlink_to(new)
    assert run().startswith("supervisor")
