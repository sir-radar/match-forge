from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

import pytest

from scripts.migration_reorder import reconcile, renumbering

NOW = dt.datetime(2026, 12, 6, 12, 0, 0, tzinfo=dt.UTC)
SQL = "infrastructure/migrations/{}_{}.sql"


def run(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    run(tmp_path, "init", "-q", "-b", "main")
    run(tmp_path, "config", "user.email", "ci@example.invalid")
    run(tmp_path, "config", "user.name", "CI")
    write(tmp_path, SQL.format(20261201000000, "base"), "-- base\n")
    write(tmp_path, "scripts/storage-integration-tests.txt", "critical tests/a.py\n")
    run(tmp_path, "add", "-A")
    run(tmp_path, "commit", "-qm", "base")
    run(tmp_path, "checkout", "-qb", "feature")
    write(tmp_path, SQL.format(20261203000000, "first"), "-- first\n")
    write(tmp_path, SQL.format(20261203000001, "second"), "-- second\n")
    write(tmp_path, "tests/integration/test_migration_20261203000000.py", "V = 20261203000000\n")
    write(
        tmp_path,
        "scripts/storage-integration-tests.txt",
        "critical tests/a.py\nfeature tests/integration/test_migration_20261203000000.py\n",
    )
    run(tmp_path, "add", "-A")
    run(tmp_path, "commit", "-qm", "feature migrations")
    return tmp_path


def advance_main(root: Path, version: int) -> None:
    run(root, "checkout", "-q", "main")
    write(root, SQL.format(version, "other"), "-- merged first\n")
    run(root, "add", "-A")
    run(root, "commit", "-qm", "other PR")
    run(root, "checkout", "-q", "feature")


def test_branch_already_after_main_is_left_alone(repo: Path) -> None:
    head = run(repo, "rev-parse", "HEAD")
    assert reconcile(repo, "main", NOW) == []
    assert run(repo, "rev-parse", "HEAD") == head


def test_main_overtaking_the_branch_merges_and_renumbers_in_order(repo: Path) -> None:
    advance_main(repo, 20261205000000)
    moved = reconcile(repo, "main", NOW)
    assert moved == ["20261203000000 -> 20261206120000", "20261203000001 -> 20261206120001"]
    names = sorted(p.name for p in (repo / "infrastructure/migrations").iterdir())
    assert names == [
        "20261201000000_base.sql",
        "20261205000000_other.sql",
        "20261206120000_first.sql",
        "20261206120001_second.sql",
    ]
    test = repo / "tests/integration/test_migration_20261206120000.py"
    assert test.read_text() == "V = 20261206120000\n"
    manifest = (repo / "scripts/storage-integration-tests.txt").read_text()
    assert "test_migration_20261206120000.py" in manifest and "20261203000000" not in manifest
    assert run(repo, "status", "--porcelain") == ""
    run(repo, "merge-base", "--is-ancestor", "main", "HEAD")


def test_main_newer_than_now_continues_after_its_head() -> None:
    target = {"a": 20261206130000}
    added = {"b": 20261206110000}
    assert renumbering(target, added, NOW) == {20261206110000: 20261206130001}


def test_conflicting_merge_stops_without_changes(repo: Path) -> None:
    run(repo, "checkout", "-q", "main")
    write(repo, "scripts/storage-integration-tests.txt", "critical tests/b.py\n")
    run(repo, "commit", "-qam", "conflict")
    run(repo, "checkout", "-q", "feature")
    head = run(repo, "rev-parse", "HEAD")
    with pytest.raises(SystemExit, match="conflicts"):
        reconcile(repo, "main", NOW)
    assert run(repo, "rev-parse", "HEAD") == head
    assert run(repo, "status", "--porcelain") == ""


def test_uncommitted_changes_are_refused(repo: Path) -> None:
    write(repo, SQL.format(20261203000000, "first"), "-- edited\n")
    with pytest.raises(SystemExit, match="Commit"):
        reconcile(repo, "main", NOW)
