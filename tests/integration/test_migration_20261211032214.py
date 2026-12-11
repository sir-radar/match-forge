"""SOCCERVITAL_SYNC and SOCCERVITAL_LIVE lanes."""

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


def test_soccervital_sync_types_use_dedicated_lanes(connection: Connection[Any]) -> None:
    for sync_type in ("SOCCERVITAL_SYNC", "SOCCERVITAL_LIVE", "FOTMOB_SYNC", "SOCCERWAY_LIVE"):
        connection.execute(
            "INSERT INTO football.product_sync_runs (sync_type, status) VALUES (%s, 'QUEUED')",
            (sync_type,),
        )
    lanes = dict(
        connection.execute(
            """SELECT t, football.sync_run_lanes(t, '{}'::jsonb) FROM unnest(ARRAY[
                   'SOCCERVITAL_SYNC','SOCCERVITAL_LIVE','FOTMOB_SYNC','SOCCERWAY_LIVE']) t"""
        ).fetchall()
    )
    assert lanes["SOCCERVITAL_SYNC"] == ["SOCCERVITAL_SYNC"]
    assert lanes["SOCCERVITAL_LIVE"] == ["LIVE_SOCCERVITAL"]
    assert not set(lanes["SOCCERVITAL_SYNC"]) & set(lanes["SOCCERVITAL_LIVE"])
    assert not set(lanes["SOCCERVITAL_LIVE"]) & set(lanes["FOTMOB_SYNC"])
    assert not set(lanes["SOCCERVITAL_LIVE"]) & set(lanes["SOCCERWAY_LIVE"])
