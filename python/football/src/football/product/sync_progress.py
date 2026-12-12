"""Best-effort phase reporting for a sync run started by the admin API.

The admin Data Sync page shows ``summary.current_phase`` while a run is active.
Progress is written from a separate autocommit connection: the sync-run control
guard refuses run updates from a transaction that holds data locks, and a
progress write must never extend or abort a data transaction.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

__all__ = ["ProgressReporter", "merge_run_summary", "no_progress", "sync_run_progress"]

ProgressReporter = Callable[[str], None]

_LOGGER = logging.getLogger(__name__)
_MAX_PHASE_LENGTH = 200


def no_progress(phase: str) -> None:
    """Discard progress when no admin run owns this process."""
    del phase


def merge_run_summary(database_url: str, run_id: UUID, patch: dict[str, Any]) -> None:
    """Merge ``patch`` into a running sync run's summary; a failed write is only logged."""
    try:
        # A worker session carries its run identity in PGOPTIONS, and the control guard
        # refuses run updates from such a session. This connection publishes no data, so
        # it must not inherit that identity.
        with psycopg.connect(
            database_url, autocommit=True, connect_timeout=5, options=""
        ) as connection:
            connection.execute(
                """
                UPDATE football.product_sync_runs
                SET summary = COALESCE(summary, '{}'::jsonb) || %s::jsonb
                WHERE run_id = %s AND status = 'RUNNING'
                """,
                (json.dumps(patch), run_id),
            )
    except psycopg.Error as error:
        # Progress is advisory; the run's own outcome is reported at exit.
        _LOGGER.warning("sync progress update failed: %s", error)


def sync_run_progress(database_url: str, run_id: UUID | None) -> ProgressReporter:
    """Return a reporter that records the current phase on a running sync run."""
    if run_id is None or not database_url:
        return no_progress

    def report(phase: str) -> None:
        merge_run_summary(database_url, run_id, {"current_phase": phase[:_MAX_PHASE_LENGTH]})

    return report
