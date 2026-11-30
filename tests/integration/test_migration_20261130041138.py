"""History-decision refresh triggers are set-based and enqueue exactly what the row
triggers did.

The forecast trigger scanned upcoming fixtures once per inserted decision (about
2.4 ms each) and the external trigger scanned predictions once per decision; 28,000
decisions took minutes with the API stopped. The statement triggers compare each new
decision with its previous one and enqueue every affected upcoming fixture once.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from tests.integration.test_migration_20261129155821 import BEFORE, _goose, seed_v1_history
from tests.integration.test_team_identity_correction import isolated_database

FORECASTS = "SELECT fixture_id, generation FROM football.product_forecast_refresh_work ORDER BY 1"


def _scenario(c: psycopg.Connection[Any]) -> list[Any]:
    """Re-decide every seeded match eligible at a moved kickoff; return the queue delta."""
    before = dict(c.execute(FORECASTS).fetchall())
    c.execute(
        """INSERT INTO football.product_match_history_decisions (
               fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
               home_goals, away_goals, home_xg, away_xg, source_provider_code,
               source_snapshot_id, source_kickoff_precision, eligible, reason,
               source_known_at)
           SELECT DISTINCT ON (fixture_id) fixture_id, competition_id, home_team_id,
                  away_team_id, kickoff_at + interval '1 hour', home_goals, away_goals,
                  home_xg, away_xg, source_provider_code, source_snapshot_id,
                  source_kickoff_precision, true, 'test', source_known_at
           FROM football.product_match_history_decisions
           ORDER BY fixture_id, decided_at DESC"""
    )
    after = c.execute(FORECASTS).fetchall()
    c.rollback()
    return [(f, g - before.get(f, 0) > 0) for f, g in after if g != before.get(f)]


def test_statement_triggers_enqueue_what_the_row_triggers_did(tmp_path: Path) -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            seed_v1_history(c, tmp_path)
            # An upcoming verified fixture of a team in the seeded history.
            upcoming = c.execute(
                """INSERT INTO football.matches (id, competition_id, season_id)
                   SELECT gen_random_uuid(), competition_id, season_id FROM football.matches
                   LIMIT 1 RETURNING id"""
            ).fetchone()
            assert upcoming is not None
            c.execute(
                """INSERT INTO football.product_fixtures (
                       fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                       status, updated_at, forecast_availability, identity_status)
                   SELECT %s, competition_id, home_team_id, away_team_id,
                          %s, 'SCHEDULED', clock_timestamp(), 'NOT_ENOUGH_HISTORY',
                          'VERIFIED'
                   FROM football.product_team_match_history LIMIT 1""",
                (upcoming[0], datetime.now(UTC) + timedelta(days=7)),
            )
            c.commit()
        _goose(url, "up-to", "20261130032019")
        with psycopg.connect(url) as c:
            row_level = _scenario(c)
        _goose(url, "up-to", "20261130041138")
        with psycopg.connect(url) as c:
            statement_level = _scenario(c)
            kinds = dict(
                c.execute(
                    "SELECT tgname, tgtype & 1 FROM pg_trigger WHERE tgrelid ="
                    " 'football.product_match_history_decisions'::regclass"
                    " AND tgname LIKE 'enqueue_%'"
                ).fetchall()
            )
    assert row_level and statement_level == row_level
    assert kinds["enqueue_product_forecasts_for_history"] == 0
    assert kinds["enqueue_external_history_decisions"] == 0
    assert "enqueue_product_forecast_for_history" not in kinds
