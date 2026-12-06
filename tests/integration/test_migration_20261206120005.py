"""Same-match lineage (#887) is installed and rolls back.

Accepted predictions follow an automatic cross-kickoff decision across midnight, and a
same-day copy listed under a merged-away team identity is the same match.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206120004"
VERSION = "20261206120005"
COMPETITION, SEASON, OTHER_SEASON, HOME, AWAY, SPLIT_HOME = (
    UUID(int=n) for n in range(91100, 91106)
)
REAL, COPY, SPLIT_COPY = UUID(int=91110), UUID(int=91111), UUID(int=91112)
KICKOFF = datetime(2026, 11, 21, 23, 30, tzinfo=UTC)
AUTOMATIC = "FixtureCrossKickoffV1:00000000-0000-0000-0000-000000091120"


def _fixture(c: psycopg.Connection[Any], fixture: UUID, home: UUID, kickoff: datetime,
             season: UUID) -> None:  # fmt: skip
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, COMPETITION, season),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',now(),'VERIFIED')""",
        (fixture, COMPETITION, home, AWAY, kickoff),
    )


def _hide(c: psycopg.Connection[Any], member: UUID, version: str) -> None:
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               resolution_reason,evidence_json,evidence_sha256,resolution_version,active,
               created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','test','{}',repeat('a',64),%s,true,now())""",
        (REAL, member, REAL, version),
    )


def test_same_match_lineage_is_installed_and_reversible() -> None:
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
               VALUES (%s,'Night League','Test','Other','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                       '{}'::jsonb,now())""",
            (COMPETITION,),
        )
        for team in (HOME, AWAY, SPLIT_HOME):
            c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
            c.execute(
                "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,now())",
                (team, f"Night {team.int}"),
            )
        # The merge's own gate is tested in test_team_merge; seed only its outcome here.
        c.execute("SET session_replication_role = replica")
        c.execute(
            """INSERT INTO football.product_team_merge_decisions (disposition,survivor_team_id,
                   absorbed_team_id,evidence,evidence_sha256,approval_reference)
               VALUES ('MERGED',%s,%s,'{}',repeat('b',64),'test')""",
            (HOME, SPLIT_HOME),
        )
        c.execute("SET session_replication_role = DEFAULT")
        _fixture(c, REAL, HOME, KICKOFF, SEASON)
        # Listed an hour later, across midnight UTC, and kept by the automatic sweep.
        _fixture(c, COPY, HOME, KICKOFF + timedelta(hours=1), SEASON)
        _hide(c, COPY, AUTOMATIC)
        # Listed earlier that day in another season row under the merged-away home team.
        _fixture(c, SPLIT_COPY, SPLIT_HOME, KICKOFF - timedelta(hours=2), OTHER_SEASON)
        _hide(c, SPLIT_COPY, "test")

        def follows() -> list[tuple[UUID | None, UUID | None]]:
            return [
                c.execute(
                    """SELECT football.external_fixture_representative(%(f)s),
                              (SELECT successor_fixture_id
                               FROM football.product_fixture_successors
                               WHERE member_fixture_id=%(f)s)""",
                    {"f": member},
                ).fetchone()
                or (None, None)
                for member in (COPY, SPLIT_COPY)
            ]

        assert follows() == [(None, REAL), (None, None)]
        _migrate(url, "up-to", VERSION)
        assert follows() == [(REAL, REAL), (REAL, REAL)]
        _migrate(url, "down-to", PREVIOUS)
        assert follows() == [(None, REAL), (None, None)]
