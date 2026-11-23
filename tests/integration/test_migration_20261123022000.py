"""Soccerway live and backfill runs are accepted and hold only their own lanes."""

import psycopg

from tests.integration.test_team_identity_correction import isolated_database


def test_soccerway_sync_types_have_independent_lanes() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        lanes = dict(
            connection.execute(
                """SELECT t, football.sync_run_lanes(t, '{}'::jsonb)
                   FROM unnest(ARRAY['SOCCERWAY_LIVE','SOCCERWAY_BACKFILL','RESULT_RECOVERY',
                                     'FOTMOB_SYNC','PITCHAPI_SYNC']) t"""
            ).fetchall()
        )
        assert lanes == {
            "SOCCERWAY_LIVE": ["LIVE_SOCCERWAY"],
            "SOCCERWAY_BACKFILL": ["SOCCERWAY_BACKFILL"],
            "RESULT_RECOVERY": ["RESULT_RECOVERY"],
            "FOTMOB_SYNC": ["LIVE_FOTMOB"],
            "PITCHAPI_SYNC": ["LIVE_PITCHAPI"],
        }
        connection.execute(
            """INSERT INTO football.product_sync_runs (sync_type,status,parameters)
               VALUES ('SOCCERWAY_LIVE','QUEUED','{}'),('SOCCERWAY_BACKFILL','QUEUED','{}')"""
        )
        connection.rollback()
