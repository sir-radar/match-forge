"""Normalize SoccerVital livescores, final results, and timed match events."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time

from football.providers.pitchapi import PitchApiFixture
from football.providers.soccervital import (
    SoccervitalLivescoreRow,
    SoccervitalResponse,
    parse_livescores_html,
    parse_match_events_html,
)

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_LIVE_MIN_RE = re.compile(r"^(\d+)(?:\+(\d+))?[´']?$")


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")
    return cleaned or "unknown"


def _map_status(status_text: str) -> tuple[str, str, int | None, int | None]:
    cleaned = status_text.strip().upper()
    if cleaned == "FT":
        return "FINISHED", "REGULATION_90", None, None
    if cleaned == "HT":
        return "HALF_TIME", "UNKNOWN", 45, None
    if cleaned in {"INT", "SUSP"}:
        return "INTERRUPTED", "UNKNOWN", None, None
    if cleaned in {"POSTP", "POSTPONED", "PP"}:
        return "POSTPONED", "UNKNOWN", None, None
    if cleaned in {"CANC", "CANCELLED"}:
        return "CANCELLED", "UNKNOWN", None, None
    if cleaned in {"ABAND", "ABANDONED"}:
        return "ABANDONED", "UNKNOWN", None, None
    if minute_match := _LIVE_MIN_RE.fullmatch(status_text.strip()):
        minute = int(minute_match[1])
        added = int(minute_match[2]) if minute_match[2] else None
        return "LIVE", "UNKNOWN", minute, added
    return "SCHEDULED", "UNKNOWN", None, None


def _kickoff_at(row: SoccervitalLivescoreRow, match_date: date, fetched_at: datetime) -> datetime:
    time_match = _TIME_RE.fullmatch(row.status_text.strip())
    if time_match is not None:
        return datetime.combine(
            match_date,
            time(int(time_match[1]), int(time_match[2])),
            tzinfo=UTC,
        )
    if match_date != fetched_at.date():
        return datetime.combine(match_date, time(0, 0), tzinfo=UTC)
    return fetched_at


def normalize_livescores(
    response: SoccervitalResponse, *, match_date: date | None = None
) -> tuple[PitchApiFixture, ...]:
    """Normalize SoccerVital /livescores/ HTML into canonical FixtureObservation rows."""
    html = response.raw.decode("utf-8", errors="replace")
    parsed = parse_livescores_html(html, base_url=response.resource_url)
    target_date = match_date or response.fetched_at.astimezone(UTC).date()
    observations: list[PitchApiFixture] = []
    for row in parsed:
        status, basis, minute, added = _map_status(row.status_text)
        home_score = row.home_score
        away_score = row.away_score
        if status == "FINISHED" and (home_score is None or away_score is None):
            basis = "UNKNOWN"
        observations.append(
            PitchApiFixture(
                provider_match_id=row.provider_match_id,
                provider_competition_id=f"sv_comp:{_slug(row.competition)}",
                provider_home_team_id=row.home_team_id or f"sv_team:{_slug(row.home_team)}",
                provider_away_team_id=f"sv_team:{_slug(row.away_team)}",
                home_team_name=row.home_team,
                away_team_name=row.away_team,
                kickoff_at=_kickoff_at(row, target_date, response.fetched_at),
                status=status,
                provider_status=row.status_text.strip(),
                home_score=home_score,
                away_score=away_score,
                minute=minute,
                added_time=added,
                period=None,
                source_updated_at=response.fetched_at,
                observed_at=response.fetched_at,
                provider_competition_name=row.competition,
                result_score_basis=basis,
            )
        )
    return tuple(observations)


def normalize_events(response: SoccervitalResponse) -> tuple[dict[str, object], ...]:
    """Normalize SoccerVital loadscorenew.php timed events without collapsing same-minute events."""
    html = response.raw.decode("utf-8", errors="replace")
    parsed = parse_match_events_html(html)
    return tuple(
        {
            "minute": event.minute,
            "added_minutes": event.added_minutes,
            "event_type": event.event_type,
            "side": event.side,
            "player": event.player,
            "secondary_player": event.secondary_player,
            "ordinal": event.ordinal,
            "observed_at": response.fetched_at,
            "source_sha256": response.sha256,
        }
        for event in parsed
    )
