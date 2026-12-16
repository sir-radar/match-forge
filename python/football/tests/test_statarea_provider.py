from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from football.product.external_prediction_sources import (
    ParserBrokenError,
    SourceDateMismatchError,
    collect_sources,
)
from football.product.external_prediction_statarea import (
    STATAREA_BASE_URL,
    parse_statarea,
    parse_statarea_expert,
    parse_statarea_probabilities,
    statarea_page_url,
)


def _statarea_html(
    *,
    match_datetime: str = "2026-12-16 21:00",
    tip: str = "1",
    competition: str = "ENGLAND - EFL CUP",
    home: str = "Liverpool",
    away: str = "Bournemouth",
    fixture_id: str = "1780131",
) -> str:
    return f"""<!DOCTYPE HTML>
<html>
<head>
  <title>Soccer football predictions, statistics, bet tips, results</title>
  <meta name="pubdate" content="{match_datetime[:10]}">
</head>
<body>
<div class="competition">
  <div class="header"><div class="name">{competition}</div></div>
  <div class="body">
    <div class="match" id="{fixture_id}">
      <div class="matchrow">
        <div class="like">
          <div class="likepositive"><div class="value">17</div></div>
          <div class="likenegative"><div class="value">1</div></div>
        </div>
        <div class="tip"><div class="value"><div class="type1">{tip}</div></div></div>
        <div class="teams">
          <div class="ownheader">{match_datetime}</div>
          <div class="hostteam">
            <a href="https://www.statarea.com/match/info/{home}/{away}/{match_datetime[:10]}"
               class="goals">-</a>
            <div class="name"><a href="#">{home}</a></div>
          </div>
          <div class="guestteam">
            <a href="https://www.statarea.com/match/info/{home}/{away}/{match_datetime[:10]}"
               class="goals">-</a>
            <div class="name"><a href="#">{away}</a></div>
          </div>
        </div>
      </div>
      <div class="inforow">
        <div class="coefrow">
          <div class="coefbox"><div class="value r51">51</div></div>
          <div class="coefbox"><div class="value r24">24</div></div>
          <div class="coefbox"><div class="value r25">25</div></div>
          <div class="coefbox"><div class="value b40">40</div></div>
          <div class="coefbox"><div class="value b38">38</div></div>
          <div class="coefbox"><div class="value b22">22</div></div>
          <div class="coefbox"><div class="value o89">89</div></div>
          <div class="coefbox"><div class="value o62">62</div></div>
          <div class="coefbox"><div class="value o34">34</div></div>
          <div class="coefbox"><div class="value g58">58</div></div>
          <div class="coefbox"><div class="value g42">42</div></div>
        </div>
      </div>
    </div>
  </div>
</div>
</body>
</html>"""


def test_statarea_page_url_supports_past_today_and_future() -> None:
    today = date(2026, 12, 16)
    assert (
        statarea_page_url(date(2026, 12, 15), today)
        == f"{STATAREA_BASE_URL}/predictions/date/2026-12-15/competition"
    )
    assert (
        statarea_page_url(today, today)
        == f"{STATAREA_BASE_URL}/predictions/date/2026-12-16/competition"
    )
    assert (
        statarea_page_url(date(2026, 12, 18), today)
        == f"{STATAREA_BASE_URL}/predictions/date/2026-12-18/competition"
    )


@pytest.mark.parametrize(
    ("tip", "expected_market", "expected_selection"),
    [
        ("1", "RESULT_1X2", "HOME_WIN"),
        ("X", "RESULT_1X2", "DRAW"),
        ("2", "RESULT_1X2", "AWAY_WIN"),
        ("1X", "DOUBLE_CHANCE", "HOME_OR_DRAW"),
        ("X2", "DOUBLE_CHANCE", "DRAW_OR_AWAY"),
        ("12", "DOUBLE_CHANCE", "HOME_OR_AWAY"),
        ("O2.5", "TOTAL_GOALS", "TOTAL_OVER_2_5"),
        ("BTS", "BTTS", "BTTS_YES"),
        ("OTS", "BTTS", "BTTS_NO"),
    ],
)
def test_parse_statarea_tips_and_metadata(
    tip: str, expected_market: str, expected_selection: str
) -> None:
    page_url = f"{STATAREA_BASE_URL}/predictions/date/2026-12-16/competition"
    rows = parse_statarea(_statarea_html(tip=tip), date(2026, 12, 16), page_url)
    assert len(rows) == 1
    row = rows[0]
    assert row.market == expected_market
    assert row.selection == expected_selection
    assert row.original_selection == tip
    assert row.provider_code == "statarea"
    assert row.provider_fixture_id == "1780131"
    assert row.competition == "ENGLAND - EFL CUP"
    assert row.kickoff_at == datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
    assert row.source_timezone == "Europe/Berlin"
    assert row.source_kickoff_text == "2026-12-16 21:00"
    assert row.fixture_reference_url == (
        "https://www.statarea.com/match/info/Liverpool/Bournemouth/2026-12-16"
    )


def test_parse_statarea_clears_provider_code_without_fixture_id() -> None:
    page_url = f"{STATAREA_BASE_URL}/predictions/date/2026-12-16/competition"
    rows = parse_statarea(_statarea_html(fixture_id=""), date(2026, 12, 16), page_url)
    assert len(rows) == 1
    assert rows[0].provider_code is None
    assert rows[0].provider_fixture_id is None


def test_parse_statarea_probabilities_and_expert_attribution() -> None:
    html = _statarea_html(tip="1")
    probs = parse_statarea_probabilities(html, date(2026, 12, 16))
    assert len(probs) == 1
    assert probs[0].probabilities == {
        "1": 51,
        "X": 24,
        "2": 25,
        "H1": 40,
        "HX": 38,
        "H2": 22,
        "1.5": 89,
        "2.5": 62,
        "3.5": 34,
        "BTS": 58,
        "OTS": 42,
    }
    assert probs[0].likes_positive == 17
    assert probs[0].likes_negative == 1

    experts = parse_statarea_expert(
        html,
        date(2026, 12, 16),
        "Gabriel Fernandes",
        "https://www.statarea.com/expert/prediction/Gabriel%20Fernandes/2026-12-16",
    )
    assert len(experts) == 1
    assert experts[0].expert_name == "Gabriel Fernandes"
    assert experts[0].selection == "1"


def test_parse_statarea_rejects_date_mismatch_and_broken_html() -> None:
    with pytest.raises(SourceDateMismatchError):
        parse_statarea(
            _statarea_html(match_datetime="2026-12-15 21:00"),
            date(2026, 12, 16),
            "https://www.statarea.com/predictions/date/2026-12-16/competition",
        )
    with pytest.raises(ParserBrokenError):
        parse_statarea(
            "<html><body>unexpected page</body></html>",
            date(2026, 12, 16),
            "https://www.statarea.com/predictions/date/2026-12-16/competition",
        )


def test_collect_statarea_via_registry() -> None:
    collections = collect_sources(
        date(2026, 12, 16),
        requested_source="statarea",
        fetcher=lambda _url: _statarea_html(),
        today=date(2026, 12, 16),
    )
    assert len(collections) == 1
    assert collections[0].status == "ENABLED"
    assert collections[0].date_verified is True
    assert len(collections[0].rows) == 1


def test_parse_statarea_cest_and_rejects_other_day_rows() -> None:
    from collections import Counter

    # Summer CEST (UTC+2): 2026-07-15 21:00 -> 2026-07-15 19:00 UTC.
    summer_rows = parse_statarea(
        _statarea_html(match_datetime="2026-07-15 21:00"),
        date(2026, 7, 15),
        f"{STATAREA_BASE_URL}/predictions/date/2026-07-15/competition",
    )
    assert len(summer_rows) == 1
    assert summer_rows[0].kickoff_at == datetime(2026, 7, 15, 19, 0, tzinfo=UTC)
    assert summer_rows[0].source_timezone == "Europe/Berlin"

    # Page containing both 2026-12-16 and 2026-12-18 rows keeps only 2026-12-16.
    mixed_html = _statarea_html(
        fixture_id="101", match_datetime="2026-12-16 21:00"
    ) + _statarea_html(fixture_id="102", match_datetime="2026-12-18 20:00")
    rejected: Counter[str] = Counter()
    rows = parse_statarea(
        mixed_html,
        date(2026, 12, 16),
        f"{STATAREA_BASE_URL}/predictions/date/2026-12-16/competition",
        rejected=rejected,
    )
    assert [r.provider_fixture_id for r in rows] == ["101"]
    assert rejected["match date mismatch"] == 1
