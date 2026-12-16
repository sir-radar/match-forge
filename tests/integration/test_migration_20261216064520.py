"""Migration 20261216064520: EXTERNAL_MATCH_RECOVERY sync type and lane."""

from __future__ import annotations

import uuid

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216010403"
VERSION = "20261216064520"


def test_external_match_recovery_sync_type_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url) as conn:
        _migrate(url, "up-to", VERSION)

        assert conn.execute(
            "SELECT football.sync_run_lanes('EXTERNAL_MATCH_RECOVERY')"
        ).fetchone() == (["EXTERNAL_PREDICTIONS"],)

        run_id = uuid.uuid4()
        conn.execute(
            """INSERT INTO football.product_sync_runs (run_id, sync_type, status, parameters)
               VALUES (%s, 'EXTERNAL_MATCH_RECOVERY', 'QUEUED', '{}'::jsonb)""",
            (run_id,),
        )
        # Existing sync types continue to work as before.
        other_id = uuid.uuid4()
        conn.execute(
            """INSERT INTO football.product_sync_runs
                   (run_id, sync_type, status, parameters, finished_at)
               VALUES (%s, 'EXTERNAL_PREDICTION_SETTLEMENT', 'SUCCEEDED', '{}'::jsonb, now())""",
            (other_id,),
        )
        conn.commit()
