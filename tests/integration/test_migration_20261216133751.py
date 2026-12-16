"""Verify guard_external_settlement_transition supports expanded markets."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.integration.test_live_context import (
    AWAY,
    COMPETITION,
    FIXTURE,
    HOME,
    SNAPSHOT,
    _seed_fixture,
)
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216123256"
VERSION = "20261216133751"
PAST_KICKOFF = datetime(2026, 1, 1, 15, tzinfo=UTC)


def _seed_finished_fixture_and_history(connection: psycopg.Connection[object]) -> None:
    _seed_fixture(connection)
    connection.execute(
        """UPDATE football.product_fixtures
           SET status='FINISHED', identity_status='VERIFIED',
               home_score=0, away_score=1, result_score_basis='REGULATION_90',
               kickoff_at=%s
           WHERE fixture_id=%s""",
        (PAST_KICKOFF, FIXTURE),
    )
    connection.execute(
        """INSERT INTO football.product_team_match_history
           (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
            source_provider_code,source_snapshot_id,source_kickoff_precision,known_at)
           VALUES (%s,%s,%s,%s,%s,0,1,'live_context_test',%s,'EXACT',%s)""",
        (FIXTURE, COMPETITION, HOME, AWAY, PAST_KICKOFF, SNAPSHOT, PAST_KICKOFF),
    )


def _seed_void_prediction(
    connection: psycopg.Connection[object],
    prediction_id: UUID,
    revision_sha: str,
    market: str,
    selection: str,
) -> UUID:
    connection.execute(
        """INSERT INTO football.external_predictions
           (prediction_id,revision_sha256,source_code,source_page,prediction_date,
            original_date_text,collected_at,fixture_id,competition_text,home_team_text,
            away_team_text,market,selection,match_status,date_status)
           VALUES(%s,%s,'r2bet','synthetic','2026-01-01','2026-01-01',%s,%s,
               'Test League','Home','Away',%s,%s,'MATCHED','VERIFIED')""",
        (prediction_id, revision_sha, PAST_KICKOFF, FIXTURE, market, selection),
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
            json.dumps({"result_fixture_id": str(FIXTURE)}),
        ),
    ).fetchone()[0]


def _append_correction(
    connection: psycopg.Connection[object],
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
        "source_snapshot_id": str(SNAPSHOT),
        "reason": "QUALIFIED_RESULT_CORRECTION",
    }
    connection.execute(
        """INSERT INTO football.external_prediction_result_revisions
           (prediction_id,semantic_sha256,settlement_state,fixture_status,home_score,away_score,
            score_basis,evidence,settled_at,revision_sequence,previous_result_revision_id)
           VALUES(%s,%s,%s,'FINISHED',0,1,'REGULATION_90',%s::jsonb,clock_timestamp(),2,%s)""",
        (
            prediction_id,
            semantic_sha,
            state,
            json.dumps({"correction": correction, "result_fixture_id": str(FIXTURE)}),
            accepted_id,
        ),
    )


def test_guard_external_settlement_transition_supports_expanded_markets() -> None:
    cs_pred = UUID(int=9101)
    dc_pred = UUID(int=9102)
    btts_pred = UUID(int=9103)

    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        with connection.transaction():
            _seed_finished_fixture_and_history(connection)
            cs_accepted = _seed_void_prediction(
                connection, cs_pred, "1" * 64, "CORRECT_SCORE", "SCORE_0_0"
            )
            dc_accepted = _seed_void_prediction(
                connection, dc_pred, "2" * 64, "DOUBLE_CHANCE", "HOME_OR_AWAY"
            )
            btts_accepted = _seed_void_prediction(
                connection, btts_pred, "3" * 64, "BTTS", "BTTS_NO"
            )

        with pytest.raises(CheckViolation, match="lacks verified canonical evidence"):
            _append_correction(connection, cs_pred, cs_accepted, "LOST", "4" * 64)

        _migrate(url, "up-to", VERSION)

        # Fabricated outcomes are still rejected.
        with pytest.raises(CheckViolation, match="lacks verified canonical evidence"):
            _append_correction(connection, cs_pred, cs_accepted, "WON", "5" * 64)
        with pytest.raises(CheckViolation, match="lacks verified canonical evidence"):
            _append_correction(connection, dc_pred, dc_accepted, "LOST", "6" * 64)
        with pytest.raises(CheckViolation, match="lacks verified canonical evidence"):
            _append_correction(connection, btts_pred, btts_accepted, "LOST", "7" * 64)

        # Verified outcome-consistent corrections succeed.
        _append_correction(connection, cs_pred, cs_accepted, "LOST", "8" * 64)
        _append_correction(connection, dc_pred, dc_accepted, "WON", "9" * 64)
        _append_correction(connection, btts_pred, btts_accepted, "WON", "a" * 64)
