"""Contracts and crash boundaries for post-deployment operation checkpoints."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from scripts import release_operations as operations
from scripts.release_agent import Block, write_private
from scripts.release_operation_worker import Worker, declaration_digest, retryable

VERSION = "20261118231118"
NOW = datetime(2026, 11, 19, 1, 4, 40, tzinfo=UTC)


def manifest(*entries: dict[str, Any]) -> str:
    return json.dumps(
        {
            "version": 1,
            "classification": "REQUIRED" if entries else "NONE",
            "operations": entries,
        }
    )


def ledger_operation(**overrides: Any) -> dict[str, Any]:
    return (
        operations.V4_DECLARATION
        | {
            "id": "verify-ledger",
            "handler": "verify-migration-ledger@1",
            "classification": "AUTOMATIC",
        }
        | overrides
    )


@pytest.mark.parametrize("classification", ["AUTOMATIC", "MANUAL"])
def test_read_only_registered_operation(classification: str) -> None:
    entries = operations.parse_manifest(
        manifest(ledger_operation(classification=classification)), {VERSION}
    )
    assert entries[0]["classification"] == classification


def test_none_and_v4_approval_classification() -> None:
    assert operations.parse_manifest(manifest(), set()) == []
    assert operations.parse_manifest(manifest(operations.V4_DECLARATION), {VERSION}) == [
        operations.V4_DECLARATION
    ]


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("{}", "Expected version"),
        ('{"version": 1, "version": 2}', "Duplicate JSON field"),
        (manifest(ledger_operation(handler="arbitrary-shell@1")), "Unsupported handler"),
        (manifest(ledger_operation(command="touch /tmp/file")), "Operation fields"),
        (manifest(ledger_operation(database="other")), "differs from"),
        (manifest(ledger_operation(migrations=["20000101000000"])), "requires migrations"),
        (manifest(operations.V4_DECLARATION | {"classification": "AUTOMATIC"}), "Unsupported"),
    ],
)
def test_invalid_manifests_fail_closed(value: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        operations.parse_manifest(value, {VERSION})


@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        ([ledger_operation(), ledger_operation()], "Duplicate"),
        ([ledger_operation(depends_on=["elsewhere"])], "Unknown"),
        ([ledger_operation(depends_on=["verify-ledger"])], "Cyclic"),
    ],
)
def test_invalid_graph(entries: list[dict[str, Any]], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        operations.validate_graph(entries)


def test_cross_pr_dependency_and_stable_merge_identity() -> None:
    a = ledger_operation(merge_sha="a" * 40, source_pr=1)
    b = ledger_operation(id="after", merge_sha="b" * 40, source_pr=2, depends_on=[a["id"]])
    known = operations.merge_definitions({}, [a, b])
    assert operations.merge_definitions(known, [a]) == known
    with pytest.raises(ValueError, match="conflicting"):
        operations.merge_definitions(known, [a | {"merge_sha": "c" * 40}])


@pytest.mark.parametrize(
    "diff",
    [
        "",
        "M\tinfrastructure/release/operations/valid.json",
        "A\tinfrastructure/release/operations/a.json\nA\tinfrastructure/release/operations/b.json",
        "A\tinfrastructure/release/operations/../a.json",
    ],
)
def test_missing_or_mutated_declaration_is_rejected(diff: str) -> None:
    with pytest.raises(ValueError, match="must add one"):
        operations.changed_manifest(lambda *args: diff, "base", "head")


def test_service_and_operation_completion_persist_independently(tmp_path: Path) -> None:
    at = "2026-11-19T01:04:40Z"
    another = "2026-11-19T01:06:40Z"
    backfill = {"service_deployed_at": at, "operation_ids": ["first"]}
    newer = {"service_deployed_at": another, "operation_ids": []}
    state = {"releases": [backfill, newer], "operations": {"first": ledger_operation()}}
    operations.update_milestones(state, tmp_path)
    assert backfill["rollout_state"] == "SERVICE_DEPLOYED"
    assert newer["rollout_state"] == "ROLLOUT_COMPLETE"
    status = tmp_path / "operation-status"
    status.mkdir()
    write_private(status / "first.json", {"status": "BLOCKED", "reason": "approval"})
    operations.update_milestones(state, tmp_path)
    assert "operations_completed_at" not in backfill
    write_private(status / "first.json", {"status": "COMPLETED", "completed_at": another})
    operations.update_milestones(state, tmp_path)
    assert backfill["operations_completed_at"] == another
    assert backfill["rollout_state"] == "ROLLOUT_COMPLETE"


def test_checkpoint_acknowledgement_replays_audit_without_duplicate_counts(tmp_path: Path) -> None:
    worker = object.__new__(Worker)
    worker.directory = tmp_path
    batch = {"number": 1, "prediction_ids": ["one", "two"]}
    claimed = {"batch": batch, "executing_sha": "a" * 40}
    committed = claimed.copy()
    worker.checkpoint(
        "example", committed, batch, {"DEFERRED": 1}, [("one", "audit", "UNMATCHED")], 1, 1
    )
    assert committed["changed"] == committed["processed"] == 1
    # The evidence file made it to disk but the status file still has the claim.
    restarted = claimed.copy()
    worker.checkpoint("example", restarted, batch, {}, [], 1, 2)
    assert restarted == committed
    assert (
        json.loads((tmp_path / "operation-evidence/example/batch-000001.json").read_text())[
            "seconds"
        ]
        == 1
    )


def test_approval_is_bound_to_cutoff_operation_and_database() -> None:
    activation = {"cutoff": NOW.isoformat(), "serving_sha": "a" * 40}
    operation = ledger_operation()
    original = declaration_digest(operation, activation)
    assert declaration_digest(operation | {"database": "scratch"}, activation) != original
    assert declaration_digest(operation, activation | {"serving_sha": "b" * 40}) != original


def test_lock_failures_retry_but_integrity_failures_do_not() -> None:
    assert retryable(psycopg.errors.LockNotAvailable())
    assert retryable(psycopg.errors.SerializationFailure())
    assert not retryable(psycopg.errors.UniqueViolation())
    assert not retryable(psycopg.errors.InsufficientPrivilege())


def test_retained_backup_requires_isolated_restore_and_identity() -> None:
    class Backups:
        def catalog(self) -> dict[str, Any]:
            return {"points": [{"snapshot_id": "a", "repository_id": "r", "sha256": "s"}]}

    with pytest.raises(Block, match="no longer verified"):
        Worker.retained_backup(
            Backups(),
            {  # type: ignore[arg-type]
                "snapshot_id": "a",
                "repository_id": "r",
                "sha256": "s",
                "database": {"name": "football"},
            },
            {"name": "football"},
        )
