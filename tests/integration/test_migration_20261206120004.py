"""The kickoff correction ledger is append-only, reversible once, and rolls back."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206120003"
VERSION = "20261206120004"
COMPETITION, HOME, AWAY, FIXTURE, SEASON = (UUID(int=n) for n in range(91200, 91205))
KICKOFF = datetime(2026, 11, 21, 15, tzinfo=UTC)


def test_kickoff_correction_ledger_is_installed_and_reversible() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
        c.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, COMPETITION)
        )
        c.execute(
            """INSERT INTO football.product_competitions (competition_id,name,country,
                   continent,competition_type,season_label,availability_status,source_roles,
                   updated_at)
               VALUES (%s,'Ledger League','Test','Other','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                       '{}'::jsonb,now())""",
            (COMPETITION,),
        )
        for team in (HOME, AWAY):
            c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
            c.execute(
                "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,now())",
                (team, f"Ledger {team.int}"),
            )
        c.execute("INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
                  (FIXTURE, COMPETITION, SEASON))  # fmt: skip
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',now())""",
            (FIXTURE, COMPETITION, HOME, AWAY, KICKOFF),
        )
        _migrate(url, "up-to", VERSION)
        request = uuid4()
        c.execute(
            """INSERT INTO football.fixture_kickoff_corrections (fixture_id,request_id,
                   resolution_version,status,prior_kickoff_at,kickoff_at,authority,evidence,actor)
               VALUES (%s,%s,'test','APPLIED',%s,%s,'SOCCERWAY','{}','test')""",
            (FIXTURE, request, KICKOFF, KICKOFF.replace(hour=16)),
        )
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute("UPDATE football.fixture_kickoff_corrections SET authority='OTHER'")
        c.execute(
            """UPDATE football.fixture_kickoff_corrections
               SET reversed_at=now(),reversal_request_id=%s""",
            (uuid4(),),
        )
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute(
                """UPDATE football.fixture_kickoff_corrections
                   SET reversed_at=now(),reversal_request_id=%s""",
                (uuid4(),),
            )
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute("DELETE FROM football.fixture_kickoff_corrections")
        _migrate(url, "down-to", PREVIOUS)
        assert c.execute(
            "SELECT to_regclass('football.fixture_kickoff_corrections')"
        ).fetchone() == (None,)
