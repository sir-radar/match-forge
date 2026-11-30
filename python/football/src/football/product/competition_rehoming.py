"""Move redirected competition copies' fixtures to their root (V3 R08_ID, COMP-01).

``football.competition_identity_redirects`` records that a competition copy (a
superseded FotMob group-id edition, a season-named history copy) is the same
competition as its verified root. This job moves the copy's product fixtures and
history rows to the root in bounded batches through
``football.rehome_competition_batch``; the existing triggers record history
decisions and enqueue refreshes as for any other change. Each moved fixture is
reassessed at once by the scoped same-event resolver, so a match that both
competitions held becomes one served fixture (a ``DUPLICATE_RESOLVED`` member,
never a delete). Neighborhoods outside the scoped limit remain queued for the
scheduled resolver. A copy left with no product rows is retired and leaves the public
competition list; it stays for lineage and provider mappings. Every move is
journaled in ``football.competition_fixture_moves`` and reversible.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.fixture_reconciliation import (
    FixtureNeighborhoodLimitError,
    reconcile_product_fixtures,
)

BATCH_SIZE = 200
RECONCILE_CHUNK = 32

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


def _reconcile_moved_chunk(
    connection: Connection[Any],
    fixtures: tuple[UUID, ...],
    totals: dict[str, int],
    deadline: datetime,
    clock: Callable[[], datetime],
) -> None:
    pending = [fixtures]
    while pending:
        chunk = pending.pop()
        if clock() >= deadline:
            # The move wrote the work queue in the same committed transaction.
            totals["reconciliation_deferred"] += len(chunk)
            continue
        try:
            resolved = reconcile_product_fixtures(connection, fixture_ids=chunk)
        except FixtureNeighborhoodLimitError:
            connection.rollback()
            if len(chunk) == 1:
                totals["reconciliation_deferred"] += 1
            else:
                middle = len(chunk) // 2
                pending.extend((chunk[middle:], chunk[:middle]))
            continue
        connection.commit()
        totals["resolved"] += resolved


def run(
    connection: Connection[Any],
    budget: timedelta,
    *,
    batch_size: int = BATCH_SIZE,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, int]:
    """Move batches until every redirected copy is retired or the budget is spent.

    Each batch commits on its own, so a stopped run keeps everything it moved and
    the next run continues from what is left.
    """
    deadline = clock() + budget
    totals = {
        "fixtures": 0,
        "history": 0,
        "resolved": 0,
        "reconciliation_deferred": 0,
        "retired": 0,
        "remaining_copies": 0,
    }
    pending = connection.execute(_PENDING).fetchall()
    connection.commit()
    for position, (redirect, _copy) in enumerate(pending):
        while True:
            if clock() >= deadline:
                totals["remaining_copies"] = len(pending) - position
                return totals
            row = connection.execute(
                "SELECT football.rehome_competition_batch(%s,%s)", (redirect, batch_size)
            ).fetchone()
            assert row is not None
            moved: dict[str, Any] = row[0]
            fixtures = tuple(UUID(value) for value in moved["fixtures"])
            connection.commit()
            # Scoped reconciliation takes at most RECONCILE_CHUNK fixtures at a time.
            for start in range(0, len(fixtures), RECONCILE_CHUNK):
                chunk = fixtures[start : start + RECONCILE_CHUNK]
                _reconcile_moved_chunk(connection, chunk, totals, deadline, clock)
            totals["fixtures"] += len(fixtures)
            totals["history"] += int(moved["history"])
            totals["retired"] += int(bool(moved["retired"]))
            if moved["retired"] or (not fixtures and not moved["history"]):
                # Retired, or only rows the same-event queue still holds are left.
                break
    return totals
