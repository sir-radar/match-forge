"""Tests for the centralized canonical market catalogue."""

from __future__ import annotations

from football.forecasting.canonical_market_catalogue import (
    SUPPORTED_TOTAL_GOAL_LINES,
    canonical_market_catalogue,
    catalogue_as_dicts,
)
from football.forecasting.market_catalogue import market_catalogue
from football.forecasting.market_projection import score_markets
from football.product.market_coverage import COVERAGE


def test_canonical_catalogue_covers_all_registries_without_duplicates() -> None:
    entries = canonical_market_catalogue()
    ids = [entry.market_id for entry in entries]
    assert len(ids) == len(set(ids)), "canonical market_ids must be unique"

    projected_ids = {market.market_id for market in score_markets()}
    catalogue_ids = {definition.market_id for definition in market_catalogue()}
    unmapped_cov_ids = {
        cov.key for cov in COVERAGE if cov.projection is None and cov.catalogue is None
    }

    assert projected_ids <= set(ids)
    assert catalogue_ids <= set(ids)
    assert unmapped_cov_ids <= set(ids)


def test_prediction_enabled_matches_only_verified_score_markets() -> None:
    entries = {entry.market_id: entry for entry in canonical_market_catalogue()}
    projected_ids = {market.market_id for market in score_markets()} - {"TOTAL_GOALS"}
    per_line_goal_ids = {f"TOTAL_GOALS_{line.replace('.', '_')}" for line in SUPPORTED_TOTAL_GOAL_LINES}
    expected_enabled_ids = projected_ids | per_line_goal_ids

    for market_id, entry in entries.items():
        if market_id in expected_enabled_ids:
            assert entry.prediction_enabled is True
            assert entry.support_status == "PREDICTION_ENABLED"
            assert entry.producing_models == ("transferable-rolling-goals-poisson-v1",)
        else:
            assert entry.prediction_enabled is False
            assert entry.support_status != "PREDICTION_ENABLED"
            assert entry.producing_models == ()


def test_total_goals_lines_are_distinct_and_0_5_is_excluded() -> None:
    entries = {entry.market_id: entry for entry in canonical_market_catalogue()}
    for line in ("1.5", "2.5", "3.5", "4.5", "5.5"):
        market_id = f"TOTAL_GOALS_{line.replace('.', '_')}"
        assert market_id in entries
        entry = entries[market_id]
        assert entry.display_name == f"Over/Under {line} Goals"
        assert entry.prediction_enabled is True
        assert entry.support_status == "PREDICTION_ENABLED"
        assert entry.deprecated is False
        assert f"over {line}" in entry.aliases
        assert f"under {line}" in entry.aliases

    assert entries["TOTAL_GOALS"].deprecated is True
    assert entries["TOTAL_GOALS"].prediction_enabled is False
    assert entries["TOTAL_GOALS"].support_status == "DEPRECATED"
    assert "TOTAL_GOALS_0_5" not in entries
    assert not any(
        entry.prediction_enabled and ("0.5" in entry.market_id or "0_5" in entry.market_id)
        for entry in entries.values()
    )


def test_recognized_non_production_markets_are_present() -> None:
    entries = {entry.market_id: entry for entry in canonical_market_catalogue()}
    for expected in ("CORNERS_TOTAL", "CARDS_TOTAL", "FIRST_HALF_RESULT", "WIN_EITHER_HALF"):
        assert expected in entries
        assert entries[expected].prediction_enabled is False


def test_catalogue_as_dicts_is_deterministic_and_json_ready() -> None:
    first = catalogue_as_dicts()
    second = catalogue_as_dicts()
    assert first == second
    assert len(first) >= 112
    for row in first:
        assert isinstance(row["aliases"], list)
        assert isinstance(row["producing_models"], list)
        assert isinstance(row["inconsistencies"], list)
