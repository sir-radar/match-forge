"""High-probability prediction settlement migration: tables, triggers, and rollback."""

from __future__ import annotations

import uuid
from datetime import timedelta

import psycopg
from football.product.fixture_attribution import fixture_attribution

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import NOW, _code, _snapshot, _world
from tests.integration.test_migration_20261205071015 import _fixture_observation
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261215213132"
VERSION = "20261216010403"


def test_high_probability_settlement_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url) as conn:
        _migrate(url, "up-to", VERSION)

        conn.execute("SELECT football.authorize_worker_publication()")
        code = _code()
        admit_provider(conn, code)
        snap = _snapshot(conn, code)
        world = _world(conn)
        fixture_id = world["match"]

        with fixture_attribution(conn, snapshot_id=snap):
            conn.execute(
                """
                INSERT INTO football.product_fixtures (
                    fixture_id, competition_id, home_team_id, away_team_id,
                    kickoff_at, status, forecast_availability, updated_at,
                    result_score_basis, identity_status
                ) VALUES (
                    %s, %s, %s, %s, %s, 'SCHEDULED',
                    'FORECAST_AVAILABLE', %s, 'UNKNOWN', 'VERIFIED'
                )
                """,
                (fixture_id, world["competition"], world["home"], world["away"], NOW, NOW),
            )
        _fixture_observation(conn, code, world, snap, status="SCHEDULED")

        forecast_id = str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO football.product_forecasts (
                forecast_id, semantic_sha256, fixture_id, model_label,
                model_algorithm_version, model_artifact_sha256, created_at,
                football_cutoff, knowledge_cutoff, knowledge_mode,
                expected_home_goals, expected_away_goals, probabilities,
                score_matrix, payload_sha256, publication_mode,
                forecast_horizon, predictive_input_snapshot_sha256,
                context_snapshot_sha256, revision_reason_codes, new_information_ids
            ) VALUES (
                %s, %s, %s, 'MVP_FORECAST', 'v1', %s, %s,
                %s, %s, 'bitemporal',
                1.8, 0.7, '{"home":0.85,"draw":0.10,"away":0.05}'::jsonb,
                '[[0.1]]'::jsonb, %s, 'MVP_OWNER_AUTHORIZED',
                '24H', %s, %s, '[]'::jsonb, '[]'::jsonb
            )
            """,
            (
                forecast_id,
                "c" * 64,
                fixture_id,
                "a" * 64,
                NOW - timedelta(hours=1),
                NOW - timedelta(hours=1),
                NOW - timedelta(hours=1),
                "b" * 64,
                "d" * 64,
                "e" * 64,
            ),
        )

        # Updating fixture to FINISHED must enqueue high-probability settlement work.
        _fixture_observation(conn, code, world, snap, status="FINISHED", score=(2, 0))
        with fixture_attribution(conn, snapshot_id=snap):
            conn.execute(
                """
                UPDATE football.product_fixtures
                SET status = 'FINISHED',
                    home_score = 2,
                    away_score = 0,
                    result_score_basis = 'REGULATION_90'
                WHERE fixture_id = %s
                """,
                (fixture_id,),
            )

        work = conn.execute(
            """
            SELECT generation, completed_generation
            FROM football.high_probability_settlement_work
            WHERE fixture_id = %s
            """,
            (fixture_id,),
        ).fetchone()
        assert work == (2, 0)  # 1 from observation insert + 1 from product_fixtures update

        # Sync lane function and product_sync_runs check accept HIGH_PROBABILITY_SETTLEMENT.
        lanes = conn.execute(
            "SELECT football.sync_run_lanes('HIGH_PROBABILITY_SETTLEMENT')"
        ).fetchone()
        assert lanes == (["HIGH_PROBABILITY_SETTLEMENT"],)

        # Automatic settlement processes the triggered fixture and persists outcomes idempotently.
        from football.product.high_probability_settlement import (
            settle_pending_high_probability_predictions,
        )

        conn.commit()
        summary = settle_pending_high_probability_predictions(conn, pending_only=True)
        assert summary["fixtures_settled"] == 1
        assert summary["predictions_won"] >= 1
        persisted = conn.execute(
            """
            SELECT outcome, score_basis
            FROM football.high_probability_prediction_settlements
            WHERE fixture_id = %s AND market_id = 'RESULT_1X2' AND selection_key = 'HOME'
            """,
            (fixture_id,),
        ).fetchone()
        assert persisted == ("WON", "REGULATION_90")

        # Repeated run is idempotent (no duplicate work, 0 scanned).
        repeat = settle_pending_high_probability_predictions(conn, pending_only=True)
        assert repeat["fixtures_scanned"] == 0

        # Score correction re-triggers and updates outcome from WON to LOST.
        _fixture_observation(conn, code, world, snap, status="FINISHED", score=(0, 2))
        with fixture_attribution(conn, snapshot_id=snap):
            conn.execute(
                """
                UPDATE football.product_fixtures
                SET home_score = 0, away_score = 2
                WHERE fixture_id = %s
                """,
                (fixture_id,),
            )
        conn.commit()
        corrected = settle_pending_high_probability_predictions(conn, pending_only=True)
        assert corrected["fixtures_settled"] == 1
        assert corrected["predictions_lost"] >= 1
        updated = conn.execute(
            """
            SELECT outcome
            FROM football.high_probability_prediction_settlements
            WHERE fixture_id = %s AND market_id = 'RESULT_1X2' AND selection_key = 'HOME'
            """,
            (fixture_id,),
        ).fetchone()
        assert updated == ("LOST",)

        conn.commit()
        _migrate(url, "down-to", PREVIOUS)
