"""Capacity, location, retention and copy rules for release backup repositories."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.release_agent import Block, Config, ResticBackups
from scripts.release_backup_store import (
    GIB,
    StorePolicy,
    capacity_problem,
    location_problem,
    retention_plan,
)

ROOT = Path(__file__).resolve().parents[1]
RESTIC = ROOT / ".tools/bin/restic"
POLICY = StorePolicy(
    max_repository_bytes=10 * GIB, min_free_bytes=5 * GIB, keep_last=2, keep_daily=3, keep_weekly=2
)


def snapshot(sid: str, at: datetime) -> dict[str, Any]:
    return {"id": sid, "time": at.isoformat().replace("+00:00", ".123456789+00:00")}


def test_retention_never_forgets_without_a_verified_point() -> None:
    now = datetime(2026, 11, 17, tzinfo=UTC)
    snapshots = [snapshot(f"s{i}", now - timedelta(days=i)) for i in range(30)]
    keep, forget = retention_plan(snapshots, POLICY, protected=set())
    assert forget == [] and keep == {s["id"] for s in snapshots}
    _, forget = retention_plan(snapshots, POLICY, protected={"unknown"})
    assert forget == []


def test_retention_keeps_policy_points_and_every_protected_point() -> None:
    now = datetime(2026, 11, 17, 12, tzinfo=UTC)
    snapshots = [snapshot(f"s{i}", now - timedelta(days=i)) for i in range(30)]
    keep, forget = retention_plan(snapshots, POLICY, protected={"s29"})
    # Two most recent, three daily (overlapping), two weekly, plus the protected oldest.
    assert {"s0", "s1", "s2", "s29"} <= keep
    assert "s29" not in forget and len(keep) + len(forget) == 30
    assert all(f not in keep for f in forget)


def test_capacity_respects_allocation_and_free_space_floor() -> None:
    assert capacity_problem(POLICY, 2 * GIB, 50 * GIB, GIB) is None
    assert "allocation" in (capacity_problem(POLICY, 9 * GIB, 50 * GIB, 2 * GIB) or "")
    assert "free-space floor" in (capacity_problem(POLICY, GIB, 6 * GIB, 2 * GIB) or "")


def test_policy_rejects_unsafe_limits() -> None:
    with pytest.raises(ValueError):
        StorePolicy.from_spec({"max_repository_bytes": 1, "min_free_bytes": GIB})
    with pytest.raises(ValueError):
        StorePolicy.from_spec(
            {"max_repository_bytes": GIB, "min_free_bytes": GIB, "retention": {"keep_last": 0}}
        )


def test_location_must_be_owner_only_and_outside_operating_paths(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    (workspace / "nested").mkdir(parents=True)
    inside = workspace / "nested"
    inside.chmod(0o700)
    assert "overlaps" in (location_problem(inside, [workspace]) or "")
    assert "overlaps" in (location_problem(tmp_path, [workspace]) or "")
    store = tmp_path / "store"
    store.mkdir(mode=0o755)
    store.chmod(0o755)
    assert "owner-only" in (location_problem(store, [workspace]) or "")
    store.chmod(0o700)
    assert location_problem(store, [workspace]) is None


# -- real Restic repositories --------------------------------------------------


class NoDatabase:
    def observe(self) -> dict[str, Any]:
        return {"database_bytes": 1024**2, "governed_point": None}


def restic(repository: Path, password: Path, *args: str, stdin: bytes | None = None) -> str:
    return subprocess.run(
        [str(RESTIC), "--repo", str(repository), "--no-cache", *args],
        env={"RESTIC_PASSWORD_FILE": str(password), "PATH": os.environ["PATH"]},
        input=stdin,
        capture_output=True,
        check=True,
    ).stdout.decode()


def repository(tmp_path: Path, name: str) -> tuple[Path, Path, str]:
    path, password = tmp_path / name, tmp_path / f"{name}.password"
    path.mkdir(mode=0o700)
    password.write_text(secrets.token_hex(16))
    password.chmod(0o600)
    restic(path, password, "init")
    identity = json.loads(restic(path, password, "cat", "config"))["id"]
    return path, password, identity


@pytest.mark.skipif(not RESTIC.exists(), reason="pinned Restic is not installed")
def test_local_repository_capacity_retention_and_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    (workspace / ".tools/bin").mkdir(parents=True)
    (workspace / ".tools/bin/restic").symlink_to(RESTIC)
    primary, primary_password, primary_id = repository(tmp_path, "primary")
    second, second_password, second_id = repository(tmp_path, "second")
    local = {
        "name": "internal-ssd",
        "kind": "LOCAL_REPOSITORY",
        "repository": str(primary),
        "repository_id": primary_id,
        "password_file": str(primary_password),
        "max_repository_bytes": 4 * GIB,
        "min_free_bytes": GIB,
        "retention": {"keep_last": 1, "keep_daily": 1, "keep_weekly": 1},
    }
    copy = local | {
        "name": "ntc",
        "repository": str(second),
        "repository_id": second_id,
        "password_file": str(second_password),
        "copy": True,
    }
    config = Config(
        repository="o/r",
        remote_url="unused",
        workspace=workspace,
        releases_root=tmp_path / "releases",
        runtime_env=tmp_path / "runtime.env",
        services={},
        backup_destinations=(local, copy),
    )
    backups = ResticBackups(config, {}, NoDatabase())  # type: ignore[arg-type]
    target, _ = backups.available()
    assert target.name == "internal-ssd" and target.policy is not None

    # Three points; the oldest is the only verified one and must survive retention.
    ids = []
    payload = secrets.token_bytes(4096)
    for index in range(3):
        report = restic(
            primary,
            primary_password,
            "backup",
            "--json",
            "--stdin",
            "--stdin-filename",
            f"p{index}.dump",
            "--tag",
            ResticBackups.TAG,
            stdin=payload,
        )
        ids.append(
            [json.loads(x) for x in report.splitlines() if '"summary"' in x][-1]["snapshot_id"]
        )
    backups.save_catalog(
        {
            "points": [
                {
                    "snapshot_id": ids[0],
                    "repository_id": primary_id,
                    "verified_at": "2026-11-17T00:00:00Z",
                    "captured_at": "2026-11-17T00:00:00Z",
                    "kind": "RELEASE",
                    "filename": "p0.dump",
                    "sha256": "0" * 64,
                    "copies": {},
                },
            ],
            "checks": {},
        }
    )
    result = backups.apply_retention(target, set())
    remaining = {
        s["id"] for s in json.loads(restic(primary, primary_password, "snapshots", "--json"))
    }
    assert result["status"] == "PRUNED" and remaining == {ids[0], ids[2]}

    # This test uses raw bytes so a small lister stub supplies the ledger entry.
    # The real rehearsal test covers pg_restore against a copied PostgreSQL archive.
    monkeypatch.setattr(
        backups,
        "compose",
        lambda *_: ["sh", "-c", "printf '1; 0 0 TABLE DATA public goose_db_version\n'"],
    )
    backups.clock = lambda: datetime(2026, 11, 17, 1, tzinfo=UTC)
    events: list[tuple[str, str]] = []

    def maintain(idle: bool) -> dict[str, str]:
        report = backups.maintain(
            idle, lambda status: events.append(("ntc", status["copies"]["ntc"]))
        )
        return report["copies"]  # type: ignore[no-any-return]

    detached = tmp_path / "detached"
    shutil.move(second, detached)
    assert maintain(True) == {"ntc": "PENDING"} and not events
    shutil.move(detached, second)
    assert maintain(False) == {"ntc": "PENDING"} and not events
    assert json.loads(restic(second, second_password, "snapshots", "--json")) == []

    assert maintain(True) == {"ntc": "FAILED"}
    assert events == [("ntc", "RUNNING"), ("ntc", "FAILED")]
    catalog = backups.catalog()
    assert catalog["points"][0]["copies"] == {}
    catalog["points"][0]["sha256"] = hashlib.sha256(payload).hexdigest()
    backups.save_catalog(catalog)

    assert maintain(True) == {"ntc": "COMPLETED"}
    assert events[-2:] == [("ntc", "RUNNING"), ("ntc", "COMPLETED")]
    snapshots = json.loads(restic(second, second_password, "snapshots", "--json"))
    assert len(snapshots) == 1 and snapshots[0]["original"] == ids[0]
    assert backups.catalog()["points"][0]["copies"] == {"ntc": "COPIED"}
    events.clear()
    assert maintain(True) == {"ntc": "COMPLETED"} and not events

    # A point that would cross the free-space floor is blocked, not written.
    monkeypatch.setattr(
        "scripts.release_agent.shutil.disk_usage",
        lambda _: shutil._ntuple_diskusage(100 * GIB, 99 * GIB, GIB),  # type: ignore[attr-defined]
    )
    with pytest.raises(Block, match="free-space floor"):
        backups.ensure_capacity(target, 512 * 1024**2)

    # A group-readable repository directory is refused.
    primary.chmod(0o750)
    with pytest.raises(Block, match="owner-only"):
        backups.resolve(local)


def test_verification_hashes_the_whole_stream_after_the_lister_stops(tmp_path: Path) -> None:
    from scripts.release_agent import stream_digest

    payload = secrets.token_bytes(8 << 20)
    source = tmp_path / "dump"
    source.write_bytes(payload)
    lister = subprocess.Popen(
        ["head", "-c", "16"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL
    )
    assert lister.stdin is not None
    with source.open("rb") as handle:
        digest, size = stream_digest(handle, lister.stdin, sink_may_stop=True)
    assert lister.wait(timeout=10) == 0
    assert (digest, size) == (hashlib.sha256(payload).hexdigest(), len(payload))


def test_reused_point_keeps_its_rehearsal_only_for_identical_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A superseding release reuses a kept point; changed migrations rehearse again."""

    class Observed:
        def observe(self) -> dict[str, Any]:
            return {"database_bytes": 1}

    config = Config(
        repository="o/r",
        remote_url="unused",
        workspace=tmp_path,
        releases_root=tmp_path / "releases",
        runtime_env=tmp_path / "runtime.env",
        services={},
        restore_reserve_bytes=0,
    )
    backups = ResticBackups(config, {}, Observed())  # type: ignore[arg-type]
    target = type("Target", (), {"repository_id": "repo"})()
    monkeypatch.setattr(backups, "available", lambda: (target, []))
    rehearsed: list[list[str]] = []

    def rehearse(*args: Any) -> dict[str, Any]:
        rehearsed.append([p.name for p in args[4]])
        return {"status": "PASS", "again": True}

    monkeypatch.setattr(backups, "verify_and_rehearse", rehearse)
    migration = tmp_path / "202612060001_x.sql"
    migration.write_text("SELECT 1;\n")
    from scripts.release_agent import migration_digests

    source = {
        "snapshot_id": "s1",
        "repository_id": "repo",
        "restore_rehearsal": {"status": "PASS"},
        "rehearsed_migrations": migration_digests([migration]),
        "timings": {"dump_and_upload_seconds": 900},
    }
    same = backups.reuse(source, "VERIFIED_RESTORE", [migration], lambda _: None)
    assert same is not None and same["restore_rehearsal"] == {"status": "PASS"}
    assert same["timings"] == {} and rehearsed == []
    migration.write_text("SELECT 2;\n")
    changed = backups.reuse(source, "VERIFIED_RESTORE", [migration], lambda _: None)
    assert changed is not None and changed["restore_rehearsal"]["again"]
    assert rehearsed == [[migration.name]]
    backups.save_catalog({"points": [{"snapshot_id": "s1", "forgotten_at": "x"}], "checks": {}})
    assert backups.reuse(source, "VERIFIED_CHECKSUM", [], lambda _: None) is None
    assert (
        backups.reuse(source | {"repository_id": "other"}, "VERIFIED_CHECKSUM", [], print) is None
    )
