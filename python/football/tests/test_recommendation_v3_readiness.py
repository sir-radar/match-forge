from __future__ import annotations

from football.forecasting.recommendation_v3_readiness import (
    assess_v3_recommendation_readiness,
)


def test_v3_readiness_enforces_g4_and_single_model_limits() -> None:
    summary = assess_v3_recommendation_readiness(
        registered_model_families=["MVP_FORECAST"],
        prospective_odds_samples=0,
        g4_gate_passed=False,
    )
    assert summary.genuine_multi_model_consensus_available is False
    assert summary.ev_ranking_authorized is False
    assert summary.g4_gate_passed is False

    by_issue = {a.issue_ref: a for a in summary.assessments}
    assert by_issue["#651"].status == "BLOCKED"
    assert by_issue["#651"].blocked_by_gate == "G4"
    assert by_issue["#402"].status == "SHADOW_ONLY"
    assert by_issue["#575"].status == "SHADOW_ONLY"
