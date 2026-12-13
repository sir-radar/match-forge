"""SAME_IDENTITY rivalry links: the method check widens, keeps old writes and rolls back."""

from __future__ import annotations

from uuid import UUID

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261213130000"
VERSION = "20261213171827"
PREVIOUS_METHODS = ("NAME_COUNTRY", "NAME_VARIANT_MEETING", "ADMIN", "DISCOVERY_SOURCE")


def _bind(c: psycopg.Connection[object], number: int, method: str) -> None:
    team = UUID(int=7000 + number)
    c.execute("INSERT INTO football.teams (id) VALUES (%s) ON CONFLICT DO NOTHING", (team,))
    c.execute(
        "INSERT INTO football.product_teams (team_id,name,updated_at) "
        "VALUES (%s,'Club',clock_timestamp()) ON CONFLICT DO NOTHING",
        (team,),
    )
    c.execute(
        "INSERT INTO football.rivalry_team_bindings "
        "(club_key,team_id,status,method,evidence,decided_by) "
        "VALUES ('wikidata:Q1',%s,'ACTIVE',%s,'{}','test')",
        (team, method),
    )


def test_method_check_widens_and_rolls_back() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        c.execute(
            "INSERT INTO football.rivalry_clubs (club_key,name,country,aliases,normalized_aliases) "
            "VALUES ('wikidata:Q1','Club','Italy','{Club}','{club}')"
        )
        for number, method in enumerate(PREVIOUS_METHODS):
            _bind(c, number, method)
        with pytest.raises(psycopg.errors.CheckViolation):
            _bind(c, 20, "SAME_IDENTITY")
        _migrate(url, "up-to", VERSION)
        for number, method in enumerate(PREVIOUS_METHODS, start=10):
            _bind(c, number, method)  # the previous build's writes
        _bind(c, 20, "SAME_IDENTITY")
        with pytest.raises(psycopg.errors.CheckViolation):
            _bind(c, 21, "GUESS")
        _migrate(url, "down-to", PREVIOUS)
        rows = c.execute(
            "SELECT count(*), count(*) FILTER (WHERE method='SAME_IDENTITY') "
            "FROM football.rivalry_team_bindings"
        ).fetchone()
        assert rows == (8, 0)
