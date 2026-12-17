"""Verify SOCCERWAY_STANDINGS sync type and lane migration."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216222500"
VERSION = "20261217000827"


def test_soccerway_standings_lane_migration() -> None:
    with isolated_database(PREVIOUS) as database_url:
        with psycopg.connect(database_url) as conn:
            run_prev = str(uuid4())
            conn.execute(
                """INSERT INTO football.product_sync_runs (run_id, sync_type, status, finished_at)
                   VALUES (%s, 'SOCCERWAY_FIXTURES', 'SUCCEEDED', now())""",
                (run_prev,),
            )
            conn.commit()
            with pytest.raises(CheckViolation):
                conn.execute(
                    """INSERT INTO football.product_sync_runs (run_id, sync_type, status)
                       VALUES (%s, 'SOCCERWAY_STANDINGS', 'RUNNING')""",
                    (str(uuid4()),),
                )
            conn.rollback()

        _migrate(database_url, "up-to", VERSION)

        with psycopg.connect(database_url) as conn:
            run_new = str(uuid4())
            conn.execute(
                """INSERT INTO football.product_sync_runs (run_id, sync_type, status)
                   VALUES (%s, 'SOCCERWAY_STANDINGS', 'RUNNING')""",
                (run_new,),
            )
            lanes = conn.execute(
                "SELECT football.sync_run_lanes('SOCCERWAY_STANDINGS')"
            ).fetchone()
            assert lanes == (["SOCCERWAY_STANDINGS"],)

            existing = conn.execute(
                "SELECT sync_type FROM football.product_sync_runs WHERE run_id = %s",
                (run_prev,),
            ).fetchone()
            assert existing == ("SOCCERWAY_FIXTURES",)
