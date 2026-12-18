from __future__ import annotations

from pathlib import Path

from football.forecasting.recommendation_team_goals import (
    compare_team_goals_under35_vs_under45,
    evaluate_team_goals_lines,
    run_resumable_team_goals_audit,
)


def _tg_fx(
    fid: str,
    comp: str,
    selection_key: str,
    prob: float,
    settlement: str,
    odds: float | None = None,
) -> dict[str, object]:
    cand: dict[str, object] = {
        "market_id": "TEAM_GOALS",
        "selection_key": selection_key,
        "probability": prob,
        "oddsrelay_eligible": True,
        "settlement": settlement,
        "model_id": "MVP_FORECAST",
        "model_version": "poisson-v2",
        "alignment": {"eligible": True, "final_alignment_score": 0.8},
    }
    if odds is not None:
        cand["decimal_odds"] = odds
    return {
        "fixture_id": fid,
        "competition": comp,
        "kickoff_at": "2026-12-16T15:00:00Z",
        "candidates": [cand],
    }


def test_evaluate_team_goals_lines_and_under35_vs_under45() -> None:
    fixtures = [
        _tg_fx("f1", "Premier League", "HOME_UNDER_4_5", 0.98, "FULL_WIN"),
        _tg_fx("f2", "Premier League", "HOME_UNDER_3_5", 0.91, "FULL_WIN"),
        _tg_fx("f3", "La Liga", "AWAY_UNDER_4_5", 0.99, "FULL_WIN", odds=1.06),
        _tg_fx("f4", "La Liga", "AWAY_UNDER_3_5", 0.92, "FULL_LOSS", odds=1.18),
    ]
    metrics = evaluate_team_goals_lines(fixtures)
    assert metrics["HOME_UNDER_4_5"].full_wins == 1
    assert metrics["HOME_UNDER_4_5"].realized_roi_pct is None
    assert metrics["AWAY_UNDER_4_5"].realized_roi_pct is not None
    assert metrics["AWAY_UNDER_4_5"].realized_roi_pct > 0

    cmp = compare_team_goals_under35_vs_under45(fixtures)
    assert cmp["AWAY"].under_4_5.win_rate_pct == 100.0
    assert cmp["AWAY"].under_3_5.win_rate_pct == 0.0


def test_resumable_team_goals_audit_checkpoint(tmp_path: Path) -> None:
    ckpt = tmp_path / "tg_ckpt.json"
    fx1 = [_tg_fx("f1", "Premier League", "HOME_UNDER_4_5", 0.98, "FULL_WIN")]
    fx2 = fx1 + [_tg_fx("f2", "Premier League", "HOME_UNDER_4_5", 0.97, "FULL_WIN")]

    r1 = run_resumable_team_goals_audit(fx1, ckpt)
    assert r1["processed"] == 1
    r2 = run_resumable_team_goals_audit(fx2, ckpt)
    assert r2["processed"] == 2
    assert r2["line_counts"]["HOME_UNDER_4_5"]["FULL_WIN"] == 2


def test_evaluate_team_goals_neutral_odds_eligible_key() -> None:
    fixtures = [
        {
            "fixture_id": "f-neutral-1",
            "competition": "Premier League",
            "kickoff_at": "2026-12-18T15:00:00Z",
            "candidates": [
                {
                    "market_id": "TEAM_GOALS",
                    "selection_key": "HOME_UNDER_4_5",
                    "probability": 0.96,
                    "odds_eligible": True,
                    "decimal_odds": 1.09,
                    "settlement": "FULL_WIN",
                    "model_id": "MVP_FORECAST",
                    "model_version": "poisson-v2",
                    "alignment": {"eligible": True, "final_alignment_score": 0.82},
                },
                {
                    "market_id": "TOTAL_GOALS_4_5",
                    "selection_key": "UNDER",
                    "probability": 0.90,
                    "odds_eligible": True,
                    "decimal_odds": 1.15,
                    "settlement": "FULL_WIN",
                    "model_id": "MVP_FORECAST",
                    "model_version": "poisson-v2",
                    "alignment": {"eligible": True, "final_alignment_score": 0.80},
                },
            ],
        }
    ]
    metrics = evaluate_team_goals_lines(fixtures)
    assert metrics["HOME_UNDER_4_5"].qualifying_count == 1
    assert metrics["HOME_UNDER_4_5"].full_wins == 1
    assert metrics["HOME_UNDER_4_5"].same_fixture_other_picks == 1
    assert metrics["HOME_UNDER_4_5"].same_fixture_co_win_pct == 100.0
    assert metrics["HOME_UNDER_4_5"].realized_roi_pct is not None
