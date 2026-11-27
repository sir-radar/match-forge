"""Upgrade preserves accepted history and rejects old-worker regressions."""

from uuid import UUID

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.integration.test_live_context import FIXTURE, _seed_fixture
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261126114850"
VERSION = "20261127041536"
PREDICTION = UUID(int=9010)


def _append(connection, sequence, state, previous=None):
    return connection.execute(
        """INSERT INTO football.external_prediction_result_revisions
        (prediction_id,semantic_sha256,settlement_state,fixture_status,home_score,away_score,
         score_basis,evidence,settled_at,revision_sequence,previous_result_revision_id)
        VALUES(%s,%s,%s,'FINISHED',2,1,'REGULATION_90','{}',clock_timestamp(),%s,%s)
        RETURNING result_revision_id""",
        (PREDICTION, str(sequence) * 64, state, sequence, previous),
    ).fetchone()[0]


def test_upgrade_exposes_accepted_final_and_rejects_previous_invalid_writes():
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        with connection.transaction():
            _seed_fixture(connection)
            connection.execute(
                """INSERT INTO football.external_predictions
                (prediction_id,revision_sha256,source_code,source_page,prediction_date,
                 original_date_text,collected_at,fixture_id,competition_text,home_team_text,
                 away_team_text,market,selection,match_status)
                VALUES(%s,%s,'r2bet','synthetic',CURRENT_DATE,'today',clock_timestamp(),%s,
                    'Test','Home','Away','RESULT_1X2','HOME_WIN','MATCHED')""",
                (PREDICTION, "f" * 64, FIXTURE),
            )
            accepted = _append(connection, 1, "WON")
            pending = _append(connection, 2, "PENDING", accepted)
        query = """SELECT result_revision_id,settlement_state
                   FROM football.external_prediction_current_results WHERE prediction_id=%s"""
        assert connection.execute(query, (PREDICTION,)).fetchone() is None

        _migrate(url, "up-to", VERSION)
        assert connection.execute(query, (PREDICTION,)).fetchone() == (accepted, "WON")
        for state in ("PENDING", "WON", "LOST", "VOID"):
            with pytest.raises(CheckViolation, match="accepted external settlement|lacks verified"):
                _append(connection, 3, state, pending)
        assert connection.execute(query, (PREDICTION,)).fetchone() == (accepted, "WON")
        assert connection.execute(
            """SELECT array_agg(settlement_state ORDER BY revision_sequence)
               FROM football.external_prediction_result_revisions WHERE prediction_id=%s""",
            (PREDICTION,),
        ).fetchone() == (["WON", "PENDING"],)
