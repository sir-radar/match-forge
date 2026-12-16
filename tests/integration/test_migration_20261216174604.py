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
    with isolated_database() as dsn:
        _migrate(dsn, PREVIOUS)
        with psycopg.connect(dsn) as conn:
            with pytest.raises(CheckViolation):
                conn.execute(
                    """INSERT INTO football.product_sync_runs
                       (sync_run_id, sync_type, status)
                       VALUES (%s, 'BTFSCORES_SYNC', 'RUNNING')""",
                    (uuid4(),),
                )
            conn.rollback()

        _migrate(dsn, VERSION)
        with psycopg.connect(dsn) as conn:
            provider = conn.execute(
                "SELECT name, source_type FROM football.providers WHERE code = 'btfscores'"
            ).fetchone()
            assert provider == ("BTFScores", "http_html")

            lanes_sync = conn.execute("SELECT football.sync_run_lanes('BTFSCORES_SYNC')").fetchone()
            lanes_live = conn.execute("SELECT football.sync_run_lanes('BTFSCORES_LIVE')").fetchone()
            assert lanes_sync == (["BTFSCORES_SYNC"],)
            assert lanes_live == (["LIVE_BTFSCORES"],)

            conn.execute(
                """INSERT INTO football.product_sync_runs
                   (sync_run_id, sync_type, status)
                   VALUES (%s, 'BTFSCORES_SYNC', 'SUCCEEDED'),
                          (%s, 'BTFSCORES_LIVE', 'SUCCEEDED')""",
                (uuid4(), uuid4()),
            )
            conn.commit()
