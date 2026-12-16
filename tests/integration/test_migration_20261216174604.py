"""Verify BTFScores provider registration and sync_run_lanes migration."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216171712"
VERSION = "20261216174604"


def test_btfscores_provider_and_sync_lanes_migration() -> None:
    with isolated_database(PREVIOUS) as dsn:
        with psycopg.connect(dsn) as conn:
            conn.execute(
                """INSERT INTO football.product_sync_runs
                   (run_id, sync_type, status, parameters)
                   VALUES (%s, 'HIGH_PROBABILITY_SETTLEMENT', 'SUCCEEDED', '{}'::jsonb),
                          (%s, 'EXTERNAL_MATCH_RECOVERY', 'SUCCEEDED', '{}'::jsonb),
                          (%s, 'MANUAL_BACKUP', 'SUCCEEDED', '{}'::jsonb)""",
                (uuid4(), uuid4(), uuid4()),
            )
            conn.commit()
            with pytest.raises(CheckViolation):
                conn.execute(
                    """INSERT INTO football.product_sync_runs
                       (run_id, sync_type, status)
                       VALUES (%s, 'BTFSCORES_SYNC', 'RUNNING')""",
                    (uuid4(),),
                )
            conn.rollback()

        _migrate(dsn, "up-to", VERSION)
        with psycopg.connect(dsn) as conn:
            provider = conn.execute(
                "SELECT name, source_type FROM football.providers WHERE code = 'btfscores'"
            ).fetchone()
            assert provider == ("BTFScores", "http_api")

            lanes = conn.execute(
                """SELECT football.sync_run_lanes('BTFSCORES_SYNC'),
                          football.sync_run_lanes('BTFSCORES_LIVE'),
                          football.sync_run_lanes('HIGH_PROBABILITY_SETTLEMENT'),
                          football.sync_run_lanes('EXTERNAL_MATCH_RECOVERY'),
                          football.sync_run_lanes('MANUAL_BACKUP')"""
            ).fetchone()
            assert lanes == (
                ["BTFSCORES_SYNC"],
                ["LIVE_BTFSCORES"],
                ["HIGH_PROBABILITY_SETTLEMENT"],
                ["EXTERNAL_PREDICTIONS"],
                ["MANUAL_BACKUP"],
            )

            conn.execute(
                """INSERT INTO football.product_sync_runs
                   (run_id, sync_type, status)
                   VALUES (%s, 'BTFSCORES_SYNC', 'SUCCEEDED'),
                          (%s, 'BTFSCORES_LIVE', 'SUCCEEDED')""",
                (uuid4(), uuid4()),
            )
            conn.commit()
