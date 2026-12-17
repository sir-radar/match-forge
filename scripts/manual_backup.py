"""Run, preview or clean up one encrypted database backup.

The Admin page and its schedule run ``--admin`` jobs, whose state is durable and can be
paused. The command line runs the same pipeline without a job.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from scripts.backup_destination import (
    TRANSIENT,
    BackupConfig,
    BackupError,
    destination,
    discover_external_drives,
    require_capacity,
)
from scripts.backup_job import STAGING, JobControl, JobInterrupted, LocalJob, remove_staged
from scripts.backup_pipeline import (
    FULL_RECOVERY,
    RECOVERABLE_ONLY,
    Pipeline,
    apply_retention,
    connection_lost,
    diagnostic,
    remove_finished_staging,
    remove_unverified_upload,
)
from scripts.backup_recovery import (
    dump_compression_mode,
    estimate_database_dump_bytes,
    recovery_estimate,
)
from scripts.capture_architecture_v2_baseline import ROOT
from scripts.recovery_files import RecoveryReferenceError
from scripts.recovery_scope import GOVERNED_SCOPE, load_plan, validate_governed

SCOPED = (RECOVERABLE_ONLY, GOVERNED_SCOPE)


def governed_plan(path: Path) -> dict[str, Any]:
    plan = load_plan(path)
    validate_governed(plan)
    return plan


def admin_policy() -> tuple[str, dict[str, Any] | None]:
    scope = os.environ.get("MATCHFORGE_BACKUP_SCOPE", FULL_RECOVERY)
    if scope not in (FULL_RECOVERY, *SCOPED):
        raise BackupError("UNCONFIGURED", "Configure a valid backup recovery policy.")
    inventory_path = os.environ.get("MATCHFORGE_BACKUP_RECOVERABLE_INVENTORY")
    try:
        plan = load_plan(Path(inventory_path)) if inventory_path else None
        if scope == GOVERNED_SCOPE and plan is not None:
            validate_governed(plan)
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise BackupError("UNCONFIGURED", "The protected recovery inventory is invalid.") from error
    if scope in SCOPED and plan is None:
        raise BackupError("UNCONFIGURED", "Configure the owner-reviewed recovery inventory first.")
    return scope, plan


def policy_details(scope: str, plan: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "scope": scope,
        "known_unavailable_dependencies": len(plan["unavailable"]) if plan else None,
        "unavailable_sha256": plan["unavailable_sha256"] if plan else None,
        "excluded_dependencies": len(plan.get("excluded", [])) if plan else None,
        "governed_sha256": plan["governed_sha256"] if plan and scope == GOVERNED_SCOPE else None,
    }


def preview(
    config: BackupConfig,
    recovery_plan: dict[str, Any] | None = None,
    *,
    use_reviewed_estimate: bool = False,
    governed: bool = False,
) -> dict[str, Any]:
    _, volume = destination(config)
    estimate: dict[str, Any] = recovery_estimate(
        data_root(), recovery_plan, use_reviewed_estimate=use_reviewed_estimate, governed=governed
    )
    preflight_unavail = estimate.pop("preflight_unavailable", 0)
    preflight_unavail_sha = estimate.pop("preflight_unavailable_sha256", None)
    preflight_excl_sha = estimate.pop("preflight_excluded_sha256", None)
    if (
        recovery_plan is not None
        and use_reviewed_estimate
        and (
            preflight_unavail > 0
            or preflight_unavail_sha != recovery_plan["unavailable_sha256"]
            or preflight_excl_sha != recovery_plan.get("excluded_sha256")
        )
    ):
        raise BackupError(
            "MISSING_FILES",
            "Registered dependencies changed since the reviewed recovery inventory was "
            "created. Resolve missing files and refresh the governed recovery inventory.",
        )
    database, files = database_estimate(estimate), estimate["referenced_bytes"]
    estimate["capture_bytes"] = database["dump_bytes"] + files
    low_space = False
    if volume:
        low_space = require_capacity(
            volume["free_bytes"], estimate["capture_bytes"], volume["capacity_bytes"]
        )
    # The largest moment is the test restore: the files read back, two more copies of the
    # registered files, and the test database.
    local = estimate["capture_bytes"] + 2 * files + database["database_bytes"]
    internal = shutil.disk_usage(ROOT)
    low_space = require_capacity(internal.free, local, internal.total) or low_space
    return {
        "state": "READY",
        "message": (
            "Preflight passed with less than the recommended 20% free-space headroom. "
            "Review capacity before confirming."
            if low_space
            else "Preflight passed. Snapshot checksums will be verified during capture."
        ),
        "destination": config.describe(volume),
        "drive": volume or None,
        "detected_drives": discover_external_drives(config.volume_uuid)
        if config.store is None
        else [],
        **estimate,
        "working_bytes": local,
    }


def data_root() -> Path:
    return Path(os.environ.get("FOOTBALL_DATA_ROOT", str(ROOT / ".local/football-data")))


def database_estimate(estimate: dict[str, Any]) -> dict[str, Any]:
    """Predict dump size from matching history or catalog TOAST/bytea stats."""
    compress_mode = dump_compression_mode()
    fallback_db_bytes = estimate["estimated_staging_bytes"] - estimate["referenced_bytes"]
    measured_dump = 0
    measured_db = 0
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as connection:
        catalog = estimate_database_dump_bytes(connection, compress_mode)
        row = connection.execute("SELECT to_regclass('football.backup_jobs')").fetchone()
        if row is not None and row[0] is not None:
            hist = connection.execute(
                "SELECT (summary->>'database_dump_bytes')::bigint, "
                "(summary->>'database_size_bytes')::bigint, "
                "coalesce(summary->>'dump_compress', '0') "
                "FROM football.backup_jobs "
                "WHERE state = 'COMPLETED' AND (summary->>'database_dump_bytes') IS NOT NULL "
                "ORDER BY finished_at DESC LIMIT 10"
            ).fetchall()
            for dump_sz, db_sz, mode in hist:
                if mode == compress_mode and dump_sz and dump_sz > 0:
                    measured_dump = int(dump_sz)
                    measured_db = int(db_sz) if db_sz and db_sz > 0 else 0
                    break
    db_bytes = max(catalog["database_bytes"], fallback_db_bytes)
    if measured_dump > 0:
        scale = (db_bytes / measured_db) if measured_db > 0 else 1.0
        dump_bytes = max(int(measured_dump * max(scale, 1.0)), catalog["low_bytes"])
    else:
        dump_bytes = catalog["estimated_bytes"]
    return {
        "database_bytes": db_bytes,
        "dump_bytes": dump_bytes,
        "dump_low_bytes": catalog["low_bytes"],
        "dump_high_bytes": catalog["high_bytes"],
        "dump_compress": compress_mode,
    }


def _backup_nice() -> int:
    raw = os.environ.get("MATCHFORGE_BACKUP_NICE", "5").strip()
    try:
        return max(0, min(int(raw), 19))
    except ValueError:
        return 5


def run_pipeline(
    config: BackupConfig,
    plan: dict[str, Any] | None,
    job: LocalJob,
    *,
    governed: bool,
    restore_destination: Path | None = None,
) -> dict[str, Any]:
    job.detail("Verifying external drive and volume identity")
    estimate = preview(
        config,
        plan,
        use_reviewed_estimate=plan is not None,
        governed=governed,
    )
    job.detail("Checking backup scope and working space")
    scope = GOVERNED_SCOPE if governed else RECOVERABLE_ONLY if plan else FULL_RECOVERY
    return Pipeline(config, job, scope, plan, data_root(), estimate, restore_destination).run()


def cli_backup(
    config: BackupConfig,
    plan: dict[str, Any] | None,
    restore_destination: Path | None,
    *,
    governed: bool,
) -> dict[str, Any]:
    if restore_destination is None:
        raise BackupError(
            "INCOMPLETE", "Command-line execution requires an isolated restore destination."
        )
    STAGING.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="manual-", dir=STAGING) as temporary:
        return run_pipeline(
            config,
            plan,
            LocalJob(Path(temporary)),
            governed=governed,
            restore_destination=restore_destination,
        )


def admin_action(args: argparse.Namespace, details: dict[str, Any]) -> dict[str, Any]:
    if args.action == "cleanup":
        return clean_up(args.job)
    if args.action == "run":
        return admin_run(args, details)
    scope, inventory = admin_policy()
    details.update(policy_details(scope, inventory))
    config = BackupConfig.selected()
    details["destination"] = config.describe()
    if config.store is None:
        details["detected_drives"] = discover_external_drives(config.volume_uuid)
    if args.action == "check":
        return check_destination(config)
    plan = admin_plan(scope, inventory)
    return preview(config, plan, use_reviewed_estimate=True, governed=scope == GOVERNED_SCOPE)


def admin_plan(scope: str, inventory: dict[str, Any] | None) -> dict[str, Any] | None:
    if scope == FULL_RECOVERY and inventory and inventory["unavailable"]:
        raise BackupError(
            "MISSING_FILES", "Full recovery is blocked by the declared unavailable dependencies."
        )
    return inventory if scope in SCOPED else None


def admin_run(args: argparse.Namespace, details: dict[str, Any]) -> dict[str, Any]:
    run_id = os.environ.get("MATCHFORGE_SYNC_RUN_ID")
    if not run_id:
        raise BackupError("INCOMPLETE", "Admin backup jobs require a confirmed policy.")
    os.nice(_backup_nice())
    with JobControl(os.environ["DATABASE_URL"], run_id) as job, failed_stage(job, details):
        scope, inventory = admin_policy()
        details.update(policy_details(scope, inventory))
        plan, governed = admin_plan(scope, inventory), scope == GOVERNED_SCOPE
        if (args.scope, args.unavailable_sha256, args.governed_sha256) != (
            scope,
            plan["unavailable_sha256"] if plan else None,
            plan["governed_sha256"] if governed and plan else None,
        ):
            raise BackupError(
                "SCOPE_CHANGED", "The recovery scope changed. Start a new backup and confirm it."
            )
        config = BackupConfig.selected()
        with job.connect() as connection:
            connection.execute(
                "UPDATE football.backup_jobs SET destination = %s, repository_id = %s "
                "WHERE job_id = %s AND current_run_id = %s",
                (
                    json.dumps(config.describe(destination(config)[1])),
                    config.repository_id,
                    job.job_id,
                    run_id,
                ),
            )
            remove_finished_staging(connection, job)
        result = run_pipeline(config, plan, job, governed=governed)
        try:
            apply_retention(config, job)
        except (OSError, ValueError, psycopg.Error) as error:
            # The new backup is verified either way. The next one tries the cleanup again.
            diagnostic(private_failure_type=type(error).__name__, private_failure=str(error)[:2000])
            job.event("RETENTION_FAILED", code=getattr(error, "code", "FAILED"))
        return result


@contextmanager
def failed_stage(job: JobControl, details: dict[str, Any]) -> Iterator[None]:
    """Name the stage a failed or stopped attempt reached."""
    try:
        yield
    except BaseException:
        details["stage"] = job.current_stage
        raise


def clean_up(job_id: str) -> dict[str, Any]:
    """Remove what a cancelled or failed job left, never touching an active job. Safe to repeat."""
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as connection:
        row = connection.execute(
            "SELECT checkpoint FROM football.backup_jobs WHERE job_id = %s "
            "AND state IN ('CANCELLING', 'CANCELLED', 'FAILED') AND (state = 'FAILED' "
            "OR current_run_id IS NULL)",
            (job_id,),
        ).fetchone()
    if row is None:
        raise BackupError("INCOMPLETE", "Only a stopped backup can be cleaned up.")
    job = LocalJob(STAGING / job_id)
    job.marker = "matchforge-run:" + job_id.replace("-", "")
    job.checkpoint = dict(row[0])
    STAGING.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = STAGING / f"{job_id}.lock"
    with lock_path.open("a") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError(
                "INCOMPLETE", "The backup process is still releasing its staging files."
            ) from None
        remove_staged(job.root)
        if "upload_started" in job.checkpoint:
            remove_unverified_upload(BackupConfig.selected(), job)
    lock_path.unlink(missing_ok=True)
    return {"state": "CLEANED", "message": "Temporary files and unfinished uploads were removed."}


def check_destination(config: BackupConfig) -> dict[str, Any]:
    """Prove the destination can be read and written: listing takes and releases a lock."""
    restic, volume = destination(config)
    snapshots = json.loads(restic.run("snapshots", "--json", "--latest", "1", timeout=120))
    return {
        "state": "READY",
        "message": "The destination accepted a read, a write and a delete.",
        "checked_at": datetime.now(UTC).isoformat(),
        "destination": config.describe(volume),
        "drive": volume or None,
        "detected_drives": discover_external_drives(config.volume_uuid)
        if config.store is None
        else [],
        "has_backups": bool(snapshots),
        "encryption": "AES-256, encrypted before upload",
    }


def backup_status(config: BackupConfig) -> dict[str, Any]:
    restic, volume = destination(config)
    return {
        "state": "READY",
        "message": "Enrolled encrypted repository is available.",
        "destination": config.describe(volume),
        "drive": volume or None,
        "detected_drives": discover_external_drives(config.volume_uuid)
        if config.store is None
        else [],
        "repository_unlocked": not restic.run("list", "locks").strip(),
    }


def cli_action(args: argparse.Namespace) -> dict[str, Any]:
    if os.environ.get("MATCHFORGE_SYNC_RUN_ID"):
        raise BackupError("INCOMPLETE", "Admin backup jobs require a confirmed policy.")
    if args.governed and not args.recoverable_inventory:
        raise BackupError("UNCONFIGURED", "A governed scope needs --recoverable-inventory.")
    load = governed_plan if args.governed else load_plan
    try:
        plan = load(args.recoverable_inventory) if args.recoverable_inventory else None
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise BackupError("UNCONFIGURED", "The protected recovery inventory is invalid.") from error
    config = BackupConfig.selected()
    if args.action == "status":
        return backup_status(config)
    if args.action == "preview":
        return preview(config, plan, governed=args.governed)
    os.nice(_backup_nice())
    return cli_backup(config, plan, args.restore_destination, governed=args.governed)


STOPPED = {
    "PAUSING": ("PAUSED", "The backup paused at its last saved checkpoint."),
    "CANCELLING": ("CANCELLED", "The backup was cancelled."),
    "TERMINATED": ("INTERRUPTED", "The service restarted. The backup continues by itself."),
    "LOST": ("INTERRUPTED", "Another attempt took over this backup."),
}


def failure(code: str, message: str) -> dict[str, Any]:
    return {
        "backup": True,
        "status": "FAILED",
        "state": code,
        "message": message,
        "retryable": code in TRANSIENT,
    }


def outcome(args: argparse.Namespace, details: dict[str, Any]) -> dict[str, Any]:
    """The public result. The protected run log keeps the private cause."""
    try:
        return admin_action(args, details) if args.admin else cli_action(args)
    except JobInterrupted as stop:
        return failure(*STOPPED[stop.reason])
    except BackupError as error:
        return failure(error.code, str(error))
    except RecoveryReferenceError as error:
        diagnostic(private_dependency_detail=str(error))
        return failure(
            "INCOMPLETE",
            "Registered file dependencies conflict or are invalid. "
            "Review the protected attempt log or local capture report before retrying; "
            "no complete backup was recorded.",
        )
    except (OSError, ValueError, psycopg.Error, subprocess.SubprocessError, RuntimeError) as error:
        diagnostic(
            private_failure_type=type(error).__name__, private_failure_detail=str(error)[:2000]
        )
        if connection_lost(error):
            return failure(
                "DATABASE_UNAVAILABLE", "The database connection was lost. No backup was changed."
            )
        return failure(
            "MISSING_FILES" if isinstance(error, FileNotFoundError) else "SNAPSHOT_FAILED",
            "Backup preflight or verification failed. Check original files, "
            "local storage and database access; no previous verified recovery point was changed.",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "check", "preview", "run", "cleanup"))
    parser.add_argument("--admin", action="store_true")
    parser.add_argument("--job", help="Admin job to clean up")
    parser.add_argument("--scope", choices=(FULL_RECOVERY, *SCOPED))
    parser.add_argument("--unavailable-sha256")
    parser.add_argument("--governed-sha256")
    parser.add_argument(
        "--governed",
        action="store_true",
        help="command line: capture the reviewed governed scope (VERIFIED_GOVERNED_SCOPE)",
    )
    parser.add_argument("--recoverable-inventory", type=Path)
    parser.add_argument("--restore-destination", type=Path)
    args = parser.parse_args()
    if args.action in ("check", "cleanup") and not args.admin:
        parser.error(f"{args.action} is an Admin action")
    details: dict[str, Any] = {}
    result = outcome(args, details)
    print(json.dumps({**details, **result}))
    if args.action in ("run", "cleanup") and result.get("status") == "FAILED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
