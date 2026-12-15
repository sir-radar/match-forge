"""One meaning per supported market across settlement and score products.

External predictions settle with hand-written rules in ``domain.py``; forecast
products derive the same markets from score partitions in ``products.py``. Both
must agree on every regulation score, including the strict inequalities that
make half-goal lines settle without pushes.
"""

from itertools import product

import pytest
from football.forecasting.products import quarter_units, settlement
from football.product.domain import (
    Agreement,
    agreement_for_selection,
    external_selection_correct,
    external_settlement_state,
)

SCORES = tuple(product(range(13), repeat=2))


def _product_outcome(market: str, selection: str, home: int, away: int) -> str:
    """The score-product settlement of the same selection on one score."""
    total = home + away
    rules = {
        ("RESULT_1X2", "HOME_WIN"): (home - away, quarter_units(-0.5)),
        ("RESULT_1X2", "AWAY_WIN"): (away - home, quarter_units(-0.5)),
        ("DOUBLE_CHANCE", "HOME_OR_DRAW"): (home - away, quarter_units(0.5)),
        ("DOUBLE_CHANCE", "DRAW_OR_AWAY"): (away - home, quarter_units(0.5)),
        ("TOTAL_GOALS", "TOTAL_OVER_1_5"): (total, -quarter_units(1.5)),
        ("TOTAL_GOALS", "TOTAL_OVER_2_5"): (total, -quarter_units(2.5)),
        ("TOTAL_GOALS", "TOTAL_UNDER_2_5"): (-total, quarter_units(2.5)),
        ("TOTAL_GOALS", "TOTAL_UNDER_3_5"): (-total, quarter_units(3.5)),
    }
    if (market, selection) == ("RESULT_1X2", "DRAW"):
        return "FULL_WIN" if home == away else "FULL_LOSS"
    if (market, selection) == ("BTTS", "BTTS_YES"):
        return "FULL_WIN" if home > 0 and away > 0 else "FULL_LOSS"
    difference, quarter = rules[(market, selection)]
    return settlement(difference, quarter)


SELECTIONS = (
    ("RESULT_1X2", "HOME_WIN"),
    ("RESULT_1X2", "DRAW"),
    ("RESULT_1X2", "AWAY_WIN"),
    ("DOUBLE_CHANCE", "HOME_OR_DRAW"),
    ("DOUBLE_CHANCE", "DRAW_OR_AWAY"),
    ("BTTS", "BTTS_YES"),
    ("TOTAL_GOALS", "TOTAL_OVER_1_5"),
    ("TOTAL_GOALS", "TOTAL_OVER_2_5"),
    ("TOTAL_GOALS", "TOTAL_UNDER_2_5"),
    ("TOTAL_GOALS", "TOTAL_UNDER_3_5"),
)


@pytest.mark.parametrize(("market", "selection"), SELECTIONS)
def test_external_settlement_matches_score_product_semantics(market: str, selection: str) -> None:
    for home, away in SCORES:
        outcome = _product_outcome(market, selection, home, away)
        assert outcome in {"FULL_WIN", "FULL_LOSS"}, "half-goal lines never push or split"
        state = external_settlement_state(
            market, selection, "FINISHED", home, away, "REGULATION_90"
        )
        assert state == ("WON" if outcome == "FULL_WIN" else "LOST"), (
            market,
            selection,
            home,
            away,
        )


def test_result_markets_partition_and_complement_on_every_score() -> None:
    for home, away in SCORES:
        results = [
            external_selection_correct("RESULT_1X2", pick, home, away)
            for pick in ("HOME_WIN", "DRAW", "AWAY_WIN")
        ]
        assert results.count(True) == 1
        home_or_draw = external_selection_correct("DOUBLE_CHANCE", "HOME_OR_DRAW", home, away)
        assert home_or_draw == (not results[2])
        over = external_selection_correct("TOTAL_GOALS", "TOTAL_OVER_2_5", home, away)
        assert over == (
            not external_selection_correct("TOTAL_GOALS", "TOTAL_UNDER_2_5", home, away)
        )


@pytest.mark.parametrize("basis", ["EXTRA_TIME", "PENALTIES", "UNKNOWN", "AGGREGATE"])
def test_only_regulation_scores_settle(basis: str) -> None:
    assert external_settlement_state("RESULT_1X2", "HOME_WIN", "FINISHED", 2, 1, basis) == "PENDING"


def test_unsupported_selection_never_settles() -> None:
    assert external_selection_correct("TOTAL_GOALS", "TOTAL_EXOTIC_XYZ", 4, 0) is None
    assert (
        external_settlement_state(
            "TOTAL_GOALS", "TOTAL_EXOTIC_XYZ", "FINISHED", 4, 0, "REGULATION_90"
        )
        == "PENDING"
    )


def test_double_chance_uses_both_probabilities_and_never_reads_missing_as_zero() -> None:
    complete = {"home": 0.55, "draw": 0.25, "away": 0.20}
    assert agreement_for_selection("DOUBLE_CHANCE", "HOME_OR_DRAW", complete) is Agreement.AGREES
    assert (
        agreement_for_selection("DOUBLE_CHANCE", "DRAW_OR_AWAY", complete) is Agreement.WEAK_SUPPORT
    )
    for missing in ("home", "draw"):
        partial = {key: value for key, value in complete.items() if key != missing}
        result = agreement_for_selection("DOUBLE_CHANCE", "HOME_OR_DRAW", partial)
        assert result is Agreement.UNABLE_TO_EVALUATE
