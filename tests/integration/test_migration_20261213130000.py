"""Active sync-run index (#1216): partial, valid, used by active lookups, and rolled back."""

from __future__ import annotations

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261213114007"
VERSION = "20261213130000"
INDEX = "product_sync_runs_active"


def _definition(c: psycopg.Connection[object]) -> tuple[bool, str] | None:
    row = c.execute(
        """SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i
           JOIN pg_class c ON c.oid=i.indexrelid
           JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname='football' AND c.relname=%s""",
        (INDEX,),
    ).fetchone()
    return None if row is None else (bool(row[0]), str(row[1]))


def test_active_index_is_partial_used_and_rolled_back() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _migrate(url, "up-to", VERSION)
        found = _definition(c)
        assert found is not None and found[0]
        assert "(sync_type, requested_at, run_id)" in found[1]
        assert "WHERE (status = ANY (ARRAY['QUEUED'::text, 'RUNNING'::text]))" in found[1]
        c.execute("SET enable_seqscan = off")
        plan = "\n".join(
            str(line[0])
            for line in c.execute(
                """EXPLAIN SELECT run_id FROM football.product_sync_runs
                   WHERE sync_type = 'RESULT_RECOVERY' AND status IN ('QUEUED', 'RUNNING')
                   ORDER BY requested_at, run_id LIMIT 1"""
            )
        )
        assert INDEX in plan
        _migrate(url, "down-to", PREVIOUS)
        assert _definition(c) is None
        _migrate(url, "up-to", VERSION)
        assert _definition(c) is not None
