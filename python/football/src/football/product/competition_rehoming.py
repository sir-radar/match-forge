"""Move redirected competition copies' fixtures to their root (V3 R08_ID, COMP-01).

``football.competition_identity_redirects`` records that a competition copy (a
superseded FotMob group-id edition, a season-named history copy) is the same
competition as its verified root. This job moves the copy's product fixtures and
history rows to the root in bounded batches through
``football.rehome_competition_batch``; the existing triggers record history
decisions and enqueue refreshes as for any other change. Each moved fixture is
reassessed at once by the scoped same-event resolver, so a match that both
competitions held becomes one served fixture (a ``DUPLICATE_RESOLVED`` member,
never a delete). A copy left with no product rows is retired and leaves the public
competition list; it stays for lineage and provider mappings. Every move is
journaled in ``football.competition_fixture_moves`` and reversible.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, TypeVar
from uuid import UUID

from psycopg import Connection
from psycopg.errors import LockNotAvailable

from football.product.fixture_reconciliation import (
    FixtureNeighborhoodLimitError,
    reconcile_product_fixtures,
)

BATCH_SIZE = 200
RECONCILE_CHUNK = 32

T = TypeVar("T")

_PENDING = """
SELECT r.redirect_id, r.competition_id
FROM football.competition_identity_redirects r
WHERE r.reversed_at IS NULL
  AND (EXISTS (SELECT 1 FROM football.product_fixtures f WHERE f.competition_id = r.competition_id)
       OR EXISTS (SELECT 1 FROM football.product_team_match_history h
                  WHERE h.competition_id = r.competition_id)
       OR NOT football.product_competition_retired(r.competition_id))
ORDER BY r.decided_at, r.redirect_id
"""


def run(
    connection: Connection[Any],
    budget: timedelta,
    *,
    batch_size: int = BATCH_SIZE,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    stop: Callable[[], bool] | None = None,
) -> dict[str, int]:
    """Move batches until every redirected copy is retired or the budget is spent.

    Each batch commits on its own, so a stopped run keeps everything it moved and
    the next run continues from what is left. ``stop`` (a release waiting to cut
    over) ends the run between committed batches once one has moved.
    """
    deadline = clock() + budget
    totals = {
        "fixtures": 0,
        "history": 0,
        "resolved": 0,
        "deferred": 0,
        "retired": 0,
        "lock_waits": 0,
        "remaining_copies": 0,
    }

    def locked(step: Callable[[], T]) -> T | None:
        # Ingestion holds the admission lock in short bursts; a lock timeout costs
        # only this batch's transaction, so wait and try again until the budget ends.
        while clock() < deadline:
            try:
                return step()
            except LockNotAvailable:
                connection.rollback()
                totals["lock_waits"] += 1
        return None

    pending = connection.execute(_PENDING).fetchall()
    connection.commit()
    for position, (redirect, _copy) in enumerate(pending):
        while True:
            started = position or totals["fixtures"] or totals["history"]
            if started and stop is not None and stop():
                totals["remaining_copies"] = len(pending) - position
                return totals
            moved = locked(partial(_move, connection, redirect, batch_size))
            if moved is None:
                totals["remaining_copies"] = len(pending) - position
                return totals
            fixtures = tuple(UUID(value) for value in moved["fixtures"])
            # Scoped reconciliation takes at most RECONCILE_CHUNK fixtures at a time.
            # Moved fixtures are already queued for the same-event resolver, so a
            # chunk the budget cuts off is still reassessed later.
            for start in range(0, len(fixtures), RECONCILE_CHUNK):
                chunk = fixtures[start : start + RECONCILE_CHUNK]
                resolved, deferred = _reconcile(connection, chunk, locked)
                totals["resolved"] += resolved
                totals["deferred"] += deferred
            totals["fixtures"] += len(fixtures)
            totals["history"] += int(moved["history"])
            totals["retired"] += int(bool(moved["retired"]))
            if moved["retired"] or (not fixtures and not moved["history"]):
                # Retired, or only rows the same-event queue still holds are left.
                break
    return totals


def _move(connection: Connection[Any], redirect: Any, batch_size: int) -> dict[str, Any]:
    row = connection.execute(
        "SELECT football.rehome_competition_batch(%s,%s)", (redirect, batch_size)
    ).fetchone()
    assert row is not None
    connection.commit()
    moved: dict[str, Any] = row[0]
    if moved.get("retired"):
        _ensure_retired_mappings_repointed(connection, redirect)
    return moved


def _ensure_retired_mappings_repointed(connection: Connection[Any], redirect: Any) -> None:
    """Ensure provider mappings closed during retirement are active on the canonical root."""
    with connection.transaction():
        connection.execute(
            "SELECT football.acquire_transaction_lock("
            "20, 'product-identity-admission', false, true)"
        )
        connection.execute(
            """
            INSERT INTO football.competition_provider_mappings (
                competition_id, provider_id, provider_competition_id,
                provider_competition_scope, valid_from, first_seen_at, last_seen_at,
                mapping_method, mapping_confidence, source_snapshot_id
            )
            SELECT DISTINCT ON (
                m.provider_id, m.provider_competition_id, m.provider_competition_scope
            )
                r.root_competition_id,
                m.provider_id, m.provider_competition_id, m.provider_competition_scope,
                m.valid_to,
                m.first_seen_at, m.last_seen_at,
                m.mapping_method, m.mapping_confidence, m.source_snapshot_id
            FROM football.competition_identity_redirects r
            JOIN football.competition_provider_mappings m
              ON m.competition_id = r.competition_id
            JOIN football.competition_retirements ret
              ON ret.competition_id = r.competition_id
            WHERE r.redirect_id = %s
              AND m.valid_to IS NOT NULL
              AND m.valid_to = ret.retired_at
              AND NOT EXISTS (
                  SELECT 1 FROM football.competition_provider_mappings existing
                  WHERE existing.provider_id = m.provider_id
                    AND existing.provider_competition_id = m.provider_competition_id
                    AND existing.provider_competition_scope = m.provider_competition_scope
                    AND tstzrange(existing.valid_from, existing.valid_to, '[)')
                        && tstzrange(m.valid_to, NULL, '[)')
              )
            ORDER BY m.provider_id, m.provider_competition_id,
                     m.provider_competition_scope, m.valid_to DESC
            ON CONFLICT DO NOTHING
            """,
            (redirect,),
        )


def _reconcile(
    connection: Connection[Any],
    chunk: tuple[UUID, ...],
    locked: Callable[[Callable[[], int]], int | None],
) -> tuple[int, int]:
    """Split overlarge neighborhoods and leave deferred moves in the same-event queue."""
    try:
        resolved = locked(partial(_reconcile_and_commit, connection, chunk))
        return (0, len(chunk)) if resolved is None else (resolved, 0)
    except FixtureNeighborhoodLimitError:
        connection.rollback()
    if len(chunk) == 1:
        return 0, 1
    midpoint = len(chunk) // 2
    left_resolved, left_deferred = _reconcile(connection, chunk[:midpoint], locked)
    right_resolved, right_deferred = _reconcile(connection, chunk[midpoint:], locked)
    return left_resolved + right_resolved, left_deferred + right_deferred


def _reconcile_and_commit(connection: Connection[Any], chunk: tuple[UUID, ...]) -> int:
    resolved = reconcile_product_fixtures(connection, fixture_ids=chunk)
    connection.commit()
    return resolved
