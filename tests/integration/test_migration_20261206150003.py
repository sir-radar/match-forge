"""Consolidated fixture statistics (#883): the function exists, a fixture still
resolves to itself, and the migration rolls back to the original decision path."""

from __future__ import annotations

from uuid import UUID

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206150002"
VERSION = "20261206150003"


def test_consolidated_fixture_and_rollback() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _migrate(url, "up-to", VERSION)
        fixture = UUID(int=91601)
        assert c.execute("SELECT football.consolidated_fixture(%s)", (fixture,)).fetchone() == (
            fixture,
        )
        _migrate(url, "down-to", PREVIOUS)
        assert c.execute(
            "SELECT to_regprocedure('football.consolidated_fixture(uuid)')"
        ).fetchone() == (None,)
        assert c.execute(
            "SELECT to_regprocedure('football.decide_fixture_statistics(jsonb)')"
        ).fetchone() != (None,)
