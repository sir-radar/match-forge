"""Resolution Center scale: each native's latest fixture observation is a read model.

The triggers keep the observation every reader calls latest (observed_at DESC,
observation_id DESC) through out-of-order inserts, identity updates and deletes;
the backfill matches the history; fixture cases read from it count the same as
the per-request pass; and a worker without a grant on the table still writes.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import resolution_cases, resolution_overview
from football.product.api_football import ApiResponse
from football.product.fixture_schedule import record_fixture_mapping_decision
from football.product.sync import ProductSync
from psycopg import Connection

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_v3_roles import URL, _connect, _role, provisioned

__all__ = ["provisioned"]

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "infrastructure/migrations/20261206180104_resolution_center_scale_read_models.sql"
)
PROVIDER = "fotmob"
OBSERVED = datetime(2026, 11, 1, 12, tzinfo=UTC)
LATEST = """SELECT observation_id,canonical_fixture_id
            FROM football.native_latest_fixture_observations
            WHERE provider_code=%s AND provider_match_id=%s"""
HISTORY = """SELECT observation_id,canonical_fixture_id
             FROM football.product_provider_fixture_observations
             WHERE provider_code=%s AND provider_match_id=%s
             ORDER BY observed_at DESC,observation_id DESC LIMIT 1"""


def _snapshot(connection: Connection[Any], tmp_path: Path) -> UUID:
    sync = ProductSync(connection, cast(Any, object()), tmp_path / "s", tmp_path / "unused")
    response = ApiResponse("/leagues", OBSERVED, b'{"response":[]}', (), None)
    return sync._record_response("competitions", response)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[tuple[str, UUID]]:
    with isolated_database() as url, psycopg.connect(url) as setup:
        snapshot = _snapshot(setup, tmp_path)
        setup.commit()
        yield url, snapshot


def _observe(connection: Connection[Any], snapshot: UUID, native: str, minutes: int) -> UUID:
    at = OBSERVED + timedelta(minutes=minutes)
    row = connection.execute(
        """INSERT INTO football.product_provider_fixture_observations (
               semantic_sha256, provider_code, provider_match_id, provider_competition_id,
               source_snapshot_id, kickoff_at, canonical_status, observed_at, stale_after,
               last_fetched_at)
           VALUES (%s,%s,%s,'c1',%s,%s,'SCHEDULED',%s,%s,%s) RETURNING observation_id""",
        (uuid4().hex * 2, PROVIDER, native, snapshot, OBSERVED + timedelta(days=3), at, at, at),
    ).fetchone()
    assert row is not None
    return cast(UUID, row[0])


def _matches_history(connection: Connection[Any], native: str) -> None:
    assert (
        connection.execute(LATEST, (PROVIDER, native)).fetchone()
        == connection.execute(HISTORY, (PROVIDER, native)).fetchone()
    )


def _counts(connection: Connection[Any], bound: str) -> dict[str, int]:
    cte = resolution_cases.fixture_cases(connection)
    cte = cte.replace(resolution_cases.BOUND_FROM_READ_MODEL, bound)
    return resolution_overview.status_counts(connection, cte)


def test_latest_observation_survives_order_updates_and_deletes(
    database: tuple[str, UUID],
) -> None:
    url, snapshot = database
    with psycopg.connect(url) as c:
        later = _observe(c, snapshot, "n1", 20)
        earlier = _observe(c, snapshot, "n1", 10)
        _matches_history(c, "n1")
        assert c.execute(LATEST, (PROVIDER, "n1")).fetchone()[0] == later  # type: ignore[index]
        c.execute(
            """UPDATE football.product_provider_fixture_observations
               SET observed_at=observed_at+interval '1 hour' WHERE observation_id=%s""",
            (earlier,),
        )
        _matches_history(c, "n1")
        c.execute(
            "DELETE FROM football.product_provider_fixture_observations WHERE observation_id=%s",
            (earlier,),
        )
        _matches_history(c, "n1")
        c.execute(
            "DELETE FROM football.product_provider_fixture_observations WHERE observation_id=%s",
            (later,),
        )
        assert c.execute(LATEST, (PROVIDER, "n1")).fetchone() is None
        c.rollback()


def test_fixture_cases_count_the_same_from_the_read_model(database: tuple[str, UUID]) -> None:
    url, snapshot = database
    with psycopg.connect(url) as c:
        for native, minutes in (("r1", 1), ("r1", 5), ("r2", 3), ("r3", 2)):
            _observe(c, snapshot, native, minutes)
        for native, disposition in (("r1", "REVIEW_REQUIRED"), ("r2", "CONTRADICTORY")):
            record_fixture_mapping_decision(
                c, PROVIDER, native, OBSERVED, snapshot, None, disposition, "probe", {}
            )
        c.commit()
        assert resolution_cases.latest_observation_ready(c)
        from_read_model = _counts(c, resolution_cases.BOUND_FROM_READ_MODEL)
        assert from_read_model == _counts(c, resolution_cases.BOUND_FROM_OBSERVATIONS)
        assert sum(from_read_model.values()) >= 2


def test_backfill_rebuilds_the_read_model_from_history(database: tuple[str, UUID]) -> None:
    url, snapshot = database
    up, down = MIGRATION.read_text().split("-- +goose Down")
    with psycopg.connect(url) as c:
        _observe(c, snapshot, "b1", 2)
        _observe(c, snapshot, "b1", 1)
        c.commit()
        c.execute(down)
        assert not resolution_cases.latest_observation_ready(c)
        c.execute(up.replace("-- +goose StatementBegin", "").replace("-- +goose StatementEnd", ""))
        _matches_history(c, "b1")
        c.rollback()


def test_scoped_worker_maintains_the_read_model_without_a_table_grant(
    provisioned: dict[str, str], tmp_path: Path
) -> None:
    worker_role = _role("matchforge_worker")
    table = "football.native_latest_fixture_observations"
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(f'REVOKE INSERT, UPDATE, DELETE ON {table} FROM "{worker_role}"')
    try:
        with (
            _connect("matchforge_worker", provisioned) as worker,
            worker.transaction(force_rollback=True),
        ):
            snapshot = _snapshot(worker, tmp_path)
            observation = _observe(worker, snapshot, "scale-worker-probe", 1)
            latest = worker.execute(LATEST, (PROVIDER, "scale-worker-probe")).fetchone()
            assert latest is not None and latest[0] == observation
    finally:
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'GRANT INSERT, UPDATE, DELETE ON {table} TO "{worker_role}"')
