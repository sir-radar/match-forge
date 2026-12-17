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


@pytest.fixture(autouse=True)
def _operating_dump_cluster(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests replace pg_dump; the source cluster check has its own tests."""
    monkeypatch.setattr(ResticBackups, "require_dump_cluster", lambda self, database: None)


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

    def object_problems(self) -> list[str]:
        return []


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

    reports: list[dict[str, Any]] = []

    def maintain(idle: bool) -> dict[str, str]:
        report = backups.maintain(
            idle, lambda status: events.append(("ntc", status["copies"]["ntc"]))
        )
        reports.append(report)
        return report["copies"]  # type: ignore[no-any-return]

    detached = tmp_path / "detached"
    shutil.move(second, detached)
    assert maintain(True) == {"ntc": "PENDING"} and not events
    waiting = reports[-1]["copy_status"]["ntc"]
    assert waiting["state"] == "WAITING_FOR_DESTINATION" and waiting["pending_points"] == 1
    assert "unavailable" in waiting["detail"] and not waiting["newest_point_copied"]
    shutil.move(detached, second)
    # Busy and not yet overdue: no copy, and the status says when it will happen.
    assert maintain(False) == {"ntc": "PENDING"} and not events
    assert reports[-1]["copy_status"]["ntc"]["state"] == "WAITING_FOR_IDLE"
    assert json.loads(restic(second, second_password, "snapshots", "--json")) == []

    assert maintain(True) == {"ntc": "FAILED"}
    assert events == [("ntc", "RUNNING"), ("ntc", "FAILED")]
    failed = reports[-1]["copy_status"]["ntc"]
    assert failed["state"] == "RETRY_SCHEDULED" and failed["failures"] == 1
    assert "checksum" in failed["error"] and failed["next_attempt_at"] == "2026-11-17T01:15:00Z"
    catalog = backups.catalog()
    assert catalog["points"][0]["copies"] == {}
    catalog["points"][0]["sha256"] = hashlib.sha256(payload).hexdigest()
    backups.save_catalog(catalog)

    # The backoff holds even on an idle cycle, then the retry succeeds.
    events.clear()
    assert maintain(True) == {"ntc": "PENDING"} and not events
    backups.clock = lambda: datetime(2026, 11, 17, 1, 16, tzinfo=UTC)
    assert maintain(True) == {"ntc": "COMPLETED"}
    done = reports[-1]["copy_status"]["ntc"]
    assert done["state"] == "COMPLETED" and done["newest_point_copied"] and "error" not in done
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


def _backups(tmp_path: Path, **overrides: Any) -> ResticBackups:
    config = Config(
        repository="o/r",
        remote_url="unused",
        workspace=tmp_path,
        releases_root=tmp_path / "releases",
        runtime_env=tmp_path / "runtime.env",
        services={},
        **overrides,
    )
    return ResticBackups(config, {}, NoDatabase())  # type: ignore[arg-type]


def test_busy_cycles_copy_the_newest_point_once_the_oldest_is_overdue(tmp_path: Path) -> None:
    backups = _backups(tmp_path, copy_overdue_hours=6)
    now = datetime(2026, 12, 14, 12, tzinfo=UTC)
    points = [{"snapshot_id": f"s{i}", "captured_at": f"2026-12-14T0{i}:00:00Z"} for i in range(3)]
    record: dict[str, Any] = {}
    # Idle cycles take every point, newest first, whatever order the catalogue holds.
    assert backups.copy_batch(points, record, idle=True, now=now) == points[::-1]
    assert backups.copy_batch(points[::-1], record, idle=True, now=now) == points[::-1]
    # Oldest is 12 h old: a busy cycle takes only the newest point.
    assert backups.copy_batch(points, record, idle=False, now=now) == points[-1:]
    # At most hourly on busy cycles.
    record["last_busy_attempt_at"] = "2026-12-14T11:30:00Z"
    assert backups.copy_batch(points, record, idle=False, now=now) == []
    record["last_busy_attempt_at"] = "2026-12-14T10:59:00Z"
    assert backups.copy_batch(points, record, idle=False, now=now) == points[-1:]
    # Not overdue yet: busy cycles wait for an idle one.
    fresh = [{"snapshot_id": "n", "captured_at": "2026-12-14T09:00:00Z"}]
    assert backups.copy_batch(fresh, {}, idle=False, now=now) == []
    # A scheduled retry holds every cycle until it is due.
    assert backups.copy_batch(points, {"next_attempt_at": "2026-12-14T12:05:00Z"}, True, now) == []


def test_restic_failures_name_their_cause_not_the_stack_trace() -> None:
    from scripts.release_backup_store import copy_retry_delay, restic_error_line

    stderr = (
        "repository abc opened\n"
        "Fatal: unable to save snapshot: write /Volumes/NTC/x: no space left on device\n"
        "github.com/restic/restic/internal/backend/limiter/limiter_backend.go:45\n"
    )
    assert "no space left" in restic_error_line(stderr)
    assert "no space left" in restic_error_line(
        "Fatal: unable to save snapshot: no space left on device\ngithub.com/x:1\n"
    )
    assert restic_error_line("github.com/a\n\truntime/asm.s\n").startswith("github.com/a")
    assert [copy_retry_delay(n) for n in (1, 2, 3, 9)] == [15, 60, 240, 240]


@pytest.mark.skipif(not shutil.which("diskutil"), reason="macOS volume identity")
def test_locations_name_the_volume_and_never_guess_for_an_unmounted_drive(
    tmp_path: Path,
) -> None:
    backups = _backups(
        tmp_path, backup_destinations=({"name": "ntc", "kind": "ENROLLED_DRIVE", "copy": True},)
    )
    backups.environment = {
        "MATCHFORGE_BACKUP_MOUNT": str(tmp_path / "Volumes/NTC"),
        "MATCHFORGE_BACKUP_VOLUME_UUID": "988F99A7-0000",
    }
    (tmp_path / "Volumes/NTC").mkdir(parents=True)  # a plain directory, not a mount
    spec = backups.config.backup_destinations[0]
    missing = backups.location(spec, None)
    assert missing["mounted"] is False and missing["storage"] == "UNKNOWN"
    assert missing["identity_verified"] is False
    local = backups.location(
        {"name": "internal-ssd", "kind": "LOCAL_REPOSITORY", "repository": str(tmp_path)}, None
    )
    assert local["mounted"] is True and local["storage"] in {"INTERNAL", "EXTERNAL"}
    assert local["volume_uuid"] and local["free_bytes"] > 0


@pytest.mark.skipif(not RESTIC.exists(), reason="pinned Restic is not installed")
def test_copies_go_newest_first_and_only_verified_copies_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ordering, a verification failure, its backoff, an interrupted batch and resume."""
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
        "retention": {"keep_last": 9, "keep_daily": 9, "keep_weekly": 9},
    }
    copy = local | {
        "name": "ntc",
        "repository": str(second),
        "repository_id": second_id,
        "password_file": str(second_password),
        "copy": True,
    }

    def agent() -> ResticBackups:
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
        monkeypatch.setattr(
            backups,
            "compose",
            lambda *_: ["sh", "-c", "printf '1; 0 0 TABLE DATA public goose_db_version\\n'"],
        )
        backups.clock = lambda: now[0]
        return backups

    now = [datetime(2026, 12, 14, 12, tzinfo=UTC)]
    payloads, points = [], []
    for index in range(3):
        payload = secrets.token_bytes(4096)
        report = restic(
            primary, primary_password, "backup", "--json", "--stdin",
            "--stdin-filename", f"p{index}.dump", "--tag", ResticBackups.TAG, stdin=payload,
        )  # fmt: skip
        sid = [json.loads(x) for x in report.splitlines() if '"summary"' in x][-1]["snapshot_id"]
        payloads.append(payload)
        points.append(
            {
                "snapshot_id": sid,
                "repository_id": primary_id,
                "captured_at": f"2026-12-14T0{index}:00:00Z",
                "verified_at": f"2026-12-14T0{index}:30:00Z",
                "kind": "RELEASE",
                "filename": f"p{index}.dump",
                "sha256": hashlib.sha256(payload).hexdigest(),
                "copies": {},
            }
        )
    # The middle point's recorded checksum is wrong: its copy can never verify.
    points[1]["sha256"] = "0" * 64
    backups = agent()
    backups.save_catalog({"points": points, "checks": {}})
    order: list[str] = []
    original = backups.verify

    def watched(target: Any, snapshot: str, filename: str, *rest: Any) -> int:
        order.append(filename)
        return original(target, snapshot, filename, *rest)

    monkeypatch.setattr(backups, "verify", watched)

    def copies() -> dict[str, str | None]:
        return {
            p["filename"]: (p.get("copies") or {}).get("ntc") for p in backups.catalog()["points"]
        }

    report = backups.maintain(True, lambda _: None)
    # Newest first; the failure stops the batch; the newest stays protected.
    assert order == ["p2.dump", "p1.dump"]
    assert copies() == {"p0.dump": None, "p1.dump": None, "p2.dump": "COPIED"}
    status = report["copy_status"]["ntc"]
    assert status["state"] == "RETRY_SCHEDULED" and status["newest_point_copied"] is True
    assert status["pending_points"] == 2 and "checksum" in status["error"]
    # The unverified middle copy may exist in the repository but is never counted.
    stored = json.loads(restic(second, second_password, "snapshots", "--json"))
    assert any(s.get("original") == points[1]["snapshot_id"] for s in stored)

    # Backoff: nothing is attempted before the retry time.
    order.clear()
    backups.maintain(True, lambda _: None)
    assert order == []

    # Interrupted batch: the process dies while verifying p0, after p1 verified.
    catalog = backups.catalog()
    catalog["points"][1]["sha256"] = hashlib.sha256(payloads[1]).hexdigest()
    backups.save_catalog(catalog)
    now[0] = datetime(2026, 12, 14, 12, 16, tzinfo=UTC)

    def dies_on_p0(target: Any, snapshot: str, filename: str, *rest: Any) -> int:
        order.append(filename)
        if filename == "p0.dump":
            raise KeyboardInterrupt
        return original(target, snapshot, filename, *rest)

    monkeypatch.setattr(backups, "verify", dies_on_p0)
    with pytest.raises(KeyboardInterrupt):
        backups.maintain(True, lambda _: None)
    assert order == ["p1.dump", "p0.dump"]
    # A fresh agent reads what was saved: p1 counted, p0 not, nothing deleted.
    backups = agent()
    assert copies() == {"p0.dump": None, "p1.dump": "COPIED", "p2.dump": "COPIED"}
    report = backups.maintain(True, lambda _: None)
    assert copies() == {"p0.dump": "COPIED", "p1.dump": "COPIED", "p2.dump": "COPIED"}
    done = report["copy_status"]["ntc"]
    assert done["state"] == "COMPLETED" and "error" not in done and "failures" not in done
    # Every source point is still in the primary repository.
    kept = {s["id"] for s in json.loads(restic(primary, primary_password, "snapshots", "--json"))}
    assert {p["snapshot_id"] for p in points} <= kept


def test_idle_backup_maintenance_yields_between_points_when_merge_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.release_agent import ResticDestination

    waiting = [False]
    primary_spec = {
        "name": "internal-ssd",
        "kind": "LOCAL_REPOSITORY",
        "repository": str(tmp_path / "primary"),
        "repository_id": "primary-id",
        "retention": {"keep_last": 7, "keep_daily": 14, "keep_weekly": 8},
    }
    copy_spec = {
        "name": "ntc",
        "kind": "ENROLLED_DRIVE",
        "independent": True,
        "copy": True,
    }
    backups = _backups(tmp_path, backup_destinations=(primary_spec, copy_spec))
    backups.deployment_waiting = lambda: waiting[0]
    backups.clock = lambda: datetime(2026, 12, 14, 12, tzinfo=UTC)

    primary = ResticDestination(
        name="internal-ssd",
        repository=str(tmp_path / "primary"),
        environment={"RESTIC_PASSWORD_FILE": str(tmp_path / "p.pw")},
        repository_id="primary-id",
        policy=POLICY,
    )
    copy_dest = ResticDestination(
        name="ntc",
        repository=str(tmp_path / "ntc"),
        environment={"RESTIC_PASSWORD_FILE": str(tmp_path / "c.pw")},
        repository_id="copy-id",
        copy=True,
    )
    points = [
        {
            "snapshot_id": "s1",
            "repository_id": "primary-id",
            "captured_at": "2026-12-14T10:00:00Z",
            "verified_at": "2026-12-14T10:05:00Z",
            "kind": "RELEASE",
            "filename": "p1.dump",
            "sha256": "a" * 64,
            "copies": {},
        },
        {
            "snapshot_id": "s2",
            "repository_id": "primary-id",
            "captured_at": "2026-12-14T11:00:00Z",
            "verified_at": "2026-12-14T11:05:00Z",
            "kind": "RELEASE",
            "filename": "p2.dump",
            "sha256": "b" * 64,
            "copies": {},
        },
    ]
    backups.save_catalog({"points": points, "checks": {}})

    copied_snaps: list[str] = []
    integrity_calls: list[bool] = []
    retention_calls: list[str] = []

    monkeypatch.setattr(backups, "reachable", lambda: ([primary, copy_dest], {}))
    monkeypatch.setattr(backups, "scheduled_point", lambda _now: None)
    monkeypatch.setattr(backups, "describe_destinations", lambda _d, _r: [])
    monkeypatch.setattr(backups, "report_object_problems", lambda _s: None)
    monkeypatch.setattr(backups, "check_integrity", lambda _d: integrity_calls.append(True))
    monkeypatch.setattr(
        backups, "apply_retention", lambda target, _k: retention_calls.append(target.name) or {}
    )

    def fake_run(_target: ResticDestination, *args: str, **_kwargs: Any) -> str:
        if args[0] == "copy":
            copied_snaps.append(args[-1])
            return ""
        if args[0] == "snapshots":
            return json.dumps([{"id": f"c-{s}", "original": s} for s in copied_snaps])
        return ""

    def fake_verify(_target: ResticDestination, _snap: str, filename: str, *_args: Any) -> int:
        # Simulate a PR merging while the first (newest) point finishes verifying.
        waiting[0] = True
        return 1

    monkeypatch.setattr(backups, "run", fake_run)
    monkeypatch.setattr(backups, "verify", fake_verify)

    report = backups.maintain(True, lambda _s: None)
    assert copied_snaps == ["s2"]
    catalog = backups.catalog()
    by_snap = {p["snapshot_id"]: p for p in catalog["points"]}
    assert by_snap["s2"]["copies"]["ntc"] == "COPIED"
    assert "ntc" not in by_snap["s1"]["copies"]
    assert report["copies"]["ntc"] == "PENDING"
    assert "failures" not in catalog.get("copy_attempts", {}).get("ntc", {})
    assert "next_attempt_at" not in catalog.get("copy_attempts", {}).get("ntc", {})
    assert integrity_calls == []
    assert retention_calls == []


def test_backup_maintenance_skips_when_already_waiting_and_preserves_busy_overdue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.release_agent import ResticDestination

    primary_spec = {
        "name": "internal-ssd",
        "kind": "LOCAL_REPOSITORY",
        "repository": str(tmp_path / "primary"),
        "repository_id": "primary-id",
        "retention": {"keep_last": 7, "keep_daily": 14, "keep_weekly": 8},
    }
    copy_spec = {
        "name": "ntc",
        "kind": "ENROLLED_DRIVE",
        "independent": True,
        "copy": True,
    }
    backups = _backups(
        tmp_path, backup_destinations=(primary_spec, copy_spec), copy_overdue_hours=6
    )
    backups.deployment_waiting = lambda: True
    backups.clock = lambda: datetime(2026, 12, 14, 12, tzinfo=UTC)

    primary = ResticDestination(
        name="internal-ssd",
        repository=str(tmp_path / "primary"),
        environment={"RESTIC_PASSWORD_FILE": str(tmp_path / "p.pw")},
        repository_id="primary-id",
        policy=POLICY,
    )
    copy_dest = ResticDestination(
        name="ntc",
        repository=str(tmp_path / "ntc"),
        environment={"RESTIC_PASSWORD_FILE": str(tmp_path / "c.pw")},
        repository_id="copy-id",
        copy=True,
    )
    points = [
        {
            "snapshot_id": "old",
            "repository_id": "primary-id",
            "captured_at": "2026-12-14T00:00:00Z",
            "verified_at": "2026-12-14T00:05:00Z",
            "kind": "RELEASE",
            "filename": "old.dump",
            "sha256": "a" * 64,
            "copies": {},
        },
        {
            "snapshot_id": "new",
            "repository_id": "primary-id",
            "captured_at": "2026-12-14T11:00:00Z",
            "verified_at": "2026-12-14T11:05:00Z",
            "kind": "RELEASE",
            "filename": "new.dump",
            "sha256": "b" * 64,
            "copies": {},
        },
    ]
    backups.save_catalog({"points": points, "checks": {}})

    scheduled_calls: list[bool] = []
    copied_snaps: list[str] = []
    integrity_calls: list[bool] = []
    retention_calls: list[str] = []

    monkeypatch.setattr(backups, "reachable", lambda: ([primary, copy_dest], {}))
    monkeypatch.setattr(backups, "scheduled_point", lambda _now: scheduled_calls.append(True))
    monkeypatch.setattr(backups, "describe_destinations", lambda _d, _r: [])
    monkeypatch.setattr(backups, "report_object_problems", lambda _s: None)
    monkeypatch.setattr(backups, "check_integrity", lambda _d: integrity_calls.append(True))
    monkeypatch.setattr(
        backups, "apply_retention", lambda target, _k: retention_calls.append(target.name) or {}
    )

    def fake_run(_target: ResticDestination, *args: str, **_kwargs: Any) -> str:
        if args[0] == "copy":
            copied_snaps.append(args[-1])
            return ""
        if args[0] == "snapshots":
            return json.dumps([{"id": f"c-{s}", "original": s} for s in copied_snaps])
        return ""

    monkeypatch.setattr(backups, "run", fake_run)
    monkeypatch.setattr(backups, "verify", lambda *_args, **_kwargs: 1)

    idle_report = backups.maintain(True, lambda _s: None)
    assert scheduled_calls == []
    assert copied_snaps == []
    assert integrity_calls == []
    assert retention_calls == []
    assert idle_report["copies"]["ntc"] == "PENDING"

    # Busy cycles must still copy the newest overdue point even if a merge is waiting.
    busy_report = backups.maintain(False, lambda _s: None)
    assert copied_snaps == ["new"]
    assert busy_report["copies"]["ntc"] == "PENDING"
