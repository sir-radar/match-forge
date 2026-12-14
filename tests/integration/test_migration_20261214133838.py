"""Name-derived World teams get their displayed country; their origin country stays World."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "infrastructure/migrations/20261214133838_name_derived_club_countries.sql"
)
AIRDRIE = UUID("5b2de215-0535-528e-8e9b-5d4de5adf466")
ALDOSIVI = UUID("58476920-fa1d-541c-97e2-83a5e3803e9d")
# Listed, but its ID was derived from another origin country: left alone.
AIRDRIE_UTD = UUID("4dcd62b3-e174-5ea0-add6-5d6cf6202a6e")
UNLISTED = UUID(int=8800)
TEAMS = [AIRDRIE, ALDOSIVI, AIRDRIE_UTD, UNLISTED]


def _section(name: str) -> str:
    up, down = MIGRATION.read_text().split("-- +goose Up", 1)[1].split("-- +goose Down", 1)
    return up if name == "up" else down


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with (
        psycopg.connect(os.environ["DATABASE_URL"]) as conn,
        conn.transaction(force_rollback=True),
    ):
        for team, origin in (
            (AIRDRIE, "World"),
            (ALDOSIVI, "World"),
            (AIRDRIE_UTD, "England"),
            (UNLISTED, "World"),
        ):
            conn.execute(
                "INSERT INTO football.teams (id) VALUES (%s) ON CONFLICT DO NOTHING", (team,)
            )
            conn.execute(
                """INSERT INTO football.product_teams
                       (team_id,name,country,origin_country,updated_at)
                   VALUES (%s,'Team','World',%s,clock_timestamp())
                   ON CONFLICT (team_id) DO UPDATE
                   SET country = 'World', origin_country = EXCLUDED.origin_country""",
                (team, origin),
            )
        yield conn


def _rows(conn: psycopg.Connection[Any]) -> dict[UUID, tuple[str, str]]:
    rows = conn.execute(
        "SELECT team_id, country, origin_country FROM football.product_teams "
        "WHERE team_id = ANY(%s)",
        (TEAMS,),
    ).fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


def test_displayed_country_changes_and_origin_stays(connection: psycopg.Connection[Any]) -> None:
    connection.execute(_section("up"))  # type: ignore[arg-type]
    assert _rows(connection) == {
        AIRDRIE: ("Scotland", "World"),
        ALDOSIVI: ("Argentina", "World"),
        AIRDRIE_UTD: ("World", "England"),
        UNLISTED: ("World", "World"),
    }
    connection.execute(_section("up"))  # type: ignore[arg-type]
    assert _rows(connection)[AIRDRIE] == ("Scotland", "World")

    connection.execute(_section("down"))  # type: ignore[arg-type]
    assert _rows(connection) == {
        AIRDRIE: ("World", "World"),
        ALDOSIVI: ("World", "World"),
        AIRDRIE_UTD: ("World", "England"),
        UNLISTED: ("World", "World"),
    }
