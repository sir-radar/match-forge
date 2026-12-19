"""The one backup pipeline: capture, upload, read back, restore in isolation, record.

Each finished step saves a checkpoint on the job. A new attempt of the same job starts
at the first step whose checkpoint is missing or no longer verifies.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from scripts.backup_destination import (
    BackupConfig,
    BackupError,
    Restic,
    destination,
    require_capacity,
    revalidate_destination,
)
from scripts.backup_job import JobControl, LocalJob, remove_staged
from scripts.backup_recovery import (
    capture_recovery,
    verify_capture,
    verify_cluster_restore,
    verify_restore,
)
from scripts.backup_transfer import UploadMeter
from scripts.capture_architecture_v2_baseline import file_sha256, write_json
from scripts.recovery_scope import GOVERNED_SCOPE

FULL_RECOVERY = "FULL_RECOVERY"
RECOVERABLE_ONLY = "RECOVERABLE_ONLY"
VERIFIED = {
    FULL_RECOVERY: ("CAPTURED", "VERIFIED", "matchforge-verified"),
    RECOVERABLE_ONLY: (
        "CAPTURED_RECOVERABLE",
        "VERIFIED_RECOVERABLE",
        "matchforge-recoverable-verified",
    ),
    GOVERNED_SCOPE: (
        "CAPTURED_GOVERNED",
        "VERIFIED_GOVERNED_SCOPE",
        "matchforge-governed-verified",
    ),
}
REPOSITORY_SCAN_SECONDS = 5.0


@dataclass
class Pipeline:
    config: BackupConfig
    job: LocalJob
    scope: str
    plan: dict[str, Any] | None
    data_root: Path
    estimate: dict[str, Any]
    restore_destination: Path | None = None

    def __post_init__(self) -> None:
        self.payload = self.job.root / "payload"
        self.read_back = self.job.root / "read-back"
        self.manifest = self.job.root / "recovery.json"
        self.volume_before: int | None = None
        self.volume_info: dict[str, Any] = {}
        self.expected_device_id: int | None = None
        self._restic: Restic | None = None
        self.stage_timings: dict[str, float] = {}

    def _restic_client(self) -> Restic:
        if self._restic is None:
            restic, volume = destination(self.config)
            self._restic = restic
            if volume:
                self.volume_info = volume
                self.expected_device_id = volume.get("device_id")
                if self.volume_before is None:
                    self.volume_before = volume.get("free_bytes")
            return restic
        volume = revalidate_destination(self.config, self.expected_device_id)
        if volume:
            self.volume_info = volume
        return self._restic

    def run(self) -> dict[str, Any]:
        self._restic_client()
        self.restore_checkpoint()
        if "captured" not in self.job.checkpoint:
            t0 = time.monotonic()
            self.capture()
            self.stage_timings["capturing"] = round(time.monotonic() - t0, 3)
        captured = json.loads(self.manifest.read_text())
        if "uploaded" not in self.job.checkpoint:
            t0 = time.monotonic()
            self.upload()
            self.stage_timings["uploading"] = round(time.monotonic() - t0, 3)
        try:
            if "read_back" not in self.job.checkpoint:
                t0 = time.monotonic()
                self.verify_upload()
                self.stage_timings["verifying"] = round(time.monotonic() - t0, 3)
            t0 = time.monotonic()
            restoration = self.verify_restoration(captured)
            self.stage_timings["restoring"] = round(time.monotonic() - t0, 3)
        except BackupError as error:
            if error.code == "VERIFICATION_FAILED":
                # Nothing staged or uploaded by this job can be trusted any more.
                self.job.discard()
            raise
        return self.finish(captured, restoration)

    # Checkpoints -----------------------------------------------------------------

    def restore_checkpoint(self) -> None:
        """Keep only what still verifies; anything else is captured again."""
        checkpoint = self.job.checkpoint
        if not checkpoint:
            return
        self.job.detail("Checking the saved progress")
        if "upload_started" in checkpoint:
            # Any stopped step can leave its lock. Restic removes only those of ended processes.
            with contextlib.suppress(BackupError):
                self._restic_client().run("unlock")
        reason = self.checkpoint_problem(checkpoint)
        if reason is None:
            self.job.event("CHECKPOINT_REUSED", reused=sorted(checkpoint.keys() & REUSABLE))
            return
        self.job.event("CHECKPOINT_REJECTED", reason=reason)
        self.job.discard()

    def checkpoint_problem(self, checkpoint: dict[str, Any]) -> str | None:
        captured = checkpoint.get("captured")
        if captured is None:
            return "The database snapshot was not finished, so it has to start again."
        if captured["scope"] != self.scope:
            return "The recovery scope changed."
        if not self.manifest.is_file() or file_sha256(self.manifest) != captured["manifest_sha256"]:
            return "The staged files are no longer available."
        if "uploaded" in checkpoint:
            if len(self.snapshots()) != 1:
                return "The uploaded snapshot is no longer in the repository."
            return None
        try:
            verify_capture(
                self.payload,
                allow_recoverable=self.scope == RECOVERABLE_ONLY,
                allow_governed=self.scope == GOVERNED_SCOPE,
            )
        except (OSError, ValueError, KeyError):
            return "The staged files failed their checksums."
        return None

    def snapshots(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = json.loads(
            self._restic_client().run("snapshots", "--json", "--tag", self.job.marker)
        )
        return found

    # Stages ----------------------------------------------------------------------

    def capture(self) -> None:
        self.job.stage("CAPTURING", "Copying one consistent database snapshot and its files")
        remove_staged(self.payload)
        try:
            captured = capture_recovery(
                self.payload,
                self.data_root,
                self.plan,
                governed=self.scope == GOVERNED_SCOPE,
                meter=self.job,
                expected_bytes=self.estimate["capture_bytes"],
            )
        except BaseException:
            remove_staged(self.payload)
            raise
        if captured["status"] != VERIFIED[self.scope][0]:
            failures = captured["files"]["failures"]
            diagnostic(failed_dependencies=failures[:20], total_failed_dependencies=len(failures))
            raise BackupError(
                "MISSING_FILES",
                "Recovery is incomplete. Resolve missing original files before retrying.",
            )
        captured["destination"] = {
            **self.config.describe(self.volume_info),
            "key_recovery": "Owner attested separate password; password is not in this backup.",
        }
        write_json(self.payload / "recovery.json", captured)
        shutil.copyfile(self.payload / "recovery.json", self.manifest)
        self.job.save(
            captured={
                "scope": self.scope,
                "captured_at": captured["captured_at"],
                "manifest_sha256": file_sha256(self.manifest),
                "dump_bytes": (self.payload / "database.dump").stat().st_size,
                "payload_bytes": sum(
                    path.stat().st_size for path in self.payload.rglob("*") if path.is_file()
                ),
            }
        )

    def upload(self) -> None:
        self.job.stage("UPLOADING", "Compressing, encrypting and uploading")
        restic = self._restic_client()
        volume = self.volume_info
        if "upload_started" in self.job.checkpoint:
            # An interrupted attempt can leave finished packs that no index lists, or even a
            # finished snapshot. Reusing them is an optimisation, so a repository another
            # process holds is left alone.
            with contextlib.suppress(BackupError):
                restic.run("repair", "index")
        self.job.save(upload_started=True)
        existing = self.snapshots()
        if len(existing) == 1 and existing[0].get("summary"):
            summary = existing[0]["summary"]
        else:
            captured = self.job.checkpoint["captured"]["payload_bytes"]
            if volume:
                require_capacity(volume["free_bytes"], captured, volume["capacity_bytes"])
            summary = self.send(restic)
        self.job.save(uploaded={key: summary[key] for key in ("data_added", "data_added_packed")})
        # The snapshot now holds these files. Verification reads them back from there.
        remove_staged(self.payload)

    def send(self, restic: Restic) -> dict[str, Any]:
        with sent_bytes(self.config, restic) as (sent, environment):

            def report(event: dict[str, Any]) -> None:
                self.job.measure(
                    int(event.get("bytes_done", 0)),
                    self.job.checkpoint["captured"]["payload_bytes"],
                    estimated=True,  # Read by Restic; the last packs are still on their way.
                    uploaded=sent(),
                )

            read_concurrency = str(min(max(os.cpu_count() or 4, 2), 8))
            summary = restic.stream(
                "backup",
                "--json",
                "--compression",
                "auto",
                "--read-concurrency",
                read_concurrency,
                "--tag",
                "matchforge",
                "--tag",
                self.job.marker,
                str(self.payload),
                on_status=report,
                environment=environment,
            )
        if not summary.get("snapshot_id"):
            raise BackupError("INCOMPLETE", "Restic did not return a complete recovery point.")
        return summary

    def verify_upload(self) -> None:
        self.job.stage("VERIFYING", "Checking the repository structure and checksums")
        restic = self._restic_client()
        # Verify repository structure/indexes/trees; restore --verify checks every new pack.
        restic.run("check")
        snapshots = self.snapshots()
        if len(snapshots) != 1:
            raise BackupError("VERIFICATION_FAILED", "The uploaded snapshot cannot be found.")
        self.job.detail("Reading the whole backup back from the destination")

        def report(event: dict[str, Any]) -> None:
            self.job.measure(int(event.get("bytes_restored", 0)), event.get("total_bytes"))

        restic.stream(
            "restore",
            snapshots[0]["id"] + ":" + str(self.payload),
            "--json",
            "--target",
            str(self.read_back),
            "--verify",
            on_status=report,
        )
        self.job.save(read_back=True)

    def verify_restoration(self, captured: dict[str, Any]) -> dict[str, Any]:
        self.job.stage("RESTORING", "Testing recovery in an isolated database")
        clustered = self.scope != RECOVERABLE_ONLY
        try:
            restoration = self.job.checkpoint.get("restored")
            if restoration is None:
                isolated = self.restore_destination or self.job.root / "isolated-restore"
                if self.restore_destination is None:
                    remove_staged(isolated)
                restoration = verify_restore(
                    self.read_back,
                    isolated,
                    allow_recoverable=self.scope == RECOVERABLE_ONLY,
                    allow_governed=self.scope == GOVERNED_SCOPE,
                    meter=self.job,
                    restores=2 if clustered else 1,
                )
                if self.restore_destination is None:
                    # The encrypted capture retains the individual artifact outcomes.
                    restoration.pop("registered_artifact_readers", None)
                    remove_staged(isolated)
                self.job.save(restored=restoration)
            if clustered:
                if isinstance(restoration["global_role_restore"], str):
                    restoration["global_role_restore"] = verify_cluster_restore(
                        self.read_back, captured, self.job
                    )
                # A governed scope is restored as strictly as full recovery, but it still has
                # approved exclusions, so it never reports full recovery.
                restoration["full_recovery"] = self.scope == FULL_RECOVERY
                if self.restore_destination is not None:
                    write_json(self.restore_destination / "verification.json", restoration)
                self.job.save(restored=restoration)
        except (OSError, ValueError, psycopg.Error, subprocess.SubprocessError) as error:
            if connection_lost(error):
                raise
            diagnostic(private_failure_type=type(error).__name__, private_failure=str(error)[:2000])
            raise BackupError(
                "VERIFICATION_FAILED",
                "Encrypted read-back or isolated restoration failed. "
                "Previous recovery points are retained.",
            ) from error
        return dict(restoration)

    def finish(self, captured: dict[str, Any], restoration: dict[str, Any]) -> dict[str, Any]:
        t0 = time.monotonic()
        self.job.stage("FINALISING", "Recording the verified backup")
        # The restore result is saved, so this unencrypted copy has no further use.
        remove_staged(self.read_back)
        restic = self._restic_client()
        _, status, tag = VERIFIED[self.scope]
        snapshots = self.snapshots()
        if len(snapshots) == 1 and tag not in snapshots[0].get("tags", []):
            # Tagging rewrites the snapshot record, so its identity is read again.
            restic.run("tag", "--add", tag, snapshots[0]["id"])
            snapshots = self.snapshots()
        if len(snapshots) != 1 or tag not in snapshots[0].get("tags", []):
            raise BackupError(
                "VERIFICATION_FAILED", "Verified recovery point metadata could not be confirmed."
            )
        uploaded, sizes = self.job.checkpoint["uploaded"], self.job.checkpoint["captured"]
        plan, governed = self.plan, self.scope == GOVERNED_SCOPE
        drive = revalidate_destination(self.config, self.expected_device_id)
        return {
            "backup": True,
            "scope": self.scope,
            "destination": self.config.describe(drive or self.volume_info),
            "repository_id": self.config.repository_id,
            "volume_uuid": self.config.volume_uuid or None,
            "unavailable_sha256": plan["unavailable_sha256"] if plan else None,
            "governed_sha256": plan["governed_sha256"] if governed and plan else None,
            "excluded_dependencies": len(plan.get("excluded", [])) if plan else 0,
            "status": status,
            "verified": True,
            "verification_status": "VERIFIED",
            "full_recovery": plan is None,
            "unavailable_dependencies": len(plan["unavailable"]) if plan else 0,
            "verified_at": datetime.now(UTC).isoformat(),
            "captured_at": captured["captured_at"],
            "snapshot_lsn": captured.get("snapshot_lsn"),
            "postgres_version": captured["postgres_version"],
            "components": captured.get("components"),
            "capture_evidence": {
                "database": captured["database_identity"],
                "manifest_sha256": sizes["manifest_sha256"],
                "checksums": captured["checksums"],
            },
            "snapshot_id": snapshots[0]["id"],
            "repository_file_bytes": restic.stored_bytes(),
            "volume_free_space_change_bytes": (
                self.volume_before - drive["free_bytes"] if drive and self.volume_before else None
            ),
            "logical_bytes": sizes["payload_bytes"],
            "database_dump_bytes": sizes["dump_bytes"],
            "database_size_bytes": captured.get("database_size_bytes"),
            "dump_compress": captured.get("dump_compress", "0"),
            "data_added_bytes": uploaded["data_added"],
            "data_added_packed_bytes": uploaded["data_added_packed"],
            "capture_seconds": captured["duration_seconds"],
            "stage_timings": {
                **captured.get("stage_timings", {}),
                **self.stage_timings,
                "finalising": round(time.monotonic() - t0, 3),
            },
            "referenced_bytes": self.estimate["referenced_bytes"],
            "full_operating_restore_drill": restoration,
        }


REUSABLE = frozenset({"captured", "uploaded", "read_back", "restored"})


def connection_lost(error: Exception) -> bool:
    """Whether the database went away, rather than cancelling a query or rejecting work."""
    if not isinstance(error, psycopg.OperationalError):
        return False
    sqlstate = error.sqlstate or "08"
    return sqlstate.startswith("08") or sqlstate in ("57P01", "57P02", "57P03")


def diagnostic(**detail: Any) -> None:
    """Write private detail to the protected run log, never to the public result."""
    print(json.dumps({"status": "RECOVERY_DIAGNOSTIC", **detail}), file=sys.stderr)


@contextlib.contextmanager
def sent_bytes(
    config: BackupConfig, restic: Restic
) -> Iterator[tuple[Callable[[], int], dict[str, str]]]:
    """Bytes that reached the destination: relayed to the bucket, or written to the drive."""
    if config.store is not None:
        with UploadMeter(config.store.endpoint).running() as meter:
            yield lambda: meter.sent, meter.environment
        return
    before_free = shutil.disk_usage(config.mount).free
    latest, scanned = 0, time.monotonic()

    def written() -> int:
        nonlocal latest, scanned
        if time.monotonic() - scanned >= REPOSITORY_SCAN_SECONDS:
            with contextlib.suppress(OSError):
                latest = max(latest, before_free - shutil.disk_usage(config.mount).free)
            scanned = time.monotonic()
        return latest

    yield written, {}


# Cleanup and retention -----------------------------------------------------------


def remove_unverified_upload(config: BackupConfig, job: LocalJob) -> None:
    """Remove a stopped job's own unverified snapshot and unused packs. Nothing else."""
    restic, _ = destination(config)
    restic.run("unlock")
    tags = {tag for _, _, tag in VERIFIED.values()}
    found = json.loads(restic.run("snapshots", "--json", "--tag", job.marker))
    unverified = [item["id"] for item in found if not tags & set(item.get("tags", []))]
    if unverified:
        restic.run("forget", *unverified)
    restic.run("repair", "index")
    # Removes packs no snapshot uses and rewrites nothing.
    restic.run("prune", "--max-unused", "unlimited")


def remove_finished_staging(connection: psycopg.Connection[Any], job: JobControl) -> None:
    """Free the disk space of jobs that ended. Their retry captures again."""
    kept = {job.job_id}
    names = [entry.name for entry in job.root.parent.iterdir() if is_job_id(entry.name)]
    kept.update(
        row[0]
        for row in connection.execute(
            "SELECT job_id::text FROM football.backup_jobs WHERE job_id = ANY(%s::uuid[]) "
            "AND state NOT IN ('CANCELLED', 'FAILED', 'COMPLETED')",
            (names,),
        )
    )
    for name in names:
        if name not in kept:
            remove_staged(job.root.parent / name)
            (job.root.parent / f"{name}.lock").unlink(missing_ok=True)


def is_job_id(name: str) -> bool:
    try:
        return str(UUID(name)) == name
    except ValueError:
        return False


def apply_retention(config: BackupConfig, job: JobControl) -> None:
    """Delete backups the saved policy no longer keeps, each recorded before it is removed.

    Runs only after the current backup verified. Only snapshots recorded by a completed
    job in this repository can be deleted, so release recovery points never are.
    """
    with job.connect() as connection:
        row = connection.execute("SELECT retention FROM football.backup_settings").fetchone()
        if row is None or row[0] is None or row[0].get("enabled") is not True:
            return
        policy = row[0]
        job.detail("Removing backups the retention policy no longer keeps")
        expired = connection.execute(
            "UPDATE football.backup_jobs j SET expired_at = clock_timestamp() "
            "FROM football.backup_retention_plan(%s, %s, %s, %s, %s) p "
            "WHERE p.job_id = j.job_id AND NOT p.keep AND NOT j.protected "
            "AND j.expired_at IS NULL RETURNING j.job_id, j.snapshot_id",
            (
                config.repository_id,
                *(
                    policy[key]
                    for key in ("keep_last", "keep_daily", "keep_weekly", "keep_monthly")
                ),
            ),
        ).fetchall()
        for job_id, snapshot_id in expired:
            connection.execute(
                "INSERT INTO football.backup_events(job_id, kind, actor, detail) "
                "VALUES (%s, 'RETENTION_EXPIRED', 'retention', %s)",
                (job_id, json.dumps({"snapshot_id": snapshot_id, "policy": policy})),
            )
        removed = forget_expired(config, connection)
        connection.execute(
            "UPDATE football.backup_settings SET last_cleanup = %s",
            (
                json.dumps(
                    {"at": datetime.now(UTC).isoformat(), "state": "COMPLETED", "removed": removed}
                ),
            ),
        )


def forget_expired(config: BackupConfig, connection: psycopg.Connection[Any]) -> int:
    """Delete every expired snapshot still present, including any an earlier run missed."""
    restic, _ = destination(config)
    snapshots = json.loads(restic.run("snapshots", "--json"))
    present = {item["id"] for item in snapshots}
    latest_verified_row = connection.execute(
        "SELECT snapshot_id FROM football.backup_jobs "
        "WHERE state = 'COMPLETED' AND expired_at IS NULL AND repository_id = %s "
        "ORDER BY finished_at DESC LIMIT 1",
        (config.repository_id,),
    ).fetchone()
    protected_ids = (
        {latest_verified_row[0]} if latest_verified_row and latest_verified_row[0] else set()
    )
    expired = sorted(
        (
            present
            & {
                row[0]
                for row in connection.execute(
                    "SELECT snapshot_id FROM football.backup_jobs "
                    "WHERE expired_at IS NOT NULL AND NOT protected AND repository_id = %s",
                    (config.repository_id,),
                )
            }
        )
        - protected_ids
    )
    if expired:
        restic.run("forget", *expired)
        restic.run("prune", "--max-unused", "10%")
    return len(expired)
