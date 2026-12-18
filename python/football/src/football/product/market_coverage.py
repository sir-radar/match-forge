"""Bookmaker-recognisable football markets mapped onto MatchForge's own owners.

This is a coverage inventory, not a second catalogue. Each entry names the
familiar market, then points at the owner that decides it:

* ``projection``: a ``market_projection`` market computed from the published
  full-time score distribution;
* ``catalogue``: a ``market_catalogue`` statistical target (with its own data
  requirements and readiness diagnostics);
* ``status``: the existing ``MarketStatus`` that explains why MatchForge
  publishes no probability yet.

Sportsbook equivalence is never assumed. SportyBet and other books may settle a
similarly named market differently (period, void rules, grouping), so every
entry stays ``UNVERIFIED`` for equivalence until a rule-by-rule comparison is
recorded.
"""

from __future__ import annotations

from dataclasses import dataclass

from football.forecasting.market_catalogue import market_catalogue
from football.forecasting.market_projection import score_markets
from football.product.market_capabilities import MarketStatus

TAXONOMY_VERSION = "market-coverage-v1"

# Families follow the audit headings A–L.
FAMILIES = {
    "A": "Full-time result",
    "B": "Total and team goals",
    "C": "Correct scores and goal differences",
    "D": "Combined result and goal markets",
    "E": "Match periods",
    "F": "Goal timing and sequence",
    "G": "Corners",
    "H": "Cards and discipline",
    "I": "Team match statistics",
    "J": "Player markets",
    "K": "Extra time, knockout and live",
    "L": "Same-game combinations",
}

# Why a family has no probability, in plain language for the public view.
REASONS = {
    "PERIOD_MODEL": (
        "This market needs verified half-time scores and a model of how goals split "
        "between halves. MatchForge does not divide full-time expected goals in half."
    ),
    "SEQUENCE_MODEL": (
        "This market depends on the order and timing of events. A final-score "
        "forecast cannot tell which goal came first or when."
    ),
    "CORNER_MODEL": "Corner predictions are not yet available: no corner model is approved.",
    "CARD_MODEL": (
        "Card predictions need verified card events and an agreed counting rule "
        "before any model can be approved."
    ),
    "TEAM_STAT_MODEL": (
        "This statistic needs qualified historical data and its own approved count model."
    ),
    "PLAYER_MODEL": (
        "Player markets need verified player identity, expected minutes and "
        "player-level history. Not enough qualified player data exists."
    ),
    "KNOCKOUT_MODEL": (
        "MatchForge forecasts regulation time only. Extra time, penalties and "
        "qualification need separate models."
    ),
    "LIVE_MODEL": (
        "In-play markets need a live match-state model. MatchForge publishes pre-match "
        "forecasts only."
    ),
    "CROSS_FAMILY_JOINT": (
        "Combining goals with corners, cards or players needs a model of how they "
        "depend on each other. MatchForge will not multiply separate forecasts."
    ),
    "GROUPING_UNVERIFIED": (
        "The bookmaker's exact selection groups are not verified, so MatchForge cannot "
        "state which scores each selection contains."
    ),
}


@dataclass(frozen=True, slots=True)
class CoverageEntry:
    key: str
    label: str
    family: str
    scope: str
    aliases: tuple[str, ...] = ()
    projection: str | None = None
    catalogue: str | None = None
    status: MarketStatus | None = None
    reason: str | None = None
    priority: int = 0  # 1 = next research candidate; 0 = available now; higher = later

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "label": self.label,
            "aliases": list(self.aliases),
            "family": self.family,
            "family_label": FAMILIES[self.family],
            "scope": self.scope,
            "projection": self.projection,
            "catalogue": self.catalogue,
            "status": "PROJECTED_FROM_SCORE_DISTRIBUTION"
            if self.projection
            else self.status.value
            if self.status
            else None,
            "reason_code": self.reason,
            "reason": REASONS.get(self.reason or ""),
            "sportsbook_equivalence": "UNVERIFIED",
            "priority": self.priority,
        }


def _projected(
    key: str, label: str, family: str, projection: str, *aliases: str, catalogue: str | None = None
) -> CoverageEntry:
    return CoverageEntry(
        key, label, family, "REGULATION_90", aliases, projection, catalogue or projection
    )


def _blocked(
    key: str,
    label: str,
    family: str,
    status: MarketStatus,
    reason: str,
    priority: int,
    *aliases: str,
    catalogue: str | None = None,
    scope: str = "REGULATION_90",
) -> CoverageEntry:
    return CoverageEntry(
        key, label, family, scope, aliases, None, catalogue, status, reason, priority
    )


R, D, P, S = (
    MarketStatus.RESEARCH_REQUIRED,
    MarketStatus.DATA_COLLECTION_REQUIRED,
    MarketStatus.INSUFFICIENT_PLAYER_DATA,
    MarketStatus.SEMANTIC_MISMATCH,
)

COVERAGE: tuple[CoverageEntry, ...] = (
    # A. Full-time result
    _projected(
        "1X2", "Match result", "A", "RESULT_1X2", "Full time result", "3-way", "Home/Draw/Away"
    ),
    _projected("DOUBLE_CHANCE", "Double chance", "A", "DOUBLE_CHANCE", "1X", "X2", "12"),
    _projected("DRAW_NO_BET", "Draw no bet", "A", "DRAW_NO_BET", "DNB"),
    _projected("HOME_NO_BET", "Home no bet", "A", "HOME_NO_BET"),
    _projected("AWAY_NO_BET", "Away no bet", "A", "AWAY_NO_BET"),
    _projected(
        "EUROPEAN_HANDICAP",
        "European handicap",
        "A",
        "EUROPEAN_GOAL_HANDICAP",
        "3-way handicap",
        "Handicap",
    ),
    _projected(
        "ASIAN_HANDICAP", "Asian handicap", "A", "ASIAN_GOAL_HANDICAP", "AH", "Goal line handicap"
    ),
    _projected("WINNING_MARGIN", "Winning margin", "A", "WINNING_MARGIN"),
    _projected("WIN_TO_NIL", "Win to nil", "A", "WIN_TO_NIL", "Home win to nil", "Away win to nil"),
    _blocked("ONE_UP", "1UP (early payout at one-goal lead)", "A", R, "SEQUENCE_MODEL", 6, "1UP"),
    _blocked("TWO_UP", "2UP (early payout at two-goal lead)", "A", R, "SEQUENCE_MODEL", 6, "2UP"),
    _blocked(
        "NEVER_DOWN", "Never behind", "A", R, "SEQUENCE_MODEL", 6, "Win from behind", "Comeback"
    ),
    _blocked(
        "TO_QUALIFY",
        "To qualify / advance",
        "A",
        R,
        "KNOCKOUT_MODEL",
        7,
        "To advance",
        scope="TIE_RESOLUTION",
    ),
    # B. Total and team goals
    _projected("OVER_UNDER", "Over/Under", "B", "TOTAL_GOALS", "Total goals", "O/U", "Goal line"),
    _projected("EXACT_GOALS", "Exact goals", "B", "EXACT_TOTAL_GOALS", "Total goals exact"),
    _projected(
        "EXCLUDED_TOTAL_GOALS",
        "Excluded Number of Goals",
        "B",
        "EXCLUDED_TOTAL_GOALS",
        "excluded_total_goals",
        "Excluded Goals",
        "Excluded Total Goals",
    ),
    _projected(
        "EXCLUDED_HOME_GOALS",
        "Excluded Number of Goals - Home",
        "B",
        "EXCLUDED_HOME_GOALS",
        "excluded_home_goals",
        "Excluded Goals - Home",
        "Excluded Home Goals",
    ),
    _projected(
        "EXCLUDED_AWAY_GOALS",
        "Excluded Number of Goals - Away",
        "B",
        "EXCLUDED_AWAY_GOALS",
        "excluded_away_goals",
        "Excluded Goals - Away",
        "Excluded Away Goals",
    ),
    _projected("MULTIGOALS", "Multigoals", "B", "GOAL_RANGE", "Total goal range", "Goal range"),
    _projected("TEAM_OVER_UNDER", "Home/Away over/under", "B", "TEAM_GOALS", "Team total"),
    _projected("TEAM_EXACT_GOALS", "Home/Away exact goals", "B", "TEAM_EXACT_GOALS"),
    _projected(
        "TEAM_MULTIGOALS", "Home/Away multigoals", "B", "TEAM_GOAL_RANGE", "Team goal range"
    ),
    _projected("ODD_EVEN", "Odd/Even goals", "B", "ODD_EVEN_GOALS"),
    _projected("CLEAN_SHEET", "Clean sheet", "B", "CLEAN_SHEET"),
    _projected(
        "TEAM_TO_SCORE", "Team to score", "B", "TEAM_TO_SCORE", "Home to score", "Away to score"
    ),
    _projected("BTTS", "Both teams to score", "B", "BTTS", "GG/NG", "Goal/No goal"),
    _projected(
        "SCORING_TEAMS", "Only home / only away / both / neither to score", "B", "SCORING_TEAMS"
    ),
    _blocked(
        "FIRST_TEAM_TO_SCORE", "First team to score", "B", R, "SEQUENCE_MODEL", 6, "First goal"
    ),
    _blocked("LAST_TEAM_TO_SCORE", "Last team to score", "B", R, "SEQUENCE_MODEL", 6, "Last goal"),
    # C. Correct scores
    _projected(
        "CORRECT_SCORE", "Correct score", "C", "CORRECT_SCORE", "Exact score", "Any other score"
    ),
    _projected("GOAL_DIFFERENCE", "Goal difference", "C", "WINNING_MARGIN", "Draw scorelines"),
    _blocked("MULTISCORES", "Multiscores", "C", S, "GROUPING_UNVERIFIED", 2, "Score groups"),
    # D. Combined result and goals (single score distribution)
    _projected("RESULT_TOTAL", "1X2 & Over/Under", "D", "RESULT_GOALS", "Result and total"),
    _projected("RESULT_BTTS", "1X2 & GG/NG", "D", "RESULT_BTTS", "Result and both teams to score"),
    _projected("DOUBLE_CHANCE_TOTAL", "Double chance & Over/Under", "D", "DOUBLE_CHANCE_GOALS"),
    _projected("DOUBLE_CHANCE_BTTS", "Double chance & GG/NG", "D", "DOUBLE_CHANCE_BTTS"),
    _projected("TOTAL_BTTS", "Over/Under & GG/NG", "D", "GOALS_BTTS"),
    _projected("RESULT_OR_TOTAL", "1X2 or Over/Under", "D", "RESULT_OR_GOALS"),
    _projected("RESULT_OR_BTTS", "1X2 or GG/NG", "D", "RESULT_OR_BTTS"),
    _blocked("RESULT_EXACT_GOALS", "1X2 & exact goals", "D", S, "GROUPING_UNVERIFIED", 2),
    # E. Periods
    _blocked(
        "HT_1X2",
        "First-half result",
        "E",
        D,
        "PERIOD_MODEL",
        1,
        "Half-time 1X2",
        catalogue="FIRST_HALF_RESULT",
        scope="FIRST_HALF",
    ),
    _blocked(
        "SH_1X2",
        "Second-half result",
        "E",
        D,
        "PERIOD_MODEL",
        1,
        catalogue="SECOND_HALF_RESULT",
        scope="SECOND_HALF",
    ),
    _blocked("HT_FT", "Half-time/Full-time", "E", D, "PERIOD_MODEL", 1, "HT/FT", catalogue="HT_FT"),
    _blocked(
        "HT_DOUBLE_CHANCE",
        "First/second-half double chance",
        "E",
        D,
        "PERIOD_MODEL",
        1,
        scope="FIRST_HALF",
    ),
    _blocked(
        "HT_TOTALS",
        "First/second-half over/under",
        "E",
        D,
        "PERIOD_MODEL",
        1,
        catalogue="FIRST_HALF_TOTALS",
        scope="FIRST_HALF",
    ),
    _blocked(
        "HT_TEAM_GOALS",
        "First/second-half team goals",
        "E",
        D,
        "PERIOD_MODEL",
        1,
        scope="FIRST_HALF",
    ),
    _blocked(
        "HT_BTTS",
        "First/second-half GG/NG",
        "E",
        D,
        "PERIOD_MODEL",
        1,
        catalogue="FIRST_HALF_BTTS",
        scope="FIRST_HALF",
    ),
    _blocked("SCORE_BOTH_HALVES", "Team to score in both halves", "E", D, "PERIOD_MODEL", 1),
    _blocked("WIN_EITHER_HALF", "Team to win either/both halves", "E", D, "PERIOD_MODEL", 1),
    _blocked("BOTH_HALVES_TOTALS", "Both halves over/under", "E", D, "PERIOD_MODEL", 1),
    _blocked(
        "HIGHEST_SCORING_HALF",
        "Highest scoring half",
        "E",
        D,
        "PERIOD_MODEL",
        1,
        catalogue="HIGHEST_SCORING_HALF",
    ),
    _blocked(
        "HT_CORRECT_SCORE", "Half-time correct score", "E", D, "PERIOD_MODEL", 1, scope="FIRST_HALF"
    ),
    _blocked(
        "INTERVAL_GOALS",
        "Goals in a time interval",
        "E",
        D,
        "SEQUENCE_MODEL",
        6,
        "10-minute goals",
        catalogue="SCORING_INTERVALS",
    ),
    # F. Timing and sequence
    _blocked("FIRST_GOAL", "First goal / first team to score", "F", R, "SEQUENCE_MODEL", 6),
    _blocked("NEXT_GOAL", "Next goal", "F", R, "LIVE_MODEL", 8, scope="LIVE"),
    _blocked("NTH_GOAL", "Nth goal", "F", R, "SEQUENCE_MODEL", 6),
    _blocked(
        "GOAL_BEFORE_MINUTE", "Goal before/after minute", "F", R, "SEQUENCE_MODEL", 6, "Early goal"
    ),
    _blocked("SCORE_FIRST_AND_WIN", "Team to score first and win", "F", R, "SEQUENCE_MODEL", 6),
    # G. Corners
    _blocked(
        "CORNERS_OU",
        "Total corners over/under",
        "G",
        R,
        "CORNER_MODEL",
        2,
        catalogue="CORNERS_TOTAL",
    ),
    _blocked("TEAM_CORNERS", "Team corners", "G", R, "CORNER_MODEL", 2, catalogue="CORNERS_TEAM"),
    _blocked(
        "CORNER_HANDICAP",
        "Corner handicap",
        "G",
        R,
        "CORNER_MODEL",
        2,
        catalogue="CORNERS_HANDICAP",
    ),
    _blocked("CORNER_1X2", "Corner 1X2 / most corners", "G", R, "CORNER_MODEL", 2),
    _blocked(
        "CORNER_RANGE",
        "Corner range / exact corners",
        "G",
        R,
        "CORNER_MODEL",
        2,
        catalogue="CORNERS_RANGE",
    ),
    _blocked("CORNER_ODD_EVEN", "Odd/even corners", "G", R, "CORNER_MODEL", 2),
    _blocked(
        "HALF_CORNERS",
        "First/second-half corners",
        "G",
        R,
        "CORNER_MODEL",
        2,
        catalogue="CORNERS_FIRST_HALF",
    ),
    _blocked(
        "CORNER_ORDER",
        "First/last/Nth corner and race to X",
        "G",
        R,
        "SEQUENCE_MODEL",
        6,
        catalogue="CORNER_RACE",
    ),
    # H. Cards
    _blocked(
        "TOTAL_CARDS", "Total cards / bookings", "H", D, "CARD_MODEL", 3, catalogue="CARDS_TOTAL"
    ),
    _blocked("TEAM_CARDS", "Team cards", "H", D, "CARD_MODEL", 3, catalogue="CARDS_TEAM"),
    _blocked("BOOKING_POINTS", "Booking points", "H", D, "CARD_MODEL", 3, catalogue="CARD_POINTS"),
    _blocked("CARD_HANDICAP", "Card handicap", "H", D, "CARD_MODEL", 3, catalogue="CARDS_HANDICAP"),
    _blocked("RED_CARD", "Red card in match", "H", D, "CARD_MODEL", 3, catalogue="RED_CARDS"),
    _blocked("FIRST_CARD", "First/last card", "H", D, "SEQUENCE_MODEL", 6),
    _blocked(
        "PLAYER_CARDED", "Player to be carded", "H", P, "PLAYER_MODEL", 5, catalogue="PLAYER_CARDS"
    ),
    # I. Team statistics
    *(
        _blocked(
            f"TEAM_{name.upper()}",
            f"Team {label}",
            "I",
            D,
            "TEAM_STAT_MODEL",
            4,
            catalogue=f"TEAM_{name.upper()}",
        )
        for name, label in (
            ("shots", "shots"),
            ("shots_on_target", "shots on target"),
            ("fouls", "fouls"),
            ("offsides", "offsides"),
            ("saves", "goalkeeper saves"),
            ("tackles", "tackles"),
            ("throw_ins", "throw-ins"),
            ("goal_kicks", "goal kicks"),
            ("woodwork", "woodwork"),
        )
    ),
    _blocked("TEAM_PASSES", "Team passes", "I", D, "TEAM_STAT_MODEL", 4),
    _blocked("PENALTY_AWARDED", "Penalty awarded", "I", D, "TEAM_STAT_MODEL", 4),
    # J. Players
    _blocked(
        "ANYTIME_SCORER",
        "Anytime goalscorer",
        "J",
        P,
        "PLAYER_MODEL",
        5,
        catalogue="ANYTIME_SCORER",
    ),
    _blocked(
        "FIRST_SCORER", "First/last goalscorer", "J", P, "PLAYER_MODEL", 5, catalogue="FIRST_SCORER"
    ),
    *(
        _blocked(
            f"PLAYER_{name}",
            f"Player {name.lower().replace('_', ' ')}",
            "J",
            P,
            "PLAYER_MODEL",
            5,
            catalogue=f"PLAYER_{name}",
        )
        for name in ("GOALS", "SHOTS", "SHOTS_ON_TARGET", "ASSISTS", "PASSES", "TACKLES", "FOULS")
    ),
    _blocked("PLAYER_OFFSIDES", "Player offsides", "J", P, "PLAYER_MODEL", 5),
    _blocked(
        "GOALKEEPER_SAVES",
        "Goalkeeper saves",
        "J",
        P,
        "PLAYER_MODEL",
        5,
        catalogue="GOALKEEPER_SAVES",
    ),
    # K. Extra time, knockout and live
    _blocked(
        "EXTRA_TIME_RESULT", "Extra-time result", "K", R, "KNOCKOUT_MODEL", 7, scope="EXTRA_TIME"
    ),
    _blocked(
        "PENALTY_SHOOTOUT",
        "Penalty shootout winner",
        "K",
        R,
        "KNOCKOUT_MODEL",
        7,
        scope="PENALTY_SHOOTOUT",
    ),
    _blocked("REMAINING_RESULT", "Rest of match result", "K", R, "LIVE_MODEL", 8, scope="LIVE"),
    _blocked("LIVE_TOTALS", "In-play goals and handicaps", "K", R, "LIVE_MODEL", 8, scope="LIVE"),
    _blocked("NEXT_CORNER_CARD", "Next corner / next card", "K", R, "LIVE_MODEL", 8, scope="LIVE"),
    # L. Same-game combinations
    _blocked(
        "GOALS_CORNERS",
        "Goals & corners",
        "L",
        R,
        "CROSS_FAMILY_JOINT",
        9,
        catalogue="GOALS_CORNERS",
    ),
    _blocked(
        "GOALS_CARDS", "Goals & cards", "L", R, "CROSS_FAMILY_JOINT", 9, catalogue="GOALS_CARDS"
    ),
    _blocked(
        "RESULT_SCORER",
        "Result & goalscorer",
        "L",
        P,
        "CROSS_FAMILY_JOINT",
        9,
        catalogue="TEAM_PLAYER",
    ),
    _blocked(
        "BET_BUILDER", "Bet Builder (any same-game combination)", "L", R, "CROSS_FAMILY_JOINT", 9
    ),
)


def coverage() -> list[dict[str, object]]:
    """The inventory, validated against the projector and the catalogue."""
    projected = {market.market_id for market in score_markets()}
    catalogued = {market.market_id for market in market_catalogue()}
    keys: set[str] = set()
    for entry in COVERAGE:
        if entry.key in keys:
            raise ValueError(f"duplicate coverage key {entry.key}")
        keys.add(entry.key)
        if entry.family not in FAMILIES:
            raise ValueError(f"unknown family for {entry.key}")
        if (entry.projection is None) == (entry.status is None):
            raise ValueError(f"{entry.key} needs exactly one of projection or blocker status")
        if entry.projection and entry.projection not in projected:
            raise ValueError(f"{entry.key} names an unknown projection")
        if entry.catalogue and entry.catalogue not in catalogued:
            raise ValueError(f"{entry.key} names an unknown catalogue market")
        if entry.status is not None and entry.reason not in REASONS:
            raise ValueError(f"{entry.key} needs a public reason")
    return [entry.to_dict() for entry in COVERAGE]


def unavailable_families() -> list[dict[str, object]]:
    """Public summary of families with no published probability, grouped by reason."""
    groups: dict[str, dict[str, object]] = {}
    for entry in COVERAGE:
        if entry.status is None:
            continue
        reason = entry.reason or ""
        group = groups.setdefault(
            reason,
            {
                "reason_code": reason,
                "reason": REASONS[reason],
                "status": entry.status.value,
                "markets": [],
            },
        )
        markets = group["markets"]
        assert isinstance(markets, list)
        markets.append({"key": entry.key, "label": entry.label, "family": FAMILIES[entry.family]})
    return list(groups.values())
