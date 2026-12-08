"""Canonical season identity (#941) is installed and rolls back.

A redirected parallel season row is the same season for same-match lineage; with no
redirect every season row is its own root.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261207043244"
VERSION = "20261207183414"
COMPETITION, SEASON, PARALLEL_SEASON, HOME, AWAY = (UUID(int=n) for n in range(91200, 91205))
REAL, COPY = UUID(int=91210), UUID(int=91211)
KICKOFF = datetime(2026, 3, 14, 15, 0, tzinfo=UTC)


def _fixture(c: psycopg.Connection[Any], fixture: UUID, kickoff: datetime, season: UUID) -> None:
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, COMPETITION, season),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',now(),'VERIFIED')""",
        (fixture, COMPETITION, HOME, AWAY, kickoff),
    )


def test_season_redirects_are_installed_and_reversible() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
        for season in (SEASON, PARALLEL_SEASON):
            c.execute(
                "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
                (season, COMPETITION),
            )
        c.execute(
            """INSERT INTO football.product_competitions (competition_id,name,country,
                   continent,competition_type,season_label,availability_status,source_roles,
                   updated_at)
               VALUES (%s,'Split League','Test','Other','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                       '{}'::jsonb,now())""",
            (COMPETITION,),
        )
        for team in (HOME, AWAY):
            c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
            c.execute(
                "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,now())",
                (team, f"Split {team.int}"),
            )
        _fixture(c, REAL, KICKOFF, SEASON)
        # The same match listed three days later under the provider's other season label.
        _fixture(c, COPY, KICKOFF + timedelta(days=3), PARALLEL_SEASON)
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
                   member_fixture_id,representative_fixture_id,resolution_status,
                   resolution_reason,evidence_json,evidence_sha256,resolution_version,active,
                   created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','test','{}',repeat('a',64),'test',true,
                       now())""",
            (REAL, COPY, REAL),
        )

        def successor() -> UUID | None:
            row = c.execute(
                "SELECT successor_fixture_id FROM football.product_fixture_successor_chain(%s)",
                (COPY,),
            ).fetchone()
            return row[0] if row else None

        assert successor() is None
        _migrate(url, "up-to", VERSION)
        roots = "SELECT football.product_season_root(%s), football.product_season_root(%s)"
        assert c.execute(roots, (SEASON, PARALLEL_SEASON)).fetchone() == (SEASON, PARALLEL_SEASON)
        assert successor() is None
        c.execute(
            """INSERT INTO football.season_redirects (source_season_id,target_season_id,
                   competition_root,season_key,policy_version,evidence)
               VALUES (%s,%s,%s,'2026:2026','CanonicalSeasonIdentityV1','{}')""",
            (PARALLEL_SEASON, SEASON, COMPETITION),
        )
        assert c.execute(roots, (SEASON, PARALLEL_SEASON)).fetchone() == (SEASON, SEASON)
        assert successor() == REAL
        _migrate(url, "down-to", PREVIOUS)
        assert successor() is None
        assert c.execute("SELECT to_regclass('football.season_redirects')").fetchone() == (None,)
