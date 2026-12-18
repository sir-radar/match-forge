"""Standings derived from MatchForge's eligible results (source ``matchforge_results``).

Used when a provider publishes no standings, and again after an official result
correction changes a derived table. Imported provider standings are never
recalculated here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.identity.resolver import IdentityResolver
from football.product.domain import stable_id
from football.product.standings_snapshots import lock_competition_for_standings
from football.product.sync_support import _empty_standing

DERIVED = "matchforge_results"


def calculate_standings(
    connection: Connection[Any], competition_id: UUID, season_id: UUID, observed_at: datetime
) -> int:
    """Fall back to completed results when provider standings are unavailable.

    Reads only the season's matches: callers hold the identity lock, and the
    whole-history view made every other provider job wait for this one.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT history.home_team_id, history.away_team_id,
                   history.home_goals, history.away_goals
            FROM football.product_eligible_fixture_history_at(
                statement_timestamp(),
                ARRAY(SELECT m.id FROM football.matches m WHERE m.season_id = %s)
            ) history
            WHERE history.competition_id = %s AND history.known_at <= %s
            ORDER BY history.kickoff_at, history.fixture_id
            """,
            (season_id, competition_id, observed_at),
        )
        matches = cursor.fetchall()
    if not matches:
        return 0
    # One row per team: results recorded under a merged-away ID count for its team.
    teams = IdentityResolver(connection).teams({t for row in matches for t in row[:2]})
    matches = [(teams[home], teams[away], *goals) for home, away, *goals in matches]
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
    lock_competition_for_standings(connection, competition_id)
    existing_provider = connection.execute(
        """
        SELECT 1
        FROM football.product_standings
        WHERE competition_id = %s
          AND source_provider_code <> %s
        LIMIT 1
        """,
        (competition_id, DERIVED),
    ).fetchone()
    if existing_provider is not None:
        return 0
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


STANDINGS_BATCH = 20


def recalculate_derived_standings(connection: Connection[Any], competition_id: UUID) -> int:
    """Recalculate one league's derived table for its current season, never a provider's.

    The serving table has one season per competition, so only the competition's own
    season is republished; a table imported from a provider is never replaced.
    """
    row = connection.execute(
        """SELECT season_label FROM football.product_competitions
           WHERE competition_id = %s AND competition_type = 'LEAGUE'""",
        (competition_id,),
    ).fetchone()
    if row is None or not str(row[0] or "").isdecimal():
        return 0
    sources = {
        source
        for (source,) in connection.execute(
            "SELECT DISTINCT source_provider_code FROM football.product_standings"
            " WHERE competition_id = %s",
            (competition_id,),
        )
    }
    if sources - {DERIVED}:
        return 0
    season = stable_id("season", competition_id, int(row[0]))
    return calculate_standings(connection, competition_id, season, datetime.now(UTC))


def refresh_pending_standings(connection: Connection[Any], batch: int = STANDINGS_BATCH) -> int:
    """Recalculate the derived tables whose history changed since they were published."""
    claimed = connection.execute("SELECT football.claim_derived_standings(%s)", (batch,)).fetchone()
    competitions = claimed[0] if claimed is not None else []
    return sum(recalculate_derived_standings(connection, c) for c in competitions)
