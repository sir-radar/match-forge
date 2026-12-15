"""The external recheck's planning snapshot: a longer limit, read-only, gone at its end."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest
from psycopg import errors

from scripts import release_operation_worker as module
from tests.test_release_operations import StubAgent, serving_state


@pytest.fixture
def worker(tmp_path: Path) -> module.Worker:
    agent = StubAgent(tmp_path, serving_state(releases=[]))
    return module.Worker(agent, {"DATABASE_URL": os.environ["TEST_DATABASE_URL"]})  # type: ignore[arg-type]


def _limits(db: psycopg.Connection) -> tuple[str, str, str]:
    row = db.execute(
        "SELECT current_setting('statement_timeout'),current_setting('lock_timeout'),"
        "current_setting('transaction_read_only')"
    ).fetchone()
    assert row is not None
    return row


def test_planning_outlasts_the_default_limit_and_stays_read_only(worker: module.Worker) -> None:
    with worker.planning() as db:
        assert _limits(db) == ("5min", "1s", "on")
        # Longer than the connection's 15 s limit, which cancelled the 06:42 recheck.
        db.execute("SELECT pg_sleep(16)")
        with pytest.raises(errors.ReadOnlySqlTransaction):
            db.execute("CREATE TABLE football.recheck_planning_probe (id int)")
    # The write connection keeps its statement and lock limits.
    with worker.connect(read_only=False) as db:
        assert _limits(db) == ("15s", "1s", "off")


@pytest.mark.parametrize("fails", [False, True])
def test_the_limit_ends_with_the_planning_transaction(worker: module.Worker, fails: bool) -> None:
    with worker.connect() as db:
        try:
            with db.transaction():
                db.execute(module.PLANNING_STATEMENT_TIMEOUT)
                assert _limits(db)[0] == "5min"
                if fails:
                    db.execute("SELECT 1/0")
        except errors.DivisionByZero:
            assert fails
        assert _limits(db)[0] == "15s"


def test_a_rollback_keeps_the_limits_the_connection_was_opened_with(
    worker: module.Worker,
) -> None:
    """R08's batch set 45 min / 30 s with SET in its first transaction; the rollback
    after a lock wait reverted both to 15 s / 1 s and a later statement was cancelled
    (QueryCanceled, 13 December 2026). Connection options survive the rollback."""
    with worker.connect(read_only=False, statement_timeout="45min", lock_timeout="30s") as db:
        assert _limits(db) == ("45min", "30s", "off")
        with pytest.raises(errors.DivisionByZero):
            db.execute("SELECT 1/0")
        db.rollback()
        assert _limits(db) == ("45min", "30s", "off")


@pytest.mark.parametrize("value", ["", "0", "45", "1; DROP TABLE x", "-1s", "5 min"])
def test_connection_limits_accept_only_a_number_and_unit(worker: module.Worker, value: str) -> None:
    with pytest.raises(ValueError):
        worker.connect(statement_timeout=value)
