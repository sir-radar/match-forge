"""The merge decision contract admits ProductTeamNativeContinuityMergeV1, and rolls back."""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261205184104"
VERSION = "20261205192550"
CHECK = """SELECT pg_get_constraintdef(oid) FROM pg_constraint
            WHERE conname='product_team_merge_decisions_contract_check'"""


def test_contract_check_admits_native_continuity() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        assert "ProductTeamNativeContinuityMergeV1" not in connection.execute(CHECK).fetchone()[0]
        _migrate(url, "up-to", VERSION)
        assert "ProductTeamNativeContinuityMergeV1" in connection.execute(CHECK).fetchone()[0]
        _migrate(url, "down-to", PREVIOUS)
        assert "ProductTeamNativeContinuityMergeV1" not in connection.execute(CHECK).fetchone()[0]
