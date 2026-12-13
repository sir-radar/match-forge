"""Exercise the release gate's live database observation against the disposable cluster."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import LiteralString
from uuid import uuid4

import psycopg
import pytest
from football.work.contracts import RetryPolicy, WorkRequest, WorkType
from football.work.storage import WorkRegistry
from psycopg import sql as pgsql
from psycopg.conninfo import make_conninfo

from scripts.release_agent import Block, Fail, IncompleteTargets, PostgresDatabase
from scripts.release_preflight import observe_database, validate_operating
from scripts.release_sql import analyze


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


@pytest.mark.parametrize("stale", [False, True])
def test_migration_ignores_sync_runs_whose_worker_lease_expired(stale: bool) -> None:
    """Issue #441: an orphaned RUNNING sync run must not stall every drain."""
    database_url = os.environ["TEST_DATABASE_URL"]
    database = PostgresDatabase({"DATABASE_URL": database_url}, Path(".tools"))
    run_id = uuid4()
    with psycopg.connect(database_url, autocommit=True) as connection:
        # The work adapter claims a 2-minute lease and stamps the heartbeat.
        connection.execute(
            "INSERT INTO football.product_sync_runs (run_id,sync_type,status,worker_id)"
            " VALUES (%s,'HISTORY_BACKFILL','RUNNING',%s::text)",
            (run_id, run_id),
        )
        try:
            if stale:
                # Age the run like a worker that died two hours ago.
                connection.execute(
                    "UPDATE football.work_items SET heartbeat_at = clock_timestamp()"
                    " - interval '2 hours', lease_until = clock_timestamp()"
                    " - interval '118 minutes' WHERE work_id=%s",
                    (run_id,),
                )
                connection.execute(
                    "UPDATE football.product_sync_runs SET heartbeat_at = clock_timestamp()"
                    " - interval '2 hours' WHERE run_id=%s",
                    (run_id,),
                )
            assert database.busy() is (not stale)
            assert observe_database()["busy"] is (not stale)
            if stale:
                # A live writer is still seen through its open transaction.
                with connection.transaction():
                    connection.execute("SELECT pg_current_xact_id()")
                    assert database.busy()
        finally:
            connection.execute(
                "UPDATE football.product_sync_runs SET status='CANCELLED',"
                " finished_at=clock_timestamp(), error_message='test finished' WHERE run_id=%s",
                (run_id,),
            )
        assert not database.busy()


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


def test_behavior_change_ddl_only_affects_subsequent_writes() -> None:
    trigger: LiteralString = """
        CREATE TRIGGER release_behavior_test
        BEFORE INSERT OR UPDATE ON release_behavior_rows
        FOR EACH ROW EXECUTE FUNCTION pg_temp.release_behavior_value();
    """
    replace_function: LiteralString = """
        CREATE OR REPLACE FUNCTION pg_temp.release_behavior_value() RETURNS trigger
        LANGUAGE plpgsql AS $function$
        BEGIN
            NEW.value := NEW.value + 100;
            RETURN NEW;
        END;
        $function$;
    """
    for sql in (trigger, replace_function):
        analysis = analyze(sql)
        assert analysis.effect == "BEHAVIOR_CHANGE"
        assert analysis.runtime_behavior_change
        assert not analysis.immediate_data_change

    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection:
        connection.execute(
            "CREATE TEMP TABLE release_behavior_rows (id int PRIMARY KEY, value int)"
        )
        connection.execute("INSERT INTO release_behavior_rows VALUES (1, 7)")
        connection.execute(
            """
            CREATE FUNCTION pg_temp.release_behavior_value() RETURNS trigger
            LANGUAGE plpgsql AS $function$
            BEGIN
                NEW.value := NEW.value + 10;
                RETURN NEW;
            END;
            $function$;
            """
        )
        connection.execute(trigger)
        assert connection.execute("SELECT value FROM release_behavior_rows").fetchall() == [(7,)]
        assert connection.execute(
            "INSERT INTO release_behavior_rows VALUES (2, 7) RETURNING value"
        ).fetchone() == (17,)

        connection.execute(replace_function)
        assert connection.execute(
            "SELECT value FROM release_behavior_rows ORDER BY id"
        ).fetchall() == [(7,), (17,)]
        assert connection.execute(
            "UPDATE release_behavior_rows SET value = 7 WHERE id = 1 RETURNING value"
        ).fetchone() == (107,)


def test_backup_tables_follow_foreign_keys_and_trigger_writes() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    database = PostgresDatabase({"DATABASE_URL": url}, Path(".tools"))
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute("DROP SCHEMA IF EXISTS backup_scope CASCADE")
        connection.execute(
            """
            CREATE SCHEMA backup_scope;
            SET search_path = backup_scope;
            CREATE TABLE parent (id int PRIMARY KEY);
            CREATE TABLE a (id int PRIMARY KEY, parent_id int REFERENCES parent);
            CREATE TABLE child (id int PRIMARY KEY, a_id int REFERENCES a ON DELETE CASCADE);
            CREATE TABLE grandchild (child_id int REFERENCES child ON DELETE SET NULL);
            CREATE TABLE unrelated (id int);
            CREATE TABLE quiet (id int);
            CREATE FUNCTION noop() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';
            CREATE TRIGGER t AFTER UPDATE ON quiet FOR EACH ROW EXECUTE FUNCTION noop();
            -- triggered -> queue (through a called function) -> audit (a chained trigger)
            CREATE TABLE triggered (id int);
            CREATE TABLE queue (id int);
            CREATE TABLE audit (n int);
            CREATE FUNCTION backup_scope.enqueue(item int) RETURNS void LANGUAGE sql
                AS 'INSERT INTO backup_scope.queue VALUES (item)';
            CREATE FUNCTION on_triggered() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN PERFORM backup_scope.enqueue(NEW.id); RETURN NEW; END $$;
            CREATE TRIGGER t AFTER UPDATE ON triggered
                FOR EACH ROW EXECUTE FUNCTION on_triggered();
            CREATE FUNCTION on_queue() RETURNS trigger LANGUAGE plpgsql
                SET search_path = backup_scope, pg_temp AS $$
                BEGIN INSERT INTO audit VALUES (1); RETURN NEW; END $$;
            CREATE TRIGGER t AFTER INSERT ON queue FOR EACH ROW EXECUTE FUNCTION on_queue();
            -- an SQL-standard body is stored parsed, with an empty prosrc
            CREATE TABLE atomic_source (id int);
            CREATE FUNCTION atomic_write(item int) RETURNS void LANGUAGE sql
                BEGIN ATOMIC INSERT INTO backup_scope.unrelated VALUES (item); END;
            CREATE FUNCTION on_atomic() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN PERFORM backup_scope.atomic_write(NEW.id); RETURN NEW; END $$;
            CREATE TRIGGER t AFTER UPDATE ON atomic_source
                FOR EACH ROW EXECUTE FUNCTION on_atomic();
            CREATE TABLE dynamic (id int);
            CREATE FUNCTION on_dynamic() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN EXECUTE 'DELETE FROM backup_scope.unrelated'; RETURN NEW; END $$;
            CREATE TRIGGER t AFTER UPDATE ON dynamic FOR EACH ROW EXECUTE FUNCTION on_dynamic();
            CREATE TABLE ruled (id int);
            CREATE RULE r AS ON UPDATE TO ruled DO ALSO DELETE FROM unrelated;
            CREATE TABLE parts (id int) PARTITION BY RANGE (id);
            """
        )
        try:
            assert database.backup_tables(["backup_scope.a"]) == [
                f"backup_scope.{name}" for name in ("a", "child", "grandchild", "parent")
            ]
            assert database.backup_tables(["backup_scope.quiet"]) == ["backup_scope.quiet"]
            assert database.backup_tables(["backup_scope.triggered"]) == [
                f"backup_scope.{name}" for name in ("audit", "queue", "triggered")
            ]
            assert database.backup_tables(["backup_scope.atomic_source"]) == [
                "backup_scope.atomic_source",
                "backup_scope.unrelated",
            ]
            for name, reason in {
                "backup_scope.missing": "Not existing",
                "of": "Not existing",
                "backup_scope.dynamic": "dynamic SQL",
                "backup_scope.ruled": "Rules",
                "backup_scope.parts": "Not plain",
            }.items():
                with pytest.raises(IncompleteTargets, match=reason):
                    database.backup_tables(["backup_scope.a", name])
        finally:
            connection.execute("DROP SCHEMA backup_scope CASCADE")


def test_lock_holders_and_lock_timeout_roll_back_the_waiting_migration(tmp_path: Path) -> None:
    """A reader holding a target table is named; a migration queued behind it stops and
    leaves nothing behind (its file runs in one transaction)."""
    url = os.environ["TEST_DATABASE_URL"]
    tools = Path(os.environ.get("MATCHFORGE_TOOLS", ".tools")).resolve()
    database = PostgresDatabase({"DATABASE_URL": url}, tools, 60, 1)
    version = 99991231235959
    (tmp_path / "infrastructure/migrations").mkdir(parents=True)
    (tmp_path / f"infrastructure/migrations/{version}_locked.sql").write_text(
        "-- +goose Up\nCREATE TABLE lock_scope.marker (id int);\n"
        "ALTER TABLE lock_scope.held ADD COLUMN extra int;\n"
        "-- +goose Down\nSELECT 1;\n"
    )
    with (
        psycopg.connect(url, autocommit=True) as admin,
        psycopg.connect(url, application_name="lock-holder") as holder,
    ):
        admin.execute("DROP SCHEMA IF EXISTS lock_scope CASCADE")
        admin.execute("CREATE SCHEMA lock_scope; CREATE TABLE lock_scope.held (id int)")
        try:
            assert database.lock_holders(["lock_scope.held"]) == []
            holder.execute("SELECT count(*) FROM lock_scope.held")  # keeps AccessShareLock
            held = database.lock_holders(["lock_scope.held"])
            assert len(held) == 1 and "lock-holder" in held[0]
            assert "AccessShareLock on lock_scope.held" in held[0]
            assert database.lock_holders(["lock_scope.other"]) == []
            assert held[0] in database.lock_holders(None), "unknown targets count every table"
            with pytest.raises(Fail, match="waiting 1 s for a lock; Goose rolled that file back"):
                database.migrate(tmp_path)
            assert admin.execute("SELECT to_regclass('lock_scope.marker')").fetchone() == (None,)
            assert version not in database.applied()
        finally:
            holder.rollback()
            admin.execute("DROP SCHEMA lock_scope CASCADE")
            admin.execute("DELETE FROM goose_db_version WHERE version_id = %s", (version,))


def test_lock_holders_block_a_login_that_cannot_see_other_sessions() -> None:
    """PostgreSQL hides other roles' sessions; an empty answer would look like no locks."""
    url = os.environ["TEST_DATABASE_URL"]
    role = f"mf_lock_view_{uuid4().hex[:12]}"
    with (
        psycopg.connect(url, autocommit=True) as admin,
        psycopg.connect(url, application_name="hidden-holder") as holder,
    ):
        admin.execute(pgsql.SQL("CREATE ROLE {} NOLOGIN").format(pgsql.Identifier(role)))
        # The isolation guard reads football as this role; that shows no other session.
        admin.execute(pgsql.SQL("GRANT pg_read_all_data TO {}").format(pgsql.Identifier(role)))
        try:
            database = PostgresDatabase(
                {
                    "DATABASE_URL": url,
                    "MATCHFORGE_MIGRATION_DATABASE_URL": make_conninfo(
                        url, options=f"-c role={role}"
                    ),
                },
                Path(".tools"),
            )
            holder.execute("SELECT count(*) FROM football.work_items")
            with pytest.raises(Block, match="cannot see other sessions"):
                database.lock_holders(["football.work_items"])
            admin.execute(pgsql.SQL("GRANT pg_read_all_stats TO {}").format(pgsql.Identifier(role)))
            held = database.lock_holders(["football.work_items"])
            assert any("hidden-holder" in entry for entry in held)
        finally:
            holder.rollback()
            admin.execute(pgsql.SQL("DROP ROLE {}").format(pgsql.Identifier(role)))


def test_system_identifiers_name_the_connected_cluster() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    database = PostgresDatabase({"DATABASE_URL": url}, Path(".tools"))
    with psycopg.connect(url) as connection:
        row = connection.execute("SELECT system_identifier::text FROM pg_control_system()")
        expected = row.fetchone()[0]  # type: ignore[index]
    assert database.system_identifiers() == {"read": expected, "migration": expected}
