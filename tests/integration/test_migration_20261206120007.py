"""A role without writes on product_fixture_successors can still write resolutions.

The successor table is written only by its owner's trigger (ownership matrix,
direct_writes false); before this migration the trigger ran as the caller and the
worker's resolution writes failed with permission denied.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import psycopg
import pytest

from scripts.v3_roles import load_matrix, writers
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206120006"
VERSION = "20261206120007"
COMPETITION, SEASON, HOME, AWAY, REAL, COPY = (UUID(int=n) for n in range(91300, 91306))


def _seed(c: psycopg.Connection[object]) -> None:
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, COMPETITION)
    )
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,'League','England','Europe','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,now())""",
        (COMPETITION,),
    )
    for team in (HOME, AWAY):
        c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        c.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,now())",
            (team, f"Team {team.int}"),
        )
    for fixture in (REAL, COPY):
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, COMPETITION, SEASON),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,forecast_availability,updated_at,
                   identity_status)
               VALUES (%s,%s,%s,%s,'2026-11-21 15:00Z','SCHEDULED','NOT_ENOUGH_HISTORY',now(),
                       'VERIFIED')""",
            (fixture, COMPETITION, HOME, AWAY),
        )


def _resolve_as(c: psycopg.Connection[object], role: str) -> None:
    with c.transaction():
        c.execute(f"SET LOCAL ROLE {role}")
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
                   member_fixture_id,representative_fixture_id,resolution_status,
                   selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
                   resolution_version,active,created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,'test','{}',repeat('a',64),
                       'OwnerFixtureDuplicateV1:test',true,now())""",
            (REAL, COPY, REAL, COMPETITION),
        )


def test_worker_resolution_writes_refresh_successors_as_owner() -> None:
    role = f"mf_successor_writer_{uuid4().hex[:8]}"
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _seed(c)
        c.execute(f"CREATE ROLE {role} NOLOGIN")
        try:
            c.execute(f"GRANT USAGE ON SCHEMA football TO {role}")
            c.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA football TO {role}")
            # Exactly the operating worker's writes from the ownership matrix.
            # The matrix also lists tables later migrations create; grant what exists here.
            for table, entry in load_matrix()["tables"].items():
                exists = c.execute("SELECT to_regclass(%s)", (f"football.{table}",)).fetchone()
                if "matchforge_worker" in writers(entry) and exists and exists[0]:
                    c.execute(f"GRANT INSERT, UPDATE, DELETE ON football.{table} TO {role}")
            c.execute(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA football TO {role}")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                _resolve_as(c, role)

            _migrate(url, "up-to", VERSION)
            _resolve_as(c, role)
            successor = c.execute(
                """SELECT successor_fixture_id FROM football.product_fixture_successors
                   WHERE member_fixture_id=%s""",
                (COPY,),
            ).fetchone()
            assert successor == (REAL,)

            _migrate(url, "down-to", PREVIOUS)
            secdef = c.execute(
                """SELECT prosecdef FROM pg_proc
                   WHERE oid='football.refresh_fixture_successors_on_resolution()'::regprocedure"""
            ).fetchone()
            assert secdef == (False,)
        finally:
            c.execute(f"DROP OWNED BY {role}")
            c.execute(f"DROP ROLE {role}")
