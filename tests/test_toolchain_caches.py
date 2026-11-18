"""Dependency cache locations chosen by scripts/toolchain.sh.

Before 18 November 2026 every linked worktree kept its own Go, uv and
golangci-lint caches (1-2 GB each). Those copies blocked five-hour worktree
cleanup as possible task evidence and multiplied disk use.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VARIABLES = ("GOCACHE", "GOMODCACHE", "UV_CACHE_DIR", "GOLANGCI_LINT_CACHE")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def caches(project: Path, release_cache: str | None = None) -> dict[str, str]:
    script = f'. "{ROOT}/scripts/toolchain.sh"; ' + "; ".join(
        f'echo "{name}=${name}"' for name in VARIABLES
    )
    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(project),
        "FOOTBALL_PROJECT_ROOT": str(project),
    }
    if release_cache:
        environment["MATCHFORGE_CACHE_ROOT"] = release_cache
    output = subprocess.run(
        ["sh", "-c", script],
        cwd=project,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return dict(line.split("=", 1) for line in output.splitlines())


def test_linked_worktrees_share_the_primary_checkouts_caches(tmp_path: Path) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    git(primary, "init", "-q", "-b", "main")
    git(
        primary,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "init",
    )
    worktree = tmp_path / "worktree"
    git(primary, "worktree", "add", "-q", "--detach", str(worktree))

    # Without a primary .local there is nothing to share; each checkout uses its own.
    assert caches(worktree)["GOCACHE"] == f"{worktree}/.local/go-cache"

    (primary / ".local").mkdir()
    shared = {name: caches(primary)[name] for name in VARIABLES}
    assert caches(worktree) == shared
    assert shared["GOMODCACHE"] == f"{primary}/.local/go-mod-cache"
    assert shared["GOLANGCI_LINT_CACHE"] == f"{primary}/.local/golangci-lint-cache"

    # Release builds keep their own explicit cache root.
    release = caches(worktree, release_cache="/releases/.cache")
    assert release["GOCACHE"] == "/releases/.cache/go-cache"
    assert release["UV_CACHE_DIR"] == "/releases/.cache/uv-cache"
