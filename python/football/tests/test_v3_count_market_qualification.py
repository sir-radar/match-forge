"""V3 M07/M08: count markets qualify only with rule identity and support."""

from __future__ import annotations

from datetime import date

from football.forecasting.count_market_qualification import (
    QUALIFIED,
    SUPPORT_BLOCKED,
    CountMarketEvidence,
    qualify,
)


def test_measured_operating_corners_are_an_exact_support_blocker() -> None:
    verdict = qualify(
        CountMarketEvidence("corners", 2748, 732, 614, date(2026, 8, 25), date(2026, 11, 29))
    )
    assert verdict["verdict"] == SUPPORT_BLOCKED
    assert verdict["exact_agreement"] == 0.8388
    assert verdict["unmet"] == [
        "exact_agreement 0.8388 < 0.98",
        "fixtures 2748 < 20000",
        "history_days 96 < 730",
    ]


def test_identifiable_and_supported_counts_qualify_and_missing_pairs_block() -> None:
    supported = CountMarketEvidence(
        "red_cards", 40_000, 900, 890, date(2023, 8, 1), date(2026, 5, 1)
    )
    assert qualify(supported)["verdict"] == QUALIFIED
    unpaired = CountMarketEvidence("cards", 40_000, 0, 0, date(2023, 8, 1), date(2026, 5, 1))
    verdict = qualify(unpaired)
    assert verdict["verdict"] == SUPPORT_BLOCKED
    assert verdict["exact_agreement"] is None
