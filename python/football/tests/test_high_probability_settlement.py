"""Focused tests for high-probability market prediction settlement."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import psycopg
from football.markets.settlement import MatchSettlementData, settle_market
from football.product import high_probability_settlement as hps


def test_settle_market_supports_all_high_probability_markets_and_aliases() -> None:
    data = MatchSettlementData(
        fixture_status="FINISHED",
        score_basis="REGULATION_90",
        home_goals=2,
        away_goals=1,
    )
    assert settle_market("TOTAL_GOALS_1_5", "OVER", data).state == "WON"
    assert settle_market("TOTAL_GOALS_3_5", "OVER", data).state == "LOST"
    assert settle_market("RESULT_1X2", "HOME", data).state == "WON"
    assert settle_market("DOUBLE_CHANCE", "AWAY_OR_DRAW", data).state == "LOST"
    assert settle_market("BTTS", "YES", data).state == "WON"
    assert settle_market("BTTS", "NO", data).state == "LOST"
    assert settle_market("SCORING_TEAMS", "BOTH", data).state == "WON"
    assert settle_market("SCORING_TEAMS", "ONLY_HOME", data).state == "LOST"
    assert settle_market("CLEAN_SHEET", "HOME", data).state == "LOST"
    assert settle_market("WIN_TO_NIL", "HOME_NO", data).state == "WON"
    assert settle_market("WIN_TO_NIL", "HOME_YES", data).state == "LOST"
    assert settle_market("TEAM_EXACT_GOALS", "HOME_2", data).state == "WON"
    assert settle_market("TEAM_EXACT_GOALS", "AWAY_3_PLUS", data).state == "LOST"
    assert settle_market("TEAM_GOAL_RANGE", "HOME_1_2", data).state == "WON"
    assert settle_market("EXACT_TOTAL_GOALS", "3", data).state == "WON"
    assert settle_market("EXACT_TOTAL_GOALS", "7_PLUS", data).state == "LOST"
    assert settle_market("GOAL_RANGE", "2_3", data).state == "WON"
    assert settle_market("CORRECT_SCORE", "2_1", data).state == "WON"
    assert settle_market("CORRECT_SCORE", "OTHER_HOME", data).state == "LOST"
    assert settle_market("WINNING_MARGIN", "HOME_1", data).state == "WON"
    assert settle_market("WINNING_MARGIN", "HOME_4_PLUS", data).state == "LOST"
    assert settle_market("RESULT_OR_GOALS", "AWAY_OVER", data).state == "WON"
    assert settle_market("RESULT_OR_BTTS", "AWAY_YES", data).state == "WON"


def test_evaluate_prediction_respects_score_basis_conflicts_and_voids() -> None:
    pred = hps.QualifyingPrediction(
        forecast_id=uuid4(),
        model_id="MVP_FORECAST",
        model_version="v1",
        market_id="TOTAL_GOALS_1_5",
        selection_key="OVER",
        probability=0.85,
    )
    base_ctx: dict[str, Any] = {
        "identity_conflict": False,
        "identity_status": "VERIFIED",
        "result_conflict": False,
        "fixture_status": "FINISHED",
        "score_basis": "REGULATION_90",
        "home_score": 2,
        "away_score": 1,
    }
    assert hps._evaluate_prediction(base_ctx, pred).state == "WON"

    # Extra time & penalty shootout must not settle 90m markets without REGULATION_90 score.
    et_ctx = {**base_ctx, "score_basis": "EXTRA_TIME"}
    et_out = hps._evaluate_prediction(et_ctx, pred)
    assert (et_out.state, et_out.blocker) == ("PENDING", "QUALIFIED_SCORE_UNAVAILABLE")

    pen_ctx = {**base_ctx, "home_score": 1, "away_score": 1, "score_basis": "PENALTY_SHOOTOUT"}
    pen_out = hps._evaluate_prediction(pen_ctx, pred)
    assert (pen_out.state, pen_out.blocker) == ("PENDING", "QUALIFIED_SCORE_UNAVAILABLE")

    # Result conflict and unverified identity must remain PENDING.
    conflict_out = hps._evaluate_prediction({**base_ctx, "result_conflict": True}, pred)
    assert (conflict_out.state, conflict_out.blocker) == ("PENDING", "RESULT_CONFLICT")

    unverified_out = hps._evaluate_prediction({**base_ctx, "identity_status": "PROVISIONAL"}, pred)
    assert (unverified_out.state, unverified_out.blocker) == ("PENDING", "FIXTURE_IDENTITY")

    # Cancelled / abandoned / awarded fixtures void predictions.
    for status in ("CANCELLED", "ABANDONED", "AWARDED"):
        void_out = hps._evaluate_prediction({**base_ctx, "fixture_status": status}, pred)
        assert void_out.state == "VOID"


def test_extract_candidates_handles_interpretation_and_scalar_fallback() -> None:
    enabled = {"RESULT_1X2", "DOUBLE_CHANCE", "TOTAL_GOALS_1_5", "BTTS", "TEAM_TO_SCORE"}
    interp = {
        "markets": [
            {
                "market_id": "TOTAL_GOALS",
                "parameters": {"line": 1.5},
                "selections": [{"key": "OVER", "probability": 0.88, "exact": True}],
            },
            {
                "market_id": "TEAM_TO_SCORE",
                "parameters": {"team": "HOME"},
                "selections": [{"key": "YES", "probability": 0.91, "exact": True}],
            },
        ]
    }
    assert hps._extract_candidates(interp, None, enabled) == [
        ("TOTAL_GOALS_1_5", "OVER", 0.88),
        ("TEAM_TO_SCORE", "HOME_YES", 0.91),
    ]

    scalar = {"home": 0.84, "draw": 0.10, "away": 0.06, "btts_yes": 0.15, "total_over_1_5": 0.82}
    extracted = dict(((m, s), p) for m, s, p in hps._extract_candidates(None, scalar, enabled))
    assert extracted[("RESULT_1X2", "HOME")] == 0.84
    assert extracted[("DOUBLE_CHANCE", "HOME_OR_DRAW")] == 0.94
    assert extracted[("TOTAL_GOALS_1_5", "OVER")] == 0.82
    assert round(extracted[("BTTS", "NO")], 6) == 0.85


class _FakeCursor:
    def __init__(self, work_rows: list[dict[str, Any]]) -> None:
        self._work_rows = work_rows

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, query: str, params: Any = None) -> _FakeCursor:
        return self

    def fetchall(self) -> list[dict[str, Any]]:
        return self._work_rows


class _FakeConnection:
    def __init__(self, work_rows: list[dict[str, Any]]) -> None:
        self._work_rows = work_rows
        self.updates: list[tuple[str, Any]] = []

    def cursor(self, row_factory: Any = None) -> _FakeCursor:
        return _FakeCursor(self._work_rows)

    @contextmanager
    def transaction(self) -> Any:
        yield

    def execute(self, query: str, params: Any = None) -> None:
        self.updates.append((query, params))


def test_settle_pending_retries_transient_failures_and_reports_pending(monkeypatch: Any) -> None:
    f_ok = uuid4()
    f_err = uuid4()
    f_pending = uuid4()
    conn = _FakeConnection(
        [
            {"fixture_id": f_ok, "generation": 1, "attempt_count": 0},
            {"fixture_id": f_err, "generation": 2, "attempt_count": 1},
            {"fixture_id": f_pending, "generation": 1, "attempt_count": 0},
        ]
    )
    monkeypatch.setattr(hps, "_load_policy_and_catalogue", lambda _c: (80.0, 1, {}, {"RESULT_1X2"}))

    def fake_settle(
        _c: Any, fixture_id: UUID, *, policy_cache: Any = None
    ) -> hps.FixtureSettlementResult:
        if fixture_id == f_err:
            raise psycopg.OperationalError("connection reset")
        if fixture_id == f_pending:
            return hps.FixtureSettlementResult(
                fixture_id=f_pending,
                label="Levski Sofia vs Ludogorets",
                status="FINISHED",
                score_basis="EXTRA_TIME",
                won_count=0,
                lost_count=0,
                void_count=0,
                pending_count=12,
                changed=True,
                blockers=("QUALIFIED_SCORE_UNAVAILABLE",),
            )
        return hps.FixtureSettlementResult(
            fixture_id=f_ok,
            label="Arsenal vs Chelsea",
            status="FINISHED",
            score_basis="REGULATION_90",
            won_count=5,
            lost_count=1,
            void_count=0,
            pending_count=0,
            changed=True,
        )

    monkeypatch.setattr(hps, "settle_fixture_high_probability_predictions", fake_settle)
    summary = hps.settle_pending_high_probability_predictions(conn, pending_only=True)  # type: ignore[arg-type]

    assert summary["fixtures_scanned"] == 3
    assert summary["fixtures_settled"] == 1
    assert summary["fixtures_pending"] == 1
    assert summary["fixtures_failed"] == 1
    assert summary["predictions_won"] == 5
    assert summary["predictions_lost"] == 1
    assert summary["predictions_settled"] == 6
    assert summary["predictions_pending"] == 12
    assert len(summary["failed_fixtures"]) == 2
    assert summary["failed_fixtures"][1]["label"] == "Levski Sofia vs Ludogorets"
    assert summary["failed_fixtures"][1]["reason"] == "QUALIFIED_SCORE_UNAVAILABLE"

    # Transient failure scheduled exponential backoff (attempt_count=1 -> 30s)
    backoff_calls = [p for q, p in conn.updates if "attempt_count = attempt_count + 1" in q]
    assert len(backoff_calls) == 1
    assert backoff_calls[0][0] == 30
