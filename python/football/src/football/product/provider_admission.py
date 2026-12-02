"""Governed provider admission: refuse production imports from suspended providers.

The database enforces the same rule with triggers; this check refuses early, before
any source is fetched, and gives composite syncs a clean skip instead of an error.
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection


class ProviderSuspendedError(ValueError):
    """The provider's current PROVIDER-scope admission decision is SUSPENDED."""

    def __init__(self, provider_code: str, reason: str) -> None:
        super().__init__(
            f"provider {provider_code} is suspended from production admission: {reason}"
        )
        self.provider_code = provider_code
        self.reason = reason


def require_provider_admitted(connection: Connection[Any], provider_code: str) -> None:
    """Raise ProviderSuspendedError when the provider is suspended."""
    row = connection.execute(
        """
        SELECT reason FROM football.provider_admission_current
        WHERE provider_code = %s AND scope_kind = 'PROVIDER' AND state = 'SUSPENDED'
        """,
        (provider_code,),
    ).fetchone()
    if row is not None:
        raise ProviderSuspendedError(provider_code, str(row[0]))


def suspended_skip(error: ProviderSuspendedError) -> dict[str, object]:
    """Result a composite sync records for a step whose provider is suspended."""
    return {"status": "PROVIDER_SUSPENDED", "provider": error.provider_code, "reason": error.reason}
