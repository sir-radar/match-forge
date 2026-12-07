"""SOCCERWAY_FIXTURES: its own sync type and lane, apart from backfill and live (#910)."""

from __future__ import annotations

import os
from typing import Any

import psycopg
import pytest
from psycopg import Connection


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def test_soccerway_fixture_sync_writes_on_its_own_lane(connection: Connection[Any]) -> None:
    for sync_type in ("SOCCERWAY_FIXTURES", "SOCCERWAY_BACKFILL", "SOCCERWAY_LIVE"):
        connection.execute(
            "INSERT INTO football.product_sync_runs (sync_type, status) VALUES (%s, 'QUEUED')",
            (sync_type,),
        )
    lanes = dict(
        connection.execute(
            """SELECT t, football.sync_run_lanes(t, '{}'::jsonb) FROM unnest(ARRAY[
                   'SOCCERWAY_FIXTURES','SOCCERWAY_BACKFILL','SOCCERWAY_LIVE']) t"""
        ).fetchall()
    )
    assert lanes["SOCCERWAY_FIXTURES"] == ["SOCCERWAY_FIXTURES"]
    assert not set(lanes["SOCCERWAY_FIXTURES"]) & set(lanes["SOCCERWAY_BACKFILL"])
    assert not set(lanes["SOCCERWAY_FIXTURES"]) & set(lanes["SOCCERWAY_LIVE"])
