"""Team-reconciliation audit tables are append-only, consistent, and reverse cleanly."""

import subprocess
from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation, RaiseException, UniqueViolation

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261118132415"
PREVIOUS = "20261118092736"
TABLES = (
    "product_team_reconciliation_runs",
    "product_team_reconciliation_outcomes",
    "product_team_reconciliation_activations",
)
_RUN = """INSERT INTO football.product_team_reconciliation_runs (policy_version,mode,status)
          VALUES ('ProductTeamMergeAutomationPolicyV1',%s,'RUNNING') RETURNING run_id"""


def _tables(url: str) -> set[str]:
    with psycopg.connect(url) as connection:
        return {
            name
            for name in TABLES
            if connection.execute("SELECT to_regclass(%s)", (f"football.{name}",)).fetchone()
            != (None,)
        }


def test_outcomes_and_activations_are_append_only_and_one_pass_runs() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        run = connection.execute(_RUN, ("DRY_RUN",)).fetchone()
        assert run is not None
        teams = [uuid4(), uuid4()]
        connection.execute(
            """INSERT INTO football.product_team_reconciliation_outcomes
                   (run_id,group_key,team_ids,outcome,reasons)
               VALUES (%s,'a,b',%s,'HELD','{MULTI_ID_GROUP}')""",
            (run[0], teams),
        )
        connection.execute(
            """INSERT INTO football.product_team_reconciliation_activations
                   (policy_version,active,approval_reference,gates)
               VALUES ('ProductTeamMergeAutomationPolicyV1',false,'owner','[]')"""
        )
        connection.commit()
        for statement in (
            "UPDATE football.product_team_reconciliation_outcomes SET reasons='{}'",
            "DELETE FROM football.product_team_reconciliation_outcomes",
            "UPDATE football.product_team_reconciliation_activations SET active=true",
            "DELETE FROM football.product_team_reconciliation_activations",
        ):
            with pytest.raises(RaiseException, match="append-only"):
                connection.execute(statement)
            connection.rollback()
        # A second pass cannot start while one is RUNNING.
        with pytest.raises(UniqueViolation):
            connection.execute(_RUN, ("APPLY",))
        connection.rollback()
        # An applied outcome names its decision; activation records the deployment time.
        with pytest.raises(CheckViolation):
            connection.execute(
                """INSERT INTO football.product_team_reconciliation_outcomes
                       (run_id,group_key,team_ids,survivor_team_id,absorbed_team_id,outcome)
                   VALUES (%s,'c,d',%s,%s,%s,'APPLIED')""",
                (run[0], teams, *teams),
            )
        connection.rollback()
        with pytest.raises(CheckViolation):
            connection.execute(
                """INSERT INTO football.product_team_reconciliation_activations
                       (policy_version,active,approval_reference,gates)
                   VALUES ('ProductTeamMergeAutomationPolicyV1',true,'owner','[]')"""
            )
        connection.rollback()
        # A finished pass needs a finish time.
        with pytest.raises(CheckViolation):
            connection.execute(
                "UPDATE football.product_team_reconciliation_runs SET status='COMPLETED'"
            )


def test_down_drops_only_the_reconciliation_tables() -> None:
    with isolated_database(VERSION) as url:
        assert _tables(url) == set(TABLES)
        result = subprocess.run(
            ["goose", "-dir", "infrastructure/migrations", "postgres", url, "down-to", PREVIOUS],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert _tables(url) == set()
        with psycopg.connect(url) as connection:
            assert connection.execute(
                "SELECT to_regclass('football.product_team_merge_decisions') IS NOT NULL"
            ).fetchone() == (True,)
        _migrate(url, "up-to", VERSION)
        assert _tables(url) == set(TABLES)
