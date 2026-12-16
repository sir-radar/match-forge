"""MANUAL_BACKUP claims its own lane so backups never wait on live or bulk data syncs."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import UniqueViolation

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261215213132"
VERSION = "20261215221421"


def test_backup_independent_lane_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        before = connection.execute(
            "SELECT football.sync_run_lanes('MANUAL_BACKUP', '{}'::jsonb)"
        ).fetchone()
        assert before is not None and "BULK" in before[0]
        _migrate(url, "up-to", VERSION)
        after = connection.execute(
            "SELECT football.sync_run_lanes('MANUAL_BACKUP', '{}'::jsonb)"
        ).fetchone()
        assert after is not None and after[0] == ["MANUAL_BACKUP"]
        storage_lanes = connection.execute(
            "SELECT football.sync_run_lanes('STORAGE_LIFECYCLE', '{}'::jsonb)"
        ).fetchone()
        assert storage_lanes is not None and "BULK" in storage_lanes[0]

        # Concurrent data syncs do not block MANUAL_BACKUP, while a second MANUAL_BACKUP does.
        for sync_type in (
            "FOTMOB_SYNC",
            "RESULT_RECOVERY",
            "FORECAST_REFRESH",
            "EXTERNAL_PREDICTIONS",
            "HISTORY_BACKFILL",
        ):
            connection.execute(
                "INSERT INTO football.product_sync_runs(run_id, sync_type, status) "
                "VALUES (%s, %s, 'RUNNING')",
                (uuid4(), sync_type),
            )
        backup_run = uuid4()
        connection.execute(
            "INSERT INTO football.product_sync_runs(run_id, sync_type, status) "
            "VALUES (%s, 'MANUAL_BACKUP', 'RUNNING')",
            (backup_run,),
        )
        with pytest.raises(UniqueViolation):
            connection.execute(
                "INSERT INTO football.product_sync_runs(run_id, sync_type, status) "
                "VALUES (%s, 'MANUAL_BACKUP', 'QUEUED')",
                (uuid4(),),
            )

        connection.execute("DELETE FROM football.product_sync_runs")
        _migrate(url, "down-to", PREVIOUS)
        restored = connection.execute(
            "SELECT football.sync_run_lanes('MANUAL_BACKUP', '{}'::jsonb)"
        ).fetchone()
        assert restored == before
