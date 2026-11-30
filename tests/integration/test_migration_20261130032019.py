"""External prediction refresh on fixture changes is one set-based query per statement.

The row trigger queried external_prediction_effective once per changed fixture (about
12.5 ms each): 26,000 kickoff corrections cost 327 s with the API stopped. The
statement trigger enqueues the same predictions once, only for watched-column changes.
"""

from __future__ import annotations

import psycopg

from tests.integration.test_migration_20261130032020 import _goose
from tests.integration.test_team_identity_correction import isolated_database


def test_statement_trigger_replaces_the_row_trigger() -> None:
    with isolated_database("20261130032019") as url:
        with psycopg.connect(url) as c:
            triggers = dict(
                c.execute(
                    "SELECT tgname, tgtype & 1 FROM pg_trigger"
                    " WHERE tgrelid = 'football.product_fixtures'::regclass"
                    " AND tgname LIKE 'enqueue_external_fixture_change%'"
                ).fetchall()
            )
        assert triggers == {"enqueue_external_fixture_changes": 0}
        _goose(url, "down-to", "20261129203735")
        with psycopg.connect(url) as c:
            assert c.execute(
                "SELECT tgtype & 1 FROM pg_trigger WHERE tgname = 'enqueue_external_fixture_change'"
            ).fetchone() == (1,)
