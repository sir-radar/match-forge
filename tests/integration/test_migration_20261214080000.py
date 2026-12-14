"""Six club records filed under World get their domestic country; nothing else changes."""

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
    / "infrastructure/migrations/20261214080000_six_club_countries.sql"
)
AUXERRE = UUID("6cac623d-1546-5a91-b32c-885f377449b6")
FRANKFURT = UUID("bbd71fa3-4491-5702-b1f7-2f61fe13a958")
SITTARD = UUID("3703060c-584a-58db-bb45-aca361548c41")
UNLISTED = UUID(int=8600)


def _section(name: str) -> str:
    text = MIGRATION.read_text()
    up, down = text.split("-- +goose Up", 1)[1].split("-- +goose Down", 1)
    return up if name == "up" else down


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with (
        psycopg.connect(os.environ["DATABASE_URL"]) as conn,
        conn.transaction(force_rollback=True),
    ):
        for team, name, country in (
            (AUXERRE, "Auxerre", "World"),
            (FRANKFURT, "Eintracht Frankfurt", "World"),
            # Already corrected by someone else: kept as found, both ways.
            (SITTARD, "Fortuna Sittard", "Belgium"),
            (UNLISTED, "Unlisted", "World"),
        ):
            conn.execute(
                "INSERT INTO football.teams (id) VALUES (%s) ON CONFLICT DO NOTHING", (team,)
            )
            conn.execute(
                """INSERT INTO football.product_teams (team_id,name,country,updated_at)
                   VALUES (%s,%s,%s,clock_timestamp())
                   ON CONFLICT (team_id) DO UPDATE SET country = EXCLUDED.country""",
                (team, name, country),
            )
        yield conn


def _countries(conn: psycopg.Connection[Any]) -> dict[UUID, str]:
    rows = conn.execute(
        "SELECT team_id, country FROM football.product_teams WHERE team_id = ANY(%s)",
        ([AUXERRE, FRANKFURT, SITTARD, UNLISTED],),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def test_listed_world_records_gain_their_country_and_down_restores_only_those(
    connection: psycopg.Connection[Any],
) -> None:
    connection.execute(_section("up"))  # type: ignore[arg-type]
    assert _countries(connection) == {
        AUXERRE: "France",
        FRANKFURT: "Germany",
        SITTARD: "Belgium",
        UNLISTED: "World",
    }

    connection.execute(_section("up"))  # type: ignore[arg-type]
    assert _countries(connection)[AUXERRE] == "France"

    connection.execute(_section("down"))  # type: ignore[arg-type]
    assert _countries(connection) == {
        AUXERRE: "World",
        FRANKFURT: "World",
        SITTARD: "Belgium",
        UNLISTED: "World",
    }
