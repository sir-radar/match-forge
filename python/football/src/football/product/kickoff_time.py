"""Convert a source-local kickoff to UTC without inventing a time.

A source row may carry a date and a local wall-clock time. The time is exact
only when the row states its UTC offset or the scope has a verified IANA
timezone. Otherwise the kickoff stays DATE_ONLY and the reason says what is
missing. Wall times that a daylight-saving change makes ambiguous or skips are
also kept DATE_ONLY rather than guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KickoffPrecision = Literal["EXACT", "DATE_ONLY"]

TIMEZONE_REQUIRED = "TIMEZONE_REQUIRED"
LOCAL_TIME_AMBIGUOUS = "LOCAL_TIME_AMBIGUOUS"
LOCAL_TIME_NONEXISTENT = "LOCAL_TIME_NONEXISTENT"
LOCAL_TIME_INVALID = "LOCAL_TIME_INVALID"
OFFSET_CONFLICT = "OFFSET_CONFLICT"
OUTSIDE_REQUESTED_DAY = "fixture kickoff outside requested UTC date"

_TIME = re.compile(
    r"(?P<hour>\d{1,2})[:.h](?P<minute>\d{2})"
    r"\s*(?P<offset>Z|UTC|GMT|[+-]\d{2}(?::?\d{2})?)?",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Kickoff:
    kickoff_at: datetime
    precision: KickoffPrecision
    local_date: date
    local_time: str | None
    timezone: str | None
    issue: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "kickoff_at": self.kickoff_at.isoformat(),
            "precision": self.precision,
            "local_date": self.local_date.isoformat(),
            "local_time": self.local_time,
            "timezone": self.timezone,
            "issue": self.issue,
        }


def exact_provider_kickoff(value: object) -> datetime:
    """Parse an explicitly zoned provider timestamp without using the host timezone."""
    if not isinstance(value, str):
        raise ValueError("fixture kickoff timestamp is missing or invalid")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise ValueError("fixture kickoff timestamp is invalid") from error
    raise ValueError("fixture kickoff timestamp requires an explicit timezone")


def date_only(day: date) -> datetime:
    """The stored placeholder for an unknown time: end of the local day in UTC.

    Eligibility checks precision explicitly; this value is never a kickoff.
    """
    return datetime.combine(day, time.max, tzinfo=UTC)


def valid_timezone(name: str) -> bool:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}", name):
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def _offset(text: str) -> timezone:
    if text.upper() in {"Z", "UTC", "GMT"}:
        return UTC
    sign = -1 if text[0] == "-" else 1
    digits = text[1:].replace(":", "")
    hours, minutes = int(digits[:2]), int(digits[2:] or 0)
    if hours > 14 or minutes > 59:
        raise ValueError("UTC offset out of range")
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def resolve(day: date, raw_time: str | None, zone: str | None) -> Kickoff:
    """Resolve one row's kickoff. Never raises for a missing or unusable time."""
    text = (raw_time or "").strip()
    if not text:
        return Kickoff(date_only(day), "DATE_ONLY", day, None, zone)
    match = _TIME.fullmatch(text)
    if match is None:
        return Kickoff(date_only(day), "DATE_ONLY", day, text, zone, LOCAL_TIME_INVALID)
    hour, minute = int(match["hour"]), int(match["minute"])
    if hour > 23 or minute > 59:
        return Kickoff(date_only(day), "DATE_ONLY", day, text, zone, LOCAL_TIME_INVALID)
    wall = datetime.combine(day, time(hour, minute))
    if match["offset"]:
        try:
            explicit = _offset(match["offset"])
        except ValueError:
            return Kickoff(date_only(day), "DATE_ONLY", day, text, zone, LOCAL_TIME_INVALID)
        moment = wall.replace(tzinfo=explicit)
        # A stated offset wins, but it must agree with a verified zone on that date.
        if zone is not None and moment.astimezone(ZoneInfo(zone)).utcoffset() != (
            moment.utcoffset()
        ):
            return Kickoff(date_only(day), "DATE_ONLY", day, text, zone, OFFSET_CONFLICT)
        return Kickoff(moment.astimezone(UTC), "EXACT", day, text, zone)
    if zone is None:
        return Kickoff(date_only(day), "DATE_ONLY", day, text, None, TIMEZONE_REQUIRED)
    info = ZoneInfo(zone)
    first, second = wall.replace(tzinfo=info, fold=0), wall.replace(tzinfo=info, fold=1)
    if first.utcoffset() != second.utcoffset():
        # fold=0 is before a backward change, fold=1 after. A gap makes the
        # round trip disagree; an overlap is two real instants.
        roundtrip = first.astimezone(UTC).astimezone(info).replace(tzinfo=None)
        issue = LOCAL_TIME_NONEXISTENT if roundtrip != wall else LOCAL_TIME_AMBIGUOUS
        return Kickoff(date_only(day), "DATE_ONLY", day, text, zone, issue)
    return Kickoff(first.astimezone(UTC), "EXACT", day, text, zone)
