"""The recovery provider check admits Soccerway and still rejects unknown providers."""

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.integration.test_live_context import FIXTURE, KICKOFF, _seed_fixture
from tests.integration.test_team_identity_correction import isolated_database

INSERT = """INSERT INTO football.product_result_recovery_state
    (fixture_id,provider_code,purpose,outcome,first_checked_at,last_checked_at,next_check_at)
    VALUES (%s,%s,'RECOVERY','NOT_RETURNED',%s,%s,%s)"""


def test_soccerway_recovery_state_is_accepted_and_unknown_providers_are_not() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        _seed_fixture(connection)
        connection.execute(INSERT, (FIXTURE, "soccerway", KICKOFF, KICKOFF, KICKOFF))
        connection.commit()
        assert connection.execute(
            "SELECT provider_code FROM football.product_result_recovery_state WHERE fixture_id=%s",
            (FIXTURE,),
        ).fetchall() == [("soccerway",)]

        with pytest.raises(CheckViolation) as error:
            connection.execute(INSERT, (FIXTURE, "flashscore", KICKOFF, KICKOFF, KICKOFF))
        assert (
            error.value.diag.constraint_name == "product_result_recovery_state_provider_code_check"
        )
