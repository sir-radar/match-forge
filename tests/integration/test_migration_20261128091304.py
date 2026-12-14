"""R05: one journal row per applied fixture effect, whichever writer applies it."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import Connection

from tests.integration.test_external_prediction_recovery import report_database
from tests.integration.test_migration_20261122024430 import (
    OPERATIONAL_KICKOFF,
    _feed,
    _scope,
    _state,
    _sync,
    writes_allowed,
)
from tests.integration.test_operational_provider_sync import (
    connection,
    seed_reviewed_operational_fixture,
)

__all__ = ["connection", "report_database", "writes_allowed"]


def _effects(connection: Connection[Any], fixture_id: UUID) -> list[tuple[Any, ...]]:
    return connection.execute(
        """SELECT old_status, new_status, new_home_score, new_away_score, writer_role
             FROM football.product_fixture_effects WHERE fixture_id=%s ORDER BY effect_id""",
        (fixture_id,),
    ).fetchall()


def test_only_real_changes_are_journalled_and_the_journal_is_append_only(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync_object, fixture_id, *_rest = seed_reviewed_operational_fixture(connection, tmp_path)
    before = len(_effects(connection, fixture_id))
    connection.execute(
        "UPDATE football.product_fixtures SET status=status, venue='Elsewhere' WHERE fixture_id=%s",
        (fixture_id,),
    )
    assert len(_effects(connection, fixture_id)) == before
    connection.execute(
        "UPDATE football.product_fixtures SET status='HALF_TIME' WHERE fixture_id=%s",
        (fixture_id,),
    )
    effects = _effects(connection, fixture_id)
    assert len(effects) == before + 1
    user = connection.execute("SELECT session_user").fetchone()
    assert effects[-1][1] == "HALF_TIME" and effects[-1][4] == (user or [None])[0]
    for statement in (
        "UPDATE football.product_fixture_effects SET new_status='X'",
        "DELETE FROM football.product_fixture_effects",
        "TRUNCATE football.product_fixture_effects",
    ):
        with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
            connection.execute(statement)


def test_racing_result_writers_journal_exactly_one_final(
    report_database: str, tmp_path: Path, writes_allowed: None
) -> None:
    url = report_database
    with psycopg.connect(url, autocommit=True) as connection:
        with connection.transaction():
            _sync_object, fixture_id, *_rest = seed_reviewed_operational_fixture(
                connection, tmp_path
            )
            _scope(connection, fixture_id)
        assert _state(connection, fixture_id)[0] == "LIVE"
    raw = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 1, 0))
    barrier = threading.Barrier(2, timeout=30)

    def official() -> None:
        with psycopg.connect(url, autocommit=True) as worker:
            barrier.wait()
            _sync(worker, tmp_path, raw)

    def operational() -> None:
        with psycopg.connect(url) as worker:
            barrier.wait()
            worker.execute(
                """UPDATE football.product_fixtures
                      SET status='FINISHED', home_score=1, away_score=0,
                          result_score_basis='REGULATION_90'
                    WHERE fixture_id=%s AND status<>'FINISHED'""",
                (fixture_id,),
            )
            worker.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        for future in [pool.submit(official), pool.submit(operational)]:
            future.result(timeout=120)

    with psycopg.connect(url) as connection:
        finals = [
            e
            for e in _effects(connection, fixture_id)
            # From 20261214082708 the journal also records creations (old_status null).
            if e[1] == "FINISHED" and e[0] is not None and e[0] != "FINISHED"
        ]
        assert len(finals) == 1
        assert finals[0][2:4] == (1, 0)
        assert _state(connection, fixture_id)[:3] == ("FINISHED", 1, 0)
