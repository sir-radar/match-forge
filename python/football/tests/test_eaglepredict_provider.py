from __future__ import annotations

import html as html_lib
import json
from datetime import UTC, date, datetime

import pytest
from football.product.external_prediction_eaglepredict import (
    EAGLEPREDICT_BASE_URL,
    eaglepredict_market_urls,
    eaglepredict_page_url,
    parse_eaglepredict,
)
from football.product.external_prediction_sources import (
    ParserBrokenError,
    SourceDateMismatchError,
    collect_sources,
)


def _page_html(
    *,
    selected_date: str = "2026-12-16",
    market_slug: str = "straight-win",
    league: str = "Premier League",
    home: str = "Arsenal",
    away: str = "Chelsea",
    badge: str = "Arsenal Win",
    fixture_id: str = "8641562",
    kickoff_local: str = "19:30",
    start_date_utc: str = "2026-12-16T18:30:00.000000Z",
) -> str:
    snapshot = html_lib.escape(
        json.dumps(
            {
                "data": {
                    "selectedDate": selected_date,
                    "todayDate": "2026-12-16",
                    "timezone": "Africa/Lagos",
                    "filters": [{"market": f"Prediction - {market_slug}"}],
                }
            }
        ),
        quote=True,
    )
    ld_json = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "ItemList",
            "itemListElement": [
                {
                    "@type": "SportsEvent",
                    "position": 1,
                    "name": f"{home} vs {away}",
                    "startDate": start_date_utc,
                    "location": {"@type": "Place", "name": league},
                    "homeTeam": {"@type": "SportsTeam", "name": home},
                    "awayTeam": {"@type": "SportsTeam", "name": away},
                }
            ],
        }
    )
    return f"""<!doctype html>
<html>
<head>
<script type="application/ld+json">{ld_json}</script>
</head>
<body>
<div wire:snapshot="{snapshot}">
  <div><a href="https://eaglepredict.com/predictions/league/england-premier-league/">{league}</a></div>
  <div class="card">
    <a href="https://eaglepredict.com/predictions/match/arsenal-vs-chelsea-16-12-2026/">
      <div class="grid" data-f-id="{fixture_id}">
        <div class="flex items-center">
          <div><p>{kickoff_local}</p></div>
          <div class="ml-auto text-right font-bold">{home}</div>
        </div>
        <div class="text-center"><span>-</span></div>
        <div class="flex items-center">
          <img alt="{away}" />
          <div>{away}</div>
        </div>
      </div>
    </a>
    <div class="mt-4">
      <span class="btn-prediction-calendar">{badge}</span>
    </div>
  </div>
</div>
</body>
</html>"""


def test_eaglepredict_page_url_today_only() -> None:
    today = date(2026, 12, 16)
    assert eaglepredict_page_url(today, today) == (
        f"{EAGLEPREDICT_BASE_URL}/predictions/straight-win/"
    )
    assert eaglepredict_page_url(date(2026, 12, 15), today) is None
    assert len(eaglepredict_market_urls()) >= 17


@pytest.mark.parametrize(
    ("slug", "badge", "expected_market", "expected_selection"),
    [
        ("straight-win", "Arsenal Win", "RESULT_1X2", "HOME_WIN"),
        ("straight-win", "Chelsea Win", "RESULT_1X2", "AWAY_WIN"),
        ("draw", "Draw", "RESULT_1X2", "DRAW"),
        ("double-chance", "Double Chance: Arsenal or Draw", "DOUBLE_CHANCE", "HOME_OR_DRAW"),
        ("double-chance", "Double Chance: Draw or Chelsea", "DOUBLE_CHANCE", "DRAW_OR_AWAY"),
        ("double-chance", "Double Chance: Home or Away", "DOUBLE_CHANCE", "HOME_OR_AWAY"),
        ("dnb", "DNB: Arsenal Win", "DRAW_NO_BET", "HOME"),
        ("both-teams-to-score", "BTTS Yes", "BTTS", "BTTS_YES"),
        ("both-teams-to-score", "No BTTS 1st Half", "FIRST_HALF_BTTS", "BTTS_NO"),
        ("both-teams-to-score", "No BTTS 2nd Half", "SECOND_HALF_BTTS", "BTTS_NO"),
        ("over-25-goals", "Over 2.5 Goals", "TOTAL_GOALS", "TOTAL_OVER_2_5"),
        ("under-35-goals", "Under 3.5 Goals", "TOTAL_GOALS", "TOTAL_UNDER_3_5"),
        ("correct-score", "Correct Score: 2 - 1", "CORRECT_SCORE", "SCORE_2_1"),
        ("handicap", "Handicap: Arsenal (+1.5)", "ASIAN_GOAL_HANDICAP", "HOME_+1_5"),
        ("over-95-corners", "Over 9.5 Corners", "CORNERS_TOTAL", "OVER_9_5"),
        ("under-95-corners", "Under 9.5 Corners", "CORNERS_TOTAL", "UNDER_9_5"),
        ("win-either-halves", "2nd Half Arsenal Win", "SECOND_HALF_RESULT", "HOME_WIN"),
    ],
)
def test_parse_eaglepredict_markets(
    slug: str, badge: str, expected_market: str, expected_selection: str
) -> None:
    html = _page_html(market_slug=slug, badge=badge)
    rows = parse_eaglepredict(
        html, date(2026, 12, 16), f"{EAGLEPREDICT_BASE_URL}/predictions/{slug}/"
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.market == expected_market
    assert row.selection == expected_selection
    assert row.original_selection == badge
    assert row.provider_code == "eaglepredict"
    assert row.provider_fixture_id == "8641562"
    assert row.competition == "Premier League"
    assert row.kickoff_at == datetime(2026, 12, 16, 18, 30, tzinfo=UTC)
    assert row.source_timezone == "Africa/Lagos"
    assert row.fixture_reference_url == (
        "https://eaglepredict.com/predictions/match/arsenal-vs-chelsea-16-12-2026/"
    )


def test_parse_eaglepredict_clears_provider_code_without_fixture_id() -> None:
    rows = parse_eaglepredict(
        _page_html(fixture_id=""),
        date(2026, 12, 16),
        f"{EAGLEPREDICT_BASE_URL}/predictions/straight-win/",
    )
    assert len(rows) == 1
    assert rows[0].provider_code is None
    assert rows[0].provider_fixture_id is None


def test_parse_eaglepredict_rejects_date_mismatch_and_broken_html() -> None:
    with pytest.raises(SourceDateMismatchError):
        parse_eaglepredict(
            _page_html(selected_date="2026-12-15"),
            date(2026, 12, 16),
            "https://eaglepredict.com/predictions/straight-win/",
        )
    with pytest.raises(ParserBrokenError):
        parse_eaglepredict(
            "<html><body>no snapshot</body></html>",
            date(2026, 12, 16),
            "https://eaglepredict.com/predictions/straight-win/",
        )


def test_collect_eaglepredict_combines_markets_and_reports_partial_failures() -> None:
    sw_url = f"{EAGLEPREDICT_BASE_URL}/predictions/straight-win/"
    btts_url = f"{EAGLEPREDICT_BASE_URL}/predictions/both-teams-to-score/"

    def fetcher(url: str) -> str:
        if url == sw_url:
            return _page_html(market_slug="straight-win", badge="Arsenal Win")
        if url == btts_url:
            return _page_html(market_slug="both-teams-to-score", badge="BTTS Yes")
        if url.endswith("/over-25-goals/"):
            raise OSError("network timeout")
        return _page_html(market_slug="other", badge="Arsenal Win")

    collections = collect_sources(
        date(2026, 12, 16),
        requested_source="eaglepredict",
        fetcher=fetcher,
        today=date(2026, 12, 16),
    )
    assert len(collections) == 1
    coll = collections[0]
    assert coll.status == "PARTIAL"
    assert coll.operational_error is True
    assert coll.date_verified is True
    assert {(r.market, r.selection) for r in coll.rows} == {
        ("RESULT_1X2", "HOME_WIN"),
        ("BTTS", "BTTS_YES"),
    }


def test_parse_eaglepredict_filters_out_other_match_day_sections() -> None:
    import html as html_lib
    from collections import Counter

    snapshot = html_lib.escape(
        '{"data":{"selectedDate":"2026-12-16",'
        '"timezone":"Africa/Lagos","filters":[{"market":"Prediction - Straight Win"}]}}',
        quote=True,
    )
    html = (
        f'<div wire:snapshot="{snapshot}"></div>'
        '<a href="/predictions/league/england-efl-cup/">England EFL Cup Wed - 16 Dec 2026</a>'
        '<div><div data-f-id="111"><div><p>19:30</p></div>'
        '<div class="text-right">Crystal Palace</div>'
        "<div><img><div>Sunderland</div></div></div>"
        '<span class="btn-prediction-calendar">Crystal Palace Win</span></div>'
        '<a href="/predictions/league/indonesia-liga-1/">Indonesia Liga 1 Fri - 18 Dec 2026</a>'
        '<div><div data-f-id="222"><div><p>12:00</p></div>'
        '<div class="text-right">Bali United</div>'
        "<div><img><div>PSIM Yogyakarta</div></div></div>"
        '<span class="btn-prediction-calendar">Bali United Win</span></div>'
    )
    rejected: Counter[str] = Counter()
    rows = parse_eaglepredict(
        html,
        date(2026, 12, 16),
        f"{EAGLEPREDICT_BASE_URL}/predictions/straight-win/",
        rejected=rejected,
    )
    assert [r.provider_fixture_id for r in rows] == ["111"]
    assert rejected["section date mismatch"] == 1
