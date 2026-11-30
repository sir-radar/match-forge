"""A kickoff change queues its fixture for same-event reassessment in the same transaction.

The scheduled same-event pass covers only the recent sync window, so a historical
kickoff correction never met its duplicate. The queue is filled by an owner-defined
trigger, claimed atomically (a rollback returns the rows) and drained by the
unscoped fixture reconciliation.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import psycopg
from football.product.fixture_reconciliation import reconcile_product_fixtures

from tests.integration.test_migration_20261129155821 import BEFORE, _goose, seed_v1_history
from tests.integration.test_team_identity_correction import isolated_database

PENDING = "SELECT fixture_id FROM football.fixture_same_event_pending ORDER BY 1"


def test_kickoff_changes_are_queued_claimed_once_and_drained(tmp_path: Path) -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            seed_v1_history(c, tmp_path)
        _goose(url, "up-to", "20261129155700")
        with psycopg.connect(url) as c:
            fixtures = [
                r[0]
                for r in c.execute(
                    "SELECT fixture_id FROM football.product_fixtures ORDER BY 1"
                ).fetchall()
            ]
            # Score-only changes queue nothing; a kickoff change queues its fixture once.
            c.execute("UPDATE football.product_fixtures SET home_score = home_score")
            c.execute(
                "UPDATE football.product_fixtures SET kickoff_at = kickoff_at + %s"
                " WHERE fixture_id = %s",
                (timedelta(hours=1), fixtures[0]),
            )
            c.execute(
                "UPDATE football.product_fixtures SET kickoff_at = kickoff_at - %s"
                " WHERE fixture_id = %s",
                (timedelta(hours=1), fixtures[0]),
            )
            c.commit()
            assert c.execute(PENDING).fetchall() == [(fixtures[0],)]

            # A rolled-back claim leaves the row queued.
            assert c.execute("SELECT football.claim_fixture_same_event(5)").fetchone() == (
                [fixtures[0]],
            )
            c.rollback()
            assert c.execute(PENDING).fetchall() == [(fixtures[0],)]

            # A concurrent claimer skips the locked row instead of waiting or taking it.
            c.execute("SELECT football.claim_fixture_same_event(5)")
            with psycopg.connect(url) as other:
                assert other.execute("SELECT football.claim_fixture_same_event(5)").fetchone() == (
                    [],
                )
            c.rollback()

        # The current reconciler also drains the derived standings queue,
        # which was introduced after the kickoff reassessment migration.
        _goose(url, "up")
        with psycopg.connect(url) as c:
            assert (fixtures[0],) in c.execute(PENDING).fetchall()
            reconcile_product_fixtures(c)
            c.commit()
            assert c.execute(PENDING).fetchall() == []
