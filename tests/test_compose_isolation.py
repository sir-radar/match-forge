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
    for name in (
        "compose-project.sh",
        "compose.sh",
        "load-env.sh",
        "operating-env.sh",
        "dev-compose.sh",
        "dev_services.py",
    ):
        shutil.copy2(ROOT / "scripts" / name, primary / "scripts" / name)
    for name in ("compose.yaml", "compose.worktree.yaml", "compose.dev.yaml"):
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


@pytest.fixture
def mirror(tmp_path: Path, checkouts) -> tuple[Path, Path]:
    """Two verification checkouts of a bare mirror, as scripts/pr_local_ci.py creates."""
    bare = tmp_path / "mirror.git"
    git(tmp_path, "clone", "-q", "--bare", str(checkouts[0]), str(bare))
    trees = tmp_path / "ci" / "task-a", tmp_path / "ci" / "task-b"
    for tree in trees:
        git(bare, "worktree", "add", "-q", "--detach", str(tree))
        (tree / ".env").write_text(ENV)
    return trees


def settings_file(worktree: Path) -> Path:
    command = ["git", "rev-parse", "--path-format=absolute", "--git-dir"]
    return (
        Path(subprocess.check_output(command, cwd=worktree, text=True).strip())
        / "matchforge-dev.env"
    )


def test_worktrees_share_the_development_servers_and_never_the_operating_ones(checkouts) -> None:
    primary, first, second = checkouts
    assert resolve(primary)["MATCHFORGE_COMPOSE_PROJECT"] == OPERATING
    assert resolve(primary)["DATABASE_URL"].endswith("@127.0.0.1:5432/football?sslmode=disable")
    # Before make up the copied operating settings are already gone.
    env = resolve(first, MATCHFORGE_API_DATABASE_URL="postgresql://api@127.0.0.1:5432/football")
    assert env["MATCHFORGE_COMPOSE_PROJECT"] == "mf-dev"
    assert env["DATABASE_URL"].endswith("@127.0.0.1:15432/mf_dev_run_make_up_first?sslmode=disable")
    assert env["REDIS_ADDR"] == "127.0.0.1:16380"
    assert not [name for name, value in env.items() if ":5432" in value or ":6379" in value]
    # Provisioned settings belong to one worktree, and win over .env.
    settings_file(first).write_text("DATABASE_URL='postgresql://a@127.0.0.1:15432/mf_dev_a'\n")
    assert resolve(first)["DATABASE_URL"].endswith("/mf_dev_a")
    assert "mf_dev_a" not in resolve(second)["DATABASE_URL"]
    # A child process that inherits the exported project resolves the same way.
    assert resolve(first, MATCHFORGE_COMPOSE_PROJECT="mf-dev")["DATABASE_URL"].endswith("/mf_dev_a")


def test_verification_checkouts_keep_dedicated_projects_and_ports(checkouts, mirror) -> None:
    a, b = (resolve(tree) for tree in mirror)
    assert len({"5432", a["POSTGRES_PORT"], b["POSTGRES_PORT"]}) == 3
    for tree, env in zip(mirror, (a, b), strict=True):
        name = env["MATCHFORGE_COMPOSE_PROJECT"]
        assert re.fullmatch(r"mf-wt-task-[ab]-[0-9a-f]{12}", name)
        assert resolve(tree)["MATCHFORGE_COMPOSE_PROJECT"] == name, "not deterministic"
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
    # It may not keep the operating database.
    (first / ".env").write_text(ENV + "MATCHFORGE_DEV_ISOLATED=true\n")
    with pytest.raises(RuntimeError, match="names the operating PostgreSQL port 5432"):
        resolve(first)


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


def test_dedicated_stacks_get_their_project_and_the_slow_idle_healthcheck(
    checkouts, mirror, tmp_path: Path
) -> None:
    """The operating stack keeps compose.yaml alone, so its containers are never recreated."""
    primary, tree = checkouts[0], mirror[0]
    env = fake_docker(tmp_path)
    log = Path(env["DOCKER_LOG"])
    assert run_compose(tree, env, "up", "-d").returncode == 0
    argv = log.read_text().splitlines()
    assert argv[argv.index("--project-name") + 1] == resolve(tree)["MATCHFORGE_COMPOSE_PROJECT"]
    assert argv[argv.index("--project-directory") + 1] == str(tree.resolve())
    files = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--file"]
    assert files == [str(tree.resolve() / f) for f in ("compose.yaml", "compose.worktree.yaml")]
    assert argv[-2:] == ["up", "-d"]
    assert run_compose(primary, env, "up", "-d").returncode == 0
    assert "compose.worktree.yaml" not in log.read_text()


@pytest.mark.parametrize(
    "args",
    [("down", "--volumes"), ("down", "-v"), ("--ansi", "never", "down", "-v"), ("rm", "-v")],
)
def test_the_wrapper_never_removes_operating_volumes(
    checkouts, mirror, tmp_path: Path, args
) -> None:
    env = fake_docker(tmp_path)
    refused = run_compose(checkouts[0], env, *args)
    assert refused.returncode == 1
    assert "refusing to remove volumes of the operating project" in refused.stderr
    assert not Path(env["DOCKER_LOG"]).exists()
    # A dedicated stack's own volumes are disposable.
    assert run_compose(mirror[0], env, *args).returncode == 0


def test_one_worktree_never_stops_or_recreates_the_shared_servers(
    checkouts, tmp_path: Path
) -> None:
    primary, first, _ = checkouts
    env = fake_docker(tmp_path)
    log = Path(env["DOCKER_LOG"])
    assert run_compose(first, env, "down").returncode == 0
    for args in (("stop",), ("rm", "-f"), ("restart", "postgres"), ("kill",), ("create",)):
        refused = run_compose(first, env, *args)
        assert refused.returncode == 1 and "every worktree" in refused.stderr
    # Without a database of its own, clean has nothing to drop either.
    assert run_compose(first, env, "down", "--volumes").returncode == 0
    assert not log.exists()
    assert run_compose(first, env, "exec", "-T", "postgres", "true").returncode == 0
    argv = log.read_text().splitlines()
    assert argv[argv.index("--project-name") + 1] == "mf-dev"
    state = primary.resolve() / ".local/dev-services"
    assert argv[argv.index("--file") + 1] == str(state / "compose.yaml")


def test_a_restored_application_reaches_the_shared_servers_its_caller_names(tmp_path: Path) -> None:
    restored, state = tmp_path / "restored", tmp_path / "state"
    shutil.copytree(ROOT / "scripts", restored / "scripts", ignore=shutil.ignore_patterns("*.py"))
    env = fake_docker(tmp_path) | {
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "MATCHFORGE_COMPOSE_PROJECT": "mf-dev",
    }
    refused = run_compose(restored, env, "exec", "-T", "postgres", "true")
    assert refused.returncode != 0 and "state folder" in refused.stderr
    env["MATCHFORGE_DEV_SERVICES_STATE"] = str(state)
    assert run_compose(restored, env, "exec", "-T", "postgres", "true").returncode == 0
    argv = Path(env["DOCKER_LOG"]).read_text().splitlines()
    assert argv[argv.index("--file") + 1] == str(state / "compose.yaml")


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
def test_compose_resolves_distinct_projects_and_refuses_plain_use(checkouts, mirror) -> None:
    """`docker compose config` reads the file only; it touches no container."""
    primary, first, _ = checkouts
    names = []
    for checkout in (primary, first, mirror[0]):
        result = subprocess.run(
            ["./scripts/compose.sh", "config", "--format", "json"],
            cwd=checkout,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        names.append(re.search(r'"name":\s*"([^"]+)"', result.stdout).group(1))
    assert names[:2] == [OPERATING, "mf-dev"] and names[2].startswith("mf-wt-")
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
            "scripts/dev-compose.sh",
        }:
            continue
        text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            plain = re.search(r'(^|[\s;(&|])docker compose (?!version)|"docker",\s*"compose"', line)
            if plain and "PROTOTYPE_COMPOSE" not in line:
                offenders.append(f"{name}:{number}")
    assert offenders == []
