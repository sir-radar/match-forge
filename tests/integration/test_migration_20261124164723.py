"""Manual Soccerway requests wait durably without changing earlier workers' claims."""

from uuid import UUID

import psycopg
import pytest
from psycopg.errors import UniqueViolation

from tests.integration.test_team_identity_correction import isolated_database


def test_manual_soccerway_queue_preserves_existing_claims_and_transitions() -> None:
    with isolated_database() as url, psycopg.connect(url, autocommit=True) as connection:

        def insert(kind: str, *, manual: bool = False) -> UUID:
            params = '{"soccerway_manual":true}' if manual else "{}"
            row = connection.execute(
                """INSERT INTO football.product_sync_runs (sync_type,status,parameters)
                   VALUES (%s,'QUEUED',%s::jsonb) RETURNING run_id""",
                (kind, params),
            ).fetchone()
            assert row is not None
            return row[0]

        background = insert("SOCCERWAY_BACKFILL")
        previous = {
            kind: insert(kind)
            for kind in (
                "SOCCERWAY_LIVE",
                "FOTMOB_SYNC",
                "PITCHAPI_SYNC",
                "RESULT_RECOVERY",
                "FORECAST_REFRESH",
                "EXTERNAL_PREDICTION_SETTLEMENT",
            )
        }
        waiting = insert("SOCCERWAY_BACKFILL", manual=True)
        lane = "SOCCERWAY_BACKFILL"
        claims = dict(
            connection.execute(
                "SELECT lane,run_id FROM football.product_sync_run_lane_claims"
            ).fetchall()
        )
        assert claims[lane] == background
        assert set(previous.values()) <= set(claims.values())
        assert waiting not in claims.values()
        assert connection.execute(
            "SELECT football.sync_run_lanes('UNREGISTERED','{}')"
        ).fetchone() == (None,)

        assign = "UPDATE football.product_sync_runs SET worker_id=run_id::text WHERE run_id=%s"
        with pytest.raises(UniqueViolation), connection.transaction():
            connection.execute(assign, (waiting,))
        connection.execute(
            """UPDATE football.product_sync_runs SET status='SUCCEEDED',
                   started_at=requested_at, finished_at=clock_timestamp() WHERE run_id=%s""",
            (background,),
        )
        connection.execute(assign, (waiting,))
        assert connection.execute(
            "SELECT run_id FROM football.product_sync_run_lane_claims WHERE lane=%s", (lane,)
        ).fetchone() == (waiting,)
        connection.execute(
            "UPDATE football.product_sync_runs SET worker_id=NULL WHERE run_id=%s", (waiting,)
        )
        assert (
            connection.execute(
                "SELECT run_id FROM football.product_sync_run_lane_claims WHERE lane=%s", (lane,)
            ).fetchone()
            is None
        )
        connection.execute(assign, (waiting,))
        connection.execute(
            """UPDATE football.product_sync_runs SET status='RUNNING',
                   started_at=clock_timestamp() WHERE run_id=%s""",
            (waiting,),
        )
        assert connection.execute(
            "SELECT run_id FROM football.product_sync_run_lane_claims WHERE lane=%s", (lane,)
        ).fetchone() == (waiting,)
