"""Docker Compose project isolation between the operating stack and worktrees.

On 18 November 2026 football-forecasting-postgres-1 was recreated from a linked
worktree: every checkout's compose.yaml named the project football-forecasting,
so `docker compose up` anywhere took over the operating containers, and `make
clean` in any worktree would have removed the operating volumes.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OPERATING = "football-forecasting"
ENV = (
    "POSTGRES_DB=football\nPOSTGRES_USER=football\nPOSTGRES_PASSWORD=secret\n"
    "POSTGRES_PORT=5432\nREDIS_PORT=6379\nPOSTGRES_ADDR=127.0.0.1:5432\n"
    "REDIS_ADDR=127.0.0.1:6379\n"
    "DATABASE_URL=postgresql://football:secret@127.0.0.1:5432/football?sslmode=disable\n"
)


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def checkouts(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A primary checkout with two linked worktrees, each with a copied .env."""
    primary = tmp_path / "match-forge"
    (primary / "scripts").mkdir(parents=True)
    for name in ("compose-project.sh", "compose.sh", "load-env.sh", "operating-env.sh"):
        shutil.copy2(ROOT / "scripts" / name, primary / "scripts" / name)
    for name in ("compose.yaml", "compose.worktree.yaml"):
        shutil.copy2(ROOT / name, primary / name)
    (primary / ".gitignore").write_text(".env\n")
    git(primary, "init", "-q", "-b", "main")
    git(primary, "add", ".")
    git(primary, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "x")
    first, second = tmp_path / "wt" / "task-a", tmp_path / "wt" / "task-b"
    for worktree in (first, second):
        git(primary, "worktree", "add", "-q", "--detach", str(worktree))
    for checkout in (primary, first, second):
        (checkout / ".env").write_text(ENV)
    return primary, first, second


def resolve(checkout: Path, **env: str) -> dict[str, str]:
    """Source the loader in checkout and return the variables it exports."""
    script = ". ./scripts/load-env.sh && env"
    result = subprocess.run(
        ["sh", "-c", script],
        cwd=checkout,
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"), **env},
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def test_only_the_operating_checkout_resolves_to_the_reserved_project(checkouts) -> None:
    primary, first, second = checkouts
    names = [resolve(c)["MATCHFORGE_COMPOSE_PROJECT"] for c in checkouts]
    assert names[0] == OPERATING
    assert len(set(names)) == 3
    for worktree, name in zip((first, second), names[1:], strict=True):
        assert re.fullmatch(r"mf-wt-task-[ab]-[0-9a-f]{12}", name)
        assert resolve(worktree)["MATCHFORGE_COMPOSE_PROJECT"] == name, "not deterministic"


def test_worktrees_get_their_own_ports_and_database_url(checkouts) -> None:
    primary, first, second = checkouts
    operating, a, b = (resolve(c) for c in checkouts)
    assert operating["POSTGRES_PORT"] == "5432"
    assert operating["DATABASE_URL"].startswith("postgresql://football:secret@127.0.0.1:5432/")
    ports = {operating["POSTGRES_PORT"], a["POSTGRES_PORT"], b["POSTGRES_PORT"]}
    assert len(ports) == 3
    for env in (a, b):
        assert int(env["REDIS_PORT"]) == int(env["POSTGRES_PORT"]) + 1
        assert env["DATABASE_URL"] == (
            f"postgresql://football:secret@127.0.0.1:{env['POSTGRES_PORT']}/football?sslmode=disable"
        )
        assert env["POSTGRES_ADDR"] == f"127.0.0.1:{env['POSTGRES_PORT']}"


def test_a_self_isolated_worktree_keeps_its_ports_but_not_the_operating_name(checkouts) -> None:
    _, first, _ = checkouts
    (first / ".env").write_text(ENV.replace("5432", "55999") + "MATCHFORGE_DEV_ISOLATED=true\n")
    env = resolve(first)
    assert env["POSTGRES_PORT"] == "55999"
    assert env["MATCHFORGE_COMPOSE_PROJECT"].startswith("mf-wt-task-a-")


def test_a_worktree_cannot_claim_the_operating_project(checkouts) -> None:
    primary, first, _ = checkouts
    with pytest.raises(RuntimeError, match="reserved for the operating stack"):
        resolve(first, MATCHFORGE_COMPOSE_PROJECT=OPERATING)
    # COMPOSE_PROJECT_NAME is dropped rather than obeyed.
    env = resolve(first, COMPOSE_PROJECT_NAME=OPERATING)
    assert "COMPOSE_PROJECT_NAME" not in env
    assert env["MATCHFORGE_COMPOSE_PROJECT"] != OPERATING
    # A name copied into .env never applies; only the caller can choose one.
    (first / ".env").write_text(ENV + f"MATCHFORGE_COMPOSE_PROJECT={OPERATING}\n")
    assert resolve(first)["MATCHFORGE_COMPOSE_PROJECT"] != OPERATING
    assert (
        resolve(primary, MATCHFORGE_COMPOSE_PROJECT="matchforge-ci-1")["MATCHFORGE_COMPOSE_PROJECT"]
        == "matchforge-ci-1"
    )


def test_a_folder_that_is_not_a_git_checkout_gets_no_project(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    for name in ("compose-project.sh", "load-env.sh", "operating-env.sh"):
        shutil.copy2(ROOT / "scripts" / name, tmp_path / "scripts" / name)
    (tmp_path / ".env").write_text(ENV)
    with pytest.raises(RuntimeError, match="not a Git checkout"):
        resolve(tmp_path, GIT_CEILING_DIRECTORIES=str(tmp_path.parent))
    # A restored application uses only the project its caller names.
    env = resolve(
        tmp_path,
        GIT_CEILING_DIRECTORIES=str(tmp_path.parent),
        MATCHFORGE_COMPOSE_PROJECT="matchforge-ci-7",
    )
    assert env["MATCHFORGE_COMPOSE_PROJECT"] == "matchforge-ci-7"
    assert env["POSTGRES_PORT"] == "5432"


def fake_docker(tmp_path: Path) -> dict[str, str]:
    """A docker stand-in that records its arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$DOCKER_LOG"\n')
    (bin_dir / "docker").chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ['PATH']}", "DOCKER_LOG": str(tmp_path / "docker.log")}


def run_compose(
    checkout: Path, env: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["./scripts/compose.sh", *args], cwd=checkout, env=env, capture_output=True, text=True
    )


def test_the_wrapper_passes_the_resolved_project_and_ports(checkouts, tmp_path: Path) -> None:
    _, first, _ = checkouts
    env = fake_docker(tmp_path)
    assert run_compose(first, env, "up", "-d", "--wait").returncode == 0
    argv = Path(env["DOCKER_LOG"]).read_text().splitlines()
    project = argv[argv.index("--project-name") + 1]
    assert project == resolve(first)["MATCHFORGE_COMPOSE_PROJECT"]
    assert argv[argv.index("--project-directory") + 1] == str(first.resolve())


def test_only_worktrees_get_the_slow_idle_healthcheck(checkouts, tmp_path: Path) -> None:
    """The operating stack keeps compose.yaml alone, so its containers are never recreated."""
    primary, first, _ = checkouts
    env = fake_docker(tmp_path)
    log = Path(env["DOCKER_LOG"])
    assert run_compose(first, env, "up", "-d").returncode == 0
    worktree = log.read_text().splitlines()
    files = [worktree[i + 1] for i, arg in enumerate(worktree) if arg == "--file"]
    assert files == [
        str(first.resolve() / "compose.yaml"),
        str(first.resolve() / "compose.worktree.yaml"),
    ]
    assert worktree[-2:] == ["up", "-d"]
    assert run_compose(primary, env, "up", "-d").returncode == 0
    operating = log.read_text().splitlines()
    assert "compose.worktree.yaml" not in " ".join(operating)


@pytest.mark.parametrize(
    "args",
    [("down", "--volumes"), ("down", "-v"), ("--ansi", "never", "down", "-v"), ("rm", "-v")],
)
def test_the_wrapper_never_removes_operating_volumes(checkouts, tmp_path: Path, args) -> None:
    primary, first, _ = checkouts
    env = fake_docker(tmp_path)
    refused = run_compose(primary, env, *args)
    assert refused.returncode == 1
    assert "refusing to remove volumes of the operating project" in refused.stderr
    assert not Path(env["DOCKER_LOG"]).exists()
    # A worktree's own volumes are disposable.
    assert run_compose(first, env, *args).returncode == 0


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker CLI unavailable")
def test_the_pitr_archive_applies_only_when_the_operating_checkout_turns_it_on(checkouts) -> None:
    primary, first, _ = checkouts
    for checkout in (primary, first):
        folder = checkout / "infrastructure" / "pitr"
        folder.mkdir(parents=True)
        shutil.copy2(ROOT / "infrastructure/pitr/compose.pitr.yaml", folder)

    def config(checkout: Path, **env: str) -> str:
        result = subprocess.run(
            ["./scripts/compose.sh", "config"],
            cwd=checkout,
            env=os.environ | {"MATCHFORGE_PITR_IMAGE": "i", "MATCHFORGE_PITR_REPOSITORY": "/r",
                              "MATCHFORGE_PITR_CONFIG": "/c"} | env,
            capture_output=True,
            text=True,
        )  # fmt: skip
        assert result.returncode == 0, result.stderr
        return result.stdout

    assert "archive_mode" not in config(primary)
    assert "archive_mode" not in config(first, MATCHFORGE_PITR_ARCHIVE="on")
    active = config(primary, MATCHFORGE_PITR_ARCHIVE="on")
    assert "archive_mode=on" in active and "init: true" in active


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker CLI unavailable")
def test_compose_resolves_distinct_projects_and_refuses_plain_use(checkouts) -> None:
    """`docker compose config` reads the file only; it touches no container."""
    primary, first, second = checkouts
    names = []
    for checkout in checkouts:
        result = subprocess.run(
            ["./scripts/compose.sh", "config", "--format", "json"],
            cwd=checkout,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        names.append(re.search(r'"name":\s*"([^"]+)"', result.stdout).group(1))
    assert names[0] == OPERATING and len(set(names)) == 3
    plain = subprocess.run(
        ["docker", "compose", "config"],
        cwd=first,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "MATCHFORGE_COMPOSE_PROJECT"},
    )
    assert plain.returncode != 0
    assert "scripts/compose.sh" in plain.stderr


def test_the_shell_and_go_resolvers_agree() -> None:
    script = f'. "{ROOT}/scripts/compose-project.sh"; matchforge_worktree_project "$1"'
    path = "/Users/dev/match-forge/.local/worktrees/Release_Cleanup.v2"
    name = subprocess.check_output(["sh", "-c", script, "sh", path], text=True).strip()
    go_test = (ROOT / "go/api/internal/storage/compose_project_test.go").read_text()
    assert name == "mf-wt-release-cleanup-v2-0ce60eff3ff1"
    assert f'"{name}"' in go_test


TRACKED_SOURCES = ("*.sh", "*.py", "*.go", "Makefile", "*.yml", "*.yaml")


def test_nothing_runs_plain_docker_compose() -> None:
    """Every Compose call goes through scripts/compose.sh (the prototype has its own file)."""
    files = subprocess.check_output(["git", "ls-files", *TRACKED_SOURCES], cwd=ROOT, text=True)
    offenders = []
    for name in files.split():
        if name.startswith(("experiments/", "docs/")) or name in {
            "tests/test_compose_isolation.py",
            "scripts/compose.sh",
        }:
            continue
        text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            plain = re.search(r'(^|[\s;(&|])docker compose (?!version)|"docker",\s*"compose"', line)
            if plain and "PROTOTYPE_COMPOSE" not in line:
                offenders.append(f"{name}:{number}")
    assert offenders == []
