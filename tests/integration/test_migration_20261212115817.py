"""Backup jobs: one unfinished job, honest terminal states, one retention rule, full history."""

from __future__ import annotations

import json
import subprocess
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import Connection
from psycopg.errors import CheckViolation, UniqueViolation

from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261212115817"
REPOSITORY = "c" * 64


def add_job(connection: Connection[Any], **columns: Any) -> UUID:
    values = {
        "job_id": uuid4(),
        "trigger": "MANUAL",
        "scope": "FULL_RECOVERY",
        "requested_by": "test",
        **columns,
    }
    names, marks = ", ".join(values), ", ".join(["%s"] * len(values))
    connection.execute(
        f"INSERT INTO football.backup_jobs({names}) VALUES ({marks})",  # noqa: S608
        tuple(values.values()),
    )
    return values["job_id"]


def add_backup(connection: Connection[Any], captured: str, **columns: Any) -> UUID:
    return add_job(
        connection,
        **{
            "state": "COMPLETED",
            "overall_progress": 1,
            "finished_at": captured,
            "snapshot_id": uuid4().hex * 2,
            "repository_id": REPOSITORY,
            "summary": json.dumps({"captured_at": captured}),
            **columns,
        },
    )


def test_job_states_cannot_contradict_each_other() -> None:
    with isolated_database() as url, psycopg.connect(url, autocommit=True) as connection:
        job = add_job(connection)
        for state in ("QUEUED", "RUNNING", "PAUSED"):
            with pytest.raises(UniqueViolation):
                add_job(connection, state=state, paused_at="now" if state == "PAUSED" else None)
        for claim in (
            "state = 'PAUSED'",
            "state = 'COMPLETED', finished_at = now()",
            "state = 'COMPLETED', finished_at = now(), overall_progress = 1",
            "overall_progress = 1",
            "state = 'FAILED', finished_at = now()",
            "state = 'CANCELLED'",
            "protected = true, expired_at = now()",
        ):
            with pytest.raises(CheckViolation):
                connection.execute(
                    f"UPDATE football.backup_jobs SET {claim} WHERE job_id = %s",  # noqa: S608
                    (job,),
                )


def test_retention_keeps_protected_latest_and_one_per_period() -> None:
    with isolated_database() as url, psycopg.connect(url, autocommit=True) as connection:
        expected = {
            add_backup(connection, "2026-12-12T10:00:00Z"): (True, "LAST_VERIFIED"),
            add_backup(connection, "2026-12-12T08:00:00Z"): (True, "LATEST"),
            add_backup(connection, "2026-12-11T20:00:00Z"): (True, "DAILY"),
            add_backup(connection, "2026-12-11T09:00:00Z"): (False, "EXPIRED"),
            add_backup(connection, "2026-12-06T09:00:00Z"): (True, "WEEKLY"),
            add_backup(connection, "2026-11-20T09:00:00Z"): (True, "MONTHLY"),
            add_backup(connection, "2026-11-19T09:00:00Z", protected=True): (True, "PROTECTED"),
            add_backup(connection, "2026-11-18T09:00:00Z", scope="GOVERNED_SCOPE"): (
                True,
                "LAST_VERIFIED",
            ),
            add_backup(connection, "2026-10-01T09:00:00Z"): (False, "EXPIRED"),
        }
        add_backup(connection, "2026-12-12T11:00:00Z", repository_id="d" * 64)
        add_backup(connection, "2026-12-12T11:00:00Z", expired_at="2026-12-12T12:00:00Z")
        rows = connection.execute(
            "SELECT job_id, keep, reason FROM football.backup_retention_plan(%s, 2, 2, 2, 2)",
            (REPOSITORY,),
        ).fetchall()
        assert {job: (keep, reason) for job, keep, reason in rows} == expected
        # The newest verified backup of each scope survives a policy that keeps nothing.
        kept = connection.execute(
            "SELECT reason, count(*) FROM football.backup_retention_plan(%s, 0, 0, 0, 0) "
            "WHERE keep GROUP BY reason ORDER BY reason",
            (REPOSITORY,),
        ).fetchall()
        assert kept == [("LAST_VERIFIED", 2), ("PROTECTED", 1)]


def test_history_keeps_earlier_runs_and_hides_attempts_of_jobs() -> None:
    with isolated_database() as url, psycopg.connect(url, autocommit=True) as connection:
        legacy, attempt = uuid4(), uuid4()
        job = add_backup(connection, "2026-12-12T10:00:00Z")
        for run, parameters in (
            (legacy, {"scope": "GOVERNED_SCOPE"}),
            (attempt, {"scope": "FULL_RECOVERY", "backup_job_id": str(job)}),
        ):
            connection.execute(
                "INSERT INTO football.product_sync_runs(run_id, sync_type, status, parameters) "
                "VALUES (%s, 'MANUAL_BACKUP', 'QUEUED', %s)",
                (run, json.dumps(parameters)),
            )
            connection.execute(
                "UPDATE football.product_sync_runs SET status = 'FAILED', finished_at = now(), "
                "error_message = 'x', summary = %s WHERE run_id = %s",
                (
                    json.dumps({"state": "DISCONNECTED", "message": "No drive", "errors": ["x"]}),
                    run,
                ),
            )
        rows = connection.execute(
            "SELECT job_id, source, state, scope, error_code, error_message, summary ? 'errors' "
            "FROM football.backup_history ORDER BY source"
        ).fetchall()
        assert rows == [
            (job, "JOB", "COMPLETED", "FULL_RECOVERY", None, None, False),
            (legacy, "LEGACY", "FAILED", "GOVERNED_SCOPE", "DISCONNECTED", "No drive", False),
        ]


def test_migration_reverses_without_touching_run_history() -> None:
    with isolated_database() as url:
        subprocess.run(
            ["goose", "-dir", "infrastructure/migrations", "postgres", url, "down-to"]
            + [str(int(VERSION) - 1)],
            check=True,
            capture_output=True,
        )
        with psycopg.connect(url) as connection:
            assert connection.execute(
                "SELECT to_regclass('football.backup_jobs'), "
                "to_regclass('football.backup_history'), "
                "to_regclass('football.product_sync_runs') IS NOT NULL"
            ).fetchone() == (None, None, True)
