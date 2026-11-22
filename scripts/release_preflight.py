"""Read-only release gate. Never start a backup, restore, migration or deployment."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import psycopg
from psycopg.rows import dict_row

from scripts.backup_destination import BackupConfig, BackupError, Restic, destination
from scripts.backup_recovery import require_compose_database
from scripts.foundation_release import QUERIES, release_truth
from scripts.manual_backup import admin_policy, policy_details
from scripts.release_risk import classify, migration_checksums

ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"[0-9a-f]{64}")
SCOPES = {
    "FULL_RECOVERY": ("VERIFIED", "PASS", "matchforge-verified"),
    "GOVERNED_SCOPE": (
        "VERIFIED_GOVERNED_SCOPE",
        "PASS_GOVERNED_SCOPE",
        "matchforge-governed-verified",
    ),
    "RECOVERABLE_ONLY": (
        "VERIFIED_RECOVERABLE",
        "PASS_RECOVERABLE",
        "matchforge-recoverable-verified",
    ),
}
# A sync run counts only while its worker lease is live. The API heartbeats
# running work and can finish a run only within syncRunLease (2 minutes,
# go/api/internal/app/admin_sync.go), so an older QUEUED or RUNNING row is an
# orphan of a worker that died. A process that is still writing holds a
# transaction, which the pg_stat_activity check below still sees (#441).
BLOCKING_WORK = """
SELECT EXISTS (SELECT FROM football.work_items
               WHERE state='RUNNING' AND lease_until > statement_timestamp())
 OR EXISTS (SELECT FROM football.storage_operations WHERE state IN ('PENDING','RUNNING'))
 OR EXISTS (SELECT FROM football.storage_lifecycle_resources WHERE state='DELETING')
 OR EXISTS (SELECT FROM football.product_sync_runs WHERE status IN ('QUEUED','RUNNING')
            AND COALESCE(heartbeat_at, requested_at)
                >= statement_timestamp() - interval '2 minutes')
 OR EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database()
            AND pid<>pg_backend_pid() AND backend_type='client backend'
            AND (backend_xid IS NOT NULL OR (state IS NOT NULL AND query IS NULL)))
 OR EXISTS (SELECT FROM pg_locks WHERE pid IS DISTINCT FROM pg_backend_pid()
            AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
            AND (mode='AccessExclusiveLock' OR relation='public.goose_db_version'::regclass)
            AND mode <> 'AccessShareLock') AS busy
"""


def timestamp(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError("timestamps must include a UTC offset")
    return at


def evidence(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON evidence object")
    return value, hashlib.sha256(raw).hexdigest()


def required_positive(policy: dict[str, Any], name: str) -> int:
    value = policy[name]
    if type(value) is not int or value < 1:
        raise ValueError(f"policy requires a positive {name}")
    return value


def valid_history(
    point: dict[str, Any],
    scope: dict[str, Any],
    config: BackupConfig,
    now: datetime,
    database: dict[str, Any] | None = None,
) -> bool:
    try:
        summary, parameters = point["summary"], point["parameters"]
        restore = summary["full_operating_restore_drill"]
        selected = summary["scope"]
        status, passed, _ = SCOPES[selected]
        full = selected == "FULL_RECOVERY"
        if (selected, selected) != (scope["scope"], parameters["scope"]):
            return False
        assertions = (
            summary["status"] == status,
            summary["verified"] is True,
            summary["full_recovery"] is full,
            restore["status"] == passed,
            restore["database_isolated"] is True,
            (
                timestamp(summary["captured_at"])
                <= timestamp(restore["verified_at"])
                <= timestamp(summary["verified_at"])
            ),
            restore["full_recovery"] is full,
            summary["repository_id"] == config.repository_id,
            summary["volume_uuid"] == config.volume_uuid,
            bool(DIGEST.fullmatch(summary["snapshot_id"])),
            timestamp(summary["captured_at"]) <= timestamp(summary["verified_at"]) <= now,
        )
        if not all(assertions):
            return False
        if selected != "RECOVERABLE_ONLY" and restore["global_role_restore"]["status"] != "PASS":
            return False
        return scope_matches(selected, scope, summary, restore) and (
            "capture_evidence" not in summary
            or valid_capture(summary["capture_evidence"], database)
        )
    except (KeyError, TypeError, ValueError):
        return False


def valid_capture(capture: dict[str, Any], database: dict[str, Any] | None) -> bool:
    checksums = capture["checksums"]
    expected = {"database.dump", "globals.sql", "application.tar", "recovery-files.json"}
    return (
        bool(DIGEST.fullmatch(capture["manifest_sha256"]))
        and checksums.keys() == expected
        and all(DIGEST.fullmatch(value) for value in checksums.values())
        and (database is None or capture["database"] == database_identity(database))
    )


def database_identity(database: dict[str, Any]) -> dict[str, Any]:
    return {key: database[key] for key in ("name", "oid", "system_identifier")}


def scope_matches(
    selected: str, scope: dict[str, Any], summary: dict[str, Any], restore: dict[str, Any]
) -> bool:
    gaps = scope["known_unavailable_dependencies"] if selected == "RECOVERABLE_ONLY" else 0
    if (summary["unavailable_dependencies"], restore["unavailable_dependencies"]) != (gaps, gaps):
        return False
    if summary.get("unavailable_sha256") != scope["unavailable_sha256"]:
        return False
    if selected == "GOVERNED_SCOPE":
        return all(
            summary[key] == restore[key] == scope[key]
            for key in ("governed_sha256", "excluded_dependencies")
        )
    return True


def database_free_bytes(data_directory: str) -> int:
    result = subprocess.run(
        [str(ROOT / "scripts/compose.sh"), "exec", "-T", "postgres", "df", "-Pk", data_directory],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=8,
    )
    return int(result.stdout.splitlines()[-1].split()[3]) * 1024


def observe_database() -> dict[str, Any]:
    with psycopg.connect(
        os.environ["DATABASE_URL"],
        row_factory=dict_row,
        connect_timeout=5,
        options=(
            "-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000"
        ),
        application_name="matchforge-release-preflight",
    ) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        identity = conn.execute("""
            SELECT current_database() AS name, d.oid::bigint AS oid,
                   c.system_identifier::text, pg_is_in_recovery() AS standby,
                   current_setting('archive_mode') AS archive_mode,
                   current_setting('data_directory') AS data_directory
            FROM pg_control_system() c, pg_database d WHERE d.datname=current_database()
        """).fetchone()
        if identity is None:
            raise ValueError("database identity is unavailable")
        # Use a tuple row here because the existing dump transport check expects one.
        with conn.cursor(row_factory=psycopg.rows.tuple_row) as cursor:
            require_compose_database(cursor, identity["name"])
        identity["free_bytes"] = database_free_bytes(identity.pop("data_directory"))
        identity["applied"] = [
            row["version_id"]
            for row in conn.execute(QUERIES["migrations"]).fetchall()
            if row["version_id"] != 0
        ]
        blocker = conn.execute(BLOCKING_WORK).fetchone()
        identity["busy"] = blocker is None or blocker["busy"]
        identity["points"] = conn.execute("""
            SELECT run_id::text, parameters, summary FROM football.product_sync_runs
            WHERE sync_type='MANUAL_BACKUP' AND status='SUCCEEDED' AND summary->>'verified'='true'
            ORDER BY finished_at DESC,run_id DESC
        """).fetchall()
        conn.rollback()
    return identity


def point_report(point: dict[str, Any], now: datetime) -> dict[str, Any]:
    summary = point["summary"]
    restore = summary["full_operating_restore_drill"]
    return {
        **{
            key: summary[key]
            for key in (
                "snapshot_id",
                "scope",
                "status",
                "full_recovery",
                "captured_at",
                "verified_at",
                "unavailable_dependencies",
            )
        },
        "excluded_dependencies": summary.get("excluded_dependencies", 0),
        "capture_age_seconds": int((now - timestamp(summary["captured_at"])).total_seconds()),
        "restore_status": restore["status"],
        "restore_database_isolated": True,
        "database_restore_seconds": restore.get("duration_seconds"),
        "restore_verified_at": restore.get("verified_at"),
        "evidence": f"product_sync_runs:{point['run_id']}",
        "integrity": "VERIFIED_AT_CAPTURE_AND_ISOLATED_RESTORE",
    }


def compatible(review: dict[str, Any], classification: dict[str, Any], applied: list[int]) -> bool:
    return all(
        (
            review.get("deployed_sha") == classification["deployed_sha"],
            review.get("candidate_sha") == classification["candidate_sha"],
            review.get("schema_before") == applied,
            review.get("schema_after") == applied + classification["added_migrations"],
            review.get("previous_build_on_expanded_schema") == "PASS",
            review.get("candidate_build_on_expanded_schema") == "PASS",
            bool(review.get("reference")),
        )
    )


def specific_decision(
    record: dict[str, Any], classification: dict[str, Any], database: dict[str, Any]
) -> bool:
    return all(
        (
            record.get("deployed_sha") == classification["deployed_sha"],
            record.get("candidate_sha") == classification["candidate_sha"],
            record.get("database") == database_identity(database),
            record.get("applied_migrations") == database["applied"],
            isinstance(record.get("reference"), str) and bool(record["reference"].strip()),
        )
    )


def outcome(report: dict[str, Any], state: str, reason: str, action: str) -> dict[str, Any]:
    report.update(decision=state, reasons=[reason], required_actions=[action])
    return report


def high_risk_decision(
    report: dict[str, Any], plan: dict[str, Any], owner: dict[str, Any], now: datetime
) -> dict[str, Any]:
    risk, database, point = (
        report[key] for key in ("classification", "database", "recovery_point")
    )
    valid = (
        point
        and specific_decision(plan, risk, database)
        and plan.get("snapshot_id") == point["snapshot_id"]
        and timestamp(plan["protected_since"]) <= timestamp(point["captured_at"])
        and now <= timestamp(plan["expires_at"])
        and plan.get("nonrelease_writes_fenced") is True
    )
    if not valid:
        return outcome(
            report,
            "VERIFIED_PRECHANGE_BACKUP_REQUIRED",
            "No verified recovery point is bound to the current protected release window.",
            "Request approval for any extra backup; fence writes and verify the point.",
        )
    if not specific_decision(owner, risk, database) or (
        owner.get("operation") != "DEPLOY_HIGH_RISK_RELEASE"
        or owner.get("snapshot_id") != point["snapshot_id"]
        or now > timestamp(owner["expires_at"])
    ):
        return outcome(
            report,
            "OWNER_APPROVAL_REQUIRED",
            "High-risk rollout needs explicit approval.",
            "Record the owner decision for this release, database and snapshot.",
        )
    return outcome(
        report,
        "READY_NO_NEW_BACKUP",
        "Authorized pre-change point is verified.",
        "Recheck under the existing deployment and shared-work controls.",
    )


def reuse_decision(
    report: dict[str, Any],
    policy: dict[str, Any],
    compatibility: dict[str, Any],
    window: dict[str, Any],
    owner: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    risk = report["classification"]["risk"]
    point = report["recovery_point"]
    available = report["destination"] == "AVAILABLE"
    if risk in {"MODERATE", "HIGH"} and not compatible(
        compatibility, report["classification"], report["database"]["applied"]
    ):
        return outcome(
            report,
            "BLOCKED",
            "Release compatibility was not rehearsed for these commits.",
            "Rehearse the migration and both application versions against isolated data.",
        )
    if not point or point["capture_age_seconds"] > required_positive(
        policy, "max_capture_age_seconds"
    ):
        if risk == "HIGH":
            return outcome(
                report,
                "VERIFIED_PRECHANGE_BACKUP_REQUIRED",
                "No recovery point meets the approved capture age for this release.",
                "Request approval for any extra backup and verify the pre-change point.",
            )
        return outcome(
            report,
            "BLOCKED",
            "No eligible recovery point within the approved capture age.",
            "Verify an applicable recovery point using the approved backup workflow.",
        )
    if risk == "HIGH" and available:
        return high_risk_decision(report, window, owner, now)
    if not available:
        if (
            report["destination"] == "DISCONNECTED"
            and risk == "LOW"
            and (policy.get("allow_disconnected_low_risk") is True)
        ):
            return outcome(
                report,
                "READY_WITH_WARNINGS",
                "Historically verified recovery point; destination is disconnected.",
                "Keep the enrolled drive and independent recovery key accessible.",
            )
        return outcome(
            report,
            "BLOCKED",
            "The verified recovery point is not accessible now.",
            "Connect and authenticate the enrolled repository and check the snapshot.",
        )
    return outcome(
        report,
        "READY_NO_NEW_BACKUP",
        "The existing verified recovery point is eligible.",
        "Follow the existing operating release approval procedure.",
    )


def destination_state(config: BackupConfig, summary: dict[str, Any] | None) -> str:
    try:
        restic, _ = destination(config, read_only=True)
        if restic.run("--no-lock", "list", "locks", timeout=15).strip():
            return "REPOSITORY_BUSY"
        if summary is not None and not snapshot_current(restic, summary):
            return "SNAPSHOT_UNVERIFIED"
        return "AVAILABLE"
    except BackupError as error:
        return error.code


def snapshot_current(restic: Restic, point: dict[str, Any]) -> bool:
    tag = SCOPES[point["scope"]][2]
    snapshots = json.loads(
        restic.run("--no-lock", "snapshots", "--json", point["snapshot_id"], timeout=15)
    )
    if not (
        len(snapshots) == 1
        and snapshots[0]["id"] == point["snapshot_id"]
        and tag in snapshots[0].get("tags", [])
    ):
        return False
    capture = point.get("capture_evidence")
    if capture is None:
        # Existing worker receipts sealed the payload and its isolated verification.
        return True
    paths = snapshots[0].get("paths", [])
    if len(paths) != 1 or not PurePosixPath(paths[0]).is_absolute():
        return False
    manifest = restic.run(
        "--no-lock",
        "dump",
        point["snapshot_id"],
        str(PurePosixPath(paths[0]) / "recovery.json"),
        timeout=15,
    )
    expected = str(capture["manifest_sha256"])
    return hashlib.sha256(manifest.encode()).hexdigest() == expected


def validate_operating(
    database: dict[str, Any], expected: dict[str, Any], migrations: dict[int, str]
) -> str | None:
    if database["standby"] or expected != database_identity(database):
        return "Primary database identity differs from the approved release policy."
    if database["applied"] != sorted(migrations):
        return "Applied Goose versions differ from the deployed commit."
    if database["busy"]:
        return "Migration, backup, cleanup or other mutating work may be active."
    if database["archive_mode"] != "off":
        return "Archive mode is active; no continuous physical recovery evidence was verified."
    return None


def read_build(port: int) -> dict[str, Any]:
    # No proxy or redirects; this endpoint must identify the local operating API.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(f"http://127.0.0.1:{port}/version", timeout=5) as response:
        version = json.loads(response.read(8192))
    if not isinstance(version, dict):
        raise ValueError("expected a version record")
    return version


def preflight(args: argparse.Namespace, report: dict[str, Any], now: datetime) -> dict[str, Any]:
    policy, digest = evidence(args.policy)
    storage, storage_digest = evidence(Path(os.environ["MATCHFORGE_STORAGE_POLICY"]))
    policy["reserve_bytes"] = max(
        required_positive(policy, "reserve_bytes"), required_positive(storage, "reserve_bytes")
    )
    report["evidence"] = {
        "policy_sha256": digest,
        "policy_reference": policy["approval_reference"],
        "storage_policy_sha256": storage_digest,
    }
    reference = policy["approval_reference"]
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError("policy approval is missing")
    release_evidence: dict[str, Any] = {}
    for name in ("review", "compatibility", "window", "owner"):
        path = getattr(args, name)
        release_evidence[name] = {}
        if path:
            release_evidence[name], report["evidence"][f"{name}_sha256"] = evidence(path)
    deployed = read_build(args.api_port)
    risk = classify(
        ROOT,
        deployed.get("code_commit_sha", ""),
        args.candidate,
        release_evidence["review"] if args.review else None,
    )
    report["classification"] = risk
    if (
        risk["risk"] == "UNKNOWN"
        or release_truth(deployed, risk["deployed_sha"]) != "MATCHING_CLEAN_BUILD"
    ):
        return outcome(
            report,
            "BLOCKED",
            "The deployed build or release effects are unverified.",
            "Identify the clean deployed build and review the exact release diff.",
        )
    database = observe_database()
    points = database.pop("points")
    report["database"] = database
    if issue := validate_operating(
        database, policy["database"], migration_checksums(ROOT, risk["deployed_sha"])
    ):
        return outcome(report, "BLOCKED", issue, "Resolve operating state and run preflight again.")
    return qualify_recovery(report, policy, points, release_evidence, now)


def qualify_recovery(
    report: dict[str, Any],
    policy: dict[str, Any],
    points: list[dict[str, Any]],
    release_evidence: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    selected, plan = admin_policy()
    allowed = policy["allowed_scopes"]
    if not isinstance(allowed, list) or selected not in allowed:
        return outcome(
            report,
            "BLOCKED",
            "Configured recovery scope is not approved for release reuse.",
            "Use a recovery point within the approved scope.",
        )
    data_root = Path(os.environ["FOOTBALL_DATA_ROOT"])
    free = min(shutil.disk_usage(data_root).free, shutil.disk_usage(ROOT).free)
    report["storage"] = {
        "host_free_bytes": free,
        "required_bytes": required_positive(policy, "reserve_bytes"),
    }
    if (
        not data_root.is_dir()
        or min(free, report["database"]["free_bytes"]) < report["storage"]["required_bytes"]
    ):
        return outcome(
            report,
            "BLOCKED",
            "Operating storage is missing or below the approved reserve.",
            "Restore availability and headroom without deleting protected data.",
        )
    config = BackupConfig.load()
    scope = policy_details(selected, plan)
    valid = [
        point for point in points if valid_history(point, scope, config, now, report["database"])
    ]
    latest = max(valid, key=lambda p: timestamp(p["summary"]["captured_at"]), default=None)
    point = point_report(latest, now) if latest is not None else None
    report.update(
        recovery_point=point,
        destination=destination_state(config, latest["summary"] if latest is not None else None),
        pitr="DISABLED",
    )
    return reuse_decision(
        report,
        policy,
        release_evidence["compatibility"],
        release_evidence["window"],
        release_evidence["owner"],
        now,
    )


def recovery_operations(report: dict[str, Any]) -> dict[str, Any]:
    ready = report["decision"] in {"READY_NO_NEW_BACKUP", "READY_WITH_WARNINGS"}
    classification = report.get("classification", {})
    return {
        "application_rollback": {
            "commit": classification.get("deployed_sha") if ready else None,
            "preserve_database_writes": True,
            "requires_compatible_current_schema": True,
            "requires_existing_operating_approval": True,
        },
        "migration_recovery": {
            "strategy": "REHEARSED_ROLL_FORWARD",
            "automatic_reverse_migration": False,
            "requires_separate_approval": True,
        },
        "data_recovery": {
            "strategy": "QUALIFIED_POINT_AND_ISOLATED_RESTORE",
            "requires_separate_approval": True,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--api-port", type=int, default=8080)
    parser.add_argument("--policy", type=Path, required=True)
    for option in ("review", "compatibility", "window", "owner"):
        parser.add_argument("--" + option, type=Path)
    parser.add_argument(
        "--json", action="store_true", help="emit the full machine-readable decision"
    )
    args = parser.parse_args()
    now = datetime.now(UTC)
    report: dict[str, Any] = {
        "observed_at": now.isoformat(),
        "evidence": {},
        "operating_mutations": 0,
        "deployment_authorized_by_this_command": False,
    }
    try:
        preflight(args, report, now)
    except (KeyError, TypeError, ValueError, OSError, psycopg.Error, subprocess.SubprocessError):
        outcome(
            report,
            "BLOCKED",
            "Required operating observations or evidence could not be verified.",
            "Check the operating API, database, storage, backup settings and private evidence.",
        )
    report["recovery_operations"] = recovery_operations(report)
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(f"{report['decision']}: {report['reasons'][0]} {report['required_actions'][0]}")
    sys.exit(0 if report["decision"].startswith("READY_") else 2)


if __name__ == "__main__":
    main()
