"""Universal progress tracking, stage instrumentation, and stall assessment."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from scripts import release_operations as operations

MAX_RECENT_EVENTS = 25


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _compute_percent(
    completed_units: int, total_units: int | None, *, verified_complete: bool = False
) -> float | None:
    if verified_complete:
        return 100.0
    if total_units is None or total_units <= 0:
        return None
    raw = (completed_units / total_units) * 100.0
    # Never report 100% until final verification succeeds.
    return round(min(99.9, max(0.0, raw)), 1)


def _append_event(
    prog: dict[str, Any],
    *,
    at: str,
    kind: str,
    stage: str | None,
    message: str,
    count: int | None = None,
) -> None:
    events = prog.setdefault("recent_events", [])
    entry: dict[str, Any] = {"at": at, "kind": kind, "message": message}
    if stage:
        entry["stage"] = stage
    if count is not None:
        entry["count"] = count
    events.append(entry)
    if len(events) > MAX_RECENT_EVENTS:
        del events[: len(events) - MAX_RECENT_EVENTS]


class ProgressTracker:
    """Manages universal, durable, throttled progress state on an operation checkpoint."""

    def __init__(
        self,
        operation: dict[str, Any],
        checkpoint: dict[str, Any],
        *,
        save_fn: Callable[[str, dict[str, Any]], None] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        min_save_interval_seconds: float = 5.0,
    ) -> None:
        self.operation = operation
        self.key = str(operation["id"])
        self.checkpoint = checkpoint
        self.save_fn = save_fn
        self.clock = clock
        self.min_save_interval_seconds = min_save_interval_seconds
        self._last_flush_mono = 0.0
        self.ensure_initialized(operation, checkpoint, clock())

    @classmethod
    def ensure_initialized(
        cls,
        operation: dict[str, Any],
        checkpoint: dict[str, Any],
        now: datetime,
    ) -> dict[str, Any]:
        contract = operations.effective_operation_contract(operation)
        checkpoint["lifecycle"] = contract["lifecycle"]
        checkpoint["resources"] = contract["resources"]
        checkpoint.setdefault("completion_condition", contract["completion_condition"])

        prog = checkpoint.get("progress")
        if not isinstance(prog, dict):
            prog = {}
            checkpoint["progress"] = prog

        stages_list = contract["progress_stages"]
        prog.setdefault("current_stage", stages_list[0] if stages_list else "execute")
        prog.setdefault(
            "current_activity",
            f"Initialized {operation.get('purpose') or operation['id']}.",
        )

        # Reconcile legacy processed/remaining counters if present and not yet initialized.
        legacy_proc = checkpoint.get("processed")
        legacy_rem = checkpoint.get("remaining")
        if "completed_units" not in prog:
            prog["completed_units"] = int(legacy_proc) if isinstance(legacy_proc, int) else 0
        if "successful_units" not in prog:
            prog["successful_units"] = prog["completed_units"]
        if "failed_units" not in prog:
            prog["failed_units"] = 0
        if "skipped_units" not in prog:
            prog["skipped_units"] = 0
        if "skipped_reasons" not in prog:
            prog["skipped_reasons"] = {}
        if "total_units" not in prog:
            if isinstance(legacy_proc, int) and isinstance(legacy_rem, int) and (legacy_proc + legacy_rem) > 0:
                prog["total_units"] = legacy_proc + legacy_rem
            else:
                prog["total_units"] = None
        if "remaining_units" not in prog:
            if isinstance(legacy_rem, int):
                prog["remaining_units"] = legacy_rem
            elif prog["total_units"] is not None:
                prog["remaining_units"] = max(0, prog["total_units"] - prog["completed_units"])
            else:
                prog["remaining_units"] = None
        if "progress_percent" not in prog:
            prog["progress_percent"] = _compute_percent(
                prog["completed_units"],
                prog["total_units"],
                verified_complete=checkpoint.get("status") == "COMPLETED",
            )
        if prog["total_units"] is None and not prog.get("indeterminate_reason"):
            prog["indeterminate_reason"] = (
                "Total workload not yet inventoried; awaiting stage discovery."
            )
        prog.setdefault("scope_expanded", False)
        prog.setdefault("started_at", checkpoint.get("started_at") or _iso(now))
        prog.setdefault("last_progress_at", checkpoint.get("updated_at") or _iso(now))
        prog.setdefault("next_stage", stages_list[1] if len(stages_list) > 1 else None)
        prog.setdefault("last_error", (checkpoint.get("failure") or {}).get("summary"))
        prog.setdefault("blocker", None)

        if contract["lifecycle"] == "PERMANENT":
            prog.setdefault("cycle_number", 1)
            prog.setdefault("last_completed_cycle_at", None)
            prog.setdefault("next_scheduled_at", None)

        stage_details = prog.setdefault("stage_details", {})
        for stage_name in stages_list:
            stage_details.setdefault(
                stage_name,
                {
                    "status": "PENDING",
                    "description": stage_name.replace("_", " ").capitalize(),
                    "completed_units": 0,
                    "total_units": None,
                    "remaining_units": None,
                    "failed_units": 0,
                    "skipped_units": 0,
                    "verified": False,
                },
            )
        prog.setdefault("recent_events", [])
        return prog

    @property
    def prog(self) -> dict[str, Any]:
        return self.checkpoint["progress"]

    def flush(self, *, force: bool = False) -> None:
        if self.save_fn is None:
            return
        now_mono = time.monotonic()
        if not force and (now_mono - self._last_flush_mono) < self.min_save_interval_seconds:
            return
        self.save_fn(self.key, self.checkpoint)
        self._last_flush_mono = now_mono

    def start_stage(
        self,
        stage: str,
        activity: str,
        *,
        description: str | None = None,
        total_units: int | None = None,
        indeterminate_reason: str | None = None,
        next_stage: str | None = None,
    ) -> None:
        now_iso = _iso(self.clock())
        prog = self.prog
        prog["current_stage"] = stage
        prog["current_activity"] = activity
        prog["last_progress_at"] = now_iso
        prog["blocker"] = None
        if next_stage is not None:
            prog["next_stage"] = next_stage
        else:
            stages = list(prog.get("stage_details", {}).keys())
            if stage in stages:
                idx = stages.index(stage)
                prog["next_stage"] = stages[idx + 1] if idx + 1 < len(stages) else None

        details = prog.setdefault("stage_details", {})
        st = details.setdefault(
            stage,
            {
                "status": "PENDING",
                "description": description or stage.replace("_", " ").capitalize(),
                "completed_units": 0,
                "total_units": None,
                "remaining_units": None,
                "failed_units": 0,
                "skipped_units": 0,
                "verified": False,
            },
        )
        if description:
            st["description"] = description
        st["status"] = "RUNNING"
        st.setdefault("started_at", now_iso)
        if total_units is not None:
            st["total_units"] = total_units
            st["remaining_units"] = max(0, total_units - int(st.get("completed_units", 0)))
        if indeterminate_reason is not None:
            prog["indeterminate_reason"] = indeterminate_reason

        _append_event(prog, at=now_iso, kind="STAGE_STARTED", stage=stage, message=activity)
        self.flush(force=True)

    def update_batch(
        self,
        stage: str,
        activity: str,
        *,
        completed_delta: int = 0,
        successful_delta: int = 0,
        failed_delta: int = 0,
        skipped_delta: int = 0,
        skipped_reason: str | None = None,
        total_units: int | None = None,
        remaining_units: int | None = None,
        completed_units: int | None = None,
        indeterminate_reason: str | None = None,
        detail: str | None = None,
        force_flush: bool = False,
    ) -> None:
        now_iso = _iso(self.clock())
        prog = self.prog
        prog["current_stage"] = stage
        prog["current_activity"] = activity
        prog["last_progress_at"] = now_iso
        prog["blocker"] = None

        if total_units is not None:
            prev_total = prog.get("total_units")
            if isinstance(prev_total, int) and total_units > prev_total:
                prog["scope_expanded"] = True
                _append_event(
                    prog,
                    at=now_iso,
                    kind="SCOPE_EXPANDED",
                    stage=stage,
                    message=f"Workload expanded from {prev_total} to {total_units} units.",
                    count=total_units - prev_total,
                )
            prog["total_units"] = total_units
            prog["indeterminate_reason"] = None
        elif indeterminate_reason is not None:
            prog["total_units"] = None
            prog["indeterminate_reason"] = indeterminate_reason

        if completed_units is not None:
            prog["completed_units"] = max(0, completed_units)
        elif completed_delta:
            prog["completed_units"] = int(prog.get("completed_units", 0)) + completed_delta

        if successful_delta:
            prog["successful_units"] = int(prog.get("successful_units", 0)) + successful_delta
        elif completed_delta and not failed_delta and not skipped_delta:
            prog["successful_units"] = int(prog.get("successful_units", 0)) + completed_delta

        if failed_delta:
            prog["failed_units"] = int(prog.get("failed_units", 0)) + failed_delta
        if skipped_delta:
            prog["skipped_units"] = int(prog.get("skipped_units", 0)) + skipped_delta
            if skipped_reason:
                reasons = prog.setdefault("skipped_reasons", {})
                reasons[skipped_reason] = int(reasons.get(skipped_reason, 0)) + skipped_delta

        if remaining_units is not None:
            prog["remaining_units"] = max(0, remaining_units)
        elif prog.get("total_units") is not None:
            prog["remaining_units"] = max(
                0, int(prog["total_units"]) - int(prog.get("completed_units", 0))
            )

        prog["progress_percent"] = _compute_percent(
            int(prog.get("completed_units", 0)),
            prog.get("total_units"),
            verified_complete=False,
        )

        # Mirror to legacy top-level processed/remaining for backward compatibility.
        self.checkpoint["processed"] = prog["completed_units"]
        if prog["remaining_units"] is not None:
            self.checkpoint["remaining"] = prog["remaining_units"]

        details = prog.setdefault("stage_details", {})
        st = details.setdefault(
            stage,
            {
                "status": "RUNNING",
                "description": stage.replace("_", " ").capitalize(),
                "completed_units": 0,
                "total_units": None,
                "remaining_units": None,
                "failed_units": 0,
                "skipped_units": 0,
                "verified": False,
            },
        )
        st["status"] = "RUNNING"
        if completed_units is not None:
            st["completed_units"] = max(0, completed_units)
        else:
            st["completed_units"] = int(st.get("completed_units", 0)) + completed_delta
        st["failed_units"] = int(st.get("failed_units", 0)) + failed_delta
        st["skipped_units"] = int(st.get("skipped_units", 0)) + skipped_delta
        if total_units is not None:
            st["total_units"] = total_units
        if remaining_units is not None:
            st["remaining_units"] = max(0, remaining_units)

        if detail:
            _append_event(
                prog,
                at=now_iso,
                kind="BATCH_PROGRESS",
                stage=stage,
                message=detail,
                count=completed_delta or None,
            )
        self.flush(force=force_flush)

    def complete_stage(self, stage: str, *, verified: bool = True, detail: str | None = None) -> None:
        now_iso = _iso(self.clock())
        prog = self.prog
        prog["last_progress_at"] = now_iso
        details = prog.setdefault("stage_details", {})
        st = details.setdefault(
            stage,
            {
                "status": "COMPLETED",
                "description": stage.replace("_", " ").capitalize(),
                "completed_units": 0,
                "total_units": None,
                "remaining_units": 0,
                "failed_units": 0,
                "skipped_units": 0,
                "verified": verified,
            },
        )
        st["status"] = "COMPLETED"
        st["verified"] = verified
        st["completed_at"] = now_iso
        if st.get("remaining_units") is None:
            st["remaining_units"] = 0
        _append_event(
            prog,
            at=now_iso,
            kind="STAGE_COMPLETED",
            stage=stage,
            message=detail or f"Completed stage {stage}.",
        )
        self.flush(force=True)

    def record_waiting(
        self,
        blocking_operations: list[str],
        conflicting_resources: list[str],
        now: datetime | None = None,
        *,
        queue_position: int | None = None,
        reason: str | None = None,
    ) -> None:
        current = now or self.clock()
        now_iso = _iso(current)
        prog = self.prog
        scheduling = self.checkpoint.setdefault("scheduling", {})
        scheduling.setdefault("waiting_since", now_iso)
        scheduling["blocking_operations"] = list(blocking_operations)
        scheduling["conflicting_resources"] = list(conflicting_resources)
        scheduling["last_scheduler_evaluation_at"] = now_iso
        if queue_position is not None:
            scheduling["queue_position"] = queue_position

        blocker_text = (
            f"Waiting for {', '.join(blocking_operations)} "
            f"on {', '.join(conflicting_resources)}."
            if blocking_operations
            else (reason or "Waiting for conflicting resource claims.")
        )
        prog["blocker"] = blocker_text
        prog["current_activity"] = reason or blocker_text
        self.checkpoint["status"] = "WAITING_FOR_RESOURCES"
        self.checkpoint["reason"] = reason or blocker_text
        _append_event(
            prog,
            at=now_iso,
            kind="WAITING_FOR_RESOURCES",
            stage=prog.get("current_stage"),
            message=blocker_text,
        )
        self.flush(force=True)

    def clear_waiting(self, held_resources: dict[str, list[str]]) -> None:
        scheduling = self.checkpoint.setdefault("scheduling", {})
        scheduling.pop("waiting_since", None)
        scheduling["blocking_operations"] = []
        scheduling["conflicting_resources"] = []
        scheduling["held_resources"] = held_resources
        scheduling["last_scheduler_evaluation_at"] = _iso(self.clock())
        self.prog["blocker"] = None

    def record_cycle_complete(
        self,
        now: datetime | None = None,
        *,
        next_scheduled_at: str | None = None,
        detail: str | None = None,
    ) -> None:
        current = now or self.clock()
        now_iso = _iso(current)
        prog = self.prog
        cycle = int(prog.get("cycle_number", 1))
        prog["last_completed_cycle_at"] = now_iso
        prog["next_scheduled_at"] = next_scheduled_at
        prog["cycle_number"] = cycle + 1
        prog["last_progress_at"] = now_iso
        prog["current_activity"] = detail or f"Cycle {cycle} completed; awaiting next scheduled cycle."
        _append_event(
            prog,
            at=now_iso,
            kind="CYCLE_COMPLETED",
            stage=prog.get("current_stage"),
            message=prog["current_activity"],
        )
        self.flush(force=True)

    def mark_verified_complete(
        self,
        now: datetime | None = None,
        verification_summary: str = "Completed and verified.",
    ) -> None:
        current = now or self.clock()
        now_iso = _iso(current)
        prog = self.prog
        prog["last_progress_at"] = now_iso
        prog["current_activity"] = verification_summary
        prog["remaining_units"] = 0
        prog["blocker"] = None
        if prog.get("total_units") is None:
            prog["total_units"] = max(1, int(prog.get("completed_units", 0)))
            if int(prog.get("completed_units", 0)) == 0:
                prog["completed_units"] = prog["total_units"]
                prog["successful_units"] = prog["total_units"]
        prog["progress_percent"] = 100.0
        prog["indeterminate_reason"] = None
        for st in (prog.get("stage_details") or {}).values():
            if st.get("status") != "COMPLETED":
                st["status"] = "COMPLETED"
                st["verified"] = True
                st.setdefault("completed_at", now_iso)
                st["remaining_units"] = 0
        _append_event(
            prog,
            at=now_iso,
            kind="VERIFIED_COMPLETE",
            stage=prog.get("current_stage"),
            message=verification_summary,
        )
        self.flush(force=True)

    def record_failure(
        self,
        now: datetime | None,
        error_message: str,
        *,
        stage: str | None = None,
        retrying: bool = False,
    ) -> None:
        current = now or self.clock()
        now_iso = _iso(current)
        prog = self.prog
        prog["last_error"] = error_message
        prog["blocker"] = error_message if not retrying else None
        target_stage = stage or prog.get("current_stage")
        if target_stage and target_stage in (prog.get("stage_details") or {}):
            st = prog["stage_details"][target_stage]
            st["error"] = error_message
            if not retrying:
                st["status"] = "FAILED"
        _append_event(
            prog,
            at=now_iso,
            kind="RETRY_SCHEDULED" if retrying else "FAILED",
            stage=target_stage,
            message=error_message,
        )
        self.flush(force=True)


def assess_stall(
    checkpoint: dict[str, Any],
    now: datetime | None = None,
    *,
    progress_stall_seconds: int = 900,
    wait_alert_seconds: int = 1800,
    retry_loop_threshold: int = 3,
) -> dict[str, Any]:
    """Classify whether an open operation is healthy, legitimately slow, or stalled."""
    current = now or datetime.now(UTC)
    status = str(checkpoint.get("status") or "PENDING")
    prog = checkpoint.get("progress") or {}
    scheduling = checkpoint.get("scheduling") or {}
    retry_attempts = int(checkpoint.get("retry_attempts") or 0)

    if status in operations.TERMINAL or status == "PAUSED":
        return {"state": "HEALTHY", "reason": None, "evidence": {}}

    if retry_attempts >= retry_loop_threshold:
        return {
            "state": "RETRY_LOOP",
            "reason": f"Repeatedly retrying ({retry_attempts} attempts) without clearing failure.",
            "evidence": {
                "retry_attempts": retry_attempts,
                "last_error": prog.get("last_error"),
            },
        }

    if status == "WAITING_FOR_RESOURCES":
        waiting_since = _parse_iso(scheduling.get("waiting_since"))
        if waiting_since is not None:
            waited = int((current - waiting_since).total_seconds())
            if waited >= wait_alert_seconds:
                return {
                    "state": "WAITING_LONG",
                    "reason": f"Waiting for resources for {waited}s (threshold {wait_alert_seconds}s).",
                    "evidence": {
                        "waited_seconds": waited,
                        "blocking_operations": scheduling.get("blocking_operations") or [],
                        "conflicting_resources": scheduling.get("conflicting_resources") or [],
                    },
                }
        return {"state": "HEALTHY", "reason": None, "evidence": {}}

    if status == "RUNNING":
        lease_exp = _parse_iso(scheduling.get("lease_expires_at"))
        if lease_exp is not None and lease_exp <= current:
            return {
                "state": "HEARTBEAT_MISSING",
                "reason": "Worker lease expired while operation remained RUNNING.",
                "evidence": {"lease_expires_at": scheduling.get("lease_expires_at")},
            }
        last_prog = _parse_iso(prog.get("last_progress_at") or checkpoint.get("updated_at"))
        if last_prog is not None:
            idle_sec = int((current - last_prog).total_seconds())
            if idle_sec >= progress_stall_seconds:
                # If a detached job or active heartbeat is recent, classify as SLOW rather than STALLED.
                updated_at = _parse_iso(checkpoint.get("updated_at"))
                if updated_at is not None and (current - updated_at).total_seconds() < 180 and checkpoint.get("job"):
                    return {
                        "state": "SLOW",
                        "reason": f"Detached job active; {idle_sec}s since last unit increment.",
                        "evidence": {"idle_seconds": idle_sec},
                    }
                return {
                    "state": "STALLED",
                    "reason": f"No progress recorded for {idle_sec}s (threshold {progress_stall_seconds}s).",
                    "evidence": {
                        "idle_seconds": idle_sec,
                        "current_stage": prog.get("current_stage"),
                    },
                }
    return {"state": "HEALTHY", "reason": None, "evidence": {}}
