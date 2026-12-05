"""V3 M12: per-fixture bundles with partial success, versions and honest dispositions."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from football.forecasting.fixture_bundle import (
    FAILED,
    SERVED,
    SHADOW,
    UNSUPPORTED,
    BundleError,
    FixtureBundle,
    assemble,
)

FIXTURE = UUID(int=7)
CUT = datetime(2030, 9, 1, tzinfo=UTC)
CHAMPION_1X2 = {"home": 0.5, "draw": 0.27, "away": 0.23}
CHAMPION_GOALS = {"lambda_home": 1.5, "lambda_away": 1.1}
BLOCKED = "SUPPORT_BLOCKED:docs/evidence/v3-m07-m08-count-market-qualification-2026-11-29.json"


def _bundle(**overrides: Any) -> FixtureBundle:
    arguments: dict[str, Any] = {
        "champion": {
            "1X2": ("goals", CHAMPION_1X2, "c" * 64),
            "GOALS": ("goals", CHAMPION_GOALS, "c" * 64),
        },
        "shadows": {
            "1X2": (
                "match_outcome",
                lambda: ({"home": 0.48, "draw": 0.28, "away": 0.24}, "NATIVE", "a" * 64),
            ),
            "GOALS": (
                "goals",
                lambda: ({"lambda_home": 1.4, "lambda_away": 1.2}, "COLD_START", "b" * 64),
            ),
        },
        "unsupported": {"CORNERS": ("corners", BLOCKED), "CARDS": ("cards", BLOCKED)},
    } | overrides
    return assemble(FIXTURE, CUT, CUT, **arguments)


def test_served_entries_repeat_the_champion_and_candidates_stay_shadow() -> None:
    bundle = _bundle()
    assert bundle.served("1X2").payload == CHAMPION_1X2 and bundle.served("1X2").stage == SERVED
    shadows = {(e.market, e.family): e.disposition for e in bundle.entries if e.stage == SHADOW}
    assert shadows == {
        ("1X2", "match_outcome"): "NATIVE",
        ("GOALS", "goals"): "COLD_START",
        ("CARDS", "cards"): UNSUPPORTED,
        ("CORNERS", "corners"): UNSUPPORTED,
    }
    assert {e.reason for e in bundle.entries if e.disposition == UNSUPPORTED} == {BLOCKED}


def test_one_failing_family_is_recorded_and_the_rest_still_build() -> None:
    def broken():  # type: ignore[no-untyped-def]
        raise ValueError("view refused")

    bundle = _bundle(shadows={"GOALS": ("goals", broken)})
    failed = [e for e in bundle.entries if e.disposition == FAILED]
    assert len(failed) == 1 and failed[0].reason == "ValueError: view refused"
    assert bundle.served("1X2").payload == CHAMPION_1X2  # unaffected


def test_a_missing_champion_market_is_unsupported_not_filled() -> None:
    bundle = _bundle(champion={"1X2": ("goals", CHAMPION_1X2, "c" * 64)})
    goals = bundle.served("GOALS")
    assert (goals.disposition, goals.payload, goals.reason) == (
        UNSUPPORTED,
        None,
        "NO_CHAMPION_PAYLOAD",
    )


def test_versions_are_deterministic_and_bundles_immutable() -> None:
    first, again = _bundle(), _bundle()
    assert first.version_sha256 == again.version_sha256
    changed = _bundle(champion={"1X2": ("goals", {**CHAMPION_1X2, "home": 0.49}, "c" * 64)})
    assert changed.version_sha256 != first.version_sha256
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.entries[0].disposition = "X"  # type: ignore[misc]
    with pytest.raises(BundleError, match="cannot also be predicted"):
        _bundle(unsupported={"1X2": ("match_outcome", BLOCKED)})
