"""Same-day fixture lineage follows one pairing across kickoff times and rolls back."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206120002"
VERSION = "20261206120003"
COMPETITION, SEASON, OTHER_SEASON, HOME, AWAY = (UUID(int=n) for n in range(91000, 91005))
REAL, COPY = UUID(int=91010), UUID(int=91011)
KICKOFF = datetime(2026, 11, 21, 15, tzinfo=UTC)


def test_same_day_lineage_is_installed_and_reversible() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
        for season in (SEASON, OTHER_SEASON):
            c.execute(
                "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
                (season, COMPETITION),
            )
        c.execute(
            """INSERT INTO football.product_competitions (competition_id,name,country,
                   continent,competition_type,season_label,availability_status,source_roles,
                   updated_at)
               VALUES (%s,'Day League','Test','Other','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                       '{}'::jsonb,now())""",
            (COMPETITION,),
        )
        for team in (HOME, AWAY):
            c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
            c.execute(
                "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,now())",
                (team, f"Day {team.int}"),
            )
        # A parallel season row at another kickoff on the same day.
        late = KICKOFF.replace(hour=23, minute=59)
        copies = ((REAL, KICKOFF, SEASON), (COPY, late, OTHER_SEASON))
        for fixture, kickoff, season in copies:
            c.execute(
                "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
                (fixture, COMPETITION, season),
            )
            c.execute(
                """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                       away_team_id,kickoff_at,status,forecast_availability,updated_at,
                       identity_status)
                   VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',now(),'VERIFIED')""",
                (fixture, COMPETITION, HOME, AWAY, kickoff),
            )
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
                   member_fixture_id,representative_fixture_id,resolution_status,
                   resolution_reason,evidence_json,evidence_sha256,resolution_version,active,
                   created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','test','{}',repeat('a',64),'test',true,
                       now())""",
            (REAL, COPY, REAL),
        )
        representative = "SELECT football.external_fixture_representative(%s)"
        assert c.execute(representative, (COPY,)).fetchone() == (None,)
        _migrate(url, "up-to", VERSION)
        assert c.execute(representative, (COPY,)).fetchone() == (REAL,)
        _migrate(url, "down-to", PREVIOUS)
        assert c.execute(representative, (COPY,)).fetchone() == (None,)
