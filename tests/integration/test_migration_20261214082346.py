"""Club records filed under World get their one domestic country; nothing else changes."""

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
    / "infrastructure/migrations/20261214082346_world_club_countries.sql"
)
KUKESI = UUID("61bdfb40-12ae-5261-a597-8531529ae32c")
HEIDENHEIM = UUID("2759f9f2-2b96-5e5a-bf51-0d539644e653")
PARTIZANI = UUID("2c88fda8-ace6-5214-a29f-1eb689d3f4cd")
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
            (KUKESI, "FK Kukesi", "World"),
            (HEIDENHEIM, "1. FC Heidenheim", "World"),
            # Already corrected by someone else: kept as found, both ways.
            (PARTIZANI, "Partizani", "Belgium"),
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
        ([KUKESI, HEIDENHEIM, PARTIZANI, UNLISTED],),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def test_listed_world_records_gain_their_country_and_down_restores_only_those(
    connection: psycopg.Connection[Any],
) -> None:
    connection.execute(_section("up"))  # type: ignore[arg-type]
    assert _countries(connection) == {
        KUKESI: "Albania",
        HEIDENHEIM: "Germany",
        PARTIZANI: "Belgium",
        UNLISTED: "World",
    }

    connection.execute(_section("up"))  # type: ignore[arg-type]
    assert _countries(connection)[KUKESI] == "Albania"

    connection.execute(_section("down"))  # type: ignore[arg-type]
    assert _countries(connection) == {
        KUKESI: "World",
        HEIDENHEIM: "World",
        PARTIZANI: "Belgium",
        UNLISTED: "World",
    }
