from __future__ import annotations

from datetime import date

import pytest
from football.product.external_source_config import Engine, extract, validate_config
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


@pytest.mark.parametrize(
    ("engine", "rows", "section", "body"),
    [
        ("csv", "", "", "home,away,date,prediction\nA,B,2026-11-15,Home"),
        (
            "xml",
            "pick",
            "",
            "<picks><pick><home>A</home><away>B</away><date>2026-11-15</date>"
            "<prediction>Home</prediction></pick></picks>",
        ),
        (
            "embedded_json",
            "picks",
            "script#fixture-picks",
            '<script type="application/ld+json" id="fixture-picks">'
            '{"picks":[{"home":"A","away":"B","date":"2026-11-15","prediction":"Home"}]}</script>',
        ),
    ],
)
def test_structured_formats_extract_only_approved_fields(
    engine: Engine,
    rows: str,
    section: str,
    body: str,
) -> None:
    config = candidate(engine, rows, FIELDS, timezone="UTC", section=section)
    result = extract(body, config, DAY, "https://example.com/")
    assert result.passed and result.rows[0].selection == "HOME_WIN"
    content_types = {"csv": "text/csv", "xml": "application/xml", "embedded_json": "text/html"}
    content_type = content_types[engine]
    proposed, _ = inspect(body, content_type, "UTC")
    assert proposed is not None
    assert proposed["engine"] == engine


def test_ambiguous_local_kickoff_requires_source_offset() -> None:
    day = date(2026, 11, 1)
    config = candidate(
        "json",
        "",
        {**FIELDS, "kickoff": "kickoff"},
        timezone="America/New_York",
    )
    body = (
        '[{"home":"A","away":"B","date":"2026-11-01","prediction":"Home",'
        '"kickoff":"2026-11-01T01:30:00"}]'
    )
    invalid = extract(body, config, day, "https://example.com/")
    assert not invalid.passed and not invalid.rows
    valid = extract(body.replace("01:30:00", "01:30:00-04:00"), config, day, "https://example.com/")
    assert valid.passed and valid.rows[0].kickoff_at is not None


def test_json_links_and_explicit_empty_days() -> None:
    config = candidate("json", "picks", FIELDS, timezone="UTC")
    config = validate_config({**config, "next_page": "paging.next", "empty": "empty"})
    result = extract(
        '{"picks":[],"empty":true,"paging":{"next":null}}',
        config,
        DAY,
        "https://example.com/",
    )
    assert result.passed and result.empty and result.next_page is None
    result = extract(
        '{"picks":[],"empty":false,"paging":{"next":"/page/2"}}',
        config,
        DAY,
        "https://example.com/",
    )
    assert not result.passed and result.next_page == "/page/2"


def test_rows_for_other_days_are_out_of_scope_not_rejected() -> None:
    config = candidate("json", "predictions", FIELDS, timezone="Africa/Lagos")
    body = (
        '{"predictions": ['
        '{"home": "A", "away": "B", "date": "2026-11-15", "prediction": "1"},'
        '{"home": "C", "away": "D", "date": "2026-11-16", "prediction": "X"},'
        '{"home": "E", "away": "F", "date": "", "prediction": "2"}]}'
    )
    result = extract(body, config, DAY, "https://example.com/picks")
    assert [row.home_team for row in result.rows] == ["A"]
    assert result.rejected == {"missing date": 1}
    other = extract(body, config, date(2026, 11, 17), "https://example.com/picks")
    assert not other.rows and other.rejected == {"missing date": 1}


def test_freesoccertips_incident_labels_keep_original_source_text() -> None:
    html = """
    <table class="fst-tips-table"><tr><th><span class="fst-th-date">Date: 19.11.26</span></th></tr>
      <tr><td><a class="fst-game-link" href="/match/dobrudzha-fratria/">
        <span class="fst-team1">Dobrudzha</span> – <span class="fst-team2">Fratria</span></a></td>
        <td class="fst-col-prediction">X2 DC (1:1)</td><td class="fst-col-odds">1.22</td></tr>
    </table>
    <table class="fst-tips-table"><tr><th><span class="fst-th-date">Date: 20.11.26</span></th></tr>
      <tr><td><a class="fst-game-link" href="/match/arminia-magdeburg/">
        <span class="fst-team1">Arminia Bielefeld</span> –
        <span class="fst-team2">1. FC Magdeburg</span></a></td>
        <td class="fst-col-prediction">BTTS Yes (2:1)</td><td class="fst-col-odds">1.53</td></tr>
      <tr><td><span class="fst-team1">Other FC</span> – <span class="fst-team2">Rivals</span></td>
        <td class="fst-col-prediction">Mystery Special (1:0)</td></tr>
    </table>
    """
    config, _ = inspect(html, "text/html", "Africa/Lagos")
    assert config is not None and config["aliases"] == {}
    url = "https://freesoccertips.eu/"
    prior = extract(html, config, date(2026, 11, 19), url)
    assert prior.passed and prior.detected == 1
    assert [(row.selection, row.original_selection) for row in prior.rows] == [
        ("DRAW_OR_AWAY", "X2 DC (1:1)")
    ]
    incident = extract(html, config, date(2026, 11, 20), url)
    assert not incident.passed and incident.detected == 2
    assert incident.rejected == {"unsupported market or selection": 1}
    assert [(row.selection, row.original_selection) for row in incident.rows] == [
        ("BTTS_YES", "BTTS Yes (2:1)")
    ]
    unavailable = extract(html, config, date(2026, 11, 18), url)
    assert unavailable.outside_window and not unavailable.passed and not unavailable.rejected


def test_distinct_native_fixture_references_survive_same_team_names() -> None:
    config = candidate("json", "picks", {**FIELDS, "reference": "ref"}, timezone="UTC")
    rows = [
        '{"home":"A","away":"B","date":"2026-11-15","prediction":"Home","ref":"/a"}',
        '{"home":"A","away":"B","date":"2026-11-15","prediction":"Away","ref":"/b"}',
    ]
    result = extract('{"picks":[' + ",".join(rows) + "]}", config, DAY, "https://example.com")
    assert result.passed
    assert [row.selection for row in result.rows] == ["HOME_WIN", "AWAY_WIN"]
