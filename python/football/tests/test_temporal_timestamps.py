from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from football.temporal.timestamps import format_optional_iso, format_utc_z, is_aware_datetime


def test_is_aware_datetime_distinguishes_aware_naive_and_date() -> None:
    lagos = timezone(timedelta(hours=1))
    assert is_aware_datetime(datetime(2026, 12, 16, 8, 30, tzinfo=UTC)) is True
    assert is_aware_datetime(datetime(2026, 12, 16, 8, 30, tzinfo=lagos)) is True
    assert is_aware_datetime(datetime(2026, 12, 16, 8, 30)) is False
    assert is_aware_datetime(date(2026, 12, 16)) is False  # type: ignore[arg-type]


def test_format_utc_z_converts_offsets_and_rejects_naive_or_date() -> None:
    lagos = timezone(timedelta(hours=1))
    assert format_utc_z(datetime(2026, 12, 16, 9, 30, tzinfo=lagos)) == "2026-12-16T08:30:00Z"
    assert format_utc_z(datetime(2026, 12, 16, 8, 30, tzinfo=UTC)) == "2026-12-16T08:30:00Z"
    with pytest.raises(ValueError, match="timezone"):
        format_utc_z(datetime(2026, 12, 16, 8, 30))
    with pytest.raises(ValueError, match="timezone"):
        format_utc_z(date(2026, 12, 16))  # type: ignore[arg-type]


def test_format_optional_iso_preserves_offset_and_rejects_date_only() -> None:
    lagos = timezone(timedelta(hours=1))
    assert format_optional_iso(None) is None
    assert (
        format_optional_iso(datetime(2026, 12, 16, 9, 30, tzinfo=lagos))
        == "2026-12-16T09:30:00+01:00"
    )
    with pytest.raises(TypeError, match="datetime"):
        format_optional_iso(date(2026, 12, 16))  # type: ignore[arg-type]
