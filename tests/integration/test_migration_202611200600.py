"""A rolled-back merge leaves neither its decision nor new history records."""

import psycopg

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_team_merge import HISTORICAL, OPERATIONAL, _merge, _resolve, _seed
from tests.integration.test_team_merge_apply import (
    HISTORICAL_ONLY,
    _history,
    _make_history_eligible,
    _now,
)


def test_merge_history_trigger_rolls_back_with_the_decision() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        _seed(connection)
        _make_history_eligible(connection)
        connection.commit()
        before = _now(connection)
        historical = _history(connection, HISTORICAL, before)
        operational = _history(connection, OPERATIONAL, before)
        history_count = "SELECT count(*) FROM football.product_match_history_decisions"
        decisions = connection.execute(history_count).fetchone()

        _merge(connection, OPERATIONAL, HISTORICAL)
        assert _resolve(connection, HISTORICAL) == OPERATIONAL
        assert (HISTORICAL_ONLY, OPERATIONAL) in _history(connection, OPERATIONAL, _now(connection))
        assert connection.execute(history_count).fetchone() != decisions
        connection.rollback()

        assert _resolve(connection, HISTORICAL) == HISTORICAL
        assert _history(connection, HISTORICAL, _now(connection)) == historical
        assert _history(connection, OPERATIONAL, _now(connection)) == operational
        assert connection.execute(history_count).fetchone() == decisions
        assert connection.execute(
            "SELECT count(*) FROM football.product_team_merge_decisions"
        ).fetchone() == (0,)
