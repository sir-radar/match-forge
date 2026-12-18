"""Reusable deterministic market recognition and normalization engine.

Converts external provider market labels and selections into canonical MatchForge
market IDs and selection keys without loose fuzzy matching. Unknown or ambiguous
inputs are preserved as UNMAPPED with their original evidence.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from football.markets.taxonomy import get_market_spec

_UNICODE_DASHES_RE = re.compile(r"[\u2010-\u2015\u2212]")
_WHITESPACE_RE = re.compile(r"\s+")

_EXACT_ALIASES: dict[str, tuple[str, str, str | None]] = {
    # Match Result (1X2)
    "1": ("RESULT_1X2", "HOME_WIN", "REGULATION_90"),
    "home": ("RESULT_1X2", "HOME_WIN", "REGULATION_90"),
    "home win": ("RESULT_1X2", "HOME_WIN", "REGULATION_90"),
    "home(1)": ("RESULT_1X2", "HOME_WIN", "REGULATION_90"),
    "ft 1": ("RESULT_1X2", "HOME_WIN", "REGULATION_90"),
    "ft home": ("RESULT_1X2", "HOME_WIN", "REGULATION_90"),
    "x": ("RESULT_1X2", "DRAW", "REGULATION_90"),
    "draw": ("RESULT_1X2", "DRAW", "REGULATION_90"),
    "draw(x)": ("RESULT_1X2", "DRAW", "REGULATION_90"),
    "ft x": ("RESULT_1X2", "DRAW", "REGULATION_90"),
    "ft draw": ("RESULT_1X2", "DRAW", "REGULATION_90"),
    "2": ("RESULT_1X2", "AWAY_WIN", "REGULATION_90"),
    "away": ("RESULT_1X2", "AWAY_WIN", "REGULATION_90"),
    "away win": ("RESULT_1X2", "AWAY_WIN", "REGULATION_90"),
    "away(2)": ("RESULT_1X2", "AWAY_WIN", "REGULATION_90"),
    "ft 2": ("RESULT_1X2", "AWAY_WIN", "REGULATION_90"),
    "ft away": ("RESULT_1X2", "AWAY_WIN", "REGULATION_90"),
    # Double Chance
    "1x": ("DOUBLE_CHANCE", "HOME_OR_DRAW", "REGULATION_90"),
    "home or draw": ("DOUBLE_CHANCE", "HOME_OR_DRAW", "REGULATION_90"),
    "home win or draw": ("DOUBLE_CHANCE", "HOME_OR_DRAW", "REGULATION_90"),
    "home win or draw(1x)": ("DOUBLE_CHANCE", "HOME_OR_DRAW", "REGULATION_90"),
    "1x dc": ("DOUBLE_CHANCE", "HOME_OR_DRAW", "REGULATION_90"),
    "x2": ("DOUBLE_CHANCE", "DRAW_OR_AWAY", "REGULATION_90"),
    "away or draw": ("DOUBLE_CHANCE", "DRAW_OR_AWAY", "REGULATION_90"),
    "away win or draw": ("DOUBLE_CHANCE", "DRAW_OR_AWAY", "REGULATION_90"),
    "away win or draw(x2)": ("DOUBLE_CHANCE", "DRAW_OR_AWAY", "REGULATION_90"),
    "x2 dc": ("DOUBLE_CHANCE", "DRAW_OR_AWAY", "REGULATION_90"),
    "12": ("DOUBLE_CHANCE", "HOME_OR_AWAY", "REGULATION_90"),
    "home or away": ("DOUBLE_CHANCE", "HOME_OR_AWAY", "REGULATION_90"),
    "home or away(12)": ("DOUBLE_CHANCE", "HOME_OR_AWAY", "REGULATION_90"),
    "either team wins": ("DOUBLE_CHANCE", "HOME_OR_AWAY", "REGULATION_90"),
    # Half-Time / Second-Half Results
    "ht 1": ("FIRST_HALF_RESULT", "HOME_WIN", "FIRST_HALF"),
    "ht home": ("FIRST_HALF_RESULT", "HOME_WIN", "FIRST_HALF"),
    "1h 1": ("FIRST_HALF_RESULT", "HOME_WIN", "FIRST_HALF"),
    "1h home": ("FIRST_HALF_RESULT", "HOME_WIN", "FIRST_HALF"),
    "ht x": ("FIRST_HALF_RESULT", "DRAW", "FIRST_HALF"),
    "ht draw": ("FIRST_HALF_RESULT", "DRAW", "FIRST_HALF"),
    "1h x": ("FIRST_HALF_RESULT", "DRAW", "FIRST_HALF"),
    "1h draw": ("FIRST_HALF_RESULT", "DRAW", "FIRST_HALF"),
    "ht 2": ("FIRST_HALF_RESULT", "AWAY_WIN", "FIRST_HALF"),
    "ht away": ("FIRST_HALF_RESULT", "AWAY_WIN", "FIRST_HALF"),
    "1h 2": ("FIRST_HALF_RESULT", "AWAY_WIN", "FIRST_HALF"),
    "1h away": ("FIRST_HALF_RESULT", "AWAY_WIN", "FIRST_HALF"),
    "2h 1": ("SECOND_HALF_RESULT", "HOME_WIN", "SECOND_HALF"),
    "2h home": ("SECOND_HALF_RESULT", "HOME_WIN", "SECOND_HALF"),
    "sh 1": ("SECOND_HALF_RESULT", "HOME_WIN", "SECOND_HALF"),
    "sh home": ("SECOND_HALF_RESULT", "HOME_WIN", "SECOND_HALF"),
    "2h x": ("SECOND_HALF_RESULT", "DRAW", "SECOND_HALF"),
    "2h draw": ("SECOND_HALF_RESULT", "DRAW", "SECOND_HALF"),
    "sh x": ("SECOND_HALF_RESULT", "DRAW", "SECOND_HALF"),
    "sh draw": ("SECOND_HALF_RESULT", "DRAW", "SECOND_HALF"),
    "2h 2": ("SECOND_HALF_RESULT", "AWAY_WIN", "SECOND_HALF"),
    "2h away": ("SECOND_HALF_RESULT", "AWAY_WIN", "SECOND_HALF"),
    "sh 2": ("SECOND_HALF_RESULT", "AWAY_WIN", "SECOND_HALF"),
    "sh away": ("SECOND_HALF_RESULT", "AWAY_WIN", "SECOND_HALF"),
    # Draw No Bet
    "dnb(1)": ("DRAW_NO_BET", "HOME", "REGULATION_90"),
    "dnb 1": ("DRAW_NO_BET", "HOME", "REGULATION_90"),
    "dnb1": ("DRAW_NO_BET", "HOME", "REGULATION_90"),
    "home dnb": ("DRAW_NO_BET", "HOME", "REGULATION_90"),
    "home draw no bet": ("DRAW_NO_BET", "HOME", "REGULATION_90"),
    "draw no bet home": ("DRAW_NO_BET", "HOME", "REGULATION_90"),
    "draw no bet 1": ("DRAW_NO_BET", "HOME", "REGULATION_90"),
    "draw no bet (1)": ("DRAW_NO_BET", "HOME", "REGULATION_90"),
    "dnb(2)": ("DRAW_NO_BET", "AWAY", "REGULATION_90"),
    "dnb 2": ("DRAW_NO_BET", "AWAY", "REGULATION_90"),
    "dnb2": ("DRAW_NO_BET", "AWAY", "REGULATION_90"),
    "away dnb": ("DRAW_NO_BET", "AWAY", "REGULATION_90"),
    "away draw no bet": ("DRAW_NO_BET", "AWAY", "REGULATION_90"),
    "draw no bet away": ("DRAW_NO_BET", "AWAY", "REGULATION_90"),
    "draw no bet 2": ("DRAW_NO_BET", "AWAY", "REGULATION_90"),
    "draw no bet (2)": ("DRAW_NO_BET", "AWAY", "REGULATION_90"),
    # BTTS
    "gg": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "btts": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "gg/btts": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "btts yes": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "btts - yes": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "gg yes": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "both teams to score": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "both teams to score yes": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "both teams to score - yes": ("BTTS", "BTTS_YES", "REGULATION_90"),
    "ng": ("BTTS", "BTTS_NO", "REGULATION_90"),
    "no btts": ("BTTS", "BTTS_NO", "REGULATION_90"),
    "btts no": ("BTTS", "BTTS_NO", "REGULATION_90"),
    "btts - no": ("BTTS", "BTTS_NO", "REGULATION_90"),
    "gg no": ("BTTS", "BTTS_NO", "REGULATION_90"),
    "both teams not to score": ("BTTS", "BTTS_NO", "REGULATION_90"),
    "both teams to score no": ("BTTS", "BTTS_NO", "REGULATION_90"),
    "both teams to score - no": ("BTTS", "BTTS_NO", "REGULATION_90"),
    # Period BTTS
    "1h btts": ("FIRST_HALF_BTTS", "BTTS_YES", "FIRST_HALF"),
    "ht btts": ("FIRST_HALF_BTTS", "BTTS_YES", "FIRST_HALF"),
    "btts 1st half": ("FIRST_HALF_BTTS", "BTTS_YES", "FIRST_HALF"),
    "1h gg": ("FIRST_HALF_BTTS", "BTTS_YES", "FIRST_HALF"),
    "1h btts yes": ("FIRST_HALF_BTTS", "BTTS_YES", "FIRST_HALF"),
    "1h ng": ("FIRST_HALF_BTTS", "BTTS_NO", "FIRST_HALF"),
    "1h btts no": ("FIRST_HALF_BTTS", "BTTS_NO", "FIRST_HALF"),
    "no btts 1st half": ("FIRST_HALF_BTTS", "BTTS_NO", "FIRST_HALF"),
    "2h btts": ("SECOND_HALF_BTTS", "BTTS_YES", "SECOND_HALF"),
    "sh btts": ("SECOND_HALF_BTTS", "BTTS_YES", "SECOND_HALF"),
    "btts 2nd half": ("SECOND_HALF_BTTS", "BTTS_YES", "SECOND_HALF"),
    "2h gg": ("SECOND_HALF_BTTS", "BTTS_YES", "SECOND_HALF"),
    "2h btts yes": ("SECOND_HALF_BTTS", "BTTS_YES", "SECOND_HALF"),
    "2h ng": ("SECOND_HALF_BTTS", "BTTS_NO", "SECOND_HALF"),
    "2h btts no": ("SECOND_HALF_BTTS", "BTTS_NO", "SECOND_HALF"),
    "no btts 2nd half": ("SECOND_HALF_BTTS", "BTTS_NO", "SECOND_HALF"),
    # Win Either / Both Halves
    "hweh": ("WIN_EITHER_HALF", "HOME", "EITHER_HALF"),
    "home win either half": ("WIN_EITHER_HALF", "HOME", "EITHER_HALF"),
    "home team win either half": ("WIN_EITHER_HALF", "HOME", "EITHER_HALF"),
    "home to win either half": ("WIN_EITHER_HALF", "HOME", "EITHER_HALF"),
    "aweh": ("WIN_EITHER_HALF", "AWAY", "EITHER_HALF"),
    "away win either half": ("WIN_EITHER_HALF", "AWAY", "EITHER_HALF"),
    "away team win either half": ("WIN_EITHER_HALF", "AWAY", "EITHER_HALF"),
    "away to win either half": ("WIN_EITHER_HALF", "AWAY", "EITHER_HALF"),
    "hwbh": ("WIN_BOTH_HALVES", "HOME", "BOTH_HALVES"),
    "home win both halves": ("WIN_BOTH_HALVES", "HOME", "BOTH_HALVES"),
    "home team to win both halves": ("WIN_BOTH_HALVES", "HOME", "BOTH_HALVES"),
    "home to win both halves": ("WIN_BOTH_HALVES", "HOME", "BOTH_HALVES"),
    "awbh": ("WIN_BOTH_HALVES", "AWAY", "BOTH_HALVES"),
    "away win both halves": ("WIN_BOTH_HALVES", "AWAY", "BOTH_HALVES"),
    "away team to win both halves": ("WIN_BOTH_HALVES", "AWAY", "BOTH_HALVES"),
    "away to win both halves": ("WIN_BOTH_HALVES", "AWAY", "BOTH_HALVES"),
    # Score Both Halves
    "home score both halves": ("SCORE_BOTH_HALVES", "HOME_YES", "BOTH_HALVES"),
    "home to score in both halves": ("SCORE_BOTH_HALVES", "HOME_YES", "BOTH_HALVES"),
    "away score both halves": ("SCORE_BOTH_HALVES", "AWAY_YES", "BOTH_HALVES"),
    "away to score in both halves": ("SCORE_BOTH_HALVES", "AWAY_YES", "BOTH_HALVES"),
    # Odd/Even, Clean Sheet, Team to Score, Win to Nil, No Goal
    "odd": ("ODD_EVEN_GOALS", "ODD", "REGULATION_90"),
    "odd goals": ("ODD_EVEN_GOALS", "ODD", "REGULATION_90"),
    "total goals odd": ("ODD_EVEN_GOALS", "ODD", "REGULATION_90"),
    "even": ("ODD_EVEN_GOALS", "EVEN", "REGULATION_90"),
    "even goals": ("ODD_EVEN_GOALS", "EVEN", "REGULATION_90"),
    "total goals even": ("ODD_EVEN_GOALS", "EVEN", "REGULATION_90"),
    "home clean sheet": ("CLEAN_SHEET", "HOME_YES", "REGULATION_90"),
    "home clean sheet yes": ("CLEAN_SHEET", "HOME_YES", "REGULATION_90"),
    "home clean sheet no": ("CLEAN_SHEET", "HOME_NO", "REGULATION_90"),
    "away clean sheet": ("CLEAN_SHEET", "AWAY_YES", "REGULATION_90"),
    "away clean sheet yes": ("CLEAN_SHEET", "AWAY_YES", "REGULATION_90"),
    "away clean sheet no": ("CLEAN_SHEET", "AWAY_NO", "REGULATION_90"),
    "home to score": ("TEAM_TO_SCORE", "HOME_YES", "REGULATION_90"),
    "home to score yes": ("TEAM_TO_SCORE", "HOME_YES", "REGULATION_90"),
    "home to score no": ("TEAM_TO_SCORE", "HOME_NO", "REGULATION_90"),
    "away to score": ("TEAM_TO_SCORE", "AWAY_YES", "REGULATION_90"),
    "away to score yes": ("TEAM_TO_SCORE", "AWAY_YES", "REGULATION_90"),
    "away to score no": ("TEAM_TO_SCORE", "AWAY_NO", "REGULATION_90"),
    "home win to nil": ("WIN_TO_NIL", "HOME", "REGULATION_90"),
    "away win to nil": ("WIN_TO_NIL", "AWAY", "REGULATION_90"),
    "no goal scorer": ("NO_GOAL_SCORER", "NO_GOAL", "REGULATION_90"),
    "no goal": ("NO_GOAL_SCORER", "NO_GOAL", "REGULATION_90"),
    "red card yes": ("RED_CARDS", "YES", "REGULATION_90"),
    "red card no": ("RED_CARDS", "NO", "REGULATION_90"),
    "most corners home": ("CORNER_1X2", "HOME", "REGULATION_90"),
    "most corners draw": ("CORNER_1X2", "DRAW", "REGULATION_90"),
    "most corners away": ("CORNER_1X2", "AWAY", "REGULATION_90"),
}

_HT_FT_LEG = {
    "1": "HOME",
    "h": "HOME",
    "home": "HOME",
    "x": "DRAW",
    "d": "DRAW",
    "draw": "DRAW",
    "2": "AWAY",
    "a": "AWAY",
    "away": "AWAY",
}

_RESULT_TOKEN = {
    "1": "HOME",
    "home": "HOME",
    "home win": "HOME",
    "x": "DRAW",
    "draw": "DRAW",
    "2": "AWAY",
    "away": "AWAY",
    "away win": "AWAY",
}

_DC_TOKEN = {
    "1x": "HOME_OR_DRAW",
    "x2": "DRAW_OR_AWAY",
    "12": "HOME_OR_AWAY",
}

_CORRECT_SCORE_RE = re.compile(
    r"^(?:(?:cs|exact score|correct score)\s+)?(\d+)\s*[:-]\s*(\d+)$", re.IGNORECASE
)
_SPLIT_LINE_RE = re.compile(
    r"^(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)\s*[,/]\s*(\d+(?:\.\d+)?)(?:\s+goals?)?$",
    re.IGNORECASE,
)
_TOTAL_GOALS_RE = re.compile(
    r"^(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)(?:\s+goals?)?$",
    re.IGNORECASE,
)
_TEAM_GOALS_RE = re.compile(
    r"^(home|away)(?:\s+team)?\s+(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)(?:\s+goals?)?$",
    re.IGNORECASE,
)
_PERIOD_GOALS_RE = re.compile(
    r"^(1h|ht|first half|2h|sh|second half)\s+"
    r"(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)(?:\s+goals?)?$",
    re.IGNORECASE,
)
_HT_FT_RE = re.compile(
    r"^(?:ht/ft\s+)?(home|draw|away|1|x|2|h|d|a)\s*/\s*(home|draw|away|1|x|2|h|d|a)$",
    re.IGNORECASE,
)
_ASIAN_HANDICAP_RE = re.compile(
    r"^(?:(?:ah|asian handicap)\s+)?(home|away|1|2)\s*([+-]\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)
_EUROPEAN_HANDICAP_RE = re.compile(
    r"^(?:eh|european handicap)\s+(home|draw|away|1|x|2)\s*([+-]\d+)$",
    re.IGNORECASE,
)
_CORNERS_TOTAL_RE = re.compile(
    r"^(?:(?:total\s+)?corners?\s+(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)|"
    r"(over|under|ov|un|o|u)\s*(\d+(?:\.\d+)?)\s+corners?)$",
    re.IGNORECASE,
)
_CORNERS_TEAM_RE = re.compile(
    r"^(home|away)\s+corners?\s+(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)
_CARDS_TOTAL_RE = re.compile(
    r"^(?:total\s+)?(?:cards?|bookings?)\s+(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)
_YELLOW_CARDS_RE = re.compile(
    r"^(?:total\s+)?yellow\s+cards?\s+(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)
_CARDS_TEAM_RE = re.compile(
    r"^(home|away)\s+cards?\s+(over|under|ov|un|o|u|\+|-)\s*(\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)
_EXACT_GOALS_RE = re.compile(
    r"^(?:exact\s+goals?|total\s+goals?\s+exact)\s+(\d+)$",
    re.IGNORECASE,
)
_EXCLUDED_TEAM_GOALS_RE = re.compile(
    r"^(?:excluded[_\s]+(?:number\s+of\s+)?goals?\s*[-:]?\s*(home|away)|"
    r"(home|away)\s+excluded\s+(?:number\s+of\s+)?goals?|"
    r"excluded_(home|away)_goals)\s*[-:]?\s*(?:not\s+)?(3\+|3_plus|[0-2])(?:\s+goals?)?$",
    re.IGNORECASE,
)
_EXCLUDED_TOTAL_GOALS_RE = re.compile(
    r"^(?:excluded[_\s]+(?:number\s+of\s+)?goals?|excluded[_\s]+total[_\s]+goals?)"
    r"\s*[-:]?\s*(?:not\s+)?(5\+|5_plus|[0-4])(?:\s+goals?)?$",
    re.IGNORECASE,
)
_COMBINED_RESULT_BTTS_RE = re.compile(
    r"^(1x|x2|12|1|x|2|home|draw|away)\s*(?:&|and|\+)\s*(btts|gg|ng|no btts|btts yes|btts no)$",
    re.IGNORECASE,
)
_COMBINED_RESULT_GOALS_RE = re.compile(
    r"^(1x|x2|12|1|x|2|home|draw|away)\s*(?:&|and|\+)\s*(over|under|ov|un)\s*(\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)
_COMBINED_GOALS_BTTS_RE = re.compile(
    r"^(over|under|ov|un)\s*(\d+(?:\.\d+)?)\s*(?:&|and|\+)\s*"
    r"(btts|gg|ng|no btts|btts yes|btts no)$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class MarketInterpretation:
    """Canonical result of interpreting an external market/selection label."""

    recognized: bool
    market_id: str
    selection: str
    original_text: str
    period: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    provider_code: str | None = None
    matched_rule: str | None = None
    unknown_reason: str | None = None

    def as_pair(self) -> tuple[str, str] | None:
        return (self.market_id, self.selection) if self.recognized else None


def normalize_market_text(value: str) -> str:
    """Deterministically normalize whitespace, unicode dashes, and case."""
    cleaned = _UNICODE_DASHES_RE.sub("-", value.strip())
    return _WHITESPACE_RE.sub(" ", cleaned).casefold()


def _direction(token: str) -> str:
    return "OVER" if token.casefold() in {"over", "ov", "o", "+"} else "UNDER"


def _line_key(line: float) -> str:
    text = f"{line:g}"
    if "." not in text:
        text = f"{int(line)}_0"
    return text.replace(".", "_")


def _accepted(
    market_id: str,
    selection: str,
    original_text: str,
    *,
    period: str | None = None,
    parameters: dict[str, Any] | None = None,
    provider_code: str | None = None,
    matched_rule: str,
) -> MarketInterpretation:
    spec = get_market_spec(market_id)
    resolved_period = period or (spec.period.value if spec is not None else None)
    return MarketInterpretation(
        recognized=True,
        market_id=market_id,
        selection=selection,
        original_text=original_text,
        period=resolved_period,
        parameters=parameters or {},
        provider_code=provider_code,
        matched_rule=matched_rule,
        unknown_reason=None,
    )


def _parse_goal_markets(
    normalized: str,
    original: str,
    provider_code: str | None,
) -> MarketInterpretation | None:
    if match := _CORRECT_SCORE_RE.fullmatch(normalized):
        h, a = int(match[1]), int(match[2])
        return _accepted(
            "CORRECT_SCORE",
            f"SCORE_{h}_{a}",
            original,
            parameters={"home_goals": h, "away_goals": a},
            provider_code=provider_code,
            matched_rule="parametric:correct_score",
        )
    if match := _SPLIT_LINE_RE.fullmatch(normalized):
        direction = _direction(match[1])
        first, second = float(match[2]), float(match[3])
        if abs(second - first - 0.5) <= 1e-6:
            line = (first + second) / 2.0
            return _accepted(
                "TOTAL_GOALS",
                f"TOTAL_{direction}_{_line_key(line)}",
                original,
                parameters={"line": line, "direction": direction},
                provider_code=provider_code,
                matched_rule="parametric:asian_split_total_goals",
            )
    if match := _TOTAL_GOALS_RE.fullmatch(normalized):
        direction = _direction(match[1])
        line = float(match[2])
        if line >= 0 and (line * 4).is_integer():
            return _accepted(
                "TOTAL_GOALS",
                f"TOTAL_{direction}_{_line_key(line)}",
                original,
                parameters={"line": line, "direction": direction},
                provider_code=provider_code,
                matched_rule="parametric:total_goals",
            )
    if match := _TEAM_GOALS_RE.fullmatch(normalized):
        team = match[1].upper()
        direction = _direction(match[2])
        line = float(match[3])
        if line >= 0 and (line * 4).is_integer():
            return _accepted(
                "TEAM_GOALS",
                f"{team}_{direction}_{_line_key(line)}",
                original,
                parameters={"team": team, "line": line, "direction": direction},
                provider_code=provider_code,
                matched_rule="parametric:team_goals",
            )
    if match := _EXACT_GOALS_RE.fullmatch(normalized):
        goals = int(match[1])
        return _accepted(
            "EXACT_TOTAL_GOALS",
            f"EXACT_{goals}",
            original,
            parameters={"goals": goals},
            provider_code=provider_code,
            matched_rule="parametric:exact_goals",
        )
    if match := _EXCLUDED_TEAM_GOALS_RE.fullmatch(normalized):
        team = (match[1] or match[2] or match[3]).upper()
        raw_bucket = match[4].lower()
        selection = "NOT_3_PLUS" if raw_bucket in {"3+", "3_plus"} else f"NOT_{int(raw_bucket)}"
        market_id = "EXCLUDED_HOME_GOALS" if team == "HOME" else "EXCLUDED_AWAY_GOALS"
        return _accepted(
            market_id,
            selection,
            original,
            parameters={"goals": raw_bucket, "team": team},
            provider_code=provider_code,
            matched_rule="parametric:excluded_team_goals",
        )
    if match := _EXCLUDED_TOTAL_GOALS_RE.fullmatch(normalized):
        raw_bucket = match[1].lower()
        selection = "NOT_5_PLUS" if raw_bucket in {"5+", "5_plus"} else f"NOT_{int(raw_bucket)}"
        return _accepted(
            "EXCLUDED_TOTAL_GOALS",
            selection,
            original,
            parameters={"goals": raw_bucket},
            provider_code=provider_code,
            matched_rule="parametric:excluded_total_goals",
        )
    return None


def _parse_period_and_handicap(
    normalized: str,
    original: str,
    provider_code: str | None,
) -> MarketInterpretation | None:
    if match := _PERIOD_GOALS_RE.fullmatch(normalized):
        p_raw = match[1].casefold()
        market_id = (
            "FIRST_HALF_TOTALS" if p_raw in {"1h", "ht", "first half"} else "SECOND_HALF_TOTALS"
        )
        direction = _direction(match[2])
        line = float(match[3])
        if line >= 0 and (line * 4).is_integer():
            return _accepted(
                market_id,
                f"{direction}_{_line_key(line)}",
                original,
                parameters={"line": line, "direction": direction},
                provider_code=provider_code,
                matched_rule="parametric:period_goals",
            )
    if match := _HT_FT_RE.fullmatch(normalized):
        first_leg = _HT_FT_LEG[match[1].casefold()]
        second_leg = _HT_FT_LEG[match[2].casefold()]
        return _accepted(
            "HT_FT",
            f"{first_leg}_{second_leg}",
            original,
            parameters={"ht": first_leg, "ft": second_leg},
            provider_code=provider_code,
            matched_rule="parametric:ht_ft",
        )
    if match := _ASIAN_HANDICAP_RE.fullmatch(normalized):
        side = "HOME" if match[1].casefold() in {"home", "1"} else "AWAY"
        line = float(match[2])
        if (line * 4).is_integer():
            sign = "+" if line > 0 else ""
            return _accepted(
                "ASIAN_GOAL_HANDICAP",
                f"{side}_{sign}{_line_key(line)}",
                original,
                parameters={"team": side, "handicap": line},
                provider_code=provider_code,
                matched_rule="parametric:asian_handicap",
            )
    if match := _EUROPEAN_HANDICAP_RE.fullmatch(normalized):
        raw_side = match[1].casefold()
        side = (
            "HOME" if raw_side in {"home", "1"} else "AWAY" if raw_side in {"away", "2"} else "DRAW"
        )
        line_int = int(match[2])
        sign = "+" if line_int > 0 else ""
        return _accepted(
            "EUROPEAN_GOAL_HANDICAP",
            f"{side}_{sign}{line_int}",
            original,
            parameters={"selection": side, "handicap": line_int},
            provider_code=provider_code,
            matched_rule="parametric:european_handicap",
        )
    return None


def _parse_stat_markets(
    normalized: str,
    original: str,
    provider_code: str | None,
) -> MarketInterpretation | None:
    for pattern, market_id, rule, has_team in (
        (_CORNERS_TOTAL_RE, "CORNERS_TOTAL", "parametric:corners_total", False),
        (_CORNERS_TEAM_RE, "CORNERS_TEAM", "parametric:corners_team", True),
        (_YELLOW_CARDS_RE, "YELLOW_CARDS", "parametric:yellow_cards", False),
        (_CARDS_TOTAL_RE, "CARDS_TOTAL", "parametric:cards_total", False),
        (_CARDS_TEAM_RE, "CARDS_TEAM", "parametric:cards_team", True),
    ):
        if match := pattern.fullmatch(normalized):
            if has_team:
                team = match[1].upper()
                direction = _direction(match[2])
                line = float(match[3])
                return _accepted(
                    market_id,
                    f"{team}_{direction}_{_line_key(line)}",
                    original,
                    parameters={"team": team, "line": line, "direction": direction},
                    provider_code=provider_code,
                    matched_rule=rule,
                )
            direction = _direction(match[1] or (match[3] if pattern is _CORNERS_TOTAL_RE else ""))
            line = float(match[2] or (match[4] if pattern is _CORNERS_TOTAL_RE else "0"))
            return _accepted(
                market_id,
                f"{direction}_{_line_key(line)}",
                original,
                parameters={"line": line, "direction": direction},
                provider_code=provider_code,
                matched_rule=rule,
            )
    return None


def _parse_combined_markets(
    normalized: str,
    original: str,
    provider_code: str | None,
) -> MarketInterpretation | None:
    if match := _COMBINED_RESULT_BTTS_RE.fullmatch(normalized):
        head = match[1].casefold()
        btts_sel = "NO" if match[2].casefold() in {"ng", "no btts", "btts no"} else "YES"
        if head in _DC_TOKEN:
            return _accepted(
                "DOUBLE_CHANCE_BTTS",
                f"{_DC_TOKEN[head]}_{btts_sel}",
                original,
                provider_code=provider_code,
                matched_rule="parametric:dc_btts",
            )
        return _accepted(
            "RESULT_BTTS",
            f"{_RESULT_TOKEN[head]}_{btts_sel}",
            original,
            provider_code=provider_code,
            matched_rule="parametric:result_btts",
        )
    if match := _COMBINED_RESULT_GOALS_RE.fullmatch(normalized):
        head = match[1].casefold()
        direction = _direction(match[2])
        line = float(match[3])
        if head in _DC_TOKEN:
            return _accepted(
                "DOUBLE_CHANCE_GOALS",
                f"{_DC_TOKEN[head]}_{direction}_{_line_key(line)}",
                original,
                provider_code=provider_code,
                matched_rule="parametric:dc_goals",
            )
        return _accepted(
            "RESULT_GOALS",
            f"{_RESULT_TOKEN[head]}_{direction}_{_line_key(line)}",
            original,
            provider_code=provider_code,
            matched_rule="parametric:result_goals",
        )
    if match := _COMBINED_GOALS_BTTS_RE.fullmatch(normalized):
        direction = _direction(match[1])
        line = float(match[2])
        btts_sel = "NO" if match[3].casefold() in {"ng", "no btts", "btts no"} else "YES"
        return _accepted(
            "GOALS_BTTS",
            f"{direction}_{_line_key(line)}_{btts_sel}",
            original,
            provider_code=provider_code,
            matched_rule="parametric:goals_btts",
        )
    return None


def _interpret_parametric(
    normalized: str,
    original: str,
    provider_code: str | None,
) -> MarketInterpretation | None:
    for parser in (
        _parse_goal_markets,
        _parse_period_and_handicap,
        _parse_stat_markets,
        _parse_combined_markets,
    ):
        if result := parser(normalized, original, provider_code):
            return result
    return None


def _interpret_provider_hint(
    normalized: str,
    original: str,
    provider_code: str | None,
    market_hint: str | None,
) -> MarketInterpretation | None:
    if market_hint == "BTTS":
        if normalized in {"yes", "y"}:
            return _accepted(
                "BTTS",
                "BTTS_YES",
                original,
                provider_code=provider_code,
                matched_rule="hint:btts_yes",
            )
        if normalized in {"no", "n"}:
            return _accepted(
                "BTTS",
                "BTTS_NO",
                original,
                provider_code=provider_code,
                matched_rule="hint:btts_no",
            )
    if provider_code == "soccervital" or market_hint == "TOTAL_GOALS":
        if normalized == "o":
            return _accepted(
                "TOTAL_GOALS",
                "TOTAL_OVER_2_5",
                original,
                parameters={"line": 2.5, "direction": "OVER"},
                provider_code=provider_code,
                matched_rule="hint:soccervital_over_2_5",
            )
        if normalized == "u":
            return _accepted(
                "TOTAL_GOALS",
                "TOTAL_UNDER_2_5",
                original,
                parameters={"line": 2.5, "direction": "UNDER"},
                provider_code=provider_code,
                matched_rule="hint:soccervital_under_2_5",
            )
    return None


def interpret_market(
    raw_text: str,
    *,
    provider_code: str | None = None,
    market_hint: str | None = None,
    alias_overrides: Mapping[str, tuple[str, str]] | None = None,
) -> MarketInterpretation:
    """Interpret an external market/selection string using the central authority."""
    original = raw_text.strip()
    if not original:
        return MarketInterpretation(
            recognized=False,
            market_id="UNMAPPED",
            selection="",
            original_text=raw_text,
            provider_code=provider_code,
            unknown_reason="EMPTY_INPUT",
        )

    normalized = normalize_market_text(original)

    if alias_overrides:
        override_key = f"{provider_code}:{normalized}" if provider_code else normalized
        override = alias_overrides.get(override_key) or alias_overrides.get(normalized)
        if override is not None:
            return _accepted(
                override[0],
                override[1],
                original,
                provider_code=provider_code,
                matched_rule="override",
            )

    if normalized in _EXACT_ALIASES:
        market_id, selection, period = _EXACT_ALIASES[normalized]
        return _accepted(
            market_id,
            selection,
            original,
            period=period,
            provider_code=provider_code,
            matched_rule="exact_alias",
        )

    if parametric := _interpret_parametric(normalized, original, provider_code):
        return parametric

    if hinted := _interpret_provider_hint(normalized, original, provider_code, market_hint):
        return hinted

    return MarketInterpretation(
        recognized=False,
        market_id="UNMAPPED",
        selection=original,
        original_text=original,
        provider_code=provider_code,
        unknown_reason="UNRECOGNIZED_LABEL",
    )


def map_external_market(
    value: str,
    *,
    provider_code: str | None = None,
    market_hint: str | None = None,
    alias_overrides: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[str, str] | None:
    """Return canonical (market_id, selection) or None if unmapped."""
    return interpret_market(
        value,
        provider_code=provider_code,
        market_hint=market_hint,
        alias_overrides=alias_overrides,
    ).as_pair()
