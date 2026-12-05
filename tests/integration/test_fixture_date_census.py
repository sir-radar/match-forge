"""The date census counts only the relevant serving statuses on either side of now."""

from datetime import timedelta

import psycopg
from football.product.fixture_date_audit import fixture_date_census

from tests.integration.test_fixture_same_event import IPSWICH_A, SPURS_A, _fixture, _seed
from tests.integration.test_team_identity_correction import isolated_database


def test_fixture_date_census_serving_counts() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        _seed(connection)
        cutoff = connection.execute("SELECT statement_timestamp()").fetchone()
        assert cutoff is not None
        past = cutoff[0] - timedelta(days=1)
        future = cutoff[0] + timedelta(days=1)
        _fixture(connection, 1, SPURS_A, IPSWICH_A, past, score=None, verified=True)
        _fixture(connection, 2, SPURS_A, IPSWICH_A, future, score=None, verified=True)
        _fixture(connection, 3, SPURS_A, IPSWICH_A, past, score=(2, 1), verified=True)
        _fixture(connection, 4, SPURS_A, IPSWICH_A, future, score=(1, 2), verified=True)
        postponed = _fixture(connection, 5, SPURS_A, IPSWICH_A, past, score=None, verified=True)
        connection.execute(
            "UPDATE football.product_fixtures SET status='POSTPONED' WHERE fixture_id=%s",
            (postponed,),
        )
        connection.commit()
        census = fixture_date_census(connection)
        assert census["past_scheduled"] == 1
        assert census["future_final"] == 1
