"""What recovery may admit and how it groups work, without a database (#1207)."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from football.product.competition_identity import competition_name_variants, names_agree
from football.product.competition_identity_aliases import CURATED_COMPETITION_ALIASES
from football.product.competition_redirects import _cup_beside_league
from football.product.external_match_investigation import (
    _candidate_contradictions,
    _match_api_football_league,
    build_investigation_detail,
)
from football.product.external_match_recovery import (
    _agreed,
    _cases,
    _held_candidate,
    _near_miss,
)
from football.product.external_prediction_matching import SourcePrediction, decide

KICKOFF = datetime(2026, 12, 12, 15, tzinfo=UTC)
COUNTRIES = frozenset({"spain", "portugal", "england"})


def _held(**changes: Any) -> dict[str, Any]:
    return {
        "provider_code": "soccerway", "provider_match_id": "1",
        "provider_home_team_name": "Pamplona", "provider_away_team_name": "Eibar",
        "provider_competition_name": "Segunda Division", "kickoff_at": KICKOFF,
        "competition_id": None, "competition_name": None, "country": None,
        "competition_type": None, "division": None, "home_team_id": None, "away_team_id": None,
        "home_names": None, "away_names": None, "home_aliases": None, "away_aliases": None,
    } | changes  # fmt: skip


def _matched(source: SourcePrediction, **changes: Any) -> bool:
    key = uuid4()
    return decide(source, [_held_candidate(key, _held(**changes))], COUNTRIES).fixture_id == key


def _source(**changes: Any) -> SourcePrediction:
    values: dict[str, Any] = {
        "source_code": "soccervital", "prediction_date": KICKOFF.date(),
        "competition": "Spain Segunda Division", "home_team": "Pamplona", "away_team": "Eibar",
    } | changes  # fmt: skip
    return SourcePrediction(**values)


@pytest.mark.parametrize(
    ("source", "observation", "matched"),
    [
        ({}, {}, True),
        ({}, {"country": "Spain", "competition_name": "Segunda División"}, True),
        # The provider's competition is mapped to another country.
        ({}, {"country": "Portugal", "competition_name": "Segunda Liga"}, False),
        # A name the provider's mapped team holds, not the one it printed.
        ({"home_team": "Osasuna"}, {}, False),
        ({"home_team": "Osasuna"}, {"home_names": ["Osasuna"]}, True),
        # Two days out, and within the neighbouring midnight.
        ({}, {"kickoff_at": KICKOFF + timedelta(days=2)}, False),
        (
            {"prediction_date": date(2026, 12, 11)},
            {"kickoff_at": datetime(2026, 12, 12, 0, 30, tzinfo=UTC)},
            True,
        ),
        # The source's own kickoff contradicts the provider's.
        ({"source_kickoff_at": KICKOFF + timedelta(hours=3)}, {}, False),
        ({"competition": "Spain Segunda Division 2026/2027"}, {}, True),
        ({"competition": "Spain Segunda Division 2024/2025"}, {}, False),
        # The other way round is another match.
        ({"home_team": "Eibar", "away_team": "Pamplona"}, {}, False),
    ],
)
def test_a_held_observation_needs_the_matchers_own_agreement(
    source: dict[str, Any], observation: dict[str, Any], matched: bool
) -> None:
    assert _matched(_source(**source), **observation) is matched


def test_providers_must_agree_on_the_kickoff_and_the_strongest_is_replayed() -> None:
    soccerway = _held()
    fotmob = _held(provider_code="fotmob", kickoff_at=KICKOFF + timedelta(minutes=30))
    order = ["soccerway", "fotmob"]
    assert _agreed([fotmob, soccerway], order) is soccerway
    assert _agreed([fotmob], order) is fotmob
    late = _held(provider_code="fotmob", kickoff_at=KICKOFF + timedelta(hours=5))
    assert _agreed([soccerway, late], order) is None


def test_predictions_of_one_match_share_one_repair() -> None:
    candidates = [UUID(int=1), UUID(int=2)]
    base = {"source_code": "a", "prediction_date": KICKOFF.date(), "competition_text": "X",
            "home_team_text": "H", "away_team_text": "A"}  # fmt: skip
    rows = [
        base | {"category": "AMBIGUOUS", "candidate_fixture_ids": candidates},
        base | {"category": "AMBIGUOUS", "candidate_fixture_ids": candidates[::-1],
                "source_code": "b"},
        base | {"category": "AMBIGUOUS", "candidate_fixture_ids": candidates[:1]},
        base | {"category": "MISSING", "candidate_fixture_ids": []},
        base | {"category": "MISSING", "candidate_fixture_ids": []},
        base | {"category": "MISSING", "candidate_fixture_ids": [], "away_team_text": "B"},
    ]  # fmt: skip
    assert [len(case) for case in _cases(rows)] == [2, 1, 2, 1]


def test_a_near_miss_is_one_exact_team_on_the_sources_day() -> None:
    candidate = {"fixture_id": "f", "home_rule": "EXACT", "away_rule": None,
                 "date_relation": "SAME_DAY", "competition_relation": "COMPATIBLE",
                 "home_team": "Arsenal", "away_team": "Spurs"}  # fmt: skip
    assert _near_miss({"candidates": [candidate]}) == {
        "near_fixture_id": "f", "unmatched_side": "away", "catalogue_teams": ["Arsenal", "Spurs"]
    }  # fmt: skip
    for change in ({"date_relation": "ADJACENT_DAY"}, {"home_rule": "VARIANT"},
                   {"competition_relation": "CONFLICT"}):  # fmt: skip
        assert _near_miss({"candidates": [candidate | change]}) is None
    assert _near_miss({}) is None


@pytest.mark.parametrize(
    ("copy", "alias", "root", "refused"),
    [
        ("QSL Cup", "QSL", "Stars League", True),
        ("LaLiga", "La Liga", "La Liga", False),
        ("League Cup", "J-League Cup", "J-League Cup", False),
        ("Copa Libertadores", "Libertadores", "Libertadores", False),
    ],
)
def test_a_cup_is_not_a_copy_of_the_league_it_is_named_after(
    copy: str, alias: str, root: str, refused: bool
) -> None:
    pairs = [
        (a, b)
        for a in competition_name_variants(copy)
        for b in competition_name_variants(alias)
        if names_agree(a, b)
    ]
    assert all(_cup_beside_league(a, b, root) is refused for a, b in pairs)
    assert pairs or not refused


def test_candidate_contradictions_and_investigation_detail() -> None:
    clean = {"conflicting_evidence": ["COMPETITION_UNCONFIRMED"], "category_unconfirmed": False}
    assert _candidate_contradictions(clean) == []

    contradicted = {
        "conflicting_evidence": ["COMPETITION_CONFLICT", "KICKOFF_MISMATCH"],
        "category_unconfirmed": True,
        "orientation": "REVERSED",
    }
    assert _candidate_contradictions(contradicted) == [
        "CATEGORY_UNCONFIRMED",
        "COMPETITION_CONFLICT",
        "KICKOFF_MISMATCH",
        "ORIENTATION_REVERSED",
    ]

    detail = build_investigation_detail(
        source=_source(),
        evidence={"reason": "MULTIPLE_CANDIDATES", "candidates": [{"fixture_id": "f1"}]},
        providers_consulted=[{"provider": "api_football", "status": "OK"}],
        contradictions=["COMPETITION_CONFLICT"],
    )
    assert detail["candidates_examined"][0]["fixture_id"] == "f1"
    assert detail["providers_consulted"][0]["provider"] == "api_football"
    assert detail["contradictions"] == ["COMPETITION_CONFLICT"]
    assert detail["missing_evidence"] == "MULTIPLE_CANDIDATES"


def test_api_football_league_matching_for_range_batching() -> None:
    rows = [("La Liga", "Spain", "140", date(2026, 8, 1))]
    req = _source(competition="LaLiga", prediction_date=date(2026, 12, 12))
    assert _match_api_football_league(req, rows) == (140, 2026)


def test_curated_competition_aliases_cover_required_variations() -> None:
    all_names = {
        name
        for item in CURATED_COMPETITION_ALIASES
        for name in (*item.names, *(n for vals in item.aliases.values() for n in vals))
    }
    for expected in (
        "LaLiga",
        "La Liga",
        "FAW Welsh Cup",
        "Welsh Cup",
        "Bulgarian Cup",
        "David Kipiani Cup",
        "Georgian Cup",
        "Liga III - Serie 4",
        "Liga 3 - Seria 4",
    ):
        assert expected in all_names
