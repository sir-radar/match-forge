"""product_teams.origin_country keeps the country a team ID was derived from."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

FILED, LATER, UNKNOWN = (UUID(int=n) for n in range(8700, 8703))


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with (
        psycopg.connect(os.environ["DATABASE_URL"]) as conn,
        conn.transaction(force_rollback=True),
    ):
        for team, country in ((FILED, "World"), (LATER, None), (UNKNOWN, None)):
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
            conn.execute(
                "INSERT INTO football.product_teams (team_id,name,country,updated_at) "
                "VALUES (%s,'Team',%s,clock_timestamp())",
                (team, country),
            )
        yield conn


def _origins(conn: psycopg.Connection[Any]) -> dict[UUID, tuple[str | None, str | None]]:
    rows = conn.execute(
        "SELECT team_id, country, origin_country FROM football.product_teams "
        "WHERE team_id = ANY(%s)",
        ([FILED, LATER, UNKNOWN],),
    ).fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


def test_origin_is_the_first_country_and_survives_corrections(
    connection: psycopg.Connection[Any],
) -> None:
    # An insert written by the previous build (no origin_country) records its country.
    assert _origins(connection) == {
        FILED: ("World", "World"),
        LATER: (None, None),
        UNKNOWN: (None, None),
    }
    connection.execute(
        "UPDATE football.product_teams SET country='Scotland' WHERE team_id IN (%s,%s)",
        (FILED, LATER),
    )
    connection.execute(
        "UPDATE football.product_teams SET country='Wales', origin_country=NULL WHERE team_id=%s",
        (FILED,),
    )
    assert _origins(connection) == {
        # A corrected country keeps the origin, even when a writer clears it.
        FILED: ("Wales", "World"),
        # The first country a team ever gets is its origin.
        LATER: ("Scotland", "Scotland"),
        UNKNOWN: (None, None),
    }
    # A deliberate origin correction still writes.
    connection.execute(
        "UPDATE football.product_teams SET origin_country='England' WHERE team_id=%s", (FILED,)
    )
    assert _origins(connection)[FILED] == ("Wales", "England")
