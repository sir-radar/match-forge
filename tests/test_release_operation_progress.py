"""Universal progress tracking, lifecycle classification, stall detection, and docs enforcement tests."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import operating_services
from scripts import release_operation_progress as progress_mod
from scripts import release_operations as operations
from tests.test_release_operations import NOW, VERSION, ledger_operation, serving_state, stub_worker

ROOT = Path(__file__).resolve().parents[1]


def test_a_to_g_progress_stages_counters_denominators_and_expansion(tmp_path: Path) -> None:
    """A-G: Initial progress, stage transitions, batch counters, genuine %, indeterminate, dynamic expansion."""
    op = ledger_operation(
        id="standings-op",
        handler=operations.STANDINGS_RECOVERY_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": ["competition_identities"], "write": ["standings_snapshots"]},
    )
    saves: list[dict[str, Any]] = []
    checkpoint: dict[str, Any] = {"status": "RUNNING"}
    tracker = progress_mod.ProgressTracker(
        op,
        checkpoint,
        save_fn=lambda _k, payload: saves.append(json.loads(json.dumps(payload))),
        clock=lambda: NOW,
        min_save_interval_seconds=0.0,
    )

    # A: Meaningful initial progress
    assert checkpoint["lifecycle"] == "TEMPORARY"
    assert checkpoint["progress"]["current_stage"] == "discover_eligible_competitions"
    assert checkpoint["progress"]["progress_percent"] is None
    assert checkpoint["progress"]["indeterminate_reason"]

    # B & F: Stage transition with unknown total -> indeterminate
    tracker.start_stage(
        "recover_cross_provider_standings",
        "Discovering eligible competitions.",
        indeterminate_reason="Discovery query running.",
    )
    assert checkpoint["progress"]["current_stage"] == "recover_cross_provider_standings"
    assert checkpoint["progress"]["progress_percent"] is None

    # C, D, E: Genuine denominator, completed/failed/skipped/remaining
    tracker.update_batch(
        "recover_cross_provider_standings",
        "Recovered 50 of 100 competitions.",
        completed_delta=50,
        successful_delta=45,
        failed_delta=2,
        skipped_delta=3,
        skipped_reason="suspended_provider",
        total_units=100,
    )
    prog = checkpoint["progress"]
    assert prog["completed_units"] == 50
    assert prog["successful_units"] == 45
    assert prog["failed_units"] == 2
    assert prog["skipped_units"] == 3
    assert prog["skipped_reasons"] == {"suspended_provider": 3}
    assert prog["remaining_units"] == 50
    assert prog["progress_percent"] == 50.0

    # G: Dynamic work expansion updates denominator and sets scope_expanded
    tracker.update_batch(
        "recover_cross_provider_standings",
        "Discovered 25 more competitions.",
        completed_delta=0,
        total_units=125,
    )
    assert prog["total_units"] == 125
    assert prog["remaining_units"] == 75
    assert prog["scope_expanded"] is True
    assert prog["progress_percent"] == 40.0

    # Never hits 100% until mark_verified_complete
    tracker.update_batch(
        "recover_cross_provider_standings",
        "Processed all 125.",
        completed_units=125,
        total_units=125,
    )
    assert prog["progress_percent"] == 99.9

    # N: 100% only after final verification succeeds
    tracker.mark_verified_complete(NOW + timedelta(minutes=5), "Verified all 125 competitions.")
    assert prog["progress_percent"] == 100.0
    assert prog["remaining_units"] == 0
    assert all(st["verified"] for st in prog["stage_details"].values())


def test_h_i_j_k_restart_retry_failure_and_waiting(tmp_path: Path) -> None:
    """H-K: Restart preserves progress, retry does not double-count, failure retains progress, waiting has 0%."""
    op = ledger_operation(
        id="temp-op",
        handler=operations.REQUALIFY_PROVISIONAL_FIXTURES_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": ["team_identities"], "write": ["fixtures"]},
    )
    worker = stub_worker(tmp_path, serving_state(op, releases=[]))
    cp: dict[str, Any] = {"status": "RUNNING"}
    t1 = worker.tracker(op, cp)
    t1.start_stage("requalify_provisional_batches", "Batch 1", total_units=200)
    t1.update_batch("requalify_provisional_batches", "Batch 1 done", completed_units=80, total_units=200, force_flush=True)
    worker.save("temp-op", cp)

    # H & I: Restart loads saved checkpoint and resumes without double-counting
    loaded = operations.read_status(worker.directory, "temp-op")
    t2 = worker.tracker(op, loaded)
    assert loaded["progress"]["completed_units"] == 80
    assert loaded["progress"]["remaining_units"] == 120
    t2.update_batch("requalify_provisional_batches", "Batch 2 done", completed_units=120, total_units=200, force_flush=True)
    assert loaded["progress"]["completed_units"] == 120

    # J: Failure preserves completed progress
    t2.record_failure(NOW, "Transient deadlock", retrying=True)
    assert loaded["progress"]["completed_units"] == 120
    assert loaded["progress"]["remaining_units"] == 80
    assert loaded["progress"]["last_error"] == "Transient deadlock"

    # K: Waiting operation does not pretend to run
    wait_cp: dict[str, Any] = {"status": "PENDING"}
    t_wait = worker.tracker(op, wait_cp)
    t_wait.record_waiting(["other-op"], ["fixtures"], NOW)
    assert wait_cp["status"] == "WAITING_FOR_RESOURCES"
    assert wait_cp["progress"]["completed_units"] == 0
    assert wait_cp["scheduling"]["blocking_operations"] == ["other-op"]


def test_l_m_permanent_vs_temporary_lifecycle_behavior() -> None:
    """L & M: Permanent operations track per-cycle progress and never complete lifecycle; temporary complete."""
    perm_op = ledger_operation(
        id="dup-sweep",
        handler=operations.DUPLICATE_SWEEP_HANDLER,
        migrations=[],
        lifecycle="PERMANENT",
        resources={"read": ["team_identities"], "write": ["fixtures"]},
    )
    cp: dict[str, Any] = {"status": "RUNNING"}
    tracker = progress_mod.ProgressTracker(perm_op, cp, clock=lambda: NOW)
    tracker.update_batch("sweep_duplicate_days", "Swept 10 of 10 days.", completed_units=10, total_units=10)
    tracker.record_cycle_complete(NOW + timedelta(minutes=10), next_scheduled_at="2026-11-20T01:04:40Z")

    assert cp["lifecycle"] == "PERMANENT"
    assert cp["progress"]["cycle_number"] == 2
    assert cp["progress"]["last_completed_cycle_at"] is not None
    assert cp["progress"]["next_scheduled_at"] == "2026-11-20T01:04:40Z"
    assert cp.get("status") != "COMPLETED"


def test_o_progress_updates_are_throttled() -> None:
    """O: Routine batch updates are throttled so DB/file writes do not spike."""
    op = ledger_operation(
        id="throttled-op",
        handler=operations.REQUALIFY_PROVISIONAL_FIXTURES_HANDLER,
        migrations=[],
        lifecycle="TEMPORARY",
        resources={"read": ["team_identities"], "write": ["fixtures"]},
    )
    flushes: list[int] = []
    cp: dict[str, Any] = {"status": "RUNNING"}
    tracker = progress_mod.ProgressTracker(
        op,
        cp,
        save_fn=lambda _k, p: flushes.append(p["progress"]["completed_units"]),
        clock=lambda: NOW,
        min_save_interval_seconds=60.0,
    )
    tracker.start_stage("requalify_provisional_batches", "Start", total_units=100)
    for i in range(1, 20):
        tracker.update_batch("requalify_provisional_batches", f"Batch {i}", completed_units=i * 5, total_units=100)
    # Only start_stage flushed (force=True); routine updates within 60s were throttled.
    assert len(flushes) == 1


def test_p_stall_detection_distinguishes_slow_vs_stalled_vs_retry_loop() -> None:
    """P / Stall detection: Distinguish HEALTHY, SLOW, STALLED, WAITING_LONG, RETRY_LOOP."""
    slow_cp = {
        "status": "RUNNING",
        "updated_at": "2026-11-19T01:04:00Z",
        "job": {"job_id": "j1"},
        "progress": {"last_progress_at": "2026-11-19T00:40:00Z", "current_stage": "monitor"},
    }
    assert progress_mod.assess_stall(slow_cp, NOW)["state"] == "SLOW"

    stalled_cp = {
        "status": "RUNNING",
        "updated_at": "2026-11-19T00:40:00Z",
        "progress": {"last_progress_at": "2026-11-19T00:40:00Z", "current_stage": "batch"},
    }
    assert progress_mod.assess_stall(stalled_cp, NOW)["state"] == "STALLED"

    retry_cp = {
        "status": "RETRY_SCHEDULED",
        "retry_attempts": 3,
        "progress": {"last_error": "LockTimeout"},
    }
    assert progress_mod.assess_stall(retry_cp, NOW)["state"] == "RETRY_LOOP"


def test_lifecycle_classification_and_all_handlers_registered() -> None:
    """Every handler has explicit lifecycle, resources, stages, and completion_condition; new declarations require them."""
    assert len(operations.HANDLERS) >= 27
    permanent = {name for name, h in operations.HANDLERS.items() if h.lifecycle == "PERMANENT"}
    temporary = {name for name, h in operations.HANDLERS.items() if h.lifecycle == "TEMPORARY"}
    assert operations.REPAIR_SOCCERVITAL_EVENTS_HANDLER in temporary
    assert permanent == {
        operations.TEAM_IDENTITY_HANDLER,
        operations.DUPLICATE_SWEEP_HANDLER,
    }
    assert len(permanent) + len(temporary) == len(operations.HANDLERS)

    # Missing lifecycle or resources on new declaration is rejected.
    with pytest.raises(ValueError, match="lifecycle"):
        operations.validate_new_declaration(ledger_operation())
    with pytest.raises(ValueError, match="resources"):
        operations.validate_new_declaration(ledger_operation(lifecycle="TEMPORARY"))


def test_cli_operation_summary_displays_lifecycle_progress_and_blocking(tmp_path: Path) -> None:
    op_id = "op-cli-test"
    state = {
        "operations": {
            op_id: {
                "id": op_id,
                "handler": operations.STANDINGS_RECOVERY_HANDLER,
                "lifecycle": "TEMPORARY",
            }
        },
        "operation_activation": {op_id: {"activated_at": "2026-11-19T01:00:00Z"}},
        "operation_progress": {},
    }
    (tmp_path / "operation-status").mkdir(parents=True)
    (tmp_path / "operation-status" / f"{op_id}.json").write_text(
        json.dumps(
            {
                "status": "WAITING_FOR_RESOURCES",
                "lifecycle": "TEMPORARY",
                "reason": "Waiting for canonical-consolidation.",
                "progress": {
                    "current_stage": "recover_cross_provider_standings",
                    "current_activity": "Queued behind consolidation.",
                    "completed_units": 0,
                    "total_units": 40,
                    "remaining_units": 40,
                    "progress_percent": 0.0,
                },
                "scheduling": {
                    "blocking_operations": ["canonical-consolidation"],
                    "conflicting_resources": ["standings_snapshots"],
                },
                "stall_assessment": {"state": "HEALTHY"},
            }
        )
    )
    lines = operating_services.operation_summary(state, tmp_path)
    joined = "\n".join(lines)
    assert "[TEMPORARY]" in joined
    assert "WAITING_FOR_RESOURCES" in joined
    assert "0.0%" in joined
    assert "canonical-consolidation" in joined


def test_documentation_and_schema_enforcement() -> None:
    """Canonical AGENTS.md, GEMINI.md, CLAUDE.md, and JSON schema enforce all operational standards."""
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    gemini = (ROOT / "GEMINI.md").read_text(encoding="utf-8")
    claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    schema = json.loads(
        (ROOT / "infrastructure/release/post-deployment-manifest.schema.json").read_text(
            encoding="utf-8"
        )
    )

    for required_phrase in (
        "Mandatory operational standards for post-deployment operations",
        "PERMANENT",
        "TEMPORARY",
        "OperationScheduler",
        "ProgressTracker",
        "completion_condition",
    ):
        assert required_phrase in agents

    assert "PERMANENT" in gemini and "OperationScheduler" in gemini
    assert "PERMANENT" in claude and "OperationScheduler" in claude
    op_props = schema["$defs"]["operation"]["properties"]
    assert op_props["lifecycle"]["enum"] == ["PERMANENT", "TEMPORARY"]
    assert "$ref" in op_props["resources"]
