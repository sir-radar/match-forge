"""R09_STATS: reconciliation never averages, never picks, and keeps scope and capture apart."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from football.product.fixture_statistic_reconciliation import (
    ACCEPTED,
    DISPUTED,
    NOT_COMPARABLE,
    SINGLE_SOURCE,
    FinalObservation,
    StoredResource,
    decide,
    event_observations,
    provider_family,
    statistics_observations,
)

T0 = datetime(2026, 11, 1, 18, tzinfo=UTC)


def _obs(
    provider: str,
    home: int,
    away: int,
    *,
    definition: str | None = None,
    minutes: int = 0,
    extra: bool = False,
) -> FinalObservation:
    return FinalObservation(
        uuid4(),
        provider,
        definition or f"{provider}:statistics.corners",
        home,
        away,
        T0 + timedelta(minutes=minutes),
        extra,
    )


def _resource(payload: Mapping[str, Any], *, final: bool = True) -> StoredResource:
    return StoredResource(uuid4(), "fotmob", "123", uuid4(), uuid4(), payload, final)


def test_independent_agreement_is_accepted_and_one_family_is_single_source() -> None:
    accepted = decide([_obs("fotmob", 5, 3), _obs("pitchapi", 5, 3)], score_basis="REGULATION_90")
    assert accepted is not None
    assert (accepted["disposition"], accepted["home_value"], accepted["away_value"]) == (
        ACCEPTED,
        5,
        3,
    )
    assert accepted["provider_families"] == ["fotmob", "pitchapi"]
    single = decide([_obs("football_data_uk", 6, 2)], score_basis=None)
    assert single is not None and single["disposition"] == SINGLE_SOURCE


def test_disagreement_is_disputed_without_a_value() -> None:
    disputed = decide(
        [_obs("fotmob", 5, 3), _obs("pitchapi", 6, 3), _obs("football_data_uk", 6, 3)],
        score_basis="REGULATION_90",
    )
    assert disputed is not None
    # Two of three agreeing is not a majority vote: the metric stays disputed.
    assert disputed["disposition"] == DISPUTED
    assert disputed["home_value"] is None and disputed["away_value"] is None
    assert len(disputed["evidence"]) == 3


def test_same_feed_providers_never_corroborate() -> None:
    assert provider_family("flashscore") == provider_family("soccerway")
    same = decide([_obs("soccerway", 4, 4), _obs("flashscore", 4, 4)], score_basis=None)
    assert same is not None and same["disposition"] == SINGLE_SOURCE


def test_a_provider_whose_own_definitions_disagree_is_disputed() -> None:
    decision = decide(
        [
            _obs("fotmob", 2, 1, definition="fotmob:statistics.yellow_cards"),
            _obs("fotmob", 3, 1, definition="fotmob:events.player_cards"),
        ],
        score_basis=None,
    )
    assert decision is not None
    assert (decision["disposition"], decision["reason"]) == (
        DISPUTED,
        "FAMILY_DEFINITIONS_DISAGREE",
    )


def test_a_later_final_capture_supersedes_but_stays_cited() -> None:
    early, late = _obs("fotmob", 4, 3), _obs("fotmob", 5, 3, minutes=30)
    decision = decide([late, early, _obs("pitchapi", 5, 3)], score_basis=None)
    assert decision is not None and decision["disposition"] == ACCEPTED
    assert str(early.observation_id) in decision["observation_ids"]
    flags = {item["observation_id"]: item["superseded"] for item in decision["evidence"]}
    assert flags[str(early.observation_id)] and not flags[str(late.observation_id)]


def test_extra_time_is_not_comparable() -> None:
    for basis, extra in (("EXTRA_TIME", False), ("PENALTY_SHOOTOUT", False), (None, True)):
        decision = decide(
            [_obs("fotmob", 9, 7, extra=extra), _obs("pitchapi", 9, 7)], score_basis=basis
        )
        assert decision is not None and decision["disposition"] == NOT_COMPARABLE
        assert decision["home_value"] is None


def test_statistics_projection_keeps_full_match_counts_and_capture_state() -> None:
    payload = {
        "statistics": [
            {"metric": "corners", "period": "FULL_MATCH", "home": 5, "away": 2},
            {"metric": "corners", "period": "FIRST_HALF", "home": 3, "away": 1},
            {"metric": "yellow_cards", "period": "FULL_MATCH", "home": "2", "away": None},
            {"metric": "red_cards", "period": "FULL_MATCH", "home": 0, "away": 0},
            {"metric": "shots", "period": "FULL_MATCH", "home": 9, "away": 4},
        ]
    }
    rows = statistics_observations(_resource(payload, final=False))
    assert [(r["metric"], r["home_value"], r["away_value"]) for r in rows] == [
        ("corners", 5, 2),
        ("red_cards", 0, 0),
    ]
    assert {r["capture_state"] for r in rows} == {"PROVISIONAL"}
    assert rows[0]["original"]["extra_time_periods"] is False
    extra = {
        "statistics": [*payload["statistics"], {"metric": "corners", "period": "FIRSTEXTRAHALF"}]
    }
    assert statistics_observations(_resource(extra))[0]["original"]["extra_time_periods"] is True


def test_events_split_second_yellow_and_exclude_staff_cards() -> None:
    def card(kind: str, home: bool, player: str | None = "p") -> dict[str, object]:
        return {"type": "Card", "card": kind, "isHome": home, "player": {"id": player}}

    payload = {
        "events": {
            "events": [
                card("Yellow", True),
                card("Yellow", True),
                card("YellowRed", True),
                card("Red", False),
                card("Yellow", False, player=None),
                {"type": "Goal", "isHome": True},
            ]
        }
    }
    rows = {
        r["metric"]: (r["home_value"], r["away_value"])
        for r in event_observations(_resource(payload))
    }
    assert rows == {
        "yellow_cards": (3, 0),
        "red_cards": (1, 1),
        "second_yellow_red_cards": (1, 0),
        "straight_red_cards": (0, 1),
    }
    assert event_observations(_resource({"events": {"events": [{"type": "Goal"}]}})) == []
    unknown = {"events": [{"type": "Card", "card": "Orange", "isHome": True}]}
    assert event_observations(_resource(unknown)) == []
    assert isinstance(_resource(payload).fixture_id, UUID)
