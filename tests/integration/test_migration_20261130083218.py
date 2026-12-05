"""The scheduled worker role can retire redundant read reports.

The retirement routines of 20261130064337 ran as the caller. The scoped worker holds
no grant on their state, rollup or delete targets, so every PUBLIC_REPORTS run in
production failed with "permission denied for table read_report_retirement_state".
They are owner-defined now; this runs the step as the real scoped role.
"""

from __future__ import annotations

import os
import secrets

import psycopg
from football.product.public_reports import run_pending_public_reports
from psycopg.conninfo import make_conninfo

from scripts import v3_roles
from tests.integration.historical_role_matrix import historical_role_matrix
from tests.integration.test_live_context import FIXTURE
from tests.integration.test_migration_20261130064337 import publish_copy, seeded
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_read_report_retirement import BEFORE, reports
from tests.integration.test_team_identity_correction import isolated_database

PREFIX = f"mf_r{os.getpid()}_"


def test_worker_role_runs_the_retirement_step() -> None:
    with isolated_database(BEFORE) as url:
        seeded(url)
        for commit in ("1", "2"):
            assert publish_copy(url, "CONTEXT", FIXTURE, commit * 40) == "published"
        with psycopg.connect(url) as c:
            copies = reports(c)["CONTEXT"]
        _migrate(url, "up-to", "20261130083218")
        with psycopg.connect(url, autocommit=True) as admin:
            matrix = historical_role_matrix(admin)
            passwords = {n: secrets.token_hex(16) for n, s in matrix["roles"].items() if s["login"]}
            bootstrap = str(admin.execute("SELECT current_user").fetchone()[0])  # type: ignore[index]
            v3_roles.run(admin, v3_roles.provision_statements(matrix, PREFIX, bootstrap, passwords))
        worker = make_conninfo(
            url, user=f"{PREFIX}matchforge_worker", password=passwords["matchforge_worker"]
        )
        try:
            with psycopg.connect(worker) as c:
                result = run_pending_public_reports(
                    c, code_commit_sha="f" * 40, dependency_lock_sha256="d" * 64
                )
                retirement = result["read_report_retirement"]
                assert "error" not in retirement, retirement
                assert (retirement["retired"], retirement["pass_complete"]) == (1, True)
            with psycopg.connect(url) as c:
                assert reports(c)["CONTEXT"] == copies[1:]
        finally:
            with psycopg.connect(url, autocommit=True) as admin:
                v3_roles.run(admin, v3_roles.rollback_statements(matrix, PREFIX, bootstrap))
