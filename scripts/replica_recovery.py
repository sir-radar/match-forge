"""Physical recovery points from a streaming standby (shadow mode, inactive by default).

A same-host PostgreSQL standby replays the primary's WAL. A recovery point is an
online backup-API copy of the standby taken with ``cp --reflink`` (seconds on
btrfs), streamed into an encrypted Restic repository, restored from Restic into a
fresh volume and booted with no network until replay reaches the point's stop
LSN. Only then is the point ``VERIFIED``.

Nothing here replaces the logical release point. In shadow mode the release
agent's gate is unchanged; a failure at any step records why and leaves every
existing backup, and the previous verified physical point, untouched.

Layout inside the standby's volume (mounted at ``/var/lib/postgresql``)::

    18/docker/                    the standby's PGDATA
    mf-snapshots/<id>.partial/    a copy in progress (removed on the next run)
    mf-snapshots/<id>/            a complete snapshot with backup_label and WAL

Keeping snapshots in the standby's own volume lets one psql session run
``pg_backup_start``, the copy and ``pg_backup_stop``; the session ending aborts
the backup, so an interrupted copy can never leave the standby in backup mode.
The local snapshot shares the VM disk; the Restic copy is the durable point.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any

TAG = "matchforge-physical-point"
# The Restic host of every physical point, so each finds the previous one as its parent.
ARCHIVE_HOST = "matchforge-standby"
VOLUME_ROOT = "/var/lib/postgresql"
SNAPSHOTS = f"{VOLUME_ROOT}/mf-snapshots"
LABEL = "matchforge.replica"
# Every session and shell the controller opens in a container carries this name, so a
# controller that dies mid-snapshot can be found and ended by the next attempt.
APP_NAME = "matchforge-replica-point"
# Files the PostgreSQL docs allow omitting from a base backup; pg_wal is refilled
# after pg_backup_stop with exactly the segments the backup needs and later ones.
OMIT = (
    "postmaster.pid",
    "postmaster.opts",
    "standby.signal",
    "recovery.signal",
    "pg_wal/*",
    "pg_replslot/*",
    "pg_dynshmem/*",
    "pg_notify/*",
    "pg_serial/*",
    "pg_snapshots/*",
    "pg_stat_tmp/*",
    "pg_subtrans/*",
)
_LSN = re.compile(r"^[0-9A-F]+/[0-9A-F]+$", re.I)


class ReplicaError(Exception):
    """A step failed; ``code`` names the state recorded for the attempt."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def lsn_int(value: str) -> int:
    if not _LSN.match(value.strip()):
        raise ReplicaError("BAD_LSN", f"Not an LSN: {value!r}")
    high, low = value.strip().split("/")
    return (int(high, 16) << 32) | int(low, 16)


def segment_name(timeline: int, lsn: int, segment_bytes: int) -> str:
    per_id = 0x100000000 // segment_bytes
    number = lsn // segment_bytes
    return f"{timeline:08X}{number // per_id:08X}{number % per_id:08X}"


def required_segments(label: str, stop_lsn: str, segment_bytes: int) -> list[str]:
    """Every WAL segment from the backup's start to its stop LSN, inclusive."""
    start = re.search(r"START WAL LOCATION: (\S+) \(file ([0-9A-F]{24})\)", label)
    timeline = re.search(r"START TIMELINE: (\d+)", label)
    if not start or not timeline:
        raise ReplicaError("BAD_LABEL", "backup_label has no start location or timeline.")
    tli = int(timeline.group(1))
    first, last = lsn_int(start.group(1)) // segment_bytes, lsn_int(stop_lsn) // segment_bytes
    return [segment_name(tli, n * segment_bytes, segment_bytes) for n in range(first, last + 1)]


@dataclass(frozen=True)
class ReplicaConfig:
    """Where the primary, standby and destination are; defaults are inert."""

    primary_container: str
    standby_container: str
    standby_volume: str
    state_dir: Path
    restic_repository: str
    restic_password_file: Path
    restic_binary: str = "restic"
    # The Linux Restic that runs in the Docker VM and reads snapshot files directly
    # (scripts/install_restic.py --docker-vm), and its cache on the host.
    restic_vm_binary: str = ""
    restic_vm_cache: str = ""
    # Restic skips files whose size and mtime match the previous point. At least once
    # in this many hours a point re-reads every file instead.
    full_read_hours: float = 24
    # Files Restic reads at once. Changed relation files are 1 GB segments, so a point
    # after widespread writes is bound by how fast they are read and chunked.
    restic_read_concurrency: int = 4
    image: str = "postgres:18.6-bookworm"
    database: str = "football"
    user: str = "postgres"
    pgdata: str = f"{VOLUME_ROOT}/18/docker"
    slot: str = "matchforge_standby"
    max_lag_bytes: int = 256 * 1024**2
    replay_wait_seconds: int = 600
    checkpoint_primary: bool = True
    # Free space the VM filesystem must keep after a snapshot may diverge by this
    # fraction of the database; the host must hold a compressed copy above its floor.
    divergence_fraction: float = 0.5
    min_vm_free_bytes: int = 20 * 1024**3
    min_host_free_bytes: int = 40 * 1024**3
    keep_local: int = 2
    verify_tables: tuple[str, ...] = ()
    verify_timeout_seconds: int = 3600
    # A verifier whose startup process waits this long for WAL it can never get fails.
    stall_seconds: int = 120
    # WAL the primary may hold for a dead or slow standby before it drops the slot.
    # Bounded so a stopped standby can never fill the primary's disk.
    max_slot_wal_keep: str = "16GB"

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> ReplicaConfig:
        data = dict(value)
        data["state_dir"] = Path(data["state_dir"])
        data["restic_password_file"] = Path(data["restic_password_file"])
        data["verify_tables"] = tuple(data.get("verify_tables", ()))
        allowed = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in allowed})


@dataclass
class Point:
    point_id: str
    state: str = "STARTED"
    started_at: str = field(default_factory=lambda: iso(utcnow()))
    target_lsn: str | None = None
    start_lsn: str | None = None
    stop_lsn: str | None = None
    timeline: int | None = None
    system_identifier: str | None = None
    migration_version: int | None = None
    database_bytes: int | None = None
    snapshot_id: str | None = None
    # The Restic snapshot's root tree ID: a SHA-256 that binds every file's content.
    archive_sha256: str | None = None
    archive_bytes: int | None = None
    archive: dict[str, Any] = field(default_factory=dict)
    verification: dict[str, Any] = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)
    reason: str | None = None
    finished_at: str | None = None


# -- process helpers ---------------------------------------------------------


def run(arguments: list[str], *, stdin: bytes | None = None, timeout: float = 600) -> str:
    result = subprocess.run(arguments, input=stdin, capture_output=True, timeout=timeout)
    if result.returncode != 0:
        detail = result.stderr.decode(errors="replace").strip().splitlines()
        raise ReplicaError(
            "COMMAND_FAILED",
            f"{' '.join(arguments[:3])} … exited {result.returncode}: "
            + (detail[-1] if detail else "no output"),
        )
    return result.stdout.decode(errors="replace")


def psql(container: str, sql: str, *, user: str, database: str, timeout: float = 120) -> str:
    return run(
        [
            "docker",
            "exec",
            "-u",
            "postgres",
            "-e",
            f"PGAPPNAME={APP_NAME}",
            "-i",
            container,
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            user,
            "-d",
            database,
            "-f",
            "-",
        ],
        stdin=sql.encode(),
        timeout=timeout,
    ).strip()


def helper(
    config: ReplicaConfig, script: str, *, timeout: float = 600, writable: bool = False
) -> str:
    """Run a shell script in a throwaway, network-less container on the standby volume."""
    mount = f"{config.standby_volume}:{VOLUME_ROOT}" + ("" if writable else ":ro")
    return run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--user",
            "postgres",
            "--label",
            f"{LABEL}=helper",
            "-v",
            mount,
            config.image,
            "sh",
            "-ec",
            script,
        ],
        timeout=timeout,
    )


def running(container: str) -> bool:
    try:
        return run(["docker", "inspect", "-f", "{{.State.Running}}", container]).strip() == "true"
    except ReplicaError:
        return False


@contextlib.contextmanager
def exclusive(directory: Path, name: str) -> Iterator[bool]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / f"{name}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


# -- catalogue -----------------------------------------------------------------


class Catalog:
    """``physical-catalog.json``: every attempt, newest last; never the release catalogue."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "physical-catalog.json"

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"points": []}
        return json.loads(self.path.read_text())  # type: ignore[no-any-return]

    def save(self, point: Point) -> None:
        catalog = self.load()
        entries = [p for p in catalog["points"] if p["point_id"] != point.point_id]
        catalog["points"] = [*entries, asdict(point)][-200:]
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(catalog, indent=1, sort_keys=True))
        temporary.chmod(0o600)
        temporary.replace(self.path)

    def newest_verified(self) -> dict[str, Any] | None:
        verified = [p for p in self.load()["points"] if p["state"] == "VERIFIED"]
        return verified[-1] if verified else None


# -- standby health ----------------------------------------------------------


def health(config: ReplicaConfig) -> dict[str, Any]:
    """The standby's state, as both servers report it; never raises."""
    status: dict[str, Any] = {"observed_at": iso(utcnow()), "standby": config.standby_container}
    if not running(config.primary_container):
        return status | {"state": "PRIMARY_UNAVAILABLE"}
    if not running(config.standby_container):
        return status | {"state": "STANDBY_DOWN"}

    def ask(container: str, sql: str) -> str:
        return psql(container, sql, user=config.user, database=config.database, timeout=30)

    try:
        primary = ask(
            config.primary_container,
            "SELECT system_identifier, pg_current_wal_lsn() FROM pg_control_system()",
        ).split("|")
        standby = ask(
            config.standby_container,
            "SELECT system_identifier, pg_is_in_recovery(), pg_last_wal_replay_lsn(),"
            " coalesce(extract(epoch FROM now() - pg_last_xact_replay_timestamp()), -1)"
            " FROM pg_control_system()",
        ).split("|")
        slot = ask(
            config.primary_container,
            "SELECT active, wal_status, coalesce(safe_wal_size, -1) FROM pg_replication_slots"
            f" WHERE slot_name = '{config.slot}'",
        )
    except ReplicaError as error:
        return status | {"state": "UNREACHABLE", "reason": str(error)}
    status |= {
        "primary_system_identifier": primary[0],
        "standby_system_identifier": standby[0],
        "in_recovery": standby[1] == "t",
        "primary_lsn": primary[1],
        "replay_lsn": standby[2] or None,
        "replay_age_seconds": float(standby[3]),
    }
    if slot:
        active, wal_status, safe = slot.split("|")
        status["slot"] = {
            "active": active == "t",
            "wal_status": wal_status,
            "safe_wal_size": int(safe),
        }
    return status | {"state": classify(status, bool(slot), config.max_lag_bytes)}


def classify(status: dict[str, Any], has_slot: bool, max_lag_bytes: int) -> str:
    """Name the standby's state from what both servers reported."""
    if status["primary_system_identifier"] != status["standby_system_identifier"]:
        return "IDENTITY_MISMATCH"
    if not status["in_recovery"]:
        return "NOT_A_STANDBY"
    if not has_slot or status["slot"]["wal_status"] == "lost":
        return "SLOT_LOST"
    if not status["replay_lsn"]:
        return "NOT_REPLAYING"
    lag = lsn_int(status["primary_lsn"]) - lsn_int(status["replay_lsn"])
    status["lag_bytes"] = max(lag, 0)
    if not status["slot"]["active"]:
        return "DISCONNECTED"
    return "LAGGING" if lag > max_lag_bytes else "HEALTHY"


# -- the recovery point --------------------------------------------------------


class Recovery:
    def __init__(self, config: ReplicaConfig, clock: Callable[[], datetime] = utcnow) -> None:
        self.config, self.clock = config, clock
        # Called with the promoted, verified clone's name before it is removed, for
        # checks the caller owns (the release agent rehearses its migrations there).
        self.after_verify: Callable[[str], dict[str, Any]] | None = None
        self.catalog = Catalog(config.state_dir)

    def ask(self, container: str, sql: str, timeout: float = 120) -> str:
        return psql(
            container, sql, user=self.config.user, database=self.config.database, timeout=timeout
        )

    def restic(self, *arguments: str) -> list[str]:
        return [
            self.config.restic_binary,
            "--repo",
            self.config.restic_repository,
            "--password-file",
            str(self.config.restic_password_file),
            *arguments,
        ]

    # 1. preconditions -----------------------------------------------------------

    def require_ready(self, point: Point) -> None:
        status = health(self.config)
        if status["state"] not in {"HEALTHY", "LAGGING"}:
            raise ReplicaError(f"STANDBY_{status['state']}", f"Standby is {status['state']}.")
        point.system_identifier = status["primary_system_identifier"]
        point.database_bytes = int(
            self.ask(
                self.config.standby_container, "SELECT sum(pg_database_size(oid)) FROM pg_database"
            )
        )
        free_vm = int(helper(self.config, f"df -Pk {VOLUME_ROOT} | awk 'NR==2{{print $4}}'")) * 1024
        need_vm = (
            int(point.database_bytes * self.config.divergence_fraction)
            + self.config.min_vm_free_bytes
        )
        if free_vm < need_vm:
            raise ReplicaError(
                "INSUFFICIENT_SPACE", f"VM filesystem has {free_vm} bytes free; needs {need_vm}."
            )
        repository = Path(self.config.restic_repository)
        if repository.is_absolute():
            free_host = os.statvfs(repository).f_bavail * os.statvfs(repository).f_frsize
            need_host = point.database_bytes // 2 + self.config.min_host_free_bytes
            if free_host < need_host:
                raise ReplicaError(
                    "INSUFFICIENT_SPACE", f"Host has {free_host} bytes free; needs {need_host}."
                )

    def wait_for_replay(self, point: Point) -> None:
        if self.config.checkpoint_primary:
            # A restartpoint on the standby needs a checkpoint record from the primary.
            self.ask(self.config.primary_container, "CHECKPOINT", timeout=900)
        point.target_lsn = self.ask(self.config.primary_container, "SELECT pg_current_wal_lsn()")
        deadline = time.monotonic() + self.config.replay_wait_seconds
        while True:
            replay = self.ask(self.config.standby_container, "SELECT pg_last_wal_replay_lsn()")
            if replay and lsn_int(replay) >= lsn_int(point.target_lsn):
                return
            if time.monotonic() > deadline:
                raise ReplicaError(
                    "REPLICATION_LAG",
                    f"Standby replayed {replay} but not {point.target_lsn} within"
                    f" {self.config.replay_wait_seconds}s.",
                )
            time.sleep(1)

    # 2. snapshot ------------------------------------------------------------------

    def snapshot(self, point: Point) -> None:
        pid, partial = point.point_id, f"{SNAPSHOTS}/{point.point_id}.partial"
        omit = " ".join(f"{partial}/{item}" for item in OMIT)
        pgdata, wal = self.config.pgdata, f"{self.config.pgdata}/pg_wal"
        copy = (
            f"mkdir -p {SNAPSHOTS} && rm -rf {partial}"
            f" && cp -a --reflink=always {pgdata} {partial}"
            f" && rm -rf {omit} && touch {partial}/.copied"
        )
        copy_wal = (
            f"cp --reflink=always {wal}/[0-9A-F]* {partial}/pg_wal/ 2>/dev/null || true;"
            f' for f in {wal}/*.history; do [ -e "$f" ] && cp "$f" {partial}/pg_wal/; done; true'
        )
        stop = (
            "SELECT lsn AS stop_lsn, labelfile, coalesce(spcmapfile, '') AS spcmap"
            " FROM pg_backup_stop(false)"
        )
        # pg_backup_stop can be called once; capture all three columns in one query.
        script = f"""
SELECT 'START|' || pg_backup_start('{pid}', true);
\\! sh -ec '{copy}'
{stop} \\gset
\\o {partial}/backup_label
SELECT :'labelfile';
\\o
SELECT 'STOP|' || :'stop_lsn';
SELECT 'SPCMAP|' || length(:'spcmap');
\\! sh -ec '{copy_wal}'
"""
        output = self.ask(self.config.standby_container, script, timeout=1800)
        fields = dict(line.split("|", 1) for line in output.splitlines() if "|" in line)
        if "STOP" not in fields:
            raise ReplicaError("SNAPSHOT_FAILED", "pg_backup_stop did not return a stop LSN.")
        if int(fields.get("SPCMAP", "0")) > 0:
            raise ReplicaError("SNAPSHOT_FAILED", "Tablespaces are not supported by this snapshot.")
        point.start_lsn, point.stop_lsn = fields["START"], fields["STOP"]
        label = helper(self.config, f"test -f {partial}/.copied && cat {partial}/backup_label")
        point.timeline = int(re.search(r"START TIMELINE: (\d+)", label).group(1))  # type: ignore[union-attr]
        segment = int(
            self.ask(
                self.config.standby_container,
                "SELECT setting FROM pg_settings WHERE name = 'wal_segment_size'",
            )
        )
        needed = required_segments(label, point.stop_lsn, segment)
        present = set(helper(self.config, f"ls {partial}/pg_wal").split())
        if missing := [name for name in needed if name not in present]:
            raise ReplicaError(
                "WAL_MISSING", f"Snapshot lacks WAL {missing[0]} (of {len(needed)} needed)."
            )
        manifest = base64.b64encode(json.dumps(asdict(point) | {"required_wal": needed}).encode())
        helper(
            self.config,
            f"rm -f {partial}/.copied"
            f" && echo {manifest.decode()} | base64 -d > {partial}/matchforge-snapshot.json"
            f" && mv {partial} {SNAPSHOTS}/{pid}",
            writable=True,
        )
        point.migration_version = self.migration_version(self.config.standby_container)

    def migration_version(self, container: str) -> int | None:
        value = self.ask(container, "SELECT max(version_id) FROM goose_db_version WHERE is_applied")
        return int(value) if value else None

    # 3. durable copy ----------------------------------------------------------------

    def archive(self, point: Point) -> None:
        """Back the snapshot up with Restic running in the VM, reading its files directly.

        Every point is mounted at the same path, /point, so Restic finds the previous
        point as its parent and skips files whose size and mtime are unchanged (the
        reflink copy keeps mtimes; inode and ctime differ by design and are ignored).
        A point re-reads every file once per ``full_read_hours``.
        """
        force = self.full_read_due()
        arguments = [
            "backup",
            "/point",
            "--json",
            "--host",
            ARCHIVE_HOST,
            "--tag",
            TAG,
            "--tag",
            point.point_id,
            "--ignore-inode",
            "--ignore-ctime",
            "--compression",
            "auto",
            "--read-concurrency",
            str(self.config.restic_read_concurrency),
            *(["--force"] if force else []),
        ]
        snapshot = (
            f"type=volume,src={self.config.standby_volume},dst=/point,"
            f"volume-subpath={SNAPSHOTS.removeprefix(VOLUME_ROOT + '/')}/{point.point_id},readonly"
        )
        with stderr_file() as report, stderr_file() as log:
            self.vm_restic(
                f"mfreplica-archive-{point.point_id}",
                "archive",
                ["--mount", snapshot],
                arguments,
                report,
                log,
                "ARCHIVE",
            )
            report.seek(0)
            lines = report.read().decode(errors="replace").splitlines()
        summaries = [json.loads(line) for line in lines if '"summary"' in line]
        if not summaries:
            raise ReplicaError("ARCHIVE_FAILED", "Restic reported no snapshot.")
        summary = summaries[-1]
        point.snapshot_id = summary["snapshot_id"]
        point.archive_sha256 = self.snapshot_tree(point.snapshot_id)
        point.archive_bytes = summary.get("total_bytes_processed")
        point.archive = {
            "method": "RESTIC_DIRECT_FILES",
            "full_read": force,
            "files_new": summary.get("files_new"),
            "files_changed": summary.get("files_changed"),
            "files_unmodified": summary.get("files_unmodified"),
            "data_added_bytes": summary.get("data_added"),
            "bytes_processed": summary.get("total_bytes_processed"),
        }

    def full_read_due(self) -> bool:
        horizon = self.clock() - timedelta(hours=self.config.full_read_hours)
        for entry in reversed(self.catalog.load()["points"]):
            if entry.get("state") == "VERIFIED" and (entry.get("archive") or {}).get("full_read"):
                finished = datetime.fromisoformat(entry["finished_at"].replace("Z", "+00:00"))
                return finished < horizon
        return True

    def snapshot_tree(self, snapshot_id: str) -> str:
        listed = json.loads(run(self.restic("snapshots", "--json", "--no-lock", snapshot_id)))
        if len(listed) != 1 or not listed[0].get("tree"):
            raise ReplicaError("ARCHIVE_FAILED", f"Restic snapshot {snapshot_id} is not listed.")
        return str(listed[0]["tree"])

    def vm_restic(
        self,
        name: str,
        kind: str,
        mounts: list[str],
        arguments: list[str],
        report: IO[bytes],
        log: IO[bytes],
        stage: str,
        shell_after: str | None = None,
    ) -> None:
        """Run Restic in a network-less container with the repository bind-mounted.

        Output goes to files, never unread pipes. A run whose progress stops for
        ``stall_seconds`` (from its status lines, or its files) is killed and fails as
        ``<stage>_STALLED``; any other failure is ``<stage>_FAILED``.
        """
        binary = self.config.restic_vm_binary
        if not binary or not Path(binary).is_file():
            raise ReplicaError(
                "RESTIC_VM_MISSING",
                "The Docker VM's Restic is missing; run scripts/install_restic.py --docker-vm.",
            )
        cache = Path(self.config.restic_vm_cache or self.config.state_dir / "restic-cache-vm")
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        restic = [
            "restic",
            "--repo",
            "/repo",
            "--password-file",
            "/run/restic-password",
            "--cache-dir",
            "/cache",
            *arguments,
        ]
        command = ["sh", "-ec", f"{shlex.join(restic)}\n{shell_after}"] if shell_after else restic
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        process = subprocess.Popen(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                name,
                "--label",
                f"{LABEL}={kind}",
                "--network",
                "none",
                "--user",
                "root",
                "-e",
                "RESTIC_PROGRESS_FPS=0.5",
                "-v",
                f"{binary}:/usr/local/bin/restic:ro",
                "-v",
                f"{self.config.restic_repository}:/repo",
                "-v",
                f"{self.config.restic_password_file}:/run/restic-password:ro",
                "-v",
                f"{cache}:/cache",
                *mounts,
                self.config.image,
                *command,
            ],
            stdout=report,
            stderr=log,
        )
        progress, moved = (-1, -1), time.monotonic()
        while True:
            try:
                code = process.wait(timeout=5)
                break
            except subprocess.TimeoutExpired:
                current = progress_mark(report, log)
                if current != progress:
                    progress, moved = current, time.monotonic()
                elif time.monotonic() - moved >= self.config.stall_seconds:
                    subprocess.run(["docker", "kill", name], capture_output=True)
                    process.wait(timeout=60)
                    raise ReplicaError(
                        f"{stage}_STALLED",
                        f"Restic made no progress for {self.config.stall_seconds}s.",
                    ) from None
        if code != 0:
            raise ReplicaError(f"{stage}_FAILED", f"Restic exited {code}: {tail(log)}")

    # 4. isolated restore from Restic ---------------------------------------------

    def verify(self, point: Point) -> None:
        name = f"mfreplica-verify-{point.point_id}"
        volume = name
        try:
            self.restore(point, volume)
            self.boot(point, name, volume)
        finally:
            subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)
            subprocess.run(["docker", "volume", "rm", "-f", volume], capture_output=True)

    def restore(self, point: Point | dict[str, Any], volume: str) -> None:
        """Restore a point from Restic into a new volume; never over an existing one.

        Restic runs in the VM and writes the files straight into the new volume,
        checking every blob's hash as it decrypts it. The snapshot must still have
        the root tree recorded when the point was archived.
        """
        record = point if isinstance(point, dict) else asdict(point)
        exists = subprocess.run(["docker", "volume", "inspect", volume], capture_output=True)
        if exists.returncode == 0:
            raise ReplicaError("TARGET_EXISTS", f"Volume {volume} exists; restore into a new one.")
        try:
            tree = self.snapshot_tree(record["snapshot_id"])
        except ReplicaError as error:
            raise ReplicaError("RESTORE_FAILED", str(error)) from error
        if tree != record["archive_sha256"]:
            raise ReplicaError(
                "CHECKSUM_MISMATCH", "The Restic snapshot differs from the one archived."
            )
        run(["docker", "volume", "create", "--label", f"{LABEL}=verify", volume])
        started = time.monotonic()
        pgdata = self.config.pgdata
        with stderr_file() as report, stderr_file() as log:
            self.vm_restic(
                f"mfreplica-restore-{record['point_id']}-{volume[-8:]}",
                "restore",
                ["-v", f"{volume}:{VOLUME_ROOT}"],
                ["restore", f"{record['snapshot_id']}:/point", "--target", pgdata, "--json"],
                report,
                log,
                "RESTORE",
                shell_after=(f"chown -R postgres:postgres {VOLUME_ROOT} && chmod 700 {pgdata}"),
            )
        if isinstance(point, Point):
            point.timings["restore_seconds"] = round(time.monotonic() - started, 1)

    def boot(self, point: Point, name: str, volume: str) -> None:
        assert point.stop_lsn and point.target_lsn
        pgdata = self.config.pgdata
        self.require_bundled_wal(volume)
        # Recover to exactly the backup's stop LSN from the bundled WAL, then pause.
        run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--user",
                "postgres",
                "-v",
                f"{volume}:{VOLUME_ROOT}",
                self.config.image,
                "sh",
                "-ec",
                # Standby mode with no primary replays only the bundled WAL; targeted
                # recovery under recovery.signal would demand a restore_command.
                # "immediate" stops where the copy becomes consistent, at its stop LSN.
                # A target LSN would wait for a record after it, which an idle
                # cluster never writes and the bundle cannot hold.
                f"touch {pgdata}/standby.signal && cat >> {pgdata}/postgresql.auto.conf <<'EOF'\n"
                "primary_conninfo = ''\nprimary_slot_name = ''\nrestore_command = ''\n"
                "recovery_target = 'immediate'\nrecovery_target_action = 'pause'\n"
                "hot_standby = on\narchive_mode = off\nEOF",
            ]
        )
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                name,
                "--network",
                "none",
                "--label",
                f"{LABEL}=verifier",
                "-v",
                f"{volume}:{VOLUME_ROOT}",
                self.config.image,
                "postgres",
                "-c",
                "shared_buffers=128MB",
                "-c",
                "listen_addresses=",
            ]
        )
        inspected = json.loads(run(["docker", "inspect", name]))[0]
        if (
            inspected["HostConfig"]["NetworkMode"] != "none"
            or inspected["NetworkSettings"]["Ports"]
        ):
            raise ReplicaError("NOT_ISOLATED", "Verifier is not network-isolated.")
        started = time.monotonic()
        self.wait_for_pause(point, name, started)
        point.timings["boot_seconds"] = round(time.monotonic() - started, 1)
        checks: dict[str, Any] = {}
        replay = self.ask(name, "SELECT pg_last_wal_replay_lsn()")
        checks["replay_lsn"] = replay
        checks["reached_target"] = lsn_int(replay) >= lsn_int(point.target_lsn)
        checks["system_identifier"] = self.ask(
            name, "SELECT system_identifier FROM pg_control_system()"
        )
        checks["migration_version"] = self.migration_version(name)
        checks["tables"] = int(
            self.ask(
                name,
                "SELECT count(*) FROM pg_class WHERE relkind IN ('r','p')"
                " AND relnamespace::regnamespace::text NOT IN ('pg_catalog','information_schema')",
            )
        )
        # The clone is disposable and has no network: promote it so amcheck can run
        # without recovery conflicts. The real standby is never promoted by tooling.
        self.ask(name, "SELECT pg_promote(true, 300)", timeout=330)
        amcheck_started = time.monotonic()
        tables = " ".join(f"--table={table}" for table in self.config.verify_tables)
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-u",
                "postgres",
                name,
                "sh",
                "-c",
                f"pg_amcheck -U {self.config.user} --install-missing --schema=pg_catalog"
                f" --heapallindexed {self.config.database}"
                + (
                    f" && pg_amcheck -U {self.config.user} --heapallindexed {tables}"
                    f" {self.config.database}"
                    if tables
                    else ""
                ),
            ],
            capture_output=True,
            text=True,
            timeout=self.config.verify_timeout_seconds,
        )
        point.timings["amcheck_seconds"] = round(time.monotonic() - amcheck_started, 1)
        checks["amcheck"] = "PASS" if result.returncode == 0 else "FAIL"
        point.verification = checks
        problems = [
            message
            for ok, message in (
                (checks["reached_target"], f"replay {replay} is before target {point.target_lsn}"),
                (
                    checks["system_identifier"] == point.system_identifier,
                    "system identifier differs",
                ),
                (
                    checks["migration_version"] == point.migration_version,
                    "migration ledger differs",
                ),
                (checks["tables"] > 0, "no user tables"),
                (
                    checks["amcheck"] == "PASS",
                    f"pg_amcheck failed: {(result.stdout + result.stderr).strip()[-200:]}",
                ),
            )
            if not ok
        ]
        if problems:
            raise ReplicaError("VERIFICATION_FAILED", "; ".join(problems))
        if self.after_verify is not None:
            started = time.monotonic()
            checks["after_verify"] = self.after_verify(name)
            point.timings["after_verify_seconds"] = round(time.monotonic() - started, 1)

    # 5. cleanup and retention ------------------------------------------------------

    def clean_up(self) -> list[str]:
        """Remove partial snapshots, leftover verifiers and mark abandoned attempts."""
        removed = self.end_orphans()
        for kind in ("verifier", "restore", "archive", "helper"):
            ids = run(["docker", "ps", "-aq", "--filter", f"label={LABEL}={kind}"]).split()
            if ids:
                run(["docker", "rm", "-f", "-v", *ids])
                removed += [f"container:{i}" for i in ids]
        for volume in run(
            ["docker", "volume", "ls", "-q", "--filter", f"label={LABEL}=verify"]
        ).split():
            subprocess.run(["docker", "volume", "rm", "-f", volume], capture_output=True)
            removed.append(f"volume:{volume}")
        with contextlib.suppress(ReplicaError):
            partial = helper(
                self.config,
                f"mkdir -p {SNAPSHOTS}; for d in {SNAPSHOTS}/*.partial;"
                ' do [ -e "$d" ] && rm -rf "$d" && echo "$d"; done; true',
                writable=True,
            ).split()
            removed += [f"snapshot:{p}" for p in partial]
        for entry in self.catalog.load()["points"]:
            if entry["state"] not in {"VERIFIED", "FAILED", "SKIPPED", "INTERRUPTED", "EXPIRED"}:
                self.catalog.save(
                    replace(
                        Point(**entry),
                        state="INTERRUPTED",
                        reason=f"Abandoned in {entry['state']}.",
                        finished_at=iso(self.clock()),
                    )
                )
        return removed

    def wait_for_pause(self, point: Point, name: str, started: float) -> None:
        """Wait until the verifier pauses at the target; fail fast when it cannot."""
        deadline = started + self.config.verify_timeout_seconds
        state, title, unchanged_since = "", "", time.monotonic()
        failing: tuple[str, float] | None = None
        while time.monotonic() < deadline:
            if not running(name):
                logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
                raise ReplicaError("RECOVERY_FAILED", postgres_failure(logs.stdout + logs.stderr))
            try:
                state = self.ask(name, "SELECT pg_get_wal_replay_pause_state()", timeout=30)
                failing = None
            except ReplicaError as error:
                # "Starting up" is expected; any other error that persists means the
                # recovered cluster cannot answer queries, such as a corrupt catalog.
                message = str(error)
                if not re.search(r"starting up|not yet accepting|no such file", message):
                    if failing is None or failing[0] != message:
                        failing = (message, time.monotonic())
                    elif time.monotonic() - failing[1] >= self.config.stall_seconds:
                        raise ReplicaError(
                            "VERIFICATION_FAILED", f"Recovered cluster fails queries: {message}"
                        ) from error
            if state == "paused":
                break
            # With no primary and no archive, missing WAL is never coming. The startup
            # process names the segment it replays ("recovering <segment>", or
            # "waiting for <segment>"); a name that stops changing means no progress.
            current = startup_title(name)
            if current != title:
                title, unchanged_since = current, time.monotonic()
            elif title and time.monotonic() - unchanged_since >= self.config.stall_seconds:
                raise ReplicaError("RECOVERY_STALLED", f"Recovery is stuck: {title.strip()[:160]}")
            time.sleep(2)
        else:
            raise ReplicaError("RECOVERY_TIMEOUT", f"Recovery did not reach {point.stop_lsn}.")

    def require_bundled_wal(self, volume: str) -> None:
        """Fail before booting when the restored snapshot lacks WAL its manifest lists."""
        pgdata = self.config.pgdata
        listing = run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--user",
                "postgres",
                "-v",
                f"{volume}:{VOLUME_ROOT}:ro",
                self.config.image,
                "sh",
                "-ec",
                f"cat {pgdata}/matchforge-snapshot.json; echo; echo '--'; ls {pgdata}/pg_wal",
            ]
        )
        manifest, _, files = listing.partition("\n--\n")
        try:
            needed = json.loads(manifest)["required_wal"]
        except (ValueError, KeyError) as error:
            raise ReplicaError(
                "MANIFEST_INVALID", f"Snapshot manifest unreadable: {error}"
            ) from error
        present = set(files.split())
        if missing := [segment for segment in needed if segment not in present]:
            raise ReplicaError(
                "WAL_MISSING",
                f"Restored snapshot lacks WAL {missing[0]} ({len(missing)} of {len(needed)}).",
            )

    def end_orphans(self) -> list[str]:
        """End what a killed controller left in the standby: its shells, copies and backup.

        Only processes started with ``PGAPPNAME`` = APP_NAME are touched; ending the
        session aborts its non-exclusive backup, and the next attempt starts afresh.
        """
        if not running(self.config.standby_container):
            return []
        killed = run(
            [
                "docker",
                "exec",
                "-u",
                "postgres",
                self.config.standby_container,
                "sh",
                "-c",
                f'for d in /proc/[0-9]*; do [ "${{d#/proc/}}" = $$ ] && continue; '
                f"tr '\\0' '\\n' < $d/environ 2>/dev/null | grep -qx 'PGAPPNAME={APP_NAME}' "
                f"&& kill -9 ${{d#/proc/}} 2>/dev/null && echo ${{d#/proc/}}; done; true",
            ]
        ).split()
        ended = self.ask(
            self.config.standby_container,
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
            f"WHERE application_name = '{APP_NAME}' AND pid <> pg_backend_pid()",
        )
        return [f"process:{pid}" for pid in killed] + [
            f"session:{i}" for i in range(int(ended or 0))
        ]

    def retain(self) -> list[str]:
        """Keep the newest verified local snapshot and the newest others up to keep_local."""
        points = self.catalog.load()["points"]
        verified = [p["point_id"] for p in points if p["state"] == "VERIFIED"]
        keep = set(verified[-1:]) | {p["point_id"] for p in points[-self.config.keep_local :]}
        local = helper(self.config, f"mkdir -p {SNAPSHOTS}; ls {SNAPSHOTS}", writable=True).split()
        drop = [name for name in local if not name.endswith(".partial") and name not in keep]
        if drop:
            helper(
                self.config, "rm -rf " + " ".join(f"{SNAPSHOTS}/{d}" for d in drop), writable=True
            )
        return drop

    # orchestration ------------------------------------------------------------------

    def run_point(
        self,
        progress: Callable[[str], None] = lambda _: None,
        release_lock_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Take, archive and verify one point. Never raises; the result says what happened.

        With ``release_lock_dir`` the run also holds the release agent's
        ``release-backups`` lock, so it never overlaps a release or operation backup
        and releases see who holds it.
        """
        with contextlib.ExitStack() as stack:
            if not stack.enter_context(exclusive(self.config.state_dir, "replica-point")):
                return {"state": "BUSY", "reason": "Another physical recovery point is running."}
            if release_lock_dir is not None:
                if not stack.enter_context(exclusive(release_lock_dir, "release-backups")):
                    return {
                        "state": "BUSY",
                        "reason": "A release or operation backup holds the lock.",
                    }
                owner = release_lock_dir / "release-backups.lock.owner.json"
                owner.write_text(
                    json.dumps(
                        {
                            "pid": os.getpid(),
                            "acquired_at": iso(utcnow()),
                            "resource": "release-backups",
                        }
                    )
                )
                stack.callback(owner.unlink, missing_ok=True)
            return self.attempt(progress)

    def attempt(self, progress: Callable[[str], None]) -> dict[str, Any]:
        point = Point(point_id=f"p{self.clock():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}")
        point.timings["cleanup_items"] = float(len(self.clean_up()))
        self.catalog.save(point)
        steps: list[tuple[str, Callable[[Point], None]]] = [
            ("PREFLIGHT", self.require_ready),
            ("WAITING_FOR_REPLAY", self.wait_for_replay),
            ("SNAPSHOTTING", self.snapshot),
            ("ARCHIVING", self.archive),
            ("VERIFYING", self.verify),
        ]
        try:
            for state, step in steps:
                point.state = state
                self.catalog.save(point)
                progress(state)
                started = time.monotonic()
                step(point)
                point.timings[f"{state.lower()}_seconds"] = round(time.monotonic() - started, 1)
        except ReplicaError as error:
            skipped = error.code in {
                "REPLICATION_LAG",
                "INSUFFICIENT_SPACE",
            } or error.code.startswith("STANDBY_")
            point.state, point.reason = (
                ("SKIPPED" if skipped else "FAILED"),
                f"{error.code}: {error}",
            )
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
            point.state, point.reason = "FAILED", f"{type(error).__name__}: {error}"
        else:
            point.state = "VERIFIED"
        point.finished_at = iso(self.clock())
        self.catalog.save(point)
        with contextlib.suppress(ReplicaError):
            self.retain()
        return asdict(point)


def postgres_failure(log: str) -> str:
    """The FATAL or PANIC lines and their DETAIL, not the shutdown messages after them."""
    lines = log.splitlines()
    keep = [
        line.split("] ", 1)[-1]
        for index, line in enumerate(lines)
        if any(level in line for level in ("FATAL:", "PANIC:"))
        and "the database system is starting up" not in line
        or (("DETAIL:" in line or "HINT:" in line) and index and "FATAL:" in lines[index - 1])
    ]
    return " | ".join(keep)[-600:] or log.strip()[-300:]


def startup_title(container: str) -> str:
    """The recovering server's startup process title, such as "startup waiting for X"."""
    with contextlib.suppress(ReplicaError):
        return run(
            [
                "docker",
                "exec",
                container,
                "sh",
                "-c",
                "for f in /proc/[0-9]*/cmdline; do tr '\\0' ' ' < $f 2>/dev/null; echo; done"
                " | grep 'postgres: startup' || true",
            ],
            timeout=30,
        )
    return ""


@contextlib.contextmanager
def stderr_file() -> Iterator[IO[bytes]]:
    with tempfile.TemporaryFile() as handle:
        yield handle


def tail(handle: IO[bytes], size: int = 300) -> str:
    handle.flush()
    handle.seek(0)
    lines = handle.read().decode(errors="replace").strip().splitlines()
    errors = [line for line in lines if re.match(r"(?i)(fatal|error|tar:)", line)]
    return " ".join(errors or lines[-2:])[-size:]


def progress_mark(*handles: IO[bytes]) -> tuple[int, int]:
    """How far a Restic run has got: its last status line's counters, else output size.

    A status line repeats while Restic waits, so only its counters count as progress.
    """
    sizes = []
    for handle in handles:
        handle.flush()
        sizes.append(handle.seek(0, os.SEEK_END))
    report = handles[0]
    report.seek(max(0, sizes[0] - 4096))
    for line in reversed(report.read().decode(errors="replace").splitlines()):
        with contextlib.suppress(ValueError):
            status = json.loads(line)
            if status.get("message_type") == "status":
                # Scanned, done, restored and skipped counters; not the clock fields.
                done = sum(
                    value
                    for key, value in status.items()
                    if isinstance(value, int) and not key.startswith(("seconds", "percent"))
                )
                return (done, 0)
            if status.get("message_type") in {"summary", "verbose_status"}:
                return (sizes[0], 1)
    return (sum(sizes), 2)


# -- standby lifecycle (disposable clusters and, after owner approval, operating) --


# A hot standby and a verifier recovering WAL must keep max_connections (and the other
# primary-checked limits) at least as high as the primary, so they inherit postgresql.conf.
def standby_network(config: ReplicaConfig) -> str:
    """The standby shares the primary's network namespace and replicates over localhost.

    The stock image trusts replication from 127.0.0.1, so no role, password,
    pg_hba.conf or compose change is needed, and the primary is never restarted.
    """
    return f"container:{config.primary_container}"


def ensure_wal_limit(config: ReplicaConfig) -> dict[str, str]:
    """Cap the WAL the primary keeps for the slot; applied with a reload, not a restart."""
    current = psql(
        config.primary_container,
        "SELECT setting || coalesce(unit, '') FROM pg_settings"
        " WHERE name = 'max_slot_wal_keep_size'",
        user=config.user,
        database=config.database,
    )
    wanted = config.max_slot_wal_keep
    if normalise_size(current) != normalise_size(wanted):
        psql(
            config.primary_container,
            f"ALTER SYSTEM SET max_slot_wal_keep_size = '{wanted}';\nSELECT pg_reload_conf();",
            user=config.user,
            database=config.database,
        )
    return {"before": current, "after": wanted}


def normalise_size(value: str) -> int:
    """Bytes for a PostgreSQL size such as 16GB, 16384MB or -1 (unlimited)."""
    match = re.fullmatch(r"(-?\d+)\s*([kKMGT]?B)?", value.strip())
    if not match:
        raise ValueError(f"Unrecognised size {value!r}")
    number, unit = int(match.group(1)), (match.group(2) or "MB").upper()
    if number < 0:
        return -1
    return number * {"KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4, "B": 1}[unit]


def start_standby(config: ReplicaConfig) -> None:
    """(Re)start the standby container on its existing volume."""
    subprocess.run(["docker", "rm", "-f", config.standby_container], capture_output=True)
    run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            config.standby_container,
            "--network",
            standby_network(config),
            "--label",
            f"{LABEL}=standby",
            "-v",
            f"{config.standby_volume}:{VOLUME_ROOT}",
            config.image,
            "postgres",
            "-c",
            "hot_standby=on",
            "-c",
            "shared_buffers=128MB",
            "-c",
            "hot_standby_feedback=off",
            "-c",
            "max_standby_streaming_delay=-1",
            # The primary owns TCP 5432 in the shared namespace; the standby is socket-only.
            "-c",
            "listen_addresses=",
        ]
    )


def bootstrap_standby(config: ReplicaConfig) -> dict[str, Any]:
    """Create the standby with pg_basebackup into a new volume; refuse an existing one."""
    if (
        subprocess.run(
            ["docker", "volume", "inspect", config.standby_volume], capture_output=True
        ).returncode
        == 0
    ):
        raise ReplicaError(
            "TARGET_EXISTS", f"Volume {config.standby_volume} exists; remove it to rebuild."
        )
    limit = ensure_wal_limit(config)
    started = time.monotonic()
    run(["docker", "volume", "create", "--label", f"{LABEL}=standby", config.standby_volume])
    try:
        run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                standby_network(config),
                "--user",
                "postgres",
                "-v",
                f"{config.standby_volume}:{VOLUME_ROOT}",
                config.image,
                "sh",
                "-ec",
                f"pg_basebackup -h 127.0.0.1 -U {config.user} -D {config.pgdata}"
                f" -X stream -R -C -S {config.slot} --checkpoint=fast",
            ],
            timeout=4 * 3600,
        )
    except ReplicaError:
        # Leave nothing half-built: no volume, and no slot holding WAL for nobody.
        subprocess.run(["docker", "volume", "rm", "-f", config.standby_volume])
        drop_slot(config)
        raise
    start_standby(config)
    return {"wal_limit": limit, "basebackup_seconds": round(time.monotonic() - started, 1)}


def drop_slot(config: ReplicaConfig) -> None:
    with contextlib.suppress(ReplicaError):
        psql(
            config.primary_container,
            "SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots"
            f" WHERE slot_name = '{config.slot}' AND NOT active",
            user=config.user,
            database=config.database,
        )


def repair_standby(config: ReplicaConfig) -> dict[str, Any]:
    """Bring the standby back without touching the primary's data.

    A stopped container (for example after the primary restarted, which replaces
    the shared network namespace) is restarted on its volume. A standby whose slot
    was invalidated by the WAL limit, or that is not a standby of this primary, is
    rebuilt from a fresh base backup.
    """
    before = health(config)
    state = before["state"]
    if state == "HEALTHY":
        return {"action": "NONE", "before": state}
    volume = (
        subprocess.run(
            ["docker", "volume", "inspect", config.standby_volume], capture_output=True
        ).returncode
        == 0
    )
    restartable = {"STANDBY_DOWN", "DISCONNECTED", "UNREACHABLE", "LAGGING"}
    if volume and state in restartable:
        start_standby(config)
        for _ in range(60):
            state = health(config)["state"]
            if state in {"HEALTHY", "LAGGING"}:
                return {"action": "RESTARTED", "before": before["state"], "after": state}
            if state not in restartable:
                break
            time.sleep(5)
    if state not in {"HEALTHY", "LAGGING", "PRIMARY_UNAVAILABLE"}:
        subprocess.run(["docker", "rm", "-f", config.standby_container], capture_output=True)
        subprocess.run(["docker", "volume", "rm", "-f", config.standby_volume])
        drop_slot(config)
        built = bootstrap_standby(config)
        return {"action": "REBUILT", "before": before["state"], **built}
    return {"action": "NONE", "before": state}


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path, required=True, help="JSON ReplicaConfig")
    parser.add_argument(
        "command",
        choices=("health", "point", "cleanup", "restore", "catalog", "bootstrap", "repair"),
    )
    parser.add_argument("--point", help="point_id to restore")
    parser.add_argument("--volume", help="new volume to restore into")
    parser.add_argument("--release-lock-dir", type=Path, help="also hold release-backups.lock here")
    args = parser.parse_args()
    config = ReplicaConfig.from_mapping(json.loads(args.config.read_text()))
    recovery = Recovery(config)
    if args.command == "health":
        print(json.dumps(health(config), indent=1))
    elif args.command == "point":
        print(
            json.dumps(
                recovery.run_point(lambda s: print(s, flush=True), args.release_lock_dir), indent=1
            )
        )
    elif args.command == "bootstrap":
        print(json.dumps(bootstrap_standby(config), indent=1))
    elif args.command == "repair":
        print(json.dumps(repair_standby(config), indent=1))
    elif args.command == "cleanup":
        print(json.dumps(recovery.clean_up(), indent=1))
    elif args.command == "catalog":
        print(json.dumps(recovery.catalog.load(), indent=1))
    else:
        if not args.point or not args.volume:
            parser.error("restore needs --point and --volume")
        entry = next(p for p in recovery.catalog.load()["points"] if p["point_id"] == args.point)
        if entry["state"] != "VERIFIED":
            parser.error(f"{args.point} is {entry['state']}, not VERIFIED")
        recovery.restore(entry, args.volume)
        print(json.dumps({"restored": args.point, "volume": args.volume}))


if __name__ == "__main__":
    main()
