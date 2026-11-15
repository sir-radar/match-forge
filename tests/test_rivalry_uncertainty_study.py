import math

from scripts.rivalry_uncertainty_study import Row, _scores, stratified_excess, verdict


def _row(rivalry: bool, log_loss: float, competition: str = "c") -> Row:
    return Row("2026-10-01", competition, rivalry, log_loss, log_loss, 0.5, True)


def test_scores_use_the_observed_outcome() -> None:
    log_loss, brier = _scores({"home": 0.5, "draw": 0.3, "away": 0.2}, "draw")
    assert math.isclose(log_loss, -math.log(0.3))
    assert math.isclose(brier, 0.25 + 0.49 + 0.04)


def test_excess_is_measured_within_the_same_competition() -> None:
    rows = [_row(False, 1.0) for _ in range(10)] + [_row(True, 1.2)]
    rows += [_row(False, 3.0, "other") for _ in range(10)]
    estimate = stratified_excess(rows, "log_loss")
    assert estimate is not None and math.isclose(estimate, 0.2)
    assert (
        stratified_excess([_row(True, 1.0)] + [_row(False, 1.0) for _ in range(9)], "log_loss")
        is None
    )


def test_verdict_needs_sample_size_and_both_halves() -> None:
    def half(n: int, low: float) -> dict[str, object]:
        return {
            "rivalry_n": n,
            "excess_log_loss": {"interval": [low, 1]},
            "excess_brier": {"interval": [low, 1]},
        }

    assert (
        verdict({"rivalry": {"n": 19}, "halves": {"a": half(15, 0.1), "b": half(4, 0.1)}})
        == "INSUFFICIENT_EVIDENCE"
    )
    assert (
        verdict({"rivalry": {"n": 400}, "halves": {"a": half(200, 0.1), "b": half(200, -0.1)}})
        == "NOT_SUPPORTED"
    )
    assert (
        verdict({"rivalry": {"n": 400}, "halves": {"a": half(200, 0.1), "b": half(200, 0.01)}})
        == "SUPPORTED"
    )
