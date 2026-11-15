from __future__ import annotations

from datetime import date

import pytest
from football.product.external_source_config import extract, validate_config
from football.product.external_source_http import SourceAccessError, _addresses, source_url
from football.product.external_source_inspection import candidate, inspect

DAY = date(2026, 11, 15)
FIELDS = {"home": "home", "away": "away", "date": "date", "selection": "prediction"}


@pytest.mark.parametrize(
    ("url", "html", "expected"),
    [
        (
            "https://freefootballpredictions.net/",
            """<div class="ffmp-table-wrap"><h3>Date 15.11.2026</h3>
            <table class="ffmp-picks-table"><tbody>
            <tr><td class="ffmp-col-match">Both Teams To Score</td>
                <td class="ffmp-col-score">Score Predictions</td></tr>
            <tr><td class="ffmp-col-match">Home FC - Away FC <span class="ffmp-odd">9.74</span></td>
                <td class="ffmp-col-score">2:1</td></tr>
            <tr><td class="ffmp-col-match">Accumulator</td>
                <td class="ffmp-col-score">Score Predictions</td></tr>
            <tr><td class="ffmp-col-match">Other FC - Rivals 1
                <span class="ffmp-odd">9.74</span></td>
                <td class="ffmp-col-score">2:0</td></tr></tbody></table></div>""",
            [("Home FC", "Away FC", "BTTS_YES"), ("Other FC", "Rivals", "HOME_WIN")],
        ),
        (
            "https://freesoccertips.eu/",
            """<table class="fst-tips-table"><thead><tr><th>
            <span class="fst-th-date">Date: 15.11.26</span></th><th>Odds</th></tr></thead><tbody>
            <tr><td class="fst-col-game"><a class="fst-game-link" href="/match/fixture/">
              <span class="fst-team1">Home FC</span> –
              <span class="fst-team2">Away FC</span></a></td>
            <td class="fst-col-prediction">Over 2.5 (2:1)</td>
            <td class="fst-col-odds">9.74</td></tr></tbody></table>""",
            [("Home FC", "Away FC", "TOTAL_OVER_2_5")],
        ),
    ],
)
def test_source_shapes_keep_odds_out(
    url: str, html: str, expected: list[tuple[str, str, str]]
) -> None:
    config, evidence = inspect(html, "text/html", "UTC")
    assert config is not None and evidence
    result = extract(html, config, DAY, url)
    assert result.passed and "9.74" not in repr(result)
    assert [(row.home_team, row.away_team, row.selection) for row in result.rows] == expected
    assert not extract(html, config, date(2026, 11, 14), url).passed


def test_json_duplicates_conflicts_and_unknown_picks() -> None:
    config = candidate("json", "data.predictions", FIELDS, timezone="UTC")
    body = """{"data":{"predictions":[
        {"home":"A","away":"B","date":"2026-11-15","prediction":"Home"},
        {"home":"A","away":"B","date":"2026-11-15","prediction":"Home"},
        {"home":"A","away":"B","date":"2026-11-15","prediction":"Away"},
        {"home":"C","away":"D","date":"2026-11-15","prediction":"9.74"}]}}"""
    result = extract(body, config, DAY, "https://example.com")
    assert result.duplicates == result.conflicts == 1
    assert result.rejected == {"unsupported market or selection": 1}
    assert not result.passed and not result.rows


def test_configuration_rejects_prices_and_unsanctioned_destinations() -> None:
    config = candidate("json", "", FIELDS, timezone="UTC")
    with pytest.raises(ValueError, match="Odds"):
        validate_config({**config, "fields": {**FIELDS, "selection": "odds"}})
    with pytest.raises(ValueError, match="Prices"):
        validate_config({**config, "aliases": {"9.74": "Home"}})
    with pytest.raises(ValueError, match="relative"):
        validate_config({**config, "page_path": "//example.net/"})
    with pytest.raises(ValueError, match="timezone"):
        validate_config({**config, "timezone": "Unknown/Timezone"})


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "https://127.0.0.1:4430",
        "https://127.0.0.1",
        "https://foo.local",
        "https://user@example.com",
    ],
)
def test_url_requires_public_https(url: str) -> None:
    with pytest.raises(ValueError):
        source_url(url)


def test_mixed_dns_answer_set_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *args, **kwargs: [
            (0, 0, 0, "", (address, 443)) for address in ("93.184.215.14", "192.168.1.1")
        ],
    )
    with pytest.raises(SourceAccessError, match="public internet"):
        _addresses("example.com")
