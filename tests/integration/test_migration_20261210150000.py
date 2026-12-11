"""PROVIDER_COVERAGE_AUDIT, COVERAGE_GAP_REPAIR, and RETRY_RECOVERABLE_MAPPINGS lanes."""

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


def test_provider_coverage_sync_types_use_dedicated_lane(connection: Connection[Any]) -> None:
    for sync_type in (
        "PROVIDER_COVERAGE_AUDIT",
        "COVERAGE_GAP_REPAIR",
        "RETRY_RECOVERABLE_MAPPINGS",
        "SOCCERWAY_FIXTURES",
    ):
        connection.execute(
            "INSERT INTO football.product_sync_runs (sync_type, status) VALUES (%s, 'QUEUED')",
            (sync_type,),
        )
    lanes = dict(
        connection.execute(
            """SELECT t, football.sync_run_lanes(t, '{}'::jsonb) FROM unnest(ARRAY[
                   'PROVIDER_COVERAGE_AUDIT','COVERAGE_GAP_REPAIR',
                   'RETRY_RECOVERABLE_MAPPINGS','SOCCERWAY_FIXTURES']) t"""
        ).fetchall()
    )
    for sync_type in (
        "PROVIDER_COVERAGE_AUDIT",
        "COVERAGE_GAP_REPAIR",
        "RETRY_RECOVERABLE_MAPPINGS",
    ):
        assert lanes[sync_type] == ["PROVIDER_COVERAGE"]
        assert not set(lanes[sync_type]) & set(lanes["SOCCERWAY_FIXTURES"])
