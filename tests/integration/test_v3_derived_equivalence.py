"""R10: standings maintained incrementally by result corrections equal a full rebuild."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.derived_standings import calculate_standings
from psycopg import Connection

from tests.integration.test_migration_20261122024430 import (
    OPERATIONAL_KICKOFF,
    _feed,
    _scope,
    _sync,
    writes_allowed,
)
from tests.integration.test_operational_provider_sync import _finished_with_history
from tests.integration.test_team_identity_correction import isolated_database

__all__ = ["connection", "writes_allowed"]


@pytest.fixture(scope="module")
def _equivalence_database() -> Iterator[str]:
    with isolated_database() as url:
        yield url


@pytest.fixture
def connection(_equivalence_database: str) -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(_equivalence_database) as database_connection,
        database_connection.transaction(force_rollback=True),
    ):
        yield database_connection


STANDINGS = """SELECT team_id,played,won,drawn,lost,goals_for,goals_against,points
                 FROM football.product_standings WHERE competition_id=%s ORDER BY team_id"""


def _scope_ids(connection: Connection[Any], fixture_id: UUID) -> tuple[UUID, UUID]:
    row = connection.execute(
        """SELECT f.competition_id, m.season_id FROM football.product_fixtures f
             JOIN football.matches m ON m.id=f.fixture_id WHERE f.fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def _full_rebuild(connection: Connection[Any], competition: UUID, season: UUID) -> list[Any]:
    with connection.transaction(force_rollback=True):
        now = connection.execute("SELECT clock_timestamp()").fetchone()
        assert now is not None
        calculate_standings(connection, competition, season, now[0] + timedelta(seconds=1))
        return connection.execute(STANDINGS, (competition,)).fetchall()


def test_correction_maintained_standings_equal_a_full_rebuild(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    competition, season = _scope_ids(connection, fixture_id)
    connection.execute(
        """INSERT INTO football.product_result_quarantines (fixture_id,reason,evidence)
           VALUES (%s,'PROVIDER_FINAL_DISAGREEMENT','{}')""",
        (fixture_id,),
    )
    # The served 2-1 is corrected to 0-0 by the organizer; a later fetch without a
    # verified revision cannot replace that official final (covered elsewhere).
    feed = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 0, 0))
    assert _sync(connection, tmp_path, feed)["official_results"]["applied"] == 1
    incremental = connection.execute(STANDINGS, (competition,)).fetchall()
    assert [row[1:] for row in incremental] == [(1, 0, 1, 0, 0, 0, 1)] * 2
    assert incremental == _full_rebuild(connection, competition, season)


HISTORY = """SELECT fixture_id,home_goals,away_goals FROM football.product_team_match_history
             ORDER BY fixture_id"""


def test_correction_propagates_once_and_an_unchanged_replay_changes_nothing(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    competition, season = _scope_ids(connection, fixture_id)
    connection.execute(
        """INSERT INTO football.product_result_quarantines (fixture_id,reason,evidence)
           VALUES (%s,'PROVIDER_FINAL_DISAGREEMENT','{}')""",
        (fixture_id,),
    )
    others_before = [row for row in connection.execute(HISTORY).fetchall() if row[0] != fixture_id]
    effects_before = connection.execute(
        "SELECT count(*) FROM football.product_fixture_effects WHERE fixture_id=%s", (fixture_id,)
    ).fetchone()
    feed = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 0, 0))
    assert _sync(connection, tmp_path, feed)["official_results"]["applied"] == 1

    # The correction reaches the fixture, its team history and eligible history.
    assert connection.execute(
        "SELECT home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == (0, 0)
    assert connection.execute(
        "SELECT home_goals,away_goals FROM football.product_team_match_history WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == (0, 0)
    assert connection.execute(
        """SELECT home_goals,away_goals FROM football.product_eligible_history_at(
               clock_timestamp()) WHERE fixture_id=%s""",
        (fixture_id,),
    ).fetchone() == (0, 0)
    # No unrelated history row moved, and the score change is journalled once.
    assert [row for row in connection.execute(HISTORY).fetchall() if row[0] != fixture_id] == (
        others_before
    )
    effects = connection.execute(
        """SELECT old_home_score,old_away_score,new_home_score,new_away_score
           FROM football.product_fixture_effects WHERE fixture_id=%s ORDER BY effect_id""",
        (fixture_id,),
    ).fetchall()
    assert effects_before is not None
    corrected = effects[effects_before[0] :]
    assert [row for row in corrected if row[2:] == (0, 0) and row[:2] != (0, 0)] == [(2, 1, 0, 0)]

    # Replaying the same official feed applies nothing and leaves every derived row as is.
    standings = connection.execute(STANDINGS, (competition,)).fetchall()
    history = connection.execute(HISTORY).fetchall()
    assert _sync(connection, tmp_path, feed)["official_results"]["applied"] == 0
    assert connection.execute(
        "SELECT count(*) FROM football.product_fixture_effects WHERE fixture_id=%s", (fixture_id,)
    ).fetchone() == (len(effects),)
    assert connection.execute(STANDINGS, (competition,)).fetchall() == standings
    assert connection.execute(HISTORY).fetchall() == history
    assert standings == _full_rebuild(connection, competition, season)
