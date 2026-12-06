"""Visible fixture views leave serving unchanged; external representatives keep their kickoff."""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206120000"
VERSION = "20261206120001"
OBJECTS = (
    "football.product_unresolved_hidden_fixtures",
    "football.product_visible_fixtures",
    "football.fixture_visible_read_model",
)


def _present(connection: psycopg.Connection[object]) -> list[bool]:
    return [
        connection.execute("SELECT to_regclass(%s) IS NOT NULL", (name,)).fetchone()[0]  # type: ignore[index]
        for name in OBJECTS
    ] + [
        connection.execute(
            "SELECT to_regprocedure('football.product_duplicate_served_end(uuid)') IS NOT NULL"
        ).fetchone()[0]  # type: ignore[index]
    ]


def _serving(connection: psycopg.Connection[object]) -> list[tuple[object, ...]]:
    return connection.execute(
        "SELECT * FROM football.product_serving_fixtures ORDER BY fixture_id"
    ).fetchall()


def _guarded(connection: psycopg.Connection[object]) -> bool:
    definition = connection.execute(
        "SELECT pg_get_functiondef('football.external_fixture_representative(uuid)'::regprocedure)"
    ).fetchone()[0]  # type: ignore[index]
    return "target.kickoff_at = member.kickoff_at" in definition or (
        "target.kickoff_at=member.kickoff_at" in definition
    )


def test_visible_fixture_views() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        before = _serving(connection)
        assert _present(connection) == [False] * 4
        assert not _guarded(connection)
        _migrate(url, "up-to", VERSION)
        assert _guarded(connection)
        assert _present(connection) == [True] * 4
        assert _serving(connection) == before
        connection.execute("SELECT football.refresh_fixture_read_model()")
        # Every served row is listed once and labelled SERVED, on both routes.
        for view in ("product_visible_fixtures", "fixture_visible_read_model"):
            served = connection.execute(
                f"SELECT count(*), count(DISTINCT fixture_id) FROM football.{view} "  # noqa: S608
                "WHERE visibility_status = 'SERVED'"
            ).fetchone()
            assert served == (len(before), len(before))
        hidden = connection.execute(
            "SELECT count(*) FROM football.product_unresolved_hidden_fixtures h "
            "JOIN football.product_serving_fixtures s USING (fixture_id)"
        ).fetchone()
        assert hidden == (0,)

        _migrate(url, "down-to", PREVIOUS)
        assert _present(connection) == [False] * 4
        assert not _guarded(connection)
        assert _serving(connection) == before
