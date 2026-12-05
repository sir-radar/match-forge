"""Provider permission at entry and batch boundaries, and composite step skips.

docs/architecture/provider-integrity-center.md, Where permission is checked, item 2 (PR 8).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from football.product.cli import _run_sync_step
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.provider_admission import (
    ProviderSuspendedError,
    require_provider_permission,
)

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import _code, _decide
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
