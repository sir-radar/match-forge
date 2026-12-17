"""Verify allow_negative_standings_points migration for points-deduction tables."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261217000827"
VERSION = "20261217011331"


def test_allow_negative_standings_points_migration() -> None:
    with isolated_database(PREVIOUS) as database_url:
        comp_id = str(uuid4())
        team_id = str(uuid4())
        snap_id = str(uuid4())
        now = datetime.now(UTC)

        with psycopg.connect(database_url) as conn:
            conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team_id,))
            conn.execute(
                """
                INSERT INTO football.product_competitions (
                    competition_id, name, country, continent, division, competition_type,
                    season_label, fixtures_available, results_available, standings_available,
                    h2h_available, forecast_available, xg_available, team_stats_available,
                    availability_status, source_roles, updated_at
                ) VALUES (
                    %s, 'Test League', 'Country', 'Europe', 1, 'LEAGUE', '2026',
                    true, true, true, false, false, false, false, 'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s
                )
                """,
                (comp_id, now),
            )
            conn.execute(
                """
                INSERT INTO football.product_teams (team_id, name, country, updated_at)
                VALUES (%s, 'Test FC', 'Country', %s)
                """,
                (team_id, now),
            )
            conn.execute(
                """
                INSERT INTO football.product_standings_snapshots (
                    snapshot_id, competition_id, season_label, stage, group_name,
                    source_provider_code, source_kind, captured_at, validation_status,
                    team_count, content_sha256
                ) VALUES (
                    %s, %s, '2026', '', '', 'soccerway', 'PROVIDER_OBSERVED',
                    %s, 'COMPLETE', 2, %s
                )
                """,
                (snap_id, comp_id, now, "a" * 64),
            )
            conn.commit()

            with pytest.raises(CheckViolation):
                conn.execute(
                    """
                    INSERT INTO football.product_standings_snapshot_entries (
                        snapshot_id, team_id, position, played, won, drawn, lost,
                        goals_for, goals_against, goal_difference, points
                    ) VALUES (%s, %s, 1, 5, 0, 0, 5, 1, 10, -9, -3)
                    """,
                    (snap_id, team_id),
                )
            conn.rollback()

            with pytest.raises(CheckViolation):
                conn.execute(
                    """
                    INSERT INTO football.product_standings (
                        competition_id, team_id, position, played, won, drawn, lost,
                        goals_for, goals_against, goal_difference, points,
                        source_provider_code, updated_at
                    ) VALUES (%s, %s, 1, 5, 0, 0, 5, 1, 10, -9, -3, 'soccerway', %s)
                    """,
                    (comp_id, team_id, now),
                )
            conn.rollback()

        _migrate(database_url, "up-to", VERSION)

        with psycopg.connect(database_url) as conn:
            conn.execute(
                """
                INSERT INTO football.product_standings_snapshot_entries (
                    snapshot_id, team_id, position, played, won, drawn, lost,
                    goals_for, goals_against, goal_difference, points
                ) VALUES (%s, %s, 1, 5, 0, 0, 5, 1, 10, -9, -3)
                """,
                (snap_id, team_id),
            )
            conn.execute(
                """
                INSERT INTO football.product_standings (
                    competition_id, team_id, position, played, won, drawn, lost,
                    goals_for, goals_against, goal_difference, points,
                    source_provider_code, updated_at
                ) VALUES (%s, %s, 1, 5, 0, 0, 5, 1, 10, -9, -12, 'soccerway', %s)
                """,
                (comp_id, team_id, now),
            )
            conn.commit()
            row = conn.execute(
                """SELECT points FROM football.product_standings
                   WHERE competition_id = %s AND team_id = %s""",
                (comp_id, team_id),
            ).fetchone()
            assert row == (-12,)
