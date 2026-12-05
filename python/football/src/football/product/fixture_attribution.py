"""Attribute product_fixtures writes to the provider snapshot that supplied the values.

product_fixtures has no provider column. A writer names the snapshot for the statements
inside ``fixture_attribution``; the provider is the snapshot's own, so a store applying
another provider's evidence (a bound alternate provider) is attributed correctly. The
database guard checks that the snapshot belongs to that provider and that the provider
may write canonical data for the fixture, and the effect journal records the attribution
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
def fixture_attribution(connection: Connection[Any], snapshot_id: UUID) -> Iterator[None]:
    """Attribute the product_fixtures writes made inside the block to ``snapshot_id``.

    A snapshot not stored yet leaves the writes unattributed. The settings are
    transaction-local and cleared when the block ends, so later statements in the same
    transaction are not attributed by accident. A failed statement leaves the
    transaction aborted; its rollback discards the settings.
    """
    row = connection.execute(
        """SELECT p.code FROM football.source_snapshots s
           JOIN football.providers p ON p.id = s.provider_id WHERE s.id = %s""",
        (snapshot_id,),
    ).fetchone()
    if row is None:
        yield
        return
    connection.execute(_SET, (str(row[0]), str(snapshot_id)))
    try:
        yield
    finally:
        if connection.info.transaction_status != TransactionStatus.INERROR:
            connection.execute(_SET, ("", ""))
