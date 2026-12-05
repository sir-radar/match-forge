"""Attribute product_fixtures writes to the provider snapshot that supplied the values.

product_fixtures has no provider column. A writer names the provider and snapshot for
the statements inside ``fixture_attribution``; the database guard checks that the
snapshot belongs to that provider and that the provider may write canonical data for
the fixture, and the effect journal records the attribution
(docs/architecture/provider-integrity-center.md, section 2, Attribution).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.pq import TransactionStatus

_SET = """
    SELECT set_config('matchforge.source_provider', %s, true),
           set_config('matchforge.source_snapshot_id', %s, true)
"""


@contextmanager
def fixture_attribution(
    connection: Connection[Any], provider_code: str, snapshot_id: UUID
) -> Iterator[None]:
    """Attribute the product_fixtures writes made inside the block.

    The settings are transaction-local and cleared when the block ends, so later
    statements in the same transaction are not attributed by accident. A failed
    statement leaves the transaction aborted; its rollback discards the settings.
    """
    connection.execute(_SET, (provider_code, str(snapshot_id)))
    try:
        yield
    finally:
        if connection.info.transaction_status != TransactionStatus.INERROR:
            connection.execute(_SET, ("", ""))
