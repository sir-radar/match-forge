"""Market threshold management tables: seed, constraints, append-only audit, and rollback."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import jsonschema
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

        # Committed product events accept the report + fixture threshold invalidation shape
        # and conform to product-event-v1.schema.json; rolled-back transactions leave 0 rows.
        before_events = c.execute("SELECT count(*) FROM football.product_events").fetchone()
        assert before_events is not None
        before_count = before_events[0]

        with psycopg.connect(url, autocommit=False) as tx_conn:
            tx_conn.execute(
                "SELECT football.stage_product_events(%s::jsonb)",
                (
                    '[{"scope":"admin:sync","entity_type":"report",'
                    '"entity_id":"00000000-0000-0000-0000-000000000001",'
                    '"changes":["thresholds"],'
                    '"invalidates":["market_thresholds","high_probability_markets"]},'
                    '{"scope":"fixtures:2026-12-15","entity_type":"fixture",'
                    '"entity_id":"00000000-0000-0000-0000-000000000002",'
                    '"changes":["thresholds"],'
                    '"invalidates":["fixture","high_probability_markets"]}]',
                ),
            )
            tx_conn.rollback()
        rolled_back = c.execute("SELECT count(*) FROM football.product_events").fetchone()
        assert rolled_back == (before_count,)

        with psycopg.connect(url, autocommit=False) as tx_conn:
            tx_conn.execute(
                "SELECT football.stage_product_events(%s::jsonb)",
                (
                    '[{"scope":"admin:sync","entity_type":"report",'
                    '"entity_id":"00000000-0000-0000-0000-000000000001",'
                    '"changes":["thresholds"],'
                    '"invalidates":["market_thresholds","high_probability_markets"]},'
                    '{"scope":"fixtures:2026-12-15","entity_type":"fixture",'
                    '"entity_id":"00000000-0000-0000-0000-000000000002",'
                    '"changes":["thresholds"],'
                    '"invalidates":["fixture","high_probability_markets"]}]',
                ),
            )
            tx_conn.commit()

        published = c.execute(
            "SELECT schema_version, change_id::text, scope, stream_offset, entity_type, "
            "entity_id::text, entity_version, previous_version, changes, invalidates, "
            "payload, published_at "
            "FROM football.product_events ORDER BY event_id DESC LIMIT 2"
        ).fetchall()
        assert len(published) == 2
        schema_path = (
            Path(__file__).resolve().parents[2]
            / "schemas/contracts/product-event-v1.schema.json"
        )
        schema = json.loads(schema_path.read_text())
        for row in published:
            assert row[3] is not None and row[6] is not None
            event_doc = {
                "schema_version": row[0],
                "change_id": row[1],
                "scope": row[2],
                "offset": row[3],
                "entity_type": row[4],
                "entity_id": row[5],
                "version": row[6],
                "previous_version": row[7],
                "changes": row[8],
                "invalidates": row[9],
                "payload": row[10],
                "published_at": row[11].isoformat(),
            }
            jsonschema.validate(event_doc, schema)

        _migrate(url, "down-to", PREVIOUS)
        exists = c.execute(
            "SELECT to_regclass('football.market_catalogue')"
        ).fetchone()
        assert exists == (None,)
