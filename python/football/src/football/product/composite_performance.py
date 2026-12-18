"""Authoritative Composite League Performance Score (LPS) methodology.

Version: composite-lps-v1

Replaces 1X2-only primary league grading with a sample-size-adjusted composite
score combining 1X2 team-result accuracy (30%) and fixture-balanced High
Probability market performance (70%).

This module is the single authoritative Python definition and must stay in
exact parity with ``go/api/internal/app/composite_performance.go``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

COMPOSITE_METHODOLOGY_VERSION = "composite-lps-v1"
COMPOSITE_WEIGHT_1X2 = 0.30
COMPOSITE_WEIGHT_HP = 0.70
COMPOSITE_PRIOR_STRENGTH_K = 20.0
COMPOSITE_MIN_1X2_FIXTURES = 20
COMPOSITE_MIN_HP_FIXTURES = 20


@dataclass(frozen=True, slots=True)
class CompositeLeagueInput:
    """Raw fixture-balanced counts and success sums for one competition."""

    team_result_fixtures: int
    team_result_success_sum: float
    hp_fixtures: int
    hp_score_sum: float
    hp_won_selections: int = 0
    hp_lost_selections: int = 0
    hp_void_selections: int = 0
    hp_pending_selections: int = 0


@dataclass(frozen=True, slots=True)
class CompositePriors:
    """Portfolio-wide priors for each performance dimension."""

    team_result_prior: float | None
    team_result_total_fixtures: int
    hp_prior: float | None
    hp_total_fixtures: int


@dataclass(frozen=True, slots=True)
class CompositePerformanceResult:
    """Computed Composite LPS and component breakdown for one competition."""

    methodology_version: str
    status: str  # "QUALIFIED" | "PROVISIONAL" | "INSUFFICIENT"
    sample_confidence: str  # "HIGH" | "MODERATE" | "LIMITED" | "PROVISIONAL" | "INSUFFICIENT"
    composite_score: float | None
    weight_1x2: float
    weight_hp: float
    prior_strength_k: float
    min_1x2_fixtures: int
    min_hp_fixtures: int
    team_result_fixtures: int
    team_result_raw_rate: float | None
    team_result_adjusted_rate: float | None
    team_result_prior: float | None
    hp_fixtures: int
    hp_raw_rate: float | None
    hp_adjusted_rate: float | None
    hp_prior: float | None
    hp_won_selections: int
    hp_lost_selections: int
    hp_void_selections: int
    hp_pending_selections: int


def settlement_selection_score(outcome: str, outcome_detail: str = "") -> float | None:
    """Map an authoritative HP settlement outcome to its numeric score contribution.

    Returns ``None`` for non-decisive outcomes (``VOID``, ``PUSH``, ``PENDING``)
    so they are excluded from the fixture-level denominator and never counted as
    failures.
    """
    state = (outcome or "").strip().upper()
    detail = (outcome_detail or "").strip().upper()
    if state == "WON":
        return 0.75 if detail == "HALF_WON" else 1.0
    if state == "LOST":
        return 0.25 if detail == "HALF_LOST" else 0.0
    return None


def compute_fixture_hp_score(
    outcomes: list[tuple[str, str]],
) -> tuple[float | None, int, int, int, int]:
    """Compute fixture-balanced HP score and counts from deduplicated outcomes.

    Each input tuple is ``(outcome, outcome_detail)`` for one deduplicated
    ``(market_id, selection_key)`` within a canonical fixture.
    """
    won = lost = void = pending = settled = 0
    score_sum = 0.0
    for outcome, detail in outcomes:
        state = (outcome or "").strip().upper()
        score = settlement_selection_score(state, detail)
        if score is not None:
            settled += 1
            score_sum += score
            if state == "WON":
                won += 1
            elif state == "LOST":
                lost += 1
        elif state == "VOID":
            void += 1
        elif state == "PENDING":
            pending += 1
    fixture_score = (score_sum / settled) if settled > 0 else None
    return fixture_score, won, lost, void, pending


def compute_global_priors(inputs: list[CompositeLeagueInput]) -> CompositePriors:
    """Compute independent global priors for 1X2 and HP from the same window."""
    n_1x2 = 0
    s_1x2 = 0.0
    n_hp = 0
    s_hp = 0.0
    for item in inputs:
        if item.team_result_fixtures > 0 and math.isfinite(item.team_result_success_sum):
            n_1x2 += item.team_result_fixtures
            s_1x2 += item.team_result_success_sum
        if item.hp_fixtures > 0 and math.isfinite(item.hp_score_sum):
            n_hp += item.hp_fixtures
            s_hp += item.hp_score_sum
    return CompositePriors(
        team_result_prior=(s_1x2 / n_1x2) if n_1x2 > 0 else None,
        team_result_total_fixtures=n_1x2,
        hp_prior=(s_hp / n_hp) if n_hp > 0 else None,
        hp_total_fixtures=n_hp,
    )


def compute_adjusted_rate(
    success_sum: float,
    n: int,
    prior: float | None,
    k: float = COMPOSITE_PRIOR_STRENGTH_K,
) -> float | None:
    """Bayesian shrinkage: ``R = (S + kP) / (N + k)``.

    Returns ``None`` when ``N <= 0`` (missing data is never turned into 0%).
    If no portfolio prior is available, falls back to the raw observed rate ``S / N``.
    """
    if n <= 0 or not math.isfinite(success_sum):
        return None
    if prior is None or not math.isfinite(prior) or k <= 0:
        return success_sum / float(n)
    return (success_sum + k * prior) / (float(n) + k)


def compute_composite_confidence(
    n_1x2: int,
    n_hp: int,
    min_1x2: int = COMPOSITE_MIN_1X2_FIXTURES,
    min_hp: int = COMPOSITE_MIN_HP_FIXTURES,
) -> str:
    """Classify sample confidence from effective fixture counts in both dimensions."""
    if n_1x2 == 0 and n_hp == 0:
        return "INSUFFICIENT"
    if n_1x2 < min_1x2 or n_hp < min_hp:
        return "PROVISIONAL"
    min_n = min(n_1x2, n_hp)
    if min_n >= 100:
        return "HIGH"
    if min_n >= 50:
        return "MODERATE"
    return "LIMITED"


def compute_composite_performance(
    inp: CompositeLeagueInput,
    priors: CompositePriors,
    *,
    weight_1x2: float = COMPOSITE_WEIGHT_1X2,
    weight_hp: float = COMPOSITE_WEIGHT_HP,
    prior_strength_k: float = COMPOSITE_PRIOR_STRENGTH_K,
    min_1x2_fixtures: int = COMPOSITE_MIN_1X2_FIXTURES,
    min_hp_fixtures: int = COMPOSITE_MIN_HP_FIXTURES,
) -> CompositePerformanceResult:
    """Compute the composite LPS result without silent reweighting or zeroing."""
    t_raw = (
        (inp.team_result_success_sum / float(inp.team_result_fixtures))
        if inp.team_result_fixtures > 0
        else None
    )
    h_raw = (inp.hp_score_sum / float(inp.hp_fixtures)) if inp.hp_fixtures > 0 else None

    t_adj = compute_adjusted_rate(
        inp.team_result_success_sum,
        inp.team_result_fixtures,
        priors.team_result_prior,
        prior_strength_k,
    )
    h_adj = compute_adjusted_rate(
        inp.hp_score_sum,
        inp.hp_fixtures,
        priors.hp_prior,
        prior_strength_k,
    )

    confidence = compute_composite_confidence(
        inp.team_result_fixtures,
        inp.hp_fixtures,
        min_1x2_fixtures,
        min_hp_fixtures,
    )

    if inp.team_result_fixtures == 0 and inp.hp_fixtures == 0:
        status = "INSUFFICIENT"
        composite_score = None
    elif (
        inp.team_result_fixtures >= min_1x2_fixtures
        and inp.hp_fixtures >= min_hp_fixtures
        and t_adj is not None
        and h_adj is not None
    ):
        status = "QUALIFIED"
        composite_score = (weight_1x2 * t_adj) + (weight_hp * h_adj)
    else:
        status = "PROVISIONAL"
        composite_score = None

    return CompositePerformanceResult(
        methodology_version=COMPOSITE_METHODOLOGY_VERSION,
        status=status,
        sample_confidence=confidence,
        composite_score=composite_score,
        weight_1x2=weight_1x2,
        weight_hp=weight_hp,
        prior_strength_k=prior_strength_k,
        min_1x2_fixtures=min_1x2_fixtures,
        min_hp_fixtures=min_hp_fixtures,
        team_result_fixtures=inp.team_result_fixtures,
        team_result_raw_rate=t_raw,
        team_result_adjusted_rate=t_adj,
        team_result_prior=priors.team_result_prior,
        hp_fixtures=inp.hp_fixtures,
        hp_raw_rate=h_raw,
        hp_adjusted_rate=h_adj,
        hp_prior=priors.hp_prior,
        hp_won_selections=inp.hp_won_selections,
        hp_lost_selections=inp.hp_lost_selections,
        hp_void_selections=inp.hp_void_selections,
        hp_pending_selections=inp.hp_pending_selections,
    )
