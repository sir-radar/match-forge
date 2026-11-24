from types import SimpleNamespace
from typing import Any, cast

import pytest
from football.product import soccerway_recovery
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import RequestPacer
from football.providers.soccerway import SoccerwayClient


def test_backfill_rate_includes_mapping_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    elapsed = 0.0

    def read_one_page(run: Any, *_args: object, **_kwargs: object) -> dict[str, str]:
        nonlocal elapsed
        if run.counts.attempted_requests == 0:
            elapsed += 30
            run.counts.attempted_requests = 1
        return {}

    def repair(*_args: object, **_kwargs: object) -> dict[str, object]:
        nonlocal elapsed
        elapsed += 90
        return {"aligned": 1}

    monkeypatch.setattr(soccerway_recovery, "_backfill_targets", lambda _sync: [])
    monkeypatch.setattr(soccerway_recovery, "_read_within_budget", read_one_page)
    monkeypatch.setattr(soccerway_recovery, "repair_soccerway_mappings", repair)
    sync = cast(OperationalProviderSync, SimpleNamespace(pacer=RequestPacer(0)))
    summary = soccerway_recovery.backfill_soccerway_history(
        sync, SoccerwayClient(), clock=lambda: elapsed, max_requests=10
    )

    assert summary["requests_per_hour"] == 30.0
    assert summary["elapsed_seconds"] == 120.0
    assert summary["mapping_repair"] == {"aligned": 1}
    assert summary["ended"] == "NO_DUE_RESULT_ROUTES"
