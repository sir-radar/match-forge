from __future__ import annotations

from datetime import UTC, datetime, timedelta

from football.forecasting.recommendation_evaluation import (
    OddsQuote,
    SettlementProbabilities,
    evaluate_market_value,
    evaluate_strategies_chronological,
    fixture_clustered_win_rate_ci,
    reconcile_historical_report,
    summarize_fixture_provenance,
)


def test_summarize_fixture_provenance_same_model_and_unknown() -> None:
    cands = [
        {"market_id": "TOTAL_GOALS_4_5", "model_id": "MVP_FORECAST", "model_version": "poisson-v2"},
        {"market_id": "TEAM_GOALS", "model_id": "MVP_FORECAST", "model_version": "poisson-v2"},
        {"market_id": "BTTS", "model_id": "MVP_FORECAST", "model_version": "poisson-v2"},
        {"market_id": "DOUBLE_CHANCE", "model_id": "", "model_version": ""},
    ]
    prov = summarize_fixture_provenance(cands)
    assert prov.market_diversity_count == 4
    assert prov.independent_source_count == 1
    assert prov.unknown_provenance_count == 1
    assert prov.single_source_dominated is True


def test_fixture_clustered_ci_accounts_for_within_fixture_correlation() -> None:
    # 10 fixtures each with 2 correlated picks: 8 fixtures win both, 2 lose both
    outcomes = [(2, 2)] * 8 + [(0, 2)] * 2
    res = fixture_clustered_win_rate_ci(outcomes)
    assert res.recommendations == 20
    assert res.unique_fixtures == 10
    assert res.win_rate_pct == 80.0
    assert res.ci_low_pct < 60.0


def test_evaluate_market_value_devig_stale_and_unavailable() -> None:
    kickoff = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)
    decision = kickoff - timedelta(hours=1)
    fresh = decision - timedelta(minutes=15)
    stale = decision - timedelta(hours=8)

    # Unavailable odds: never fabricates ROI
    missing = evaluate_market_value(
        fixture_id="fx-1",
        market_id="TOTAL_GOALS_4_5",
        selection_key="UNDER",
        settlement_period="REGULATION_90",
        estimated_probability=0.95,
        quote=None,
        decision_at=decision,
        kickoff_at=kickoff,
    )
    assert missing.available is False
    assert missing.reason == "ODDS_UNAVAILABLE"
    assert missing.realized_return is None

    # Stale odds rejected
    stale_quote = OddsQuote(
        "fx-1", "TOTAL_GOALS_4_5", "UNDER", "REGULATION_90", 1.15, "sportybet_ng", stale
    )
    stale_res = evaluate_market_value(
        fixture_id="fx-1",
        market_id="TOTAL_GOALS_4_5",
        selection_key="UNDER",
        settlement_period="REGULATION_90",
        estimated_probability=0.95,
        quote=stale_quote,
        decision_at=decision,
        kickoff_at=kickoff,
    )
    assert stale_res.available is False
    assert stale_res.reason == "STALE_ODDS"

    # Complete market de-vigging + partial settlement EV
    valid_quote = OddsQuote(
        "fx-1",
        "ASIAN_GOAL_HANDICAP",
        "HOME_-0.25",
        "REGULATION_90",
        2.00,
        "sportybet_ng",
        fresh,
        complete_market_odds=(2.00, 1.90),
    )
    res = evaluate_market_value(
        fixture_id="fx-1",
        market_id="ASIAN_GOAL_HANDICAP",
        selection_key="HOME_-0.25",
        settlement_period="REGULATION_90",
        estimated_probability=0.55,
        quote=valid_quote,
        decision_at=decision,
        kickoff_at=kickoff,
        settlement_probs=SettlementProbabilities(full_win=0.50, full_loss=0.35, half_loss=0.15),
        realized_settlement="HALF_LOSS",
    )
    assert res.available is True
    assert res.is_devigged is True
    expected_imp = 0.5 / (0.5 + 1.0 / 1.9)
    expected_ev = 0.50 * 1.0 - 0.15 * 0.5 - 0.35
    assert res.implied_probability is not None
    assert abs(res.implied_probability - expected_imp) < 1e-6
    assert res.expected_value is not None and abs(res.expected_value - expected_ev) < 1e-6
    assert res.realized_return == -0.5


def test_chronological_strategies_no_small_sample_bonus_and_reconciliation() -> None:
    def make_fx(
        fid: str, day: str, mid: str, sel: str, prob: float, settlement: str
    ) -> dict[str, object]:
        return {
            "fixture_id": fid,
            "match_day": day,
            "kickoff_at": f"{day}T15:00:00Z",
            "candidates": [
                {
                    "market_id": mid,
                    "selection_key": sel,
                    "probability": prob,
                    "oddsrelay_eligible": True,
                    "corr_group": "G1",
                    "settlement": settlement,
                    "alignment": {"eligible": True, "final_alignment_score": 0.8},
                }
            ],
        }

    fixtures = [
        make_fx("f1", "2026-11-10", "BTTS", "YES", 0.82, "FULL_WIN"),
        make_fx("f2", "2026-11-25", "BTTS", "YES", 0.82, "FULL_LOSS"),
    ]
    res = evaluate_strategies_chronological(fixtures, min_feature_samples=20)
    # In VAL, BTTS has only 1 DEV observation (<20), so D_BEST_FEATURES_ONLY returns 0 recs
    assert res["VAL"]["D_BEST_FEATURES_ONLY"].recommendations == 0
    assert res["VAL"]["B_ONE_PICK_PER_FEATURE"].recommendations == 1

    rec = reconcile_historical_report(fixtures, start_day="2026-11-10", end_day="2026-11-11")
    assert rec.calendar_days == 2
    assert rec.active_matchdays == 1
    assert rec.zero_recommendation_dates == ("2026-11-11",)
