"""External predictions follow a successor only at their own kickoff."""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206123000"
VERSION = "20261206124500"


def _guarded(connection: psycopg.Connection[object]) -> bool:
    definition = connection.execute(
        "SELECT pg_get_functiondef('football.external_fixture_representative(uuid)'::regprocedure)"
    ).fetchone()[0]  # type: ignore[index]
    return "target.kickoff_at = member.kickoff_at" in definition or (
        "target.kickoff_at=member.kickoff_at" in definition
    )


def test_external_representative_kickoff_guard() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        assert not _guarded(connection)
        _migrate(url, "up-to", VERSION)
        assert _guarded(connection)
        _migrate(url, "down-to", PREVIOUS)
        assert not _guarded(connection)
