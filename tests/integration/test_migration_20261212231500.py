"""Same-match lineage across competition identities (#1172) is installed and rolls back.

A governed decision on copies filed under two competitions, with one club split, carries
lineage only at one exact kickoff with the other side the same team.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import psycopg

from tests.integration.test_fixture_same_event import (
    BODO,
    IPSWICH_A,
    LUDOGORETS,
    SATURDAY,
    SPURS_A,
    SPURS_B,
    _fixture,
    _seed,
)
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261212220000"
VERSION = "20261212231500"
OTHER_LEAGUE, OTHER_SEASON = UUID(int=49792), UUID(int=49793)


def test_cross_competition_lineage_is_installed_and_reversible() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _seed(c)
        real = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 3), verified=True)
        copy = _fixture(c, 2, SPURS_B, IPSWICH_A, SATURDAY, score=None, verified=False)
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (OTHER_LEAGUE,))
        c.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
            (OTHER_SEASON, OTHER_LEAGUE),
        )
        c.execute(
            """INSERT INTO football.product_competitions (competition_id,name,country,continent,
                   competition_type,season_label,availability_status,source_roles,updated_at)
               VALUES (%s,'Highland / Lowland','England','Europe','UNKNOWN','2026/2027',
                       'NOT_ENOUGH_HISTORY','{}'::jsonb,%s)""",
            (OTHER_LEAGUE, SATURDAY),
        )
        c.execute(
            "UPDATE football.product_fixtures SET competition_id=%s WHERE fixture_id=%s",
            (OTHER_LEAGUE, copy),
        )
        c.execute(
            "UPDATE football.matches SET competition_id=%s,season_id=%s WHERE id=%s",
            (OTHER_LEAGUE, OTHER_SEASON, copy),
        )
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
                   member_fixture_id,representative_fixture_id,resolution_status,
                   resolution_reason,evidence_json,evidence_sha256,resolution_version,active,
                   created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','test','{}',repeat('a',64),'test',true,
                       now())""",
            (real, copy, real),
        )

        def successor() -> UUID | None:
            row = c.execute(
                "SELECT successor_fixture_id FROM football.product_fixture_successor_chain(%s)",
                (copy,),
            ).fetchone()
            return row[0] if row else None

        assert successor() is None
        _migrate(url, "up-to", VERSION)
        assert successor() == real
        for change, value in (
            ("kickoff_at=%s", (SATURDAY + timedelta(hours=1),)),
            ("home_team_id=%s,away_team_id=%s", (BODO, LUDOGORETS)),
        ):
            with c.transaction(force_rollback=True):
                c.execute(
                    f"UPDATE football.product_fixtures SET {change} WHERE fixture_id=%s",
                    (*value, copy),
                )
                assert successor() is None, change
        _migrate(url, "down-to", PREVIOUS)
        assert successor() is None
