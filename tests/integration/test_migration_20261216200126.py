"""Verify stage/group/season scope migration on football.product_standings."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import UniqueViolation

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216193407"
VERSION = "20261216200126"


def _seed_competition_and_teams(conn: psycopg.Connection[object]) -> tuple[str, str, str]:
    comp_id = str(uuid4())
    team_a = str(uuid4())
    team_b = str(uuid4())
    conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
    conn.execute(
        """INSERT INTO football.product_competitions (
               competition_id, name, country, continent, competition_type,
               season_label, availability_status, source_roles, updated_at
           ) VALUES (%s, 'Test Cup', 'Europe', 'Europe', 'CUP', '2026',
                     'NO_STANDINGS', '{}'::jsonb, now())""",
        (comp_id,),
    )
    for team_id, name in ((team_a, "Team A"), (team_b, "Team B")):
        conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team_id,))
        conn.execute(
            "INSERT INTO football.product_teams (team_id, name, updated_at) VALUES (%s, %s, now())",
            (team_id, name),
        )
    conn.commit()
    return comp_id, team_a, team_b


def test_standings_stage_group_season_migration() -> None:
    with isolated_database(PREVIOUS) as dsn:
        with psycopg.connect(dsn) as conn:
            comp_id, team_a, team_b = _seed_competition_and_teams(conn)
            conn.execute(
                """INSERT INTO football.product_standings (
                       competition_id, team_id, position, played, won, drawn, lost,
                       goals_for, goals_against, goal_difference, points,
                       source_provider_code, updated_at
                   ) VALUES (%s, %s, 1, 1, 1, 0, 0, 2, 0, 2, 3, 'api_football', now())""",
                (comp_id, team_a),
            )
            conn.commit()

        _migrate(dsn, "up-to", VERSION)

        with psycopg.connect(dsn) as conn:
            row = conn.execute(
                """SELECT stage, group_name, season_label
                   FROM football.product_standings
                   WHERE competition_id = %s AND team_id = %s""",
                (comp_id, team_a),
            ).fetchone()
            assert row == ("", "", "")

            # Previous-build write without stage/group_name/season_label continues to succeed.
            conn.execute(
                """INSERT INTO football.product_standings (
                       competition_id, team_id, position, played, won, drawn, lost,
                       goals_for, goals_against, goal_difference, points,
                       source_provider_code, updated_at
                   ) VALUES (%s, %s, 2, 1, 0, 0, 1, 0, 2, -2, 0, 'api_football', now())
                   ON CONFLICT (competition_id, team_id) DO UPDATE SET
                       position = EXCLUDED.position,
                       points = EXCLUDED.points,
                       updated_at = EXCLUDED.updated_at""",
                (comp_id, team_b),
            )
            conn.commit()

            # Two teams in the same competition can both hold position 1 in distinct groups.
            conn.execute(
                """INSERT INTO football.product_standings (
                       competition_id, team_id, position, played, won, drawn, lost,
                       goals_for, goals_against, goal_difference, points,
                       source_provider_code, updated_at, stage, group_name, season_label
                   ) VALUES (%s, %s, 1, 1, 1, 0, 0, 2, 0, 2, 3, 'api_football', now(),
                             'GROUP', 'group a', '2026')
                   ON CONFLICT (competition_id, team_id) DO UPDATE SET
                       position = EXCLUDED.position,
                       stage = EXCLUDED.stage,
                       group_name = EXCLUDED.group_name,
                       season_label = EXCLUDED.season_label""",
                (comp_id, team_a),
            )
            conn.execute(
                """INSERT INTO football.product_standings (
                       competition_id, team_id, position, played, won, drawn, lost,
                       goals_for, goals_against, goal_difference, points,
                       source_provider_code, updated_at, stage, group_name, season_label
                   ) VALUES (%s, %s, 1, 1, 1, 0, 0, 3, 1, 2, 3, 'api_football', now(),
                             'GROUP', 'group b', '2026')
                   ON CONFLICT (competition_id, team_id) DO UPDATE SET
                       position = EXCLUDED.position,
                       stage = EXCLUDED.stage,
                       group_name = EXCLUDED.group_name,
                       season_label = EXCLUDED.season_label""",
                (comp_id, team_b),
            )
            conn.commit()

            # Duplicate position within the same (competition_id, stage, group_name) is rejected.
            with pytest.raises(UniqueViolation):
                conn.execute(
                    """UPDATE football.product_standings
                       SET group_name = 'group a'
                       WHERE competition_id = %s AND team_id = %s""",
                    (comp_id, team_b),
                )
            conn.rollback()
