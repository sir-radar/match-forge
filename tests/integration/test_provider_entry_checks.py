"""Provider permission at entry and batch boundaries, and composite step skips.

docs/architecture/provider-integrity-center.md, Where permission is checked, item 2 (PR 8).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import football.product.official_sources as registry
import psycopg
import pytest
from football.product.cli import _run_sync_step, _soccerway_sync
from football.product.history_requests import HistoryDeferred
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.provider_admission import (
    ProviderSuspendedError,
    require_provider_permission,
)
from football.providers.sources.contracts import ProviderPayload

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import _code, _decide
from tests.integration.test_official_sources import _admit, _reader, connection  # noqa: F401
from tests.integration.test_team_identity_correction import isolated_database

SUSPEND = {"state": "SUSPENDED", "canonical_level": "NONE", "model_input_level": "NONE"}


def test_fetch_needs_staging_and_canonical_needs_full() -> None:
    with isolated_database() as url, psycopg.connect(url) as c:
        assert require_provider_permission(c, _code()) is None  # not registered yet
        code = _code()
        admit_provider(c, code)
        assert require_provider_permission(c, code, "CANONICAL") is not None
        _decide(c, code)  # RESTRICTED: staging only
        assert require_provider_permission(c, code) is not None
        with pytest.raises(ProviderSuspendedError, match="restricted"):
            require_provider_permission(c, code, "CANONICAL")
        _decide(c, code, **SUSPEND)
        with pytest.raises(ProviderSuspendedError, match="suspended"):
            require_provider_permission(c, code)


def test_composite_step_skips_a_provider_that_is_not_permitted() -> None:
    with isolated_database() as url, psycopg.connect(url) as c:
        code = _code()
        admit_provider(c, code)
        _decide(c, code, **SUSPEND)
        c.commit()
        errors: dict[str, str] = {}
        result = _run_sync_step(
            c, "step", lambda: require_provider_permission(c, code) or {}, errors
        )
        assert errors == {}
        assert result is not None
        assert result["status"] == "PROVIDER_NOT_PERMITTED"
        assert result["provider"] == code


def test_a_decision_during_a_run_stops_it_before_the_next_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_database() as url, psycopg.connect(url) as worker:
        admit_provider(worker, "fotmob")
        worker.commit()
        sync = OperationalProviderSync(worker, tmp_path, provider_code="fotmob")
        monkeypatch.setattr(sync, "_record_response", lambda *_: uuid4())
        monkeypatch.setattr(sync, "_calendar_rows", lambda *_: ())
        monkeypatch.setattr(sync, "_ingest_observations", lambda *_, **__: [])
        fetched: list[date] = []

        def fetch(day: date) -> Any:
            fetched.append(day)
            with psycopg.connect(url) as owner:
                _decide(owner, "fotmob", **SUSPEND)
            return {}

        with pytest.raises(ProviderSuspendedError):
            sync._sync_dates(
                date(2026, 12, 1),
                date(2026, 12, 3),
                fetch=fetch,
                normalize=lambda _: (),
                detail=lambda _: None,
                details_limit=0,
                live_details_limit=0,
                competition_id=None,
            )
        assert fetched == [date(2026, 12, 3)]


def test_soccerway_stops_before_its_next_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "true")
    monkeypatch.setattr(
        "football.providers.sources.flashscore.FlashscoreSource.feed_signature",
        lambda source, page: "test-signature",
    )
    opened: list[object] = []
    monkeypatch.setattr(
        "football.providers.sources.flashscore.open_bounded",
        lambda request, *, timeout: opened.append(request),
    )
    with isolated_database() as url, psycopg.connect(url) as c:
        admit_provider(c, "soccerway")
        c.commit()
        _, client = _soccerway_sync(c, tmp_path, historical=True)
        client._signed = ProviderPayload(  # type: ignore[attr-defined]
            provider="soccerway",
            resource_key="home",
            acquired_at=datetime.now(UTC),
            raw=b"<html>",
            media_type="text/html",
        )
        with psycopg.connect(url) as owner:
            _decide(owner, "soccerway", **SUSPEND)
        with pytest.raises(HistoryDeferred, match="PROVIDER_NOT_PERMITTED"):
            client.matches_by_date(datetime.now(UTC).date())
        assert opened == []
        c.rollback()
        with pytest.raises(ProviderSuspendedError):
            _soccerway_sync(c, tmp_path)


def test_official_scope_is_not_fetched_while_its_provider_is_not_permitted(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    _admit(connection)
    admit_provider(connection, "official_example_fa")
    _decide(connection, "official_example_fa", **SUSPEND)
    fetched: list[str] = []

    def reader(base: str) -> Any:
        fetched.append(base)
        return _reader()(base)

    refused = registry.sync_scope(
        connection, "example_fa", "premier", tmp_path, run_id=None, scheduled=False, reader=reader
    )
    assert refused["status"] == "FAILED"
    assert str(refused["issue"]).startswith("PROVIDER_NOT_PERMITTED")
    assert fetched == []


def test_scope_work_is_not_claimed_while_its_provider_is_not_permitted(tmp_path: Path) -> None:
    from football.product.provider_history_scopes import claim_scope

    with isolated_database() as url, psycopg.connect(url) as c:
        admit_provider(c, "pitchapi")
        c.execute(
            """INSERT INTO football.product_provider_history_scopes
               (provider_code,provider_competition_id,season_label,status)
               VALUES ('pitchapi','12','2026','PENDING')"""
        )
        c.commit()
        sync = OperationalProviderSync(c, tmp_path, provider_code="pitchapi")
        _decide(c, "pitchapi", **SUSPEND)
        c.commit()
        assert claim_scope(sync, None, None) is None
        row = c.execute(
            "SELECT status FROM football.product_provider_history_scopes "
            "WHERE provider_code='pitchapi' AND provider_competition_id='12'"
        ).fetchone()
        assert row == ("PENDING",)  # Still queued, with its cursor, for a later decision.
