"""Attribute product_fixtures writes to the provider snapshot that supplied the values.

product_fixtures has no provider column. A writer names the snapshot for the statements
inside ``fixture_attribution``; the provider is the snapshot's own, so a store applying
another provider's evidence (a bound alternate provider) is attributed correctly. The
database guard checks that the snapshot belongs to that provider and that the provider
may write canonical data for the fixture, and the effect journal records the attribution
(docs/architecture/provider-integrity-center.md, section 2, Attribution).

A governed kickoff correction weighs several providers, or restores or withdraws a value
no provider supplied. It names its ``football.fixture_kickoff_corrections`` row instead
(``correction_attribution``), and the guard checks that the change is the one recorded.
Reversing a decision restores what a journaled change replaced and names that change
(``undo_attribution``). The database refuses a write that names no source.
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
_SET_CORRECTION = "SELECT set_config('matchforge.source_correction_id', %s, true)"
_SET_UNDO = "SELECT set_config('matchforge.undoes_effect_id', %s, true)"


@contextmanager
def fixture_attribution(connection: Connection[Any], snapshot_id: UUID) -> Iterator[None]:
    """Attribute the product_fixtures writes made inside the block to ``snapshot_id``.

    A snapshot not stored yet names no source, so the writes are refused. The settings are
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


@contextmanager
def correction_attribution(connection: Connection[Any], correction_id: UUID) -> Iterator[None]:
    """Attribute the product_fixtures writes made inside the block to a recorded correction."""
    connection.execute(_SET_CORRECTION, (str(correction_id),))
    try:
        yield
    finally:
        if connection.info.transaction_status != TransactionStatus.INERROR:
            connection.execute(_SET_CORRECTION, ("",))


@contextmanager
def undo_attribution(connection: Connection[Any], effect_id: int) -> Iterator[None]:
    """Attribute the product_fixtures writes made inside the block to undoing ``effect_id``."""
    connection.execute(_SET_UNDO, (str(effect_id),))
    try:
        yield
    finally:
        if connection.info.transaction_status != TransactionStatus.INERROR:
            connection.execute(_SET_UNDO, ("",))
