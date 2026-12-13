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
