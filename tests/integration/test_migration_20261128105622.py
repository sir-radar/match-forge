"""R08: a completed recovery ledger row (the #486 ledger) is a permanent record."""

from __future__ import annotations

import os

import psycopg
import pytest


def test_completed_recovery_runs_cannot_change_but_open_runs_can() -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        c.execute(
            """INSERT INTO football.historical_recovery_runs
               (kind,status,inventory_after,finished_at)
               VALUES ('R08_DONE','COMPLETED','{"missing":0}',clock_timestamp()),
                      ('R08_OPEN','RUNNING',NULL,NULL)"""
        )
        c.execute(
            "UPDATE football.historical_recovery_runs SET stages='{\"a\":{}}' WHERE kind='R08_OPEN'"
        )
        for statement in (
            "UPDATE football.historical_recovery_runs SET error='x' WHERE kind='R08_DONE'",
            "DELETE FROM football.historical_recovery_runs WHERE kind='R08_DONE'",
            "TRUNCATE football.historical_recovery_runs",
        ):
            with pytest.raises(psycopg.errors.RaiseException), c.transaction():
                c.execute(statement)
        c.execute("DELETE FROM football.historical_recovery_runs WHERE kind='R08_OPEN'")
        assert c.execute(
            "SELECT kind,error FROM football.historical_recovery_runs WHERE kind LIKE 'R08_%'"
        ).fetchall() == [("R08_DONE", None)]
