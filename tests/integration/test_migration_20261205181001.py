"""Rehomed and same-slot fixtures are queued once for same-event reassessment.

Active moves whose fixture is served in the target competition are queued, and so
are fixtures sharing competition, kickoff and a team; a reversed move alone is not,
and a second run adds nothing.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from uuid import UUID

import psycopg

from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261205180000"
VERSION = "20261205181001"
ROOT, COPY = UUID(int=81200), UUID(int=81201)
ROOT_SEASON, COPY_SEASON = UUID(int=81202), UUID(int=81203)
HOME, AWAY = UUID(int=81204), UUID(int=81205)
MOVED, REVERSED = UUID(int=81210), UUID(int=81211)
TWIN_A, TWIN_B, OTHER_TEAM = UUID(int=81212), UUID(int=81213), UUID(int=81206)
KICKOFF = datetime(2026, 10, 3, 14, tzinfo=UTC)


def _goose(url: str, *arguments: str) -> None:
    subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, *arguments],
        check=True,
        capture_output=True,
        timeout=120,
    )


def _seed(c: psycopg.Connection) -> None:
    for competition, season in ((ROOT, ROOT_SEASON), (COPY, COPY_SEASON)):
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
        c.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
            (season, competition),
        )
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,'Bundesliga','Germany','Europe','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,%s)""",
        (ROOT, KICKOFF),
    )
    for team in (HOME, AWAY, OTHER_TEAM):
        c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        c.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,'Club',%s)",
            (team, KICKOFF),
        )
    for fixture, day in ((MOVED, 3), (REVERSED, 4)):
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, COPY, COPY_SEASON),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s)""",
            (fixture, ROOT, HOME, AWAY, KICKOFF.replace(day=day), KICKOFF),
        )
        c.execute(
            """INSERT INTO football.competition_fixture_moves
                   (redirect_id,relation,fixture_id,from_competition_id,to_competition_id)
               VALUES (%s,'product_fixtures',%s,%s,%s)""",
            (UUID(int=81220), fixture, COPY, ROOT),
        )
    for fixture, away, hour in ((TWIN_A, AWAY, 18), (TWIN_B, OTHER_TEAM, 18)):
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, ROOT, ROOT_SEASON),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s)""",
            (fixture, ROOT, HOME, away, KICKOFF.replace(hour=hour), KICKOFF),
        )
    c.execute(
        """UPDATE football.competition_fixture_moves SET reversed_at=clock_timestamp()
           WHERE fixture_id=%s""",
        (REVERSED,),
    )
    c.execute("DELETE FROM football.fixture_same_event_pending")


def _queued(url: str) -> list[UUID]:
    with psycopg.connect(url) as c:
        return [
            row[0]
            for row in c.execute(
                "SELECT fixture_id FROM football.fixture_same_event_pending ORDER BY fixture_id"
            )
        ]


def test_active_rehoming_moves_are_queued_once() -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            _seed(c)
        _goose(url, "up-to", VERSION)
        assert _queued(url) == [MOVED, TWIN_A, TWIN_B]
        _goose(url, "down-to", BEFORE)
        _goose(url, "up-to", VERSION)
        assert _queued(url) == [MOVED, TWIN_A, TWIN_B]
