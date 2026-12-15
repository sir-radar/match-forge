"""Per-line Over/Under Goals market catalogue migration: seed, deprecation, overrides, rollback."""

from __future__ import annotations

from decimal import Decimal

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261215103900"
VERSION = "20261215121031"

EXPECTED_GOAL_MARKETS = (
    "TOTAL_GOALS_1_5",
    "TOTAL_GOALS_2_5",
    "TOTAL_GOALS_3_5",
    "TOTAL_GOALS_4_5",
    "TOTAL_GOALS_5_5",
)


def test_split_total_goals_migration_seeds_lines_preserves_fk_and_rolls_back() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        # Simulate an existing override + audit event on TOTAL_GOALS before upgrading.
        c.execute(
            "INSERT INTO football.market_threshold_overrides "
            "(market_id, threshold_pct, updated_by) VALUES ('TOTAL_GOALS', 85.00, 'admin')"
        )
        c.execute(
            "INSERT INTO football.market_threshold_audit_events "
            "(scope, market_id, action, previous_threshold_pct, new_threshold_pct, "
            "previous_effective_pct, new_effective_pct, actor_id) "
            "VALUES ('MARKET_OVERRIDE', 'TOTAL_GOALS', 'SET_MARKET_OVERRIDE', NULL, 85.00, "
            "80.00, 85.00, 'admin')"
        )

        _migrate(url, "up-to", VERSION)

        rows = c.execute(
            "SELECT market_id, display_name, prediction_enabled, support_status, deprecated "
            "FROM football.market_catalogue "
            "WHERE market_id = 'TOTAL_GOALS' OR market_id LIKE 'TOTAL_GOALS\\_%' "
            "ORDER BY market_id"
        ).fetchall()
        by_id = {row[0]: row for row in rows}

        assert by_id["TOTAL_GOALS"][2] is False
        assert by_id["TOTAL_GOALS"][3] == "DEPRECATED"
        assert by_id["TOTAL_GOALS"][4] is True
        assert "TOTAL_GOALS_0_5" not in by_id

        for idx, market_id in enumerate(EXPECTED_GOAL_MARKETS):
            assert market_id in by_id
            assert by_id[market_id][2] is True
            assert by_id[market_id][3] == "PREDICTION_ENABLED"
            assert by_id[market_id][4] is False

            # Each line accepts its own independent threshold override.
            c.execute(
                "INSERT INTO football.market_threshold_overrides "
                "(market_id, threshold_pct, updated_by) VALUES (%s, %s, 'admin')",
                (market_id, Decimal("70.00") + idx),
            )

        # Pre-existing TOTAL_GOALS override & audit event remain intact.
        legacy_override = c.execute(
            "SELECT threshold_pct FROM football.market_threshold_overrides "
            "WHERE market_id = 'TOTAL_GOALS'"
        ).fetchone()
        assert legacy_override == (Decimal("85.00"),)

        # Clean up test overrides on new rows before verifying downgrade.
        c.execute(
            "DELETE FROM football.market_threshold_overrides WHERE market_id = ANY(%s)",
            (list(EXPECTED_GOAL_MARKETS),),
        )
        _migrate(url, "down-to", PREVIOUS)

        restored = c.execute(
            "SELECT prediction_enabled, support_status, deprecated "
            "FROM football.market_catalogue WHERE market_id = 'TOTAL_GOALS'"
        ).fetchone()
        assert restored == (True, "PREDICTION_ENABLED", False)

        remaining = c.execute(
            "SELECT count(*) FROM football.market_catalogue WHERE market_id = ANY(%s)",
            (list(EXPECTED_GOAL_MARKETS),),
        ).fetchone()
        assert remaining == (0,)
