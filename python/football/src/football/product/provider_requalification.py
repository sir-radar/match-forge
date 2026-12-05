"""Re-decide a provider's history after a TRUST decision, in bounded batches.

A TRUST decision queues its provider (``provider_history_requalification``). Until the
queue item completes, ``product_eligible_history_at()`` fences rows decided before the
new level; each batch appends decisions made under that level
(``record_product_history_decisions()``), so confirmed rows pass the fence again.
See docs/architecture/provider-integrity-center.md, Read fence.
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection

BATCHES = 4
BATCH_SIZE = 500


def requalify_provider_history(
    connection: Connection[Any], *, batches: int = BATCHES, batch_size: int = BATCH_SIZE
) -> dict[str, int]:
    """Process up to ``batches`` batches of open work; each batch commits on its own."""
    fixtures = completed = 0
    for _ in range(batches):
        with connection.transaction():
            work = connection.execute(
                """SELECT work_id, provider_code, cursor_fixture_id
                   FROM football.provider_history_requalification
                   WHERE completed_at IS NULL
                   ORDER BY requested_at, work_id
                   LIMIT 1 FOR UPDATE SKIP LOCKED"""
            ).fetchone()
            if work is None:
                break
            work_id, provider, cursor = work
            keys = [
                row[0]
                for row in connection.execute(
                    """SELECT DISTINCT fixture_id FROM football.product_team_match_history
                       WHERE source_provider_code = %s
                         AND (%s::uuid IS NULL OR fixture_id > %s::uuid)
                       ORDER BY fixture_id LIMIT %s""",
                    (provider, cursor, cursor, batch_size),
                ).fetchall()
            ]
            if keys:
                connection.execute(
                    "SELECT football.record_product_history_decisions(%s::uuid[])", (keys,)
                )
            done = len(keys) < batch_size
            connection.execute(
                """UPDATE football.provider_history_requalification
                   SET cursor_fixture_id = COALESCE(%s, cursor_fixture_id),
                       processed = processed + %s,
                       completed_at = CASE WHEN %s THEN clock_timestamp() END
                   WHERE work_id = %s""",
                (keys[-1] if keys else None, len(keys), done, work_id),
            )
            fixtures += len(keys)
            completed += int(done)
    return {"fixtures": fixtures, "completed": completed}
