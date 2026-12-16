"""Pure, provider-independent scoreline-to-market derivation engine.

Given a validated regulation-time full-time scoreline (home_goals, away_goals),
deterministically derives all applicable supported full-time market selections
from MatchForge's canonical market taxonomy.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from football.forecasting.market_projection import (
    COMBINED_LINES,
    TEAM_LINES,
    TOTAL_LINES,
)

SCORELINE_DERIVATION_VERSION = "scoreline-derivation-v1"
DERIVATION_METHOD = "FULL_TIME_SCORELINE_DETERMINISTIC"
PROVENANCE_PROVIDER_NATIVE = "PROVIDER_NATIVE"
PROVENANCE_SCORELINE_DERIVED = "SCORELINE_DERIVED"

_DERIVED_TOTAL_LINES: tuple[float, ...] = tuple(line for line in TOTAL_LINES if line >= 1.5)
_GOAL_RANGE_BUCKETS: tuple[tuple[int, int], ...] = ((0, 1), (2, 3), (4, 6))
_GOALS_BTTS_LINES: tuple[float, ...] = (1.5, 2.5, 3.5)

_TRAILING_LINE_RE = re.compile(r"(\d+_\d+)$")
_TEAM_GOALS_SLOT_RE = re.compile(r"^(HOME|AWAY)_(?:OVER|UNDER)_(\d+_\d+)$")
_TEAM_YES_NO_SLOT_RE = re.compile(r"^(HOME|AWAY)_(?:YES|NO)$")
_GOALS_BTTS_SLOT_RE = re.compile(r"^(?:OVER|UNDER)_(\d+_\d+)_(?:YES|NO)$")


@dataclass(frozen=True, slots=True)
class DerivedMarketSelection:
    """One canonical market selection deterministically derived from a scoreline."""

    market_id: str
    selection: str
    period: str
    sub_market_key: str
    derivation_version: str
    derivation_method: str


@dataclass(frozen=True, slots=True)
class ScorelineDerivationResult:
    """Complete deterministic set of derived markets for a regulation scoreline."""

    home_goals: int
    away_goals: int
    period: str
    derivation_version: str
    derivation_method: str
    selections: tuple[DerivedMarketSelection, ...]


def _line_key(line: float) -> str:
    text = f"{line:g}"
    if "." not in text:
        text = f"{int(line)}_0"
    return text.replace(".", "_")


def market_slot(market_id: str, selection: str) -> str:
    """Return the sub-market slot key for multi-line or multi-team markets.

    Matches ``football.external_market_slot(market, selection)`` in PostgreSQL so
    that distinct lines or teams within the same ``market_id`` coexist without
    collapsing or falsely triggering revision conflicts.
    """
    if market_id in {"TOTAL_GOALS", "RESULT_GOALS", "DOUBLE_CHANCE_GOALS"}:
        if match := _TRAILING_LINE_RE.search(selection):
            return match[1]
        return ""
    if market_id == "TEAM_GOALS":
        if match := _TEAM_GOALS_SLOT_RE.fullmatch(selection):
            return f"{match[1]}_{match[2]}"
        return ""
    if market_id in {"CLEAN_SHEET", "TEAM_TO_SCORE"}:
        if match := _TEAM_YES_NO_SLOT_RE.fullmatch(selection):
            return match[1]
        return ""
    if market_id == "GOALS_BTTS":
        if match := _GOALS_BTTS_SLOT_RE.fullmatch(selection):
            return match[1]
        return ""
    return ""


def _validate_goals(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _derive_total_and_team_markets(
    add: Callable[[str, str], None], h: int, a: int, total: int
) -> None:
    for line in _DERIVED_TOTAL_LINES:
        direction = "OVER" if total > line else "UNDER"
        add("TOTAL_GOALS", f"TOTAL_{direction}_{_line_key(line)}")

    for side, goals in (("HOME", h), ("AWAY", a)):
        for line in TEAM_LINES:
            direction = "OVER" if goals > line else "UNDER"
            add("TEAM_GOALS", f"{side}_{direction}_{_line_key(line)}")

    add("TEAM_TO_SCORE", "HOME_YES" if h > 0 else "HOME_NO")
    add("TEAM_TO_SCORE", "AWAY_YES" if a > 0 else "AWAY_NO")
    add("CLEAN_SHEET", "HOME_YES" if a == 0 else "HOME_NO")
    add("CLEAN_SHEET", "AWAY_YES" if h == 0 else "AWAY_NO")
    add("ODD_EVEN_GOALS", "EVEN" if total % 2 == 0 else "ODD")
    add("EXACT_TOTAL_GOALS", f"EXACT_{total}")
    for low, high in _GOAL_RANGE_BUCKETS:
        if low <= total <= high:
            add("GOAL_RANGE", f"RANGE_{low}_{high}")
            break


def _derive_result_and_combined_markets(
    add: Callable[[str, str], None], h: int, a: int, total: int, btts_suffix: str
) -> None:
    result_short = "HOME" if h > a else "AWAY" if a > h else "DRAW"
    result_1x2 = "HOME_WIN" if h > a else "AWAY_WIN" if a > h else "DRAW"
    double_chance = "HOME_OR_DRAW" if h > a else "DRAW_OR_AWAY" if a > h else None

    add("RESULT_1X2", result_1x2)
    if double_chance is not None:
        add("DOUBLE_CHANCE", double_chance)
    add("BTTS", f"BTTS_{btts_suffix}")

    if h > a:
        add("WINNING_MARGIN", f"HOME_BY_{h - a}")
    elif a > h:
        add("WINNING_MARGIN", f"AWAY_BY_{a - h}")
    else:
        add("WINNING_MARGIN", "DRAW")

    if h > a and a == 0:
        add("WIN_TO_NIL", "HOME")
    elif a > h and h == 0:
        add("WIN_TO_NIL", "AWAY")

    add("RESULT_BTTS", f"{result_short}_{btts_suffix}")
    for line in COMBINED_LINES:
        direction = "OVER" if total > line else "UNDER"
        add("RESULT_GOALS", f"{result_short}_{direction}_{_line_key(line)}")

    if double_chance is not None:
        add("DOUBLE_CHANCE_BTTS", f"{double_chance}_{btts_suffix}")
        for line in COMBINED_LINES:
            direction = "OVER" if total > line else "UNDER"
            add("DOUBLE_CHANCE_GOALS", f"{double_chance}_{direction}_{_line_key(line)}")

    for line in _GOALS_BTTS_LINES:
        direction = "OVER" if total > line else "UNDER"
        add("GOALS_BTTS", f"{direction}_{_line_key(line)}_{btts_suffix}")


def derive_scoreline_markets(
    home_goals: int,
    away_goals: int,
    *,
    period: str = "REGULATION_90",
    include_correct_score: bool = False,
) -> ScorelineDerivationResult:
    """Deterministically derive supported full-time market selections from a scoreline."""
    h = _validate_goals(home_goals, "home_goals")
    a = _validate_goals(away_goals, "away_goals")
    if period != "REGULATION_90":
        raise ValueError("only REGULATION_90 full-time scorelines are supported")

    total = h + a
    btts_suffix = "YES" if (h > 0 and a > 0) else "NO"
    items: list[DerivedMarketSelection] = []

    def add(market_id: str, selection: str) -> None:
        items.append(
            DerivedMarketSelection(
                market_id=market_id,
                selection=selection,
                period=period,
                sub_market_key=market_slot(market_id, selection),
                derivation_version=SCORELINE_DERIVATION_VERSION,
                derivation_method=DERIVATION_METHOD,
            )
        )

    if include_correct_score:
        add("CORRECT_SCORE", f"SCORE_{h}_{a}")

    _derive_result_and_combined_markets(add, h, a, total, btts_suffix)
    _derive_total_and_team_markets(add, h, a, total)

    return ScorelineDerivationResult(
        home_goals=h,
        away_goals=a,
        period=period,
        derivation_version=SCORELINE_DERIVATION_VERSION,
        derivation_method=DERIVATION_METHOD,
        selections=tuple(items),
    )
