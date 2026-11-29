"""R09_STATS: statistics recovery is durable R06 work on its own lane.

Under the scoped worker, one work item per retained resource member is enqueued once,
runs once and is not repeated; a run is bounded; a resource whose retained bytes no
longer match its checksum fails alone and waits for new evidence; the
STATISTICS_RECOVERY sync type claims only the STATISTICS lane.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from football.product.historical_backfill import HistoricalBackfillStore
from football.product.statistics_recovery import RecoveryLimits, run

from tests.integration.test_migration_20261129022904 import HEADER, ROWS, _resource, scoped

__all__ = ["scoped"]


def _add_season(url: str, root: Path, path: str) -> Path:
    """Register a second resource, then return its retained file."""
    payload = (HEADER + ROWS.replace("2016", "2017")).encode()
    with psycopg.connect(url) as c:
        store = HistoricalBackfillStore(
            c, "football_data_uk", "Football-Data.co.uk", "test-fd-stats", data_root=root
        )
        _resource(c, store, root, payload, datetime(2026, 11, 21, tzinfo=UTC), path)
        c.commit()
    digest = hashlib.sha256(payload).hexdigest()
    return next(root.glob(f"football_data_uk/*/{digest}.csv"))


def test_recovery_items_run_once_and_failures_stay_isolated(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, _ = scoped
    broken = _add_season(url, root, "mmz4281/1718/E0.csv")
    broken.chmod(0o644)
    broken.write_bytes(b"Div,Date\nnot,the registered bytes\n")
    with psycopg.connect(worker, autocommit=True) as c:
        first = run(c, root, RecoveryLimits(max_items=1, max_seconds=60, live_limit=100))
        assert first["enqueue"]["items"] == 2
        # Bounded: one item per run here.
        assert first["recovery"]["succeeded"] + first["recovery"]["failed"] == 1
        second = run(c, root, RecoveryLimits(max_items=10, max_seconds=60, live_limit=100))
        third = run(c, root, RecoveryLimits(max_items=10, max_seconds=60, live_limit=100))
    assert first["recovery"]["succeeded"] + second["recovery"]["succeeded"] == 1
    assert first["recovery"]["failed"] + second["recovery"]["failed"] == 1
    assert (third["recovery"]["succeeded"], third["recovery"]["failed"]) == (0, 0)
    assert third["backlog"] == {"BLOCKED": 1, "SUCCEEDED": 1}
    assert third["status"] == "COMPLETED"
    with psycopg.connect(url) as c:
        items = c.execute(
            """SELECT state, last_error_code, attempt_count FROM football.work_items
               WHERE semantic_key LIKE 'statistics:football_data_uk:%' ORDER BY state"""
        ).fetchall()
        written = c.execute(
            "SELECT count(*) FROM football.fixture_statistic_observations"
        ).fetchone()
    assert items == [("BLOCKED", "STATISTICS_EVIDENCE_UNAVAILABLE", 1), ("SUCCEEDED", None, 1)]
    # The healthy season published; the altered one published nothing.
    assert written == (7,)


def test_statistics_recovery_claims_only_its_own_lane(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, _, _, _ = scoped
    with psycopg.connect(url) as c:
        lanes = dict(
            c.execute(
                """SELECT t, football.sync_run_lanes(t, '{}'::jsonb) FROM unnest(ARRAY[
                       'STATISTICS_RECOVERY','RESULT_RECOVERY','FOTMOB_SYNC','PITCHAPI_SYNC',
                       'SOCCERWAY_LIVE','HISTORY_BACKFILL','OFFICIAL_SOURCES']) t"""
            ).fetchall()
        )
    assert lanes.pop("STATISTICS_RECOVERY") == ["STATISTICS"]
    assert all("STATISTICS" not in other for other in lanes.values())
