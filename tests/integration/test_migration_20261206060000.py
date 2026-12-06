"""The forecast-hiding backstop installs its deferred triggers and rolls back."""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206043000"
VERSION = "20261206060000"
TRIGGERS = """SELECT count(*) FROM pg_trigger
               WHERE tgname LIKE 'reject_forecast_hiding_resolution_%%' AND tgdeferrable
                 AND tginitdeferred"""


def test_backstop_triggers_are_deferred_and_reversible() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        assert connection.execute(TRIGGERS).fetchone() == (0,)
        _migrate(url, "up-to", VERSION)
        assert connection.execute(TRIGGERS).fetchone() == (2,)
        _migrate(url, "down-to", PREVIOUS)
        assert connection.execute(TRIGGERS).fetchone() == (0,)
