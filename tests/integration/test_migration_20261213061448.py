"""Migration 20261213061448: team aliases verified for a competition or country."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.identity.names import normalize_team_name
from football.product.external_prediction_association import load_known_team_index
from psycopg import Connection
from psycopg.rows import dict_row

MIGRATION = next(
    Path(__file__).resolve().parents[2].glob("infrastructure/migrations/20261213061448_*.sql")
)
UP, DOWN = MIGRATION.read_text().split("-- +goose Up", 1)[1].split("-- +goose Down", 1)
TEXT = r"'((?:[^']|'')*)'"
ROW = re.compile(
    rf"^    \('([0-9a-f-]{{36}})', {TEXT}, {TEXT}, {TEXT}, (?:NULL|{TEXT}), {TEXT}, "
    r"(?:NULL|'([0-9a-f-]{36})'),",
    re.MULTILINE,
)
INSERT = UP[UP.index("INSERT INTO football.canonical_team_aliases") :]
ROWS = [(UUID(m[0]), m[1].replace("''", "'"), m[4], UUID(m[6]) if m[6] else None) for m in
        ROW.findall(INSERT)]  # fmt: skip
TEAMS = sorted({team for team, *_ in ROWS}, key=str)
COMPETITIONS = sorted({row[3] for row in ROWS if row[3]}, key=str)


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"], row_factory=dict_row) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def team(connection: Connection[Any], team_id: UUID, name: str, country: str = "Test") -> None:
    connection.execute(
        "INSERT INTO football.teams (id, entity_kind) VALUES (%s,'club')", (team_id,)
    )
    connection.execute(
        "INSERT INTO football.product_teams (team_id,name,country,updated_at) "
        "VALUES (%s,%s,%s,now())",
        (team_id, name, country),
    )


def legacy(connection: Connection[Any], team_id: UUID, name: str, country: str | None) -> None:
    connection.execute(
        """INSERT INTO football.canonical_team_aliases (team_id,alias_name,normalized_name,
               alias_kind,country,confidence,provenance,recorded_by)
           VALUES (%s,%s,%s,'HISTORICAL_NAME',%s,'CONFIRMED','earlier review','task:1119')""",
        (team_id, name, normalize_team_name(name), country),
    )


def reviewed(connection: Connection[Any]) -> list[dict[str, Any]]:
    return connection.execute(
        "SELECT * FROM football.canonical_team_aliases WHERE recorded_by='task:1183' "
        "ORDER BY alias_id"
    ).fetchall()


def columns(connection: Connection[Any]) -> set[str]:
    return {
        row["column_name"]
        for row in connection.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='football' AND table_name='canonical_team_aliases'"
        )
    }


def test_rollback_and_reapply_keep_earlier_aliases(connection: Connection[Any]) -> None:
    kept, scoped = uuid4(), uuid4()
    team(connection, kept, "FC Iberia 1999", "Georgia")
    team(connection, scoped, "Elsewhere FC")
    legacy(connection, kept, "Saburtalo Tbilisi", "Georgia")
    competition = uuid4()
    connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
    connection.execute(
        """INSERT INTO football.canonical_team_aliases (team_id,alias_name,normalized_name,
               alias_kind,competition_id,confidence,provenance,recorded_by)
           VALUES (%s,'Elsewhere','elsewhere','PROVIDER_LABEL',%s,'CORROBORATED','learned','x')""",
        (scoped, competition),
    )

    connection.execute(DOWN.encode())
    assert {"scope", "competition_id", "team_category", "same_club_team_ids"} & columns(
        connection
    ) == set()
    [row] = connection.execute("SELECT * FROM football.canonical_team_aliases").fetchall()
    assert (row["team_id"], row["alias_name"]) == (kept, "Saburtalo Tbilisi")

    connection.execute(UP.encode())
    [row] = connection.execute(
        "SELECT * FROM football.canonical_team_aliases WHERE recorded_by='task:1119'"
    ).fetchall()
    assert (row["team_id"], row["scope"], row["country"]) == (kept, "COUNTRY", "Georgia")
    assert reviewed(connection) == []  # teams absent from this database are skipped


def test_scope_follows_the_row_and_one_club_may_hold_both(connection: Connection[Any]) -> None:
    club, competition = uuid4(), uuid4()
    team(connection, club, "Club")
    connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))

    def add(name: str, *, country: str | None = None, at: UUID | None = None, review=None):
        return connection.execute(
            """INSERT INTO football.canonical_team_aliases (team_id,alias_name,normalized_name,
                   alias_kind,country,competition_id,confidence,provenance,evidence,recorded_by)
               VALUES (%s,%s,%s,'ABBREVIATION',%s,%s,'CONFIRMED','test',%s::jsonb,'test')
               RETURNING scope""",
            (club, name, normalize_team_name(name), country, at, review or "{}"),
        ).fetchone()["scope"]

    assert add("Clubtown", country="Test") == "COUNTRY"
    assert add("Clubtown", country="Test", at=competition) == "COMPETITION"
    assert add("Club City", review='{"global_review": "test"}') == "GLOBAL"
    assert add("Club Town FC") == "UNSCOPED"
    with pytest.raises(psycopg.errors.UniqueViolation):
        add("Clubtown", at=competition)


def test_reviewed_aliases_are_scoped_evidenced_and_idempotent(
    connection: Connection[Any],
) -> None:
    assert ROWS and COMPETITIONS, "the migration lists no rows"
    for team_id in TEAMS:
        team(connection, team_id, f"Catalogue {team_id}")
    for competition in COMPETITIONS:
        connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
    connection.execute(INSERT.encode())
    rows = reviewed(connection)
    assert len(rows) == len(ROWS)
    for row in rows:
        assert row["normalized_name"] == normalize_team_name(row["alias_name"])
        evidence = row["evidence"]
        assert evidence.get("source_url", "").startswith("https://") or (
            evidence.get("extends_review") == "task:1119" and row["scope"] == "COMPETITION"
        )
        assert row["scope"] in {"COMPETITION", "COUNTRY"}
        assert row["team_id"] not in row["same_club_team_ids"]
        if row["scope"] == "COMPETITION":
            assert row["evidence"]["fixture_ids"]
        # A name one source misprints never applies to every source of a country.
        assert row["provider_code"] is None or row["scope"] == "COMPETITION"
    connection.execute(INSERT.encode())
    assert len(reviewed(connection)) == len(rows)


def test_a_namesake_keeps_its_identity(connection: Connection[Any]) -> None:
    for team_id in TEAMS:
        team(connection, team_id, f"Catalogue {team_id}")
    for competition in COMPETITIONS:
        connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
    label = next(name for _, name, provider, _ in ROWS if provider == "tips1960")
    namesake = uuid4()
    team(connection, namesake, label, "Wales")
    connection.execute(INSERT.encode())
    known = load_known_team_index(connection.cursor())
    holders = known[normalize_team_name(label)]
    assert namesake in holders and len(holders) == 2
    assert all(namesake not in claim.club for claim in known.claims[normalize_team_name(label)])
    merged = connection.execute(
        "SELECT football.product_team_merge_at(%s, statement_timestamp()) AS team_id", (namesake,)
    ).fetchone()
    assert merged is not None and merged["team_id"] == namesake
