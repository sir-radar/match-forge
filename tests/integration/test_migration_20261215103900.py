"""Market threshold management tables: seed, constraints, append-only audit, and rollback."""

from __future__ import annotations

from decimal import Decimal

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261214133838"
VERSION = "20261215103900"


def test_market_threshold_migration_seeds_and_enforces_constraints() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _migrate(url, "up-to", VERSION)

        row = c.execute(
            "SELECT default_threshold_pct, version FROM football.market_threshold_global_settings"
        ).fetchone()
        assert row == (Decimal("80.00"), 1)

        counts = c.execute(
            "SELECT count(*), count(*) FILTER (WHERE prediction_enabled) "
            "FROM football.market_catalogue"
        ).fetchone()
        assert counts is not None
        assert counts[0] >= 112
        assert counts[1] == 28

        # Invalid thresholds (< 0 or > 100) are rejected by CHECK constraints.
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(
                "INSERT INTO football.market_threshold_overrides "
                "(market_id, threshold_pct, updated_by) VALUES ('BTTS', -0.01, 'admin')"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(
                "INSERT INTO football.market_threshold_overrides "
                "(market_id, threshold_pct, updated_by) VALUES ('BTTS', 100.01, 'admin')"
            )

        # Unknown market_id is rejected by FK.
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            c.execute(
                "INSERT INTO football.market_threshold_overrides "
                "(market_id, threshold_pct, updated_by) "
                "VALUES ('NON_EXISTENT_MARKET', 75.00, 'admin')"
            )

        # Valid override + audit event succeed; audit event is immutable.
        c.execute(
            "INSERT INTO football.market_threshold_overrides "
            "(market_id, threshold_pct, updated_by) VALUES ('BTTS', 70.00, 'admin')"
        )
        event_row = c.execute(
            "INSERT INTO football.market_threshold_audit_events "
            "(scope, market_id, action, previous_threshold_pct, new_threshold_pct, "
            "previous_effective_pct, new_effective_pct, actor_id) "
            "VALUES ('MARKET_OVERRIDE', 'BTTS', 'SET_MARKET_OVERRIDE', NULL, 70.00, "
            "80.00, 70.00, 'admin') "
            "RETURNING event_id"
        ).fetchone()
        assert event_row is not None

        with pytest.raises(psycopg.errors.RaiseException):
            c.execute(
                "UPDATE football.market_threshold_audit_events SET new_effective_pct = 75.00 "
                "WHERE event_id = %s",
                (event_row[0],),
            )
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute(
                "DELETE FROM football.market_threshold_audit_events WHERE event_id = %s",
                (event_row[0],),
            )

        # Committed product events accept the report + fixture threshold invalidation shape.
        c.execute(
            "SELECT football.stage_product_events(%s::jsonb)",
            (
                '[{"scope":"admin:sync","entity_type":"report",'
                '"entity_id":"00000000-0000-0000-0000-000000000001",'
                '"changes":["thresholds"],"invalidates":["market_thresholds","high_probability_markets"]},'
                '{"scope":"fixtures:2026-12-15","entity_type":"fixture",'
                '"entity_id":"00000000-0000-0000-0000-000000000002",'
                '"changes":["thresholds"],"invalidates":["high_probability_markets"]}]',
            ),
        )

        _migrate(url, "down-to", PREVIOUS)
        exists = c.execute(
            "SELECT to_regclass('football.market_catalogue')"
        ).fetchone()
        assert exists == (None,)
