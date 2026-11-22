"""Standings derived from MatchForge's eligible results (source ``matchforge_results``).

Used when a provider publishes no standings, and again after an official result
correction changes a derived table. Imported provider standings are never
recalculated here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.sync_support import _empty_standing

DERIVED = "matchforge_results"


def calculate_standings(
    connection: Connection[Any], competition_id: UUID, season_id: UUID, observed_at: datetime
) -> int:
    """Fall back to completed results when provider standings are unavailable."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT history.home_team_id, history.away_team_id,
                   history.home_goals, history.away_goals
            FROM football.product_eligible_match_history history
            JOIN football.matches m ON m.id = history.fixture_id
            WHERE history.competition_id = %s AND m.season_id = %s
              AND history.known_at <= %s
            ORDER BY history.kickoff_at, history.fixture_id
            """,
            (competition_id, season_id, observed_at),
        )
        matches = cursor.fetchall()
    if not matches:
        return 0
    table: dict[UUID, dict[str, int]] = {}
    for home_id, away_id, home_goals, away_goals in matches:
        home = table.setdefault(home_id, _empty_standing())
        away = table.setdefault(away_id, _empty_standing())
        home["played"] += 1
        away["played"] += 1
        home["goals_for"] += home_goals
        home["goals_against"] += away_goals
        away["goals_for"] += away_goals
        away["goals_against"] += home_goals
        if home_goals > away_goals:
            home["won"] += 1
            home["points"] += 3
            away["lost"] += 1
        elif away_goals > home_goals:
            away["won"] += 1
            away["points"] += 3
            home["lost"] += 1
        else:
            home["drawn"] += 1
            away["drawn"] += 1
            home["points"] += 1
            away["points"] += 1
    ranked = sorted(
        table.items(),
        key=lambda item: (
            -item[1]["points"],
            -(item[1]["goals_for"] - item[1]["goals_against"]),
            -item[1]["goals_for"],
            str(item[0]),
        ),
    )
    connection.execute(
        "DELETE FROM football.product_standings WHERE competition_id = %s", (competition_id,)
    )
    with connection.cursor() as cursor:
        for position, (team_id, row) in enumerate(ranked, start=1):
            cursor.execute(
                """
                INSERT INTO football.product_standings (
                    competition_id, team_id, position, played, won, drawn, lost,
                    goals_for, goals_against, goal_difference, points,
                    source_provider_code, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s)
                ON CONFLICT (competition_id, team_id) DO UPDATE SET
                    position = EXCLUDED.position, played = EXCLUDED.played,
                    won = EXCLUDED.won, drawn = EXCLUDED.drawn, lost = EXCLUDED.lost,
                    goals_for = EXCLUDED.goals_for, goals_against = EXCLUDED.goals_against,
                    goal_difference = EXCLUDED.goal_difference, points = EXCLUDED.points,
                    source_provider_code = EXCLUDED.source_provider_code,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    competition_id,
                    team_id,
                    position,
                    row["played"],
                    row["won"],
                    row["drawn"],
                    row["lost"],
                    row["goals_for"],
                    row["goals_against"],
                    row["goals_for"] - row["goals_against"],
                    row["points"],
                    DERIVED,
                    observed_at,
                ),
            )
        cursor.execute(
            """
            UPDATE football.product_competitions
            SET standings_available = true,
                source_roles = jsonb_set(source_roles, '{standings}',
                    '["api_football", "matchforge_results"]'::jsonb),
                updated_at = %s
            WHERE competition_id = %s
            """,
            (observed_at, competition_id),
        )
    return len(ranked)
