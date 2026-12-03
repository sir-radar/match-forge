"""Keep disputed finals out of forecast-eligible history and settlement.

A finished fixture is disputed when a provider's latest scored regulation-time
final differs from the fixture's score (``football.product_result_disputes``). The
database opens and releases quarantines as observations and fixture results
change; this module previews and reconciles rows written before detection
existed, or after a trigger was bypassed.
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

_CANDIDATES = """
SELECT fixture_id, 'QUARANTINE' AS action FROM football.product_result_disputes dispute
 WHERE NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                    WHERE q.fixture_id = dispute.fixture_id
                      AND q.reason = 'PROVIDER_FINAL_DISAGREEMENT' AND q.released_at IS NULL)
UNION ALL
SELECT q.fixture_id, 'RELEASE' FROM football.product_result_quarantines q
 WHERE q.reason = 'PROVIDER_FINAL_DISAGREEMENT' AND q.released_at IS NULL
   AND NOT EXISTS (SELECT 1 FROM football.product_result_disputes dispute
                    WHERE dispute.fixture_id = q.fixture_id)
ORDER BY 1
"""

_PREVIEW = (
    """
SELECT candidate.fixture_id::text, candidate.action, competition.name AS competition,
       fixture.kickoff_at, fixture.home_score, fixture.away_score,
       dispute.disagreeing_finals,
       history.home_goals AS history_home, history.away_goals AS history_away,
       history.source_provider_code AS history_provider,
       eligible.fixture_id IS NOT NULL AS forecast_eligible
  FROM ("""
    + _CANDIDATES
    + """) candidate
  JOIN football.product_fixtures fixture USING (fixture_id)
  JOIN football.product_competitions competition USING (competition_id)
  LEFT JOIN football.product_result_disputes dispute USING (fixture_id)
  LEFT JOIN football.product_team_match_history history USING (fixture_id)
  LEFT JOIN football.product_eligible_match_history eligible USING (fixture_id)
 ORDER BY candidate.fixture_id
"""
)


def preview(connection: Connection[Any]) -> dict[str, Any]:
    """List the quarantines a reconciliation would open or release, without writing."""
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_PREVIEW).fetchall()
        open_count = cursor.execute(
            "SELECT count(*) AS n FROM football.product_result_quarantines"
            " WHERE released_at IS NULL"
        ).fetchone()
    for row in rows:
        row["kickoff_at"] = row["kickoff_at"].isoformat()
    return {
        "open_quarantines": open_count["n"] if open_count else 0,
        "to_quarantine": sum(row["action"] == "QUARANTINE" for row in rows),
        "to_release": sum(row["action"] == "RELEASE" for row in rows),
        "fixtures": rows,
    }


def reconcile(connection: Connection[Any]) -> dict[str, int]:
    """Open or release every quarantine the current evidence requires; idempotent."""
    counts = {"QUARANTINED": 0, "RELEASED": 0, "UNCHANGED": 0}
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("SELECT football.authorize_worker_publication()")
        fixtures = [row[0] for row in cursor.execute(_CANDIDATES).fetchall()]
        for fixture_id in fixtures:
            result = cursor.execute(
                "SELECT football.refresh_result_quarantine(%s)", (fixture_id,)
            ).fetchone()
            counts[str(result[0]) if result else "UNCHANGED"] += 1
    return counts
