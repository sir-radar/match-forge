from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts.backup_destination import BackupConfig
from scripts.release_preflight import (
    point_report,
    reuse_decision,
    valid_history,
    validate_operating,
)

NOW = datetime(2026, 11, 17, tzinfo=UTC)
SCOPE = {
    "scope": "GOVERNED_SCOPE",
    "governed_sha256": "d" * 64,
    "excluded_dependencies": 159,
    "unavailable_sha256": "e" * 64,
}
CONFIG = BackupConfig(Path("/external"), "v", "a" * 64, "", "secret")


def verified() -> dict[str, Any]:
    return {
        "run_id": "record",
        "parameters": {"scope": "GOVERNED_SCOPE"},
        "summary": {
            **SCOPE,
            "status": "VERIFIED_GOVERNED_SCOPE",
            "verified": True,
            "full_recovery": False,
            "captured_at": "2026-11-12T19:18:53+00:00",
            "verified_at": "2026-11-12T20:23:16+00:00",
            "repository_id": CONFIG.repository_id,
            "volume_uuid": CONFIG.volume_uuid,
            "snapshot_id": "c" * 64,
            "unavailable_dependencies": 0,
            "full_operating_restore_drill": {
                **SCOPE,
                "status": "PASS_GOVERNED_SCOPE",
                "database_isolated": True,
                "full_recovery": False,
                "unavailable_dependencies": 0,
                "verified_at": "2026-11-12T20:12:29+00:00",
                "global_role_restore": {"status": "PASS"},
                "duration_seconds": 1648,
            },
        },
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("verified", False),
        ("full_recovery", True),
        ("governed_sha256", "wrong"),
        ("repository_id", "wrong"),
        ("snapshot_id", "partial"),
        ("full_operating_restore_drill", {"status": "FAIL"}),
    ],
)
def test_incomplete_or_mismatched_points_do_not_qualify(field: str, value: object) -> None:
    point = verified()
    assert valid_history(point, SCOPE, CONFIG, NOW)
    point["summary"][field] = value
    assert not valid_history(point, SCOPE, CONFIG, NOW)


def test_capture_age_not_verification_time_and_disconnected_policy() -> None:
    point = point_report(verified(), NOW)
    assert point["captured_at"] != point["verified_at"]
    assert point["capture_age_seconds"] == 362467
    assert point["full_recovery"] is False
    report = {
        "classification": {"risk": "LOW"},
        "recovery_point": point,
        "destination": "AVAILABLE",
    }
    policy = {"max_capture_age_seconds": 365000, "allow_disconnected_low_risk": True}
    assert reuse_decision(report, policy, {}, {}, {}, NOW)["decision"] == "READY_NO_NEW_BACKUP"
    report["destination"] = "DISCONNECTED"
    assert reuse_decision(report, policy, {}, {}, {}, NOW)["decision"] == "READY_WITH_WARNINGS"
    assert (
        reuse_decision(report, {**policy, "max_capture_age_seconds": 360000}, {}, {}, {}, NOW)[
            "decision"
        ]
        == "BLOCKED"
    )
    report["destination"] = "SNAPSHOT_UNVERIFIED"
    assert reuse_decision(report, policy, {}, {}, {}, NOW)["decision"] == "BLOCKED"


def test_compatibility_and_exact_high_risk_owner_decision() -> None:
    ids = {"name": "football", "oid": 123, "system_identifier": "12"}
    revisions = {"deployed_sha": "a" * 40, "candidate_sha": "b" * 40}
    classification = {**revisions, "risk": "MODERATE", "added_migrations": [2]}
    report = {
        "classification": classification,
        "database": {**ids, "applied": [1]},
        "destination": "AVAILABLE",
        "recovery_point": point_report(verified(), NOW),
    }
    policy = {"max_capture_age_seconds": 365000}
    assert reuse_decision(report, policy, {}, {}, {}, NOW)["decision"] == "BLOCKED"
    rehearsed = {
        **revisions,
        "schema_before": [1],
        "schema_after": [1, 2],
        "previous_build_on_expanded_schema": "PASS",
        "candidate_build_on_expanded_schema": "PASS",
        "reference": "test",
    }
    assert (
        reuse_decision(report, policy, rehearsed, {}, {}, NOW)["decision"] == "READY_NO_NEW_BACKUP"
    )
    classification["risk"] = "HIGH"
    assert reuse_decision(report, policy, rehearsed, {}, {}, NOW)["decision"] == (
        "VERIFIED_PRECHANGE_BACKUP_REQUIRED"
    )
    window = {
        **revisions,
        "database": ids,
        "applied_migrations": [1],
        "snapshot_id": "c" * 64,
        "reference": "fence evidence",
        "protected_since": "2026-11-12T19:00:00+00:00",
        "expires_at": "2026-11-18T00:00:00+00:00",
        "nonrelease_writes_fenced": True,
    }
    assert reuse_decision(report, policy, rehearsed, window, {}, NOW)["decision"] == (
        "OWNER_APPROVAL_REQUIRED"
    )
    owner = {**window, "operation": "DEPLOY_HIGH_RISK_RELEASE", "reference": "owner decision"}
    assert reuse_decision(report, policy, rehearsed, window, owner, NOW)["decision"] == (
        "READY_NO_NEW_BACKUP"
    )
    owner["candidate_sha"] = "f" * 40
    assert reuse_decision(report, policy, rehearsed, window, owner, NOW)["decision"] == (
        "OWNER_APPROVAL_REQUIRED"
    )


def test_operating_identity_schema_active_work_and_pitr_fence() -> None:
    identity = {"name": "football", "oid": 123, "system_identifier": "12"}
    observation = {
        **identity,
        "standby": False,
        "applied": [1],
        "busy": False,
        "archive_mode": "off",
    }
    assert validate_operating(observation, identity, {1: "digest"}) is None
    for change in ({"busy": True}, {"oid": 999}, {"applied": [2]}, {"archive_mode": "on"}):
        assert validate_operating({**observation, **change}, identity, {1: "digest"})


def test_bound_manifest_and_database_are_checked() -> None:
    import hashlib
    import json
    from unittest.mock import Mock

    from scripts.backup_destination import Restic
    from scripts.release_preflight import snapshot_current

    point = verified()
    manifest = '{"version":1}'
    database = {"name": "football", "oid": 22, "system_identifier": "23"}
    point["summary"]["capture_evidence"] = {
        "database": database,
        "manifest_sha256": hashlib.sha256(manifest.encode()).hexdigest(),
        "checksums": dict.fromkeys(
            ("database.dump", "globals.sql", "application.tar", "recovery-files.json"), "f" * 64
        ),
    }
    assert valid_history(point, SCOPE, CONFIG, NOW, database)
    assert not valid_history(point, SCOPE, CONFIG, NOW, {**database, "oid": 999})
    metadata = json.dumps(
        [
            {
                "id": point["summary"]["snapshot_id"],
                "tags": ["matchforge-governed-verified"],
                "paths": ["/private/backup/payload"],
            }
        ]
    )
    restic = Mock(spec=Restic)
    restic.run.side_effect = [metadata, manifest, metadata, "corrupt"]
    assert snapshot_current(restic, point["summary"])
    assert not snapshot_current(restic, point["summary"])
