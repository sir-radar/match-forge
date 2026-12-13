"""The PITR archive stays off unless enabled, alerts when it cannot protect, and never
replaces a backup; its rehearsal containers can reach nothing but their own volumes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import pitr_archive, pitr_restore
from scripts.pitr_archive import Settings, gate, load_settings, maintain, monitor, write_json

NOW = datetime(2026, 12, 13, 12, tzinfo=UTC)
POLICY = Path("infrastructure/pitr/storage-policy.example.json").resolve()


def observation(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "archive_mode": "on",
        "archiver": {
            "archived_count": 9,
            "failed_count": 0,
            "last_archived_at": (NOW - timedelta(seconds=20)).isoformat(),
            "last_failed_at": None,
        },
        "volumes": {
            name: {"total_bytes": 10**12, "free_bytes": 7 * 10**11, "recovery_bytes": 10**9}
            for name in ("database", "repository")
        },
        "pgbackrest_info": [{"backup": [backup(NOW - timedelta(days=8)), backup(NOW)]}],
        "archived_segments": list(range(1, 40)),
        "window_reached": True,
    }
    return found | changes


def backup(at: datetime) -> dict[str, Any]:
    return {
        "label": f"{at:%Y%m%d-%H%M%S}F",
        "type": "full",
        "timestamp": {"start": at.timestamp() - 60, "stop": at.timestamp() - 30},
        "archive": {"start": "000000010000000000000002"},
        "info": {"repository": {"delta": 10**9}},
    }


class FakeCluster:
    def __init__(self, newest: datetime) -> None:
        self.newest, self.commands = newest, []
        self.fail: str | None = None

    def info(self) -> list[dict[str, Any]]:
        return [{"backup": [backup(self.newest)]}]

    def manager(self, *arguments: str) -> str:
        self.commands.append(arguments[-1])
        if self.fail:
            raise RuntimeError(self.fail)
        return ""


@pytest.fixture
def archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings = load_settings(
        {"enabled": True, "policy": str(POLICY), "database_user": "f"}, tmp_path
    )
    assert settings is not None
    object.__setattr__(settings, "cluster", FakeCluster(NOW))
    reading = {"value": observation()}
    monkeypatch.setattr(pitr_archive, "observe", lambda *_: dict(reading["value"]))
    settings.policy["reading"] = reading
    write_json(
        settings.evidence, {"source": "ARCHIVE", "status": "PASS", "finished_at": NOW.isoformat()}
    )
    return settings


def see(settings: Settings, **changes: Any) -> set[str]:
    settings.policy["reading"]["value"] = observation(**changes)
    return {a["code"] for a in monitor(settings, NOW)["alerts"]}


@pytest.mark.parametrize("value", [None, {}, {"enabled": False}, {"enabled": "true"}])
def test_nothing_is_enabled_by_default(tmp_path: Path, value: Any) -> None:
    assert load_settings(value, tmp_path) is None
    closed = gate(None, NOW)
    assert not closed.enabled and not closed.would_cover and closed.hold is None


def test_a_healthy_archive_would_cover_but_is_never_relied_on(archive: Settings) -> None:
    assert see(archive) == set()
    found = gate(archive, NOW)
    assert found.would_cover and found.hold is None
    assert found.describe()["relied_on"] is False


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"archive_mode": "off"}, "ARCHIVING_OFF"),
        ({"archived_segments": [2, 3, 5]}, "WAL_GAP"),
        ({"pgbackrest_info": None}, "OBSERVATION_INCOMPLETE"),
    ],
)
def test_an_unusable_archive_never_counts_as_cover(
    archive: Settings, changes: dict[str, Any], code: str
) -> None:
    assert code in see(archive, **changes)
    found = gate(archive, NOW)
    assert not found.would_cover and code in found.reasons and code in found.message
    assert found.hold is None  # the existing backups still protect the release


def test_only_critical_storage_holds_new_work(archive: Settings) -> None:
    full = {"total_bytes": 100, "free_bytes": 10, "recovery_bytes": 0}
    see(archive, volumes={"database": full, "repository": full})
    assert "critical" in (gate(archive, NOW).hold or "")


def test_a_silent_monitor_and_a_failed_reading_are_findings(
    archive: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    see(archive)
    late = gate(archive, NOW + timedelta(minutes=6))
    assert not late.would_cover and "MONITOR_STALE" in late.message and late.hold is None

    def broken(*_: Any) -> dict[str, Any]:
        raise RuntimeError("psql failed")

    monkeypatch.setattr(pitr_archive, "observe", broken)
    assert "MONITOR_FAILED" in {a["code"] for a in monitor(archive, NOW)["alerts"]}
    # The last good reading stays, so later archive failures are still counted from it.
    kept = json.loads((archive.directory / "last-observation.json").read_text())
    assert kept["archiver"]["archived_count"] == 9


def test_an_old_or_missing_restore_leaves_the_archive_unproven(archive: Settings) -> None:
    write_json(
        archive.evidence, {"source": "CLONE", "status": "PASS", "finished_at": NOW.isoformat()}
    )
    assert "RESTORE_UNPROVEN" in see(archive)
    old = (NOW - timedelta(days=32)).isoformat()
    write_json(archive.evidence, {"source": "ARCHIVE", "status": "PASS", "finished_at": old})
    assert "RESTORE_UNPROVEN" in see(archive) and not gate(archive, NOW).would_cover


def test_maintenance_backs_up_when_due_then_expires_once(
    archive: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    expired: list[int] = []
    monkeypatch.setattr(pitr_archive, "expire", lambda *_: expired.append(1) or [])
    assert maintain(archive, lambda: NOW) == "NOT_DUE" and not expired
    archive.cluster.newest = NOW - timedelta(hours=25)  # type: ignore[attr-defined]
    assert maintain(archive, lambda: NOW) == "BACKED_UP" and expired == [1]
    assert archive.cluster.commands == ["backup"]  # type: ignore[attr-defined]


def test_a_failed_backup_expires_nothing_backs_off_and_alerts(
    archive: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pitr_archive, "expire", lambda *_: pytest.fail("expired after a failure"))
    cluster: Any = archive.cluster
    cluster.newest, cluster.fail = NOW - timedelta(hours=25), "repository unreachable"
    assert maintain(archive, lambda: NOW) == "FAILED"
    assert "MAINTENANCE_FAILED" in see(archive)
    assert maintain(archive, lambda: NOW + timedelta(minutes=30)) == "BACKING_OFF"
    assert cluster.commands == ["backup"]


def test_an_interrupted_expiration_is_retried_without_another_backup(
    archive: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [["a gap"], []]
    monkeypatch.setattr(pitr_archive, "expire", lambda *_: answers.pop(0))
    cluster: Any = archive.cluster
    cluster.newest = NOW - timedelta(hours=25)
    assert maintain(archive, lambda: NOW) == "FAILED"
    cluster.newest = NOW
    assert maintain(archive, lambda: NOW + timedelta(hours=2)) == "NOT_DUE"
    assert cluster.commands == ["backup"] and not answers


def container(**host: Any) -> dict[str, Any]:
    return {
        "HostConfig": {"NetworkMode": "none", "PortBindings": {}} | host,
        "Mounts": [
            {"Type": "volume", "Name": "own", "Destination": "/data", "RW": True},
            {"Type": "bind", "Destination": "/repository", "RW": False},
        ],
    }


def test_rehearsal_isolation_is_checked_on_the_created_container() -> None:
    check = pitr_restore.isolation_problems
    assert check(container(), ["own"]) == []
    assert check(container(NetworkMode="bridge"), ["own"])
    assert check(container(NetworkMode="container:football-forecasting-postgres-1"), ["own"])
    assert check(container(PortBindings={"5432/tcp": [{"HostPort": "1"}]}), ["own"])
    assert check(container(Privileged=True), ["own"])
    # The operating volume, or any other writable one, is refused whatever its name.
    assert check(container(), ["another"])
    writable = container()
    writable["Mounts"][1]["RW"] = True
    assert check(writable, ["own"])


def test_an_unisolated_container_is_never_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def docker(*arguments: str, **_: Any) -> str:
        calls.append(arguments[0])
        return json.dumps([container(NetworkMode="host")]) if arguments[0] == "inspect" else ""

    monkeypatch.setattr(pitr_restore, "docker", docker)
    rehearsal = pitr_restore.Rehearsal("image", "football", tmp_path, volumes=["own"])
    with pytest.raises(pitr_restore.RehearsalError, match="not isolated"):
        rehearsal.start("clone", [], ["postgres"])
    assert "start" not in calls


def test_the_verdict_holds_the_rehearsal_to_the_objectives() -> None:
    policy = json.loads(POLICY.read_text())
    good = {
        "source": "CLONE",
        "lost_seconds": 40.0,
        "worst_case_rto_seconds": 1800.0,
        "restores": {"latest": {"problems": [], "total_seconds": 900.0}},
    }
    assert pitr_restore.verdict(good, policy) == []
    assert pitr_restore.verdict(good | {"lost_seconds": 301.0}, policy)
    assert pitr_restore.verdict(good | {"lost_seconds": None}, policy)
    assert pitr_restore.verdict(good | {"worst_case_rto_seconds": 3601.0}, policy)
    assert pitr_restore.verdict(good | {"worst_case_rto_seconds": None}, policy)
    slow = {"latest": {"problems": ["1 table(s) differ"], "total_seconds": 3700.0}}
    assert len(pitr_restore.verdict(good | {"restores": slow}, policy)) == 2
    # Half a day's WAL replayed in 10 minutes: a whole day takes 20, plus restore and checks.
    assert pitr_restore.worst_case_seconds(300, 600, 500, 60, 1000) == 1560


def test_the_proposed_configuration_never_archives_in_the_background() -> None:
    """PostgreSQL as process 1 adopts the background push and restarts when it fails."""
    folder = POLICY.parent
    settings = (folder / "pgbackrest.conf.example").read_text().splitlines()
    assert "archive-async=n" in settings and "pg1-user=football" in settings
    assert "    init: true\n" in (folder / "compose.pitr.yaml").read_text()
