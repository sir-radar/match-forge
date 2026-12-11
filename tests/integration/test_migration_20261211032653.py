"""Migration 20261211032653: canonical_team_aliases table, constraints, and refresh trigger."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg import Connection


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def test_canonical_team_aliases_constraints_and_trigger(connection: Connection[Any]) -> None:
    team_id = uuid4()
    other_team_id = uuid4()
    comp_id = uuid4()
    season_id = uuid4()
    fixture_id = uuid4()
    kickoff = datetime(2026, 12, 10, 17, 45, tzinfo=UTC)

    connection.execute(
        "INSERT INTO football.teams (id, entity_kind) VALUES (%s, 'club'), (%s, 'club')",
        (team_id, other_team_id),
    )
    connection.execute(
        """INSERT INTO football.product_teams (team_id, name, country, updated_at)
           VALUES (%s, %s, %s, now()), (%s, %s, %s, now())""",
        (team_id, "FC Iberia 1999", "Georgia", other_team_id, "FK Crvena Zvezda", "Serbia"),
    )
    connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
    connection.execute(
        """INSERT INTO football.product_competitions
               (competition_id, name, country, continent, competition_type, season_label,
                fixtures_available, results_available, standings_available, h2h_available,
                forecast_available, xg_available, team_stats_available, availability_status,
                source_roles, updated_at, metadata_status)
           VALUES (%s, %s, 'Europe', 'Europe', 'CUP', '2026/27',
                   true, true, false, false, true, false, false, 'FORECAST_AVAILABLE',
                   '{}'::jsonb, now(), 'VERIFIED')""",
        (comp_id, "UEFA Europa Conference League"),
    )
    connection.execute(
        """INSERT INTO football.seasons (id, competition_id, start_date, end_date)
           VALUES (%s, %s, %s, %s)""",
        (season_id, comp_id, date(2026, 7, 1), date(2027, 6, 30)),
    )
    connection.execute(
        "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
        (fixture_id, comp_id, season_id),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures
               (fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                status, forecast_availability, identity_status, updated_at)
           VALUES (%s, %s, %s, %s, %s, 'SCHEDULED', 'FORECAST_AVAILABLE', 'VERIFIED', now())""",
        (fixture_id, comp_id, team_id, other_team_id, kickoff),
    )
    connection.execute(
        """INSERT INTO football.external_predictions
               (prediction_id, source_code, source_page, prediction_date, original_date_text,
                competition_text, home_team_text, away_team_text, market, selection,
                match_status, collected_at, revision_sha256)
           VALUES (%s, 'predictz', 'https://predictz.example/1', %s, '2026-12-10',
                   'Europa Conference League', 'Saburtalo Tbilisi', 'Crvena Zvezda',
                   '1X2', 'HOME', 'UNMATCHED', now(), repeat('a', 64))""",
        (uuid4(), date(2026, 12, 10)),
    )
    connection.execute(
        "DELETE FROM football.external_context_pending_days WHERE kickoff_day = %s",
        (date(2026, 12, 10),),
    )

    connection.execute(
        """INSERT INTO football.canonical_team_aliases
               (team_id, alias_name, normalized_name, alias_kind, confidence, provenance,
                recorded_by)
           VALUES (%s, 'Saburtalo Tbilisi', 'saburtalo tbilisi', 'CLUB_RENAME', 'CONFIRMED',
                   'test', 'test:migration')""",
        (team_id,),
    )

    queued = connection.execute(
        "SELECT 1 FROM football.external_context_pending_days WHERE kickoff_day = %s",
        (date(2026, 12, 10),),
    ).fetchone()
    assert queued == (1,)

    # Duplicate active alias on the same (team_id, normalized_name, provider_code) is rejected.
    with pytest.raises(psycopg.errors.UniqueViolation):
        connection.execute(
            """INSERT INTO football.canonical_team_aliases
                   (team_id, alias_name, normalized_name, alias_kind, confidence, provenance,
                    recorded_by)
               VALUES (%s, 'Saburtalo Tbilisi', 'saburtalo tbilisi', 'CLUB_RENAME', 'CONFIRMED',
                       'test', 'test:migration')""",
            (team_id,),
        )
