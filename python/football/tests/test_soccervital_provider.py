from datetime import UTC, date, datetime

import pytest
from football.product.result_recovery import (
    RECOVERY_PROVIDERS,
    CanonicalResult,
    ReturnedResult,
    classify,
)
from football.providers.base import ProviderFetchError
from football.providers.normalization.soccervital import normalize_events, normalize_livescores
from football.providers.soccervital import (
    SOCCERVITAL_CAPABILITIES,
    SoccervitalClient,
    SoccervitalResponse,
    parse_livescores_html,
    parse_match_events_html,
    parse_match_result_html,
    parse_scoresgo_json,
)

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


def test_soccervital_capabilities_keep_unavailable_categories_unsupported() -> None:
    assert "FINAL_RESULTS" in SOCCERVITAL_CAPABILITIES["SUPPORTED"]
    assert "TIMED_EVENTS" in SOCCERVITAL_CAPABILITIES["SUPPORTED"]
    for unavailable in ("LINEUPS", "IN_MATCH_STATS", "ASSISTS", "ET_PEN_BREAKDOWN"):
        assert unavailable in SOCCERVITAL_CAPABILITIES["UNSUPPORTED"]


def test_parse_and_normalize_livescores_and_scoresgo() -> None:
    html = """
    <table>
      <tr><td class="td35"><img class="imgscore" /></td>
        <td colspan="5">England Premier League</td></tr>
      <tr>
        <td class="tdcenter" id="1653979">FT</td>
        <td class="right">Arsenal</td>
        <td class="center sizescore"><span id="goalsgame-1653979">2 - 1</span></td>
        <td class="left">Chelsea</td>
        <td class="team-schedule__tickets">
          <a class="pagescores" href="/livescores/arsenal-vs-chelsea-m1653979">+</a></td>
      </tr>
      <tr>
        <td class="tdcenter" id="1653980">70´</td>
        <td class="right">Liverpool</td>
        <td class="center sizescore"><span id="goalsgame-1653980">1 - 1</span></td>
        <td class="left">Everton</td>
        <td class="team-schedule__tickets">
          <a class="pagescores" href="/livescores/liverpool-vs-everton-m1653980">+</a></td>
      </tr>
    </table>
    """
    rows = parse_livescores_html(html)
    assert [(r.provider_match_id, r.status_text, r.home_score, r.away_score) for r in rows] == [
        ("1653979", "FT", 2, 1),
        ("1653980", "70´", 1, 1),
    ]

    resp = SoccervitalResponse(
        resource_url="https://www.soccervital.com/livescores/",
        fetched_at=NOW,
        sha256="a" * 64,
        raw=html.encode("utf-8"),
        content_type="text/html",
    )
    obs = normalize_livescores(resp, match_date=date(2026, 12, 10))
    assert (obs[0].status, obs[0].result_score_basis, obs[0].home_score, obs[0].away_score) == (
        "FINISHED",
        "REGULATION_90",
        2,
        1,
    )
    assert (obs[1].status, obs[1].result_score_basis, obs[1].minute) == ("LIVE", "UNKNOWN", 70)

    delta = parse_scoresgo_json('[{"fixture_id":"1653980","value":"71´","goalsgame":"2 - 1"}]')
    assert delta == ({"fixture_id": "1653980", "value": "71´", "goalsgame": "2 - 1"},)
    with pytest.raises(ProviderFetchError):
        parse_scoresgo_json("not-json")


def test_parse_match_result_and_events_preserves_same_minute_goals() -> None:
    status, h, a = parse_match_result_html(
        '<div class="resultitle">2 - 0</div><div class="timeresult">FT</div>'
    )
    assert (status, h, a) == ("FT", 2, 0)
    with pytest.raises(ProviderFetchError):
        parse_match_result_html("<div>empty</div>")

    events_html = """
    <table>
      <tr><td>45+2´</td><td><img src="/img/g.gif" alt="goal" /> Saka</td><td></td></tr>
      <tr><td>45+2´</td><td></td>
        <td align="right">Palmer <img src="/img/g.gif" alt="goal" /></td></tr>
      <tr><td>61´</td>
        <td><img src="/img/sub.gif" alt="subst" /> Trossard for Martinelli</td><td></td></tr>
      <tr><td>75´</td><td><img src="/img/yc.gif" alt="yellowcard" /> Rice</td><td></td></tr>
    </table>
    """
    events = parse_match_events_html(events_html)
    assert len(events) == 4
    assert (events[0].minute, events[0].added_minutes, events[0].side, events[0].player) == (
        45,
        2,
        "home",
        "Saka",
    )
    assert (events[1].minute, events[1].added_minutes, events[1].side, events[1].player) == (
        45,
        2,
        "away",
        "Palmer",
    )
    assert (events[2].event_type, events[2].player, events[2].secondary_player) == (
        "SUBSTITUTION",
        "Trossard",
        "Martinelli",
    )

    resp = SoccervitalResponse(
        resource_url="https://www.soccervital.com/loadscorenew.php?team=1&static_id=2",
        fetched_at=NOW,
        sha256="b" * 64,
        raw=events_html.encode("utf-8"),
        content_type="text/html",
    )
    norm = normalize_events(resp)
    assert len(norm) == 4
    assert norm[0]["ordinal"] != norm[1]["ordinal"]


def test_soccervital_registered_in_recovery_and_respects_verified_results() -> None:
    assert "soccervital" in RECOVERY_PROVIDERS

    before = CanonicalResult("SCHEDULED", None, None, "UNKNOWN", True)
    after = CanonicalResult("FINISHED", 2, 1, "REGULATION_90", False)
    returned = ReturnedResult("FINISHED", 2, 1, "REGULATION_90")
    assert classify("RECOVERY", before, after, returned, True) == "RECOVERED"

    # Existing verified canonical result must not be silently overwritten on disagreement
    verified = CanonicalResult("FINISHED", 2, 1, "REGULATION_90", False)
    conflicting = ReturnedResult("FINISHED", 3, 1, "REGULATION_90")
    assert classify("CORRECTION", verified, verified, conflicting, True) == "RESULT_CONFLICT"

    client = SoccervitalClient(
        fetcher=lambda _url, _body: (
            b'<div class="resultitle">1 - 0</div><div class="timeresult">FT</div>',
            "text/html",
        )
    )
    res = client.fetch_match_result("1653979")
    assert parse_match_result_html(res.raw.decode("utf-8")) == ("FT", 1, 0)
