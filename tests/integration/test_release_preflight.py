"""Exercise the release gate's live database observation against the disposable cluster."""

import os
from uuid import uuid4

import psycopg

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
