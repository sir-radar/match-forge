"""Policy rules for the integration-test database guard, without a database."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.integration import database_isolation
from tests.integration.database_isolation import (
    CLUSTER_ENV,
    PREEXISTING_ENV,
    TOKEN_ENV,
    DatabaseIdentity,
    DatabaseIsolationError,
    IsolationPolicy,
    is_restore_container,
    marker_for,
    worker_database_url,
)

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "a" * 64
POLICY = IsolationPolicy(
    TOKEN, "7679", frozenset({5, 16384, 900}), frozenset({"7679:777"}), "7679:900"
)


def identity(**changes: object) -> DatabaseIdentity:
    values: dict[str, object] = {
        "system_identifier": "7679",
        "oid": 16384,
        "name": "football",
        "comment": None,
        "has_football_schema": True,
        "self_authoritative": False,
    }
    values.update(changes)
    return DatabaseIdentity(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("database", "reason"),
    [
        (identity(self_authoritative=True), "authoritative"),
        (identity(self_authoritative=True, comment=marker_for(TOKEN)), "authoritative"),
        # Only the prepared identity is exempt; a copied marker elsewhere is not.
        (identity(oid=901, self_authoritative=True, comment=marker_for(TOKEN)), "authoritative"),
        (identity(oid=900, self_authoritative=True), "authoritative"),
        (identity(oid=777, comment=marker_for(TOKEN)), "protected database identity"),
        (identity(), "not marked disposable"),
        (identity(name="football_storage_test_1"), "not marked disposable"),
        (identity(comment=marker_for("b" * 64)), "not marked disposable"),
        (identity(system_identifier="other", oid=12), "did not verify"),
        # Created during this run by someone else on a shared server.
        (identity(oid=901, comment=marker_for("b" * 64)), "another worktree or test run"),
        (identity(oid=901, comment="matchforge-dev-worktree:v1:ab"), "another worktree"),
    ],
)
def test_rejections(database: DatabaseIdentity, reason: str) -> None:
    assert reason in (POLICY.rejection(database) or "")


@pytest.mark.parametrize(
    "database",
    [
        identity(oid=900, comment=marker_for(TOKEN)),
        identity(oid=900, comment=marker_for(TOKEN), self_authoritative=True),
        identity(oid=123456, name="football_correction_x"),
        identity(oid=5, name="postgres", has_football_schema=False),
        identity(system_identifier="other", oid=900, comment=marker_for(TOKEN)),
    ],
)
def test_allowed(database: DatabaseIdentity) -> None:
    assert POLICY.rejection(database) is None


def test_only_a_restore_drill_container_may_be_another_cluster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = identity(system_identifier="other", oid=12)
    assert POLICY.rejection(other, lambda: True) is None
    for refused in (identity(), identity(oid=777), identity(self_authoritative=True)):
        assert POLICY.rejection(refused, lambda: True)

    listed = ""
    monkeypatch.setattr(
        database_isolation.subprocess,
        "run",
        lambda *args, **_: subprocess.CompletedProcess(args, 0, listed, ""),
    )
    drill = "matchforge-backup-restore-" + "a" * 32
    for listed, allowed in (
        (f"{drill}\t127.0.0.1:55001->5432/tcp\n", True),
        (f"{drill}\t0.0.0.0:55001->5432/tcp\n", False),
        ("football-forecasting-postgres-1\t127.0.0.1:55001->5432/tcp\n", False),
        (f"{drill}-x\t127.0.0.1:55001->5432/tcp\n", False),
        ("", False),
    ):
        assert is_restore_container("127.0.0.1", 55001) is allowed, listed
    listed = f"{drill}\t127.0.0.1:55001->5432/tcp\n"
    assert not is_restore_container("db.example.test", 55001)


def test_environment_round_trip_and_fail_closed() -> None:
    assert IsolationPolicy.from_environment(POLICY.environment()) == POLICY
    for missing in (TOKEN_ENV, CLUSTER_ENV, PREEXISTING_ENV):
        environment = dict(POLICY.environment())
        del environment[missing]
        with pytest.raises(DatabaseIsolationError, match="harness"):
            IsolationPolicy.from_environment(environment)
    with pytest.raises(DatabaseIsolationError, match="too short"):
        IsolationPolicy.from_environment({**POLICY.environment(), TOKEN_ENV: "short"})


def test_marker_does_not_reveal_token() -> None:
    assert TOKEN not in marker_for(TOKEN)


def test_every_integration_test_runs_under_the_harness() -> None:
    """An integration test missing from the harness silently never runs in CI."""
    manifest = ROOT / "scripts" / "storage-integration-tests.txt"
    listed = {}
    for line in manifest.read_text().splitlines():
        shard, path = line.split()
        assert shard in {"critical", "feature", "identity", "recovery", "live", "storage"}, line
        assert path not in listed, path
        listed[path] = shard

    present = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests" / "integration").glob("test_*.py")
    }
    assert listed.keys() == present
    assert set(listed.values()) == {
        "critical",
        "feature",
        "identity",
        "recovery",
        "live",
        "storage",
    }
    assert all(
        shard in {"critical", "storage"}
        for path, shard in listed.items()
        if Path(path).name.startswith("test_migration_")
    )


def test_multiple_prepared_worker_databases_are_accepted() -> None:
    multi = IsolationPolicy(
        TOKEN, "7679", frozenset({5, 16384, 900}), frozenset({"7679:777"}), "7679:900,7679:901"
    )
    assert (
        multi.rejection(identity(oid=901, self_authoritative=True, comment=marker_for(TOKEN)))
        is None
    )
    assert "authoritative" in (
        multi.rejection(identity(oid=902, self_authoritative=True, comment=marker_for(TOKEN))) or ""
    )


def test_worker_database_url_preserves_uri_and_handles_conninfo() -> None:
    uri = "postgresql://football:secret@127.0.0.1:25588/football_storage_test_1?sslmode=disable"
    assert (
        worker_database_url(uri, "gw1")
        == "postgresql://football:secret@127.0.0.1:25588/football_storage_test_1_gw1?sslmode=disable"
    )
    conninfo = "user=football password=secret dbname=football_storage_test_1 host=127.0.0.1"
    rewritten = worker_database_url(conninfo, "gw2")
    assert "dbname=football_storage_test_1_gw2" in rewritten
