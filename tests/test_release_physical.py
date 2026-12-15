"""Gates, archive read-back and the clone guard for physical release points."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts import release_physical as rp
from scripts.replica_recovery import Catalog, Point, ReplicaError

NOW = datetime(2026, 12, 14, 18, tzinfo=UTC)


def points(tmp_path: Path, settings: rp.Settings, identifier: str = "42") -> rp.PhysicalPoints:
    physical = rp.PhysicalPoints.for_agent(
        tmp_path, {"POSTGRES_USER": "football"}, "/repo", "/pw", identifier, settings
    )
    assert physical is not None
    physical.clock = lambda: NOW
    physical.recovery.clock = lambda: NOW
    return physical


def verified(tmp_path: Path, finished: str, **checks: Any) -> None:
    Catalog(tmp_path / "physical").save(
        Point(
            point_id=f"p{finished[:13]}",
            state="VERIFIED",
            started_at=finished,
            finished_at=finished,
            verification={"reached_target": True, "amcheck": "PASS", **checks},
        )
    )


def test_settings_default_to_off_and_refuse_unknown_modes(tmp_path: Path) -> None:
    assert rp.Settings.load(tmp_path / "missing.json").mode == "OFF"
    assert rp.PhysicalPoints.for_agent(tmp_path, {}, "/r", "/p", "1", rp.Settings()) is None
    bad = tmp_path / "production.json"
    bad.write_text(json.dumps({"mode": "ON"}))
    with pytest.raises(ValueError, match="mode must be one of"):
        rp.Settings.load(bad)


def test_the_tracked_production_settings_parse() -> None:
    settings = rp.Settings.load()
    assert settings.mode in rp.MODES and settings.primary_container


@pytest.mark.parametrize(
    ("mode", "state", "evidence", "opened", "reason"),
    [
        ("STANDBY", "HEALTHY", {"system_identifier": "42"}, False, "STANDBY mode"),
        ("GATE", "LAGGING", {"system_identifier": "42"}, False, "Standby is LAGGING"),
        ("GATE", "HEALTHY", None, False, "No physical point of the operating cluster"),
        ("GATE", "HEALTHY", {"system_identifier": "7"}, False, "No physical point"),
        ("GATE", "HEALTHY", {"system_identifier": "42", "amcheck": "FAIL"}, False, "No physical"),
        ("GATE", "HEALTHY", {"system_identifier": "42"}, True, "passed restore"),
    ],
)
def test_the_gate_opens_only_with_a_healthy_standby_and_real_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    state: str,
    evidence: dict[str, Any] | None,
    opened: bool,
    reason: str,
) -> None:
    monkeypatch.setattr(rp, "health", lambda _: {"state": state})
    if evidence is not None:
        verified(tmp_path, "2026-12-14T12:00:00Z", **evidence)
    gate = points(tmp_path, rp.Settings(mode=mode)).gate()
    assert gate[0] is opened and reason in gate[1]


def test_old_evidence_does_not_open_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rp, "health", lambda _: {"state": "HEALTHY"})
    verified(tmp_path, "2026-12-01T12:00:00Z", system_identifier="42")
    assert points(tmp_path, rp.Settings(mode="GATE", evidence_days=7)).gate()[0] is False


def archive(*names: str) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name in names:
            info = tarfile.TarInfo(name)
            info.size = 4
            tar.addfile(info, io.BytesIO(b"data"))
    return buffer.getvalue()


def read_back(data: bytes) -> subprocess.Popen[bytes]:
    process = subprocess.Popen(
        ["python3", "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert process.stdin is not None
    process.stdin.write(data)
    process.stdin.close()
    return process


def test_a_physical_copy_must_read_back_whole_and_hold_a_cluster() -> None:
    members = [f"point/{m}" for m in rp.REQUIRED_MEMBERS]
    good = archive(*members, "point/base/1/1259")
    assert rp.verify_physical_copy(read_back(good)) == 4
    partial = archive("point/backup_label", "point/matchforge-snapshot.json")
    with pytest.raises(ValueError, match="lacks global/pg_control"):
        rp.verify_physical_copy(read_back(partial))
    failing = subprocess.Popen(["sh", "-c", "exit 1"], stdout=subprocess.PIPE)
    with pytest.raises(ValueError, match="could not be read back"):
        rp.verify_physical_copy(failing)


def inspected(network: str, label: str | None, ports: Any = None) -> str:
    return json.dumps(
        [
            {
                "Config": {"Labels": {"matchforge.replica": label} if label else {}},
                "HostConfig": {"NetworkMode": network},
                "NetworkSettings": {"Ports": ports},
            }
        ]
    )


@pytest.mark.parametrize(
    ("name", "network", "label", "allowed"),
    [
        ("mfreplica-verify-p1", "none", "verifier", True),
        ("mfreplica-verify-p1", "bridge", "verifier", False),
        ("mfreplica-verify-p1", "none", None, False),
        ("football-forecasting-postgres-1", "none", "verifier", False),
    ],
)
def test_migrations_are_rehearsed_only_on_an_isolated_clone(
    monkeypatch: pytest.MonkeyPatch, name: str, network: str, label: str | None, allowed: bool
) -> None:
    monkeypatch.setattr(
        rp.subprocess,
        "run",
        lambda *_, **__: subprocess.CompletedProcess([], 0, inspected(network, label), ""),
    )
    if allowed:
        rp.require_isolated_clone(name, "football-forecasting-postgres-1")
    else:
        with pytest.raises(ReplicaError, match="not an isolated verifier"):
            rp.require_isolated_clone(name, "football-forecasting-postgres-1")


def test_retention_keeps_the_newest_archives_and_every_referenced_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    physical = points(tmp_path, rp.Settings(mode="GATE", keep_archives=2))
    snapshots = [{"id": f"s{i}", "time": f"2026-12-1{i}T00:00:00Z"} for i in range(5)]
    forgotten: list[str] = []

    def restic(*args: str) -> str:
        if args[0] == "snapshots":
            return json.dumps(snapshots)
        forgotten.extend(args[1:])
        return ""

    monkeypatch.setattr(physical, "recovery_restic", restic)
    assert physical.forget_archives({"s1"}) == ["s0", "s2"]
    assert forgotten == ["s0", "s2"]


def test_a_cluster_sized_listing_does_not_stall_the_read_back() -> None:
    """Thousands of member names overflow a pipe nobody reads until the end."""
    names = [
        *(f"point/{m}" for m in rp.REQUIRED_MEMBERS),
        *(f"point/base/16384/{n}_long_relation_file_name" for n in range(6000)),
    ]
    assert rp.verify_physical_copy(read_back(archive(*names))) == len(names)


@pytest.mark.parametrize(("state", "taken"), [("UNREACHABLE", False), ("LAGGING", False),
                                              ("HEALTHY", True)])  # fmt: skip
def test_a_scheduled_point_waits_for_a_healthy_standby(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, taken: bool
) -> None:
    """A standby just rebuilt is not yet consistent: its point waits instead of failing."""
    physical = points(tmp_path, rp.Settings(mode="GATE"))
    monkeypatch.setattr(rp, "repair_standby", lambda _: {"action": "REBUILT"})
    monkeypatch.setattr(rp, "health", lambda _: {"state": state})
    monkeypatch.setattr(physical, "forget_archives", lambda _: [])
    runs: list[bool] = []
    monkeypatch.setattr(physical.recovery, "run_point", lambda: runs.append(True))
    result = physical.maintain(True)
    assert bool(runs) is taken and "error" not in result
    if not taken:
        assert result["scheduled_point"]["state"] == "WAITING"
        assert state in result["scheduled_point"]["reason"]
