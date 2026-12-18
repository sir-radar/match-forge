"""Authoritative market-specific settlement engine.

Separates market recognition from outcome settlement. Every settlement decision
uses explicit period, required data, winning/losing/void/push/half-settlement
rules, and never assumes all markets settle on 90-minute full-time scores.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from football.markets.taxonomy import get_market_spec

_VOID_STATUSES = frozenset({"CANCELLED", "ABANDONED", "AWARDED"})
_EVENT_OR_PLAYER_MARKETS = frozenset(
    {
        "FIRST_TEAM_TO_SCORE",
        "LAST_TEAM_TO_SCORE",
        "PENALTY_AWARDED",
        "PLAYER_GOALSCORER",
        "PLAYER_ASSISTS",
        "PLAYER_CARDS",
        "CORNER_RACE",
        "FIRST_CARD",
        "CORNERS_FIRST_HALF",
        "CORNERS_SECOND_HALF",
    }
)
_TEAM_STAT_MARKETS = frozenset(
    {
        "TEAM_SHOTS",
        "TEAM_SHOTS_ON_TARGET",
        "TEAM_OFFSIDES",
        "TEAM_FOULS",
    }
)
_STAT_MARKETS = frozenset(
    {
        "CORNERS_TOTAL",
        "CORNERS_TEAM",
        "CORNER_1X2",
        "CORNERS_HANDICAP",
        "CORNERS_RANGE",
        "CARDS_TOTAL",
        "CARDS_TEAM",
        "YELLOW_CARDS",
        "RED_CARDS",
        "CARDS_HANDICAP",
    }
)
_PERIOD_MARKETS = frozenset(
    {
        "FIRST_HALF_RESULT",
        "SECOND_HALF_RESULT",
        "FIRST_HALF_TOTALS",
        "SECOND_HALF_TOTALS",
        "FIRST_HALF_BTTS",
        "SECOND_HALF_BTTS",
        "WIN_EITHER_HALF",
        "WIN_BOTH_HALVES",
        "SCORE_BOTH_HALVES",
        "HIGHEST_SCORING_HALF",
        "HT_FT",
    }
)
_PROJECTION_REGULATION_MARKETS = frozenset(
    {
        "SCORING_TEAMS",
        "TEAM_EXACT_GOALS",
        "TEAM_GOAL_RANGE",
        "RESULT_OR_GOALS",
        "RESULT_OR_BTTS",
    }
)
_TOTAL_GOALS_LINE_RE = re.compile(r"^TOTAL_GOALS_(\d+_\d+)$")


@dataclass(frozen=True, slots=True)
class MatchSettlementData:
    """Verified match data inputs used to settle a market."""

    fixture_status: str
    score_basis: str
    home_goals: int | None
    away_goals: int | None
    ht_home_goals: int | None = None
    ht_away_goals: int | None = None
    home_corners: int | None = None
    away_corners: int | None = None
    home_yellow_cards: int | None = None
    away_yellow_cards: int | None = None
    home_red_cards: int | None = None
    away_red_cards: int | None = None


@dataclass(frozen=True, slots=True)
class SettlementOutcome:
    """Canonical settlement result compatible with DB state constraints."""

    state: str
    detail: str
    blocker: str | None = None
    period: str = "REGULATION_90"
    stake_return_factor: float | None = None


def _won(period: str = "REGULATION_90") -> SettlementOutcome:
    return SettlementOutcome("WON", "WIN", None, period, 1.0)


def _lost(period: str = "REGULATION_90") -> SettlementOutcome:
    return SettlementOutcome("LOST", "LOSS", None, period, 0.0)


def _void(detail: str, period: str = "REGULATION_90") -> SettlementOutcome:
    return SettlementOutcome("VOID", detail, None, period, 0.0)


def _pending(blocker: str, period: str = "REGULATION_90") -> SettlementOutcome:
    return SettlementOutcome("PENDING", "PENDING_RESULT", blocker, period, None)


def _from_bool(flag: bool, period: str = "REGULATION_90") -> SettlementOutcome:
    return _won(period) if flag else _lost(period)


def _parse_line(token: str) -> float:
    return float(token.replace("_", "."))


def _settle_asian_total(
    actual: int,
    direction: str,
    line: float,
    period: str,
) -> SettlementOutcome:
    diff = actual - line if direction == "OVER" else line - actual
    if abs(diff) <= 1e-9:
        return SettlementOutcome("VOID", "PUSH", None, period, 0.5)
    if abs(diff - 0.25) <= 1e-9:
        return SettlementOutcome("WON", "HALF_WON", None, period, 0.75)
    if abs(diff + 0.25) <= 1e-9:
        return SettlementOutcome("LOST", "HALF_LOST", None, period, 0.25)
    return _won(period) if diff > 0 else _lost(period)


def _settle_asian_handicap(
    home_val: int,
    away_val: int,
    team: str,
    handicap: float,
    period: str = "REGULATION_90",
) -> SettlementOutcome:
    diff = (home_val - away_val + handicap) if team == "HOME" else (away_val - home_val + handicap)
    if abs(diff) <= 1e-9:
        return SettlementOutcome("VOID", "PUSH", None, period, 0.5)
    if abs(diff - 0.25) <= 1e-9:
        return SettlementOutcome("WON", "HALF_WON", None, period, 0.75)
    if abs(diff + 0.25) <= 1e-9:
        return SettlementOutcome("LOST", "HALF_LOST", None, period, 0.25)
    return _won(period) if diff > 0 else _lost(period)


def _period_goals(data: MatchSettlementData) -> tuple[int, int, int, int] | None:
    if (
        data.home_goals is None
        or data.away_goals is None
        or data.ht_home_goals is None
        or data.ht_away_goals is None
    ):
        return None
    if (
        data.ht_home_goals < 0
        or data.ht_away_goals < 0
        or data.ht_home_goals > data.home_goals
        or data.ht_away_goals > data.away_goals
    ):
        return None
    return (
        data.ht_home_goals,
        data.ht_away_goals,
        data.home_goals - data.ht_home_goals,
        data.away_goals - data.ht_away_goals,
    )


def _settle_dnb(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if selection not in {"HOME", "AWAY"}:
        return None
    if h == a:
        return _void("DRAW_NO_BET_VOID")
    return _from_bool((h > a) if selection == "HOME" else (a > h))


def _settle_side_no_bet(market_id: str, selection: str, h: int, a: int) -> SettlementOutcome | None:
    if market_id == "HOME_NO_BET":
        if h > a:
            return _void("DRAW_NO_BET_VOID")
        table = {"DRAW": h == a, "AWAY": a > h, "DRAW_OR_AWAY": True}
        return _from_bool(table[selection]) if selection in table else None
    if a > h:
        return _void("DRAW_NO_BET_VOID")
    table = {"HOME": h > a, "DRAW": h == a, "HOME_OR_DRAW": True}
    return _from_bool(table[selection]) if selection in table else None


def _settle_regulation_basic(
    market_id: str,
    selection: str,
    h: int,
    a: int,
) -> SettlementOutcome | None:
    if market_id == "DRAW_NO_BET":
        return _settle_dnb(selection, h, a)
    if market_id in {"HOME_NO_BET", "AWAY_NO_BET"}:
        return _settle_side_no_bet(market_id, selection, h, a)
    both = h > 0 and a > 0
    tables: dict[str, dict[str, bool]] = {
        "RESULT_1X2": {
            "HOME_WIN": h > a,
            "HOME": h > a,
            "DRAW": h == a,
            "AWAY_WIN": a > h,
            "AWAY": a > h,
        },
        "DOUBLE_CHANCE": {
            "HOME_OR_DRAW": h >= a,
            "DRAW_OR_AWAY": a >= h,
            "AWAY_OR_DRAW": a >= h,
            "HOME_OR_AWAY": h != a,
        },
        "BTTS": {"BTTS_YES": both, "YES": both, "BTTS_NO": not both, "NO": not both},
        "SCORING_TEAMS": {
            "ONLY_HOME": h > 0 and a == 0,
            "ONLY_AWAY": h == 0 and a > 0,
            "BOTH": both,
            "NEITHER": h == 0 and a == 0,
        },
        "ODD_EVEN_GOALS": {"ODD": (h + a) % 2 == 1, "EVEN": (h + a) % 2 == 0},
        "CLEAN_SHEET": {
            "HOME_YES": a == 0,
            "HOME": a == 0,
            "HOME_NO": a > 0,
            "AWAY_YES": h == 0,
            "AWAY": h == 0,
            "AWAY_NO": h > 0,
        },
        "TEAM_TO_SCORE": {
            "HOME_YES": h > 0,
            "HOME_NO": h == 0,
            "AWAY_YES": a > 0,
            "AWAY_NO": a == 0,
        },
        "WIN_TO_NIL": {
            "HOME": h > a and a == 0,
            "HOME_YES": h > a and a == 0,
            "HOME_NO": not (h > a and a == 0),
            "AWAY": a > h and h == 0,
            "AWAY_YES": a > h and h == 0,
            "AWAY_NO": not (a > h and h == 0),
        },
        "NO_GOAL_SCORER": {"NO_GOAL": h == 0 and a == 0},
    }
    table = tables.get(market_id)
    if table is None or selection not in table:
        return None
    return _from_bool(table[selection])


def _settle_correct_score(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if selection == "OTHER_HOME":
        return _from_bool((h > 4 or a > 4) and h > a)
    if selection == "OTHER_DRAW":
        return _from_bool((h > 4 or a > 4) and h == a)
    if selection == "OTHER_AWAY":
        return _from_bool((h > 4 or a > 4) and a > h)
    if match := re.fullmatch(r"(?:SCORE_)?(\d+)_(\d+)", selection):
        return _from_bool(h == int(match[1]) and a == int(match[2]))
    return None


def _settle_total_goals(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if match := re.fullmatch(r"TOTAL_(OVER|UNDER)_(\d+_\d+)", selection):
        return _settle_asian_total(h + a, match[1], _parse_line(match[2]), "REGULATION_90")
    return None


def _settle_team_goals(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if match := re.fullmatch(r"(HOME|AWAY)_(OVER|UNDER)_(\d+_\d+)", selection):
        goals = h if match[1] == "HOME" else a
        return _settle_asian_total(goals, match[2], _parse_line(match[3]), "REGULATION_90")
    return None


def _settle_exact_goals(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if selection == "7_PLUS":
        return _from_bool(h + a >= 7)
    if match := re.fullmatch(r"(?:EXACT_)?(\d+)", selection):
        return _from_bool(h + a == int(match[1]))
    return None


def _settle_goal_range(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if match := re.fullmatch(r"(?:RANGE_)?(\d+)_(\d+)", selection):
        return _from_bool(int(match[1]) <= h + a <= int(match[2]))
    return None


def _settle_team_exact_goals(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if match := re.fullmatch(r"(HOME|AWAY)_(3_PLUS|\d+)", selection):
        goals = h if match[1] == "HOME" else a
        return _from_bool(goals >= 3 if match[2] == "3_PLUS" else goals == int(match[2]))
    return None


def _settle_excluded_total_goals(selection: str, h: int, a: int) -> SettlementOutcome | None:
    total = h + a
    if selection in {"NOT_5_PLUS", "5_PLUS"}:
        return _from_bool(total < 5)
    if match := re.fullmatch(r"(?:NOT_)?([0-4])", selection):
        return _from_bool(total != int(match[1]))
    return None


def _settle_excluded_team_goals(
    team: str, selection: str, h: int, a: int
) -> SettlementOutcome | None:
    goals = h if team == "HOME" else a
    if selection in {"NOT_3_PLUS", "3_PLUS"}:
        return _from_bool(goals < 3)
    if match := re.fullmatch(r"(?:NOT_)?([0-2])", selection):
        return _from_bool(goals != int(match[1]))
    return None


def _settle_excluded_home_goals(selection: str, h: int, a: int) -> SettlementOutcome | None:
    return _settle_excluded_team_goals("HOME", selection, h, a)


def _settle_excluded_away_goals(selection: str, h: int, a: int) -> SettlementOutcome | None:
    return _settle_excluded_team_goals("AWAY", selection, h, a)


def _settle_team_goal_range(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if match := re.fullmatch(r"(HOME|AWAY)_(\d+)_(\d+)", selection):
        goals = h if match[1] == "HOME" else a
        return _from_bool(int(match[2]) <= goals <= int(match[3]))
    return None


def _settle_ah(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if match := re.fullmatch(r"(HOME|AWAY)_([+-]?\d+_\d+)", selection):
        return _settle_asian_handicap(h, a, match[1], _parse_line(match[2]))
    return None


def _settle_eh(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if match := re.fullmatch(r"(HOME|DRAW|AWAY)_([+-]?\d+)", selection):
        adj_h = h + int(match[2])
        res = {"HOME": adj_h > a, "DRAW": adj_h == a, "AWAY": adj_h < a}
        return _from_bool(res[match[1]])
    return None


def _settle_winning_margin(selection: str, h: int, a: int) -> SettlementOutcome | None:
    if selection == "DRAW":
        return _from_bool(h == a)
    if selection == "HOME_4_PLUS":
        return _from_bool(h - a >= 4)
    if selection == "AWAY_4_PLUS":
        return _from_bool(a - h >= 4)
    if match := re.fullmatch(r"(HOME|AWAY)_(?:BY_)?(\d+)", selection):
        diff = (h - a) if match[1] == "HOME" else (a - h)
        return _from_bool(diff == int(match[2]))
    return None


_PARAMETRIC_HANDLERS: dict[str, Callable[[str, int, int], SettlementOutcome | None]] = {
    "CORRECT_SCORE": _settle_correct_score,
    "TOTAL_GOALS": _settle_total_goals,
    "TEAM_GOALS": _settle_team_goals,
    "EXACT_TOTAL_GOALS": _settle_exact_goals,
    "EXCLUDED_TOTAL_GOALS": _settle_excluded_total_goals,
    "EXCLUDED_HOME_GOALS": _settle_excluded_home_goals,
    "EXCLUDED_AWAY_GOALS": _settle_excluded_away_goals,
    "GOAL_RANGE": _settle_goal_range,
    "TEAM_EXACT_GOALS": _settle_team_exact_goals,
    "TEAM_GOAL_RANGE": _settle_team_goal_range,
    "ASIAN_GOAL_HANDICAP": _settle_ah,
    "EUROPEAN_GOAL_HANDICAP": _settle_eh,
    "WINNING_MARGIN": _settle_winning_margin,
}


def _result_matches(side: str, h: int, a: int) -> bool:
    return (h > a) if side == "HOME" else (h == a) if side == "DRAW" else (a > h)


def _dc_matches(dc: str, h: int, a: int) -> bool:
    return (
        (h >= a)
        if dc == "HOME_OR_DRAW"
        else (a >= h)
        if dc in {"DRAW_OR_AWAY", "AWAY_OR_DRAW"}
        else (h != a)
    )


def _settle_combined(
    market_id: str,
    selection: str,
    h: int,
    a: int,
) -> SettlementOutcome | None:
    both = h > 0 and a > 0
    if market_id == "RESULT_BTTS" and (
        match := re.fullmatch(r"(HOME|DRAW|AWAY)_(YES|NO)", selection)
    ):
        return _from_bool(
            _result_matches(match[1], h, a) and (both if match[2] == "YES" else not both)
        )
    if market_id == "RESULT_OR_BTTS" and (
        match := re.fullmatch(r"(HOME|DRAW|AWAY)_(YES|NO)", selection)
    ):
        return _from_bool(
            _result_matches(match[1], h, a) or (both if match[2] == "YES" else not both)
        )
    if market_id == "DOUBLE_CHANCE_BTTS" and (
        match := re.fullmatch(
            r"(HOME_OR_DRAW|DRAW_OR_AWAY|AWAY_OR_DRAW|HOME_OR_AWAY)_(YES|NO)", selection
        )
    ):
        return _from_bool(_dc_matches(match[1], h, a) and (both if match[2] == "YES" else not both))
    if market_id == "RESULT_GOALS" and (
        match := re.fullmatch(r"(HOME|DRAW|AWAY)_(OVER|UNDER)_(\d+_\d+)", selection)
    ):
        line = _parse_line(match[3])
        goals_ok = (h + a > line) if match[2] == "OVER" else (h + a < line)
        return _from_bool(_result_matches(match[1], h, a) and goals_ok)
    if market_id == "RESULT_OR_GOALS" and (
        match := re.fullmatch(r"(HOME|DRAW|AWAY)_(OVER|UNDER)", selection)
    ):
        goals_ok = (h + a > 2.5) if match[2] == "OVER" else (h + a < 2.5)
        return _from_bool(_result_matches(match[1], h, a) or goals_ok)
    if market_id == "DOUBLE_CHANCE_GOALS" and (
        match := re.fullmatch(
            r"(HOME_OR_DRAW|DRAW_OR_AWAY|AWAY_OR_DRAW|HOME_OR_AWAY)_(OVER|UNDER)_(\d+_\d+)",
            selection,
        )
    ):
        line = _parse_line(match[3])
        goals_ok = (h + a > line) if match[2] == "OVER" else (h + a < line)
        return _from_bool(_dc_matches(match[1], h, a) and goals_ok)
    if market_id == "GOALS_BTTS" and (
        match := re.fullmatch(r"(OVER|UNDER)_(\d+_\d+)_(YES|NO)", selection)
    ):
        line = _parse_line(match[2])
        goals_ok = (h + a > line) if match[1] == "OVER" else (h + a < line)
        return _from_bool(goals_ok and (both if match[3] == "YES" else not both))
    return None


def _settle_period_market(
    market_id: str,
    selection: str,
    data: MatchSettlementData,
    period: str,
) -> SettlementOutcome:
    halves = _period_goals(data)
    if halves is None:
        return _pending("HALF_TIME_SCORE_UNAVAILABLE", period)
    ht_h, ht_a, sh_h, sh_a = halves

    if market_id in {"FIRST_HALF_TOTALS", "SECOND_HALF_TOTALS"}:
        if match := re.fullmatch(r"(OVER|UNDER)_(\d+_\d+)", selection):
            total = (ht_h + ht_a) if market_id == "FIRST_HALF_TOTALS" else (sh_h + sh_a)
            return _settle_asian_total(total, match[1], _parse_line(match[2]), period)
        return _pending("UNSUPPORTED_MARKET", period)

    if market_id == "HT_FT":
        if match := re.fullmatch(r"(HOME|DRAW|AWAY)_(HOME|DRAW|AWAY)", selection):
            ht_res = "HOME" if ht_h > ht_a else "AWAY" if ht_a > ht_h else "DRAW"
            ft_h, ft_a = data.home_goals or 0, data.away_goals or 0
            ft_res = "HOME" if ft_h > ft_a else "AWAY" if ft_a > ft_h else "DRAW"
            return _from_bool(ht_res == match[1] and ft_res == match[2], period)
        return _pending("UNSUPPORTED_MARKET", period)

    both_ht, both_sh = ht_h > 0 and ht_a > 0, sh_h > 0 and sh_a > 0
    ht_tot, sh_tot = ht_h + ht_a, sh_h + sh_a
    tables: dict[str, dict[str, bool]] = {
        "FIRST_HALF_RESULT": {
            "HOME_WIN": ht_h > ht_a,
            "DRAW": ht_h == ht_a,
            "AWAY_WIN": ht_a > ht_h,
        },
        "SECOND_HALF_RESULT": {
            "HOME_WIN": sh_h > sh_a,
            "DRAW": sh_h == sh_a,
            "AWAY_WIN": sh_a > sh_h,
        },
        "FIRST_HALF_BTTS": {"BTTS_YES": both_ht, "BTTS_NO": not both_ht},
        "SECOND_HALF_BTTS": {"BTTS_YES": both_sh, "BTTS_NO": not both_sh},
        "WIN_EITHER_HALF": {
            "HOME": (ht_h > ht_a) or (sh_h > sh_a),
            "AWAY": (ht_a > ht_h) or (sh_a > sh_h),
        },
        "WIN_BOTH_HALVES": {
            "HOME": (ht_h > ht_a) and (sh_h > sh_a),
            "AWAY": (ht_a > ht_h) and (sh_a > sh_h),
        },
        "SCORE_BOTH_HALVES": {
            "HOME_YES": ht_h > 0 and sh_h > 0,
            "HOME_NO": not (ht_h > 0 and sh_h > 0),
            "AWAY_YES": ht_a > 0 and sh_a > 0,
            "AWAY_NO": not (ht_a > 0 and sh_a > 0),
        },
        "HIGHEST_SCORING_HALF": {
            "FIRST_HALF": ht_tot > sh_tot,
            "SECOND_HALF": sh_tot > ht_tot,
            "TIE": ht_tot == sh_tot,
        },
    }
    table = tables.get(market_id)
    if table is None or selection not in table:
        return _pending("UNSUPPORTED_MARKET", period)
    return _from_bool(table[selection], period)


def _settle_count_pair(
    market_id: str,
    selection: str,
    home_val: int,
    away_val: int,
    period: str,
    prefix: str,
) -> SettlementOutcome:
    if market_id == f"{prefix}_TOTAL" and (
        match := re.fullmatch(r"(OVER|UNDER)_(\d+_\d+)", selection)
    ):
        return _settle_asian_total(home_val + away_val, match[1], _parse_line(match[2]), period)
    if market_id == f"{prefix}_TEAM" and (
        match := re.fullmatch(r"(HOME|AWAY)_(OVER|UNDER)_(\d+_\d+)", selection)
    ):
        val = home_val if match[1] == "HOME" else away_val
        return _settle_asian_total(val, match[2], _parse_line(match[3]), period)
    if market_id == f"{prefix}_HANDICAP" and (
        match := re.fullmatch(r"(HOME|AWAY)_([+-]?\d+_\d+)", selection)
    ):
        return _settle_asian_handicap(home_val, away_val, match[1], _parse_line(match[2]), period)
    return _pending("UNSUPPORTED_MARKET", period)


def _settle_corner_market(
    market_id: str,
    selection: str,
    data: MatchSettlementData,
    period: str,
) -> SettlementOutcome:
    if data.home_corners is None or data.away_corners is None:
        return _pending("STATISTIC_DATA_UNAVAILABLE", period)
    hc, ac = data.home_corners, data.away_corners
    if market_id == "CORNER_1X2":
        table = {"HOME": hc > ac, "DRAW": hc == ac, "AWAY": ac > hc}
        if selection in table:
            return _from_bool(table[selection], period)
        return _pending("UNSUPPORTED_MARKET", period)
    return _settle_count_pair(market_id, selection, hc, ac, period, "CORNERS")


def _settle_card_market(
    market_id: str,
    selection: str,
    data: MatchSettlementData,
    period: str,
) -> SettlementOutcome:
    if market_id == "YELLOW_CARDS":
        if data.home_yellow_cards is None or data.away_yellow_cards is None:
            return _pending("STATISTIC_DATA_UNAVAILABLE", period)
        if match := re.fullmatch(r"(OVER|UNDER)_(\d+_\d+)", selection):
            return _settle_asian_total(
                data.home_yellow_cards + data.away_yellow_cards,
                match[1],
                _parse_line(match[2]),
                period,
            )
        return _pending("UNSUPPORTED_MARKET", period)
    if market_id == "RED_CARDS":
        if data.home_red_cards is None or data.away_red_cards is None:
            return _pending("STATISTIC_DATA_UNAVAILABLE", period)
        total_red = data.home_red_cards + data.away_red_cards
        if selection in {"YES", "NO"}:
            return _from_bool(total_red > 0 if selection == "YES" else total_red == 0, period)
        return _pending("UNSUPPORTED_MARKET", period)
    if (
        data.home_yellow_cards is None
        or data.away_yellow_cards is None
        or data.home_red_cards is None
        or data.away_red_cards is None
    ):
        return _pending("STATISTIC_DATA_UNAVAILABLE", period)
    hc = data.home_yellow_cards + data.home_red_cards
    ac = data.away_yellow_cards + data.away_red_cards
    return _settle_count_pair(market_id, selection, hc, ac, period, "CARDS")


def _pre_score_blocker(
    market_id: str, data: MatchSettlementData, period: str
) -> SettlementOutcome | None:
    if data.fixture_status in _VOID_STATUSES:
        return _void("MATCH_VOID", period)
    if (
        market_id not in _PROJECTION_REGULATION_MARKETS
        and (get_market_spec(market_id) is None or market_id == "UNMAPPED")
    ):
        return _pending("UNSUPPORTED_MARKET", period)
    if market_id in _EVENT_OR_PLAYER_MARKETS:
        return _pending("EVENT_DATA_UNAVAILABLE", period)
    if market_id in _TEAM_STAT_MARKETS:
        return _pending("STATISTIC_DATA_UNAVAILABLE", period)
    if data.fixture_status != "FINISHED":
        return _pending("MATCH_NOT_FINISHED", period)
    return None


def _normalize_market_selection(market_id: str, selection: str) -> tuple[str, str]:
    if line_match := _TOTAL_GOALS_LINE_RE.fullmatch(market_id):
        sel_upper = selection.strip().upper()
        if sel_upper in {"OVER", "UNDER"}:
            return "TOTAL_GOALS", f"TOTAL_{sel_upper}_{line_match[1]}"
    return market_id, selection


def settle_market(
    market_id: str,
    selection: str,
    data: MatchSettlementData,
) -> SettlementOutcome:
    """Settle a canonical market and selection against verified match data."""
    market_id, selection = _normalize_market_selection(market_id, selection)
    spec = get_market_spec(market_id)
    period = spec.period.value if spec is not None else "REGULATION_90"

    if blocked := _pre_score_blocker(market_id, data, period):
        return blocked
    if market_id in _STAT_MARKETS:
        if market_id.startswith("CORNER"):
            return _settle_corner_market(market_id, selection, data, period)
        return _settle_card_market(market_id, selection, data, period)
    if data.home_goals is None or data.away_goals is None or data.score_basis != "REGULATION_90":
        return _pending("QUALIFIED_SCORE_UNAVAILABLE", period)
    if market_id in _PERIOD_MARKETS:
        return _settle_period_market(market_id, selection, data, period)

    sel = selection.strip().upper()
    if basic := _settle_regulation_basic(market_id, sel, data.home_goals, data.away_goals):
        return basic
    if (handler := _PARAMETRIC_HANDLERS.get(market_id)) and (
        outcome := handler(sel, data.home_goals, data.away_goals)
    ):
        return outcome
    if combined := _settle_combined(market_id, sel, data.home_goals, data.away_goals):
        return combined

    return _pending("UNSUPPORTED_MARKET", period)
