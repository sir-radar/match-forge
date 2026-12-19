"""Focused unit tests for BTFScores provider client, normalizer, and sync."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from football.product.btfscores_sync import (
    MAX_CONSECUTIVE_FAILURES,
    sync_btfscores,
    sync_btfscores_live,
)
from football.product.live_resources import (
    LiveUpdate,
    independent_providers,
    live_update_order,
)
from football.providers.base import ProviderFetchError
from football.providers.btfscores import (
    BTFScoresClient,
    BTFScoresRefusedError,
    BTFScoresResponse,
    parse_live_delta_json,
    parse_match_detail_html,
    parse_schedule_html,
)
from football.providers.normalization.btfscores import (
    map_btfscores_status,
    normalize_events,
    rows_to_fixtures,
)

_SCHEDULE_HTML = """
<div id="tab1">
  <table id="table_1">
    <tbody id="b167">
      <tr id="l167" class="f-country">
        <th class="result-country-flag" colspan="6">
          <span rel="tooltip" class="f24 flag Angola" title="Angola: Division 1"></span>
          Angola: Division 1
        </th>
      </tr>
      <tr id="m2982211" data-ko="2026-12-16 16:00" class="ls-row notstarted">
        <td class="t-popup time-sc">16:00</td>
        <td class="t-popup status-sc"><span class="time">SCH</span></td>
        <td class="t-popup team-1">Wiliete Benguela</td>
        <td class="t-popup result-score">-</td>
        <td class="t-popup team-2">Interclube</td>
        <td class="t-popup light-res">-</td>
      </tr>
    </tbody>
    <tbody id="b439">
      <tr id="l439" class="f-country">
        <th colspan="6"><span title="Australia: NPL Youth Women"></span></th>
      </tr>
      <tr id="m2901469" data-ko="2026-12-16 14:00" class="ls-row finished">
        <td class="t-popup time-sc">14:00</td>
        <td class="t-popup status-sc"><span class="time">FIN</span></td>
        <td class="t-popup team-1">Adelaide U20 W</td>
        <td class="t-popup result-score">2-1</td>
        <td class="t-popup team-2">Brisbane U20 W</td>
        <td class="t-popup light-res">1-0</td>
      </tr>
      <tr id="m2901470" data-ko="2026-12-16 15:00" class="ls-row postponed">
        <td class="t-popup time-sc">15:00</td>
        <td class="t-popup status-sc"><span class="time">POST</span></td>
        <td class="t-popup team-1">Sydney Reserves</td>
        <td class="t-popup result-score">-</td>
        <td class="t-popup team-2">Perth Reserves</td>
        <td class="t-popup light-res">-</td>
      </tr>
    </tbody>
  </table>
</div>
"""


def _dummy_response(path: str = "/classes/sports/soccer-0.php") -> BTFScoresResponse:
    return BTFScoresResponse(
        url=f"https://www.btfscores.com{path}",
        path=path,
        status=200,
        content_type="text/html",
        raw=b"ok",
        sha256="abc123",
        fetched_at=datetime(2026, 12, 16, 16, 30, tzinfo=UTC),
    )


def test_parse_schedule_html_and_normalize_fixtures() -> None:
    rows = parse_schedule_html(_SCHEDULE_HTML)
    assert len(rows) == 3
    assert rows[0].country == "Angola"
    assert rows[0].league_name == "Division 1"
    assert rows[1].league_name == "NPL Youth Women"
    assert rows[2].status_text == "POST"

    fixtures = rows_to_fixtures(rows, _dummy_response())
    assert len(fixtures) == 3
    assert fixtures[0].status == "SCHEDULED"
    assert fixtures[1].status == "FINISHED"
    assert fixtures[1].home_score == 2
    assert fixtures[1].away_score == 1
    assert fixtures[1].result_score_basis == "REGULATION_90"
    assert fixtures[2].status == "POSTPONED"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("FIN", ("FINISHED", "REGULATION_90", None, None)),
        ("AET", ("FINISHED", "UNKNOWN", None, None)),
        ("FAP", ("FINISHED", "UNKNOWN", None, None)),
        ("HT", ("HALF_TIME", "UNKNOWN", 45, None)),
        ("78", ("LIVE", "UNKNOWN", 78, None)),
        ("90+", ("LIVE", "UNKNOWN", 90, None)),
        ("POST", ("POSTPONED", "UNKNOWN", None, None)),
        ("CANC", ("CANCELLED", "UNKNOWN", None, None)),
        ("ABD", ("ABANDONED", "UNKNOWN", None, None)),
        ("16:00", ("SCHEDULED", "UNKNOWN", None, None)),
        ("UNKNOWN_XYZ", None),
    ],
)
def test_map_btfscores_status(
    raw: str, expected: tuple[str, str, int | None, int | None] | None
) -> None:
    assert map_btfscores_status(raw) == expected


def test_parse_live_delta_json() -> None:
    delta_payload = json.dumps(
        {
            "2901469": {
                "ko": "2026-12-16 16:00",
                "l": "439",
                "m": (
                    '<td class="t-popup time-sc">16:00</td>'
                    '<td class="t-popup status-sc live"><span class="time">78</span></td>'
                    '<td class="t-popup team-1">Polokwane City</td>'
                    '<td class="t-popup result-score live">1-0</td>'
                    '<td class="t-popup team-2">Golden Arrows</td>'
                    '<td class="t-popup light-res">0-0</td>'
                ),
                "lb": '<span title="South Africa: Premier League"></span>',
            }
        }
    )
    rows = parse_live_delta_json(delta_payload)
    assert len(rows) == 1
    assert rows[0].provider_match_id == "2901469"
    assert rows[0].country == "South Africa"
    assert rows[0].status_text == "78"
    assert rows[0].score_text == "1-0"


def test_parse_match_detail_html() -> None:
    html_with_events = """
    <div class="match-box">
      <tr><td>1st Half 1 - 0</td></tr>
      <tr><td>20' Ahmed Khaldi</td></tr>
      <tr><td>2nd Half 2 - 2</td></tr>
      <tr><td>90+12' Imadeddine Azzi</td></tr>
    </div>
    """
    detail = parse_match_detail_html("m3000152", html_with_events)
    assert detail.has_detail is True
    assert detail.first_half_score == "1-0"
    assert detail.second_half_score == "2-2"
    assert len(detail.events) == 2
    assert detail.events[1].minute == 90
    assert detail.events[1].added_time == 12
    assert detail.events[1].half == "2H"

    normalized = normalize_events(detail, _dummy_response("/match/soccer.php?m=m3000152"))
    assert len(normalized["events"]) == 2
    assert "payload_sha256" in normalized

    empty_detail = parse_match_detail_html(
        "m2960375", "<div>No minute-by-minute detail for this match.</div>"
    )
    assert empty_detail.has_detail is False
    assert empty_detail.events == ()


def test_btf_network_non_independence_and_stale_live_update() -> None:
    assert independent_providers("btfscores", "btfstats") is False
    assert independent_providers("btfscores", "soccerway") is True

    newer = LiveUpdate(
        provider="btfscores",
        status="LIVE",
        home_score=2,
        away_score=1,
        minute=78,
        added_time=None,
        source_updated_at=datetime(2026, 12, 16, 17, 30, tzinfo=UTC),
        known_by=datetime(2026, 12, 16, 17, 30, tzinfo=UTC),
    )
    stale = LiveUpdate(
        provider="btfscores",
        status="LIVE",
        home_score=1,
        away_score=1,
        minute=65,
        added_time=None,
        source_updated_at=datetime(2026, 12, 16, 17, 15, tzinfo=UTC),
        known_by=datetime(2026, 12, 16, 17, 15, tzinfo=UTC),
    )
    assert live_update_order(newer, stale) == "STALE"


def test_sync_btfscores_window_and_failure_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "football.product.btfscores_sync.require_provider_permission",
        lambda _conn, _provider: None,
    )
    sync = MagicMock()
    sync.pacer = SimpleNamespace(wait=lambda: None, sleep=lambda _s: None)
    sync.connection = MagicMock()
    sync._record_response.return_value = uuid4()
    sync._ingest_observations.return_value = []

    client = MagicMock(spec=BTFScoresClient)
    client.fetch_day.return_value = BTFScoresResponse(
        url="https://www.btfscores.com/classes/sports/soccer-0.php",
        path="/classes/sports/soccer-0.php",
        status=200,
        content_type="text/html",
        raw=_SCHEDULE_HTML.encode("utf-8"),
        sha256="deadbeef",
        fetched_at=datetime(2026, 12, 16, 16, 0, tzinfo=UTC),
    )

    today = datetime.now(UTC).date()
    summary = sync_btfscores(sync, client, today, today, mode="fixtures", details_limit=0)
    assert summary["provider"] == "btfscores"
    assert summary["successful_requests"] == 1

    # Out-of-window dates are skipped without fetching
    far_past = date(2020, 1, 1)
    skipped = sync_btfscores(sync, client, far_past, far_past, mode="fixtures", details_limit=0)
    assert skipped["skipped_out_of_window"] == 1

    # Access refusal stops live polling cleanly
    refusing_client = MagicMock(spec=BTFScoresClient)
    refusing_client.fetch_day.side_effect = BTFScoresRefusedError("403")
    live_refused = sync_btfscores_live(sync, refusing_client, max_polls=3, poll_interval_seconds=0)
    assert live_refused.stopped_reason == "ACCESS_REFUSED"

    # Consecutive transport failures trip SOURCE_UNAVAILABLE
    failing_client = MagicMock(spec=BTFScoresClient)
    failing_client.fetch_day.side_effect = ProviderFetchError("timeout")
    failing_client.fetch_live_delta.side_effect = ProviderFetchError("timeout")
    live_failed = sync_btfscores_live(
        sync,
        failing_client,
        max_polls=MAX_CONSECUTIVE_FAILURES + 1,
        poll_interval_seconds=0,
    )
    assert live_failed.stopped_reason == "SOURCE_UNAVAILABLE"


def test_btfscores_client_prefers_ipv4_and_maps_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket
    from email.message import Message
    from urllib.error import HTTPError

    from football.providers.btfscores import _ipv4_first_addresses

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda _host, _port, type=0: [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2a01:4f9:3051:4350::2", 443, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("65.109.89.20", 443)),
        ],
    )
    ordered = _ipv4_first_addresses("www.btfscores.com", 443)
    assert [addr for _fam, addr in ordered] == ["65.109.89.20", "2a01:4f9:3051:4350::2"]

    def _raise_403(_req: object, _timeout: float) -> tuple[int, bytes]:
        raise HTTPError("https://www.btfscores.com/test", 403, "Forbidden", Message(), None)

    def _raise_500(_req: object, _timeout: float) -> tuple[int, bytes]:
        raise HTTPError("https://www.btfscores.com/test", 500, "Server Error", Message(), None)

    budget = MagicMock()
    refused_client = BTFScoresClient(opener=_raise_403, budget=budget)
    with pytest.raises(BTFScoresRefusedError):
        refused_client.fetch_day(date(2026, 12, 16))
    assert budget.before_request.call_count == 1
    assert budget.record_http_error.call_count == 1

    error_client = BTFScoresClient(opener=_raise_500, budget=budget)
    with pytest.raises(ProviderFetchError) as exc_info:
        error_client.fetch_day(date(2026, 12, 16))
    assert not isinstance(exc_info.value, BTFScoresRefusedError)


def test_btfscores_wired_into_score_refresh_recovery_steps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    from argparse import Namespace
    from pathlib import Path
    from unittest.mock import patch

    from football.product import cli as product_cli

    monkeypatch.setenv("MATCHFORGE_BTFSCORES_ENABLED", "true")
    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "false")
    monkeypatch.setenv("MATCHFORGE_SOCCERVITAL_ENABLED", "false")
    monkeypatch.setenv("MATCHFORGE_PITCHAPI_ENABLED", "false")
    monkeypatch.setenv("MATCHFORGE_FOTMOB_ENABLED", "false")
    monkeypatch.setenv("MATCHFORGE_SCORE_REFRESH_FOTMOB_ENABLED", "false")
    monkeypatch.delenv("API_FOOTBALL_API_KEY", raising=False)

    args = Namespace(
        data_root=Path(str(tmp_path)),
        limit=50,
        date=None,
        fixture_id=None,
        soccerway_route=(),
        database_url="postgresql://unused",
    )
    steps = product_cli._recovery_steps(args, window=None, score_only=True)
    assert [name for name, _fn in steps] == ["btfscores"]

    with (
        patch.object(product_cli, "_btfscores_sync", return_value=(MagicMock(), MagicMock())),
        patch.object(
            product_cli,
            "recover_btfscores_results",
            return_value={"selected_dates": 1, "recovered": 1},
        ) as mock_recover,
    ):
        result = steps[0][1](MagicMock())
    assert result == {"selected_dates": 1, "recovered": 1}
    mock_recover.assert_called_once()


def test_recover_btfscores_results_respects_date_window(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import patch

    from football.product.btfscores_sync import recover_btfscores_results

    sync = MagicMock()
    sync.connection = MagicMock()
    client = MagicMock()
    client.fetch_day.return_value = _dummy_response()
    captured: dict[str, object] = {}

    def _fake_recover(*_args: object, **kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {"selected_dates": 0}

    with (
        patch("football.product.btfscores_sync.require_provider_permission"),
        patch("football.product.btfscores_sync.recover_provider_results", _fake_recover),
    ):
        summary = recover_btfscores_results(sync, client, limit=10)
    assert summary == {"selected_dates": 0}
    requestable = captured["requestable"]
    assert callable(requestable)
    today = datetime.now(UTC).date()
    from datetime import timedelta

    assert requestable(today) is True
    assert requestable(today - timedelta(days=7)) is True
    assert requestable(today - timedelta(days=8)) is False
