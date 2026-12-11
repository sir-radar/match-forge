"""Pure MVP product rules shared by ingestion jobs and tests."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from football.contracts.source import canonical_json_bytes

if TYPE_CHECKING:
    from football.forecasting.pitchapi_v3 import TransferableParametersV1

PRODUCT_NAMESPACE = UUID("4944b082-913a-4b04-9c42-76374ff3d840")
MODEL_ARTIFACT_PATH = Path("docs/evaluation/pitchapi-v3-models/pitchapi-v3-reference-artifact.json")
MODEL_LABEL = "MVP_FORECAST"
MINIMUM_HISTORY_MATCHES = 10
SCORE_MATRIX_VERSION = "compact-buckets-v2"


class ForecastAvailability(StrEnum):
    AVAILABLE = "FORECAST_AVAILABLE"
    NOT_ENOUGH_HISTORY = "NOT_ENOUGH_HISTORY"
    INCOMPLETE = "SOURCE_DATA_INCOMPLETE"
    TEMPORARILY_UNAVAILABLE = "TEMPORARILY_UNAVAILABLE"


class Agreement(StrEnum):
    AGREES = "AGREES"
    WEAK_SUPPORT = "WEAK_SUPPORT"
    DISAGREES = "DISAGREES"
    UNABLE_TO_EVALUATE = "UNABLE_TO_EVALUATE"


class LeagueRating(StrEnum):
    UNRATED = "UNRATED"
    WATCH = "WATCH"
    GOOD = "GOOD"
    STRONG = "STRONG"


@dataclass(frozen=True, slots=True)
class FinishedMatch:
    fixture_id: UUID
    kickoff_at: datetime
    home_team_id: UUID
    away_team_id: UUID
    home_goals: int
    away_goals: int
    home_xg: float | None = None
    away_xg: float | None = None


@dataclass(frozen=True, slots=True)
class ProductForecast:
    expected_home_goals: float
    expected_away_goals: float
    home_probability: float
    draw_probability: float
    away_probability: float
    score_matrix: tuple[dict[str, int | float | str], ...]
    home_goal_distribution: tuple[float, ...]
    away_goal_distribution: tuple[float, ...]
    total_goal_distribution: tuple[float, ...]
    btts_yes: float
    home_clean_sheet: float
    away_clean_sheet: float
    score_matrix_version: str = SCORE_MATRIX_VERSION


def stable_id(kind: str, *parts: object) -> UUID:
    normalized = "|".join(_normalize_identity_part(str(part)) for part in parts)
    return uuid5(PRODUCT_NAMESPACE, f"{kind}|{normalized}")


MIN_NAME_TOKEN = 4


# Letters NFKD does not decompose into a base letter plus accents (UNIVERSAL_NAME_FOLD_V1).
# Without them "Sønderjyske" folds to "s nderjyske" and never meets "Sonderjyske".
TRANSLITERATION = str.maketrans(
    {"æ": "ae", "ø": "o", "œ": "oe", "ß": "ss", "ł": "l", "đ": "d", "ð": "d", "þ": "th",
     "ı": "i", "ħ": "h", "ŧ": "t", "ŋ": "n", "ĸ": "k", "ſ": "s"}
)  # fmt: skip
# Letters a provider may spell out with a trailing "e" (Soenderjyske, Muenchen, Koeln).
_SPELLED_OUT = re.compile(r"(?<=[a-z])([aou])e")
_GENERIC_SHORT_TOKENS = frozenset(
    {
        "the",
        "and",
        "for",
        "del",
        "los",
        "las",
        "dos",
        "das",
        "van",
        "von",
        "der",
        "den",
        "ter",
        "ten",
        "san",
        "sao",
        "new",
        "old",
        "pro",
        "red",
        "afc",
        "cfc",
        "fsc",
        "vfb",
        "vfl",
        "ssv",
        "bsc",
        "hnk",
        "hsk",
        "ofk",
        "pfc",
        "rsc",
        "u19",
        "u20",
        "u21",
        "u23",
        "res",
        "fem",
        "sub",
        "iii",
    }
)


def fold(text: str) -> str:
    """Casefolded text with accents removed and Latin letters transliterated; letters
    of other scripts are kept. The one name fold every name comparison shares."""
    decomposed = unicodedata.normalize("NFKD", text.casefold().translate(TRANSLITERATION))
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def _normalize_transliteration_token(token: str) -> str:
    """Normalize common transliteration and plural endings for token comparison."""
    value = _SPELLED_OUT.sub(r"\1", token)
    if len(value) >= 5 and (
        value.endswith("ah") or (value.endswith("s") and not value.endswith("ss"))
    ):
        value = value[:-1]
    return value


def _spelling_variants(name: str) -> set[str]:
    """The name, and transliteration/umlaut variants for equivalence comparison."""
    umlaut = _SPELLED_OUT.sub(r"\1", name)
    arabic = re.sub(r"\bel\b", "al", name)
    arabic = re.sub(r"([a-z]{3,})ah\b", r"\1a", arabic)
    return {name, umlaut, arabic, _SPELLED_OUT.sub(r"\1", arabic)}


def _distinctive_tokens(name: str) -> set[str]:
    tokens: set[str] = set()
    for word in name.split():
        if len(word) >= MIN_NAME_TOKEN or (len(word) == 3 and word not in _GENERIC_SHORT_TOKENS):
            tokens.add(_normalize_transliteration_token(word))
    return tokens


def _token_matches(left: str, right: str) -> bool:
    if left == right:
        return True
    return min(len(left), len(right)) >= 5 and (left.startswith(right) or right.startswith(left))


def similar_names(left: set[str], right: set[str]) -> bool:
    """Equal normalized names or aliases, or one name's distinctive words inside the
    other's, handling umlaut spelling, Arabic El/Al/-ah, plural -s, and stem prefixes.
    Only a reason to look closer: schedules and occurrence evidence decide."""
    left = {variant for name in left for variant in _spelling_variants(name)}
    right = {variant for name in right for variant in _spelling_variants(name)}
    if left & right:
        return True
    for a in left:
        tokens_a = _distinctive_tokens(a)
        if not tokens_a:
            continue
        for b in right:
            tokens_b = _distinctive_tokens(b)
            if not tokens_b:
                continue
            short, long = (
                (tokens_a, tokens_b) if len(tokens_a) <= len(tokens_b) else (tokens_b, tokens_a)
            )
            if all(any(_token_matches(w, other) for other in long) for w in short):
                return True
    return False


_WOMEN_TEAM = re.compile(
    r"\b(w|women|womens|ladies|feminin[oa]?|femenin[oa]?|frauen|damen|dames)\b"
)
_YOUTH_TEAM = re.compile(r"\bu ?(1[3-9]|2[0-3])\b|\b(youth|juniors?|juvenil)\b")
_RESERVE_TEAM = re.compile(r"\b(b|c|ii|iii|reserves?|jong)\b")


def team_category(name: str) -> frozenset[str]:
    """Women's, youth and reserve markers a team name carries."""
    text = re.sub(r"[^a-z0-9]+", " ", name.casefold())
    return frozenset(
        marker
        for marker, pattern in (
            ("women", _WOMEN_TEAM),
            ("youth", _YOUTH_TEAM),
            ("reserve", _RESERVE_TEAM),
        )
        if pattern.search(text)
    )


_TRAILING_COUNTRY_TAG = re.compile(r"\s*\(([a-z]{3})\)\s*$")
_PROTECTED_TEAM_TAGS = frozenset({"u19", "u20", "u21", "u23", "res", "fem"})


def normalize_team_name(value: str) -> str:
    ascii_value = fold(value)
    match = _TRAILING_COUNTRY_TAG.search(ascii_value)
    if match is not None and match.group(1) not in _PROTECTED_TEAM_TAGS:
        ascii_value = ascii_value[: match.start()]
    normalized = re.sub(r"\b(fc|cf|afc|sc|club)\b", " ", ascii_value)
    normalized = normalized.replace("utd", "united")
    normalized = " ".join(re.sub(r"[^a-z0-9]+", " ", normalized).split())
    aliases = {
        "inter": "internazionale",
        "inter milan": "internazionale",
        "paris saint germain": "psg",
        "ulsan hd": "ulsan hyundai",
        "gyeongju h n": "gyeongju hnp",
        "mokpo": "mokpo city",
        "cd suchitepequez": "suchitepequez",
        "deportivo mixco": "mixco",
        "hapoel katamon": "hapoel jerusalem",
        "hapoel katamon jerusalem": "hapoel jerusalem",
        "dep fabril": "deportivo la coruna ii",
        "deportivo fabril": "deportivo la coruna ii",
        "sevilla atletico": "sevilla b",
        "tra united": "tabora united",
    }
    return aliases.get(normalized, normalized)


def fixture_identity(
    competition_id: UUID,
    season_label: str,
    kickoff_at: datetime,
    home_team_id: UUID,
    away_team_id: UUID,
) -> UUID:
    _aware(kickoff_at)
    return stable_id(
        "fixture",
        competition_id,
        season_label,
        kickoff_at.astimezone(UTC).isoformat(),
        home_team_id,
        away_team_id,
    )


def forecast_from_history(
    *,
    artifact_path: Path,
    target_kickoff: datetime,
    home_team_id: UUID,
    away_team_id: UUID,
    history: Iterable[FinishedMatch],
    parameters: TransferableParametersV1 | None = None,
) -> ProductForecast | None:
    _aware(target_kickoff)
    window = forecast_history_window(history, target_kickoff, home_team_id, away_team_id)
    if window is None:
        return None
    from football.forecasting.pitchapi_v3 import (
        MatchHistoryFeaturesV1,
        TransferableGoalModelV1,
        TransferableParametersV1,
        team_history_features,
    )

    home_history = _team_history(window, home_team_id)
    away_history = _team_history(window, away_team_id)
    if parameters is None:
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        parameters = TransferableParametersV1(**artifact["parameters"])
    features = MatchHistoryFeaturesV1(
        home=team_history_features(home_history[-MINIMUM_HISTORY_MATCHES:]),
        away=team_history_features(away_history[-MINIMUM_HISTORY_MATCHES:]),
    )
    goal_forecast = TransferableGoalModelV1(parameters).forecast_features(features)
    score_cells = tuple(
        {
            "home_goals": home_index,
            "away_goals": away_index,
            "home_label": goal_forecast.score_matrix.labels[home_index],
            "away_label": goal_forecast.score_matrix.labels[away_index],
            "home_bucket_kind": (
                "AT_LEAST"
                if goal_forecast.score_matrix.labels[home_index].endswith("+")
                else "EXACT"
            ),
            "away_bucket_kind": (
                "AT_LEAST"
                if goal_forecast.score_matrix.labels[away_index].endswith("+")
                else "EXACT"
            ),
            "probability": probability,
        }
        for home_index, row in enumerate(goal_forecast.score_matrix.probabilities)
        for away_index, probability in enumerate(row)
    )
    home_goals = tuple(sum(row) for row in goal_forecast.score_matrix.probabilities)
    away_goals = tuple(
        sum(row[index] for row in goal_forecast.score_matrix.probabilities)
        for index in range(len(goal_forecast.score_matrix.labels))
    )
    total_goals = _total_goal_distribution(home_goals, away_goals)
    return ProductForecast(
        expected_home_goals=goal_forecast.lambda_home,
        expected_away_goals=goal_forecast.lambda_away,
        home_probability=goal_forecast.markets.home_win,
        draw_probability=goal_forecast.markets.draw,
        away_probability=goal_forecast.markets.away_win,
        score_matrix=score_cells,
        home_goal_distribution=home_goals,
        away_goal_distribution=away_goals,
        total_goal_distribution=total_goals,
        btts_yes=goal_forecast.markets.both_teams_to_score,
        home_clean_sheet=goal_forecast.markets.home_clean_sheet,
        away_clean_sheet=goal_forecast.markets.away_clean_sheet,
    )


def forecast_history_window(
    history: Iterable[FinishedMatch],
    target_kickoff: datetime,
    home_team_id: UUID,
    away_team_id: UUID,
) -> tuple[FinishedMatch, ...] | None:
    """Return the qualified match records used by either team's rolling features."""
    eligible = sorted(
        (match for match in history if match.kickoff_at < target_kickoff),
        key=lambda match: (match.kickoff_at, str(match.fixture_id)),
    )
    if len({match.fixture_id for match in eligible}) != len(eligible):
        raise ValueError("forecast history contains duplicate fixture IDs")
    home = [match for match in eligible if home_team_id in (match.home_team_id, match.away_team_id)]
    away = [match for match in eligible if away_team_id in (match.home_team_id, match.away_team_id)]
    if len(home) < MINIMUM_HISTORY_MATCHES or len(away) < MINIMUM_HISTORY_MATCHES:
        return None
    selected = {match.fixture_id: match for match in home[-MINIMUM_HISTORY_MATCHES:]}
    selected.update((match.fixture_id, match) for match in away[-MINIMUM_HISTORY_MATCHES:])
    return tuple(
        sorted(selected.values(), key=lambda match: (match.kickoff_at, str(match.fixture_id)))
    )


def canonical_json(value: object) -> bytes:
    return canonical_json_bytes(value, ensure_ascii=True)


def forecast_payload(forecast: ProductForecast) -> dict[str, object]:
    return asdict(forecast)


def sha256_json(value: object) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def forecast_input_sha(
    fixture_id: UUID,
    kickoff_at: datetime,
    home_team_id: UUID,
    away_team_id: UUID,
    window: Sequence[FinishedMatch],
) -> str:
    return sha256_json(
        {
            "input_version": "rolling-ten-v2",
            "fixture_id": str(fixture_id),
            "kickoff_at": kickoff_at.isoformat(),
            "home_team_id": str(home_team_id),
            "away_team_id": str(away_team_id),
            "qualified_history": [
                {
                    "fixture_id": str(match.fixture_id),
                    "kickoff_at": match.kickoff_at.isoformat(),
                    "home_team_id": str(match.home_team_id),
                    "away_team_id": str(match.away_team_id),
                    "home_goals": match.home_goals,
                    "away_goals": match.away_goals,
                    "home_xg": match.home_xg,
                    "away_xg": match.away_xg,
                }
                for match in window
            ],
        }
    )


def map_external_market(value: str) -> tuple[str, str] | None:
    key = re.sub(r"\s+", " ", value.strip().casefold())
    aliases = {
        "1": ("RESULT_1X2", "HOME_WIN"),
        "home": ("RESULT_1X2", "HOME_WIN"),
        "home win": ("RESULT_1X2", "HOME_WIN"),
        "home(1)": ("RESULT_1X2", "HOME_WIN"),
        "x": ("RESULT_1X2", "DRAW"),
        "draw": ("RESULT_1X2", "DRAW"),
        "draw(x)": ("RESULT_1X2", "DRAW"),
        "2": ("RESULT_1X2", "AWAY_WIN"),
        "away": ("RESULT_1X2", "AWAY_WIN"),
        "away win": ("RESULT_1X2", "AWAY_WIN"),
        "away(2)": ("RESULT_1X2", "AWAY_WIN"),
        "1x": ("DOUBLE_CHANCE", "HOME_OR_DRAW"),
        "home win or draw(1x)": ("DOUBLE_CHANCE", "HOME_OR_DRAW"),
        "x2": ("DOUBLE_CHANCE", "DRAW_OR_AWAY"),
        "away win or draw(x2)": ("DOUBLE_CHANCE", "DRAW_OR_AWAY"),
        "12": ("DOUBLE_CHANCE", "HOME_OR_AWAY"),
        "home or away(12)": ("DOUBLE_CHANCE", "HOME_OR_AWAY"),
        "gg": ("BTTS", "BTTS_YES"),
        "btts": ("BTTS", "BTTS_YES"),
        "over 1.5": ("TOTAL_GOALS", "TOTAL_OVER_1_5"),
        "over 2.5": ("TOTAL_GOALS", "TOTAL_OVER_2_5"),
        "ov2.5": ("TOTAL_GOALS", "TOTAL_OVER_2_5"),
        "under 2.5": ("TOTAL_GOALS", "TOTAL_UNDER_2_5"),
        "under 3.5": ("TOTAL_GOALS", "TOTAL_UNDER_3_5"),
    }
    return aliases.get(key)


def agreement_for_selection(
    market: str,
    selection: str,
    probabilities: Mapping[str, float],
) -> Agreement:
    probability = _selection_probability(market, selection, probabilities)
    if probability is None or not math.isfinite(probability):
        return Agreement.UNABLE_TO_EVALUATE
    alternatives = _market_alternatives(market, probabilities)
    if probability >= 0.5 and (not alternatives or probability == max(alternatives)):
        return Agreement.AGREES
    if probability >= 0.4:
        return Agreement.WEAK_SUPPORT
    return Agreement.DISAGREES


def external_selection_correct(
    market: str,
    selection: str,
    home_goals: int,
    away_goals: int,
) -> bool | None:
    if market == "CORRECT_SCORE":
        match = re.fullmatch(r"SCORE_(\d+)_(\d+)", selection.strip().upper())
        if match is None:
            return None
        return home_goals == int(match[1]) and away_goals == int(match[2])
    outcomes = {
        ("RESULT_1X2", "HOME_WIN"): home_goals > away_goals,
        ("RESULT_1X2", "DRAW"): home_goals == away_goals,
        ("RESULT_1X2", "AWAY_WIN"): away_goals > home_goals,
        ("DOUBLE_CHANCE", "HOME_OR_DRAW"): home_goals >= away_goals,
        ("DOUBLE_CHANCE", "DRAW_OR_AWAY"): away_goals >= home_goals,
        ("DOUBLE_CHANCE", "HOME_OR_AWAY"): home_goals != away_goals,
        ("BTTS", "BTTS_YES"): home_goals > 0 and away_goals > 0,
        ("TOTAL_GOALS", "TOTAL_OVER_1_5"): home_goals + away_goals > 1,
        ("TOTAL_GOALS", "TOTAL_OVER_2_5"): home_goals + away_goals > 2,
        ("TOTAL_GOALS", "TOTAL_UNDER_2_5"): home_goals + away_goals <= 2,
        ("TOTAL_GOALS", "TOTAL_UNDER_3_5"): home_goals + away_goals <= 3,
    }
    return outcomes.get((market, selection))


def external_settlement_state(
    market: str,
    selection: str,
    fixture_status: str,
    home_goals: int | None,
    away_goals: int | None,
    score_basis: str,
) -> str:
    if fixture_status in {"CANCELLED", "ABANDONED", "AWARDED"}:
        return "VOID"
    if (
        fixture_status != "FINISHED"
        or home_goals is None
        or away_goals is None
        or score_basis != "REGULATION_90"
    ):
        return "PENDING"
    correct = external_selection_correct(market, selection, home_goals, away_goals)
    if correct is None:
        return "PENDING"
    return "WON" if correct else "LOST"


def league_rating(
    *,
    total_forecasts: int,
    brier: float | None,
    log_loss: float | None,
    baseline_brier: float | None,
    baseline_log_loss: float | None,
    recent_brier: float | None,
    recent_log_loss: float | None,
    recent_baseline_brier: float | None,
    recent_baseline_log_loss: float | None,
) -> LeagueRating:
    if total_forecasts < 50:
        return LeagueRating.UNRATED
    values = (brier, log_loss, baseline_brier, baseline_log_loss)
    if any(value is None or not math.isfinite(value) for value in values):
        return LeagueRating.WATCH
    full_better = brier < baseline_brier and log_loss < baseline_log_loss  # type: ignore[operator]
    if not full_better:
        return LeagueRating.WATCH
    if total_forecasts < 100:
        return LeagueRating.GOOD
    recent_values = (
        recent_brier,
        recent_log_loss,
        recent_baseline_brier,
        recent_baseline_log_loss,
    )
    if any(value is None or not math.isfinite(value) for value in recent_values):
        return LeagueRating.GOOD
    recent_better = (
        recent_brier < recent_baseline_brier  # type: ignore[operator]
        and recent_log_loss < recent_baseline_log_loss  # type: ignore[operator]
    )
    return LeagueRating.STRONG if recent_better else LeagueRating.GOOD


def _team_history(
    matches: Sequence[FinishedMatch], team_id: UUID
) -> list[tuple[int, int, float | None]]:
    rows: list[tuple[int, int, float | None]] = []
    for match in matches:
        if match.home_team_id == team_id:
            rows.append((match.home_goals, match.away_goals, match.home_xg))
        elif match.away_team_id == team_id:
            rows.append((match.away_goals, match.home_goals, match.away_xg))
    return rows


def _total_goal_distribution(home: Sequence[float], away: Sequence[float]) -> tuple[float, ...]:
    exact_limit = len(home) - 1
    values = [0.0] * (exact_limit * 2 + 1)
    tail = 0.0
    for home_goals, home_probability in enumerate(home):
        for away_goals, away_probability in enumerate(away):
            probability = home_probability * away_probability
            if home_goals == exact_limit or away_goals == exact_limit:
                tail += probability
            else:
                values[home_goals + away_goals] += probability
    values.append(tail)
    return tuple(values)


def _selection_probability(
    market: str, selection: str, values: Mapping[str, float]
) -> float | None:
    keys = {
        ("RESULT_1X2", "HOME_WIN"): "home",
        ("RESULT_1X2", "DRAW"): "draw",
        ("RESULT_1X2", "AWAY_WIN"): "away",
        ("BTTS", "BTTS_YES"): "btts_yes",
        ("TOTAL_GOALS", "TOTAL_OVER_1_5"): "total_over_1_5",
        ("TOTAL_GOALS", "TOTAL_OVER_2_5"): "total_over_2_5",
        ("TOTAL_GOALS", "TOTAL_UNDER_2_5"): "total_under_2_5",
        ("TOTAL_GOALS", "TOTAL_UNDER_3_5"): "total_under_3_5",
    }
    # Double chance is the union of two disjoint results; a missing result
    # probability makes it unknown, never zero.
    unions = {
        "HOME_OR_DRAW": ("home", "draw"),
        "DRAW_OR_AWAY": ("draw", "away"),
        "HOME_OR_AWAY": ("home", "away"),
    }
    if selection in unions:
        first, second = (values.get(key) for key in unions[selection])
        return None if first is None or second is None else first + second
    key = keys.get((market, selection))
    return values.get(key) if key is not None else None


def _market_alternatives(market: str, values: Mapping[str, float]) -> tuple[float, ...]:
    if market == "RESULT_1X2":
        return tuple(values[key] for key in ("home", "draw", "away") if key in values)
    return ()


def _normalize_identity_part(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def _aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must include a timezone")
