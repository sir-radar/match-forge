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
