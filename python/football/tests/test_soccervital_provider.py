from datetime import UTC, date, datetime

import pytest
from football.product.live_resources import feed_family, independent_providers
from football.product.result_recovery import (
    RECOVERY_PROVIDERS,
    CanonicalResult,
    ReturnedResult,
    classify,
)
from football.product.shared_feed_identity import same_published_name
from football.providers.base import ProviderFetchError
from football.providers.normalization.soccervital import (
    map_status,
    normalize_events,
    normalize_events_payload,
    normalize_livescores,
    normalize_schedule,
)
from football.providers.soccervital import (
    SOCCERVITAL_CAPABILITIES,
    SoccervitalClient,
    SoccervitalResponse,
    parse_livescores_html,
    parse_match_events_html,
    parse_match_page_params,
    parse_match_result_html,
    parse_schedule_html,
    parse_scoresgo_json,
)

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


def test_classify_event_penalty_formats_and_false_positives() -> None:
    events_html = """
    <table>
      <tr><td>12´</td><td><img src="g.gif" /> Mattia Zaccagni (Penalty)</td><td></td></tr>
      <tr><td>22´</td><td><img src="g.gif" /> Alex Smith (pen)</td><td></td></tr>
      <tr><td>31´</td><td><img src="g.gif" /> Sam Lee (pen.)</td><td></td></tr>
      <tr><td>44´</td><td><img src="g.gif" /> Dan Cole (p)</td><td></td></tr>
      <tr><td>50´</td><td><img src="g.gif" /> J. Spencer</td><td></td></tr>
      <tr><td>55´</td><td><img src="g.gif" /> T. Pennington</td><td></td></tr>
      <tr><td>60´</td><td><img src="g.gif" /> C. Peña</td><td></td></tr>
      <tr><td>67´</td><td><img src="pm.gif" /> R. Kane (Penalty)</td><td></td></tr>
      <tr><td>72´</td><td><img src="og.gif" /> B. Jones (og)</td><td></td></tr>
      <tr><td>80´</td><td><img src="yc.gif" /> P. Silva (Penalty)</td><td></td></tr>
    </table>
    """
    events = parse_match_events_html(events_html)
    assert [
        (e.minute, e.event_type, e.own_goal, e.penalty, e.missed_penalty, e.player) for e in events
    ] == [
        (12, "GOAL", False, True, False, "Mattia Zaccagni (Penalty)"),
        (22, "GOAL", False, True, False, "Alex Smith (pen)"),
        (31, "GOAL", False, True, False, "Sam Lee (pen.)"),
        (44, "GOAL", False, True, False, "Dan Cole (p)"),
        (50, "GOAL", False, False, False, "J. Spencer"),
        (55, "GOAL", False, False, False, "T. Pennington"),
        (60, "GOAL", False, False, False, "C. Peña"),
        (67, "MISSED_PENALTY", False, True, True, "R. Kane (Penalty)"),
        (72, "GOAL", True, False, False, "B. Jones (og)"),
        (80, "YELLOW_CARD", False, False, False, "P. Silva (Penalty)"),
    ]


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
    # A started match shows no kickoff: without a known one the row is left out.
    assert normalize_livescores(resp, match_date=date(2026, 12, 10)) == ()
    kickoff = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
    obs = normalize_livescores(
        resp,
        match_date=date(2026, 12, 10),
        known_kickoffs={"1653979": kickoff, "1653980": kickoff},
    )
    assert {o.kickoff_at for o in obs} == {kickoff}
    assert {o.source_updated_at for o in obs} == {None}
    assert (obs[0].status, obs[0].result_score_basis, obs[0].home_score, obs[0].away_score) == (
        "FINISHED",
        "REGULATION_90",
        2,
        1,
    )
    assert (obs[1].status, obs[1].result_score_basis, obs[1].minute) == ("LIVE", "UNKNOWN", 70)

    delta = parse_scoresgo_json('[{"fixture_id":"1653980","value":"71´","goalsgame":"2 - 1"}]')
    assert delta == ({"fixture_id": "1653980", "value": "71´", "goalsgame": "2 - 1"},)
    # The served feed wraps a running match's clock in markup.
    for served, shown in (
        ('<span class=\\"red\\">43</span><span class=\\"islive\\">´</span>', "43 ´"),
        ('<span class=\\"red\\">HT</span>', "HT"),
        ("FT", "FT"),
    ):
        (row,) = parse_scoresgo_json(
            f'[{{"fixture_id":1653980,"value":"{served}","goalsgame":"1 - 0"}}]'
        )
        assert row["value"] == shown and map_status(shown) is not None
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


def test_soccervital_schedule_match_page_and_extended_events() -> None:
    schedule_html = """
    <table class="main">
      <tr><td class="flag">
        <a href="/table-england-premier-league/">England Premier League</a>
      </td></tr>
      <tr>
        <td><a class="timegame" href="/livescores/arsenal-vs-chelsea-m1653979">15:00</a></td>
        <td class="hometeam">Arsenal</td>
        <td class="resultgame">2 - 1</td>
        <td class="awayteam">Chelsea</td>
      </tr>
    </table>
    """
    sched_rows = parse_schedule_html(schedule_html)
    assert len(sched_rows) == 1
    assert sched_rows[0].provider_match_id == "1653979"
    assert sched_rows[0].status_text == "15:00"

    sched_resp = SoccervitalResponse(
        resource_url="https://www.soccervital.com/soccer-games/?date=11-12-2026",
        fetched_at=NOW,
        sha256="c" * 64,
        raw=schedule_html.encode("utf-8"),
        content_type="text/html",
    )
    normalized_sched = normalize_schedule(sched_resp, match_date=date(2026, 12, 11))
    assert normalized_sched[0].kickoff_at == datetime(2026, 12, 11, 15, 0, tzinfo=UTC)

    static_id, team_id = parse_match_page_params(
        '<script>var var1 = "1653510";'
        '$("#loadscore").load("https://www.soccervital.com/loadscorenew.php?team=2047&static_id="+var1);'
        "</script>"
    )
    assert (static_id, team_id) == ("1653510", "2047")

    # Prediction-style schedule link + inline event cells (as served by live SoccerVital)
    pred_sched = """
    <table class="main">
      <tr><td><span class="flag UEFA"></span></td>
        <td colspan="8"><a href="/table-uefa-europa-league.html">UEFA Europa League</a></td></tr>
      <tr>
        <td><a href="/anderlecht-vs-1899-hoffenheim-soccer-prediction-jggaag76g.html"
               class="timegame">17:45</a></td>
        <td class="home"><div class="hometeam">Anderlecht</div></td>
        <td class="away"><div class="awayteam">1899 Hoffenheim</div></td>
      </tr>
    </table>
    """
    pred_rows = parse_schedule_html(pred_sched)
    assert len(pred_rows) == 1
    assert pred_rows[0].provider_match_id == "jggaag76g"
    assert (pred_rows[0].home_score, pred_rows[0].away_score) == (None, None)

    inline_events_html = """
    <tbody>
      <tr><td colspan="4"></td>
        <td colspan="2">8’ <img src="/assets/imgs/yc.gif" alt="yellowcard"> Jose Quiros</td></tr>
      <tr><td></td><td colspan="2">11’
        <img src="/assets/imgs/yc.gif" alt="yellowcard"> Joshua Navarro</td>
        <td colspan="3"></td></tr>
    </tbody>
    """
    inline_evs = parse_match_events_html(inline_events_html)
    assert [(e.minute, e.side, e.player, e.event_type) for e in inline_evs] == [
        (8, "away", "Jose Quiros", "YELLOW_CARD"),
        (11, "home", "Joshua Navarro", "YELLOW_CARD"),
    ]

    events_html = """
    <table>
      <tr><td>12´</td><td><img src="/img/og.gif" /> Defender (OG)</td><td></td></tr>
      <tr><td>34´</td><td></td><td align="right">Striker (P) <img src="/img/pg.gif" /></td></tr>
      <tr><td>55´</td><td><img src="/img/pm.gif" /> Winger</td><td></td></tr>
      <tr><td>88´</td><td><img src="/img/yrc.gif" /> Midfielder</td><td></td></tr>
      <tr><td>95´</td><td><img src="/img/var.gif" /> VAR check</td><td></td></tr>
    </table>
    """
    parsed = parse_match_events_html(events_html)
    assert [(e.event_type, e.own_goal, e.penalty, e.missed_penalty, e.period) for e in parsed] == [
        ("GOAL", True, False, False, "1H"),
        ("GOAL", False, True, False, "1H"),
        ("MISSED_PENALTY", False, True, True, "2H"),
        ("RED_CARD", False, False, False, "2H"),
        ("VAR", False, False, False, "ET"),
    ]

    ev_resp = SoccervitalResponse(
        resource_url="https://www.soccervital.com/loadscorenew.php?team=42&static_id=1653979",
        fetched_at=NOW,
        sha256="d" * 64,
        raw=events_html.encode("utf-8"),
        content_type="text/html",
    )
    payload = normalize_events_payload(
        ev_resp,
        provider_match_id="1653979",
        home_team_id="sv_team:arsenal",
        away_team_id="sv_team:chelsea",
    )
    assert len(payload["events"]) == 5
    assert payload["events"][0]["id"].startswith("soccervital:")
    assert payload["events"][0]["own_goal"] is True
    assert payload["events"][2]["type"] == "MISSED_PENALTY"

    client = SoccervitalClient(fetcher=lambda url, _b: (url.encode("utf-8"), "text/html"))
    with pytest.raises(ValueError):
        client.fetch_schedule_by_date(date(2026, 10, 1), today=date(2026, 12, 10))
    with pytest.raises(ValueError):
        client.fetch_match_page("https://evil.example.com/loadscorenew.php")
    assert client.fetch_schedule_by_date(
        date(2026, 12, 11), today=date(2026, 12, 10)
    ).resource_url.endswith("date=11-12-2026")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("70 ´", ("LIVE", "UNKNOWN", 70, None)),
        ("45 + 2 ´", ("LIVE", "UNKNOWN", 45, 2)),
        ("HT", ("HALF_TIME", "UNKNOWN", 45, None)),
        ("FT", ("FINISHED", "REGULATION_90", None, None)),
        ("AET", ("FINISHED", "UNKNOWN", None, None)),
        ("Pen (2 - 4)", ("FINISHED", "UNKNOWN", None, None)),
        ("PST", ("POSTPONED", "UNKNOWN", None, None)),
        ("TDB", ("SCHEDULED", "UNKNOWN", None, None)),
        ("19:45", ("SCHEDULED", "UNKNOWN", None, None)),
        ("something new", None),
    ],
)
def test_statuses_served_by_the_site(text: str, expected: object) -> None:
    assert map_status(text) == expected


def test_predicted_score_is_never_read_as_a_result() -> None:
    """The dated listing shows a correct-score prediction ("2:2") and no result."""
    html = """<table class="main"><tr class="twom">
      <td><a href="/fulham-vs-brentford-soccer-prediction-jggaag98g.html" class="timegame">15:00</a>
      </td><td><div class="hometeam">Fulham</div></td><td><div class="awayteam">Brentford</div></td>
      <td class="center32"><strong>X2</strong></td><td class="center32">2:2</td></tr></table>"""
    (row,) = parse_schedule_html(html)
    assert (row.home_score, row.away_score, row.status_text) == (None, None, "15:00")


def test_soccervital_and_api_football_are_one_feed() -> None:
    assert not independent_providers("soccervital", "api_football")
    assert not independent_providers("api_football", "soccervital")
    assert independent_providers("soccervital", "soccerway")
    assert not independent_providers("soccerway", "flashscore")
    assert feed_family("soccervital") == ["api_football", "soccervital"]
    assert feed_family("fotmob") == ["fotmob"]


def test_published_names_ignore_only_dropped_punctuation() -> None:
    assert same_published_name("Queens Park", "Queen's Park")
    assert same_published_name("Istiklal Spor", " Istiklal Spor")
    assert not same_published_name("Arsenal", "Arsenal W")
    assert not same_published_name("", "")


def test_soccervital_client_enforces_request_budget_and_429() -> None:
    from io import BytesIO
    from unittest.mock import Mock
    from urllib.error import HTTPError

    from football.providers.soccervital import SoccervitalRefusedError

    budget = Mock()

    def ok_fetch(_url: str, _body: bytes | None) -> tuple[bytes, str]:
        return b"<html></html>", "text/html"

    client = SoccervitalClient(fetcher=ok_fetch, request_budget=budget)
    client.fetch_livescores(live_only=False)
    budget.before_request.assert_called_once_with()
    budget.record_http_error.assert_not_called()

    err_429 = HTTPError("https://www.soccervital.com/", 429, "Too Many Requests", {}, BytesIO(b""))

    def fail_429(_url: str, _body: bytes | None) -> tuple[bytes, str]:
        raise SoccervitalRefusedError("429") from err_429

    budget2 = Mock()
    client2 = SoccervitalClient(fetcher=fail_429, request_budget=budget2)
    with pytest.raises(SoccervitalRefusedError):
        client2.fetch_livescores(live_only=False)
    budget2.before_request.assert_called_once_with()
    budget2.record_http_error.assert_called_once_with(err_429)


def test_soccervital_client_retries_521_and_recovers() -> None:
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    from football.providers.soccervital import SoccervitalFetchError

    sleeps: list[float] = []
    attempts = 0

    def flaky_521(url: str, _body: bytes | None) -> tuple[bytes, str]:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise HTTPError(url, 521, "Web Server Is Down", Message(), BytesIO(b""))
        return b"<table></table>", "text/html"

    client = SoccervitalClient(
        fetcher=flaky_521,
        max_attempts=3,
        backoff_base_seconds=0.5,
        backoff_max_seconds=4.0,
        sleep_fn=sleeps.append,
        jitter_fn=lambda: 1.0,
    )
    resp = client.fetch_livescores(live_only=True)
    assert resp.raw == b"<table></table>"
    assert attempts == 3
    assert sleeps == [0.5, 1.0]
    assert client.last_retry_attempts == 2
    assert client.last_http_status == 200

    # Exhausted 521 raises structured PROVIDER_UNAVAILABLE error
    def always_521(url: str, _body: bytes | None) -> tuple[bytes, str]:
        raise HTTPError(url, 521, "Web Server Is Down", Message(), BytesIO(b""))

    client_fail = SoccervitalClient(
        fetcher=always_521,
        max_attempts=3,
        backoff_base_seconds=0.25,
        sleep_fn=lambda _s: None,
        jitter_fn=lambda: 1.0,
    )
    with pytest.raises(SoccervitalFetchError) as exc_info:
        client_fail.fetch_livescores(live_only=True)
    assert exc_info.value.http_status == 521
    assert exc_info.value.category == "PROVIDER_UNAVAILABLE"
    assert exc_info.value.retry_attempts == 2


@pytest.mark.parametrize("status_code", [502, 503, 504])
def test_soccervital_client_retries_5xx_statuses(status_code: int) -> None:
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    calls = 0

    def transient_5xx(url: str, _body: bytes | None) -> tuple[bytes, str]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise HTTPError(url, status_code, "Upstream error", Message(), BytesIO(b""))
        return b"<table></table>", "text/html"

    client = SoccervitalClient(
        fetcher=transient_5xx,
        max_attempts=2,
        backoff_base_seconds=0.1,
        sleep_fn=lambda _s: None,
        jitter_fn=lambda: 1.0,
    )
    client.fetch_livescores(live_only=True)
    assert calls == 2


def test_soccervital_client_429_retry_after_and_permanent_4xx() -> None:
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    from football.providers.soccervital import SoccervitalFetchError, SoccervitalRefusedError

    sleeps: list[float] = []
    calls = 0

    def short_429(url: str, _body: bytes | None) -> tuple[bytes, str]:
        nonlocal calls
        calls += 1
        if calls == 1:
            hdrs = Message()
            hdrs["Retry-After"] = "1"
            raise HTTPError(url, 429, "Too Many Requests", hdrs, BytesIO(b""))
        return b"<table></table>", "text/html"

    client = SoccervitalClient(
        fetcher=short_429,
        max_attempts=2,
        total_deadline_seconds=10.0,
        sleep_fn=sleeps.append,
    )
    client.fetch_livescores(live_only=True)
    assert calls == 2
    assert len(sleeps) == 1 and 0.5 <= sleeps[0] <= 1.5

    for permanent_code in (400, 401, 403, 404):
        seen = 0

        def perm_err(
            url: str, _body: bytes | None, code: int = permanent_code
        ) -> tuple[bytes, str]:
            nonlocal seen
            seen += 1
            raise HTTPError(url, code, "Client error", Message(), BytesIO(b""))

        c = SoccervitalClient(fetcher=perm_err, max_attempts=3, sleep_fn=lambda _s: None)
        with pytest.raises(SoccervitalFetchError) as exc_info:
            c.fetch_livescores(live_only=True)
        assert seen == 1
        assert exc_info.value.http_status == permanent_code
        if permanent_code in {401, 403}:
            assert isinstance(exc_info.value, SoccervitalRefusedError)
            assert exc_info.value.category == "ACCESS_REFUSED"
        else:
            assert exc_info.value.category == "CLIENT_ERROR"


def test_soccervital_client_dns_tls_timeout_and_cloudflare_html() -> None:
    import socket
    import ssl
    from urllib.error import URLError

    from football.providers.soccervital import SoccervitalFetchError

    # TLS error is not retried
    tls_calls = 0

    def tls_fail(_url: str, _body: bytes | None) -> tuple[bytes, str]:
        nonlocal tls_calls
        tls_calls += 1
        raise URLError(ssl.SSLCertVerificationError("cert invalid"))

    c_tls = SoccervitalClient(fetcher=tls_fail, max_attempts=3, sleep_fn=lambda _s: None)
    with pytest.raises(SoccervitalFetchError) as exc_tls:
        c_tls.fetch_livescores(live_only=True)
    assert tls_calls == 1
    assert exc_tls.value.category == "TLS_ERROR"

    # DNS error retries up to max_attempts
    dns_calls = 0

    def dns_fail(_url: str, _body: bytes | None) -> tuple[bytes, str]:
        nonlocal dns_calls
        dns_calls += 1
        raise URLError(socket.gaierror("Name or service not known"))

    c_dns = SoccervitalClient(
        fetcher=dns_fail, max_attempts=2, backoff_base_seconds=0.01, sleep_fn=lambda _s: None
    )
    with pytest.raises(SoccervitalFetchError) as exc_dns:
        c_dns.fetch_livescores(live_only=True)
    assert dns_calls == 2
    assert exc_dns.value.category == "DNS_ERROR"

    # Timeout retries up to max_attempts
    to_calls = 0

    def timeout_fail(_url: str, _body: bytes | None) -> tuple[bytes, str]:
        nonlocal to_calls
        to_calls += 1
        raise TimeoutError("timed out")

    c_to = SoccervitalClient(
        fetcher=timeout_fail, max_attempts=2, backoff_base_seconds=0.01, sleep_fn=lambda _s: None
    )
    with pytest.raises(SoccervitalFetchError) as exc_to:
        c_to.fetch_livescores(live_only=True)
    assert to_calls == 2
    assert exc_to.value.category == "TIMEOUT"

    # Cloudflare HTML error page on HTTP 200 is classified as PROVIDER_UNAVAILABLE
    cf_html = (
        b"<!DOCTYPE html><html><head><title>soccervital.com | 521: Web server is down</title>"
        b'</head><body><div class="cf-error-details">Error 521</div></body></html>'
    )
    c_cf = SoccervitalClient(fetcher=lambda _u, _b: (cf_html, "text/html"))
    with pytest.raises(SoccervitalFetchError) as exc_cf:
        c_cf.fetch_livescores(live_only=True)
    assert exc_cf.value.category == "PROVIDER_UNAVAILABLE"

    # Empty / non-HTML response is INVALID_RESPONSE
    c_empty = SoccervitalClient(fetcher=lambda _u, _b: (b"   ", "text/html"))
    with pytest.raises(SoccervitalFetchError) as exc_empty:
        c_empty.fetch_livescores(live_only=True)
    assert exc_empty.value.category == "INVALID_RESPONSE"

    # Empty / malformed JSON on /scoresgo is INVALID_RESPONSE
    c_bad_delta = SoccervitalClient(fetcher=lambda _u, _b: (b"", "application/json"))
    with pytest.raises(SoccervitalFetchError) as exc_delta:
        c_bad_delta.fetch_live_scores_delta()
    assert exc_delta.value.category == "INVALID_RESPONSE"
