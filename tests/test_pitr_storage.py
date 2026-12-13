"""The PITR storage guard: thresholds, archive and RPO alerts, admission and expiration checks."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import pitr_storage
from scripts.pitr_storage import archived_segments, evaluate, expire, load_policy, verify_expiration

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
GB = 10**9
NEWEST = 400


def policy() -> dict[str, Any]:
    return load_policy()


def wal(number: int) -> str:
    return f"00000001{number // 256:08X}{number % 256:08X}"


def full(days_ago: int, prior: str | None = None) -> dict[str, Any]:
    """A backup whose first WAL segment is 10 segments older for each day."""
    stop = NOW - timedelta(days=days_ago, minutes=1)
    return {
        "label": f"F{days_ago}",
        "type": "incr" if prior else "full",
        "prior": prior,
        "timestamp": {"start": int(stop.timestamp()) - 60, "stop": int(stop.timestamp())},
        "archive": {"start": wal(NEWEST - 10 * days_ago), "stop": wal(NEWEST - 10 * days_ago)},
        "info": {"repository": {"delta": 7 * GB}},
        "error": False,
    }


def repository(*days: int) -> tuple[list[dict[str, Any]], set[int]]:
    """Daily fulls of the given ages and continuous WAL from the oldest."""
    oldest = NEWEST - 10 * max(days, default=0)
    return [{"name": "s", "backup": [full(d) for d in days]}], set(range(oldest, NEWEST + 1))


def observation(days: tuple[int, ...] = tuple(range(8)), **overrides: Any) -> dict[str, Any]:
    info, segments = repository(*days)
    return {
        "volumes": {
            "repository": {
                "total_bytes": 500 * GB,
                "free_bytes": 400 * GB,
                "recovery_bytes": 60 * GB,
            },
            "database": {"total_bytes": 265 * GB, "free_bytes": 200 * GB},
        },
        "archiver": {
            "failed_count": 0,
            "last_archived_at": (NOW - timedelta(seconds=40)).isoformat(),
            "last_failed_at": None,
        },
        "previous_failed_count": 0,
        "ready_segments": 0,
        "unarchived_bytes": 5000,
        "pg_wal_bytes": 200 * 2**20,
        "slots": [],
        "pgbackrest_info": info,
        "archived_segments": sorted(segments),
        **overrides,
    }


def repository_used(percent: int) -> dict[str, Any]:
    volumes: dict[str, Any] = observation()["volumes"]
    volumes["repository"] = {
        "total_bytes": 1000 * GB,
        "free_bytes": (100 - percent) * 10 * GB,
        "recovery_bytes": 10 * GB,
    }
    return volumes


def codes(result: pitr_storage.Assessment) -> set[str]:
    return {alert.code for alert in result.alerts}


def test_example_policy_is_valid_and_inactive() -> None:
    loaded = policy()
    assert loaded["status"] == "INACTIVE"
    assert loaded["thresholds_percent"] == {"notice": 60, "warning": 75, "critical": 85}
    assert loaded["recovery_window_days"] == 7


def test_healthy_archive_admits_everything() -> None:
    result = evaluate(observation(), policy(), NOW)
    assert result.level == "OK", result.describe()
    assert all(result.admit.values())


@pytest.mark.parametrize(
    ("used", "level", "backup", "nonessential"),
    [
        (59, "OK", True, True),
        (60, "NOTICE", True, True),
        (75, "WARNING", True, True),
        (85, "CRITICAL", True, False),
        (95, "CRITICAL", False, False),
    ],
)
def test_repository_thresholds_gate_workloads(
    used: int, level: str, backup: bool, nonessential: bool
) -> None:
    result = evaluate(observation(volumes=repository_used(used)), policy(), NOW)
    assert result.level == level
    assert result.admit == {
        "WAL_ARCHIVING": True,
        "POLICY_EXPIRATION": True,
        # Refused only when it does not fit: without a newer full, old WAL never expires.
        "SCHEDULED_BACKUP": backup,
        "NONESSENTIAL": nonessential,
    }


def test_allocation_counts_even_on_an_empty_disk() -> None:
    volumes = repository_used(5)
    volumes["repository"]["recovery_bytes"] = 154 * GB  # 86% of 180 GB
    assert evaluate(observation(volumes=volumes), policy(), NOW).level == "CRITICAL"


def test_database_volume_critical_stops_only_nonessential_work() -> None:
    volumes = observation()["volumes"]
    volumes["database"] = {"total_bytes": 100 * GB, "free_bytes": 10 * GB}
    result = evaluate(observation(volumes=volumes), policy(), NOW)
    assert not result.admit["NONESSENTIAL"]
    assert result.admit["SCHEDULED_BACKUP"]


def test_archive_failure_rpo_breach_and_wal_growth() -> None:
    archiver = {
        "failed_count": 3,
        "last_archived_at": (NOW - timedelta(minutes=30)).isoformat(),
        "last_failed_at": (NOW - timedelta(seconds=5)).isoformat(),
    }
    result = evaluate(
        observation(archiver=archiver, ready_segments=42, pg_wal_bytes=5 * 2**30), policy(), NOW
    )
    assert codes(result) == {"ARCHIVE_FAILING", "RPO_AT_RISK", "PG_WAL_GROWING"}


def test_an_unfinished_segment_also_breaks_the_recovery_point() -> None:
    """Without archive_timeout nothing is .ready, yet recent commits are unprotected."""
    late = observation()["archiver"] | {
        "last_archived_at": (NOW - timedelta(minutes=6)).isoformat()
    }
    assert codes(evaluate(observation(archiver=late), policy(), NOW)) == {"RPO_AT_RISK"}
    idle = observation(archiver=late, unarchived_bytes=0)
    assert codes(evaluate(idle, policy(), NOW)) == set()


def test_slots_that_retain_or_lose_wal_are_reported() -> None:
    slots = [
        {"name": "a", "active": False, "retained_bytes": 3 * GB, "wal_status": "extended"},
        {"name": "b", "active": False, "retained_bytes": None, "wal_status": "lost"},
    ]
    found = codes(evaluate(observation(slots=slots), policy(), NOW))
    assert found == {"SLOT_RETAINING_WAL", "SLOT_WAL_LOST"}


def test_missing_readings_fail_closed() -> None:
    result = evaluate({"volumes": {}}, policy(), NOW)
    assert result.level == "CRITICAL"
    assert result.admit == {
        "WAL_ARCHIVING": True,
        "POLICY_EXPIRATION": True,
        "SCHEDULED_BACKUP": False,
        "NONESSENTIAL": False,
    }


def test_a_young_repository_builds_its_window_and_an_old_one_must_keep_it() -> None:
    assert codes(evaluate(observation((0, 1, 2)), policy(), NOW)) == {"WINDOW_BUILDING"}
    lost = evaluate(observation((0, 1, 2), window_reached=True), policy(), NOW)
    assert codes(lost) == {"WINDOW_SHORT"} and lost.level == "CRITICAL"


def test_a_missing_wal_segment_is_found() -> None:
    """``pgbackrest verify`` reports ok for this repository (2.60.0)."""
    segments = [n for n in observation()["archived_segments"] if n != NEWEST - 35]
    found = observation(archived_segments=segments, window_reached=True)
    assert codes(evaluate(found, policy(), NOW)) == {"WAL_GAP", "WINDOW_SHORT"}


def test_overdue_or_absent_full_backups() -> None:
    stale = evaluate(observation(tuple(range(2, 10))), policy(), NOW)
    assert codes(stale) == {"BACKUP_STALE"}
    assert codes(evaluate(observation(()), policy(), NOW)) == {"NO_FULL_BACKUP"}


def test_segments_are_numbered_across_logs_and_timelines() -> None:
    digest = "a" * 40
    assert archived_segments(
        [
            f"18-1/0000000100000000/0000000100000000000000FF-{digest}.zst",
            f"18-1/0000000200000001/000000020000000100000000-{digest}.zst",
            f"18-1/0000000200000001/000000020000000100000001.partial-{digest}.zst",
            "18-1/00000002.history",
        ]
    ) == {255, 256}


def test_expiration_may_shrink_the_reach_only_to_the_window() -> None:
    before = repository(*range(15))
    assert verify_expiration(before, repository(*range(8)), policy(), NOW) == []
    cut = verify_expiration(before, repository(*range(5)), policy(), NOW)
    assert len(cut) == 1 and "inside the 7-day window" in cut[0]


def test_expiration_must_not_break_a_building_repository() -> None:
    problems = verify_expiration(repository(0, 1, 2), repository(0), policy(), NOW)
    assert len(problems) == 1 and "inside the 7-day window" in problems[0]


def test_expiration_that_breaks_a_chain_is_reported() -> None:
    before = repository(*range(8))
    assert "No usable full backup remains." in verify_expiration(
        before, ([{"name": "s", "backup": []}], before[1]), policy(), NOW
    )
    orphan = [{"name": "s", "backup": [*before[0][0]["backup"], full(0, prior="F99")]}]
    assert any(
        "depends on (F99)" in p
        for p in verify_expiration(before, (orphan, before[1]), policy(), NOW)
    )
    gap = verify_expiration(before, (before[0], before[1] - {NEWEST - 5}), policy(), NOW)
    assert any("no longer has continuous WAL" in p for p in gap)


class FakeCluster:
    """A repository whose ``expire`` switches it from ``before`` to ``after``."""

    def __init__(self, before: Any, after: Any, *, valid: bool = True) -> None:
        self.state, self.after, self.valid, self.expired = before, after, valid, 0

    def info(self) -> Any:
        return self.state[0]

    def segments(self) -> Any:
        return self.state[1]

    def manager(self, *arguments: str) -> str:
        if arguments[-1] == "verify":
            return f"  backup: F0, status: {'valid' if self.valid else 'invalid'}, total"
        assert arguments == ("expire",)
        self.expired += 1
        self.state = self.after
        return ""


def test_expire_refuses_without_a_proven_newest_chain(tmp_path: Path) -> None:
    good = repository(*range(15))
    hold = tmp_path / "hold.json"
    for before, valid, reason in (
        (repository(), True, "no usable full"),
        ((good[0], good[1] - {NEWEST - 0}), True, "gap"),
        (good, False, "did not verify"),
    ):
        cluster: Any = FakeCluster(before, good, valid=valid)
        problems = expire(cluster, policy(), hold, lambda: NOW)
        assert len(problems) == 1 and reason in problems[0]
        assert cluster.expired == 0 and not hold.exists()


def test_a_bad_expiration_holds_every_later_one(tmp_path: Path) -> None:
    hold = tmp_path / "hold.json"
    cluster: Any = FakeCluster(repository(*range(15)), repository(*range(3)))
    assert "inside the 7-day window" in expire(cluster, policy(), hold, lambda: NOW)[0]
    assert json.loads(hold.read_text())["problems"]
    assert "review" in expire(cluster, policy(), hold, lambda: NOW)[0]
    assert cluster.expired == 1


def test_a_good_expiration_runs_every_time(tmp_path: Path) -> None:
    cluster: Any = FakeCluster(repository(*range(15)), repository(*range(8)))
    for _ in range(2):
        assert expire(cluster, policy(), tmp_path / "hold.json", lambda: NOW) == []
    assert cluster.expired == 2
