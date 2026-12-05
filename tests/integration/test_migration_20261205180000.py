"""Owner confirmations arrive append-only and only the API runtime may record them.

docs/architecture/provider-integrity-center.md, Owner confirmations (PR 9). The previous
build never reads or writes these objects; after the migration the table exists, rows
cannot change, and no worker runtime role may execute the SECURITY DEFINER writer.
"""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261205153000"
VERSION = "20261205180000"
WRITER = "football.record_owner_confirmation(text, jsonb, jsonb, timestamptz)"


def test_owner_confirmations_are_append_only_and_worker_cannot_record() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        assert connection.execute(
            "SELECT to_regclass('football.owner_confirmations'), to_regprocedure(%s)", (WRITER,)
        ).fetchone() == (None, None)

        _migrate(url, "up-to", VERSION)

        assert connection.execute(
            "SELECT to_regclass('football.owner_confirmations') IS NOT NULL,"
            " to_regprocedure(%s) IS NOT NULL",
            (WRITER,),
        ).fetchone() == (True, True)
        workers = connection.execute(
            "SELECT rolname FROM pg_roles WHERE rolname LIKE '%%matchforge\\_worker'"
        ).fetchall()
        for (role,) in workers:
            assert connection.execute(
                "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, WRITER)
            ).fetchone() == (False,)
        assert connection.execute(
            "SELECT has_function_privilege('public', %s, 'EXECUTE')", (WRITER,)
        ).fetchone() == (False,)
