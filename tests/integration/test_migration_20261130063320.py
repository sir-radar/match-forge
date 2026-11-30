"""Derived standings follow every history change, not only syncs and official results.

Identity merges, kickoff repairs and requalification appended history decisions but
never recalculated derived tables, so 247 of 328 were stale. A statement trigger now
queues the competition and the fixture reconciliation pass recalculates it; tables a
provider published are never replaced.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import psycopg
from football.product.derived_standings import DERIVED, refresh_pending_standings

from tests.integration.test_migration_20261129155821 import BEFORE, _goose, seed_v1_history
from tests.integration.test_team_identity_correction import isolated_database

PENDING = "SELECT competition_id FROM football.derived_standings_pending ORDER BY 1"


def test_history_change_queues_and_recalculates_only_derived_tables(tmp_path: Path) -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            seed_v1_history(c, tmp_path)
            competitions = [
                r[0]
                for r in c.execute(
                    "SELECT DISTINCT competition_id FROM football.product_team_match_history"
                    " ORDER BY 1"
                ).fetchall()
            ]
            derived, provider = competitions[0], competitions[-1]
            c.execute(
                "UPDATE football.product_competitions SET competition_type = 'LEAGUE',"
                " season_label = '2022' WHERE competition_id = ANY(%s)",
                (competitions,),
            )
            for competition, source in ((derived, DERIVED), (provider, "api_football")):
                c.execute(
                    """INSERT INTO football.product_standings (competition_id, team_id,
                           position, played, won, drawn, lost, goals_for, goals_against,
                           goal_difference, points, source_provider_code, updated_at)
                       SELECT %s, home_team_id, 1, 99, 0, 0, 0, 0, 0, 0, 0, %s, %s
                       FROM football.product_team_match_history WHERE competition_id = %s
                       LIMIT 1""",
                    (competition, source, datetime.now(UTC), competition),
                )
            c.commit()
        _goose(url, "up-to", "20261130063320")
        with psycopg.connect(url) as c:
            # Every derived table is queued once by the migration; provider tables never.
            assert c.execute(PENDING).fetchall() == [(derived,)]
            refresh_pending_standings(c)
            c.commit()
            assert c.execute(PENDING).fetchall() == []
            # A new history decision queues its derived competition again.
            c.execute(
                """INSERT INTO football.product_match_history_decisions (
                       fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                       home_goals, away_goals, home_xg, away_xg, source_provider_code,
                       source_snapshot_id, source_kickoff_precision, eligible, reason,
                       source_known_at)
                   SELECT fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                          home_goals, away_goals, home_xg, away_xg, source_provider_code,
                          source_snapshot_id, source_kickoff_precision, eligible, 'test',
                          source_known_at
                   FROM football.product_match_history_decisions
                   WHERE competition_id = ANY(%s)""",
                (competitions,),
            )
            c.commit()
            assert c.execute(PENDING).fetchall() == [(derived,)]
            provider_rows = c.execute(
                "SELECT played FROM football.product_standings WHERE competition_id = %s",
                (provider,),
            ).fetchall()
            assert provider_rows == [(99,)]
            refresh_pending_standings(c)
            c.commit()
            assert c.execute(PENDING).fetchall() == []
