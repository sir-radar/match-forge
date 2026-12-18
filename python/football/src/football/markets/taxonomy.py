"""Canonical football betting market taxonomy.

This module is the single authoritative definition of football betting markets
across MatchForge: canonical market IDs, categories, applicable periods,
selections, required match data, settlement semantics (void, push, half
settlement), and recognized aliases.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class MarketCategory(StrEnum):
    MATCH_RESULT = "MATCH_RESULT"
    DRAW_NO_BET = "DRAW_NO_BET"
    GOALS = "GOALS"
    HALVES = "HALVES"
    HANDICAP = "HANDICAP"
    CORNERS = "CORNERS"
    CARDS = "CARDS"
    COMBINED = "COMBINED"
    GOAL_TIMING = "GOAL_TIMING"
    TEAM_STATISTICS = "TEAM_STATISTICS"
    PLAYERS = "PLAYERS"


class MarketPeriod(StrEnum):
    REGULATION_90 = "REGULATION_90"
    FIRST_HALF = "FIRST_HALF"
    SECOND_HALF = "SECOND_HALF"
    EITHER_HALF = "EITHER_HALF"
    BOTH_HALVES = "BOTH_HALVES"
    HT_FT = "HT_FT"


class RequiredData(StrEnum):
    REGULATION_SCORE = "REGULATION_SCORE"
    HALF_TIME_SCORE = "HALF_TIME_SCORE"
    CORNERS_FULL_MATCH = "CORNERS_FULL_MATCH"
    CORNERS_PERIOD = "CORNERS_PERIOD"
    CORNER_EVENTS = "CORNER_EVENTS"
    CARDS_FULL_MATCH = "CARDS_FULL_MATCH"
    YELLOW_CARDS_FULL_MATCH = "YELLOW_CARDS_FULL_MATCH"
    RED_CARDS_FULL_MATCH = "RED_CARDS_FULL_MATCH"
    GOAL_EVENTS = "GOAL_EVENTS"
    CARD_EVENTS = "CARD_EVENTS"
    TEAM_STATISTICS = "TEAM_STATISTICS"
    PLAYER_EVENTS = "PLAYER_EVENTS"


@dataclass(frozen=True, slots=True)
class MarketSpec:
    """Authoritative definition for a single canonical football betting market."""

    market_id: str
    display_name: str
    category: MarketCategory
    period: MarketPeriod
    selections: tuple[str, ...]
    required_data: tuple[RequiredData, ...]
    settlement_summary: str
    supports_void: bool = False
    supports_push: bool = False
    supports_half_settlement: bool = False
    extra_time_included: bool = False
    penalties_included: bool = False
    external_recognition_supported: bool = True
    external_settlement_supported: bool = False
    aliases: tuple[str, ...] = ()
    provider_aliases: MappingProxyType[str, tuple[str, ...]] = MappingProxyType({})


def _spec(
    market_id: str,
    display_name: str,
    category: MarketCategory,
    period: MarketPeriod,
    selections: tuple[str, ...],
    required_data: tuple[RequiredData, ...],
    settlement_summary: str,
    *,
    supports_void: bool = False,
    supports_push: bool = False,
    supports_half_settlement: bool = False,
    external_recognition_supported: bool = True,
    external_settlement_supported: bool = False,
    aliases: tuple[str, ...] = (),
    provider_aliases: dict[str, tuple[str, ...]] | None = None,
) -> MarketSpec:
    return MarketSpec(
        market_id=market_id,
        display_name=display_name,
        category=category,
        period=period,
        selections=selections,
        required_data=required_data,
        settlement_summary=settlement_summary,
        supports_void=supports_void,
        supports_push=supports_push,
        supports_half_settlement=supports_half_settlement,
        extra_time_included=False,
        penalties_included=False,
        external_recognition_supported=external_recognition_supported,
        external_settlement_supported=external_settlement_supported,
        aliases=aliases,
        provider_aliases=MappingProxyType(provider_aliases or {}),
    )


MARKET_SPECS: tuple[MarketSpec, ...] = (
    # --- A. Match Result Markets ---
    _spec(
        "RESULT_1X2",
        "Match Result (1X2)",
        MarketCategory.MATCH_RESULT,
        MarketPeriod.REGULATION_90,
        ("HOME_WIN", "DRAW", "AWAY_WIN"),
        (RequiredData.REGULATION_SCORE,),
        "Compare regulation 90m home and away goals.",
        external_settlement_supported=True,
        aliases=(
            "1",
            "X",
            "2",
            "1X2",
            "FT 1",
            "FT X",
            "FT 2",
            "Home",
            "Draw",
            "Away",
            "Home Win",
            "Away Win",
        ),
        provider_aliases={"r2bet": ("Home(1)", "Draw(X)", "Away(2)")},
    ),
    _spec(
        "DOUBLE_CHANCE",
        "Double Chance",
        MarketCategory.MATCH_RESULT,
        MarketPeriod.REGULATION_90,
        ("HOME_OR_DRAW", "DRAW_OR_AWAY", "HOME_OR_AWAY"),
        (RequiredData.REGULATION_SCORE,),
        "Union of two regulation 90m match result outcomes.",
        external_settlement_supported=True,
        aliases=(
            "1X",
            "X2",
            "12",
            "Home or Draw",
            "Away or Draw",
            "Home or Away",
            "Either Team Wins",
        ),
        provider_aliases={
            "r2bet": ("Home Win or Draw(1X)", "Away Win or Draw(X2)", "Home or Away(12)")
        },
    ),
    _spec(
        "FIRST_HALF_RESULT",
        "First-Half Result (HT 1X2)",
        MarketCategory.MATCH_RESULT,
        MarketPeriod.FIRST_HALF,
        ("HOME_WIN", "DRAW", "AWAY_WIN"),
        (RequiredData.HALF_TIME_SCORE,),
        "Compare directly qualified first-half home and away goals.",
        external_settlement_supported=True,
        aliases=("HT 1", "HT X", "HT 2", "HT 1X2", "1H 1", "1H X", "1H 2", "Half-Time Result"),
    ),
    _spec(
        "SECOND_HALF_RESULT",
        "Second-Half Result (2H 1X2)",
        MarketCategory.MATCH_RESULT,
        MarketPeriod.SECOND_HALF,
        ("HOME_WIN", "DRAW", "AWAY_WIN"),
        (RequiredData.REGULATION_SCORE, RequiredData.HALF_TIME_SCORE),
        "Compare second-half goals (full-time minus half-time goals; never cumulative FT).",
        external_settlement_supported=True,
        aliases=("2H 1", "2H X", "2H 2", "SH 1", "SH X", "SH 2", "Second-Half Result"),
    ),
    # --- B. Draw No Bet Markets ---
    _spec(
        "DRAW_NO_BET",
        "Draw No Bet",
        MarketCategory.DRAW_NO_BET,
        MarketPeriod.REGULATION_90,
        ("HOME", "AWAY"),
        (RequiredData.REGULATION_SCORE,),
        "Selected team wins on victory, loses on defeat, and voids (refunds) on a draw.",
        supports_void=True,
        supports_push=True,
        external_settlement_supported=True,
        aliases=(
            "DNB",
            "DNB(1)",
            "DNB(2)",
            "DNB 1",
            "DNB 2",
            "Home Draw No Bet",
            "Away Draw No Bet",
            "Home DNB",
            "Away DNB",
        ),
    ),
    _spec(
        "HOME_NO_BET",
        "Home No Bet",
        MarketCategory.DRAW_NO_BET,
        MarketPeriod.REGULATION_90,
        ("DRAW", "AWAY", "DRAW_OR_AWAY"),
        (RequiredData.REGULATION_SCORE,),
        "Void when home wins; otherwise settled on draw/away.",
        supports_void=True,
        external_settlement_supported=True,
        aliases=("HNB", "Home No Bet"),
    ),
    _spec(
        "AWAY_NO_BET",
        "Away No Bet",
        MarketCategory.DRAW_NO_BET,
        MarketPeriod.REGULATION_90,
        ("HOME", "DRAW", "HOME_OR_DRAW"),
        (RequiredData.REGULATION_SCORE,),
        "Void when away wins; otherwise settled on home/draw.",
        supports_void=True,
        external_settlement_supported=True,
        aliases=("ANB", "Away No Bet"),
    ),
    # --- C. Goals & Both Teams To Score ---
    _spec(
        "BTTS",
        "Both Teams to Score (BTTS)",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("BTTS_YES", "BTTS_NO"),
        (RequiredData.REGULATION_SCORE,),
        "BTTS_YES wins when both teams score >= 1 goal; BTTS_NO wins when either team scores 0.",
        external_settlement_supported=True,
        aliases=(
            "GG",
            "NG",
            "BTTS",
            "GG/BTTS",
            "No BTTS",
            "BTTS Yes",
            "BTTS No",
            "Both Teams to Score",
            "Both Teams to Score Yes",
            "Both Teams to Score No",
        ),
    ),
    _spec(
        "TOTAL_GOALS",
        "Total Goals Over/Under",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("TOTAL_OVER_<line>", "TOTAL_UNDER_<line>"),
        (RequiredData.REGULATION_SCORE,),
        (
            "Sum of regulation goals vs line; supports half, whole (push/void), "
            "and quarter (half-win/half-loss) lines."
        ),
        supports_void=True,
        supports_push=True,
        supports_half_settlement=True,
        external_settlement_supported=True,
        aliases=(
            "Over 0.5",
            "Under 0.5",
            "Over 1.5",
            "Under 1.5",
            "OV1.5",
            "Over 2.5",
            "Under 2.5",
            "OV2.5",
            "O2.5",
            "+2.5",
            "-2.5",
            "Over 3.5",
            "Under 3.5",
            "UN3.5",
            "Over 4.5",
            "Under 4.5",
            "O2.5,3",
        ),
    ),
    _spec(
        "TEAM_GOALS",
        "Team Total Goals Over/Under",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("HOME_OVER_<line>", "HOME_UNDER_<line>", "AWAY_OVER_<line>", "AWAY_UNDER_<line>"),
        (RequiredData.REGULATION_SCORE,),
        "Named team's regulation goals compared against the explicit line.",
        supports_void=True,
        supports_push=True,
        supports_half_settlement=True,
        external_settlement_supported=True,
        aliases=(
            "Home Over",
            "Home Under",
            "Away Over",
            "Away Under",
            "Home Team Total",
            "Away Team Total",
        ),
    ),
    _spec(
        "FIRST_HALF_TOTALS",
        "First-Half Total Goals",
        MarketCategory.GOALS,
        MarketPeriod.FIRST_HALF,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.HALF_TIME_SCORE,),
        "Sum of first-half goals compared against the explicit line.",
        supports_void=True,
        supports_push=True,
        supports_half_settlement=True,
        external_settlement_supported=True,
        aliases=("1H Over", "1H Under", "HT Over", "HT Under", "First Half Over/Under"),
    ),
    _spec(
        "SECOND_HALF_TOTALS",
        "Second-Half Total Goals",
        MarketCategory.GOALS,
        MarketPeriod.SECOND_HALF,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.REGULATION_SCORE, RequiredData.HALF_TIME_SCORE),
        "Sum of second-half goals (FT - HT) compared against the explicit line.",
        supports_void=True,
        supports_push=True,
        supports_half_settlement=True,
        external_settlement_supported=True,
        aliases=("2H Over", "2H Under", "SH Over", "SH Under", "Second Half Over/Under"),
    ),
    _spec(
        "ODD_EVEN_GOALS",
        "Odd/Even Total Goals",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("ODD", "EVEN"),
        (RequiredData.REGULATION_SCORE,),
        "Parity of total regulation goals; zero is even.",
        external_settlement_supported=True,
        aliases=("Odd Goals", "Even Goals", "Total Goals Odd", "Total Goals Even", "Odd/Even"),
    ),
    _spec(
        "EXACT_TOTAL_GOALS",
        "Exact Total Goals",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("EXACT_<n>",),
        (RequiredData.REGULATION_SCORE,),
        "Exact sum of regulation goals equals target count.",
        external_settlement_supported=True,
        aliases=("Exact Goals", "Total Goals Exact"),
    ),
    _spec(
        "EXCLUDED_TOTAL_GOALS",
        "Excluded Number of Goals",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("NOT_0", "NOT_1", "NOT_2", "NOT_3", "NOT_4", "NOT_5_PLUS"),
        (RequiredData.REGULATION_SCORE,),
        "Sum of regulation goals does not equal the excluded goal bucket (5+ groups >= 5).",
        external_settlement_supported=True,
        aliases=(
            "excluded_total_goals",
            "Excluded Number of Goals",
            "Excluded Goals",
            "Excluded Total Goals",
        ),
    ),
    _spec(
        "EXCLUDED_HOME_GOALS",
        "Excluded Number of Goals - Home",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("NOT_0", "NOT_1", "NOT_2", "NOT_3_PLUS"),
        (RequiredData.REGULATION_SCORE,),
        "Home team regulation goals do not equal the excluded goal bucket (3+ groups >= 3).",
        external_settlement_supported=True,
        aliases=(
            "excluded_home_goals",
            "Excluded Number of Goals - Home",
            "Excluded Goals - Home",
            "Excluded Home Goals",
            "Home Excluded Goals",
        ),
    ),
    _spec(
        "EXCLUDED_AWAY_GOALS",
        "Excluded Number of Goals - Away",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("NOT_0", "NOT_1", "NOT_2", "NOT_3_PLUS"),
        (RequiredData.REGULATION_SCORE,),
        "Away team regulation goals do not equal the excluded goal bucket (3+ groups >= 3).",
        external_settlement_supported=True,
        aliases=(
            "excluded_away_goals",
            "Excluded Number of Goals - Away",
            "Excluded Goals - Away",
            "Excluded Away Goals",
            "Away Excluded Goals",
        ),
    ),
    _spec(
        "CORRECT_SCORE",
        "Correct Score",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("SCORE_<home>_<away>",),
        (RequiredData.REGULATION_SCORE,),
        "Exact pair of regulation home and away goals.",
        external_settlement_supported=True,
        aliases=("Exact Score", "CS", "Correct Score"),
    ),
    _spec(
        "GOAL_RANGE",
        "Total Goal Range (Multigoals)",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("RANGE_<min>_<max>",),
        (RequiredData.REGULATION_SCORE,),
        "Sum of regulation goals within inclusive bounds.",
        external_settlement_supported=True,
        aliases=("Multigoals", "Goal Range", "Total Goal Range"),
    ),
    # --- D. Halves & HT/FT Combinations ---
    _spec(
        "WIN_EITHER_HALF",
        "Team to Win Either Half",
        MarketCategory.HALVES,
        MarketPeriod.EITHER_HALF,
        ("HOME", "AWAY"),
        (RequiredData.REGULATION_SCORE, RequiredData.HALF_TIME_SCORE),
        "Selected team wins 1H (HT_H vs HT_A) OR wins 2H (SH_H vs SH_A where SH = FT - HT).",
        external_settlement_supported=True,
        aliases=(
            "HWEH",
            "AWEH",
            "Home Win Either Half",
            "Away Win Either Half",
            "Home Team Win Either Half",
            "Away Team Win Either Half",
        ),
    ),
    _spec(
        "WIN_BOTH_HALVES",
        "Team to Win Both Halves",
        MarketCategory.HALVES,
        MarketPeriod.BOTH_HALVES,
        ("HOME", "AWAY"),
        (RequiredData.REGULATION_SCORE, RequiredData.HALF_TIME_SCORE),
        "Selected team wins 1H AND wins 2H (SH = FT - HT).",
        external_settlement_supported=True,
        aliases=(
            "HWBH",
            "AWBH",
            "Home Win Both Halves",
            "Away Win Both Halves",
            "Home Team to Win Both Halves",
            "Away Team to Win Both Halves",
        ),
    ),
    _spec(
        "HT_FT",
        "Half-Time / Full-Time",
        MarketCategory.HALVES,
        MarketPeriod.HT_FT,
        (
            "HOME_HOME",
            "HOME_DRAW",
            "HOME_AWAY",
            "DRAW_HOME",
            "DRAW_DRAW",
            "DRAW_AWAY",
            "AWAY_HOME",
            "AWAY_DRAW",
            "AWAY_AWAY",
        ),
        (RequiredData.REGULATION_SCORE, RequiredData.HALF_TIME_SCORE),
        "Both half-time result and regulation full-time result must match.",
        external_settlement_supported=True,
        aliases=(
            "HT/FT",
            "Home/Home",
            "Home/Draw",
            "Home/Away",
            "Draw/Home",
            "Draw/Draw",
            "Draw/Away",
            "Away/Home",
            "Away/Draw",
            "Away/Away",
            "1/1",
            "1/X",
            "1/2",
            "X/1",
            "X/X",
            "X/2",
            "2/1",
            "2/X",
            "2/2",
        ),
    ),
    _spec(
        "HIGHEST_SCORING_HALF",
        "Highest Scoring Half",
        MarketCategory.HALVES,
        MarketPeriod.REGULATION_90,
        ("FIRST_HALF", "SECOND_HALF", "TIE"),
        (RequiredData.REGULATION_SCORE, RequiredData.HALF_TIME_SCORE),
        "Compare total goals in 1H vs total goals in 2H (FT - HT).",
        external_settlement_supported=True,
        aliases=("Highest Scoring Half", "Most Goals Half"),
    ),
    _spec(
        "SCORE_BOTH_HALVES",
        "Team to Score in Both Halves",
        MarketCategory.HALVES,
        MarketPeriod.BOTH_HALVES,
        ("HOME_YES", "HOME_NO", "AWAY_YES", "AWAY_NO"),
        (RequiredData.REGULATION_SCORE, RequiredData.HALF_TIME_SCORE),
        "Selected team scores >= 1 goal in 1H AND >= 1 goal in 2H (FT - HT).",
        external_settlement_supported=True,
        aliases=("Home Score Both Halves", "Away Score Both Halves", "Score in Both Halves"),
    ),
    # --- E. Handicap Markets ---
    _spec(
        "ASIAN_GOAL_HANDICAP",
        "Asian Handicap",
        MarketCategory.HANDICAP,
        MarketPeriod.REGULATION_90,
        ("HOME_<line>", "AWAY_<line>"),
        (RequiredData.REGULATION_SCORE,),
        (
            "Goal difference plus Asian handicap; supports push/void on 0 "
            "and half-win/half-loss on quarter lines."
        ),
        supports_void=True,
        supports_push=True,
        supports_half_settlement=True,
        external_settlement_supported=True,
        aliases=("AH", "Asian Handicap", "Goal Line Handicap"),
    ),
    _spec(
        "EUROPEAN_GOAL_HANDICAP",
        "European Handicap (3-Way)",
        MarketCategory.HANDICAP,
        MarketPeriod.REGULATION_90,
        ("HOME_<line>", "DRAW_<line>", "AWAY_<line>"),
        (RequiredData.REGULATION_SCORE,),
        "Three-way result after applying integer goal handicap to home score; no push/void.",
        external_settlement_supported=True,
        aliases=("EH", "European Handicap", "3-Way Handicap"),
    ),
    # --- F. Corners Markets ---
    _spec(
        "CORNERS_TOTAL",
        "Total Corners Over/Under",
        MarketCategory.CORNERS,
        MarketPeriod.REGULATION_90,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.CORNERS_FULL_MATCH,),
        "Sum of qualified full-match corners vs line.",
        supports_void=True,
        supports_push=True,
        external_settlement_supported=True,
        aliases=("Corners Over/Under", "Total Corners", "Corners O/U"),
    ),
    _spec(
        "CORNERS_TEAM",
        "Team Corners Over/Under",
        MarketCategory.CORNERS,
        MarketPeriod.REGULATION_90,
        ("HOME_OVER_<line>", "HOME_UNDER_<line>", "AWAY_OVER_<line>", "AWAY_UNDER_<line>"),
        (RequiredData.CORNERS_FULL_MATCH,),
        "Named team's qualified full-match corners vs line.",
        supports_void=True,
        supports_push=True,
        external_settlement_supported=True,
        aliases=("Home Corners", "Away Corners", "Team Corners"),
    ),
    _spec(
        "CORNERS_FIRST_HALF",
        "First-Half Corners",
        MarketCategory.CORNERS,
        MarketPeriod.FIRST_HALF,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.CORNERS_PERIOD,),
        "Qualified first-half corners vs line.",
        supports_void=True,
        supports_push=True,
        aliases=("1H Corners", "HT Corners", "First Half Corners"),
    ),
    _spec(
        "CORNERS_SECOND_HALF",
        "Second-Half Corners",
        MarketCategory.CORNERS,
        MarketPeriod.SECOND_HALF,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.CORNERS_PERIOD,),
        "Qualified second-half corners vs line.",
        supports_void=True,
        supports_push=True,
        aliases=("2H Corners", "SH Corners", "Second Half Corners"),
    ),
    _spec(
        "CORNERS_HANDICAP",
        "Corner Handicap",
        MarketCategory.CORNERS,
        MarketPeriod.REGULATION_90,
        ("HOME_<line>", "AWAY_<line>"),
        (RequiredData.CORNERS_FULL_MATCH,),
        "Full-match corner difference plus handicap.",
        supports_void=True,
        supports_push=True,
        external_settlement_supported=True,
        aliases=("Corner Handicap", "Corners AH"),
    ),
    _spec(
        "CORNER_1X2",
        "Most Corners (Corner 1X2)",
        MarketCategory.CORNERS,
        MarketPeriod.REGULATION_90,
        ("HOME", "DRAW", "AWAY"),
        (RequiredData.CORNERS_FULL_MATCH,),
        "Compare full-match home vs away corners.",
        external_settlement_supported=True,
        aliases=("Corner 1X2", "Most Corners"),
    ),
    _spec(
        "CORNER_RACE",
        "First / Last / Race Corners",
        MarketCategory.CORNERS,
        MarketPeriod.REGULATION_90,
        ("FIRST_HOME", "FIRST_AWAY", "LAST_HOME", "LAST_AWAY"),
        (RequiredData.CORNER_EVENTS,),
        "Requires ordered corner events.",
        aliases=("First Corner", "Last Corner", "Corner Race"),
    ),
    _spec(
        "CORNERS_RANGE",
        "Exact / Range Corners",
        MarketCategory.CORNERS,
        MarketPeriod.REGULATION_90,
        ("EXACT_<n>", "RANGE_<min>_<max>"),
        (RequiredData.CORNERS_FULL_MATCH,),
        "Exact or ranged full-match corners.",
        external_settlement_supported=True,
        aliases=("Exact Corners", "Corner Range"),
    ),
    # --- G. Cards & Disciplinary Markets ---
    _spec(
        "CARDS_TOTAL",
        "Total Cards Over/Under",
        MarketCategory.CARDS,
        MarketPeriod.REGULATION_90,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.CARDS_FULL_MATCH,),
        "Sum of qualified full-match cards vs line under provider card-counting rules.",
        supports_void=True,
        supports_push=True,
        external_settlement_supported=True,
        aliases=("Total Cards", "Cards Over/Under", "Bookings Over/Under"),
    ),
    _spec(
        "CARDS_TEAM",
        "Team Cards Over/Under",
        MarketCategory.CARDS,
        MarketPeriod.REGULATION_90,
        ("HOME_OVER_<line>", "HOME_UNDER_<line>", "AWAY_OVER_<line>", "AWAY_UNDER_<line>"),
        (RequiredData.CARDS_FULL_MATCH,),
        "Named team's qualified full-match cards vs line.",
        supports_void=True,
        supports_push=True,
        external_settlement_supported=True,
        aliases=("Home Cards", "Away Cards", "Team Cards"),
    ),
    _spec(
        "YELLOW_CARDS",
        "Yellow Cards Over/Under",
        MarketCategory.CARDS,
        MarketPeriod.REGULATION_90,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.YELLOW_CARDS_FULL_MATCH,),
        "Total qualified yellow cards vs line.",
        supports_void=True,
        supports_push=True,
        external_settlement_supported=True,
        aliases=("Yellow Cards", "Total Yellow Cards"),
    ),
    _spec(
        "RED_CARDS",
        "Red Card in Match",
        MarketCategory.CARDS,
        MarketPeriod.REGULATION_90,
        ("YES", "NO"),
        (RequiredData.RED_CARDS_FULL_MATCH,),
        "Whether at least one red card is shown in regulation time.",
        external_settlement_supported=True,
        aliases=("Red Card", "Red Card Yes/No", "Sending Off"),
    ),
    _spec(
        "CARDS_HANDICAP",
        "Card Handicap",
        MarketCategory.CARDS,
        MarketPeriod.REGULATION_90,
        ("HOME_<line>", "AWAY_<line>"),
        (RequiredData.CARDS_FULL_MATCH,),
        "Full-match card difference plus handicap.",
        supports_void=True,
        supports_push=True,
        external_settlement_supported=True,
        aliases=("Card Handicap", "Bookings Handicap"),
    ),
    _spec(
        "FIRST_CARD",
        "First / Last Card",
        MarketCategory.CARDS,
        MarketPeriod.REGULATION_90,
        ("FIRST_HOME", "FIRST_AWAY", "NO_CARD"),
        (RequiredData.CARD_EVENTS,),
        "Requires ordered card events.",
        aliases=("First Card", "Last Card"),
    ),
    _spec(
        "PLAYER_CARDS",
        "Player to be Carded",
        MarketCategory.CARDS,
        MarketPeriod.REGULATION_90,
        ("PLAYER_<id>",),
        (RequiredData.PLAYER_EVENTS, RequiredData.CARD_EVENTS),
        "Requires verified player identity, participation, and card events.",
        aliases=("Player Carded", "Player Yellow Card"),
    ),
    # --- H. Additional Markets ---
    _spec(
        "CLEAN_SHEET",
        "Clean Sheet",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("HOME_YES", "HOME_NO", "AWAY_YES", "AWAY_NO"),
        (RequiredData.REGULATION_SCORE,),
        "Named team's opponent scores 0 regulation goals.",
        external_settlement_supported=True,
        aliases=("Home Clean Sheet", "Away Clean Sheet", "Clean Sheet"),
    ),
    _spec(
        "TEAM_TO_SCORE",
        "Team to Score",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("HOME_YES", "HOME_NO", "AWAY_YES", "AWAY_NO"),
        (RequiredData.REGULATION_SCORE,),
        "Named team scores >= 1 regulation goal.",
        external_settlement_supported=True,
        aliases=("Home to Score", "Away to Score", "Team to Score"),
    ),
    _spec(
        "WIN_TO_NIL",
        "Win to Nil",
        MarketCategory.COMBINED,
        MarketPeriod.REGULATION_90,
        ("HOME", "AWAY"),
        (RequiredData.REGULATION_SCORE,),
        "Named team wins in regulation and opponent scores 0.",
        external_settlement_supported=True,
        aliases=("Home Win to Nil", "Away Win to Nil", "Win to Nil"),
    ),
    _spec(
        "WINNING_MARGIN",
        "Winning Margin",
        MarketCategory.GOALS,
        MarketPeriod.REGULATION_90,
        ("HOME_BY_<n>", "AWAY_BY_<n>", "DRAW"),
        (RequiredData.REGULATION_SCORE,),
        "Signed regulation goal difference.",
        external_settlement_supported=True,
        aliases=("Winning Margin", "Goal Difference"),
    ),
    _spec(
        "RESULT_BTTS",
        "Match Result & BTTS",
        MarketCategory.COMBINED,
        MarketPeriod.REGULATION_90,
        ("HOME_YES", "HOME_NO", "DRAW_YES", "DRAW_NO", "AWAY_YES", "AWAY_NO"),
        (RequiredData.REGULATION_SCORE,),
        "Joint regulation 1X2 result and BTTS outcome.",
        external_settlement_supported=True,
        aliases=("1X2 & BTTS", "Result & BTTS", "1 & BTTS", "2 & BTTS", "1 & GG", "2 & GG"),
    ),
    _spec(
        "RESULT_GOALS",
        "Match Result & Total Goals",
        MarketCategory.COMBINED,
        MarketPeriod.REGULATION_90,
        ("<RESULT>_OVER_<line>", "<RESULT>_UNDER_<line>"),
        (RequiredData.REGULATION_SCORE,),
        "Joint regulation 1X2 result and total goals over/under condition.",
        external_settlement_supported=True,
        aliases=("1X2 & Over/Under", "Result and Total", "1 & Over 2.5", "2 & Over 2.5"),
    ),
    _spec(
        "DOUBLE_CHANCE_BTTS",
        "Double Chance & BTTS",
        MarketCategory.COMBINED,
        MarketPeriod.REGULATION_90,
        ("<DC>_YES", "<DC>_NO"),
        (RequiredData.REGULATION_SCORE,),
        "Joint double chance and BTTS condition.",
        external_settlement_supported=True,
        aliases=("Double Chance & BTTS", "1X & BTTS", "X2 & BTTS", "12 & BTTS"),
    ),
    _spec(
        "DOUBLE_CHANCE_GOALS",
        "Double Chance & Total Goals",
        MarketCategory.COMBINED,
        MarketPeriod.REGULATION_90,
        ("<DC>_OVER_<line>", "<DC>_UNDER_<line>"),
        (RequiredData.REGULATION_SCORE,),
        "Joint double chance and total goals over/under condition.",
        external_settlement_supported=True,
        aliases=("Double Chance & Over/Under", "1X & Over 1.5", "1X & Under 3.5"),
    ),
    _spec(
        "GOALS_BTTS",
        "Total Goals & BTTS",
        MarketCategory.COMBINED,
        MarketPeriod.REGULATION_90,
        ("OVER_<line>_YES", "OVER_<line>_NO", "UNDER_<line>_YES", "UNDER_<line>_NO"),
        (RequiredData.REGULATION_SCORE,),
        "Joint total goals over/under and BTTS condition.",
        external_settlement_supported=True,
        aliases=("Over/Under & BTTS", "Over 2.5 & BTTS"),
    ),
    _spec(
        "FIRST_HALF_BTTS",
        "First-Half BTTS",
        MarketCategory.HALVES,
        MarketPeriod.FIRST_HALF,
        ("BTTS_YES", "BTTS_NO"),
        (RequiredData.HALF_TIME_SCORE,),
        "Both teams score >= 1 goal in the first half.",
        external_settlement_supported=True,
        aliases=("1H BTTS", "HT BTTS", "1H GG", "First Half BTTS"),
    ),
    _spec(
        "SECOND_HALF_BTTS",
        "Second-Half BTTS",
        MarketCategory.HALVES,
        MarketPeriod.SECOND_HALF,
        ("BTTS_YES", "BTTS_NO"),
        (RequiredData.REGULATION_SCORE, RequiredData.HALF_TIME_SCORE),
        "Both teams score >= 1 goal in the second half (FT - HT).",
        external_settlement_supported=True,
        aliases=("2H BTTS", "SH BTTS", "2H GG", "Second Half BTTS"),
    ),
    _spec(
        "FIRST_TEAM_TO_SCORE",
        "First Team to Score",
        MarketCategory.GOAL_TIMING,
        MarketPeriod.REGULATION_90,
        ("HOME", "AWAY", "NO_GOAL"),
        (RequiredData.GOAL_EVENTS,),
        "Team scoring the first regulation goal; requires ordered goal events.",
        aliases=("First Team to Score", "First Goal"),
    ),
    _spec(
        "LAST_TEAM_TO_SCORE",
        "Last Team to Score",
        MarketCategory.GOAL_TIMING,
        MarketPeriod.REGULATION_90,
        ("HOME", "AWAY", "NO_GOAL"),
        (RequiredData.GOAL_EVENTS,),
        "Team scoring the last regulation goal; requires ordered goal events.",
        aliases=("Last Team to Score", "Last Goal"),
    ),
    _spec(
        "NO_GOAL_SCORER",
        "No Goal Scorer",
        MarketCategory.GOAL_TIMING,
        MarketPeriod.REGULATION_90,
        ("NO_GOAL",),
        (RequiredData.REGULATION_SCORE,),
        "Match ends 0-0 in regulation.",
        external_settlement_supported=True,
        aliases=("No Goal Scorer", "No Goal"),
    ),
    _spec(
        "PENALTY_AWARDED",
        "Penalty Awarded",
        MarketCategory.GOAL_TIMING,
        MarketPeriod.REGULATION_90,
        ("YES", "NO"),
        (RequiredData.GOAL_EVENTS,),
        "Whether a penalty kick is awarded in regulation; requires event data.",
        aliases=("Penalty Awarded", "Penalty in Match"),
    ),
    _spec(
        "PLAYER_GOALSCORER",
        "Player Goalscorer",
        MarketCategory.PLAYERS,
        MarketPeriod.REGULATION_90,
        ("ANYTIME_<player>", "FIRST_<player>", "LAST_<player>"),
        (RequiredData.PLAYER_EVENTS, RequiredData.GOAL_EVENTS),
        "Named player scores in regulation (own goals excluded).",
        aliases=("Anytime Goalscorer", "First Goalscorer", "Last Goalscorer"),
    ),
    _spec(
        "PLAYER_ASSISTS",
        "Player Assists",
        MarketCategory.PLAYERS,
        MarketPeriod.REGULATION_90,
        ("ANYTIME_<player>",),
        (RequiredData.PLAYER_EVENTS, RequiredData.GOAL_EVENTS),
        "Named player credited with an assist under bound assist rules.",
        aliases=("Player Assist", "Anytime Assist"),
    ),
    _spec(
        "TEAM_SHOTS",
        "Team Total Shots",
        MarketCategory.TEAM_STATISTICS,
        MarketPeriod.REGULATION_90,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.TEAM_STATISTICS,),
        "Qualified team shots vs line.",
        aliases=("Shots Over/Under", "Team Shots"),
    ),
    _spec(
        "TEAM_SHOTS_ON_TARGET",
        "Team Shots on Target",
        MarketCategory.TEAM_STATISTICS,
        MarketPeriod.REGULATION_90,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.TEAM_STATISTICS,),
        "Qualified team shots on target vs line.",
        aliases=("Shots on Target", "SOT Over/Under"),
    ),
    _spec(
        "TEAM_OFFSIDES",
        "Team Offsides",
        MarketCategory.TEAM_STATISTICS,
        MarketPeriod.REGULATION_90,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.TEAM_STATISTICS,),
        "Qualified offsides vs line.",
        aliases=("Offsides Over/Under", "Total Offsides"),
    ),
    _spec(
        "TEAM_FOULS",
        "Team Fouls",
        MarketCategory.TEAM_STATISTICS,
        MarketPeriod.REGULATION_90,
        ("OVER_<line>", "UNDER_<line>"),
        (RequiredData.TEAM_STATISTICS,),
        "Qualified fouls committed vs line.",
        aliases=("Fouls Over/Under", "Total Fouls"),
    ),
)

MARKET_SPEC_BY_ID: MappingProxyType[str, MarketSpec] = MappingProxyType(
    {spec.market_id: spec for spec in MARKET_SPECS}
)

EXTERNAL_RECOGNITION_MARKETS: frozenset[str] = frozenset(
    spec.market_id for spec in MARKET_SPECS if spec.external_recognition_supported
)

EXTERNAL_SETTLEMENT_MARKETS: frozenset[str] = frozenset(
    spec.market_id for spec in MARKET_SPECS if spec.external_settlement_supported
)


def get_market_spec(market_id: str) -> MarketSpec | None:
    """Return the canonical MarketSpec for a market_id, if registered."""
    return MARKET_SPEC_BY_ID.get(market_id)


def market_aliases_map() -> dict[str, tuple[str, ...]]:
    """Return all canonical aliases indexed by market_id."""
    return {spec.market_id: spec.aliases for spec in MARKET_SPECS if spec.aliases}


def markets_by_category(category: str) -> tuple[MarketSpec, ...]:
    """Return all MarketSpec entries belonging to the given category."""
    return tuple(spec for spec in MARKET_SPECS if spec.category == category)
