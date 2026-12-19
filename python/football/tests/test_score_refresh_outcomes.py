from __future__ import annotations

from argparse import Namespace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from football.product import cli as product_cli
from football.product.score_refresh import (
    FIXTURE_DISPOSITIONS,
    build_fixture_outcomes,
    empty_refresh_summary,
    refresh_result,
    run_concurrently,
    select_eligible_awaiting_fixtures,
)

NOW = datetime(2026, 12, 15, 16, 0, tzinfo=UTC)
WINDOW = (NOW - timedelta(days=1), NOW)


def test_fixture_dispositions_cover_all_required_states() -> None:
    expected = {
        "SCORE_UPDATED",
        "ALREADY_CORRECT",
        "CONSENSUS_APPLIED",
        "WAITING_FOR_VERIFICATION",
        "VERIFICATION_ALREADY_ACTIVE",
        "VERIFICATION_COMPLETED",
        "VERIFICATION_FAILED",
        "WAITING_FOR_REPAIR",
        "REPAIR_ALREADY_ACTIVE",
        "REPAIR_DISPATCH_FAILED",
        "IDENTITY_UNRESOLVED",
        "AMBIGUOUS_MATCH",
        "NO_PROVIDER_RECORD",
        "PROVIDER_HAS_NO_SCORE",
        "PROVIDER_UNAVAILABLE",
        "PROVIDER_DISABLED",
        "PROVIDER_RATE_LIMITED",
        "NOT_YET_PLAYED",
        "NOT_APPLICABLE",
    }
    assert expected <= FIXTURE_DISPOSITIONS


def test_build_fixture_outcomes_classifies_every_fixture() -> None:
    ids = [str(UUID(int=i)) for i in range(1, 12)]
    rows = [
        (ids[0], "POSTPONED", False, False, "VERIFIED", [], {}),
        (ids[1], "SCHEDULED", True, False, "VERIFIED", [], {}),
        (ids[2], "FINISHED", False, False, "VERIFIED", [], {}),
        (ids[3], "FINISHED", False, False, "VERIFIED", [], {}),
        (ids[4], "FINISHED", False, False, "VERIFIED", [], {}),
        (ids[5], "SCHEDULED", False, True, "PROVISIONAL", [], {}),
        (
            ids[6],
            "SCHEDULED",
            False,
            True,
            "VERIFIED",
            ["RESULT_CONFLICT"],
            {"p": "RESULT_CONFLICT"},
        ),
        (ids[7], "SCHEDULED", False, True, "VERIFIED", ["IDENTITY_UNRESOLVED"], {}),
        (ids[8], "SCHEDULED", False, True, "VERIFIED", ["PROVIDER_RATE_LIMITED"], {}),
        (ids[9], "SCHEDULED", False, True, "VERIFIED", ["NOT_YET_PUBLISHED"], {}),
        (ids[10], "SCHEDULED", False, True, "VERIFIED", [], {}),
    ]
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = rows
    outcomes = build_fixture_outcomes(
        conn,
        WINDOW,
        {"pitchapi": {"status": "COMPLETED"}},
        {ids[3], ids[4]},
        consensus={"applied": [ids[4]], "verification_needed": [ids[4]]},
        repair_plan={"actions": [{"worker": "COVERAGE_GAP_REPAIR", "fixture_ids": [ids[5]]}]},
    )
    assert outcomes[ids[0]]["disposition"] == "NOT_APPLICABLE"
    assert outcomes[ids[1]]["disposition"] == "NOT_YET_PLAYED"
    assert outcomes[ids[2]]["disposition"] == "ALREADY_CORRECT"
    assert outcomes[ids[3]]["disposition"] == "SCORE_UPDATED"
    assert outcomes[ids[4]]["disposition"] == "CONSENSUS_APPLIED"
    assert outcomes[ids[4]]["consensus_applied"] is True
    assert outcomes[ids[5]]["disposition"] == "WAITING_FOR_REPAIR"
    assert outcomes[ids[6]]["disposition"] == "WAITING_FOR_VERIFICATION"
    assert outcomes[ids[7]]["disposition"] == "AMBIGUOUS_MATCH"
    assert outcomes[ids[8]]["disposition"] == "PROVIDER_RATE_LIMITED"
    assert outcomes[ids[9]]["disposition"] == "PROVIDER_HAS_NO_SCORE"
    assert outcomes[ids[10]]["disposition"] == "NO_PROVIDER_RECORD"


def test_refresh_result_separates_execution_and_coverage_status() -> None:
    providers = {"pitchapi": {"status": "COMPLETED"}, "soccerway": {"status": "COMPLETED"}}
    # Providers succeeded cleanly, but 1 consensus score awaits verification -> INCOMPLETE coverage.
    res = refresh_result(
        {"VERIFIED": 10},
        1,
        providers,
        {},
        fixture_outcomes={"f1": {"disposition": "CONSENSUS_APPLIED", "consensus_applied": True}},
    )
    assert res["execution_status"] == "SUCCEEDED"
    assert res["coverage_status"] == "INCOMPLETE"
    assert res["consensus_applied"] == 1
    assert res["waiting_for_verification"] == 1

    # All verified and no pending verification/repair -> COMPLETE coverage.
    clean = refresh_result(
        {"VERIFIED": 10},
        2,
        providers,
        {},
        fixture_outcomes={"f1": {"disposition": "SCORE_UPDATED", "consensus_applied": False}},
    )
    assert clean["execution_status"] == "SUCCEEDED"
    assert clean["coverage_status"] == "COMPLETE"

    # Total provider failure -> FAILED execution, BLOCKED coverage.
    failed = refresh_result(
        {"UNRESOLVED": 3},
        0,
        providers,
        {"pitchapi": "err", "soccerway": "err"},
    )
    assert failed["execution_status"] == "FAILED"
    assert failed["coverage_status"] == "BLOCKED"


def test_select_eligible_awaiting_fixtures_small_and_busy_day_and_statuses() -> None:
    # Mix of eligible (0-4h SCHEDULED, SUSPENDED, INTERRUPTED, >4h LIVE, FINISHED missing score)
    # and ineligible (settled FINISHED, LIVE <4h, UPCOMING, POSTPONED, CANCELLED).
    f_sched_2h = UUID(int=1)
    f_susp_1h = UUID(int=2)
    f_intr_1h = UUID(int=3)
    f_live_5h = UUID(int=4)
    f_fin_missing = UUID(int=5)
    f_fin_settled = UUID(int=6)
    f_live_1h = UUID(int=7)
    f_upcoming = UUID(int=8)
    f_postponed = UUID(int=9)
    f_cancelled = UUID(int=10)

    rows = [
        (f_sched_2h, NOW - timedelta(hours=2), "SCHEDULED", None, None, "Team A vs Team B"),
        (f_susp_1h, NOW - timedelta(hours=1), "SUSPENDED", None, None, "Team C vs Team D"),
        (f_intr_1h, NOW - timedelta(hours=1), "INTERRUPTED", None, None, "Team E vs Team F"),
        (f_live_5h, NOW - timedelta(hours=5), "LIVE", None, None, "Team G vs Team H"),
        (f_fin_missing, NOW - timedelta(hours=3), "FINISHED", None, None, "Team I vs Team J"),
        (f_fin_settled, NOW - timedelta(hours=3), "FINISHED", 2, 1, "Settled FC vs Done FC"),
        (f_live_1h, NOW - timedelta(hours=1), "LIVE", 1, 0, "Live FC vs Play FC"),
        (f_upcoming, NOW + timedelta(hours=2), "SCHEDULED", None, None, "Future FC vs Later FC"),
        (f_postponed, NOW - timedelta(hours=3), "POSTPONED", None, None, "Post FC vs Rain FC"),
        (f_cancelled, NOW - timedelta(hours=3), "CANCELLED", None, None, "Cancel FC vs Null FC"),
    ]
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = rows
    # Include duplicates in submitted IDs.
    submitted = [r[0] for r in rows] + [f_sched_2h, f_fin_settled]
    eligible, skipped, names = select_eligible_awaiting_fixtures(
        conn, submitted, window=WINDOW, now=NOW
    )
    assert [fid for fid, _, _ in eligible] == [
        f_sched_2h,
        f_susp_1h,
        f_intr_1h,
        f_live_5h,
        f_fin_missing,
    ]
    assert set(skipped) == {f_fin_settled, f_live_1h, f_upcoming, f_postponed, f_cancelled}
    assert names[str(f_sched_2h)] == "Team A vs Team B"

    # Busy day: 80 awaiting among 1,000 submitted -> only 80 selected.
    busy_rows = [
        (
            UUID(int=100 + i),
            NOW - timedelta(hours=2),
            "SCHEDULED" if i < 80 else "FINISHED",
            None if i < 80 else 1,
            None if i < 80 else 0,
            f"Home {i} vs Away {i}",
        )
        for i in range(1000)
    ]
    conn.execute.return_value.fetchall.return_value = busy_rows
    busy_eligible, busy_skipped, _ = select_eligible_awaiting_fixtures(
        conn, [r[0] for r in busy_rows], window=WINDOW, now=NOW
    )
    assert len(busy_eligible) == 80
    assert len(busy_skipped) == 920


def test_run_concurrently_isolates_provider_exceptions() -> None:
    def boom() -> dict[str, object]:
        raise TimeoutError("provider timed out")

    def ok() -> dict[str, object]:
        return {"status": "COMPLETED", "recovered": 1}

    results = run_concurrently([("broken", boom), ("healthy", ok)])
    assert results["healthy"] == {"status": "COMPLETED", "recovered": 1}
    assert results["broken"]["status"] == "FAILED"
    assert "timed out" in str(results["broken"]["error"])


def test_refresh_scores_requires_fixture_ids_and_stops_early_on_prepass_or_wave1() -> None:
    conn = Mock()
    args_missing = Namespace(
        date=None,
        fixture_id=None,
        matchday=date(2026, 12, 15),
        timezone="UTC",
        competition_id=None,
        fixture_ids=None,
        limit=8,
        data_root=Path("/tmp"),
        database_url="postgresql://unused",
    )
    with pytest.raises(ValueError, match="--fixture-ids"):
        product_cli._refresh_scores(conn, args_missing)

    # All selected fixtures resolved by retained evidence -> 0 external provider calls.
    fid_1 = UUID(int=11)
    fid_2 = UUID(int=12)
    args_ok = Namespace(**{**vars(args_missing), "fixture_ids": f"{fid_1},{fid_2},{fid_1}"})
    with (
        patch("football.product.score_refresh.bind_write_scope"),
        patch("football.product.score_refresh.resolve_competition_root", return_value=None),
        patch(
            "football.product.score_refresh.select_eligible_awaiting_fixtures",
            return_value=(
                [(fid_1, NOW - timedelta(hours=2), "SCHEDULED")],
                [fid_2],
                {str(fid_1): "Arsenal vs Chelsea"},
            ),
        ),
        patch(
            "football.product.score_refresh.recover_from_retained_evidence",
            return_value={
                "awaiting_results_examined": 1,
                "db_recovered": 1,
                "statuses_corrected": 0,
                "remediated_fixtures": [str(fid_1)],
            },
        ),
        patch.object(product_cli, "_recovery_steps") as mock_steps,
        patch.object(
            product_cli,
            "_reconcile_score_consensus",
            return_value={"applied": [], "corrected": [], "verification_needed": []},
        ),
        patch.object(product_cli, "_classify_score_refresh_repairs", return_value={}),
        patch.object(
            product_cli,
            "refresh_summary",
            return_value={"status": "COMPLETED", "recovered": 1, "result": {"selected": 1}},
        ) as mock_summary,
    ):
        summary = product_cli._refresh_scores(conn, args_ok)
    mock_steps.assert_not_called()
    assert summary["recovered"] == 1
    assert mock_summary.call_args.kwargs["skipped_count"] == 1
    assert mock_summary.call_args.kwargs["fixture_ids"] == [fid_1]


def test_empty_refresh_summary_reports_zero_selected_and_skipped() -> None:
    summary = empty_refresh_summary(WINDOW, requested_count=5, skipped_count=5)
    assert summary["recovered"] == 0
    assert summary["providers"] == {}
    assert summary["result"]["selected"] == 0
    assert summary["result"]["skipped"] == 5


def test_build_fixture_outcomes_reports_missing_mapping_and_outside_window_reasons() -> None:
    fid_unmapped = str(UUID(int=21))
    fid_outside = str(UUID(int=22))
    rows = [
        (
            fid_unmapped,
            "SCHEDULED",
            False,
            True,
            "VERIFIED",
            [],
            {},
            "Team A vs Team B",
            False,
            False,
        ),
        (
            fid_outside,
            "SCHEDULED",
            False,
            True,
            "VERIFIED",
            ["PROVIDER_UNAVAILABLE"],
            {"soccerway": "PROVIDER_UNAVAILABLE"},
            "Team C vs Team D",
            True,
            True,
        ),
    ]
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = rows
    outcomes = build_fixture_outcomes(
        conn,
        WINDOW,
        {"soccerway": {"status": "COMPLETED"}},
        set(),
    )
    assert outcomes[fid_unmapped]["disposition"] == "NO_PROVIDER_RECORD"
    assert "verified mapping" in str(outcomes[fid_unmapped]["reason"])
    assert outcomes[fid_outside]["disposition"] == "PROVIDER_UNAVAILABLE"
    assert "date window" in str(outcomes[fid_outside]["reason"])
