"""R10: standings maintained incrementally by result corrections equal a full rebuild."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from football.product.derived_standings import calculate_standings
from psycopg import Connection

from tests.integration.test_migration_20261122024430 import (
    OPERATIONAL_KICKOFF,
    _feed,
    _scope,
    _sync,
    writes_allowed,
)
from tests.integration.test_operational_provider_sync import _finished_with_history, connection

__all__ = ["connection", "writes_allowed"]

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
