"""Deterministic, evidence-traced interpretation of one published MVP forecast.

Every statement is built from typed values that the caller can check:

* ``PUBLISHED_PROBABILITY``: a probability stored with the forecast;
* ``SCORE_DISTRIBUTION``: a sum over the forecast's published score cells;
* ``MODEL_INPUT``: a goal rate that the champion model read, re-verified by
  rebuilding the forecast's predictive-input hash from eligible history;
* ``MODEL_STRUCTURE``: arithmetic of the model artifact named by the forecast;
* ``DATA_COVERAGE``: dates and counts of the verified input window.

Text uses ``{home}`` and ``{away}`` placeholders; the client substitutes team
names and nothing else. When a check fails the corresponding statements are
withheld and the reason is reported, so the summary degrades to the published
numbers instead of inventing an explanation.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from football.forecasting.market_projection import (
    PROJECTION_VERSION,
    ScoreGrid,
    evaluate,
    project_score_markets,
)
from football.forecasting.pitchapi_v3 import (
    MatchHistoryFeaturesV1,
    TransferableParametersV1,
    expected_goals,
    team_history_features,
)
from football.product.domain import (
    MINIMUM_HISTORY_MATCHES,
    FinishedMatch,
    _team_history,
    forecast_history_window,
    forecast_input_sha,
)
from football.product.market_coverage import COVERAGE, TAXONOMY_VERSION, unavailable_families
from football.product.public_analytics import score_cells

INTERPRETATION_VERSION = "forecast-interpretation-v1"
_RESULTS = ("home", "draw", "away")
_RESULT_TEXT = {"home": "a win for {home}", "draw": "a draw", "away": "a win for {away}"}
# The champion reads goal rates only; these inputs exist elsewhere in MatchForge
# but are not part of this model. H2H weight is fixed at 0 by the MVP decision.
_NOT_USED = (
    "head-to-head results",
    "league standings",
    "injuries and suspensions",
    "lineups",
    "rest days and fixture congestion",
    "bookmaker prices",
)
STALE_INPUT_DAYS = 120


def pct(value: float) -> str:
    """The single rounding rule used by every statement."""
    return f"{value * 100:.1f}%"


def _goals(value: float) -> str:
    return f"{value:.2f}"


def _claim(
    claim_id: str, level: str, basis: str, text: str, values: Mapping[str, Any]
) -> dict[str, Any]:
    return {"id": claim_id, "level": level, "basis": basis, "text": text, "values": dict(values)}


def _grid(forecast: Mapping[str, Any]) -> ScoreGrid:
    cells = score_cells(
        forecast["score_matrix"],
        forecast["score_matrix_version"],
        forecast["model_algorithm_version"],
    )
    return ScoreGrid.from_buckets(
        (cell.home_goals, cell.home_kind, cell.away_goals, cell.away_kind, cell.probability)
        for cell in cells
    )


def _event(grid: ScoreGrid, predicate: Any) -> dict[str, float]:
    bounds = evaluate(grid, lambda h, a: "YES" if predicate(h, a) else "NO", ("YES", "NO"))["YES"]
    return bounds


def _value_text(bounds: Mapping[str, float]) -> str:
    low, high = pct(bounds["lower"]), pct(bounds["upper"])
    return low if low == high else f"between {low} and {high}"


def _summary(
    forecast: Mapping[str, Any], grid: ScoreGrid, probabilities: Mapping[str, float]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ranked = sorted(_RESULTS, key=lambda key: probabilities[key], reverse=True)
    leader, second, third = ranked
    lead = probabilities[leader] - probabilities[second]
    claims = []
    majority = probabilities[leader] > 0.5
    claims.append(
        _claim(
            "leading_result",
            "SUMMARY",
            "PUBLISHED_PROBABILITY",
            f"The most likely single result is {_RESULT_TEXT[leader]} at "
            f"{pct(probabilities[leader])}."
            + (
                " That is more than half of the forecast's probability."
                if majority
                else f" That is less than half: the other two results together have "
                f"{pct(1 - probabilities[leader])}."
            ),
            {
                "result": leader.upper(),
                "probability": probabilities[leader],
                "others": 1 - probabilities[leader],
                "majority": majority,
            },
        )
    )
    balance = (
        "too close to separate"
        if lead < 0.05
        else "narrow"
        if lead < 0.10
        else "moderate"
        if lead < 0.20
        else "clear"
    )
    claims.append(
        _claim(
            "result_gap",
            "SUMMARY",
            "PUBLISHED_PROBABILITY",
            f"It leads {_RESULT_TEXT[second]} ({pct(probabilities[second])}) by "
            f"{lead * 100:.1f} percentage points, a {balance} gap. The gap describes the "
            "forecast, not how reliable it is.",
            {
                "second_result": second.upper(),
                "second_probability": probabilities[second],
                "gap_points": round(lead * 100, 1),
                "gap_label": balance.upper().replace(" ", "_"),
            },
        )
    )
    for side, other in (("home", "away"), ("away", "home")):
        if leader == side or (leader == "draw" and probabilities[side] >= probabilities[other]):
            avoid = probabilities[side] + probabilities["draw"]
            claims.append(
                _claim(
                    f"{side}_avoids_defeat",
                    "SUMMARY",
                    "PUBLISHED_PROBABILITY",
                    f"{{{side}}} avoids defeat (win or draw) in {pct(avoid)} of outcomes, "
                    f"against {pct(probabilities[side])} to win outright.",
                    {"avoid_defeat": avoid, "win": probabilities[side]},
                )
            )
            break
    home_xg = float(forecast["expected_home_goals"])
    away_xg = float(forecast["expected_away_goals"])
    claims.append(
        _claim(
            "expected_goals",
            "SUMMARY",
            "PUBLISHED_PROBABILITY",
            f"Expected goals are {_goals(home_xg)} for {{home}} and {_goals(away_xg)} for "
            f"{{away}} ({_goals(home_xg + away_xg)} combined). These are averages over "
            "the forecast, not a predicted score.",
            {"home": home_xg, "away": away_xg, "total": home_xg + away_xg},
        )
    )
    low = _event(grid, lambda h, a: h + a <= 1)
    high = _event(grid, lambda h, a: h + a >= 4)
    over = probabilities.get("total_over_2_5")
    if over is not None:
        lean = (
            "points to more goals than fewer"
            if over >= 0.6
            else "points to fewer goals than more"
            if over <= 0.4
            else "gives no strong lean either way"
        )
        claims.append(
            _claim(
                "goal_tendency",
                "SUMMARY",
                "PUBLISHED_PROBABILITY",
                f"Over 2.5 goals has {pct(over)}, which {lean}.",
                {"over_2_5": over},
            )
        )
    claims.append(
        _claim(
            "goal_scenarios",
            "COUNTER",
            "SCORE_DISTRIBUTION",
            f"Low-scoring games (0 or 1 goal) have {_value_text(low)}; games with 4 or more "
            f"goals have {_value_text(high)}.",
            {"total_0_1": low, "total_4_plus": high},
        )
    )
    exact = sorted(
        (cell for cell in grid.cells if not cell.home_open and not cell.away_open),
        key=lambda cell: (-cell.probability, cell.home, cell.away),
    )[:3]
    if exact:
        top = exact[0]
        covered = math.fsum(cell.probability for cell in exact)
        claims.append(
            _claim(
                "top_scores",
                "SUMMARY",
                "SCORE_DISTRIBUTION",
                f"The most likely exact score is {top.home}–{top.away} at "
                f"{pct(top.probability)}. Exact scores are individually unlikely: the three "
                f"most likely together cover {pct(covered)}.",
                {
                    "scores": [
                        {"home": c.home, "away": c.away, "probability": c.probability}
                        for c in exact
                    ],
                    "top_three": covered,
                },
            )
        )
    btts = probabilities.get("btts_yes")
    if btts is not None and over is not None:
        both = _event(grid, lambda h, a: h > 0 and a > 0 and h + a >= 3)
        claims.append(
            _claim(
                "btts_versus_over",
                "MARKET",
                "SCORE_DISTRIBUTION",
                f"Both teams scoring ({pct(btts)}) and over 2.5 goals ({pct(over)}) are "
                f"different events; both happen together in {_value_text(both)}.",
                {"btts_yes": btts, "over_2_5": over, "both": both},
            )
        )
    if third and probabilities[third] >= 0.15:
        claims.append(
            _claim(
                "alternative_result",
                "COUNTER",
                "PUBLISHED_PROBABILITY",
                f"{_RESULT_TEXT[third][0].upper()}{_RESULT_TEXT[third][1:]} is the least "
                f"likely result but still has {pct(probabilities[third])}, roughly one "
                f"match in {round(1 / probabilities[third])}.",
                {"result": third.upper(), "probability": probabilities[third]},
            )
        )
    summary = {
        "leading_result": leader.upper(),
        "probabilities": {key: probabilities[key] for key in _RESULTS},
        "leader_is_majority": majority,
        "gap_points": round(lead * 100, 1),
        "gap_label": balance.upper().replace(" ", "_"),
        "expected_goals": {"home": home_xg, "away": away_xg, "total": home_xg + away_xg},
        "low_scoring": low,
        "high_scoring": high,
        "top_scores": [
            {"home": c.home, "away": c.away, "probability": c.probability} for c in exact
        ],
    }
    return summary, claims


def _history(rows: Sequence[Mapping[str, Any]]) -> list[FinishedMatch]:
    return [
        FinishedMatch(
            UUID(str(row["fixture_id"])),
            _clock(row["kickoff_at"]),
            UUID(str(row["home_team_id"])),
            UUID(str(row["away_team_id"])),
            int(row["home_goals"]),
            int(row["away_goals"]),
            row.get("home_xg"),
            row.get("away_xg"),
        )
        for row in rows
    ]


def _clock(value: str | datetime) -> datetime:
    result = datetime.fromisoformat(value) if isinstance(value, str) else value
    if result.utcoffset() is None:
        raise ValueError("interpretation clocks require timezones")
    return result


def _team_rows(window: Sequence[FinishedMatch], team: UUID) -> list[FinishedMatch]:
    rows = [m for m in window if team in (m.home_team_id, m.away_team_id)]
    return rows[-MINIMUM_HISTORY_MATCHES:]


def model_evidence(
    source: Mapping[str, Any], artifact: Mapping[str, Any] | None, artifact_sha256: str | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Re-verify the inputs and arithmetic behind the published expected goals."""
    forecast, fixture = source["forecast"], source["fixture"]
    home_id, away_id = UUID(str(fixture["home_team_id"])), UUID(str(fixture["away_team_id"]))
    kickoff = _clock(fixture["kickoff_at"])
    window = forecast_history_window(_history(source["history"]), kickoff, home_id, away_id)
    if window is None:
        return {"status": "INPUTS_NOT_REPRODUCIBLE"}, []
    digest = forecast_input_sha(
        UUID(str(forecast["fixture_id"])), kickoff, home_id, away_id, window
    )
    if digest != forecast.get("predictive_input_snapshot_sha256"):
        return {"status": "INPUTS_NOT_REPRODUCIBLE"}, []
    home_rows, away_rows = _team_rows(window, home_id), _team_rows(window, away_id)
    # The same feature arithmetic the publisher used (domain.forecast_from_history).
    home = team_history_features(_team_history(window, home_id)[-MINIMUM_HISTORY_MATCHES:])
    away = team_history_features(_team_history(window, away_id)[-MINIMUM_HISTORY_MATCHES:])
    inputs: dict[str, dict[str, Any]] = {
        side: {
            "matches": features.appearances,
            "goals_for_per_match": features.goals_for_mean,
            "goals_against_per_match": features.goals_against_mean,
            "first_match_at": rows[0].kickoff_at.isoformat(),
            "last_match_at": rows[-1].kickoff_at.isoformat(),
            "days_since_last_match": round(
                (kickoff - rows[-1].kickoff_at).total_seconds() / 86400, 1
            ),
            "window_days": round(
                (rows[-1].kickoff_at - rows[0].kickoff_at).total_seconds() / 86400, 1
            ),
        }
        for side, features, rows in (("home", home, home_rows), ("away", away, away_rows))
    }
    claims = [
        _claim(
            f"{side}_inputs",
            "EVIDENCE",
            "MODEL_INPUT",
            f"Over its last {values['matches']} qualified matches {{{side}}} scored "
            f"{_goals(values['goals_for_per_match'])} and conceded "
            f"{_goals(values['goals_against_per_match'])} goals per match.",
            values,
        )
        for side, values in inputs.items()
    ]
    for side, values in inputs.items():
        if values["days_since_last_match"] > STALE_INPUT_DAYS:
            claims.append(
                _claim(
                    f"{side}_stale_inputs",
                    "UNCERTAINTY",
                    "DATA_COVERAGE",
                    f"{{{side}}}'s most recent qualified match was "
                    f"{values['days_since_last_match']:.0f} days before kickoff, so its "
                    "inputs may not reflect current form.",
                    {"days_since_last_match": values["days_since_last_match"]},
                )
            )
    evidence: dict[str, Any] = {
        "status": "INPUTS_VERIFIED",
        "inputs": inputs,
        "not_used": list(_NOT_USED),
    }
    if (
        artifact is None
        or artifact_sha256 != forecast.get("model_artifact_sha256")
        or "parameters" not in artifact
    ):
        evidence["structure_status"] = "ARTIFACT_UNAVAILABLE"
        return evidence, claims
    parameters = TransferableParametersV1(**artifact["parameters"])
    features = MatchHistoryFeaturesV1(home=home, away=away)
    home_mean, away_mean = expected_goals(parameters, features)
    if not (
        math.isclose(home_mean, float(forecast["expected_home_goals"]), rel_tol=1e-9)
        and math.isclose(away_mean, float(forecast["expected_away_goals"]), rel_tol=1e-9)
    ):
        evidence["structure_status"] = "ARITHMETIC_MISMATCH"
        return evidence, claims
    evidence["structure_status"] = "ARITHMETIC_VERIFIED"
    population = parameters.population_goal_mean
    floor = 0.1

    def factor(weight: float, rate: float) -> float:
        return math.exp(weight * math.log(max(rate, floor) / population))

    parts = {
        "home": {
            "baseline": math.exp(parameters.home_intercept),
            "own_attack": factor(parameters.attack_goals_weight, home.goals_for_mean),
            "opponent_defence": factor(parameters.defense_goals_weight, away.goals_against_mean),
            "expected_goals": home_mean,
        },
        "away": {
            "baseline": math.exp(parameters.away_intercept),
            "own_attack": factor(parameters.attack_goals_weight, away.goals_for_mean),
            "opponent_defence": factor(parameters.defense_goals_weight, home.goals_against_mean),
            "expected_goals": away_mean,
        },
    }
    evidence["decomposition"] = parts
    evidence["population_goal_mean"] = population
    if parameters.beta_xg_for == 0:
        evidence["not_used"].append("expected-goals (xG) data")
    claims.append(
        _claim(
            "model_structure",
            "EVIDENCE",
            "MODEL_STRUCTURE",
            "The model starts from a home and an away baseline and adjusts each side's "
            "expected goals for its own scoring rate and the opponent's conceding rate, "
            f"compared with an average of {_goals(population)} goals per team per match.",
            {"population_goal_mean": population},
        )
    )
    for side, other in (("home", "away"), ("away", "home")):
        part = parts[side]
        claims.append(
            _claim(
                f"{side}_decomposition",
                "EVIDENCE",
                "MODEL_STRUCTURE",
                f"{{{side}}}: baseline {_goals(part['baseline'])}, "
                f"×{part['own_attack']:.2f} for its scoring rate, "
                f"×{part['opponent_defence']:.2f} for the conceding rate of {{{other}}}, "
                f"giving {_goals(part['expected_goals'])} expected goals.",
                part,
            )
        )
    return evidence, claims


def _uncertainty(grid: ScoreGrid) -> list[dict[str, Any]]:
    claims = [
        _claim(
            "probability_not_certainty",
            "UNCERTAINTY",
            "MODEL_STRUCTURE",
            "These are model probabilities, not certainties or betting value. A 60% "
            "outcome is expected to fail about four times in ten.",
            {},
        ),
        _claim(
            "single_model",
            "UNCERTAINTY",
            "MODEL_STRUCTURE",
            "One published model produced this forecast, so MatchForge has no "
            "model-agreement measure for it.",
            {"models": 1},
        ),
    ]
    censored = grid.censored_mass
    if censored > 0:
        claims.append(
            _claim(
                "censored_scores",
                "UNCERTAINTY",
                "SCORE_DISTRIBUTION",
                f"Scores with 5 or more goals for a side are stored as one group "
                f"({pct(censored)} of the forecast). Markets that depend on those scores "
                "are shown as a range.",
                {"censored_probability": censored},
            )
        )
    return claims


def _identity(forecast: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "interpretation_version": INTERPRETATION_VERSION,
        "projection_version": PROJECTION_VERSION,
        "coverage_version": TAXONOMY_VERSION,
        "forecast_id": str(forecast["forecast_id"]),
        "fixture_id": str(forecast["fixture_id"]),
        "model_algorithm_version": forecast["model_algorithm_version"],
        "model_artifact_sha256": forecast["model_artifact_sha256"],
        "forecast_payload_sha256": forecast["payload_sha256"],
        "football_cutoff": forecast["football_cutoff"],
        "knowledge_cutoff": forecast["knowledge_cutoff"],
        "issued_at": forecast["created_at"],
        "publication_mode": forecast["publication_mode"],
    }


def interpret_or_explain(
    source: Mapping[str, Any],
    artifact: Mapping[str, Any] | None = None,
    artifact_sha256: str | None = None,
) -> dict[str, Any]:
    """Interpret a forecast, or record once that its stored distribution cannot be used.

    An incomplete or self-contradictory stored forecast is a final state for that
    immutable record, so it is reported instead of retried or repaired.
    """
    try:
        return forecast_interpretation(source, artifact, artifact_sha256)
    except (KeyError, TypeError, ValueError):
        return {
            **_identity(source["forecast"]),
            "distribution_status": "INVALID",
            "summary": {},
            "claims": [
                _claim(
                    "distribution_invalid",
                    "UNCERTAINTY",
                    "SCORE_DISTRIBUTION",
                    "This forecast's stored probabilities are incomplete or inconsistent, so "
                    "MatchForge shows no reading or derived markets for it.",
                    {},
                )
            ],
            "model_evidence": {"status": "NOT_ASSESSED"},
            "markets": [],
            "market_publication": {"basis": "NONE"},
            "unavailable": unavailable_families(),
            "aliases": {},
        }


def forecast_interpretation(
    source: Mapping[str, Any],
    artifact: Mapping[str, Any] | None = None,
    artifact_sha256: str | None = None,
) -> dict[str, Any]:
    """Build the public interpretation record for one immutable forecast."""
    forecast = source["forecast"]
    probabilities = {key: float(value) for key, value in forecast["probabilities"].items()}
    if any(key not in probabilities for key in _RESULTS):
        raise ValueError("interpretation requires published 1X2 probabilities")
    grid = _grid(forecast)
    summary, claims = _summary(forecast, grid, probabilities)
    evidence, evidence_claims = model_evidence(source, artifact, artifact_sha256)
    if evidence["status"] != "INPUTS_VERIFIED":
        evidence_claims = [
            _claim(
                "inputs_unverified",
                "EVIDENCE",
                "DATA_COVERAGE",
                "MatchForge could not rebuild the exact inputs of this forecast from "
                "stored history, so it does not explain which inputs drove it.",
                {"status": evidence["status"]},
            )
        ]
    claims.extend(evidence_claims)
    claims.extend(_uncertainty(grid))
    markets = project_score_markets(grid, probabilities)
    return {
        **_identity(forecast),
        "distribution_status": "VALID",
        "summary": summary,
        "claims": claims,
        "model_evidence": evidence,
        "markets": markets,
        "market_publication": {
            "basis": "DERIVED_FROM_PUBLISHED_SCORE_DISTRIBUTION",
            "publication_mode": forecast["publication_mode"],
            "independent_market_evaluation": "SEE_PERFORMANCE",
        },
        "unavailable": unavailable_families(),
        "aliases": _aliases(),
    }


def _aliases() -> dict[str, list[str]]:
    """Familiar names per projected market, for search only."""
    names: dict[str, list[str]] = {}
    for entry in COVERAGE:
        if entry.projection:
            names.setdefault(entry.projection, []).extend((entry.label, *entry.aliases))
    return names


def club_strength_context_claims(
    *,
    home_rating: float | None,
    away_rating: float | None,
    home_form_gd: float | None,
    away_form_gd: float | None,
    home_advantage_intercept_diff: float,
    model_algorithm_version: str,
) -> dict[str, Any] | None:
    """Build evidence-traced club-strength context without attributing unvalidated influence."""
    if home_rating is None or away_rating is None:
        return None
    rating_diff = round(home_rating - away_rating, 2)
    form_diff = (
        round(home_form_gd - away_form_gd, 3)
        if home_form_gd is not None and away_form_gd is not None
        else None
    )
    if form_diff is None or rating_diff == 0.0 or form_diff == 0.0:
        alignment = "NEUTRAL"
    elif (rating_diff > 0.0 and form_diff > 0.0) or (rating_diff < 0.0 and form_diff < 0.0):
        alignment = "AGREE"
    else:
        alignment = "CONFLICT"

    material_influence = "club-strength" in model_algorithm_version
    if alignment == "CONFLICT" and rating_diff < 0.0:
        summary = (
            "{home} has better recent form, while {away} holds higher underlying "
            "StatsUltra club strength."
        )
    elif alignment == "CONFLICT" and rating_diff > 0.0:
        summary = (
            "{away} has better recent form, while {home} holds higher underlying "
            "StatsUltra club strength."
        )
    elif alignment == "AGREE" and rating_diff != 0.0:
        leader = "{home}" if rating_diff > 0.0 else "{away}"
        summary = f"{leader} leads on both recent form and underlying StatsUltra club strength."
    else:
        summary = "Both clubs are closely matched on underlying StatsUltra club strength."

    if not material_influence:
        summary += (
            " StatsUltra context is shown for monitoring only and did not alter "
            "the published MVP forecast."
        )

    return {
        "home_rating": home_rating,
        "away_rating": away_rating,
        "rating_diff": rating_diff,
        "recent_form_comparison": form_diff,
        "home_advantage_contribution": round(home_advantage_intercept_diff, 4),
        "signal_alignment": alignment,
        "material_influence": material_influence,
        "summary": summary,
    }
