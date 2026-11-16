"""PitchAPI live polling: the rollback switch, limits and snapshot timing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from football.product import cli
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.pitchapi_live import LiveTarget, live_snapshot_observation
from football.providers.pitchapi import PitchApiLiveSnapshot

NOW = datetime(2026, 11, 16, 19, 30, tzinfo=UTC)


def _target() -> LiveTarget:
    return LiveTarget(
        provider_match_id="m_Live01",
        fixture_id=uuid4(),
        provider_competition_id="l_Live01",
        provider_competition_name="League",
        provider_home_team_id="t_Home01",
        home_team_name="Home",
        provider_away_team_id="t_Away01",
        away_team_name="Away",
        kickoff_at=NOW - timedelta(minutes=40),
    )


def _snapshot(*, snapshot_at: datetime, stale: bool) -> PitchApiLiveSnapshot:
    return PitchApiLiveSnapshot(
        provider_match_id="m_Live01",
        provider_home_team_id="t_Home01",
        provider_away_team_id="t_Away01",
        provider_status="started",
        status="LIVE",
        live=True,
        period="1H",
        minute=39,
        added_time=None,
        home_score=1,
        away_score=1,
        snapshot_at=snapshot_at,
        age_seconds=int((NOW - snapshot_at).total_seconds()),
        stale=stale,
        observed_at=NOW,
    )


@pytest.mark.parametrize("stale", [False, True])
def test_snapshot_observation_uses_pitchapi_fetch_time(stale: bool) -> None:
    snapshot_at = NOW - timedelta(seconds=400 if stale else 4)
    row = live_snapshot_observation(_target(), _snapshot(snapshot_at=snapshot_at, stale=stale))
    assert row.observed_at == snapshot_at
    assert row.source_updated_at is None
    assert (row.status, row.home_score, row.away_score, row.minute) == ("LIVE", 1, 1, 39)
    assert row.kickoff_at == NOW - timedelta(minutes=40)


def test_disabled_switch_sends_no_request(tmp_path: Path) -> None:
    connection = MagicMock()
    client = MagicMock()
    sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
    result = sync.poll_pitchapi_live(client, NOW, enabled=False)
    assert result["enabled"] is False and result["requests"] == 0
    client.live_match.assert_not_called()
    connection.execute.assert_not_called()


def test_fotmob_never_polls_pitchapi_live(tmp_path: Path) -> None:
    connection = MagicMock()
    sync = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    assert sync.poll_pitchapi_live(MagicMock(), NOW, enabled=True)["requests"] == 0
    connection.execute.assert_not_called()


def test_allowance_never_exceeds_the_per_key_minute(tmp_path: Path) -> None:
    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = (60,)
    client = MagicMock()
    sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
    result = sync.poll_pitchapi_live(client, NOW, enabled=True, max_matches=20)
    assert result["allowance"] == 0 and result["requests"] == 0
    client.live_match.assert_not_called()


@pytest.mark.parametrize("value", [0, 61])
def test_max_matches_is_bounded(tmp_path: Path, value: int) -> None:
    sync = OperationalProviderSync(MagicMock(), tmp_path, provider_code="pitchapi")
    with pytest.raises(ValueError, match="between 1 and 60"):
        sync.poll_pitchapi_live(MagicMock(), NOW, enabled=True, max_matches=value)


def test_cli_switch_defaults_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MATCHFORGE_PITCHAPI_LIVE_ENABLED", raising=False)
    monkeypatch.delenv("MATCHFORGE_PITCHAPI_LIVE_MAX_MATCHES", raising=False)
    monkeypatch.delenv("MATCHFORGE_PITCHAPI_LIVE_MODE", raising=False)
    monkeypatch.delenv("MATCHFORGE_PITCHAPI_LIVE_FALLBACK_AFTER_SECONDS", raising=False)
    assert cli._pitchapi_live_settings() == {
        "live_enabled": False,
        "live_max_matches": 20,
        "live_mode": "fallback",
        "live_fallback_after": timedelta(seconds=240),
    }
    monkeypatch.setenv("MATCHFORGE_PITCHAPI_LIVE_MODE", "both")
    with pytest.raises(ValueError, match="fallback or all"):
        cli._pitchapi_live_settings()
    monkeypatch.setenv("MATCHFORGE_PITCHAPI_LIVE_MODE", "all")
    monkeypatch.setenv("MATCHFORGE_PITCHAPI_LIVE_ENABLED", "true")
    monkeypatch.setenv("MATCHFORGE_PITCHAPI_LIVE_MAX_MATCHES", "61")
    with pytest.raises(ValueError, match="between 1 and 60"):
        cli._pitchapi_live_settings()
