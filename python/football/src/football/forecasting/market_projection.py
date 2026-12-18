"""Project football market selections from one published full-time score distribution.

This module adds no prediction. Each selection is a settlement rule over final
regulation scores, applied to the score cells that the forecast already
published:

* an exact cell contributes its whole mass to the one settlement it implies;
* a censored cell such as ``5+`` contributes to the *lower* bound of a
  settlement only when every score inside the cell settles the same way, and
  to the *upper* bound of every settlement any score inside it could reach;
* unresolved tail mass (exact grids with a truncated support) can belong to any
  settlement, so it is added to every upper bound.

A selection therefore has an exact probability when its bounds coincide and an
honest interval otherwise. Nothing multiplies marginal probabilities, and
nothing reconstructs mass the forecast did not publish.

Censored cells are evaluated by enumerating ``CENSORED_SPAN`` consecutive goal
counts from the bucket's lower edge. Every supported rule depends on goal
counts only through comparisons against parameters bounded by
``MAX_GOAL_PARAMETER`` and through parity; any run of more than
``2 * MAX_GOAL_PARAMETER + 2`` consecutive values on each side reaches every
settlement such a rule can produce, so the enumeration is exhaustive.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from football.forecasting.metrics import match_outcome
from football.forecasting.model_contracts import PROBABILITY_TOLERANCE
from football.forecasting.products import SETTLEMENTS, quarter_units, settlement

PROJECTION_VERSION = "score-market-projection-v1"
MAX_GOAL_PARAMETER = 10
CENSORED_SPAN = 2 * MAX_GOAL_PARAMETER + 4
CONSISTENCY_TOLERANCE = 1e-9

Rule = Callable[[int, int], str]


@dataclass(frozen=True, slots=True)
class ScoreCell:
    """One published score cell; ``*_open`` marks an ``n+`` bucket."""

    home: int
    away: int
    probability: float
    home_open: bool = False
    away_open: bool = False


@dataclass(frozen=True, slots=True)
class ScoreGrid:
    cells: tuple[ScoreCell, ...]
    unresolved_tail: float = 0.0

    def __post_init__(self) -> None:
        if not self.cells:
            raise ValueError("score grid requires cells")
        keys = {(cell.home, cell.away) for cell in self.cells}
        if len(keys) != len(self.cells):
            raise ValueError("score grid cells must be unique")
        values = [cell.probability for cell in self.cells] + [self.unresolved_tail]
        if any(
            isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 1
            for value in values
        ):
            raise ValueError("score grid probabilities must be finite values in [0,1]")
        if abs(math.fsum(values) - 1) > PROBABILITY_TOLERANCE * len(values):
            raise ValueError("score grid probabilities must sum to one")
        for cell in self.cells:
            if cell.home < 0 or cell.away < 0:
                raise ValueError("score grid goals must be non-negative")

    @property
    def censored_mass(self) -> float:
        return math.fsum(
            cell.probability for cell in self.cells if cell.home_open or cell.away_open
        )

    @classmethod
    def from_buckets(
        cls, rows: Iterable[tuple[int, str, int, str, float]], unresolved_tail: float = 0.0
    ) -> ScoreGrid:
        """Build from ``(home, home_kind, away, away_kind, probability)`` rows."""
        cells = []
        for home, home_kind, away, away_kind, probability in rows:
            if {home_kind, away_kind} - {"EXACT", "AT_LEAST"}:
                raise ValueError("score bucket kind must be EXACT or AT_LEAST")
            cells.append(
                ScoreCell(home, away, probability, home_kind == "AT_LEAST", away_kind == "AT_LEAST")
            )
        return cls(tuple(cells), unresolved_tail)


def _values(start: int, open_bucket: bool) -> range:
    return range(start, start + CENSORED_SPAN) if open_bucket else range(start, start + 1)


def _reachable(cell: ScoreCell, rule: Rule) -> frozenset[str]:
    return frozenset(
        rule(home, away)
        for home in _values(cell.home, cell.home_open)
        for away in _values(cell.away, cell.away_open)
    )


def evaluate(grid: ScoreGrid, rule: Rule, outcomes: Sequence[str]) -> dict[str, dict[str, float]]:
    """Return ``{outcome: {"lower": p, "upper": p}}`` for one settlement rule."""
    lower: dict[str, list[float]] = {outcome: [] for outcome in outcomes}
    upper: dict[str, list[float]] = {outcome: [] for outcome in outcomes}
    for cell in grid.cells:
        reachable = _reachable(cell, rule)
        if not reachable <= set(outcomes):
            raise ValueError("settlement rule produced an undeclared outcome")
        for outcome in reachable:
            upper[outcome].append(cell.probability)
        if len(reachable) == 1:
            lower[next(iter(reachable))].append(cell.probability)
    result = {}
    for outcome in outcomes:
        low = math.fsum(lower[outcome])
        high = min(1.0, math.fsum(upper[outcome]) + grid.unresolved_tail)
        result[outcome] = {"lower": min(low, high), "upper": high}
    return result


# Settlement rules. Each returns one label for a final regulation score.


def _result(home: int, away: int) -> str:
    return match_outcome(home, away)


def _count(axis: str) -> Callable[[int, int], int]:
    return {
        "TOTAL": lambda home, away: home + away,
        "HOME": lambda home, away: home,
        "AWAY": lambda home, away: away,
    }[axis]


def _over(axis: str, line: float, *, under: bool = False) -> Rule:
    quarter = quarter_units(line)
    count = _count(axis)
    direction = -1 if under else 1
    return lambda home, away: settlement(direction * count(home, away), -direction * quarter)


def _asian(side: str, line: float) -> Rule:
    quarter = quarter_units(line)
    if side == "HOME":
        return lambda home, away: settlement(home - away, quarter)
    return lambda home, away: settlement(away - home, quarter)


Predicate = Callable[[int, int], bool]


def _difference(home: int, away: int) -> int:
    return home - away


def _where(count: Callable[[int, int], int], low: float, high: float) -> Predicate:
    """``low <= count(home, away) <= high``; bounds may be infinite."""
    return lambda home, away: low <= count(home, away) <= high


def _all(*conditions: Predicate) -> Predicate:
    return lambda home, away: all(condition(home, away) for condition in conditions)


def _any(*conditions: Predicate) -> Predicate:
    return lambda home, away: any(condition(home, away) for condition in conditions)


def _negate(condition: Predicate) -> Predicate:
    return lambda home, away: not condition(home, away)


def _in_results(allowed: tuple[str, ...]) -> Predicate:
    return lambda home, away: _result(home, away) in allowed


def _european_result(line: int, key: str) -> Predicate:
    return lambda home, away: _result(home + line, away) == key


def _over_total(line: float) -> Predicate:
    return _where(_count("TOTAL"), math.floor(line) + 1, math.inf)


def _under_total(line: float) -> Predicate:
    return _where(_count("TOTAL"), -math.inf, math.ceil(line) - 1)


_BTTS: dict[str, Predicate] = {
    "YES": lambda home, away: home > 0 and away > 0,
    "NO": lambda home, away: home == 0 or away == 0,
}


def _binary(predicate: Callable[[int, int], bool]) -> Rule:
    return lambda home, away: "FULL_WIN" if predicate(home, away) else "FULL_LOSS"


def _void_when(predicate: Callable[[int, int], bool], wins: Callable[[int, int], bool]) -> Rule:
    def rule(home: int, away: int) -> str:
        if predicate(home, away):
            return "PUSH"
        return "FULL_WIN" if wins(home, away) else "FULL_LOSS"

    return rule


@dataclass(frozen=True, slots=True)
class Selection:
    key: str
    label: str
    rule: Rule
    settlement: str = "BINARY"  # BINARY, VOID_ON_CONDITION or SPLIT_STAKE
    parameters: tuple[tuple[str, str | int | float], ...] = ()
    published_key: str | None = None
    published_complement_of: str | None = None
    # Settlements that equal a sum of disjoint published outcomes, e.g. a
    # double chance is two published 1X2 probabilities added together.
    published_settlements: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True, slots=True)
class Market:
    market_id: str
    group: str
    label: str
    meaning: str
    selections: tuple[Selection, ...]
    parameters: tuple[tuple[str, str | int | float], ...] = ()
    combination: str | None = None  # "AND" or "OR" for combined conditions


def _result_condition(result: str) -> Callable[[int, int], bool]:
    return lambda home, away: _result(home, away) == result


_RESULT_LABEL = {"HOME": "{home} win", "DRAW": "Draw", "AWAY": "{away} win"}
_DOUBLE = {
    "HOME_OR_DRAW": ("{home} or draw", ("HOME", "DRAW")),
    "AWAY_OR_DRAW": ("{away} or draw", ("AWAY", "DRAW")),
    "HOME_OR_AWAY": ("{home} or {away}", ("HOME", "AWAY")),
}
TOTAL_LINES = (0.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5)
ASIAN_TOTAL_LINES = (1.0, 1.25, 1.75, 2.0, 2.25, 2.75, 3.0, 3.25, 3.75, 4.0)
TEAM_LINES = (0.5, 1.5, 2.5, 3.5, 4.5)
COMBINED_LINES = (1.5, 2.5, 3.5, 4.5)
ASIAN_HANDICAP_LINES = tuple(quarter / 4 for quarter in range(-10, 11))
EUROPEAN_HANDICAP_LINES = (-3, -2, -1, 1, 2, 3)
GOAL_RANGES = (
    (0, 1), (1, 2), (1, 3), (1, 4), (1, 5), (1, 6), (2, 3), (2, 4), (2, 5), (2, 6),
    (3, 4), (3, 5), (3, 6), (4, 5), (4, 6), (5, 6),
)  # fmt: skip
TEAM_RANGES = ((1, 2), (1, 3), (2, 3))
CORRECT_SCORE_LIMIT = 4


def _line_text(line: float) -> str:
    return f"{line:g}"


def _signed(line: float) -> str:
    return f"{line:+g}" if line else "0"


def _result_sums(
    win: tuple[str, ...], push: tuple[str, ...] = ()
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    lose = tuple(key for key in ("HOME", "DRAW", "AWAY") if key not in win + push)
    rows = (("FULL_WIN", win), ("PUSH", push), ("FULL_LOSS", lose))
    return tuple(
        (outcome, tuple(key.lower() for key in keys))
        for outcome, keys in rows
        if keys or outcome != "PUSH"
    )


def _result_markets() -> list[Market]:
    markets = [
        Market(
            "RESULT_1X2",
            "MATCH_RESULT",
            "Match result (1X2)",
            "Which side wins after regulation time, or a draw.",
            tuple(
                Selection(
                    key,
                    _RESULT_LABEL[key],
                    _binary(_result_condition(key)),
                    published_key=key.lower(),
                )
                for key in ("HOME", "DRAW", "AWAY")
            ),
        ),
        Market(
            "DOUBLE_CHANCE",
            "MATCH_RESULT",
            "Double chance",
            "Two of the three regulation results; succeeds if either happens.",
            tuple(
                Selection(
                    key,
                    label,
                    _binary(_in_results(allowed)),
                    published_settlements=_result_sums(win=allowed),
                )
                for key, (label, allowed) in _DOUBLE.items()
            ),
        ),
        Market(
            "DRAW_NO_BET",
            "MATCH_RESULT",
            "Draw no bet",
            "Pick a winner; the stake is returned if the match is drawn.",
            tuple(
                Selection(
                    side,
                    _RESULT_LABEL[side],
                    _void_when(lambda h, a: h == a, _result_condition(side)),
                    "VOID_ON_CONDITION",
                    published_settlements=_result_sums(win=(side,), push=("DRAW",)),
                )
                for side in ("HOME", "AWAY")
            ),
        ),
        Market(
            "HOME_NO_BET",
            "MATCH_RESULT",
            "Home no bet",
            "Back the draw or the away side; the stake is returned if the home side wins.",
            tuple(
                Selection(
                    key,
                    _RESULT_LABEL[key],
                    _void_when(lambda h, a: h > a, _result_condition(key)),
                    "VOID_ON_CONDITION",
                    published_settlements=_result_sums(win=(key,), push=("HOME",)),
                )
                for key in ("DRAW", "AWAY")
            ),
        ),
        Market(
            "AWAY_NO_BET",
            "MATCH_RESULT",
            "Away no bet",
            "Back the home side or the draw; the stake is returned if the away side wins.",
            tuple(
                Selection(
                    key,
                    _RESULT_LABEL[key],
                    _void_when(lambda h, a: a > h, _result_condition(key)),
                    "VOID_ON_CONDITION",
                    published_settlements=_result_sums(win=(key,), push=("AWAY",)),
                )
                for key in ("HOME", "DRAW")
            ),
        ),
        Market(
            "WINNING_MARGIN",
            "MATCH_RESULT",
            "Winning margin",
            "Exact regulation goal difference, with four or more grouped.",
            tuple(
                Selection(
                    key,
                    label,
                    _binary(_where(_difference, low, high)),
                )
                for key, label, low, high in (
                    ("HOME_4_PLUS", "{home} by 4+", 4, 10**6),
                    ("HOME_3", "{home} by 3", 3, 3),
                    ("HOME_2", "{home} by 2", 2, 2),
                    ("HOME_1", "{home} by 1", 1, 1),
                    ("DRAW", "Draw", 0, 0),
                    ("AWAY_1", "{away} by 1", -1, -1),
                    ("AWAY_2", "{away} by 2", -2, -2),
                    ("AWAY_3", "{away} by 3", -3, -3),
                    ("AWAY_4_PLUS", "{away} by 4+", -(10**6), -4),
                )
            ),
        ),
    ]
    markets.extend(
        Market(
            "ASIAN_GOAL_HANDICAP",
            "MATCH_RESULT",
            f"Asian handicap {_signed(line)} / {_signed(-line)}",
            "Goal difference after the handicap; whole and quarter lines can refund or "
            "split the stake.",
            (
                Selection(
                    "HOME",
                    "{home} " + _signed(line),
                    _asian("HOME", line),
                    "SPLIT_STAKE",
                    published_settlements=_result_sums(("HOME",), ("DRAW",)) if line == 0 else (),
                ),
                Selection(
                    "AWAY",
                    "{away} " + _signed(-line),
                    _asian("AWAY", -line),
                    "SPLIT_STAKE",
                    published_settlements=_result_sums(("AWAY",), ("DRAW",)) if line == 0 else (),
                ),
            ),
            (("home_handicap", line),),
        )
        for line in ASIAN_HANDICAP_LINES
    )
    markets.extend(
        Market(
            "EUROPEAN_GOAL_HANDICAP",
            "MATCH_RESULT",
            f"European handicap {{home}} {_signed(line)}",
            "Three-way result after adding the handicap to the home side's goals.",
            tuple(
                Selection(
                    key,
                    label,
                    _binary(_european_result(line, key)),
                )
                for key, label in (
                    ("HOME", "{home} " + _signed(line)),
                    ("DRAW", f"Handicap draw ({_signed(line)})"),
                    ("AWAY", "{away} " + _signed(-line)),
                )
            ),
            (("home_handicap", line),),
        )
        for line in EUROPEAN_HANDICAP_LINES
    )
    return markets


def _goal_markets() -> list[Market]:
    markets: list[Market] = []
    for line in TOTAL_LINES + ASIAN_TOTAL_LINES:
        asian = line not in TOTAL_LINES
        over_key = {1.5: "total_over_1_5", 2.5: "total_over_2_5"}.get(line)
        under_key = {2.5: "total_under_2_5", 3.5: "total_under_3_5"}.get(line)
        markets.append(
            Market(
                "TOTAL_GOALS",
                "GOALS",
                f"{'Asian total' if asian else 'Total goals'} {_line_text(line)}",
                "Both teams' regulation goals added together, against the line."
                + (" Whole and quarter lines can refund or split the stake." if asian else ""),
                (
                    Selection(
                        "OVER",
                        f"Over {_line_text(line)}",
                        _over("TOTAL", line),
                        "SPLIT_STAKE" if asian else "BINARY",
                        published_key=over_key,
                        published_complement_of=under_key,
                    ),
                    Selection(
                        "UNDER",
                        f"Under {_line_text(line)}",
                        _over("TOTAL", line, under=True),
                        "SPLIT_STAKE" if asian else "BINARY",
                        published_key=under_key,
                        published_complement_of=over_key,
                    ),
                ),
                (("line", line),),
            )
        )
    for side in ("HOME", "AWAY"):
        team = "{home}" if side == "HOME" else "{away}"
        for line in TEAM_LINES:
            markets.append(
                Market(
                    "TEAM_GOALS",
                    "GOALS",
                    f"{team} goals {_line_text(line)}",
                    f"Regulation goals scored by {team}, against the line.",
                    (
                        Selection("OVER", f"{team} over {_line_text(line)}", _over(side, line)),
                        Selection(
                            "UNDER",
                            f"{team} under {_line_text(line)}",
                            _over(side, line, under=True),
                        ),
                    ),
                    (("team", side), ("line", line)),
                )
            )
    markets.append(
        Market(
            "EXACT_TOTAL_GOALS",
            "GOALS",
            "Exact total goals",
            "The exact number of regulation goals in the match.",
            tuple(
                Selection(str(n), f"{n} goals", _binary(_where(_count("TOTAL"), n, n)))
                for n in range(7)
            )
            + (Selection("7_PLUS", "7+ goals", _binary(_where(_count("TOTAL"), 7, math.inf))),),
        )
    )
    markets.append(
        Market(
            "EXCLUDED_TOTAL_GOALS",
            "GOALS",
            "Excluded Number of Goals",
            "Betting against a specific regulation total-goals bucket.",
            tuple(
                Selection(
                    f"NOT_{n}",
                    f"Not {n}",
                    _binary(_negate(_where(_count("TOTAL"), n, n))),
                )
                for n in range(5)
            )
            + (
                Selection(
                    "NOT_5_PLUS",
                    "Not 5+",
                    _binary(_negate(_where(_count("TOTAL"), 5, math.inf))),
                ),
            ),
        )
    )
    for excluded_market_id, side, display in (
        ("EXCLUDED_HOME_GOALS", "HOME", "Excluded Number of Goals - Home"),
        ("EXCLUDED_AWAY_GOALS", "AWAY", "Excluded Number of Goals - Away"),
    ):
        count = _count(side)
        markets.append(
            Market(
                excluded_market_id,
                "GOALS",
                display,
                f"Betting against a specific regulation {side.lower()} team goal bucket.",
                tuple(
                    Selection(
                        f"NOT_{n}",
                        f"Not {n}",
                        _binary(_negate(_where(count, n, n))),
                    )
                    for n in range(3)
                )
                + (
                    Selection(
                        "NOT_3_PLUS",
                        "Not 3+",
                        _binary(_negate(_where(count, 3, math.inf))),
                    ),
                ),
            )
        )
    markets.append(
        Market(
            "GOAL_RANGE",
            "GOALS",
            "Total goal range (multigoals)",
            "Total regulation goals fall inside an inclusive range.",
            tuple(
                Selection(
                    f"{low}_{high}",
                    f"{low}–{high} goals",
                    _binary(_where(_count("TOTAL"), low, high)),
                    parameters=(("minimum", low), ("maximum", high)),
                )
                for low, high in GOAL_RANGES
            ),
        )
    )
    for side in ("HOME", "AWAY"):
        team = "{home}" if side == "HOME" else "{away}"
        count = _count(side)
        markets.append(
            Market(
                "TEAM_EXACT_GOALS",
                "GOALS",
                f"{team} exact goals",
                f"The exact number of regulation goals scored by {team}.",
                tuple(
                    Selection(
                        str(n),
                        f"{team} {n}",
                        _binary(_where(count, n, n)),
                    )
                    for n in range(3)
                )
                + (Selection("3_PLUS", f"{team} 3+", _binary(_where(count, 3, math.inf))),),
                (("team", side),),
            )
        )
        markets.append(
            Market(
                "TEAM_GOAL_RANGE",
                "GOALS",
                f"{team} goal range",
                f"Regulation goals scored by {team} fall inside an inclusive range.",
                tuple(
                    Selection(
                        f"{low}_{high}",
                        f"{team} {low}–{high}",
                        _binary(_where(count, low, high)),
                    )
                    for low, high in TEAM_RANGES
                ),
                (("team", side),),
            )
        )
    markets.append(
        Market(
            "ODD_EVEN_GOALS",
            "GOALS",
            "Odd or even total goals",
            "Whether the regulation goal total is odd or even; 0–0 counts as even.",
            (
                Selection("ODD", "Odd", _binary(lambda h, a: (h + a) % 2 == 1)),
                Selection("EVEN", "Even", _binary(lambda h, a: (h + a) % 2 == 0)),
            ),
        )
    )
    markets.append(
        Market(
            "BTTS",
            "GOALS",
            "Both teams to score",
            "Each side scores at least once in regulation time.",
            (
                Selection(
                    "YES", "Yes", _binary(lambda h, a: h > 0 and a > 0), published_key="btts_yes"
                ),
                Selection(
                    "NO",
                    "No",
                    _binary(lambda h, a: h == 0 or a == 0),
                    published_complement_of="btts_yes",
                ),
            ),
        )
    )
    markets.append(
        Market(
            "SCORING_TEAMS",
            "GOALS",
            "Which teams score",
            "Only one side, both sides, or neither side scores in regulation time.",
            (
                Selection("ONLY_HOME", "Only {home}", _binary(lambda h, a: h > 0 and a == 0)),
                Selection("ONLY_AWAY", "Only {away}", _binary(lambda h, a: h == 0 and a > 0)),
                Selection("BOTH", "Both teams", _binary(lambda h, a: h > 0 and a > 0)),
                Selection("NEITHER", "Neither team", _binary(lambda h, a: h == 0 and a == 0)),
            ),
        )
    )
    for side in ("HOME", "AWAY"):
        team = "{home}" if side == "HOME" else "{away}"
        opponent = "{away}" if side == "HOME" else "{home}"
        scored, conceded = _count(side), _count("AWAY" if side == "HOME" else "HOME")
        markets.append(
            Market(
                "TEAM_TO_SCORE",
                "GOALS",
                f"{team} to score",
                f"{team} scores at least once in regulation time.",
                (
                    Selection("YES", "Yes", _binary(_where(scored, 1, math.inf))),
                    Selection("NO", "No", _binary(_where(scored, 0, 0))),
                ),
                (("team", side),),
            )
        )
        markets.append(
            Market(
                "CLEAN_SHEET",
                "GOALS",
                f"{team} clean sheet",
                f"{opponent} does not score in regulation time.",
                (
                    Selection(
                        "YES",
                        "Yes",
                        _binary(_where(conceded, 0, 0)),
                        published_key=f"{side.lower()}_clean_sheet",
                    ),
                    Selection(
                        "NO",
                        "No",
                        _binary(_where(conceded, 1, math.inf)),
                        published_complement_of=f"{side.lower()}_clean_sheet",
                    ),
                ),
                (("team", side),),
            )
        )
        markets.append(
            Market(
                "WIN_TO_NIL",
                "GOALS",
                f"{team} win to nil",
                f"{team} wins and {opponent} does not score.",
                (
                    Selection(
                        "YES",
                        "Yes",
                        _binary(_all(_where(scored, 1, math.inf), _where(conceded, 0, 0))),
                    ),
                    Selection(
                        "NO",
                        "No",
                        _binary(_negate(_all(_where(scored, 1, math.inf), _where(conceded, 0, 0)))),
                    ),
                ),
                (("team", side),),
            )
        )
    selections = []
    for home in range(CORRECT_SCORE_LIMIT + 1):
        for away in range(CORRECT_SCORE_LIMIT + 1):
            selections.append(
                Selection(
                    f"{home}_{away}",
                    f"{home}–{away}",
                    _binary(
                        _all(_where(_count("HOME"), home, home), _where(_count("AWAY"), away, away))
                    ),
                )
            )

    def _other(h: int, a: int) -> bool:
        return h > CORRECT_SCORE_LIMIT or a > CORRECT_SCORE_LIMIT

    for key, label in (
        ("OTHER_HOME", "Any other {home} win"),
        ("OTHER_DRAW", "Any other draw"),
        ("OTHER_AWAY", "Any other {away} win"),
    ):
        result = key.removeprefix("OTHER_")
        selections.append(
            Selection(
                key,
                label,
                _binary(_all(_other, _in_results((result,)))),
            )
        )
    markets.append(
        Market(
            "CORRECT_SCORE",
            "CORRECT_SCORE",
            "Correct score",
            f"The exact regulation score; scores above {CORRECT_SCORE_LIMIT} goals for either "
            "side are grouped by result.",
            tuple(selections),
        )
    )
    return markets


def _and(*conditions: Predicate) -> Rule:
    return _binary(_all(*conditions))


def _or(*conditions: Predicate) -> Rule:
    return _binary(_any(*conditions))


def _combined_markets() -> list[Market]:
    markets: list[Market] = []
    results = {key: _result_condition(key) for key in ("HOME", "DRAW", "AWAY")}
    doubles = {key: _in_results(allowed) for key, (_, allowed) in _DOUBLE.items()}
    btts = _BTTS
    for line in COMBINED_LINES:
        totals = {
            "OVER": _over_total(line),
            "UNDER": _under_total(line),
        }
        markets.append(
            Market(
                "RESULT_GOALS",
                "COMBINED",
                f"Result and total goals {_line_text(line)}",
                "Both the regulation result and the goal-total condition must happen.",
                tuple(
                    Selection(
                        f"{result}_{total}",
                        f"{_RESULT_LABEL[result]} & {total.title()} {_line_text(line)}",
                        _and(results[result], totals[total]),
                    )
                    for result in results
                    for total in totals
                ),
                (("goal_line", line),),
                "AND",
            )
        )
        markets.append(
            Market(
                "DOUBLE_CHANCE_GOALS",
                "COMBINED",
                f"Double chance and total goals {_line_text(line)}",
                "Both the double-chance result and the goal-total condition must happen.",
                tuple(
                    Selection(
                        f"{double}_{total}",
                        f"{_DOUBLE[double][0]} & {total.title()} {_line_text(line)}",
                        _and(doubles[double], totals[total]),
                    )
                    for double in doubles
                    for total in totals
                ),
                (("goal_line", line),),
                "AND",
            )
        )
    markets.append(
        Market(
            "RESULT_BTTS",
            "COMBINED",
            "Result and both teams to score",
            "Both the regulation result and the both-teams-to-score condition must happen.",
            tuple(
                Selection(
                    f"{result}_{answer}",
                    f"{_RESULT_LABEL[result]} & BTTS {answer.title()}",
                    _and(results[result], btts[answer]),
                )
                for result in results
                for answer in btts
            ),
            (),
            "AND",
        )
    )
    markets.append(
        Market(
            "DOUBLE_CHANCE_BTTS",
            "COMBINED",
            "Double chance and both teams to score",
            "Both the double-chance result and the both-teams-to-score condition must happen.",
            tuple(
                Selection(
                    f"{double}_{answer}",
                    f"{_DOUBLE[double][0]} & BTTS {answer.title()}",
                    _and(doubles[double], btts[answer]),
                )
                for double in doubles
                for answer in btts
            ),
            (),
            "AND",
        )
    )
    for line in (1.5, 2.5, 3.5):
        totals = {
            "OVER": _over_total(line),
            "UNDER": _under_total(line),
        }
        markets.append(
            Market(
                "GOALS_BTTS",
                "COMBINED",
                f"Total goals {_line_text(line)} and both teams to score",
                "Both the goal-total and the both-teams-to-score conditions must happen.",
                tuple(
                    Selection(
                        f"{total}_{answer}",
                        f"{total.title()} {_line_text(line)} & BTTS {answer.title()}",
                        _and(totals[total], btts[answer]),
                    )
                    for total in totals
                    for answer in btts
                ),
                (("goal_line", line),),
                "AND",
            )
        )
    totals_25 = {"OVER": _over_total(2.5), "UNDER": _under_total(2.5)}
    markets.append(
        Market(
            "RESULT_OR_GOALS",
            "COMBINED",
            "Result or total goals 2.5",
            "Succeeds when the result happens, the goal-total condition happens, or both.",
            tuple(
                Selection(
                    f"{result}_{total}",
                    f"{_RESULT_LABEL[result]} or {total.title()} 2.5",
                    _or(results[result], totals_25[total]),
                )
                for result in results
                for total in totals_25
            ),
            (("goal_line", 2.5),),
            "OR",
        )
    )
    markets.append(
        Market(
            "RESULT_OR_BTTS",
            "COMBINED",
            "Result or both teams to score",
            "Succeeds when the result happens, the both-teams-to-score condition happens, or both.",
            tuple(
                Selection(
                    f"{result}_{answer}",
                    f"{_RESULT_LABEL[result]} or BTTS {answer.title()}",
                    _or(results[result], btts[answer]),
                )
                for result in results
                for answer in btts
            ),
            (),
            "OR",
        )
    )
    return markets


def score_markets() -> tuple[Market, ...]:
    """Every market this module can project from a full-time score distribution."""
    return (*_result_markets(), *_goal_markets(), *_combined_markets())


def _published(values: Mapping[str, float], selection: Selection) -> dict[str, float]:
    """Settlement probabilities that the forecast published directly."""
    if selection.published_settlements:
        keys = {key for _, group in selection.published_settlements for key in group}
        if not keys <= set(values):
            return {}
        return {
            outcome: math.fsum(values[key] for key in group)
            for outcome, group in selection.published_settlements
        }
    if selection.published_key is not None and selection.published_key in values:
        win = values[selection.published_key]
    elif (
        selection.published_complement_of is not None
        and selection.published_complement_of in values
    ):
        win = 1.0 - values[selection.published_complement_of]
    else:
        return {}
    return {"FULL_WIN": win, "FULL_LOSS": 1.0 - win}


def _outcomes(settlement_kind: str) -> tuple[str, ...]:
    if settlement_kind == "SPLIT_STAKE":
        return SETTLEMENTS
    if settlement_kind == "VOID_ON_CONDITION":
        return ("FULL_WIN", "PUSH", "FULL_LOSS")
    return ("FULL_WIN", "FULL_LOSS")


def _selection(
    grid: ScoreGrid, selection: Selection, published: Mapping[str, float]
) -> dict[str, Any]:
    bounds = evaluate(grid, selection.rule, _outcomes(selection.settlement))
    stored = _published(published, selection)
    for outcome, value in stored.items():
        grid_bounds = bounds[outcome]
        if not (
            grid_bounds["lower"] - CONSISTENCY_TOLERANCE
            <= value
            <= grid_bounds["upper"] + CONSISTENCY_TOLERANCE
        ):
            raise ValueError(
                f"published probability for {selection.key} {outcome} contradicts "
                "its score distribution"
            )
        bounds[outcome] = {"lower": value, "upper": value}
    win = bounds["FULL_WIN"]
    exact = all(
        value["upper"] - value["lower"] <= CONSISTENCY_TOLERANCE for value in bounds.values()
    )
    settlements = {
        outcome: value
        for outcome, value in bounds.items()
        if value["upper"] > 0 or outcome in ("FULL_WIN", "FULL_LOSS")
    }
    return {
        "key": selection.key,
        "label": selection.label,
        "settlement": selection.settlement,
        "probability": win["lower"] if exact else None,
        "bounds": win,
        # A binary selection loses exactly when it does not win, so only
        # void and split-stake selections carry their full settlement split.
        **({"settlements": settlements} if selection.settlement != "BINARY" else {}),
        "exact": exact,
        "source": "PUBLISHED_PROBABILITY" if stored else "SCORE_DISTRIBUTION",
        **({"parameters": dict(selection.parameters)} if selection.parameters else {}),
    }


def project_score_markets(
    grid: ScoreGrid,
    published: Mapping[str, float] | None = None,
    markets: Sequence[Market] | None = None,
) -> list[dict[str, Any]]:
    """Project score-derived markets; published scalars win when consistent."""
    values = dict(published or {})
    for key, value in values.items():
        if isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"published probability {key} must be a finite value in [0,1]")
    rows = []
    for market in score_markets() if markets is None else markets:
        rows.append(
            {
                "market_id": market.market_id,
                "group": market.group,
                "label": market.label,
                "meaning": market.meaning,
                "parameters": dict(market.parameters),
                **({"combination": market.combination} if market.combination else {}),
                "selections": [_selection(grid, item, values) for item in market.selections],
            }
        )
    return rows
