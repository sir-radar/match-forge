"""Import progress records its parser; existing rows keep meaning their resource's parser.

docs/architecture/provider-integrity-center.md, PR 10 (stale rows never re-parsed).
"""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261205180000"
VERSION = "20261205184104"
COLUMN = """SELECT is_nullable FROM information_schema.columns
             WHERE table_schema='football' AND table_name='product_history_resource_imports'
               AND column_name='parser_version'"""


def test_parser_version_column_is_nullable_and_absent_before() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        assert connection.execute(COLUMN).fetchone() is None
        _migrate(url, "up-to", VERSION)
        assert connection.execute(COLUMN).fetchone() == ("YES",)
        _migrate(url, "down-to", PREVIOUS)
        assert connection.execute(COLUMN).fetchone() is None
