"""Exercise the release gate's live database observation against the disposable cluster."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from football.work.contracts import RetryPolicy, WorkRequest, WorkType
from football.work.storage import WorkRegistry

from scripts.release_agent import PostgresDatabase
from scripts.release_preflight import observe_database, validate_operating


def test_preflight_blocks_concurrent_backup_without_mutating_it() -> None:
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as connection:
        before = observe_database()
        assert before["name"] == connection.info.dbname
        assert before["free_bytes"] > 0
        assert before["archive_mode"] == "off"
        assert not before["busy"]
        expected = {key: before[key] for key in ("name", "oid", "system_identifier")}
        versions = dict.fromkeys(before["applied"], "observed")
        assert validate_operating(before, expected, versions) is None

        run_id = uuid4()
        connection.execute(
            "INSERT INTO football.product_sync_runs(run_id,sync_type,status) "
            "VALUES (%s,'MANUAL_BACKUP','QUEUED')",
            (run_id,),
        )
        try:
            busy = observe_database()
            assert busy["busy"]
            assert validate_operating(busy, expected, versions) == (
                "Migration, backup, cleanup or other mutating work may be active."
            )
            assert connection.execute(
                "SELECT status FROM football.product_sync_runs WHERE run_id=%s", (run_id,)
            ).fetchone() == ("QUEUED",)
        finally:
            connection.execute(
                "UPDATE football.product_sync_runs "
                "SET status='CANCELLED',finished_at=clock_timestamp(), "
                "error_message='test finished' "
                "WHERE run_id=%s",
                (run_id,),
            )
        assert not observe_database()["busy"]


@pytest.mark.parametrize("expired", [False, True])
def test_migration_blocks_only_unexpired_work_leases(expired: bool) -> None:
    database_url = os.environ["TEST_DATABASE_URL"]
    database = PostgresDatabase({"DATABASE_URL": database_url}, Path(".tools"))
    with psycopg.connect(database_url, autocommit=True) as connection:
        registry = WorkRegistry(connection)
        work_type = WorkType.HISTORICAL_ACQUISITION
        work_id = registry.enqueue(
            WorkRequest(
                work_type=work_type,
                semantic_key=f"release-gate:{uuid4()}",
                input_hash="a" * 64,
                priority=0,
                available_at=datetime(2026, 1, 1, tzinfo=UTC),
                max_attempts=2,
                retry_policy=RetryPolicy(timedelta(), timedelta(), 1),
            )
        )
        try:
            lease = timedelta(milliseconds=5) if expired else timedelta(minutes=5)
            claim = registry.claim("release-gate-test", lease, (work_type,), work_ids=(work_id,))
            assert claim is not None
            if expired:
                connection.execute(
                    "SELECT pg_sleep(greatest(0, extract(epoch FROM"
                    " (%s::timestamptz - clock_timestamp()))) + 0.005)",
                    (claim.lease_until,),
                )
            assert database.busy() is (not expired)
            assert observe_database()["busy"] is (not expired)
            assert registry.state(work_id) == "RUNNING"

            if expired:
                with connection.transaction():
                    connection.execute("SELECT pg_current_xact_id()")
                    assert database.busy()
        finally:
            registry.cancel(work_id)
