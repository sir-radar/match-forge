"""Tests for Composite League Performance Score (LPS) methodology."""

from __future__ import annotations

import math

import pytest

from football.product.composite_performance import (
    COMPOSITE_METHODOLOGY_VERSION,
    COMPOSITE_MIN_1X2_FIXTURES,
    COMPOSITE_MIN_HP_FIXTURES,
    COMPOSITE_PRIOR_STRENGTH_K,
    COMPOSITE_WEIGHT_1X2,
    COMPOSITE_WEIGHT_HP,
    CompositeLeagueInput,
    CompositePriors,
    compute_adjusted_rate,
    compute_composite_performance,
    compute_fixture_hp_score,
    compute_global_priors,
    settlement_selection_score,
)


def test_central_constants_match_contract() -> None:
    assert COMPOSITE_METHODOLOGY_VERSION == "composite-lps-v1"
    assert COMPOSITE_WEIGHT_1X2 == 0.30
    assert COMPOSITE_WEIGHT_HP == 0.70
    assert math.isclose(COMPOSITE_WEIGHT_1X2 + COMPOSITE_WEIGHT_HP, 1.0)
    assert COMPOSITE_PRIOR_STRENGTH_K == 20.0
    assert COMPOSITE_MIN_1X2_FIXTURES == 20
    assert COMPOSITE_MIN_HP_FIXTURES == 20


def test_settlement_selection_score_semantics() -> None:
    assert settlement_selection_score("WON", "WIN") == 1.0
    assert settlement_selection_score("WON", "") == 1.0
    assert settlement_selection_score("WON", "HALF_WON") == 0.75
    assert settlement_selection_score("LOST", "HALF_LOST") == 0.25
    assert settlement_selection_score("LOST", "LOSS") == 0.0
    assert settlement_selection_score("LOST", "") == 0.0
    assert settlement_selection_score("VOID", "PUSH") is None
    assert settlement_selection_score("VOID", "MATCH_VOID") is None
    assert settlement_selection_score("PENDING", "PENDING_RESULT") is None


def test_fixture_balanced_hp_score_excludes_void_and_pending() -> None:
    score, won, lost, void, pending = compute_fixture_hp_score(
        [
            ("WON", "WIN"),
            ("WON", "WIN"),
            ("WON", "WIN"),
            ("LOST", "LOSS"),
            ("VOID", "MATCH_VOID"),
            ("PENDING", "PENDING_RESULT"),
        ]
    )
    assert score is not None
    assert math.isclose(score, 0.75)
    assert (won, lost, void, pending) == (3, 1, 1, 1)


def test_fixture_balanced_hp_score_handles_partial_outcomes() -> None:
    score, won, lost, void, pending = compute_fixture_hp_score(
        [
            ("WON", "HALF_WON"),
            ("LOST", "HALF_LOST"),
        ]
    )
    assert score is not None
    assert math.isclose(score, 0.50)
    assert (won, lost, void, pending) == (1, 1, 0, 0)


def test_fixture_balanced_hp_score_returns_none_when_only_void_or_pending() -> None:
    score, won, lost, void, pending = compute_fixture_hp_score(
        [
            ("VOID", "PUSH"),
            ("PENDING", "PENDING_RESULT"),
        ]
    )
    assert score is None
    assert (won, lost, void, pending) == (0, 0, 1, 1)


def test_separate_priors_and_shrinkage_formula() -> None:
    inputs = [
        CompositeLeagueInput(
            team_result_fixtures=100,
            team_result_success_sum=45.0,
            hp_fixtures=100,
            hp_score_sum=90.0,
        ),
        CompositeLeagueInput(
            team_result_fixtures=100,
            team_result_success_sum=55.0,
            hp_fixtures=100,
            hp_score_sum=80.0,
        ),
    ]
    priors = compute_global_priors(inputs)
    assert priors.team_result_total_fixtures == 200
    assert priors.team_result_prior is not None
    assert math.isclose(priors.team_result_prior, 0.50)
    assert priors.hp_total_fixtures == 200
    assert priors.hp_prior is not None
    assert math.isclose(priors.hp_prior, 0.85)

    t_adj = compute_adjusted_rate(45.0, 100, priors.team_result_prior, 20.0)
    h_adj = compute_adjusted_rate(90.0, 100, priors.hp_prior, 20.0)
    assert t_adj == pytest.approx((45.0 + 20.0 * 0.50) / 120.0)
    assert h_adj == pytest.approx((90.0 + 20.0 * 0.85) / 120.0)

    res = compute_composite_performance(inputs[0], priors)
    assert res.status == "QUALIFIED"
    assert res.sample_confidence == "HIGH"
    assert res.composite_score == pytest.approx(0.30 * t_adj + 0.70 * h_adj)


def test_small_sample_two_wins_cannot_be_qualified_or_100_percent() -> None:
    priors = CompositePriors(
        team_result_prior=0.4766,
        team_result_total_fixtures=9492,
        hp_prior=0.8746,
        hp_total_fixtures=9473,
    )
    small = CompositeLeagueInput(
        team_result_fixtures=2,
        team_result_success_sum=2.0,
        hp_fixtures=2,
        hp_score_sum=2.0,
        hp_won_selections=2,
    )
    res = compute_composite_performance(small, priors)
    assert res.status == "PROVISIONAL"
    assert res.sample_confidence == "PROVISIONAL"
    assert res.composite_score is None
    assert res.team_result_raw_rate == pytest.approx(1.0)
    assert res.hp_raw_rate == pytest.approx(1.0)
    assert res.team_result_adjusted_rate is not None
    assert res.team_result_adjusted_rate < 0.55
    assert res.hp_adjusted_rate is not None
    assert res.hp_adjusted_rate < 0.90


def test_missing_component_never_zeroed_or_silently_reweighted() -> None:
    priors = CompositePriors(
        team_result_prior=0.48,
        team_result_total_fixtures=1000,
        hp_prior=0.87,
        hp_total_fixtures=1000,
    )
    only_1x2 = CompositeLeagueInput(
        team_result_fixtures=60,
        team_result_success_sum=36.0,
        hp_fixtures=0,
        hp_score_sum=0.0,
    )
    res = compute_composite_performance(only_1x2, priors)
    assert res.status == "PROVISIONAL"
    assert res.composite_score is None
    assert res.team_result_adjusted_rate is not None
    assert res.hp_raw_rate is None
    assert res.hp_adjusted_rate is None

    empty = CompositeLeagueInput(
        team_result_fixtures=0,
        team_result_success_sum=0.0,
        hp_fixtures=0,
        hp_score_sum=0.0,
    )
    res_empty = compute_composite_performance(empty, priors)
    assert res_empty.status == "INSUFFICIENT"
    assert res_empty.sample_confidence == "INSUFFICIENT"
    assert res_empty.composite_score is None
    assert res_empty.team_result_adjusted_rate is None
    assert res_empty.hp_adjusted_rate is None
