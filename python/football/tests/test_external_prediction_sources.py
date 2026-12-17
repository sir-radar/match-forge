from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from football.product.external_prediction_sources import (
    ParserBrokenError,
    collect_sources,
    parse_1960tips,
    parse_matchoutlook,
    parse_r2bet,
    parse_slybet,
)

TARGET_DATE = date(2026, 9, 30)


def test_r2bet_parser_extracts_dated_fixture_and_market() -> None:
    html = """
    <section><h2>Best Picks</h2><p>30th , Wed Sep 2026</p>
    <article>
      <div data-link="https://r2bet.com/match/1"><p>UEFA U21 Championship</p><p>17:00</p></div>
      <div class="teams"><p>Poland U21</p><svg></svg><p>Sweden U21</p></div>
      <div data-link="https://r2bet.com/match/1"><p>Odds: <span>1.41</span></p>
        <p>Pick: <span>Home(1)</span></p></div>
    </article>
    <article>
      <div data-link="https://r2bet.com/match/2"><p>Spain La Liga</p><p>19:00</p></div>
      <div class="teams"><p>Valencia</p><svg></svg><p>Villarreal</p></div>
      <div data-link="https://r2bet.com/match/2"><p>Odds: <span>1.90</span></p>
        <p>Pick: <span>Asian Handicap -1.5</span></p></div>
    </article>
    </section>
    """

    rows = parse_r2bet(html, TARGET_DATE, "https://r2bet.com/picks")

    assert [(row.competition, row.home_team, row.away_team) for row in rows] == [
        ("UEFA U21 Championship", "Poland U21", "Sweden U21"),
        ("Spain La Liga", "Valencia", "Villarreal"),
    ]
    assert (rows[0].market, rows[0].selection) == ("RESULT_1X2", "HOME_WIN")
    assert (rows[1].market, rows[1].selection) == ("UNMAPPED", "Asian Handicap -1.5")
    assert rows[0].original_date_text == "30th , Wed Sep 2026"
    assert rows[0].fixture_reference_url == "https://r2bet.com/match/1"
    assert rows[0].source_kickoff_text == "17:00"
    assert rows[0].provider_fixture_id is None


def test_r2bet_parser_excludes_recent_winnings() -> None:
    html = """
    <section>
      <header><h2>Best Picks</h2><p>30th , Wed Sep 2026</p></header>
      <article><p>England Premier League</p><p>15:00</p><p>Arsenal</p><p>Chelsea</p>
        <p>Odds: <span>1.60</span></p><p>Pick: <span>Home(1)</span></p></article>
    </section>
    <section>
      <h2>Recent Winnings</h2>
      <article><p>Spain La Liga</p><p>29/09/2026</p><p>Valencia</p><p>Villarreal</p>
        <p>Odds: <span>1.80</span></p><p>Pick: <span>Over 2.5</span></p></article>
    </section>
    """

    rows = parse_r2bet(html, TARGET_DATE, "https://r2bet.com/picks")

    assert [(row.home_team, row.away_team) for row in rows] == [("Arsenal", "Chelsea")]


def test_1960tips_parser_selects_structured_public_tip() -> None:
    html = """
    <h1>Today's Football Predictions — Wed, 30 Sep 2026</h1>
    <div class="caz-b-tip" id="m0-tip-date-1">
      <div class="table-row"><div class="tb-league">ENG NL</div>
        <div class="tb-match">Eastleigh vs Southend United</div>
        <div class="tb-tip">X2</div></div>
      <div class="table-row"><div class="tb-league">Spain La Liga</div>
        <div class="tb-match">Valencia vs Villarreal</div>
        <div class="tb-tip">Draw No Bet</div></div>
    </div>
    """

    rows = parse_1960tips(html, TARGET_DATE, "https://www.1960tips.com/todays-predictions")

    assert len(rows) == 2
    assert (rows[0].competition, rows[0].home_team, rows[0].away_team) == (
        "ENG NL",
        "Eastleigh",
        "Southend United",
    )
    assert (rows[0].market, rows[0].selection) == ("DOUBLE_CHANCE", "DRAW_OR_AWAY")
    assert (rows[1].market, rows[1].selection) == ("UNMAPPED", "Draw No Bet")


def test_slybet_parser_emits_each_supported_market() -> None:
    html = """
    <table class="smp-picks-table"><thead><tr><th class="smp-col-date">30.09.26</th></tr></thead>
      <tbody><tr><td class="smp-col-date"><img alt="England" /></td>
        <td class="smp-col-teams"><span class="smp-team1">Eastleigh</span>
          <span class="smp-team2">Southend</span></td>
        <td class="smp-col-1x2">1X</td><td class="smp-col-ou">+2.5</td>
        <td class="smp-col-btts">Yes</td></tr>
      <tr><td class="smp-col-date"><img alt="Spain" /></td>
        <td class="smp-col-teams"><span class="smp-team1">Valencia</span>
          <span class="smp-team2">Villarreal</span></td>
        <td class="smp-col-1x2">Draw No Bet</td><td class="smp-col-ou">Over 3.5</td>
        <td class="smp-col-btts">No</td></tr></tbody>
    </table>
    """

    rows = parse_slybet(html, TARGET_DATE, "https://slybet.net/")

    assert {(row.market, row.selection) for row in rows} == {
        ("DOUBLE_CHANCE", "HOME_OR_DRAW"),
        ("TOTAL_GOALS", "TOTAL_OVER_2_5"),
        ("BTTS", "BTTS_YES"),
        ("RESULT_1X2", "Draw No Bet"),
        ("TOTAL_GOALS", "TOTAL_OVER_3_5"),
        ("BTTS", "BTTS_NO"),
    }
    assert {row.competition for row in rows} == {"England", "Spain"}


def test_slybet_collection_merges_unique_rows_across_dated_pages() -> None:
    requested_urls: list[str] = []
    pages = {
        "https://slybet.net/": """
          <table class="smp-picks-table"><th class="smp-col-date">30.09.26</th>
            <tr><td class="smp-col-date"><img alt="England" /></td>
              <td><span class="smp-team1">Eastleigh</span>
                <span class="smp-team2">Southend</span></td>
              <td class="smp-col-1x2">1X</td></tr></table>
        """,
        "https://slybet.net/football-predictions/": """
          <table class="smp-picks-table"><th class="smp-col-date">29.09.26</th></table>
          <table class="smp-picks-table"><th class="smp-col-date">30.09.26</th>
            <tr><td class="smp-col-date"><img alt="England" /></td>
              <td><span class="smp-team1">Eastleigh</span>
                <span class="smp-team2">Southend</span></td>
              <td class="smp-col-1x2">1X</td></tr>
            <tr><td class="smp-col-date"><img alt="Spain" /></td>
              <td><span class="smp-team1">Valencia</span>
                <span class="smp-team2">Villarreal</span></td>
              <td class="smp-col-1x2">2</td></tr></table>
        """,
    }

    def fetch(url: str) -> str:
        requested_urls.append(url)
        return pages[url]

    result = collect_sources(
        TARGET_DATE, requested_source="slybet", fetcher=fetch, today=TARGET_DATE
    )[0]

    assert requested_urls == ["https://slybet.net/", "https://slybet.net/football-predictions/"]
    assert result.status == "ENABLED"
    assert [(row.home_team, row.away_team, row.selection) for row in result.rows] == [
        ("Eastleigh", "Southend", "HOME_OR_DRAW"),
        ("Valencia", "Villarreal", "AWAY_WIN"),
    ]
    assert result.rows[0].source_page == "https://slybet.net/"


def test_slybet_collection_falls_back_to_predictions_page_for_current_date() -> None:
    pages = {
        "https://slybet.net/": (
            '<table class="smp-picks-table"><th class="smp-col-date">29.09.26</th></table>'
        ),
        "https://slybet.net/football-predictions/": """
          <table class="smp-picks-table"><th class="smp-col-date">30.09.26</th>
            <tr><td class="smp-col-date"><img alt="Spain" /></td>
              <td><span class="smp-team1">Valencia</span>
                <span class="smp-team2">Villarreal</span></td>
              <td class="smp-col-1x2">2</td></tr></table>
        """,
    }

    result = collect_sources(
        TARGET_DATE,
        requested_source="slybet",
        fetcher=pages.__getitem__,
        today=TARGET_DATE,
    )[0]

    assert [(row.home_team, row.away_team, row.selection) for row in result.rows] == [
        ("Valencia", "Villarreal", "AWAY_WIN"),
    ]
    assert result.source_page == "https://slybet.net/football-predictions/"


def test_matchoutlook_parser_preserves_unmapped_public_selections() -> None:
    html = """
    <h1>Today's Football Predictions</h1>
    <div id="today-div">
      <div class="match-section"><div class="match-title">UEFA Champions League <b>17:00</b></div>
        <div class="match-content"><b>SK Brann</b><b>vs</b><b>HJK Helsinki</b>
          <b class="our-bet">Best Bet: <b>Home win</b></b></div></div>
      <div class="match-section"><div class="match-title">England National League</div>
        <div class="match-content"><b>Eastleigh</b><b>vs</b><b>Southend</b>
          <b class="our-bet">Best Bet: <b>Over 1.5</b></b></div></div>
      <div class="match-section"><div class="match-title">Egypt Cup <b>18:00</b></div>
        <div class="match-content"><b>Ceramica Cleopatra</b><b>vs</b><b>Al-Masry</b>
          <b class="our-bet">Best Bet: <b>Under 3.5</b></b></div></div>
      <div class="match-section"><div class="match-title">Spain La Liga</div>
        <div class="match-content"><b>Valencia</b><b>vs</b><b>Villarreal</b>
          <b class="our-bet">Best Bet: <b>Asian Handicap -1.5</b></b></div></div>
    </div>
    """

    rows = parse_matchoutlook(
        html, TARGET_DATE, "https://www.matchoutlook.com/todays-football-predictions"
    )

    assert [
        (row.competition, row.home_team, row.away_team, row.market, row.selection) for row in rows
    ] == [
        ("UEFA Champions League", "SK Brann", "HJK Helsinki", "RESULT_1X2", "HOME_WIN"),
        (
            "England National League",
            "Eastleigh",
            "Southend",
            "TOTAL_GOALS",
            "TOTAL_OVER_1_5",
        ),
        ("Egypt Cup", "Ceramica Cleopatra", "Al-Masry", "TOTAL_GOALS", "TOTAL_UNDER_3_5"),
        ("Spain La Liga", "Valencia", "Villarreal", "UNMAPPED", "Asian Handicap -1.5"),
    ]


def test_collection_enables_source_when_only_selection_is_unmapped() -> None:
    html = """
    <h1>Today's Football Predictions</h1>
    <div id="today-div"><div class="match-section">
      <div class="match-title">Spain La Liga</div>
      <div class="match-content"><b>Valencia</b><b>vs</b><b>Villarreal</b>
        <b class="our-bet">Best Bet: <b>Asian Handicap -1.5</b></b></div>
    </div></div>
    """

    result = collect_sources(
        TARGET_DATE,
        requested_source="matchoutlook",
        fetcher=lambda _: html,
        today=TARGET_DATE,
    )[0]

    assert result.status == "ENABLED"
    assert [(row.market, row.selection) for row in result.rows] == [
        ("UNMAPPED", "Asian Handicap -1.5")
    ]


def test_collection_isolates_source_failure_and_keeps_forebet_disabled() -> None:
    pages = {
        "r2bet.com": "<section><h2>Best Picks</h2><p>30th , Wed Sep 2026</p></section>",
        "slybet.net": "".join(
            (
                '<table class="smp-picks-table">',
                '<th class="smp-col-date">30.09.26</th></table>',
            )
        ),
        "matchoutlook.com": "<html><body>layout changed</body></html>",
        "freepickz.com": "<html><body>layout changed</body></html>",
        "freesupertips.eu": "<html><body>layout changed</body></html>",
        "soccervital.com": "<html><body>layout changed</body></html>",
        "predictz.com": "<html><body>layout changed</body></html>",
        "statarea.com": "<html><body>layout changed</body></html>",
        "eaglepredict.com": "<html><body>layout changed</body></html>",
    }

    def fetch(url: str) -> str:
        if "1960tips" in url:
            raise OSError("temporary network failure")
        return next(body for host, body in pages.items() if host in url)

    results = collect_sources(TARGET_DATE, fetcher=fetch, today=TARGET_DATE)

    statuses = {result.source_code: result.status for result in results}
    assert statuses == {
        "r2bet": "NO_PREDICTIONS",
        "tips1960": "TRANSPORT_FAILED",
        "freepickz_com": "PARSER_BROKEN",
        "freesupertips_eu": "PARSER_BROKEN",
        "slybet": "NO_PREDICTIONS",
        "matchoutlook": "PARSER_BROKEN",
        "soccervital": "PARSER_BROKEN",
        "predictz": "PARSER_BROKEN",
        "statarea": "PARSER_BROKEN",
        "eaglepredict": "PARSER_BROKEN",
        "forebet": "TECHNICALLY_UNAVAILABLE",
    }


def test_collection_source_filter_fetches_only_requested_source() -> None:
    requested_urls: list[str] = []

    def fetch(url: str) -> str:
        requested_urls.append(url)
        return '<table class="smp-picks-table"><th class="smp-col-date">30.09.26</th></table>'

    results = collect_sources(
        TARGET_DATE, requested_source="slybet", fetcher=fetch, today=TARGET_DATE
    )

    assert [result.source_code for result in results] == ["slybet"]
    assert requested_urls == ["https://slybet.net/", "https://slybet.net/football-predictions/"]


@pytest.mark.parametrize(
    "displayed,target",
    [
        ("29th, Thu Oct 2026", date(2026, 10, 30)),
        ("31st, Thu Dec 2026", date(2027, 1, 1)),
        ("31st, Tue Feb 2026", date(2026, 2, 28)),
        ("malformed", date(2026, 10, 30)),
    ],
)
def test_r2bet_rejects_wrong_or_malformed_full_source_date(displayed: str, target: date) -> None:
    html = (
        f"<section><h2>Best Picks</h2><p>{displayed}</p>"
        "<article><p>League</p><p>Home</p><p>Away</p>"
        "<p>Odds: 1.2</p><p>Pick: 1</p></article></section>"
    )
    with pytest.raises(ParserBrokenError):
        parse_r2bet(html, target, "https://example.test")


@pytest.mark.parametrize(
    "displayed,target",
    [
        ("11 Oct 2026", date(2026, 10, 1)),
        ("21 Oct 2026", date(2026, 10, 1)),
        ("31 Oct 2026", date(2026, 10, 1)),
        ("31 Dec 2026", date(2027, 1, 1)),
        ("31 Feb 2026", date(2026, 2, 28)),
        ("unknown", date(2026, 10, 1)),
    ],
)
def test_1960tips_rejects_wrong_or_malformed_full_source_date(displayed: str, target: date) -> None:
    html = (
        f"<h1>Predictions {displayed}</h1><div class='table-row'>"
        "<span class='tb-league'>L</span><span class='tb-match'>H vs A</span>"
        "<span class='tb-tip'>1</span></div>"
    )
    with pytest.raises(ParserBrokenError):
        parse_1960tips(html, target, "https://example.test")


def test_collector_preserves_verified_namespace_and_holds_conflicting_links() -> None:
    html = """
    <h1>Today's Football Predictions — Wed, 30 Sep 2026</h1>
    <div class="table-row"><div class="tb-league">League</div>
      <div class="tb-match">
        <a href="https://api.pitchapi.dev/v1/matches/m_B8x2K9">Home vs Away</a></div>
      <div class="tb-tip">1</div>{additional}</div>
    """
    page = "https://www.1960tips.com/todays-predictions"
    valid = parse_1960tips(html.format(additional=""), TARGET_DATE, page)[0]
    assert (valid.provider_code, valid.provider_fixture_id) == ("pitchapi", "m_B8x2K9")
    conflict = parse_1960tips(
        html.format(
            additional='<a href="https://api.football-data.org/v4/matches/330299">Match</a>'
        ),
        TARGET_DATE,
        page,
    )[0]
    assert conflict.provider_fixture_id is None
    assert len(conflict.conflicting_fixture_references) == 2


def test_1960tips_uses_gmt_and_returns_explicit_publishing_notice() -> None:
    requested = []
    html = """
    <h1>Today's Football Predictions — Wed, 30 Sep 2026</h1>
    <p>Tips for Today's Matches are being added...</p>
    """

    def fetch(url: str) -> str:
        requested.append(url)
        return html

    result = collect_sources(
        TARGET_DATE,
        requested_source="tips1960",
        fetcher=fetch,
        today=date(2026, 10, 1),
        observed_at=datetime(2026, 9, 30, 23, 30, tzinfo=UTC),
    )[0]
    assert requested == ["https://www.1960tips.com/todays-predictions"]
    assert result.status == "NOT_YET_PUBLISHED" and result.error and not result.rows


def test_source_without_historical_page_returns_date_specific_unavailability() -> None:
    def forbidden_fetch(_: str) -> str:
        pytest.fail("Relative source should not request an unsupported date")

    relative = collect_sources(
        TARGET_DATE,
        requested_source="matchoutlook",
        today=date(2026, 10, 2),
        fetcher=forbidden_fetch,
    )[0]
    assert relative.status == "NO_DATE_PAGE" and relative.error

    slybet = collect_sources(
        TARGET_DATE,
        requested_source="slybet",
        today=date(2026, 10, 2),
        fetcher=lambda _: '<table class="smp-picks-table"><th>02.10.26</th></table>',
    )[0]
    assert slybet.status == "NO_DATE_PAGE" and slybet.error


def test_custom_source_reports_malformed_rows_with_valid_picks() -> None:
    html = """
    <section><h2>Best Picks</h2><p>30th , Wed Sep 2026</p>
      <article><p>League</p><p>Home</p><p>Away</p><p>Odds: 1.4</p><p>Pick: Home(1)</p></article>
      <article><p>Missing fixture information</p><p>Pick: Away(2)</p></article>
    </section>
    """
    result = collect_sources(
        TARGET_DATE,
        requested_source="r2bet",
        today=TARGET_DATE,
        fetcher=lambda _: html,
    )[0]
    assert result.status == "PARTIAL" and result.detected == 2
    assert result.rejected == {"missing R2Bet fixture fields or pick": 1}
    assert len(result.rows) == 1 and result.rows[0].original_selection == "Home(1)"


def test_transport_failure_with_valid_source_fallback_is_operational_partial() -> None:
    from email.message import Message
    from urllib.error import HTTPError

    from football.providers.base import ProviderFetchError

    html = """
    <table class="smp-picks-table"><th>30.09.26</th>
      <tr><td><span class="smp-team1">Home</span><span class="smp-team2">Away</span></td>
        <td class="smp-col-1x2">2</td></tr>
    </table>
    """

    def fetch(url: str) -> str:
        if url == "https://slybet.net/":
            raise ProviderFetchError("private transport diagnostics") from HTTPError(
                url, 429, "Rate limit", Message(), None
            )
        return html

    result = collect_sources(
        TARGET_DATE, requested_source="slybet", today=TARGET_DATE, fetcher=fetch
    )[0]
    assert result.status == "PARTIAL" and result.operational_error
    assert result.error == "Source returned HTTP 429"
    assert [row.selection for row in result.rows] == ["AWAY_WIN"]


@pytest.mark.parametrize(
    "source,page,html,original,market,selection",
    [
        (
            "freepickz_com",
            "https://freepickz.com/",
            """
            <table><tr><th>30 Sep 26</th><th>Game</th><th>Pickz</th></tr>
            <tr><td></td><td>Home – Away</td><td>Home Win or Draw</td></tr></table>
        """,
            "Home Win or Draw",
            "DOUBLE_CHANCE",
            "HOME_OR_DRAW",
        ),
        (
            "freesupertips_eu",
            "https://freesupertips.eu/next-days-predictions/",
            """
            <table><tr><th></th><th>30 Sep 26 Free Super Tips</th>
            <th>Predictions</th><th>Odds</th></tr>
            <tr><td></td><td>Home – Away</td><td>+2.5</td><td>1.48</td></tr></table>
        """,
            "+2.5",
            "TOTAL_GOALS",
            "TOTAL_OVER_2_5",
        ),
        (
            "freesupertips_eu",
            "https://freesupertips.eu/next-days-predictions/",
            """
            <table><tr><th></th><th>29 Sep 26 Free Super Tips</th><th>Predictions</th></tr>
            <tr><td></td><td>Other – Fixture</td><td>1</td></tr></table>
            <table><tr><th></th><th>30 Sep 26 Free Super Tips</th><th>Predictions</th></tr>
            <tr><td></td><td>Home – Away</td><td>BTTS Yes</td></tr></table>
        """,
            "BTTS Yes",
            "BTTS",
            "BTTS_YES",
        ),
    ],
)
def test_new_source_extracts_dated_pick_and_preserves_original_text(
    source: str, page: str, html: str, original: str, market: str, selection: str
) -> None:
    (result,) = collect_sources(
        TARGET_DATE, requested_source=source, fetcher=lambda _: html, today=TARGET_DATE
    )
    assert (result.status, result.detected, result.date_verified) == ("ENABLED", 1, True)
    (row,) = result.rows
    assert (row.source_page, row.prediction_date) == (page, TARGET_DATE)
    assert (row.home_team, row.away_team) == ("Home", "Away")
    assert (row.original_selection, row.market, row.selection) == (original, market, selection)


def test_freepickz_archive_uses_the_pick_column_and_never_reads_the_score_as_a_pick() -> None:
    html = """<table class="wpdtSimpleTable">
      <tr><th></th><th>Game</th><th>Tip/Odds</th><th>Score</th></tr>
      <tr><td>30/09/26</td><td>Home - Away</td><td>O2.5 1.60</td><td>1:0 LOST</td></tr>
      <tr><td>29/09/26</td><td>Other - Fixture</td><td>U2.5 1.70</td><td>1:0 WON</td></tr>
    </table>"""
    (result,) = collect_sources(
        TARGET_DATE,
        requested_source="freepickz_com",
        fetcher=lambda _: html,
        today=date(2026, 10, 1),
    )
    assert (result.status, result.detected) == ("ENABLED", 1)
    (pick,) = result.rows
    assert (pick.original_date_text, pick.original_selection) == ("30/09/26", "O2.5 1.60")
    assert (pick.market, pick.selection, pick.kickoff_at) == (
        "TOTAL_GOALS",
        "TOTAL_OVER_2_5",
        None,
    )


def test_slybet_uses_discovered_archive_only_for_a_missing_past_date() -> None:
    def fetch(url: str) -> str:
        archive = url.endswith("/future-games/")
        day = "30.09.26" if archive else "01.10.26"
        return f'<table class="smp-picks-table"><th>{day}</th></table>'

    (past,) = collect_sources(
        TARGET_DATE,
        requested_source="slybet",
        fetcher=fetch,
        today=date(2026, 10, 1),
    )
    (future,) = collect_sources(
        date(2026, 10, 2),
        requested_source="slybet",
        fetcher=fetch,
        today=date(2026, 10, 1),
    )
    assert (past.status, past.source_page) == ("NO_PREDICTIONS", "https://slybet.net/future-games/")
    assert future.status == "NOT_YET_PUBLISHED"


def test_soccervital_parser_extracts_tips_skips_odds_and_guards_dates() -> None:
    from football.product.external_prediction_providers import (
        SourceDateMismatchError,
        parse_soccervital,
    )

    html = """
    <input id="date_picker" value="30-09-2026" />
    <table class="main">
      <tr><td><span class="flag ENG"></span>
        <a href="/table-premier-league-soccer-results-and-prediction.html">
          England Premier League</a></td></tr>
      <tr>
        <td><a class="timegame"
          href="/arsenal-vs-chelsea-soccer-prediction-jggaag88g.html">19:45</a></td>
        <td class="home"><div class="homeflex"><span class="hometeam">Arsenal</span></div></td>
        <td class="away"><div class="awayflex"><span class="awayteam">Chelsea</span></div></td>
        <td class="center32">1.65</td><td class="center32">3.40</td><td class="center32">5.20</td>
        <td class="center32">12</td><td class="center32">O</td><td class="center32">2:1</td>
      </tr>
    </table>
    """
    rows = parse_soccervital(html, TARGET_DATE, "https://www.soccervital.com/")
    assert [(r.market, r.selection, r.original_selection) for r in rows] == [
        ("DOUBLE_CHANCE", "HOME_OR_AWAY", "12"),
        ("TOTAL_GOALS", "TOTAL_OVER_2_5", "O"),
        ("CORRECT_SCORE", "SCORE_2_1", "2:1"),
    ]
    assert rows[0].source_kickoff_text == "19:45"
    assert (
        rows[0].fixture_reference_url
        == "https://www.soccervital.com/arsenal-vs-chelsea-soccer-prediction-jggaag88g.html"
    )

    with pytest.raises(SourceDateMismatchError):
        parse_soccervital(html, date(2026, 9, 29), "https://www.soccervital.com/")

    with pytest.raises(ParserBrokenError):
        parse_soccervital(
            '<input id="date_picker" value="30-09-2026" />',
            TARGET_DATE,
            "https://www.soccervital.com/",
        )

    script_dated_html = html.replace(
        '<input id="date_picker" value="30-09-2026" />',
        '<input type="text" id="date_picker" readonly>'
        "<script>$(\"#date_picker\").datepicker('setDate', '30-09-2026');</script>",
    )
    script_rows = parse_soccervital(script_dated_html, TARGET_DATE, "https://www.soccervital.com/")
    assert len(script_rows) == 3
    assert script_rows[0].original_date_text == "30-09-2026"
    with pytest.raises(SourceDateMismatchError):
        parse_soccervital(script_dated_html, date(2026, 9, 29), "https://www.soccervital.com/")

    heading_dated_html = html.replace(
        '<input id="date_picker" value="30-09-2026" />',
        "<h2>Soccer Predictions for Wednesday, 30th of September 2026</h2>",
    )
    heading_rows = parse_soccervital(
        heading_dated_html, TARGET_DATE, "https://www.soccervital.com/soccer-games/?date=30-09-2026"
    )
    assert len(heading_rows) == 3


def test_predictz_discovers_all_games_and_handles_stale_cdn_fallback() -> None:
    from football.product.external_prediction_providers import (
        detect_predictz_page_date,
        extract_predictz_match_kickoff,
    )

    truncated_html = """
    <h1>Football Predictions For Wednesday, September 30th, 2026</h1>
    <a href="/predictions/20260930/all-games/">
      View All Predictions For Wednesday, September 30th, 2026</a>
    <div class="pttable mb30">
      <div class="pttd ptlg"><h2>
        <a href="/predictions/england/premier-league/">Premier League Tips</a></h2></div>
      <div class="pttr ptcnt">
        <div class="pttd ptprd"><div class="ptpredboxsml ngreen">Home 2-0</div></div>
        <div class="pttd ptgame">
          <a href="/predictions/england/premier-league/1220666/">Arsenal v Chelsea</a></div>
        <div class="pttd ptodds">
          <a class="btnstsm" data-home="Arsenal" data-away="Chelsea" data-odds="1.75">1.75</a>
        </div>
      </div>
    </div>
    """
    all_games_html = """
    <h1>Football Predictions For Wednesday, September 30th, 2026</h1>
    <div class="pttable mb30">
      <div class="pttd ptlg"><h2>
        <a href="/predictions/england/premier-league/">Premier League Tips</a></h2></div>
      <div class="pttr ptcnt">
        <div class="pttd ptprd"><div class="ptpredboxsml ngreen">Home 2-0</div></div>
        <div class="pttd ptgame">
          <a href="/predictions/england/premier-league/1220666/">Arsenal v Chelsea</a></div>
        <div class="pttd ptodds">
          <a class="btnstsm" data-home="Arsenal" data-away="Chelsea" data-odds="1.75">1.75</a>
        </div>
      </div>
      <div class="pttrnh">
        <div class="pttd ptlg"><h2>
          <a href="/predictions/england/championship/">Championship Tips</a></h2></div>
      </div>
      <div class="pttr ptcnt">
        <div class="pttd ptprd"><div class="ptpredboxsml nyellow">Draw 1-1</div></div>
        <div class="pttd ptgame">
          <a href="/predictions/england/championship/1220667/">Leeds v Norwich</a></div>
      </div>
    </div>
    """
    stale_all_games_html = truncated_html.replace("September 30th, 2026", "September 28th, 2026")

    def fetch_ok(url: str) -> str:
        return all_games_html if url.endswith("/all-games/") else truncated_html

    (full,) = collect_sources(
        TARGET_DATE, requested_source="predictz", fetcher=fetch_ok, today=TARGET_DATE
    )
    full_native = [
        r for r in full.rows if (r.provider_metadata or {}).get("provenance") == "PROVIDER_NATIVE"
    ]
    assert (full.status, full.date_verified, len(full_native)) == ("ENABLED", True, 4)
    assert len(full.rows) > 4
    assert [(r.competition, r.market, r.selection) for r in full_native] == [
        ("Premier League", "RESULT_1X2", "HOME_WIN"),
        ("Premier League", "CORRECT_SCORE", "SCORE_2_0"),
        ("Championship", "RESULT_1X2", "DRAW"),
        ("Championship", "CORRECT_SCORE", "SCORE_1_1"),
    ]
    assert detect_predictz_page_date(all_games_html) == TARGET_DATE

    def fetch_stale(url: str) -> str:
        return stale_all_games_html if url.endswith("/all-games/") else truncated_html

    (partial,) = collect_sources(
        TARGET_DATE, requested_source="predictz", fetcher=fetch_stale, today=TARGET_DATE
    )
    partial_native = [
        r
        for r in partial.rows
        if (r.provider_metadata or {}).get("provenance") == "PROVIDER_NATIVE"
    ]
    assert (partial.status, partial.date_verified, len(partial_native)) == ("PARTIAL", True, 2)
    assert len(partial.rows) > 2

    match_html = (
        '<script type="application/ld+json">'
        '{"@type":"SportsEvent","startDate":"2026-09-30T17:45:00+00:00"}</script>'
    )
    assert extract_predictz_match_kickoff(match_html) == datetime(2026, 9, 30, 17, 45, tzinfo=UTC)


def test_run_external_html_import_skips_synchronous_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse
    import json
    from types import SimpleNamespace

    import football.product.cli as cli
    import football.product.external_prediction_recovery as recovery
    import football.product.external_predictions as ext_preds
    import football.product.public_reports as public_reports

    html_file = tmp_path / "predictz.html"
    html_file.write_text(
        """
        <html><body>
        <h1>Football Predictions For Wednesday, September 30th, 2026</h1>
        <div class="pttable mb30">
          <div class="pttd ptlg"><h2>
            <a href="/predictions/england/premier-league/">Premier League Tips</a></h2></div>
          <div class="pttr ptcnt">
            <div class="pttd ptprd"><div class="ptpredboxsml ngreen">Home 2-0</div></div>
            <div class="pttd ptgame">
              <a href="/predictions/england/premier-league/1220666/">Arsenal v Chelsea</a></div>
            <div class="pttd ptodds">
              <a class="btnstsm" data-home="Arsenal" data-away="Chelsea" data-odds="1.75">1.75</a>
            </div>
          </div>
        </div>
        </body></html>
        """,
        encoding="utf-8",
    )

    retained_calls: list[dict[str, Any]] = []

    class DummyConn:
        def __enter__(self) -> "DummyConn":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(cli.psycopg, "connect", lambda _url: DummyConn())

    def fake_retain(connection: object, rows: list[Any], **kwargs: Any) -> Any:
        retained_calls.append({"rows": rows, **kwargs})
        return SimpleNamespace(inserted=len(rows), existing=0)

    def fail_sync(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("should not run settlement or reports synchronously")

    monkeypatch.setattr(ext_preds, "retain_predictions", fake_retain)
    monkeypatch.setattr(recovery, "reconcile_external_predictions", fail_sync)
    monkeypatch.setattr(public_reports, "run_public_reports", fail_sync)

    args = argparse.Namespace(
        source="predictz",
        import_html_file=html_file,
        database_url="postgresql://unused",
    )
    assert cli._run_external_html_import(args) == 0
    assert len(retained_calls) == 1
    assert retained_calls[0]["source_code"] == "predictz"
    assert retained_calls[0]["commit"] is True
    assert retained_calls[0]["date_validated"] is True
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "IMPORTED"
    assert output["prediction_date"] == TARGET_DATE.isoformat()
    assert output["inserted"] == output["parsed"]
    assert output["parsed"] >= 1


def test_parse_predictz_html_matches_single_pass() -> None:
    from football.product.external_prediction_providers import parse_predictz_html

    html = """
    <html><body>
      <h1>Football Predictions for December 17th, 2026</h1>
      <div class="pttable">
        <div class="ptlg"><a href="/predictions/league/">Test League Tips</a></div>
        <div class="pttr ptcnt">
          <div class="ptgame"><a href="/predictions/m1/">Alpha vs Beta</a></div>
          <a class="btnstsm" data-home="Alpha" data-away="Beta">Stats</a>
          <div class="ptpredboxsml">Home 2-1</div>
        </div>
      </div>
    </body></html>
    """
    parsed_date, rows = parse_predictz_html(html, "https://www.predictz.com/predictions/")
    assert parsed_date == date(2026, 12, 17)
    assert len(rows) >= 2
    assert rows[0].home_team == "Alpha"
    assert rows[0].away_team == "Beta"
