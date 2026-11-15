"""Claim-level checks: every statement must match the values it was built from."""

import hashlib
import json
import math
import re
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from football.product.domain import (
    MODEL_ARTIFACT_PATH,
    FinishedMatch,
    forecast_from_history,
    forecast_history_window,
    forecast_input_sha,
)
from football.product.forecast_interpretation import (
    forecast_interpretation,
    interpret_or_explain,
    pct,
)

ROOT = Path(__file__).resolve().parents[3]
ARTIFACT_BYTES = (ROOT / MODEL_ARTIFACT_PATH).read_bytes()
ARTIFACT = json.loads(ARTIFACT_BYTES)
ARTIFACT_SHA = hashlib.sha256(ARTIFACT_BYTES).hexdigest()
HOME, AWAY = UUID(int=1), UUID(int=2)
OTHERS = [UUID(int=100 + n) for n in range(30)]
KICKOFF = datetime(2026, 11, 20, 15, tzinfo=UTC)
FIXTURE = UUID(int=999)


def _history(home_goals: int = 2, away_goals: int = 1) -> list[FinishedMatch]:
    rows = []
    for index in range(12):
        when = KICKOFF - timedelta(days=7 * (index + 1))
        rows.append(
            FinishedMatch(UUID(int=500 + index), when, HOME, OTHERS[index], home_goals, index % 2)
        )
        rows.append(
            FinishedMatch(
                UUID(int=700 + index), when - timedelta(hours=3), OTHERS[index + 12], AWAY,
                1 + index % 3, away_goals,
            )
        )  # fmt: skip
    return rows


def _source(history: list[FinishedMatch]) -> dict[str, Any]:
    forecast = forecast_from_history(
        artifact_path=ROOT / MODEL_ARTIFACT_PATH,
        target_kickoff=KICKOFF,
        home_team_id=HOME,
        away_team_id=AWAY,
        history=history,
    )
    assert forecast is not None
    window = forecast_history_window(history, KICKOFF, HOME, AWAY)
    assert window is not None
    probabilities = {
        "home": forecast.home_probability,
        "draw": forecast.draw_probability,
        "away": forecast.away_probability,
        "btts_yes": forecast.btts_yes,
        "home_clean_sheet": forecast.home_clean_sheet,
        "away_clean_sheet": forecast.away_clean_sheet,
        "total_over_1_5": sum(forecast.total_goal_distribution[2:]),
        "total_over_2_5": sum(forecast.total_goal_distribution[3:]),
        "total_under_3_5": sum(forecast.total_goal_distribution[:4]),
    }
    probabilities["total_under_2_5"] = 1 - probabilities["total_over_2_5"]
    return {
        "forecast": {
            "forecast_id": str(UUID(int=42)),
            "fixture_id": str(FIXTURE),
            "model_algorithm_version": "transferable-rolling-goals-poisson-v1-rolling10-v2",
            "model_artifact_sha256": ARTIFACT_SHA,
            "payload_sha256": "a" * 64,
            "created_at": "2026-11-18T10:00:00+00:00",
            "football_cutoff": "2026-11-18T10:00:00+00:00",
            "knowledge_cutoff": "2026-11-18T10:00:00+00:00",
            "publication_mode": "MVP_OWNER_AUTHORIZED",
            "expected_home_goals": forecast.expected_home_goals,
            "expected_away_goals": forecast.expected_away_goals,
            "probabilities": probabilities,
            "score_matrix": [dict(cell) for cell in forecast.score_matrix],
            "score_matrix_version": forecast.score_matrix_version,
            "predictive_input_snapshot_sha256": forecast_input_sha(
                FIXTURE, KICKOFF, HOME, AWAY, window
            ),
        },
        "fixture": {
            "kickoff_at": KICKOFF.isoformat(),
            "home_team_id": str(HOME),
            "away_team_id": str(AWAY),
        },
        "history": [
            {
                **asdict(match),
                "fixture_id": str(match.fixture_id),
                "home_team_id": str(match.home_team_id),
                "away_team_id": str(match.away_team_id),
                "kickoff_at": match.kickoff_at.isoformat(),
            }
            for match in history
        ],  # fmt: skip
    }


@pytest.fixture(scope="module")
def record() -> dict[str, Any]:
    return forecast_interpretation(_source(_history()), ARTIFACT, ARTIFACT_SHA)


def _numbers(text: str) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?%?", text.replace("{home}", "").replace("{away}", ""))


def _formatted(values: object) -> set[str]:
    out: set[str] = set()
    if isinstance(values, dict):
        for value in values.values():
            out |= _formatted(value)
    elif isinstance(values, list):
        for value in values:
            out |= _formatted(value)
    elif isinstance(values, bool):
        pass
    elif isinstance(values, (int, float)):
        out |= {pct(values), f"{values:.2f}", f"{values:.1f}", f"{values:.0f}", str(values)}
        if values > 0:
            out.add(str(round(1 / values)))
        out.add(pct(1 - values))
    return out


def test_every_number_in_every_statement_is_traceable(record: dict[Any, Any]) -> None:
    allowed_constants = {"0", "1", "2", "3", "4", "5", "2.5", "60%", "10", "50"}
    for claim in record["claims"]:
        traceable = _formatted(claim["values"]) | allowed_constants
        for number in _numbers(claim["text"]):
            assert number in traceable, (claim["id"], number, claim["text"])


def test_summary_matches_published_probabilities(record: dict[Any, Any]) -> None:
    summary = record["summary"]
    probabilities = summary["probabilities"]
    leader = max(probabilities, key=probabilities.get)
    assert summary["leading_result"] == leader.upper()
    assert summary["leader_is_majority"] == (probabilities[leader] > 0.5)
    leading = next(c for c in record["claims"] if c["id"] == "leading_result")
    assert pct(probabilities[leader]) in leading["text"]
    if not summary["leader_is_majority"]:
        assert "less than half" in leading["text"]


def test_model_inputs_are_reverified_and_decompose_the_expected_goals(
    record: dict[Any, Any],
) -> None:
    evidence = record["model_evidence"]
    assert evidence["status"] == "INPUTS_VERIFIED"
    assert evidence["structure_status"] == "ARITHMETIC_VERIFIED"
    assert evidence["inputs"]["home"]["goals_for_per_match"] == pytest.approx(2.0)
    home = evidence["decomposition"]["home"]
    assert home["baseline"] * home["own_attack"] * home["opponent_defence"] == pytest.approx(
        home["expected_goals"]
    )
    assert "head-to-head results" in evidence["not_used"]
    assert "expected-goals (xG) data" in evidence["not_used"]


def test_display_only_context_is_never_presented_as_a_driver(record: dict[Any, Any]) -> None:
    text = " ".join(claim["text"].lower() for claim in record["claims"])
    for phrase in ("head-to-head", "h2h", "injur", "lineup", "standing", "because"):
        assert phrase not in text


def test_changed_history_withholds_input_explanations() -> None:
    source = _source(_history())
    source["history"][0]["home_goals"] += 3  # a later correction the forecast never saw
    record = forecast_interpretation(source, ARTIFACT, ARTIFACT_SHA)
    assert record["model_evidence"] == {"status": "INPUTS_NOT_REPRODUCIBLE"}
    evidence = [c for c in record["claims"] if c["level"] == "EVIDENCE"]
    assert [c["id"] for c in evidence] == ["inputs_unverified"]
    assert record["summary"]["probabilities"]  # the factual summary still stands


def test_wrong_artifact_withholds_model_structure() -> None:
    record = forecast_interpretation(_source(_history()), ARTIFACT, "f" * 64)
    assert record["model_evidence"]["structure_status"] == "ARTIFACT_UNAVAILABLE"
    assert not any(
        c["basis"] == "MODEL_STRUCTURE" and "baseline" in c["text"] for c in record["claims"]
    )


def test_interpretation_does_not_mutate_its_source() -> None:
    source = _source(_history())
    before = json.dumps(source, sort_keys=True)
    forecast_interpretation(source, ARTIFACT, ARTIFACT_SHA)
    assert json.dumps(source, sort_keys=True) == before


def test_same_forecast_gives_byte_identical_interpretation() -> None:
    one = forecast_interpretation(_source(_history()), ARTIFACT, ARTIFACT_SHA)
    two = forecast_interpretation(_source(_history()), ARTIFACT, ARTIFACT_SHA)
    assert json.dumps(one, sort_keys=True) == json.dumps(two, sort_keys=True)


def test_close_match_is_not_described_as_a_clear_favourite() -> None:
    record = forecast_interpretation(_source(_history(1, 1)), ARTIFACT, ARTIFACT_SHA)
    gap = next(c for c in record["claims"] if c["id"] == "result_gap")
    assert "not how reliable" in gap["text"]
    assert record["summary"]["gap_label"] in {
        "TOO_CLOSE_TO_SEPARATE",
        "NARROW",
        "MODERATE",
        "CLEAR",
    }


def test_exact_score_wording_flags_low_probability(record: dict[Any, Any]) -> None:
    top = next(c for c in record["claims"] if c["id"] == "top_scores")
    assert "individually unlikely" in top["text"]
    assert top["values"]["scores"][0]["probability"] < 0.5


def test_markets_reuse_the_published_values(record: dict[Any, Any]) -> None:
    rows = {
        (m["market_id"], json.dumps(m["parameters"], sort_keys=True), s["key"]): s
        for m in record["markets"]
        for s in m["selections"]
    }
    home = rows[("RESULT_1X2", "{}", "HOME")]
    assert home["source"] == "PUBLISHED_PROBABILITY"
    assert home["probability"] == record["summary"]["probabilities"]["home"]
    double = rows[("DOUBLE_CHANCE", "{}", "HOME_OR_DRAW")]
    assert double["probability"] == pytest.approx(
        record["summary"]["probabilities"]["home"] + record["summary"]["probabilities"]["draw"]
    )


def test_incomplete_stored_forecast_is_explained_not_retried() -> None:
    source = _source(_history())
    source["forecast"]["score_matrix"] = []
    record = interpret_or_explain(source, ARTIFACT, ARTIFACT_SHA)
    assert record["distribution_status"] == "INVALID"
    assert record["markets"] == [] and record["summary"] == {}
    assert [claim["id"] for claim in record["claims"]] == ["distribution_invalid"]
    contradictory = _source(_history())
    contradictory["forecast"]["probabilities"]["btts_yes"] += 0.2
    assert interpret_or_explain(contradictory, ARTIFACT, ARTIFACT_SHA)["markets"] == []
    valid = interpret_or_explain(_source(_history()), ARTIFACT, ARTIFACT_SHA)
    assert valid["distribution_status"] == "VALID"


WEB_FIXTURE = ROOT / "web/lib/fixtures/forecast-interpretation-v1.json"


def web_fixture() -> dict[str, Any]:
    """The record the web contract tests parse; regenerate with ``--update`` below."""
    return forecast_interpretation(_source(_history()), ARTIFACT, ARTIFACT_SHA)


def _same(stored: Any, generated: Any) -> bool:
    """Equal structure and text; floats within the libm differences between platforms."""
    if isinstance(stored, dict) and isinstance(generated, dict):
        return stored.keys() == generated.keys() and all(
            _same(stored[key], generated[key]) for key in stored
        )
    if isinstance(stored, list) and isinstance(generated, list):
        return len(stored) == len(generated) and all(
            _same(left, right) for left, right in zip(stored, generated, strict=True)
        )
    if isinstance(stored, float) or isinstance(generated, float):
        return isinstance(stored, (int, float)) and math.isclose(
            stored, generated, rel_tol=1e-9, abs_tol=1e-12
        )
    return bool(stored == generated)


def test_web_contract_fixture_matches_the_generator() -> None:
    stored = json.loads(WEB_FIXTURE.read_text())
    assert _same(stored, json.loads(json.dumps(web_fixture()))), (
        "regenerate: uv run python python/football/tests/test_forecast_interpretation.py"
    )


if __name__ == "__main__":
    WEB_FIXTURE.write_text(json.dumps(web_fixture(), indent=1, sort_keys=True) + "\n")
