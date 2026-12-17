"""StatsUltra club-strength rankings parser and TeamRatingObservationV3 emitter."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from football.contracts.observations import (
    ObservationProvenance,
    ObservationTime,
)
from football.contracts.observations_v2 import EntityReferenceV2
from football.contracts.observations_v3 import ObservationVersionsV3, TeamRatingObservationV3

STATSULTRA_CLUB_STRENGTH_URL = "https://statsultra.com/club-strength/"
_SCRIPT_RE = re.compile(r"<script[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_EXPECTED_CLUBS_RE = re.compile(r"(\d+)\s+football\s+clubs\s+in\s+(\d+)\s+leagues", re.IGNORECASE)
_USER_AGENT = (
    "Mozilla/5.0 (compatible; MatchForgeResearch/1.0; +https://statsultra.com/club-strength/)"
)


class StatsUltraParseError(ValueError):
    """Raised when StatsUltra HTML/JSON no longer matches its expected structure."""


class StatsUltraIncompleteError(StatsUltraParseError):
    """Raised when a StatsUltra snapshot is truncated, partial, or contains duplicates."""


@dataclass(frozen=True, slots=True)
class StatsUltraLeague:
    name: str
    display_name: str
    country_name: str
    country_code: str
    url: str | None
    club_count: int


@dataclass(frozen=True, slots=True)
class StatsUltraClubRating:
    club_key: str
    club_name: str
    abbreviation: str
    league_name: str
    country_name: str
    country_code: str
    overall_rating: float
    attack_rating: float
    defence_rating: float
    global_rank: int
    attack_rank: int
    defence_rank: int
    league_rank: int
    league_size: int
    rank_7d_delta: int
    rating_7d_delta: float
    rating_90d_delta: float | None
    trend_series: tuple[int, ...]
    club_url: str | None


@dataclass(frozen=True, slots=True)
class StatsUltraSnapshot:
    observed_date: date
    source_updated_at: datetime | None
    expected_club_count: int | None
    expected_league_count: int | None
    raw_payload_sha256: str
    leagues: tuple[StatsUltraLeague, ...]
    clubs: tuple[StatsUltraClubRating, ...]


def fetch_statsultra_html(
    url: str = STATSULTRA_CLUB_STRENGTH_URL,
    *,
    timeout_seconds: float = 20.0,
    max_attempts: int = 3,
    backoff_seconds: float = 1.0,
) -> str:
    """Fetch the StatsUltra club-strength page with bounded timeout and transient retries."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        req = Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "text/html"})
        try:
            with urlopen(req, timeout=timeout_seconds) as resp:
                status = getattr(resp, "status", 200)
                if not 200 <= status < 300:
                    raise OSError(f"StatsUltra returned HTTP {status}")
                return bytes(resp.read()).decode("utf-8", "replace")
        except HTTPError as exc:
            last_error = exc
            if exc.code < 500 and exc.code != 429:
                raise
        except (OSError, TimeoutError) as exc:
            last_error = exc
        if attempt < max_attempts and backoff_seconds > 0:
            time.sleep(backoff_seconds * (2 ** (attempt - 1)))
    assert last_error is not None
    raise last_error


def parse_statsultra_club_strength(
    html: str, *, fallback_date: date | None = None
) -> StatsUltraSnapshot:
    """Parse and validate the complete StatsUltra club-strength dataset from HTML."""
    data_payload, dataset_ld = _extract_embedded_json(html)

    source_updated_at = _parse_iso_utc(dataset_ld.get("dateModified") if dataset_ld else None)
    observed_date = (
        source_updated_at.astimezone(UTC).date()
        if source_updated_at is not None
        else (fallback_date or datetime.now(UTC).date())
    )
    expected_clubs, expected_leagues = _parse_expected_counts(
        dataset_ld.get("description") if dataset_ld else None
    )

    leagues = _parse_leagues(data_payload.get("leagues"))
    pages = data_payload.get("pages")
    pages_map = pages if isinstance(pages, dict) else {}
    clubs = _parse_clubs(data_payload.get("clubs"), leagues, pages_map)

    if not clubs:
        raise StatsUltraIncompleteError("StatsUltra snapshot contains 0 clubs")
    if expected_clubs is not None and len(clubs) < expected_clubs:
        raise StatsUltraIncompleteError(
            f"StatsUltra snapshot truncated: got {len(clubs)} clubs, expected {expected_clubs}"
        )
    if expected_leagues is not None and len(leagues) < expected_leagues:
        raise StatsUltraIncompleteError(
            f"StatsUltra snapshot truncated: got {len(leagues)} leagues, "
            f"expected {expected_leagues}"
        )

    canonical_bytes = json.dumps(
        {"clubs": data_payload.get("clubs"), "leagues": data_payload.get("leagues")},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    payload_sha = hashlib.sha256(canonical_bytes).hexdigest()

    return StatsUltraSnapshot(
        observed_date=observed_date,
        source_updated_at=source_updated_at,
        expected_club_count=expected_clubs,
        expected_league_count=expected_leagues,
        raw_payload_sha256=payload_sha,
        leagues=leagues,
        clubs=clubs,
    )


def to_team_rating_observations(
    snapshot: StatsUltraSnapshot,
    *,
    provenance: ObservationProvenance,
    acquired_at: datetime,
) -> tuple[TeamRatingObservationV3, ...]:
    """Convert a validated StatsUltraSnapshot into canonical TeamRatingObservationV3 records."""
    observed_at = snapshot.source_updated_at or acquired_at
    known_at = max(observed_at, acquired_at)
    obs_time = ObservationTime(
        observed_at=observed_at,
        acquired_at=acquired_at,
        known_at=known_at,
        event_time=None,
    )
    return tuple(
        TeamRatingObservationV3(
            provenance=replace(
                provenance,
                provider_native_id=club.club_key,
                source_record_key=f"statsultra:{snapshot.observed_date}:{club.club_key}",
            ),
            time=obs_time,
            versions=ObservationVersionsV3(
                adapter_version="statsultra-1.0", normalizer_version="statsultra-1.0"
            ),
            team=EntityReferenceV2(provider_native_id=club.club_key),
            rating_date=snapshot.observed_date,
            rating=club.overall_rating,
            rating_system="StatsUltra",
        )
        for club in snapshot.clubs
    )


def _extract_embedded_json(
    html: str,
) -> tuple[dict[str, object], dict[str, object] | None]:
    data_payload: dict[str, object] | None = None
    dataset_ld: dict[str, object] | None = None
    for match in _SCRIPT_RE.finditer(html):
        body = match.group(1).strip()
        if not body.startswith("{"):
            continue
        try:
            parsed = json.loads(body)
        except ValueError:
            continue
        if not isinstance(parsed, dict):
            continue
        if "clubs" in parsed and "leagues" in parsed:
            data_payload = parsed
        elif parsed.get("@type") == "Dataset":
            dataset_ld = parsed
    if data_payload is None:
        raise StatsUltraParseError("StatsUltra embedded clubs/leagues JSON payload was not found")
    return data_payload, dataset_ld


def _parse_iso_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _parse_expected_counts(description: object) -> tuple[int | None, int | None]:
    if not isinstance(description, str):
        return None, None
    match = _EXPECTED_CLUBS_RE.search(description)
    if match is None:
        return None, None
    return int(match[1]), int(match[2])


def _parse_leagues(raw_leagues: object) -> tuple[StatsUltraLeague, ...]:
    if not isinstance(raw_leagues, list) or not raw_leagues:
        raise StatsUltraParseError("StatsUltra leagues list is missing or empty")
    leagues: list[StatsUltraLeague] = []
    for item in raw_leagues:
        if not isinstance(item, list) or len(item) < 6:
            raise StatsUltraParseError("StatsUltra league entry is malformed")
        leagues.append(
            StatsUltraLeague(
                name=str(item[0]).strip(),
                display_name=str(item[1]).strip(),
                country_name=str(item[2]).strip(),
                country_code=str(item[3]).strip(),
                url=str(item[4]).strip() if item[4] else None,
                club_count=int(item[5]),
            )
        )
    return tuple(leagues)


def _parse_clubs(
    raw_clubs: object,
    leagues: tuple[StatsUltraLeague, ...],
    pages: dict[str, object],
) -> tuple[StatsUltraClubRating, ...]:
    if not isinstance(raw_clubs, list):
        raise StatsUltraParseError("StatsUltra clubs list is missing")
    seen_keys: set[str] = set()
    clubs: list[StatsUltraClubRating] = []
    for row in raw_clubs:
        if not isinstance(row, list) or len(row) < 17:
            raise StatsUltraParseError("StatsUltra club row is malformed")
        club_key = str(row[0]).strip()
        if not club_key:
            raise StatsUltraParseError("StatsUltra club row has empty slug")
        if club_key in seen_keys:
            raise StatsUltraIncompleteError(f"Duplicate StatsUltra club slug: {club_key}")
        seen_keys.add(club_key)

        league_idx = int(row[6])
        if not 0 <= league_idx < len(leagues):
            raise StatsUltraParseError(f"StatsUltra club {club_key} has invalid league index")
        league = leagues[league_idx]

        series_raw = row[16] if isinstance(row[16], list) else []
        series = tuple(int(v) for v in series_raw)
        rating_90d_delta = (
            round((series[-1] - series[0]) / 10.0, 1) if len(series) >= 2 else None
        )
        raw_url = pages.get(club_key)
        club_url = str(raw_url).strip() if isinstance(raw_url, str) and raw_url.strip() else None

        clubs.append(
            StatsUltraClubRating(
                club_key=club_key,
                club_name=str(row[1]).strip(),
                abbreviation=str(row[2]).strip(),
                league_name=league.display_name or league.name,
                country_name=league.country_name,
                country_code=league.country_code,
                overall_rating=float(row[7]),
                attack_rating=float(row[8]),
                defence_rating=float(row[9]),
                global_rank=int(row[10]),
                attack_rank=int(row[11]),
                defence_rank=int(row[12]),
                league_rank=int(row[13]),
                league_size=league.club_count,
                rank_7d_delta=int(row[14]),
                rating_7d_delta=float(row[15]),
                rating_90d_delta=rating_90d_delta,
                trend_series=series,
                club_url=club_url,
            )
        )
    return tuple(clubs)
