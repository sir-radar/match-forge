"""Tests for the BTFStats external prediction adapter and metadata preservation."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, date, datetime

import pytest
from football.product.external_prediction_providers import (
    SourceDateMismatchError,
    btfstats_page_url,
    parse_btfstats,
)
from football.product.external_prediction_sources import (
    ParserBrokenError,
    PredictionGroups,
    collect_sources,
)


def _sample_payload(payload_date: str = "2026-12-16") -> str:
    return json.dumps(
        {
            "date": payload_date,
            "timezone": "UTC",
            "fixtures": [
                {
                    "id": 2866923,
                    "ts": 1797323400,
                    "country": "Australia",
                    "league": "A-League Men",
                    "lid": 178,
                    "home": "Adelaide United",
                    "away": "Brisbane Roar Fc",
                    "hid": 4155,
                    "aid": 3974,
                    "tips": [
                        {
                            "p": "FT",
                            "type": 0,
                            "sel": "Away",
                            "o": 3.2,
                            "b": "bet365",
                            "at": 1797068881,
                            "ca": 1797120481,
                            "tier": "vip",
                            "free": False,
                            "vip": True,
                            "str": 10,
                            "e": "Brisbane Roar Fc 11 pts from the last 5",
                            "mp": 38,
                            "r": 1,
                            "tg": 1.8,
                        }
                    ],
                },
                {
                    "id": 3009771,
                    "ts": 1797361200,
                    "country": "England",
                    "league": "League Two",
                    "lid": 51,
                    "home": "Colchester",
                    "away": "Port Vale",
                    "hid": 101,
                    "aid": 102,
                    "tips": [
                        {
                            "p": "FT",
                            "type": 1,
                            "sel": "Over 2.5",
                            "o": 2.02,
                            "b": "pinnacle",
                            "at": 1797092881,
                            "tier": "free",
                            "free": True,
                            "vip": False,
                            "r": -1,
                        },
                        {
                            "p": "FT",
                            "type": 4,
                            "sel": "GG",
                            "o": 1.75,
                            "b": "1xbet",
                            "at": 1797092900,
                            "tier": "vip",
                            "free": False,
                            "vip": True,
                        },
                        {
                            "p": "HT",
                            "type": 1,
                            "sel": "Over 0.5",
                            "o": 1.38,
                            "b": "bet365",
                            "at": 1797093000,
                            "tier": "vip",
                            "free": False,
                            "vip": True,
                        },
                        {
                            "p": "FT",
                            "type": 99,
                            "sel": "Exotic Custom Pick",
                            "o": 4.5,
                            "b": "bet365",
                            "at": 1797093100,
                            "tier": "vip",
                        },
                    ],
                },
                {
                    "id": 9999999,
                    "ts": 1797361200,
                    "country": "Egypt",
                    "league": "Premier League",
                    "home": "Al Masry Sc",
                    "away": "Ghazl Al Mahalla",
                    "tips": [],
                },
            ],
        }
    )


def test_btfstats_page_url() -> None:
    assert (
        btfstats_page_url(date(2026, 12, 16), date(2026, 12, 16))
        == "https://www.btfstats.com/ajax/matchesData.php?date=2026-12-16&timezone=UTC"
    )


def test_parse_btfstats_markets_odds_and_metadata() -> None:
    rejected: Counter[str] = Counter()
    day = date(2026, 12, 16)
    url = btfstats_page_url(day, day)
    rows = parse_btfstats(_sample_payload(), day, url, rejected)

    assert not rejected
    assert len(rows) == 5

    away_row = rows[0]
    assert away_row.competition == "Australia: A-League Men"
    assert away_row.home_team == "Adelaide United"
    assert away_row.away_team == "Brisbane Roar Fc"
    assert away_row.market == "RESULT_1X2"
    assert away_row.selection == "AWAY_WIN"
    assert away_row.original_selection == "Away"
    assert away_row.provider_code == "btfstats"
    assert away_row.provider_fixture_id == "2866923"
    assert away_row.kickoff_at == datetime.fromtimestamp(1797323400, tz=UTC)
    assert away_row.source_odds == pytest.approx(3.2)
    assert away_row.source_bookmaker == "bet365"
    assert away_row.source_published_at == datetime.fromtimestamp(1797068881, tz=UTC)
    assert away_row.provider_metadata is not None
    assert away_row.provider_metadata["tier"] == "vip"
    assert away_row.provider_metadata["model_prob_pct"] == 38
    assert away_row.provider_metadata["provider_result_code"] == 1

    ou_row, btts_row, ht_row, unmapped_row = rows[1:]
    assert ou_row.market == "TOTAL_GOALS"
    assert ou_row.selection == "TOTAL_OVER_2_5"
    assert ou_row.provider_metadata is not None
    assert ou_row.provider_metadata["tier"] == "free"

    assert btts_row.market == "BTTS"
    assert btts_row.selection == "BTTS_YES"
    assert btts_row.original_selection == "GG"

    assert ht_row.market == "FIRST_HALF_TOTALS"
    assert ht_row.selection == "OVER_0_5"
    assert ht_row.original_selection == "HT Over 0.5"

    assert unmapped_row.market == "UNMAPPED"
    assert unmapped_row.selection == "Exotic Custom Pick"
    assert unmapped_row.original_selection == "Exotic Custom Pick"


def test_parse_btfstats_date_mismatch_and_invalid_json() -> None:
    day = date(2026, 12, 16)
    url = btfstats_page_url(day, day)
    with pytest.raises(SourceDateMismatchError):
        parse_btfstats(_sample_payload("2026-12-17"), day, url, Counter())

    with pytest.raises(ParserBrokenError):
        parse_btfstats("{bad json", day, url, Counter())

    with pytest.raises(ParserBrokenError):
        parse_btfstats(json.dumps({"date": "2026-12-16"}), day, url, Counter())


def test_btfstats_collect_sources_and_duplicate_dedup() -> None:
    day = date(2026, 12, 16)
    payload = _sample_payload()
    collections = collect_sources(
        day,
        requested_source="btfstats",
        today=day,
        fetcher=lambda _url: payload,
    )
    assert len(collections) == 1
    collection = collections[0]
    assert collection.source_code == "btfstats"
    assert collection.status == "ENABLED"
    assert collection.date_verified is True
    assert len(collection.rows) == 5

    groups = PredictionGroups()
    for row in collection.rows:
        groups.add(row)
        groups.add(row)
    assert groups.duplicates == 5
    assert len(groups.accepted()) == 5


@pytest.mark.parametrize("raw_id", [None, "", "   ", True])
def test_parse_btfstats_clears_provider_code_when_fixture_id_missing_or_blank(
    raw_id: object,
) -> None:
    day = date(2026, 12, 16)
    url = btfstats_page_url(day, day)
    fixture: dict[str, object] = {
        "ts": 1797323400,
        "country": "Australia",
        "league": "A-League Men",
        "home": "Adelaide United",
        "away": "Brisbane Roar Fc",
        "tips": [{"p": "FT", "type": 0, "sel": "Away", "o": 3.2, "b": "bet365"}],
    }
    if raw_id is not None:
        fixture["id"] = raw_id
    payload = json.dumps({"date": "2026-12-16", "timezone": "UTC", "fixtures": [fixture]})

    rows = parse_btfstats(payload, day, url, Counter())
    assert len(rows) == 1
    assert rows[0].provider_code is None
    assert rows[0].provider_fixture_id is None
    assert rows[0].market == "RESULT_1X2"
    assert rows[0].selection == "AWAY_WIN"
    assert rows[0].source_odds == pytest.approx(3.2)
    assert rows[0].source_bookmaker == "bet365"


def _scenario_payload(
    *,
    payload_date: str = "2026-12-16",
    fixtures: list[dict[str, object]],
) -> str:
    return json.dumps({"date": payload_date, "timezone": "UTC", "fixtures": fixtures})


def test_parse_btfstats_scenario_and_avg_goals_without_tips() -> None:
    day = date(2026, 12, 16)
    url = btfstats_page_url(day, day)
    payload = _scenario_payload(
        fixtures=[
            {
                "id": 2932032,
                "ts": 1797433200,
                "country": "Egypt",
                "league": "Premier League",
                "lid": 235,
                "home": "Al Mokawloon Al Arab",
                "away": "Modern Sport Fc",
                "hid": 109346,
                "aid": 100300,
                "status": "FIN",
                "score": "1-3",
                "ht": "1-0",
                "g5": [2.2, 2.2, 3, 2.2],
                "little": False,
                "card": {
                    "xh": 1.19,
                    "xa": 1,
                    "p1": 40,
                    "px": 29,
                    "p2": 31,
                    "o15": 64,
                    "o25": 37,
                    "o35": 18,
                    "bts": 44,
                    "sc": [1, 0],
                    "scp": 13,
                    "rule": "few",
                },
                "cardv": {
                    "xh": 1.35,
                    "xa": 1.25,
                    "sc": [1, 1],
                    "scp": 13,
                    "rule": "close",
                },
                "tips": [],
            },
            {
                "id": 3001001,
                "ts": 1797436800,
                "country": "Serbia",
                "league": "Prva Liga",
                "home": "Loznica",
                "away": "Fk Metalac",
                "g5": [2.4, 2.3],
                "little": True,
                "card": {"xh": 1.27, "xa": 1.01, "sc": [1, 0], "scp": 12, "rule": "few"},
                "tips": [],
            },
        ]
    )

    rejected: Counter[str] = Counter()
    rows = parse_btfstats(payload, day, url, rejected)
    assert not rejected
    assert len(rows) > 1

    scenario = next(r for r in rows if r.market == "CORRECT_SCORE")
    assert scenario.market == "CORRECT_SCORE"
    assert scenario.selection == "SCORE_1_0"
    assert scenario.original_selection == "Scenario 1-0"
    assert scenario.provider_code == "btfstats"
    assert scenario.provider_fixture_id == "2932032"
    assert scenario.kickoff_at == datetime.fromtimestamp(1797433200, tz=UTC)
    assert scenario.source_odds is None
    assert scenario.provider_metadata == {
        "provenance": "PROVIDER_NATIVE",
        "prediction_kind": "scenario",
        "scenario_score": "1-0",
        "scenario_prob_pct": 13.0,
        "scenario_rule": "few",
        "expected_goals": {"home": 1.19, "away": 1.0},
        "avg_goals": {
            "home_last5": 2.2,
            "away_last5": 2.2,
            "home_venue_last5": 3.0,
            "away_venue_last5": 2.2,
        },
        "card_probabilities": {
            "home_win_pct": 40.0,
            "draw_pct": 29.0,
            "away_win_pct": 31.0,
            "over_1_5_pct": 64.0,
            "over_2_5_pct": 37.0,
            "over_3_5_pct": 18.0,
            "btts_pct": 44.0,
        },
        "venue_scenario": {
            "score": "1-1",
            "prob_pct": 13.0,
            "rule": "close",
            "expected_goals": {"home": 1.35, "away": 1.25},
        },
        "provider_league_id": 235,
        "provider_home_id": 109346,
        "provider_away_id": 100300,
    }


@pytest.mark.parametrize(
    ("raw_sc", "expected_selection"),
    [
        ([2, 0], "SCORE_2_0"),
        ("2-1", "SCORE_2_1"),
        ("1–1", "SCORE_1_1"),
        ("0:0", "SCORE_0_0"),
        ({"home": 3, "away": 1}, "SCORE_3_1"),
    ],
)
def test_parse_btfstats_scenario_formats(raw_sc: object, expected_selection: str) -> None:
    day = date(2026, 12, 16)
    url = btfstats_page_url(day, day)
    payload = _scenario_payload(
        fixtures=[
            {
                "id": 101,
                "ts": 1797433200,
                "country": "Poland",
                "league": "Ekstraklasa",
                "home": "Jagiellonia Bialystok",
                "away": "Pogon Szczecin",
                "card": {"sc": raw_sc, "xh": 1.54, "xa": 1.19},
                "tips": [],
            }
        ]
    )
    rejected: Counter[str] = Counter()
    rows = parse_btfstats(payload, day, url, rejected)
    assert not rejected
    cs_rows = [r for r in rows if r.market == "CORRECT_SCORE"]
    assert len(cs_rows) == 1
    assert cs_rows[0].selection == expected_selection


def test_parse_btfstats_missing_and_malformed_scenario_fields() -> None:
    day = date(2026, 12, 16)
    url = btfstats_page_url(day, day)
    payload = _scenario_payload(
        fixtures=[
            {
                "id": 1,
                "ts": 1797433200,
                "country": "Egypt",
                "league": "Premier League",
                "home": "Team A",
                "away": "Team B",
                "g5": [2.1, 1.8],
                "card": {"xh": 1.1, "xa": 0.9},
                "tips": [],
            },
            {
                "id": 2,
                "ts": 1797433200,
                "country": "Egypt",
                "league": "Premier League",
                "home": "Team C",
                "away": "Team D",
                "card": "bad-card",
                "tips": [],
            },
            {
                "id": 3,
                "ts": 1797433200,
                "country": "Egypt",
                "league": "Premier League",
                "home": "Team E",
                "away": "Team F",
                "card": {"sc": [-1, 0]},
                "tips": [],
            },
        ]
    )
    rejected: Counter[str] = Counter()
    rows = parse_btfstats(payload, day, url, rejected)
    assert rows == []
    assert dict(rejected) == {"invalid_card": 1, "invalid_scenario": 1}


def test_parse_btfstats_tips_and_scenario_avoid_cs_conflict() -> None:
    day = date(2026, 12, 16)
    payload = _scenario_payload(
        fixtures=[
            {
                "id": 401,
                "ts": 1797433200,
                "country": "Spain",
                "league": "La Liga",
                "home": "Home A",
                "away": "Away A",
                "g5": [2.5, 2.0, 2.6, 1.9],
                "card": {"sc": [2, 1], "xh": 1.7, "xa": 1.1},
                "tips": [{"p": "FT", "type": 0, "sel": "Home", "o": 1.85, "b": "bet365"}],
            },
            {
                "id": 402,
                "ts": 1797433200,
                "country": "Spain",
                "league": "La Liga",
                "home": "Home B",
                "away": "Away B",
                "card": {"sc": [1, 0]},
                "tips": [{"p": "FT", "type": 9, "sel": "2-0", "o": 7.5, "b": "bet365"}],
            },
        ]
    )
    collections = collect_sources(
        day,
        requested_source="btfstats",
        today=day,
        fetcher=lambda _url: payload,
    )
    assert len(collections) == 1
    collection = collections[0]
    assert collection.status == "ENABLED"
    assert collection.conflicts == 0
    native_rows = [
        (r.home_team, r.market, r.selection)
        for r in collection.rows
        if (r.provider_metadata or {}).get("provenance") == "PROVIDER_NATIVE"
    ]
    assert native_rows == [
        ("Home A", "RESULT_1X2", "HOME_WIN"),
        ("Home A", "CORRECT_SCORE", "SCORE_2_1"),
        ("Home B", "CORRECT_SCORE", "SCORE_2_0"),
    ]
    # Home A has native RESULT_1X2=HOME_WIN matching 2-1, so no duplicate RESULT_1X2 is emitted.
    home_a_1x2 = [
        r for r in collection.rows if r.home_team == "Home A" and r.market == "RESULT_1X2"
    ]
    assert len(home_a_1x2) == 1
    assert home_a_1x2[0].source_odds == 1.85
    # Home B has native CS 2-0 overriding card.sc 1-0; derived markets come from 2-0.
    home_b_margin = next(
        r for r in collection.rows if r.home_team == "Home B" and r.market == "WINNING_MARGIN"
    )
    assert home_b_margin.selection == "HOME_BY_2"


def test_btfstats_error_states_and_historical_date() -> None:
    day = date(2026, 12, 16)
    past_day = date(2026, 12, 10)

    (empty_col,) = collect_sources(
        day, requested_source="btfstats", today=day, fetcher=lambda _url: ""
    )
    assert empty_col.status == "PARSER_BROKEN"

    (html_col,) = collect_sources(
        day,
        requested_source="btfstats",
        today=day,
        fetcher=lambda _url: "<html><body>503</body></html>",
    )
    assert html_col.status == "PARSER_BROKEN"

    def _timeout(_url: str) -> str:
        raise TimeoutError("timed out")

    (timeout_col,) = collect_sources(day, requested_source="btfstats", today=day, fetcher=_timeout)
    assert timeout_col.status == "TRANSPORT_FAILED"
    assert timeout_col.operational_error is True

    historical_payload = _scenario_payload(
        payload_date=past_day.isoformat(),
        fixtures=[
            {
                "id": 501,
                "ts": 1796890000,
                "country": "England",
                "league": "Premier League",
                "home": "Arsenal",
                "away": "Chelsea",
                "card": {"sc": [2, 1], "xh": 1.8, "xa": 1.0},
                "tips": [],
            }
        ],
    )
    (hist_col,) = collect_sources(
        past_day,
        requested_source="btfstats",
        today=day,
        fetcher=lambda _url: historical_payload,
    )
    assert hist_col.status == "ENABLED"
    assert hist_col.date_verified is True
    assert len(hist_col.rows) > 1
    cs_row = next(r for r in hist_col.rows if r.market == "CORRECT_SCORE")
    assert cs_row.prediction_date == past_day
    assert cs_row.selection == "SCORE_2_1"


def test_parse_btfstats_derived_provenance_conflicts_and_leakage_prevention() -> None:
    day = date(2026, 12, 16)
    url = btfstats_page_url(day, day)
    payload = _scenario_payload(
        fixtures=[
            {
                "id": 601,
                "ts": 1797433200,
                "country": "England",
                "league": "Championship",
                "lid": 12,
                "home": "Club One",
                "away": "Club Two",
                "hid": 101,
                "aid": 102,
                "status": "FIN",
                "score": "0-0",
                "ht": "0-0",
                "card": {
                    "sc": [1, 3],
                    "scp": 11,
                    "p1": 22,
                    "px": 24,
                    "p2": 54,
                    "o25": 62,
                    "bts": 58,
                },
                "tips": [
                    {"p": "FT", "type": 0, "sel": "Home", "o": 3.4, "b": "bet365"},
                    {"p": "FT", "type": 4, "sel": "GG", "o": 1.72, "b": "bet365"},
                ],
            },
            {
                "id": 602,
                "ts": 1797433200,
                "country": "England",
                "league": "Championship",
                "home": "Finished Only",
                "away": "No Card",
                "status": "FIN",
                "score": "4-1",
                "ht": "2-0",
                "card": None,
                "tips": [],
            },
        ]
    )
    collections = collect_sources(
        day,
        requested_source="btfstats",
        today=day,
        fetcher=lambda _url: payload,
    )
    assert len(collections) == 1
    col = collections[0]
    assert col.conflicts == 0
    assert all(r.home_team != "Finished Only" for r in col.rows)

    # Native 1X2 (HOME_WIN) conflicts with 1-3 (AWAY_WIN) -> native wins, conflict recorded.
    r1x2 = [r for r in col.rows if r.market == "RESULT_1X2"]
    assert len(r1x2) == 1
    assert r1x2[0].selection == "HOME_WIN"
    assert r1x2[0].source_odds == 3.4
    assert (r1x2[0].provider_metadata or {})["provenance"] == "PROVIDER_NATIVE"

    # Native BTTS (BTTS_YES) agrees with 1-3 -> single native row, no duplicate.
    btts_rows = [r for r in col.rows if r.market == "BTTS"]
    assert len(btts_rows) == 1
    assert btts_rows[0].selection == "BTTS_YES"
    assert btts_rows[0].source_odds == 1.72
    assert (btts_rows[0].provider_metadata or {})["provenance"] == "PROVIDER_NATIVE"

    cs = next(r for r in col.rows if r.market == "CORRECT_SCORE")
    assert cs.selection == "SCORE_1_3"
    assert (cs.provider_metadata or {})["derived_conflicts"] == [
        {
            "market": "RESULT_1X2",
            "slot": "",
            "derived_selection": "AWAY_WIN",
            "native_selection": "HOME_WIN",
        }
    ]

    # Derived TOTAL_GOALS lines must have SCORELINE_DERIVED provenance and no leaked odds/probs.
    over_25 = next(
        r
        for r in col.rows
        if r.market == "TOTAL_GOALS" and r.selection == "TOTAL_OVER_2_5"
    )
    assert over_25.source_odds is None
    assert over_25.source_bookmaker is None
    assert over_25.provider_metadata == {
        "provider_league_id": 12,
        "provider_home_id": 101,
        "provider_away_id": 102,
        "provenance": "SCORELINE_DERIVED",
        "derivation_method": "FULL_TIME_SCORELINE_DETERMINISTIC",
        "derivation_version": "scoreline-derivation-v1",
        "derived_from_market": "CORRECT_SCORE",
        "derived_from_selection": "SCORE_1_3",
        "predicted_scoreline": "1-3",
        "source_provider": "btfstats",
    }

    # Repeated parsing is idempotent in PredictionGroups.
    groups = PredictionGroups()
    for row in parse_btfstats(payload, day, url, Counter()):
        groups.add(row)
    for row in parse_btfstats(payload, day, url, Counter()):
        groups.add(row)
    assert not groups.conflicted
    assert len(groups.accepted()) == len(col.rows)
