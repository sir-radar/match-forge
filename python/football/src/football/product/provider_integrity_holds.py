"""Hold reviewed provider-integrity findings out of model input.

A reviewed manifest names fixtures whose history row must not feed ratings, form or
forecasts: contradicted by independent providers, dated impossibly, or a second copy
of a match already in model input. Each one receives an OPERATOR_HOLD result
quarantine; the existing quarantine trigger appends an ineligible history decision.
Nothing is deleted or rewritten, earlier knowledge cutoffs keep what they saw, and an
operator release restores eligibility.

Each batch commits on its own, so holds already opened survive a failure and a rerun
opens only the missing ones. A batch holds the identity admission fence that live
sync workers also take, so batches stay short: a busy fence is waited for within a
bound and retried, and a batch that runs past its time limit is halved and retried.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import Connection, errors
from psycopg.types.json import Jsonb

HOLD_REASON = "OPERATOR_HOLD"
MANIFEST = "config/provider-integrity/openfootball-model-input-holds-v1.json"
BATCH = 250
# Per batch: how long to wait for the admission fence or a row lock, and how long the
# batch may run while it holds the fence.
LOCK_TIMEOUT = "10s"
STATEMENT_TIMEOUT = "60s"
LOCK_ATTEMPTS = 5


@dataclass(frozen=True)
class HoldRun:
    """What one apply call did; ``complete`` is false when its deadline stopped it."""

    opened: int
    batches: int
    complete: bool
    lock_retries: int
    smallest_batch: int

    def record(self) -> dict[str, Any]:
        return {
            "opened": self.opened,
            "batches": self.batches,
            "complete": self.complete,
            "lock_retries": self.lock_retries,
            "smallest_batch": self.smallest_batch,
        }


def load_manifest(path: Path) -> dict[str, Any]:
    manifest = dict(json.loads(path.read_text()))
    columns = manifest["hold_columns"]
    if columns[:3] != ["fixture_id", "categories", "evidence_fixture"]:
        raise ValueError("unexpected hold manifest columns")
    holds = [dict(zip(columns, row, strict=True)) for row in manifest["holds"]]
    if len({hold["fixture_id"] for hold in holds}) != len(holds):
        raise ValueError("hold manifest repeats a fixture")
    known = set(manifest["categories"])
    for hold in holds:
        if not set(hold["categories"].split("+")) <= known:
            raise ValueError(f"unknown hold category for {hold['fixture_id']}")
    manifest["holds"] = holds
    return manifest


def preview(connection: Connection[Any], manifest: dict[str, Any]) -> dict[str, int]:
    """Count manifest fixtures by their current hold and eligibility state."""
    ids = [hold["fixture_id"] for hold in manifest["holds"]]
    row = connection.execute(
        """
        WITH target AS (SELECT unnest(%s::uuid[]) AS fixture_id),
        eligible AS (
            SELECT fixture_id
            FROM football.product_eligible_fixture_history_at(statement_timestamp(), %s::uuid[]))
        SELECT count(*),
               count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM football.product_team_match_history h
                   WHERE h.fixture_id = t.fixture_id)),
               count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM football.product_result_quarantines q
                   WHERE q.fixture_id = t.fixture_id AND q.reason = %s
                     AND q.released_at IS NULL)),
               count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM eligible e WHERE e.fixture_id = t.fixture_id))
        FROM target t
        """,
        (ids, ids, HOLD_REASON),
    ).fetchone()
    assert row is not None
    return {"fixtures": row[0], "with_history": row[1], "held": row[2], "eligible": row[3]}


def apply(
    connection: Connection[Any],
    manifest: dict[str, Any],
    actor: str,
    *,
    deadline: float | None = None,
    stop: Callable[[], bool] | None = None,
    batch: int = BATCH,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> HoldRun:
    """Open a hold for every manifest fixture without one, one committed batch at a time.

    Call it on an idle connection so each batch is its own transaction (inside an open
    transaction the batches are savepoints and nothing commits until the caller does).
    No batch starts after ``deadline`` (on ``clock``), or once ``stop`` (a release
    waiting to cut over) is true after a committed batch; the next call continues.
    """
    return run_batches(
        manifest["holds"],
        lambda chunk: _open(connection, manifest, actor, chunk),
        deadline=deadline,
        stop=stop,
        batch=batch,
        sleep=sleep,
        clock=clock,
    )


def run_batches(
    holds: list[dict[str, Any]],
    write: Callable[[list[dict[str, Any]]], int],
    *,
    deadline: float | None,
    stop: Callable[[], bool] | None,
    batch: int,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> HoldRun:
    """Write manifest rows in bounded batches; ``write`` commits one and counts its rows."""
    opened = batches = lock_retries = waits = 0
    smallest = size = batch
    start = 0
    while start < len(holds):
        expired = deadline is not None and clock() >= deadline
        if expired or (batches and stop is not None and stop()):
            return HoldRun(opened, batches, False, lock_retries, smallest)
        chunk = holds[start : start + size]
        try:
            opened += write(chunk)
        except errors.LockNotAvailable:
            # A live writer holds the admission fence or a dependent work row longer
            # than the bounded wait; let it finish and try the same batch again.
            waits += 1
            lock_retries += 1
            if waits >= LOCK_ATTEMPTS:
                raise
            sleep(min(2.0**waits, 30.0))
            continue
        except errors.QueryCanceled:
            if size == 1:
                raise
            size = max(1, size // 2)
            smallest = min(smallest, size)
            continue
        start += len(chunk)
        batches += 1
        waits = 0
    return HoldRun(opened, batches, True, lock_retries, smallest)


def _open(
    connection: Connection[Any], manifest: dict[str, Any], actor: str, chunk: list[dict[str, Any]]
) -> int:
    with connection.transaction():
        connection.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        connection.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
        cursor = connection.execute(
            """
            INSERT INTO football.product_result_quarantines (fixture_id, reason, evidence)
            SELECT (item ->> 'fixture_id')::uuid, %s, item
            FROM jsonb_array_elements(%s) item
            WHERE EXISTS (SELECT 1 FROM football.matches m
                          WHERE m.id = (item ->> 'fixture_id')::uuid)
              AND NOT EXISTS (
                  SELECT 1 FROM football.product_result_quarantines q
                  WHERE q.fixture_id = (item ->> 'fixture_id')::uuid
                    AND q.reason = %s AND q.released_at IS NULL)
            """,
            (
                HOLD_REASON,
                Jsonb(
                    [
                        {
                            **hold,
                            "manifest": manifest["name"],
                            "owner_directive": manifest["owner_directive"],
                            "actor": actor,
                        }
                        for hold in chunk
                    ]
                ),
                HOLD_REASON,
            ),
        )
        return cursor.rowcount
