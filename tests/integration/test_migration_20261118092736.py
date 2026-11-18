"""Lifecycle run reports are append-only, consistent, and the table reverses cleanly."""

import json
import subprocess
from typing import Any

import psycopg
import pytest
from psycopg.errors import CheckViolation, ObjectNotInPrerequisiteState

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261118092736"
PREVIOUS = "20261118082359"
_INSERT = """
INSERT INTO football.storage_lifecycle_runs(run_trigger, dry_run, planned_at, pressure,
  host_free_bytes, selected_count, deferred_count, excluded_count, estimated_bytes,
  deleted_count, failed_count, reclaimed_bytes, recorded_by, plan)
VALUES (%s, %s, now(), false, 1, 1, 0, 2, 10, %s, 0, %s, 'policy:record:owner', %s)
RETURNING run_id
"""


def _report(
    connection: psycopg.Connection[Any],
    trigger: str,
    dry_run: bool,
    deleted: int = 0,
    reclaimed: int = 0,
) -> int:
    row = connection.execute(
        _INSERT, (trigger, dry_run, deleted, reclaimed, json.dumps({"selected": []}))
    ).fetchone()
    assert row is not None
    return int(row[0])


def _table_exists(url: str) -> bool:
    with psycopg.connect(url) as connection:
        row = connection.execute(
            "SELECT to_regclass('football.storage_lifecycle_runs') IS NOT NULL"
        ).fetchone()
    return bool(row and row[0])


def test_run_reports_are_append_only_and_consistent() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        run = _report(connection, "SCHEDULED", False, deleted=1, reclaimed=5)
        _report(connection, "MANUAL_DRY_RUN", True)
        connection.commit()
        for statement in (
            "UPDATE football.storage_lifecycle_runs SET reclaimed_bytes=0 WHERE run_id=%s",
            "DELETE FROM football.storage_lifecycle_runs WHERE run_id=%s",
        ):
            with pytest.raises(ObjectNotInPrerequisiteState):
                connection.execute(statement, (run,))
            connection.rollback()
        # A dry run cannot report deletions, and a manual run is always a dry run.
        with pytest.raises(CheckViolation):
            _report(connection, "SCHEDULED", True, deleted=1, reclaimed=5)
        connection.rollback()
        with pytest.raises(CheckViolation):
            _report(connection, "MANUAL_DRY_RUN", False)
        connection.rollback()
        with pytest.raises(CheckViolation):
            _report(connection, "SOMETHING_ELSE", True)


def test_down_drops_only_the_run_reports() -> None:
    with isolated_database(VERSION) as url:
        assert _table_exists(url)
        result = subprocess.run(
            ["goose", "-dir", "infrastructure/migrations", "postgres", url, "down-to", PREVIOUS],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert not _table_exists(url)
        with psycopg.connect(url) as connection:
            lifecycle = connection.execute(
                "SELECT to_regclass('football.storage_lifecycle_resources') IS NOT NULL"
            ).fetchone()
        assert lifecycle == (True,)
        _migrate(url, "up-to", VERSION)
        assert _table_exists(url)
