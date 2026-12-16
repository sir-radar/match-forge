"""Normalize BTFScores schedules, live updates, results, and match events."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from football.providers.btfscores import (
    BTFScoresMatchDetail,
    BTFScoresResponse,
    BTFScoresRow,
)
from football.providers.pitchapi import PitchApiFixture

_SCORE_RE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_LIVE_MIN_RE = re.compile(r"^(\d{1,3})\s*(?:\+\s*(\d*))?\s*[´'’]?$")

_STATUS_MAP: dict[str, tuple[str, str, int | None, int | None]] = {
    "FIN": ("FINISHED", "REGULATION_90", None, None),
    "FT": ("FINISHED", "REGULATION_90", None, None),
    "AET": ("FINISHED", "UNKNOWN", None, None),
    "FAP": ("FINISHED", "UNKNOWN", None, None),
    "PEN": ("FINISHED", "UNKNOWN", None, None),
    "AWD": ("AWARDED", "UNKNOWN", None, None),
    "WO": ("AWARDED", "UNKNOWN", None, None),
    "1HF": ("LIVE", "UNKNOWN", None, None),
    "2HF": ("LIVE", "UNKNOWN", None, None),
    "LIVE": ("LIVE", "UNKNOWN", None, None),
    "ET": ("LIVE", "UNKNOWN", 90, None),
    "HT": ("HALF_TIME", "UNKNOWN", 45, None),
    "INT": ("INTERRUPTED", "UNKNOWN", None, None),
    "SUSP": ("SUSPENDED", "UNKNOWN", None, None),
    "SCH": ("SCHEDULED", "UNKNOWN", None, None),
    "TBD": ("SCHEDULED", "UNKNOWN", None, None),
    "NS": ("SCHEDULED", "UNKNOWN", None, None),
    "POST": ("POSTPONED", "UNKNOWN", None, None),
    "PST": ("POSTPONED", "UNKNOWN", None, None),
    "POSTP": ("POSTPONED", "UNKNOWN", None, None),
    "CANC": ("CANCELLED", "UNKNOWN", None, None),
    "ABD": ("ABANDONED", "UNKNOWN", None, None),
}


def map_btfscores_status(
    status_text: str,
) -> tuple[str, str, int | None, int | None] | None:
    """Map BTFScores raw status to (canonical_status, score_basis, minute, added_time)."""
    cleaned = status_text.strip().upper()
    if mapped := _STATUS_MAP.get(cleaned):
        return mapped
    if minute_match := _LIVE_MIN_RE.fullmatch(cleaned):
        minute = int(minute_match[1])
        added = int(minute_match[2]) if minute_match[2] else None
        return "LIVE", "UNKNOWN", minute, added
    if not cleaned or _TIME_RE.fullmatch(cleaned):
        return "SCHEDULED", "UNKNOWN", None, None
    return None


def _parse_score(value: str) -> tuple[int | None, int | None]:
    match = _SCORE_RE.match(value)
    if not match:
        return None, None
    return int(match[1]), int(match[2])


def _parse_kickoff_utc(kickoff_text: str) -> datetime | None:
    cleaned = kickoff_text.strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def rows_to_fixtures(
    rows: Sequence[BTFScoresRow],
    response: BTFScoresResponse,
) -> tuple[PitchApiFixture, ...]:
    fixtures: list[PitchApiFixture] = []
    for row in rows:
        mapped = map_btfscores_status(row.status_text)
        kickoff = _parse_kickoff_utc(row.kickoff_text)
        if mapped is None or kickoff is None:
            continue
        status, score_basis, minute, added_time = mapped
        home_score, away_score = _parse_score(row.score_text)
        fixtures.append(
            PitchApiFixture(
                provider_match_id=row.provider_match_id,
                provider_competition_id=row.league_id,
                provider_home_team_id=f"btfscores_team:{row.home_team.casefold()}",
                provider_away_team_id=f"btfscores_team:{row.away_team.casefold()}",
                home_team_name=row.home_team,
                away_team_name=row.away_team,
                kickoff_at=kickoff,
                status=status,
                provider_status=row.status_text.strip() or status,
                home_score=home_score,
                away_score=away_score,
                minute=minute,
                added_time=added_time,
                period="HT" if status == "HALF_TIME" else None,
                source_updated_at=response.fetched_at,
                observed_at=response.fetched_at,
                provider_competition_name=f"{row.country}: {row.league_name}",
                result_score_basis=score_basis,
            )
        )
    return tuple(fixtures)


def normalize_events(
    detail: BTFScoresMatchDetail,
    response: BTFScoresResponse,
) -> dict[str, Any]:
    events = [
        {
            "event_type": "GOAL",
            "minute": ev.minute,
            "added_time": ev.added_time,
            "player_name": ev.player_name,
            "half": ev.half,
        }
        for ev in detail.events
    ]
    payload: dict[str, Any] = {
        "provider": "btfscores",
        "provider_match_id": detail.provider_match_id,
        "has_detail": detail.has_detail,
        "first_half_score": detail.first_half_score,
        "second_half_score": detail.second_half_score,
        "events": events,
        "source_url": response.url,
        "source_sha256": response.sha256,
        "observed_at": response.fetched_at.isoformat(),
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    payload["payload_sha256"] = digest
    return payload
