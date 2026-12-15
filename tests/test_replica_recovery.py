"""Rules for physical recovery points that need no Docker: the disposable-cluster
acceptance run (scripts/replica_acceptance.py) covers the real servers."""

from __future__ import annotations

import io
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts import replica_recovery as rr
from scripts.replica_recovery import Point, Recovery, ReplicaConfig, ReplicaError

LABEL = "START WAL LOCATION: 0/2FFFFF28 (file 00000001000000000000002F)\nSTART TIMELINE: 1\n"


def config(tmp_path: Path, **overrides: Any) -> ReplicaConfig:
    return ReplicaConfig(
        primary_container="p",
        standby_container="s",
        standby_volume="v",
        state_dir=tmp_path / "state",
        restic_repository=str(tmp_path / "repo"),
        restic_password_file=tmp_path / "pw",
        **overrides,
    )


def test_required_wal_spans_start_to_stop_and_crosses_log_ids() -> None:
    segment = 16 * 1024**2
    assert rr.required_segments(LABEL, "0/31000000", segment) == [
        "00000001000000000000002F",
        "000000010000000000000030",
        "000000010000000000000031",
    ]
    # 0x100000000 / 16 MiB = 256 segments per log id: FF is the last of log 0.
    assert rr.segment_name(2, 0x1_0000_0000, segment) == "000000020000000100000000"
    with pytest.raises(ReplicaError, match="no start location"):
        rr.required_segments("garbage", "0/1", segment)
    with pytest.raises(ReplicaError):
        rr.lsn_int("not-an-lsn")


def fake_health(monkeypatch: pytest.MonkeyPatch, answers: dict[str, str], up: set[str]) -> None:
    monkeypatch.setattr(rr, "running", lambda container: container in up)

    def psql(container: str, sql: str, **_: Any) -> str:
        for key, value in answers.items():
            if key in sql and (container == "s") == key.startswith("s:"):
                return value
        for key, value in answers.items():
            if key.split(":", 1)[-1] in sql:
                return value
        raise AssertionError(sql)

    monkeypatch.setattr(rr, "psql", psql)


@pytest.mark.parametrize(
    ("primary", "standby", "slot", "up", "state"),
    [
        ("1|0/5000000", "1|t|0/5000000|0.5", "t|reserved|-1", {"p", "s"}, "HEALTHY"),
        ("1|0/50000000", "1|t|0/5000000|60", "t|reserved|-1", {"p", "s"}, "LAGGING"),
        ("1|0/5000000", "1|t|0/5000000|0.5", "f|extended|10", {"p", "s"}, "DISCONNECTED"),
        ("1|0/5000000", "1|t|0/5000000|0.5", "f|lost|-1", {"p", "s"}, "SLOT_LOST"),
        ("1|0/5000000", "1|t|0/5000000|0.5", "", {"p", "s"}, "SLOT_LOST"),
        ("1|0/5000000", "2|t|0/5000000|0.5", "t|reserved|-1", {"p", "s"}, "IDENTITY_MISMATCH"),
        ("1|0/5000000", "1|f|0/5000000|0.5", "t|reserved|-1", {"p", "s"}, "NOT_A_STANDBY"),
        ("", "", "", {"p"}, "STANDBY_DOWN"),
        ("", "", "", set(), "PRIMARY_UNAVAILABLE"),
    ],
)
def test_health_names_each_standby_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    primary: str,
    standby: str,
    slot: str,
    up: set[str],
    state: str,
) -> None:
    fake_health(
        monkeypatch,
        {
            "s:pg_is_in_recovery": standby,
            "pg_current_wal_lsn": primary,
            "pg_replication_slots": slot,
        },
        up,
    )
    assert rr.health(config(tmp_path, max_lag_bytes=1024**2))["state"] == state


class Scripted(Recovery):
    """Each step either passes or raises the error the test names."""

    def __init__(self, cfg: ReplicaConfig, fail: dict[str, ReplicaError]) -> None:
        super().__init__(cfg)
        self.fail, self.calls = fail, []  # type: list[str]

    def step(self, name: str, point: Point) -> None:
        self.calls.append(name)
        if name in self.fail:
            raise self.fail[name]

    def require_ready(self, point: Point) -> None:
        self.step("ready", point)

    def wait_for_replay(self, point: Point) -> None:
        self.step("replay", point)

    def snapshot(self, point: Point) -> None:
        self.step("snapshot", point)

    def archive(self, point: Point) -> None:
        self.step("archive", point)
        point.snapshot_id = f"snap-{point.point_id}"

    def verify(self, point: Point) -> None:
        self.step("verify", point)

    def clean_up(self) -> list[str]:
        return []

    def retain(self) -> list[str]:
        return []


@pytest.mark.parametrize(
    ("fail", "state", "calls"),
    [
        ({}, "VERIFIED", ["ready", "replay", "snapshot", "archive", "verify"]),
        ({"ready": ReplicaError("STANDBY_STANDBY_DOWN", "down")}, "SKIPPED", ["ready"]),
        ({"ready": ReplicaError("INSUFFICIENT_SPACE", "full")}, "SKIPPED", ["ready"]),
        ({"replay": ReplicaError("REPLICATION_LAG", "lag")}, "SKIPPED", ["ready", "replay"]),
        ({"snapshot": ReplicaError("WAL_MISSING", "x")}, "FAILED", ["ready", "replay", "snapshot"]),
        (
            {"verify": ReplicaError("CHECKSUM_MISMATCH", "x")},
            "FAILED",
            ["ready", "replay", "snapshot", "archive", "verify"],
        ),
    ],
)
def test_a_failed_or_skipped_attempt_never_replaces_the_verified_point(
    tmp_path: Path, fail: dict[str, ReplicaError], state: str, calls: list[str]
) -> None:
    cfg = config(tmp_path)
    good = Scripted(cfg, {}).run_point()
    assert good["state"] == "VERIFIED"
    attempt = Scripted(cfg, fail)
    result = attempt.run_point()
    assert result["state"] == state and attempt.calls == calls
    if fail:
        assert next(iter(fail.values())).code in result["reason"]
    newest = Recovery(cfg).catalog.newest_verified()
    assert newest is not None
    assert newest["point_id"] == (result if state == "VERIFIED" else good)["point_id"]


def test_one_point_at_a_time_and_never_during_a_release_backup(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    releases = tmp_path / "release-agent"
    with rr.exclusive(cfg.state_dir, "replica-point"):
        assert Scripted(cfg, {}).run_point()["state"] == "BUSY"
    with rr.exclusive(releases, "release-backups"):
        busy = Scripted(cfg, {}).run_point(release_lock_dir=releases)
        assert busy["state"] == "BUSY" and "release" in busy["reason"]
    seen: list[dict[str, Any]] = []

    class Watching(Scripted):
        def verify(self, point: Point) -> None:
            seen.append(json.loads((releases / "release-backups.lock.owner.json").read_text()))

    assert Watching(cfg, {}).run_point(release_lock_dir=releases)["state"] == "VERIFIED"
    assert seen and seen[0]["resource"] == "release-backups"
    assert not (releases / "release-backups.lock.owner.json").exists()


def test_clean_up_marks_abandoned_attempts_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = config(tmp_path)
    catalog = rr.Catalog(cfg.state_dir)
    catalog.save(Point(point_id="old", state="VERIFIED"))
    catalog.save(Point(point_id="killed", state="ARCHIVING"))
    monkeypatch.setattr(rr, "run", lambda *a, **k: "")
    monkeypatch.setattr(rr, "helper", lambda *a, **k: f"{rr.SNAPSHOTS}/killed.partial\n")
    removed = Recovery(cfg).clean_up()
    states = {p["point_id"]: p["state"] for p in catalog.load()["points"]}
    assert states == {"old": "VERIFIED", "killed": "INTERRUPTED"}
    assert removed == [f"snapshot:{rr.SNAPSHOTS}/killed.partial"]


def test_restore_refuses_an_existing_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Done:
        returncode = 0

    monkeypatch.setattr(rr.subprocess, "run", lambda *a, **k: Done())
    with pytest.raises(ReplicaError, match="restore into a new one"):
        Recovery(config(tmp_path)).restore({"point_id": "p", "snapshot_id": "s"}, "existing")


class Clock:
    """A monotonic clock that advances 10 s on every sleep."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += 10


@pytest.fixture
def stalled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Recovery, Point]:
    clock = Clock()
    monkeypatch.setattr(rr.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(rr.time, "sleep", clock.sleep)
    monkeypatch.setattr(rr, "running", lambda _: True)
    point = Point(point_id="p1", started_at="t", stop_lsn="0/10", target_lsn="0/10")
    return Recovery(config(tmp_path, stall_seconds=60)), point


def test_a_verifier_waiting_for_missing_wal_fails_fast(
    stalled: tuple[Recovery, Point], monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery, point = stalled

    def starting(*_: Any, **__: Any) -> str:
        raise ReplicaError("PSQL", "FATAL: the database system is starting up")

    monkeypatch.setattr(recovery, "ask", starting)
    monkeypatch.setattr(rr, "startup_title", lambda _: "postgres: startup waiting for 0000001E")
    with pytest.raises(ReplicaError) as raised:
        recovery.wait_for_pause(point, "v", 0.0)
    assert raised.value.code == "RECOVERY_STALLED"
    assert rr.time.monotonic() < 120  # not the hour-long verify timeout


def test_a_verifier_that_cannot_answer_queries_fails_fast(
    stalled: tuple[Recovery, Point], monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery, point = stalled

    def corrupt(*_: Any, **__: Any) -> str:
        raise ReplicaError("PSQL", 'ERROR: invalid page in block 1 of relation "pg_class"')

    monkeypatch.setattr(recovery, "ask", corrupt)
    monkeypatch.setattr(rr, "startup_title", lambda _: "postgres: startup recovering 0000001E")
    with pytest.raises(ReplicaError) as raised:
        recovery.wait_for_pause(point, "v", 0.0)
    assert raised.value.code == "VERIFICATION_FAILED" and "invalid page" in str(raised.value)


def test_a_verifier_that_is_only_starting_up_keeps_waiting(
    stalled: tuple[Recovery, Point], monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery, point = stalled
    answers = iter(["", "", "", "", "", "", "", "", "", "", "paused"])

    def slow(*_: Any, **__: Any) -> str:
        answer = next(answers)
        if not answer:
            raise ReplicaError("PSQL", "FATAL: the database system is starting up")
        return answer

    segments = iter(f"postgres: startup recovering 000000{n:02X}" for n in range(100))
    monkeypatch.setattr(recovery, "ask", slow)
    monkeypatch.setattr(rr, "startup_title", lambda _: next(segments))
    recovery.wait_for_pause(point, "v", 0.0)  # 100 s of replay that progresses is no stall


def test_recovery_that_stops_progressing_is_a_stall_whatever_its_title_says(
    stalled: tuple[Recovery, Point], monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL 18 shows "recovering <segment>" while it waits for WAL that never comes."""
    recovery, point = stalled
    monkeypatch.setattr(recovery, "ask", lambda *_, **__: "not paused")
    monkeypatch.setattr(rr, "startup_title", lambda _: "postgres: startup recovering 00000018")
    with pytest.raises(ReplicaError) as raised:
        recovery.wait_for_pause(point, "v", 0.0)
    assert raised.value.code == "RECOVERY_STALLED"


def test_missing_bundled_wal_is_caught_before_booting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing = json.dumps({"required_wal": ["0000001D", "0000001E"]}) + "\n--\n0000001D\n"
    monkeypatch.setattr(rr, "run", lambda *_, **__: listing)
    with pytest.raises(ReplicaError) as raised:
        Recovery(config(tmp_path)).require_bundled_wal("vol")
    assert raised.value.code == "WAL_MISSING" and "0000001E" in str(raised.value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("16GB", 16 * 1024**3), ("16384MB", 16 * 1024**3), ("-1", -1), ("64MB", 64 * 1024**2)],
)
def test_slot_limits_compare_by_size(value: str, expected: int) -> None:
    assert rr.normalise_size(value) == expected


def repair_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, states: list[str], volume: bool
) -> tuple[dict[str, Any], list[str]]:
    calls: list[str] = []
    sequence = iter(states)
    monkeypatch.setattr(rr, "health", lambda _: {"state": next(sequence)})
    monkeypatch.setattr(rr, "start_standby", lambda _: calls.append("start"))
    monkeypatch.setattr(rr, "drop_slot", lambda _: calls.append("drop_slot"))
    monkeypatch.setattr(rr, "bootstrap_standby", lambda _: calls.append("bootstrap") or {})
    monkeypatch.setattr(rr.time, "sleep", lambda _: None)

    class Done:
        def __init__(self, code: int) -> None:
            self.returncode = code

    def fake_run(argv: list[str], **_: Any) -> Done:
        if argv[:3] == ["docker", "volume", "inspect"]:
            return Done(0 if volume else 1)
        calls.append(" ".join(argv[:3]))
        return Done(0)

    monkeypatch.setattr(rr.subprocess, "run", fake_run)
    return rr.repair_standby(config(tmp_path)), calls


def test_a_stopped_standby_is_restarted_on_its_volume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, calls = repair_with(monkeypatch, tmp_path, ["STANDBY_DOWN", "HEALTHY"], volume=True)
    assert result["action"] == "RESTARTED" and calls == ["start"]


def test_a_lost_slot_is_rebuilt_and_the_old_slot_dropped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, calls = repair_with(monkeypatch, tmp_path, ["SLOT_LOST"], volume=True)
    assert result["action"] == "REBUILT"
    assert calls == ["docker rm -f", "docker volume rm", "drop_slot", "bootstrap"]


def test_a_missing_volume_is_rebuilt_without_starting_an_empty_cluster(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, calls = repair_with(monkeypatch, tmp_path, ["STANDBY_DOWN"], volume=False)
    assert result["action"] == "REBUILT" and "start" not in calls


def test_a_healthy_standby_is_left_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    result, calls = repair_with(monkeypatch, tmp_path, ["HEALTHY"], volume=True)
    assert result["action"] == "NONE" and calls == []


def test_restic_progress_counts_its_counters_not_its_clock() -> None:
    report, log = io.BytesIO(), io.BytesIO()
    report.write(b'{"message_type":"status","seconds_elapsed":5,"files_done":3,"bytes_done":10}\n')
    first = rr.progress_mark(report, log)
    report.write(b'{"message_type":"status","seconds_elapsed":9,"files_done":3,"bytes_done":10}\n')
    assert rr.progress_mark(report, log) == first  # waiting is not progress
    report.write(b'{"message_type":"status","seconds_elapsed":11,"files_done":4,"bytes_done":90}\n')
    assert rr.progress_mark(report, log) != first


def test_a_restic_run_that_stops_progressing_is_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "restic"
    binary.write_text("")
    recovery = Recovery(config(tmp_path, stall_seconds=1, restic_vm_binary=str(binary)))
    killed: list[list[str]] = []
    real_run = subprocess.run

    def fake_run(arguments: list[str], **kwargs: Any) -> Any:
        if arguments[:2] == ["docker", "kill"]:
            killed.append(arguments)
            return subprocess.CompletedProcess(arguments, 0)
        if arguments[:2] == ["docker", "rm"]:
            return subprocess.CompletedProcess(arguments, 0)
        return real_run(arguments, **kwargs)

    class Hung:
        def __init__(self, *_: Any, **__: Any) -> None:
            self.calls = 0

        def wait(self, timeout: float | None = None) -> int:
            self.calls += 1
            if killed:
                return 137
            raise subprocess.TimeoutExpired("docker", timeout or 0)

    clock = Clock()
    monkeypatch.setattr(rr.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(rr.subprocess, "run", fake_run)
    monkeypatch.setattr(rr.subprocess, "Popen", Hung)
    monkeypatch.setattr(rr.time, "sleep", clock.sleep)
    original_wait = Hung.wait

    def ticking(self: Hung, timeout: float | None = None) -> int:
        clock.now += 5
        return original_wait(self, timeout)

    monkeypatch.setattr(Hung, "wait", ticking)
    with pytest.raises(ReplicaError) as raised:
        recovery.vm_restic("n", "archive", [], ["backup"], io.BytesIO(), io.BytesIO(), "ARCHIVE")
    assert raised.value.code == "ARCHIVE_STALLED" and killed


def test_a_missing_vm_restic_is_reported_before_anything_runs(tmp_path: Path) -> None:
    recovery = Recovery(config(tmp_path, restic_vm_binary=str(tmp_path / "absent")))
    with pytest.raises(ReplicaError) as raised:
        recovery.vm_restic("n", "archive", [], ["backup"], io.BytesIO(), io.BytesIO(), "ARCHIVE")
    assert raised.value.code == "RESTIC_VM_MISSING"


def test_a_full_read_is_forced_once_per_window(tmp_path: Path) -> None:
    now = datetime(2026, 12, 15, 12, tzinfo=UTC)
    recovery = Recovery(config(tmp_path, full_read_hours=24), clock=lambda: now)
    assert recovery.full_read_due()  # nothing archived yet
    recovery.catalog.save(
        Point(
            point_id="p1",
            state="VERIFIED",
            finished_at="2026-12-15T01:00:00Z",
            archive={"full_read": True},
        )
    )
    assert not recovery.full_read_due()
    later = Recovery(config(tmp_path, full_read_hours=6), clock=lambda: now)
    assert later.full_read_due()


@pytest.mark.parametrize(
    ("command", "running"),
    [
        ("/Users/x/.tools/bin/restic --repo /Users/x/release-backups/restic backup --stdin", True),
        ("/usr/local/bin/docker compose exec postgres pg_dump --format=custom", True),
        ("/bin/zsh -c while pgrep -f 'pg_dump|release-backups/restic.* backup'; do", False),
        ("/bin/sh /tmp/queue.sh pg_dump", False),
        ("/Users/x/.tools/bin/restic --repo /Volumes/NTC/MatchForgeBackup copy", False),
    ],
)
def test_only_real_backup_processes_pause_the_acceptance_run(
    monkeypatch: pytest.MonkeyPatch, command: str, running: bool
) -> None:
    from scripts import replica_acceptance as ra

    monkeypatch.setattr(
        ra.subprocess,
        "run",
        lambda *_, **__: subprocess.CompletedProcess([], 0, f"{command}\n", ""),
    )
    assert ra.production_backup_running() is running
