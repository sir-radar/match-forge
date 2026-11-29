"""R09_STATS fix: repeated identical live captures are each typed, so projection advances.

Before, a capture identical to an earlier one conflicted on its value hash, was never
typed, and was selected again by every later run; the projection never moved past
the oldest captures. Archive rows keep their revision-free identity.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import psycopg
from football.product.fixture_statistic_reconciliation import project_live_observations
from football.product.fixture_statistics import publish_football_data_statistics

from tests.integration.test_migration_20261129022904 import scoped
from tests.integration.test_migration_20261129071415 import (
    FINISHED_AT,
    _resource,
    _seed_live_providers,
    _stats,
)

__all__ = ["scoped"]


def test_identical_repeated_captures_are_typed_once_each(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, _ = scoped
    fixture = _seed_live_providers(url)
    with psycopg.connect(url) as c:
        # FotMob serves the same final statistics again an hour later.
        _resource(
            c,
            "fotmob",
            "fotmob-a",
            fixture,
            "NORMALIZED_STATISTICS",
            _stats((7, 3), (2, 1), (0, 1)),
            FINISHED_AT + timedelta(hours=1),
        )
        c.commit()
    with psycopg.connect(worker) as c:
        first = publish_football_data_statistics(c, root)
        projected = project_live_observations(c)
        again = project_live_observations(c)
        republished = publish_football_data_statistics(c, root)
    assert projected["statistics"]["observations_written"] == 12  # type: ignore[index]
    assert again["statistics"]["resources_scanned"] == 0  # type: ignore[index]
    assert again["events"]["resources_scanned"] == 0  # type: ignore[index]
    assert first["observations_written"] == 7 and republished["observations_written"] == 0
    with psycopg.connect(url) as c:
        rows = c.execute(
            """SELECT count(*), count(DISTINCT resource_observation_id)
               FROM football.fixture_statistic_observations
               WHERE provider_code = 'fotmob' AND metric = 'corners' AND home_value = 7"""
        ).fetchone()
    assert rows == (2, 2)
