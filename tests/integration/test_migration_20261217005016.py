"""Verify widening recovery_scope_retirements to allow UNRECOVERABLE_RAW_FILE."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import Connection

from scripts.recovery_dispositions import (
    UNRECOVERABLE_RAW_FILE,
    Approval,
    RecoveryDispositionError,
    Retirement,
    record_dispositions,
)
from tests.integration.test_team_identity_correction import isolated_database

NOW = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
APPROVAL = Approval("owner-unrecoverable-raw-file", NOW, "c" * 40)


@pytest.fixture(scope="module")
def _migration_database() -> Iterator[str]:
    with isolated_database() as url:
        yield url


@pytest.fixture
def connection(_migration_database: str) -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(_migration_database) as database_connection,
        database_connection.transaction(force_rollback=True),
    ):
        yield database_connection


def _seed_snapshot_and_resource(
    connection: Connection[Any],
    *,
    identity: str,
    manifest_path: str,
    manifest_sha256: str,
) -> tuple[UUID, UUID]:
    code = f"provider_{uuid4().hex}"
    provider_row = connection.execute(
        "INSERT INTO football.providers(code,name,source_type) VALUES (%s,%s,'git_repository') "
        "RETURNING id",
        (code, code),
    ).fetchone()
    assert provider_row is not None
    snap_row = connection.execute(
        "INSERT INTO football.source_snapshots(provider_id,source_identity,source_revision,"
        "git_sha,acquired_at,manifest_path,manifest_sha256,status) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,'acquired') RETURNING id",
        (provider_row[0], identity, "d" * 40, "d" * 40, NOW, manifest_path, manifest_sha256),
    ).fetchone()
    assert snap_row is not None
    snapshot_id = UUID(str(snap_row[0]))
    res_row = connection.execute(
        "INSERT INTO football.source_resources(source_snapshot_id,provider_path,sha256,"
        "size_bytes,media_type,parse_status,validation_status,acquired_at) "
        "VALUES (%s,%s,%s,516422,'text/html','parsed','valid',%s) RETURNING id",
        (snapshot_id, identity, manifest_sha256, NOW),
    ).fetchone()
    assert res_row is not None
    return snapshot_id, UUID(str(res_row[0]))


def test_unrecoverable_raw_file_retirement_allowed_for_sources_and_synthetic_preserved(
    connection: Connection[Any],
) -> None:
    digest = "12345678" * 8
    snap_id, res_id = _seed_snapshot_and_resource(
        connection,
        identity="match/vaQbgmlo",
        manifest_path="operational/soccerway/2026/12/10/test.txt",
        manifest_sha256=digest,
    )
    retirements = (
        Retirement(
            "source_snapshots",
            str(snap_id),
            "operational/soccerway/2026/12/10/test.txt",
            digest,
            "docs/evidence/storage-recovery-gap-2026-12-17.json",
            "e" * 64,
            reason=UNRECOVERABLE_RAW_FILE,
        ),
        Retirement(
            "source_resources",
            str(res_id),
            "match/vaQbgmlo",
            digest,
            "docs/evidence/storage-recovery-gap-2026-12-17.json",
            "e" * 64,
            reason=UNRECOVERABLE_RAW_FILE,
        ),
    )
    counts = record_dispositions(connection, retirements, (), APPROVAL)
    assert counts == {"inserted": 2, "verified_existing": 0}

    # Existing SYNTHETIC_TEST_LINEAGE behavior remains intact: non-synthetic snapshot is rejected.
    other_snap, _ = _seed_snapshot_and_resource(
        connection,
        identity="match/other",
        manifest_path="operational/soccerway/2026/12/10/other.txt",
        manifest_sha256=digest,
    )
    with pytest.raises(RecoveryDispositionError, match="synthetic test lineage"):
        record_dispositions(
            connection,
            (
                Retirement(
                    "source_snapshots",
                    str(other_snap),
                    "operational/soccerway/2026/12/10/other.txt",
                    digest,
                    "docs/evidence/storage-recovery-gaps-2026-11-12.json",
                    "f" * 64,
                    reason="SYNTHETIC_TEST_LINEAGE",
                ),
            ),
            (),
            APPROVAL,
        )
