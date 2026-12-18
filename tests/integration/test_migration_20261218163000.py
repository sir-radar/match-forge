"""Excluded Goals markets & min_recommended_odds migration: seed, default, check, rollback."""

from __future__ import annotations

from decimal import Decimal

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261218013211"
VERSION = "20261218163000"

EXPECTED_EXCLUDED_MARKETS = (
    "EXCLUDED_TOTAL_GOALS",
    "EXCLUDED_HOME_GOALS",
    "EXCLUDED_AWAY_GOALS",
)


def test_excluded_goals_and_min_recommended_odds_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _migrate(url, "up-to", VERSION)

        min_odds = c.execute(
            "SELECT min_recommended_odds FROM football.market_threshold_global_settings WHERE singleton = true"
        ).fetchone()
        assert min_odds == (Decimal("1.08"),)

        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(
                "UPDATE football.market_threshold_global_settings SET min_recommended_odds = 0.99 WHERE singleton = true"
            )

        rows = c.execute(
            "SELECT market_id, prediction_enabled, support_status, external_normalization_supported, settlement_supported "
            "FROM football.market_catalogue WHERE market_id = ANY(%s) ORDER BY market_id",
            (list(EXPECTED_EXCLUDED_MARKETS),),
        ).fetchall()
        assert len(rows) == 3
        for market_id, pred, status, ext_norm, settle in rows:
            assert market_id in EXPECTED_EXCLUDED_MARKETS
            assert pred is True
            assert status == "PREDICTION_ENABLED"
            assert ext_norm is True
            assert settle is True

        _migrate(url, "down-to", PREVIOUS)

        remaining = c.execute(
            "SELECT count(*) FROM football.market_catalogue WHERE market_id = ANY(%s)",
            (list(EXPECTED_EXCLUDED_MARKETS),),
        ).fetchone()
        assert remaining == (0,)
