"""Unit tests for External Predictions backlog remediation."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

from football.product import external_prediction_backlog_remediation as rem


def test_dry_run_report_returns_exact_counts() -> None:
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.execute.return_value.fetchone.side_effect = [
        {"total": 100, "unmatched": 12},
        {"cnt": 3},
    ]
    cursor.execute.return_value.fetchall.side_effect = [
        [
            {"reason": "MULTIPLE_CANDIDATES", "rows": 8},
            {"reason": "NO_CORRESPONDING_FIXTURE", "rows": 4},
        ],
        [{"source_code": "eaglepredict", "rows": 7}, {"source_code": "r2bet", "rows": 5}],
    ]

    report = rem.dry_run_report(conn)
    assert report == {
        "total_predictions": 100,
        "unmatched_total": 12,
        "unmatched_by_reason": {"MULTIPLE_CANDIDATES": 8, "NO_CORRESPONDING_FIXTURE": 4},
        "unmatched_by_source": {"eaglepredict": 7, "r2bet": 5},
        "date_mismatched_associated": 3,
    }


def test_run_remediation_dry_run_does_not_mutate(monkeypatch: Any) -> None:
    conn = MagicMock()
    baseline = {
        "total_predictions": 50,
        "unmatched_total": 5,
        "unmatched_by_reason": {"KICKOFF_MISMATCH": 5},
        "unmatched_by_source": {"statarea": 5},
        "date_mismatched_associated": 0,
    }
    monkeypatch.setattr(rem, "dry_run_report", lambda _c: baseline)

    state = rem.run_remediation(conn, dry_run=True)
    assert state["completed"] is True
    assert state["before"] == baseline
    assert state["after"] == baseline
    assert state["deleted"] == 0
    assert state["dates_moved"] == 0


def test_delete_irreconcilable_protects_ambiguous_identities() -> None:
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    protected_id = UUID(int=101)
    stale_id = UUID(int=102)
    cursor.execute.return_value.fetchall.return_value = [
        {
            "prediction_id": protected_id,
            "source_code": "slybet",
            "prediction_date": date(2026, 10, 30),
            "competition_text": "Portugal",
            "home_team_text": "Tondela",
            "away_team_text": "Felgueiras 1932",
            "reason": "CANONICAL_IDENTITY_UNRESOLVED",
        },
        {
            "prediction_id": stale_id,
            "source_code": "r2bet",
            "prediction_date": date(2026, 10, 18),
            "competition_text": "UEFA Nations League",
            "home_team_text": "Poland",
            "away_team_text": "Romania",
            "reason": "NO_CORRESPONDING_FIXTURE",
        },
    ]

    state: dict[str, Any] = {"deleted": 0, "deleted_ids": [], "retained_exceptions": []}
    rem._delete_irreconcilable_predictions(conn, state)

    assert state["deleted"] == 1
    assert state["deleted_ids"] == [str(stale_id)]
    assert len(state["retained_exceptions"]) == 1
    assert state["retained_exceptions"][0]["prediction_id"] == str(protected_id)


def test_fix_statarea_timezone_rows_shifts_cet_to_utc() -> None:
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    pred_id = UUID(int=202)
    cursor.execute.return_value.fetchall.return_value = [
        {
            "prediction_id": pred_id,
            "prediction_date": date(2026, 12, 16),
            "source_kickoff_at": datetime(2026, 12, 16, 21, 0, tzinfo=UTC),
        }
    ]
    state: dict[str, Any] = {"statarea_tz_corrected": 0}
    rem._fix_statarea_timezone_rows(conn, state)
    assert state["statarea_tz_corrected"] == 1
    insert_call = cursor.execute.call_args_list[1]
    assert insert_call[0][1][1] == date(2026, 12, 16)
    assert insert_call[0][1][2] == datetime(2026, 12, 16, 20, 0, tzinfo=UTC)


def test_ensure_case_a_merged_submits_duplicate_report(monkeypatch: Any) -> None:
    from football.product import fixture_duplicate_reports as reports

    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.execute.return_value.fetchall.return_value = [
        {"fixture_id": "490ffee1-4f95-5206-b99e-64eaa13ba3fa", "resolution_status": None},
        {"fixture_id": "b0c48662-5ad7-5705-818e-4f74bc198030", "resolution_status": "UNIQUE"},
    ]
    submitted: list[dict[str, Any]] = []
    monkeypatch.setattr(reports, "preview", lambda _c, _req: {"evidence_version": "a" * 64})
    monkeypatch.setattr(
        reports,
        "submit",
        lambda _c, req, actor: (
            submitted.append({"req": req, "actor": actor}) or {"consolidated": True}
        ),
    )

    state: dict[str, Any] = {"duplicate_groups_resolved": 0}
    rem._ensure_case_a_merged(conn, state)

    assert state["duplicate_groups_resolved"] == 1
    assert len(submitted) == 1
    assert submitted[0]["actor"] == "admin:session"
    assert submitted[0]["req"]["preferred_fixture_id"] == "b0c48662-5ad7-5705-818e-4f74bc198030"
