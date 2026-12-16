"""Verify guard_external_settlement_transition supports expanded markets."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID

import psycopg
import pytest
from football.product.fixture_attribution import fixture_attribution
from psycopg.errors import CheckViolation

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import _code, _snapshot, _world
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216123256"
VERSION = "20261216133751"
PAST_KICKOFF = datetime(2026, 1, 1, 15, tzinfo=UTC)


def _seed_finished_fixture_and_history(
    connection: psycopg.Connection[object],
) -> tuple[UUID, UUID]:
    code = _code()
    admit_provider(connection, code)
    snap = _snapshot(connection, code)
    world = _world(connection)
    fixture_id = world["match"]

    with fixture_attribution(connection, snapshot_id=snap):
        connection.execute(
            """INSERT INTO football.product_fixtures (
                   fixture_id, competition_id, home_team_id, away_team_id,
                   kickoff_at, status, forecast_availability, updated_at,
                   home_score, away_score, result_score_basis, identity_status
               ) VALUES (
                   %s, %s, %s, %s, %s, 'FINISHED',
                   'FORECAST_AVAILABLE', %s, 0, 1, 'REGULATION_90', 'VERIFIED'
               )""",
            (
                fixture_id,
                world["competition"],
                world["home"],
                world["away"],
                PAST_KICKOFF,
                PAST_KICKOFF,
            ),
        )
    connection.execute(
        """INSERT INTO football.product_team_match_history
           (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
            source_provider_code,source_snapshot_id,source_kickoff_precision)
           VALUES (%s,%s,%s,%s,%s,0,1,%s,%s,'EXACT')""",
        (
            fixture_id,
            world["competition"],
            world["home"],
            world["away"],
            PAST_KICKOFF,
            code,
            snap,
        ),
    )
    connection.execute(
        """INSERT INTO football.product_match_history_decisions
           (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
            source_provider_code,source_snapshot_id,source_kickoff_precision,
            eligible,reason,source_known_at)
           VALUES (%s,%s,%s,%s,%s,0,1,%s,%s,'EXACT',true,'test',%s)""",
        (
            fixture_id,
            world["competition"],
            world["home"],
            world["away"],
            PAST_KICKOFF,
            code,
            snap,
            PAST_KICKOFF,
        ),
    )
    return fixture_id, snap


def _seed_void_prediction(
    connection: psycopg.Connection[object],
    fixture_id: UUID,
    prediction_id: UUID,
    revision_sha: str,
    market: str,
    selection: str,
) -> UUID:
    connection.execute("SELECT football.authorize_worker_publication()")
    connection.execute(
        """INSERT INTO football.external_predictions
           (prediction_id,revision_sha256,source_code,source_page,prediction_date,
            original_date_text,collected_at,fixture_id,competition_text,home_team_text,
            away_team_text,market,selection,match_status)
           VALUES(%s,%s,'r2bet','synthetic','2026-01-01','2026-01-01',%s,%s,
               'Test League','Home','Away',%s,%s,'MATCHED')""",
        (prediction_id, revision_sha, PAST_KICKOFF, fixture_id, market, selection),
    )
    connection.execute(
        """INSERT INTO football.external_prediction_date_reviews
           (prediction_id,source_date,date_status,reason)
           VALUES(%s,'2026-01-01','VERIFIED','TEST')""",
        (prediction_id,),
    )
    return connection.execute(
        """INSERT INTO football.external_prediction_result_revisions
           (prediction_id,semantic_sha256,settlement_state,fixture_status,home_score,away_score,
            score_basis,evidence,settled_at,revision_sequence,previous_result_revision_id)
           VALUES(%s,%s,'VOID','ABANDONED',NULL,NULL,'NOT_SETTLED',%s::jsonb,clock_timestamp(),1,NULL)
           RETURNING result_revision_id""",
        (
            prediction_id,
            revision_sha,
            json.dumps({"result_fixture_id": str(fixture_id)}),
        ),
    ).fetchone()[0]


def _append_correction(
    connection: psycopg.Connection[object],
    fixture_id: UUID,
    snap: UUID,
    prediction_id: UUID,
    accepted_id: UUID,
    state: str,
    semantic_sha: str,
) -> None:
    correction = {
        "accepted_result_revision_id": str(accepted_id),
        "previous_state": "VOID",
        "previous_score": [None, None],
        "previous_score_basis": "NOT_SETTLED",
        "source_snapshot_id": str(snap),
        "reason": "QUALIFIED_RESULT_CORRECTION",
    }
    with connection.transaction():
        connection.execute("SELECT football.authorize_worker_publication()")
        connection.execute(
            """INSERT INTO football.external_prediction_result_revisions
               (prediction_id,semantic_sha256,settlement_state,fixture_status,home_score,
                away_score,score_basis,evidence,settled_at,revision_sequence,
                previous_result_revision_id)
               VALUES(%s,%s,%s,'FINISHED',0,1,'REGULATION_90',%s::jsonb,clock_timestamp(),2,%s)""",
            (
                prediction_id,
                semantic_sha,
                state,
                json.dumps({"correction": correction, "result_fixture_id": str(fixture_id)}),
                accepted_id,
            ),
        )


def test_guard_external_settlement_transition_supports_expanded_markets() -> None:
    cs_pred = UUID(int=9101)
    dc_pred = UUID(int=9102)
    btts_pred = UUID(int=9103)

    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        with connection.transaction():
            fixture_id, snap = _seed_finished_fixture_and_history(connection)
            cs_accepted = _seed_void_prediction(
                connection, fixture_id, cs_pred, "1" * 64, "CORRECT_SCORE", "SCORE_0_0"
            )
            dc_accepted = _seed_void_prediction(
                connection, fixture_id, dc_pred, "2" * 64, "DOUBLE_CHANCE", "HOME_OR_AWAY"
            )
            btts_accepted = _seed_void_prediction(
                connection, fixture_id, btts_pred, "3" * 64, "BTTS", "BTTS_NO"
            )

        with pytest.raises(CheckViolation, match="lacks verified canonical evidence"):
            _append_correction(connection, fixture_id, snap, cs_pred, cs_accepted, "LOST", "4" * 64)

        _migrate(url, "up-to", VERSION)

        # Fabricated outcomes are still rejected.
        with pytest.raises(CheckViolation, match="lacks verified canonical evidence"):
            _append_correction(connection, fixture_id, snap, cs_pred, cs_accepted, "WON", "5" * 64)
        with pytest.raises(CheckViolation, match="lacks verified canonical evidence"):
            _append_correction(connection, fixture_id, snap, dc_pred, dc_accepted, "LOST", "6" * 64)
        with pytest.raises(CheckViolation, match="lacks verified canonical evidence"):
            _append_correction(
                connection, fixture_id, snap, btts_pred, btts_accepted, "LOST", "7" * 64
            )

        # Verified outcome-consistent corrections succeed.
        _append_correction(connection, fixture_id, snap, cs_pred, cs_accepted, "LOST", "8" * 64)
        _append_correction(connection, fixture_id, snap, dc_pred, dc_accepted, "WON", "9" * 64)
        _append_correction(connection, fixture_id, snap, btts_pred, btts_accepted, "WON", "a" * 64)
