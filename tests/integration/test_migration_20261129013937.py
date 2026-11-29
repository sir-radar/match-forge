"""V3 R12: each native's latest mapping decision is kept as a read model.

The trigger keeps the decision every reader calls latest (observed_at DESC,
decision_id DESC) whatever the insertion order, the backfill matches the
history, and the fixtures cases read from it count the same as the skip-scan.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from football.product import resolution_cases, resolution_overview
from football.product.api_football import ApiResponse
from football.product.fixture_schedule import record_fixture_mapping_decision
from football.product.result_recovery import RECOVERY_PROVIDERS
from football.product.sync import ProductSync
from psycopg import Connection

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_v3_roles import URL, _connect, _role, provisioned

__all__ = ["provisioned"]

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "infrastructure/migrations/20261129013937_native_latest_mapping_decision.sql"
)
PROVIDER = "fotmob"
OBSERVED = datetime(2026, 11, 1, 12, tzinfo=UTC)
LATEST = """SELECT decision_id,disposition,reason FROM football.native_latest_mapping_decisions
            WHERE provider_code=%s AND provider_match_id=%s"""
HISTORY = """SELECT decision_id,disposition,reason FROM football.product_provider_mapping_decisions
             WHERE provider_code=%s AND provider_match_id=%s
             ORDER BY observed_at DESC,decision_id DESC LIMIT 1"""


@pytest.fixture
def database(tmp_path: Path) -> Iterator[tuple[str, UUID]]:
    with isolated_database() as url, psycopg.connect(url) as setup:
        sync = ProductSync(setup, cast(Any, object()), tmp_path / "setup", tmp_path / "unused")
        response = ApiResponse("/leagues", OBSERVED, b'{"response":[]}', (), None)
        snapshot = sync._record_response("competitions", response)
        setup.commit()
        yield url, snapshot


def _decide(
    connection: Connection[Any], snapshot: UUID, native: str, disposition: str, minutes: int
) -> UUID:
    return record_fixture_mapping_decision(
        connection,
        PROVIDER,
        native,
        OBSERVED + timedelta(minutes=minutes),
        snapshot,
        None,
        disposition,
        f"reason at {minutes}",
        {"minutes": minutes},
    )


def _counts(connection: Connection[Any], latest: str) -> dict[str, int]:
    cte = resolution_cases.fixture_cases(connection)
    # fixture_cases reads the effective state (V3 R08_ID); compare the latest-decision CTEs.
    cte = cte.replace(resolution_cases.NATIVE_EFFECTIVE, latest)
    return resolution_overview.status_counts(connection, cte)


def test_latest_decision_is_order_independent_and_matches_the_skip_scan(
    database: tuple[str, UUID],
) -> None:
    url, snapshot = database
    with psycopg.connect(url) as c:
        # Out of order: the later observation arrives first, then an earlier one.
        _decide(c, snapshot, "n1", "REVIEW_REQUIRED", 20)
        _decide(c, snapshot, "n1", "CONTRADICTORY", 10)
        _decide(c, snapshot, "n2", "CONTRADICTORY", 5)
        _decide(c, snapshot, "n2", "REVIEW_REQUIRED", 30)
        _decide(c, snapshot, "n3", "AUTO_ACCEPTED", 1)
        c.commit()
        for native in ("n1", "n2", "n3"):
            assert (
                c.execute(LATEST, (PROVIDER, native)).fetchone()
                == c.execute(HISTORY, (PROVIDER, native)).fetchone()
            )
        assert c.execute(LATEST, (PROVIDER, "n1")).fetchone()[1] == "REVIEW_REQUIRED"  # type: ignore[index]
        assert resolution_cases.native_latest_ready(c)
        assert _counts(c, resolution_cases.NATIVE_LATEST) == _counts(
            c, resolution_cases.LATEST_BY_SKIP_SCAN
        )
        provider = c.execute(
            resolution_cases.fixture_cases(c) + "SELECT count(*) FROM filtered",
            {
                **resolution_overview.EMPTY,
                "provider": PROVIDER,
                "closed": False,
                "recovery_providers": list(RECOVERY_PROVIDERS),
            },
        ).fetchone()
        assert provider is not None and provider[0] >= 2


def test_backfill_rebuilds_the_read_model_from_history(database: tuple[str, UUID]) -> None:
    url, snapshot = database
    up, down = MIGRATION.read_text().split("-- +goose Down")
    with psycopg.connect(url) as c:
        _decide(c, snapshot, "b1", "REVIEW_REQUIRED", 2)
        _decide(c, snapshot, "b1", "AUTO_ACCEPTED", 1)
        c.commit()
        expected = c.execute(HISTORY, (PROVIDER, "b1")).fetchone()
        c.execute(down)
        assert not resolution_cases.native_latest_ready(c)
        c.execute(up.replace("-- +goose StatementBegin", "").replace("-- +goose StatementEnd", ""))
        assert c.execute(LATEST, (PROVIDER, "b1")).fetchone() == expected
        c.rollback()


def test_scoped_worker_maintains_the_read_model_without_a_table_grant(
    provisioned: dict[str, str], tmp_path: Path
) -> None:
    """An invoker trigger would fail every worker decision insert (see migration 20261129010950).

    The operating worker has no grant on tables created after the roles were
    provisioned, so the grant is revoked here as well.
    """
    worker_role = _role("matchforge_worker")
    table = "football.native_latest_mapping_decisions"
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(f'REVOKE INSERT, UPDATE, DELETE ON {table} FROM "{worker_role}"')
    try:
        with (
            _connect("matchforge_worker", provisioned) as worker,
            worker.transaction(force_rollback=True),
        ):
            sync = ProductSync(worker, cast(Any, object()), tmp_path / "w", tmp_path / "unused")
            response = ApiResponse("/leagues", OBSERVED, b'{"response":[]}', (), None)
            snapshot = sync._record_response("competitions", response)
            decision = _decide(worker, snapshot, "r12-worker-probe", "REVIEW_REQUIRED", 1)
            latest = worker.execute(LATEST, (PROVIDER, "r12-worker-probe")).fetchone()
            assert latest is not None and latest[0] == decision
    finally:
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'GRANT INSERT, UPDATE, DELETE ON {table} TO "{worker_role}"')
