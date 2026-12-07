"""Full resolution reference indexes (#900): foreign-key checks from matches use them."""

from __future__ import annotations

from uuid import UUID

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206150003"
VERSION = "20261207010000"
INDEXES = ("fixture_identity_resolutions_representative", "fixture_identity_resolutions_member")


def _valid(c: psycopg.Connection[object]) -> dict[str, bool]:
    return {
        str(name): bool(valid)
        for name, valid in c.execute(
            """SELECT c.relname,i.indisvalid FROM pg_index i
               JOIN pg_class c ON c.oid=i.indexrelid
               JOIN pg_namespace n ON n.oid=c.relnamespace
               WHERE n.nspname='football' AND c.relname=ANY(%s)""",
            (list(INDEXES),),
        )
    }


def test_resolution_reference_indexes_serve_the_foreign_key_check() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _migrate(url, "up-to", VERSION)
        assert _valid(c) == dict.fromkeys(INDEXES, True)
        # The foreign-key check's own query shape: equality on the column, no predicate.
        c.execute("SET enable_seqscan = off")
        for column in ("representative_fixture_id", "member_fixture_id"):
            plan = "\n".join(
                row[0]
                for row in c.execute(
                    f"EXPLAIN SELECT 1 FROM ONLY football.fixture_identity_resolutions "  # noqa: S608
                    f"WHERE {column} = %s FOR KEY SHARE",
                    (UUID(int=1),),
                )
            )
            assert f"fixture_identity_resolutions_{column.split('_')[0]}" in plan, plan
        _migrate(url, "down-to", PREVIOUS)
        assert _valid(c) == {}
        _migrate(url, "up-to", VERSION)
        assert _valid(c) == dict.fromkeys(INDEXES, True)
