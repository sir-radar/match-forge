"""R06: within a priority, claims are oldest-available first, so newer floods never starve."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg import Connection
from psycopg.rows import dict_row

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_work_orchestration import claim, enqueue, finish


@pytest.fixture
def work_db() -> Iterator[Connection[Any]]:
    # Each call commits on its own, as workers do; the database is discarded.
    with (
        isolated_database() as url,
        psycopg.connect(url, autocommit=True, row_factory=dict_row) as c,
    ):
        yield c


def test_a_flood_of_newer_work_cannot_starve_older_work(work_db: Connection[Any]) -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    oldest = enqueue(work_db, available_at=start)
    flood = [enqueue(work_db, available_at=start + timedelta(minutes=n)) for n in range(1, 21)]
    order = []
    for _ in range(len(flood) + 1):
        item = claim(work_db)
        assert item is not None
        order.append(item["work_id"])
        finish(work_db, item)
        # Newer work keeps arriving while the queue drains.
        enqueue(work_db, available_at=start + timedelta(days=1, minutes=len(order)))
    assert order[0] == oldest["work_id"]
    assert order[1:] == [item["work_id"] for item in flood]
