"""Model readers admit only regulation-90 scores, judged by what was known at the knowledge
cutoff: a later extra-time basis drops the fact from later reads but never from earlier ones."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from football.forecasting.family_views import load_qualified_facts
from football.product.fixture_attribution import fixture_attribution
from psycopg import Connection

from tests.integration.test_migration_20261122024430 import writes_allowed
from tests.integration.test_operational_provider_sync import _finished_with_history, connection

__all__ = ["connection", "writes_allowed"]

WINDOW = "SELECT fixture_id FROM football.science_match_window(%s, %s)"
HISTORY = "SELECT fixture_id FROM football.science_qualified_history(%s, %s, %s, %s)"


def _now(connection: Connection[Any]) -> Any:
    row = connection.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    return row[0]


def _set(connection: Connection[Any], fixture_id: UUID, snapshot_id: UUID, **values: Any) -> None:
    with fixture_attribution(connection, snapshot_id):
        for column, value in values.items():
            connection.execute(
                f"UPDATE football.product_fixtures SET {column} = %s WHERE fixture_id = %s",
                (value, fixture_id),
            )


def test_model_readers_keep_regulation_scores_point_in_time(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _, fixture_id, snapshot_id, _ = _finished_with_history(connection, tmp_path)
    row = connection.execute(
        "SELECT home_team_id, away_team_id, kickoff_at, competition_id "
        "FROM football.product_fixtures WHERE fixture_id = %s",
        (fixture_id,),
    ).fetchone()
    assert row is not None
    home, away, kickoff, competition = row
    connection.execute(
        "INSERT INTO football.science_access_boundaries (label_cutoff, authorization_reference) "
        "VALUES ('2099-01-01Z', 'test')"
    )
    football_cutoff = kickoff + timedelta(days=7)
    window_from = kickoff - timedelta(days=1)

    def reads(knowledge: Any) -> tuple[bool, bool, bool]:
        window = connection.execute(WINDOW, (window_from, knowledge)).fetchall()
        history = connection.execute(HISTORY, (home, away, football_cutoff, knowledge)).fetchall()
        facts = load_qualified_facts(connection, home, away, football_cutoff, knowledge).facts
        return (
            (fixture_id,) in window,
            (fixture_id,) in history,
            fixture_id in {fact.fixture_id for fact in facts},
        )

    regulation = _now(connection)
    assert reads(regulation) == (True, True, True)

    # A later extra-time basis removes the fact from later reads only.
    _set(connection, fixture_id, snapshot_id, result_score_basis="EXTRA_TIME")
    extra_time = _now(connection)
    assert reads(extra_time) == (False, False, False)
    assert reads(regulation) == (True, True, True)

    # An unknown basis: a cup fact stays out unless a finished regulation-90 observation
    # known by then vouches for it; a league fact is admitted.
    _set(connection, fixture_id, snapshot_id, result_score_basis="UNKNOWN")
    connection.execute(
        "UPDATE football.product_competitions SET competition_type = 'CUP' "
        "WHERE competition_id = %s",
        (competition,),
    )
    vouched = _now(connection)
    assert reads(vouched) == (True, True, True)
    connection.execute(
        "UPDATE football.product_provider_fixture_observations SET result_score_basis = 'UNKNOWN' "
        "WHERE canonical_fixture_id = %s",
        (fixture_id,),
    )
    assert reads(_now(connection)) == (False, False, False)
    connection.execute(
        "UPDATE football.product_competitions SET competition_type = 'LEAGUE' "
        "WHERE competition_id = %s",
        (competition,),
    )
    assert reads(_now(connection)) == (True, True, True)
    # The earlier reads are unchanged by every later change.
    assert reads(regulation) == (True, True, True)
    assert reads(extra_time) == (False, False, False)
