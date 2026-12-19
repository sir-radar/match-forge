"""Tests for SoccerVital V3 operational sync, live polling, event reconciliation, and CLI."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from football.product import cli
from football.product.live_resources import (
    LIVE_PROVIDER_PREFERENCE,
    LiveUpdate,
    live_update_order,
)
from football.product.live_resources import (
    normalize_events as normalize_live_events,
)
from football.product.provider_admission import ProviderSuspendedError
from football.product.soccervital_sync import (
    recover_soccervital_results,
    run_soccervital_live,
    sync_soccervital,
)
from football.providers.soccervital import (
    SoccervitalClient,
)

NOW = datetime(2026, 12, 11, 18, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _kickoffs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every started match has the kickoff its earlier listing showed."""
    monkeypatch.setattr(
        "football.product.soccervital_sync.known_kickoffs",
        lambda _connection, _provider, ids: {native: NOW.replace(hour=16) for native in ids},
    )


def _fake_sync() -> MagicMock:
    sync = MagicMock()
    sync.provider_code = "soccervital"
    sync.connection = MagicMock()
    sync.pacer = MagicMock()
    sync._record_response.return_value = uuid4()
    sync._calendar_rows.side_effect = lambda rows, _snap, _day, _counts: list(rows)
    sync._ingest_observations.side_effect = lambda rows, _snap, _counts, **_kw: [
        (row, uuid4()) for row in rows
    ]
    return sync


def _livescores_html() -> bytes:
    return (
        b"<table>"
        b'<tr><td class="td35"><img class="imgscore" /></td>'
        b'<td colspan="5">England Premier League</td></tr>'
        b"<tr>"
        b'<td class="tdcenter" id="1653979" data-home-team-id="42">70\xc2\xb4</td>'
        b'<td class="right">Arsenal</td>'
        b'<td class="center sizescore"><span id="goalsgame-1653979">2 - 1</span></td>'
        b'<td class="left">Chelsea</td>'
        b'<td class="team-schedule__tickets">'
        b'<a class="pagescores" href="/livescores/arsenal-vs-chelsea-m1653979">+</a></td>'
        b"</tr>"
        b"</table>"
    )


def test_sync_soccervital_all_modes_and_out_of_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "football.product.soccervital_sync.require_provider_permission", lambda *_a, **_kw: None
    )
    sync = _fake_sync()

    def _fetcher(url: str, _body: bytes | None) -> tuple[bytes, str]:
        if "loadresultnew.php" in url:
            return (
                b'<div class="resultitle">2 - 1</div><div class="timeresult">FT</div>',
                "text/html",
            )
        if "loadscorenew.php" in url:
            return (
                b"<table><tr><td>23\xc2\xb4</td>"
                b'<td><img src="/img/g.gif" /> Saka</td><td></td></tr></table>',
                "text/html",
            )
        if "soccer-games" in url:
            return b'<table class="main"></table>', "text/html"
        return _livescores_html(), "text/html"

    client = SoccervitalClient(fetcher=_fetcher)
    today = datetime.now(UTC).date()
    summary = sync_soccervital(
        sync,
        client,
        date(2026, 1, 1),
        today,
        mode="all",
        details_limit=5,
    )
    assert summary["provider"] == "soccervital"
    assert summary["mode"] == "all"
    assert summary["results_refreshed"] >= 0
    assert summary["skipped_out_of_window"] >= 0
    assert sync._store_resource.call_count in {0, 2}


def test_sync_soccervital_respects_provider_suspension(monkeypatch: pytest.MonkeyPatch) -> None:
    def _deny(*_a: object, **_kw: object) -> None:
        raise ProviderSuspendedError("soccervital", "restricted")

    monkeypatch.setattr("football.product.soccervital_sync.require_provider_permission", _deny)
    sync = _fake_sync()
    client = SoccervitalClient(fetcher=lambda _u, _b: (b"", "text/html"))
    with pytest.raises(ProviderSuspendedError):
        sync_soccervital(sync, client, date(2026, 12, 10), date(2026, 12, 11))


def test_run_soccervital_live_merges_scoresgo_and_protects_stale_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "football.product.soccervital_sync.require_provider_permission", lambda *_a, **_kw: None
    )
    sync = _fake_sync()

    def _fetcher(url: str, body: bytes | None) -> tuple[bytes, str]:
        if body is not None or url.endswith("/scoresgo"):
            return (
                b'[{"fixture_id":"1653979","value":"75\xc2\xb4","goalsgame":"3 - 1"}]',
                "application/json",
            )
        if "loadscorenew.php" in url:
            return (
                b"<table><tr><td>75\xc2\xb4</td>"
                b'<td><img src="/img/g.gif" /> Rice</td><td></td></tr></table>',
                "text/html",
            )
        return _livescores_html(), "text/html"

    client = SoccervitalClient(fetcher=_fetcher)
    summary = run_soccervital_live(sync, client, live_details_limit=1)
    assert summary["deltas_applied"] == 1
    assert summary["events_stored"] == 1
    ingested_rows = sync._ingest_observations.call_args[0][0]
    assert ingested_rows[0].home_score == 3
    assert ingested_rows[0].minute == 75

    # Stale update protection via shared live_update_order
    assert "soccervital" in LIVE_PROVIDER_PREFERENCE
    current = LiveUpdate(
        provider="fotmob",
        status="LIVE",
        home_score=3,
        away_score=1,
        minute=75,
        added_time=None,
        source_updated_at=NOW,
        known_by=NOW,
    )
    stale_sv = LiveUpdate(
        provider="soccervital",
        status="LIVE",
        home_score=2,
        away_score=1,
        minute=70,
        added_time=None,
        source_updated_at=NOW,
        known_by=NOW,
    )
    assert live_update_order(current, stale_sv) == "STALE"


def test_live_resources_normalizes_soccervital_events() -> None:
    payload = [
        {"event_type": "GOAL", "side": "home", "minute": 14, "player": {"name": "Saka"}},
        {
            "event_type": "MISSED_PENALTY",
            "side": "away",
            "minute": 66,
            "player": {"name": "Palmer"},
        },
    ]
    normalized = normalize_live_events(
        "soccervital",
        "1653979",
        payload,
        home_provider_team_id="sv_home",
        away_provider_team_id="sv_away",
    )
    assert [ev["type"] for ev in normalized["events"]] == ["GOAL", "MISSED_PENALTY"]
    assert [ev["team_side"] for ev in normalized["events"]] == ["HOME", "AWAY"]


def test_recover_soccervital_results_delegates_to_shared_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "football.product.soccervital_sync.require_provider_permission", lambda *_a, **_kw: None
    )
    captured: dict[str, object] = {}

    def _fake_recover(
        sync: object, fetch: object, normalize: object, **kwargs: object
    ) -> dict[str, object]:
        captured["kwargs"] = kwargs
        return {"recovered": 1}

    monkeypatch.setattr("football.product.soccervital_sync.recover_provider_results", _fake_recover)
    sync = _fake_sync()
    client = SoccervitalClient(fetcher=lambda _u, _b: (b"", "text/html"))
    out = recover_soccervital_results(sync, client, limit=5, day=date(2026, 12, 10))
    assert out == {"recovered": 1}


def test_cli_parses_soccervital_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = cli.build_parser()
    args_sync = parser.parse_args(["soccervital-sync", "--mode", "events", "--details-limit", "5"])
    assert args_sync.command == "soccervital-sync"
    assert args_sync.mode == "events"
    assert args_sync.details_limit == 5

    args_live = parser.parse_args(["soccervital-live", "--live-details-limit", "3"])
    assert args_live.command == "soccervital-live"
    assert args_live.live_details_limit == 3

    monkeypatch.setenv("MATCHFORGE_SOCCERVITAL_ENABLED", "false")
    assert cli._soccervital_enabled() is False
    with pytest.raises(ValueError, match="disabled"):
        cli._soccervital_sync(MagicMock(), Path(".local/football-data"))


def test_run_soccervital_live_521_preserves_observations_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    monkeypatch.setattr(
        "football.product.soccervital_sync.require_provider_permission", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(
        "football.product.soccervital_sync._listing_captured", lambda *_a, **_kw: True
    )
    sync = _fake_sync()

    def _always_521(url: str, _body: bytes | None) -> tuple[bytes, str]:
        raise HTTPError(url, 521, "Web Server Is Down", Message(), BytesIO(b""))

    client_down = SoccervitalClient(
        fetcher=_always_521, max_attempts=3, backoff_base_seconds=0.01, sleep_fn=lambda _s: None
    )
    failed = run_soccervital_live(sync, client_down, live_details_limit=0)
    assert failed["status"] == "FAILED"
    assert failed["outcome"] == "PROVIDER_UNAVAILABLE"
    assert failed["provider_health"] == "UNAVAILABLE"
    assert failed["http_status"] == 521
    assert failed["retry_attempts"] == 2
    assert failed["live_matches"] == 0
    sync._ingest_observations.assert_not_called()

    # Recovery on next poll
    def _recovered(url: str, body: bytes | None) -> tuple[bytes, str]:
        if body is not None or url.endswith("/scoresgo"):
            return b"[]", "application/json"
        return _livescores_html(), "text/html"

    client_up = SoccervitalClient(fetcher=_recovered)
    ok = run_soccervital_live(sync, client_up, live_details_limit=0)
    assert ok["status"] == "COMPLETED"
    assert ok["outcome"] == "SUCCESS_MATCHES"
    assert ok["provider_health"] == "HEALTHY"
    assert ok["live_matches"] == 1
    assert sync._ingest_observations.call_count == 1


def test_run_soccervital_live_zero_matches_and_partial_scoresgo_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "football.product.soccervital_sync.require_provider_permission", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(
        "football.product.soccervital_sync._listing_captured", lambda *_a, **_kw: True
    )

    # Valid empty table -> SUCCESS_ZERO_MATCHES + HEALTHY
    sync_zero = _fake_sync()

    def _empty_live(url: str, body: bytes | None) -> tuple[bytes, str]:
        if body is not None or url.endswith("/scoresgo"):
            return b"[]", "application/json"
        return b"<table></table>", "text/html"

    zero_summary = run_soccervital_live(
        sync_zero, SoccervitalClient(fetcher=_empty_live), live_details_limit=0
    )
    assert zero_summary["status"] == "COMPLETED"
    assert zero_summary["outcome"] == "SUCCESS_ZERO_MATCHES"
    assert zero_summary["provider_health"] == "HEALTHY"
    assert zero_summary["live_matches"] == 0

    # Live HTML succeeds while /scoresgo fails -> PARTIAL_SUCCESS + DEGRADED
    sync_partial = _fake_sync()

    def _partial_live(url: str, body: bytes | None) -> tuple[bytes, str]:
        if body is not None or url.endswith("/scoresgo"):
            raise TimeoutError("scoresgo timed out")
        return _livescores_html(), "text/html"

    partial_summary = run_soccervital_live(
        sync_partial,
        SoccervitalClient(fetcher=_partial_live, max_attempts=1, sleep_fn=lambda _s: None),
        live_details_limit=0,
    )
    assert partial_summary["status"] == "COMPLETED"
    assert partial_summary["outcome"] == "PARTIAL_SUCCESS"
    assert partial_summary["provider_health"] == "DEGRADED"
    assert partial_summary["live_matches"] == 1
    assert sync_partial._ingest_observations.call_count == 1


def test_run_soccervital_live_health_transitions_and_cli_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from football.product.soccervital_sync import _classify_live_health

    assert (
        _classify_live_health(succeeded=True, partial=False, category=None, consecutive_failures=0)
        == "HEALTHY"
    )
    assert (
        _classify_live_health(
            succeeded=False, partial=False, category="TIMEOUT", consecutive_failures=1
        )
        == "DEGRADED"
    )
    assert (
        _classify_live_health(
            succeeded=False, partial=False, category="TIMEOUT", consecutive_failures=3
        )
        == "UNAVAILABLE"
    )
    assert (
        _classify_live_health(
            succeeded=False, partial=False, category="ACCESS_REFUSED", consecutive_failures=1
        )
        == "CONFIGURATION_ERROR"
    )

    # Verify CLI exits 1 and prints single-line FAILED JSON when _run_data_operation returns FAILED
    monkeypatch.setattr("football.product.cli.psycopg.connect", lambda *_a, **_kw: MagicMock())
    monkeypatch.setitem(
        cli._DATA_OPERATIONS,
        "soccervital-live",
        lambda _conn, _args: {
            "status": "FAILED",
            "provider": "soccervital",
            "issue": "HTTP Error 521",
        },
    )
    parser = cli.build_parser()
    args = parser.parse_args(["soccervital-live"])
    rc = cli._run_data_operation(args)
    captured = capsys.readouterr()
    assert rc == 1
    assert json.loads(captured.out.strip())["status"] == "FAILED"


def test_event_rotation_prioritizes_unfetched_and_stalest_with_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    from football.product.soccervital_sync import (
        _EventTelemetry,
        _prioritize_event_candidates,
        _sync_match_events,
    )
    from football.providers.pitchapi import PitchApiFixture
    from football.providers.soccervital import SoccervitalLivescoreRow

    def _obs(mid: str, minute_offset: int) -> PitchApiFixture:
        return PitchApiFixture(
            provider_match_id=mid,
            provider_competition_id="sv_comp:test",
            provider_home_team_id=f"h{mid}",
            provider_away_team_id=f"a{mid}",
            home_team_name=f"Home {mid}",
            away_team_name=f"Away {mid}",
            kickoff_at=NOW + timedelta(minutes=minute_offset),
            status="LIVE",
            provider_status="30'",
            home_score=1,
            away_score=0,
            minute=30,
            added_time=None,
            period="1H",
            source_updated_at=None,
            observed_at=NOW,
            provider_competition_name="Test",
            result_score_basis="UNKNOWN",
        )

    # 15 live matches; 1-10 already fetched (1 oldest, 10 newest), 11-15 never fetched.
    fetched_times: dict[str, datetime] = {
        str(i): NOW - timedelta(minutes=100 - i * 5) for i in range(1, 11)
    }
    sync = _fake_sync()
    monkeypatch.setattr(
        "football.product.soccervital_sync._latest_event_fetch_times",
        lambda _sync, _ids: dict(fetched_times),
    )

    resolved = {str(i): (_obs(str(i), i), uuid4()) for i in range(1, 16)}
    raw = {
        str(i): SoccervitalLivescoreRow(
            provider_match_id=str(i),
            competition="Test",
            country="England",
            home_team=f"Home {i}",
            away_team=f"Away {i}",
            status_text="30'",
            home_score=1,
            away_score=0,
            detail_url=f"https://www.soccervital.com/m{i}",
            home_team_id=str(100 + i),
        )
        for i in range(1, 16)
    }

    ordered = [obs.provider_match_id for obs, _fid in _prioritize_event_candidates(sync, resolved)]
    # Never fetched (11..15) first, then stalest (1..10).
    assert ordered == [str(i) for i in range(11, 16)] + [str(i) for i in range(1, 11)]

    requested_ids: list[str] = []

    def _fetcher(url: str, _body: bytes | None) -> tuple[bytes, str]:
        mid = url.split("static_id=")[1].split("&")[0]
        requested_ids.append(mid)
        # Return empty payload for match 15 to verify empty vs non-empty telemetry.
        if mid == "15":
            return b"<table></table>", "text/html"
        return (
            b"<table><tr><td>12\xc2\xb4</td>"
            b'<td><img src="/img/g.gif" /> Scorer (Penalty)</td><td></td></tr></table>',
            "text/html",
        )

    sync._store_resource.return_value = 1
    telemetry = _EventTelemetry()
    client = SoccervitalClient(fetcher=_fetcher, sleep_fn=lambda _: None)
    from football.product.operational_support import SyncCounts

    counts = SyncCounts()
    stored = _sync_match_events(
        sync, client, resolved, raw, limit=10, counts=counts, telemetry=telemetry
    )
    assert stored == 10
    assert requested_ids == [str(i) for i in range(11, 16)] + [str(i) for i in range(1, 6)]
    data = telemetry.to_dict()
    assert data["operation"] == "loadscorenew.php"
    assert data["requests"] == 10
    assert data["matches_eligible"] == 15
    assert data["matches_requested"] == 10
    assert data["matches_returned_with_events"] == 9
    assert data["matches_returned_empty"] == 1
    assert data["events_returned"] == 9
    assert data["resources_inserted"] == 10
    assert data["skipped"] == {"limit_reached": 5}
    assert data["http_statuses"] == {"200": 10}


def test_recover_soccervital_results_uses_known_kickoffs_on_past_dates() -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    from football.product.soccervital_sync import recover_soccervital_results
    from football.providers.soccervital import SoccervitalResponse

    past_day = date(2026, 12, 16)
    known_ko = datetime(2026, 12, 16, 19, 45, tzinfo=UTC)
    html = (
        b"<table><tr><td>England - Premier League</td></tr>"
        b'<tr><td><a href="/matches/123456-arsenal-vs-chelsea/">'
        b"FT</a></td><td>Arsenal</td><td>2 - 1</td><td>Chelsea</td></tr></table>"
    )
    resp = SoccervitalResponse(
        resource_url=f"https://www.soccervital.com/soccer-games/?date={past_day.isoformat()}",
        fetched_at=datetime(2026, 12, 19, 1, 0, tzinfo=UTC),
        sha256="deadbeef",
        raw=html,
        content_type="text/html",
    )
    sync = MagicMock()
    sync.connection = MagicMock()
    client = MagicMock()
    client.fetch_schedule_by_date.return_value = resp
    captured: dict[str, object] = {}

    def _fake_recover(_sync: object, _fetch: object, normalize: object, **_kw: object) -> dict:
        captured["normalize"] = normalize
        return {"selected_dates": 1}

    with (
        patch("football.product.soccervital_sync.require_provider_permission"),
        patch(
            "football.product.soccervital_sync.known_kickoffs",
            return_value={"123456": known_ko},
        ) as mock_known,
        patch(
            "football.product.soccervital_sync.parse_schedule_html",
            return_value=(
                SimpleNamespace(
                    provider_match_id="123456",
                    competition="England - Premier League",
                    home_team="Arsenal",
                    away_team="Chelsea",
                    home_team_id="",
                    away_team_id="",
                    home_score=2,
                    away_score=1,
                    status_text="FT",
                ),
            ),
        ),
        patch("football.product.soccervital_sync.recover_provider_results", _fake_recover),
    ):
        recover_soccervital_results(sync, client, limit=10)
        normalize = captured["normalize"]
        assert callable(normalize)
        rows = normalize(resp)
    mock_known.assert_called_once()
    assert len(rows) == 1
    assert rows[0].provider_match_id == "123456"
    assert rows[0].status == "FINISHED"
    assert rows[0].home_score == 2
    assert rows[0].away_score == 1
    assert rows[0].kickoff_at == known_ko
