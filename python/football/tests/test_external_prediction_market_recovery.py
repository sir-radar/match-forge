"""Tests for idempotent, restartable historical external market recovery."""

from __future__ import annotations

import uuid
from typing import Any

from football.product import external_prediction_market_recovery as recovery_mod


def test_historical_recovery_dry_run_apply_and_idempotency(monkeypatch: Any) -> None:
    p_dnb = uuid.uuid4()
    p_hweh = uuid.uuid4()
    p_btts = uuid.uuid4()
    p_immutable = uuid.uuid4()
    p_unknown = uuid.uuid4()
    p_already = uuid.uuid4()

    rows = [
        {
            "prediction_id": p_dnb,
            "source_code": "r2bet",
            "market": "UNMAPPED",
            "selection": "DNB(1)",
            "raw_label": "DNB(1)",
            "approved_immutable": False,
            "settlement_state": "PENDING",
            "blocker": "UNSUPPORTED_MARKET",
        },
        {
            "prediction_id": p_hweh,
            "source_code": "r2bet",
            "market": "UNMAPPED",
            "selection": "HWEH",
            "raw_label": "HWEH",
            "approved_immutable": False,
            "settlement_state": "PENDING",
            "blocker": "UNSUPPORTED_MARKET",
        },
        {
            "prediction_id": p_btts,
            "source_code": "freepickz_com",
            "market": "UNMAPPED",
            "selection": "Both Teams to Score No",
            "raw_label": "Both Teams to Score No",
            "approved_immutable": False,
            "settlement_state": "PENDING",
            "blocker": "UNSUPPORTED_MARKET",
        },
        {
            "prediction_id": p_immutable,
            "source_code": "r2bet",
            "market": "RESULT_1X2",
            "selection": "HOME_WIN",
            "raw_label": "DNB(1)",
            "approved_immutable": True,
            "settlement_state": "WON",
            "blocker": None,
        },
        {
            "prediction_id": p_unknown,
            "source_code": "tips1960",
            "market": "UNMAPPED",
            "selection": "Exotic Unknown Pick",
            "raw_label": "Exotic Unknown Pick",
            "approved_immutable": False,
            "settlement_state": "PENDING",
            "blocker": "UNSUPPORTED_MARKET",
        },
        {
            "prediction_id": p_already,
            "source_code": "soccervital",
            "market": "RESULT_1X2",
            "selection": "HOME_WIN",
            "raw_label": "1",
            "approved_immutable": False,
            "settlement_state": "WON",
            "blocker": None,
        },
    ]

    recorded: list[tuple[uuid.UUID, str, str]] = []

    class FakeCursor:
        def __init__(self, data: list[dict[str, Any]]) -> None:
            self._data = data

        def __enter__(self) -> FakeCursor:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, sql: str, params: dict[str, Any] | None = None) -> FakeCursor:
            return self

        def fetchall(self) -> list[dict[str, Any]]:
            return self._data

    class FakeConn:
        autocommit = True

        def cursor(self, **kwargs: Any) -> FakeCursor:
            return FakeCursor(rows)

        def commit(self) -> None:
            return None

    monkeypatch.setattr(recovery_mod, "load_active_alias_overrides", lambda conn: {})

    def fake_record(
        conn: Any,
        *,
        prediction_id: uuid.UUID,
        canonical_market_id: str,
        canonical_selection: str,
        **kwargs: Any,
    ) -> uuid.UUID | None:
        recorded.append((prediction_id, canonical_market_id, canonical_selection))
        rows_by_id[prediction_id]["market"] = canonical_market_id
        rows_by_id[prediction_id]["selection"] = canonical_selection
        return uuid.uuid4()

    rows_by_id = {r["prediction_id"]: r for r in rows}

    monkeypatch.setattr(recovery_mod, "record_prediction_market_resolution", fake_record)

    conn = FakeConn()
    dry = recovery_mod.recover_historical_external_markets(conn, dry_run=True)
    assert dry.dry_run is True
    assert dry.total_examined == 6
    assert dry.previously_unknown == 4
    assert dry.newly_recognized == 3
    assert dry.newly_resolved == 0
    assert dry.skipped_approved_immutable == 1
    assert dry.still_unsupported == 1
    assert recorded == []

    applied = recovery_mod.recover_historical_external_markets(conn, dry_run=False)
    assert applied.dry_run is False
    assert applied.newly_recognized == 3
    assert applied.newly_resolved == 3
    assert applied.skipped_approved_immutable == 1
    assert applied.still_unsupported == 1
    assert set(recorded) == {
        (p_dnb, "DRAW_NO_BET", "HOME"),
        (p_hweh, "WIN_EITHER_HALF", "HOME"),
        (p_btts, "BTTS", "BTTS_NO"),
    }

    # Restarting/re-running is idempotent: zero new resolutions
    recorded.clear()
    second = recovery_mod.recover_historical_external_markets(conn, dry_run=False)
    assert second.newly_recognized == 0
    assert second.newly_resolved == 0
    assert second.still_unsupported == 1
    assert recorded == []
