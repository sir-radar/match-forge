"""Shared development servers (scripts/dev_services.py) on a disposable pair of them."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from scripts.dev_services import (
    ADMIN,
    ID_FILE,
    MIGRATIONS,
    DevServices,
    DevServicesError,
    Record,
    process_started,
)
from scripts.worktree_cleanup import COMPLETED, Cleaner, Pull, iso

ROOT = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def git(cwd: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True)


@dataclass
class World:
    services: DevServices
    primary: Path

    def worktree(self, name: str, migration: str = "") -> Path:
        path = self.primary / ".local/worktrees" / name
        git(self.primary, "worktree", "add", "-q", "-b", f"feat/{name}", str(path))
        if migration:
            text = f"-- +goose Up\nCREATE TABLE football.{migration} (id int);\n"
            (path / MIGRATIONS / f"0002_{migration}.sql").write_text(text)
        return path

    def query(self, record: Record, statement: str, database: str = "") -> str:
        """As the worktree's own role, over TCP with its password."""
        url = f"postgresql://{record.database}:{record.password}@127.0.0.1/"
        return self.services.compose(
            "exec", "-T", "postgres", "psql", url + (database or record.database), "-XqAt",
            "-v", "ON_ERROR_STOP=1", "-c", statement,
        )  # fmt: skip

    def redis(self, record: Record, *command: str) -> str:
        return self.services.redis(
            "--no-auth-warning", "--user", record.redis_user, "--pass", record.redis_password,
            *command,
        )  # fmt: skip

    def databases(self) -> set[str]:
        return set(self.services.sql("SELECT datname FROM pg_database").splitlines())


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI unavailable")
    primary = tmp_path_factory.mktemp("dev-services") / "match-forge"
    (primary / MIGRATIONS).mkdir(parents=True)
    (primary / MIGRATIONS / "0001_base.sql").write_text(
        "-- +goose Up\nCREATE EXTENSION btree_gist;\nCREATE SCHEMA football;\n"
        "CREATE TABLE football.base (id int);\n"
    )
    (primary / ".gitignore").write_text(".local/\n")
    git(primary, "init", "-q", "-b", "main")
    git(primary, "add", ".")
    git(primary, "commit", "-q", "-m", "base")
    git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")
    services = DevServices(
        primary / ".local/dev-services",
        f"mf-dev-test-{secrets.token_hex(6)}",
        free_port(),
        free_port(),
    )
    try:
        yield World(services, primary)
    finally:
        if (services.state / "compose.yaml").exists():
            services.compose("down", "--volumes", "--timeout", "2")


def test_worktrees_with_different_migrations_cannot_reach_each_other(world: World) -> None:
    plain = world.services.provision(world.worktree("plain"))
    ahead = world.services.provision(world.worktree("ahead", migration="only_ahead"))
    assert any(name.startswith("mf_template_") for name in world.databases())
    tables = "SELECT string_agg(relname, ',' ORDER BY relname) FROM pg_class WHERE relkind = 'r'"
    tables += " AND relnamespace = 'football'::regnamespace"
    assert world.query(plain, tables) == "base"
    assert world.query(ahead, tables) == "base,only_ahead"
    # Cloned objects belong to the worktree, so its own migrations can change them.
    world.query(plain, "ALTER TABLE football.base ADD COLUMN extra int")

    with pytest.raises(DevServicesError, match="permission denied for database"):
        world.query(plain, "SELECT 1", database=ahead.database)
    with pytest.raises(DevServicesError, match="must be owner"):
        world.query(plain, f"DROP DATABASE {ahead.database}")

    mine, other = plain.namespace, ahead.namespace
    for command, key in (
        ("SET {} 1", "cache"),
        ("SET {} 1 NX", "lock"),
        ("LPUSH {} job", "queue"),
        ("XADD {} 1-1 field value", "stream"),
        ("ZADD {} 1 job", "schedule"),
        ("PUBLISH {} message", "channel"),
    ):
        world.redis(plain, *command.format(mine + key).split())
        with pytest.raises(DevServicesError, match="NOPERM"):
            world.redis(plain, *command.format(other + key).split())
    for command in ("FLUSHALL", "FLUSHDB", "ACL LIST"):
        with pytest.raises(DevServicesError, match="NOPERM"):
            world.redis(plain, *command.split())


def test_reset_restart_and_retry_keep_every_other_worktree(world: World) -> None:
    services = world.services
    path = world.worktree("reset")
    reset, kept = services.provision(path), services.provision(world.worktree("kept"))
    for record in (reset, kept):
        world.query(record, "INSERT INTO football.base VALUES (7)")
        world.redis(record, "SET", record.namespace + "key", "7")

    services.release_worktree(path)
    assert reset.database not in world.databases()
    assert services.redis("KEYS", f"{reset.namespace}*") == ""
    with pytest.raises(DevServicesError, match="WRONGPASS"):
        world.redis(reset, "PING")
    services.release_worktree(path)  # again: nothing left to do
    services.restart()
    assert world.query(kept, "SELECT id FROM football.base") == "7"
    assert world.redis(kept, "GET", kept.namespace + "key") == "7"

    # A new database gets a new identity; repeating up changes nothing.
    again = services.provision(path)
    assert again.id != reset.id and world.query(again, "SELECT count(*) FROM football.base") == "0"
    assert services.provision(path) == again
    # An interruption before the database was complete starts that database over.
    again.state, again.oid = "PROVISIONING", 0
    services.save(again)
    assert services.provision(path).state == "ACTIVE"


def test_a_database_without_this_worktrees_ownership_is_never_dropped(world: World) -> None:
    services = world.services
    path = world.worktree("foreign")
    record = services.provision(path)
    services.sql(f"COMMENT ON DATABASE {record.database} IS 'someone else'")
    with pytest.raises(DevServicesError, match="does not carry the ownership"):
        services.release_worktree(path)
    assert record.database in world.databases()
    services.sql(f"COMMENT ON DATABASE {record.database} IS '{record.marker}'")
    record.database = "postgres"
    with pytest.raises(DevServicesError, match="not a worktree database name"):
        services.drop_database(record)
    # The primary checkout and unrelated clones own nothing here.
    with pytest.raises(DevServicesError, match="not a linked worktree"):
        services.provision(world.primary)
    # Another cluster behind the same project stops every operation.
    identity = (services.state / "cluster-id").read_text()
    (services.state / "cluster-id").write_text("1\n")
    with pytest.raises(DevServicesError, match="another PostgreSQL cluster"):
        services.release_worktree(path)
    (services.state / "cluster-id").write_text(identity)
    assert (path / ".git").is_file() and services.owner(Path(record.git_dir)) is not None
    assert (Path(record.git_dir) / ID_FILE).stat().st_mode & 0o077 == 0


def test_only_databases_of_dead_test_runs_are_swept(world: World) -> None:
    services = world.services
    services.start()
    runs = services.state / "test-runs"
    runs.mkdir(exist_ok=True)
    live = {"pid": os.getpid(), "process_started": process_started(os.getpid())}
    dead = {"pid": os.getpid(), "process_started": "Thu Jan 1 00:00:00 1970"}
    for name, owner in (("live", live), ("dead", dead)):
        marker = f"matchforge-disposable-test-database:v1:{name}"
        services.sql(f"CREATE DATABASE run_{name};\nCOMMENT ON DATABASE run_{name} IS '{marker}'")
        (runs / f"{name}.json").write_text(json.dumps({**owner, "markers": [marker]}))
    before = world.databases()
    assert services.sweep_test_runs() == ["run_dead"]
    assert before - world.databases() == {"run_dead"}
    assert [path.name for path in runs.iterdir()] == ["live.json"]
    assert services.sql(f"SELECT rolsuper FROM pg_roles WHERE rolname = '{ADMIN}'") == "t"


def test_a_merged_branch_takes_its_database_and_nothing_else(world: World) -> None:
    services = world.services
    path, other = world.worktree("merged"), world.worktree("unmerged")
    merged, kept = services.provision(path), services.provision(other)
    for record in (merged, kept):
        world.redis(record, "SET", record.namespace + "key", "7")
    services.compose(
        "exec", "-d", "postgres", "psql", "-U", ADMIN, "-d", merged.database,
        "-c", "SELECT pg_sleep(600)",
    )  # fmt: skip
    head = subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True)
    pull = Pull(7, "feat/merged", head.strip(), head.strip(), iso(time.time() + 60))
    state = world.primary / ".local/release-agent"  # a verified release serves the merge
    state.mkdir(parents=True, exist_ok=True)
    (state / "released-pulls.json").write_text(json.dumps([{"number": 7, "merge_sha": pull.merge}]))
    (state / "state.json").write_text(json.dumps({"running": {"sha": pull.merge}}))
    cleaner = Cleaner(world.primary, services, lambda _: ([pull], ""))
    sessions = f"SELECT count(*) FROM pg_stat_activity WHERE datname = '{merged.database}'"
    assert int(services.sql(sessions)) == 1
    before = {"mf_template_", kept.database}
    (cleanup,) = cleaner.reconcile()
    assert cleanup.state == COMPLETED, cleanup.detail
    assert not path.exists() and other.is_dir()
    remaining = world.databases()
    assert merged.database not in remaining
    assert all(any(name.startswith(wanted) for name in remaining) for wanted in before)
    assert services.redis("KEYS", f"{merged.namespace}*") == ""
    assert world.redis(kept, "GET", kept.namespace + "key") == "7"
    assert [c.state for c in cleaner.reconcile()] == []
