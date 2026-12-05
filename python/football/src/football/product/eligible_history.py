"""Model-input history for evaluation and qualification scripts.

Scripts read history through ``product_eligible_history_at()`` at one knowledge time per
run, so identity trust, quarantines and provider model-input levels apply as they do to
forecasts (docs/architecture/provider-integrity-center.md, Read fence).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import Connection
from psycopg.rows import tuple_row

_RUN_KNOWLEDGE_TIME: list[datetime] = []


def run_knowledge_time(connection: Connection[Any]) -> datetime:
    """The database time of this process's first history read; later reads reuse it."""
    if not _RUN_KNOWLEDGE_TIME:
        with connection.cursor(row_factory=tuple_row) as cursor:
            row = cursor.execute("SELECT clock_timestamp()").fetchone()
        assert row is not None
        _RUN_KNOWLEDGE_TIME.append(row[0])
    return _RUN_KNOWLEDGE_TIME[0]
