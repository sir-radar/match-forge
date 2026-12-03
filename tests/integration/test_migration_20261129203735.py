"""A session that assumes the owner role can fire lock-observing triggers.

The V3 migrate login connects with role=matchforge_owner. Without stats access such a
session cannot read its own pg_stat_activity.backend_start, so observe_work_lock
inserted NULL into a NOT NULL column and aborted the statement: release af2189b7
failed applying 20261129155821, because every product_team_match_history update takes
the identity admission lock. Provisioning now grants the owner pg_read_all_stats, and
this migration skips the metric when the start time is hidden anyway.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from scripts import v3_roles
from tests.integration.historical_role_matrix import historical_role_matrix
from tests.integration.test_migration_20261129155821 import BEFORE, _goose, seed_v1_history
from tests.integration.test_team_identity_correction import isolated_database

PREFIX = f"mf_l{os.getpid()}_"
TOUCH = "UPDATE football.product_team_match_history SET kickoff_at = kickoff_at"
HIDDEN = "SELECT backend_start IS NULL FROM pg_stat_activity WHERE pid = pg_backend_pid()"


def test_owner_role_session_updates_history(tmp_path: Path) -> None:
    owner = f"{PREFIX}matchforge_owner"
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            seed_v1_history(c, tmp_path)
        with psycopg.connect(url, autocommit=True) as admin:
            matrix = historical_role_matrix(admin)
            passwords = {n: secrets.token_hex(16) for n, s in matrix["roles"].items() if s["login"]}
            bootstrap = str(admin.execute("SELECT current_user").fetchone()[0])  # type: ignore[index]
            v3_roles.run(admin, v3_roles.provision_statements(matrix, PREFIX, bootstrap, passwords))
        migrate = make_conninfo(
            url,
            user=f"{PREFIX}matchforge_migrate",
            password=passwords["matchforge_migrate"],
            options=f"-c role={owner}",
        )
        try:
            # Provisioned roles: the owner session sees its own row; the repair runs.
            with psycopg.connect(migrate) as c:
                assert c.execute(HIDDEN).fetchone() == (False,)
                assert c.execute(TOUCH).rowcount == 3
            # Without the grant the old function aborts the update ...
            with psycopg.connect(url, autocommit=True) as admin:
                admin.execute(f'REVOKE pg_read_all_stats FROM "{owner}"')
            with psycopg.connect(migrate) as c:
                assert c.execute(HIDDEN).fetchone() == (True,)
                with pytest.raises(psycopg.errors.NotNullViolation):
                    c.execute(TOUCH)
            # ... and after this migration it only skips the metric.
            _goose(url, "up-to", "20261129203735")
            with psycopg.connect(migrate) as c:
                assert c.execute(TOUCH).rowcount == 3
        finally:
            with psycopg.connect(url, autocommit=True) as admin:
                v3_roles.run(admin, v3_roles.rollback_statements(matrix, PREFIX, bootstrap))
