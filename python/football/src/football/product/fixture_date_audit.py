"""Read-only census of fixture date inconsistencies."""

from __future__ import annotations

from typing import Any

from psycopg import Connection

DATE_COUNTS = """
    WITH outside_product AS (
        SELECT count(*) AS fixtures
        FROM football.product_fixtures f
        JOIN football.matches m ON m.id=f.fixture_id
        JOIN football.seasons s ON s.id=m.season_id
        WHERE (f.kickoff_at AT TIME ZONE 'UTC')::date NOT BETWEEN
              COALESCE(s.start_date,'-infinity') AND COALESCE(s.end_date,'infinity')
    ), outside_history AS (
        SELECT count(*) AS history
        FROM football.product_team_match_history h
        JOIN football.matches m ON m.id=h.fixture_id
        JOIN football.seasons s ON s.id=m.season_id
        WHERE (h.kickoff_at AT TIME ZONE 'UTC')::date NOT BETWEEN
              COALESCE(s.start_date,'-infinity') AND COALESCE(s.end_date,'infinity')
    ), split_round AS (
        SELECT count(*) AS same_round_groups FROM (
            SELECT m.season_id,f.competition_id,f.home_team_id,f.away_team_id,f.round_name
            FROM football.product_fixtures f
            JOIN football.matches m ON m.id=f.fixture_id
            WHERE NULLIF(f.round_name,'') IS NOT NULL
            GROUP BY 1,2,3,4,5
            HAVING count(DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date)>1
        ) rounds
    ), serving AS (
        SELECT count(*) FILTER (
                   WHERE f.status='SCHEDULED' AND f.kickoff_at<statement_timestamp()
               ) AS past_scheduled,
               count(*) FILTER (
                   WHERE f.status IN ('FINISHED','AWARDED') AND f.kickoff_at>statement_timestamp()
               ) AS future_final
        FROM football.product_serving_fixtures f
        WHERE (f.status='SCHEDULED' AND f.kickoff_at<statement_timestamp())
           OR (f.status IN ('FINISHED','AWARDED') AND f.kickoff_at>statement_timestamp())
    )
    SELECT * FROM outside_product CROSS JOIN outside_history CROSS JOIN split_round
    CROSS JOIN serving
"""

HISTORY_MISMATCHES = """
    SELECT f.fixture_id::text, f.kickoff_at::text, h.kickoff_at::text,
           h.source_provider_code, h.source_snapshot_id::text
    FROM football.product_serving_fixtures f
    JOIN football.product_team_match_history h USING (fixture_id)
    WHERE (f.kickoff_at AT TIME ZONE 'UTC')::date <>
          (h.kickoff_at AT TIME ZONE 'UTC')::date
    ORDER BY f.fixture_id
"""


def fixture_date_census(connection: Connection[Any]) -> dict[str, Any]:
    """Inventory candidates in one stable snapshot without treating them as errors."""
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        counts = connection.execute(DATE_COUNTS).fetchone()
        mismatches = connection.execute(HISTORY_MISMATCHES).fetchall()
    assert counts is not None
    names = (
        "fixtures_outside_season",
        "history_outside_season",
        "same_round_groups",
        "past_scheduled",
        "future_final",
    )
    return dict(zip(names, counts, strict=True)) | {
        "serving_history_date_mismatches": mismatches,
    }
