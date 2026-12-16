from __future__ import annotations

from datetime import UTC, datetime


def is_aware_datetime(value: datetime) -> bool:
    """Return True when ``value`` is a timezone-aware ``datetime``."""
    return type(value) is datetime and value.tzinfo is not None and value.utcoffset() is not None


def format_utc_z(value: datetime) -> str:
    """Convert an aware ``datetime`` to UTC ISO-8601 format with a trailing ``Z``."""
    if not is_aware_datetime(value):
        raise ValueError("timestamp must include a timezone")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def format_optional_iso(value: datetime | None) -> str | None:
    """Format an optional ``datetime`` as ISO-8601 without shifting its timezone."""
    if value is None:
        return None
    if type(value) is not datetime:
        raise TypeError("expected datetime or None")
    return value.isoformat()
