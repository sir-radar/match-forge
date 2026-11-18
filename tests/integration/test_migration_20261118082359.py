"""The lifecycle owner check admits restore verification and reverses only when unused."""

import json
import subprocess
from typing import Any

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261118082359"
_INSERT = """
INSERT INTO football.storage_lifecycle_resources(identity_key, resource_class, backend, identity,
  location, owner_kind, owner_ref, created_at, last_activity_at)
VALUES (%s, 'TEST_DATABASE', 'postgres', %s, 'cluster/football_restore_test', %s, '{}',
  now(), now())
"""


def _register(connection: psycopg.Connection[Any], owner_kind: str, oid: int = 1) -> None:
    identity = {"system_identifier": "cluster", "oid": oid, "database": "football_restore_test"}
    connection.execute(_INSERT, (f"postgres:cluster:{oid}", json.dumps(identity), owner_kind))


def _down(url: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, "down"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_restore_verification_owner_kind_is_accepted_and_others_rejected() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        _register(connection, "RESTORE_VERIFICATION")
        connection.commit()
        with pytest.raises(CheckViolation) as error:
            _register(connection, "UNKNOWN_OWNER", oid=2)
        assert error.value.diag.constraint_name == "storage_lifecycle_resources_owner_kind_check"


def test_down_restores_the_previous_check_and_refuses_while_rows_exist() -> None:
    # Pinned to this version: goose down reverses the newest applied migration.
    with isolated_database(VERSION) as url:
        assert _down(url).returncode == 0
        with psycopg.connect(url) as connection, pytest.raises(CheckViolation):
            _register(connection, "RESTORE_VERIFICATION")
        _migrate(url, "up-to", VERSION)
        with psycopg.connect(url) as connection:
            _register(connection, "RESTORE_VERIFICATION")
        # Lifecycle rows are retained, so the narrower check cannot be restored over them.
        refused = _down(url)
        assert refused.returncode != 0
        assert "storage_lifecycle_resources_owner_kind_check" in refused.stderr
        with psycopg.connect(url) as connection:
            version = connection.execute(
                "SELECT max(version_id) FROM goose_db_version WHERE is_applied"
            ).fetchone()
        assert version == (int(VERSION),)
