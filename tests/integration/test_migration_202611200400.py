"""The recovery outcome check accepts the new state and rejects invalid writes."""

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.integration.test_live_context import FIXTURE, KICKOFF, _seed_fixture
from tests.integration.test_team_identity_correction import isolated_database


def test_result_unavailable_constraint_on_insert_and_update() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        _seed_fixture(connection)
        connection.execute(
            """INSERT INTO football.product_result_recovery_state
               (fixture_id,provider_code,purpose,outcome,first_checked_at,last_checked_at,next_check_at)
               VALUES (%s,'api_football','RECOVERY','RESULT_UNAVAILABLE',%s,%s,%s)""",
            (FIXTURE, KICKOFF, KICKOFF, KICKOFF),
        )
        connection.commit()

        update = "UPDATE football.product_result_recovery_state SET outcome=%s WHERE fixture_id=%s"
        connection.execute(update, ("NOT_RETURNED", FIXTURE))
        assert connection.execute(
            "SELECT outcome FROM football.product_result_recovery_state WHERE fixture_id=%s",
            (FIXTURE,),
        ).fetchone() == ("NOT_RETURNED",)
        connection.rollback()

        with pytest.raises(CheckViolation) as error:
            connection.execute(update, ("INVALID_OUTCOME", FIXTURE))
        assert error.value.diag.constraint_name == "product_result_recovery_state_outcome_check"
        connection.rollback()
        assert connection.execute(
            "SELECT outcome FROM football.product_result_recovery_state WHERE fixture_id=%s",
            (FIXTURE,),
        ).fetchone() == ("RESULT_UNAVAILABLE",)
