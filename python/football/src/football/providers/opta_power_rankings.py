"""Opta Power Rankings provider adapter for public Analyst dataviz & TM14 feeds.

Discovers and retrieves live men's and women's club and league rankings from:
- https://dataviz.theanalyst.com/opta-power-rankings/index.js (14,282 men + 2,567 women clubs)
- https://dataviz.theanalyst.com/opta-power-rankings/pr-reference.json (men fallback)
- https://dataviz.theanalyst.com/opta-power-rankings/women-pr-reference.json (women fallback)
- https://dataviz.theanalyst.com/opta-power-rankings/league-meta.json (454 men leagues)
- https://dataviz.theanalyst.com/opta-power-rankings/women-league-meta.json (159 women leagues)

Also supports authenticated Stats Perform TM14 JSON endpoints when configured.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from football.contracts.observations import ObservationProvenance, ObservationTime
from football.contracts.observations_v2 import EntityReferenceV2
from football.contracts.observations_v3 import ObservationVersionsV3, TeamRatingObservationV3

OPTA_PROVIDER_CODE = "opta_power_rankings"
OPTA_SCHEDULE_TIMEZONE = "Africa/Lagos"
OPTA_SCHEDULE_HOUR = 7
OPTA_SCHEDULE_MINUTE = 30

OPTA_PUBLIC_BASE_URL = "https://dataviz.theanalyst.com/opta-power-rankings"
OPTA_PUBLIC_INDEX_JS_URL = f"{OPTA_PUBLIC_BASE_URL}/index.js"
OPTA_PUBLIC_MEN_REF_URL = f"{OPTA_PUBLIC_BASE_URL}/pr-reference.json"
OPTA_PUBLIC_WOMEN_REF_URL = f"{OPTA_PUBLIC_BASE_URL}/women-pr-reference.json"
OPTA_PUBLIC_MEN_LEAGUES_URL = f"{OPTA_PUBLIC_BASE_URL}/league-meta.json"
OPTA_PUBLIC_WOMEN_LEAGUES_URL = f"{OPTA_PUBLIC_BASE_URL}/women-league-meta.json"

OptaGender = Literal["MEN", "WOMEN"]
OptaDatasetScope = Literal["MEN_CLUBS", "WOMEN_CLUBS", "MEN_LEAGUES", "WOMEN_LEAGUES"]
OptaRatingSource = Literal["source_reported", "derived_from_opta_club_ratings"]
FreshnessStatus = Literal["CURRENT", "STALE", "AWAITING_PUBLICATION", "UNKNOWN"]

_PUBLIC_DATAVIZ_HOSTS = frozenset({"dataviz.theanalyst.com"})
_USER_AGENT = "Mozilla/5.0 (compatible; MatchForge/1.0)"
_LAST_UPDATED_RE = re.compile(r'lastUpdated\s*:\s*["\']?([A-Za-z]+\s+\d{1,2},\s+\d{4})["\']?')
_LAST_UPDATED_VAR_RE = re.compile(r'const\s+hb\s*=\s*["\']([A-Za-z]+\s+\d{1,2},\s+\d{4})["\']')
_CLUB_ARRAY_START_RE = re.compile(r'\[\{"rank":1,"contestantId":')


class OptaCredentialsMissingError(RuntimeError):
    """Raised when a non-public Opta TM14 endpoint is requested without credentials."""


class OptaAccessBlockedError(PermissionError):
    """Raised when an Opta endpoint returns HTTP 401/403."""


class OptaRateLimitError(RuntimeError):
    """Raised when Opta API rate limits persist after bounded retries."""


class OptaParseError(ValueError):
    """Raised when Opta Power Rankings payload does not match expected structure."""


class OptaIncompleteSnapshotError(OptaParseError):
    """Raised when an Opta snapshot is empty, truncated, or contains duplicate keys."""


@dataclass(frozen=True, slots=True)
class OptaPowerRankingsConfig:
    enabled: bool = True
    index_js_url: str = OPTA_PUBLIC_INDEX_JS_URL
    men_clubs_url: str = OPTA_PUBLIC_MEN_REF_URL
    women_clubs_url: str = OPTA_PUBLIC_WOMEN_REF_URL
    men_leagues_url: str = OPTA_PUBLIC_MEN_LEAGUES_URL
    women_leagues_url: str = OPTA_PUBLIC_WOMEN_LEAGUES_URL
    auth_key: str | None = None
    bearer_token: str | None = None
    timeout_seconds: float = 30.0
    max_retries: int = 3
    backoff_seconds: float = 2.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OptaPowerRankingsConfig:
        source = env if env is not None else os.environ
        base = _clean_opt(source.get("OPTA_POWER_RANKINGS_API_URL"))
        return cls(
            enabled=_parse_bool(source.get("OPTA_POWER_RANKINGS_ENABLED"), default=True),
            index_js_url=_clean_opt(source.get("OPTA_POWER_RANKINGS_INDEX_JS_URL"))
            or OPTA_PUBLIC_INDEX_JS_URL,
            men_clubs_url=_clean_opt(source.get("OPTA_POWER_RANKINGS_MEN_CLUBS_URL"))
            or (f"{base.rstrip('/')}/clubs/men" if base else OPTA_PUBLIC_MEN_REF_URL),
            women_clubs_url=_clean_opt(source.get("OPTA_POWER_RANKINGS_WOMEN_CLUBS_URL"))
            or (f"{base.rstrip('/')}/clubs/women" if base else OPTA_PUBLIC_WOMEN_REF_URL),
            men_leagues_url=_clean_opt(source.get("OPTA_POWER_RANKINGS_MEN_LEAGUES_URL"))
            or (f"{base.rstrip('/')}/leagues/men" if base else OPTA_PUBLIC_MEN_LEAGUES_URL),
            women_leagues_url=_clean_opt(source.get("OPTA_POWER_RANKINGS_WOMEN_LEAGUES_URL"))
            or (f"{base.rstrip('/')}/leagues/women" if base else OPTA_PUBLIC_WOMEN_LEAGUES_URL),
            auth_key=_clean_opt(source.get("OPTA_POWER_RANKINGS_AUTH_KEY")),
            bearer_token=_clean_opt(source.get("OPTA_POWER_RANKINGS_BEARER_TOKEN")),
            timeout_seconds=float(source.get("OPTA_POWER_RANKINGS_TIMEOUT_SECONDS") or 30.0),
            max_retries=max(0, int(source.get("OPTA_POWER_RANKINGS_MAX_RETRIES") or 3)),
            backoff_seconds=max(
                0.1, float(source.get("OPTA_POWER_RANKINGS_BACKOFF_SECONDS") or 2.0)
            ),
        )

    def url_for_scope(self, scope: OptaDatasetScope) -> str:
        return {
            "MEN_CLUBS": self.men_clubs_url,
            "WOMEN_CLUBS": self.women_clubs_url,
            "MEN_LEAGUES": self.men_leagues_url,
            "WOMEN_LEAGUES": self.women_leagues_url,
        }[scope]

    def has_credentials(self) -> bool:
        return bool(self.auth_key or self.bearer_token)


@dataclass(frozen=True, slots=True)
class OptaRejectionDiagnostic:
    index: int
    contestant_id: str | None
    opta_id: int | None
    league_id: str | None
    reason_code: str
    reason_detail: str
    raw_summary: dict[str, object]

    def to_json_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "contestant_id": self.contestant_id,
            "opta_id": self.opta_id,
            "league_id": self.league_id,
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
            "raw_summary": self.raw_summary,
        }


@dataclass(frozen=True, slots=True)
class OptaClubRating:
    contestant_id: str
    opta_id: int | None
    club_name: str | None
    short_name: str | None
    full_club_name: str | None
    club_code: str | None
    gender: OptaGender
    country_id: str | None
    country_name: str | None
    confederation_id: str | None
    confederation_name: str | None
    league_id: str | None
    league_name: str | None
    global_rank: int
    confederation_rank: int | None
    league_global_rank: int | None
    league_confederation_rank: int | None
    current_rating: float
    highest_season_rating: float | None
    lowest_season_rating: float | None
    season_average_rating: float | None
    last_week_rating: float | None
    last_week_global_rank: int | None
    last_week_confederation_rank: int | None
    rank_7d_delta: int | None
    rating_7d_delta: float | None
    tournaments: tuple[str, ...]
    source_url: str | None


@dataclass(frozen=True, slots=True)
class OptaClubSnapshot:
    gender: OptaGender
    observed_date: date
    source_published_date: date | None
    source_updated_at: datetime | None
    source_url: str | None
    retrieved_count: int
    parsed_count: int
    accepted_count: int
    rejected_count: int
    expected_club_count: int | None
    raw_payload_sha256: str
    clubs: tuple[OptaClubRating, ...]
    rejections: tuple[OptaRejectionDiagnostic, ...] = ()


@dataclass(frozen=True, slots=True)
class OptaLeagueRating:
    league_id: str
    league_name: str
    gender: OptaGender
    country_id: str | None
    country_name: str | None
    confederation_id: str | None
    confederation_name: str | None
    league_size: int
    global_rank: int | None
    last_week_global_rank: int | None
    confederation_rank: int | None
    last_week_confederation_rank: int | None
    season_average_rating: float
    last_week_season_average_rating: float | None
    top_10_rating: float | None
    top_5_rating: float | None
    rank_7d_delta: int | None
    rating_7d_delta: float | None
    rating_source: OptaRatingSource
    derivation_method: str | None
    completeness_ratio: float | None
    source_url: str | None


@dataclass(frozen=True, slots=True)
class OptaLeagueSnapshot:
    gender: OptaGender
    observed_date: date
    source_published_date: date | None
    source_updated_at: datetime | None
    source_url: str | None
    retrieved_count: int
    parsed_count: int
    accepted_count: int
    rejected_count: int
    expected_league_count: int | None
    rating_source: OptaRatingSource
    raw_payload_sha256: str
    leagues: tuple[OptaLeagueRating, ...]
    rejections: tuple[OptaRejectionDiagnostic, ...] = ()


@dataclass(frozen=True, slots=True)
class PublicOptaBundle:
    source_url: str
    source_published_date: date | None
    source_updated_at: datetime | None
    men_clubs: list[dict[str, object]]
    women_clubs: list[dict[str, object]]


def _is_public_dataviz_url(url: str) -> bool:
    host = (urlparse(url.strip()).hostname or "").casefold()
    return host in _PUBLIC_DATAVIZ_HOSTS


def _build_headers(url: str, config: OptaPowerRankingsConfig, *, accept: str) -> dict[str, str]:
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": accept,
        "Accept-Encoding": "gzip",
    }
    if not _is_public_dataviz_url(url):
        if not config.has_credentials():
            raise OptaCredentialsMissingError(
                "Non-public Opta TM14 feed URL requires OPTA_POWER_RANKINGS_AUTH_KEY "
                "or OPTA_POWER_RANKINGS_BEARER_TOKEN."
            )
        if config.bearer_token:
            headers["Authorization"] = f"Bearer {config.bearer_token}"
        if config.auth_key:
            headers["X-API-Key"] = config.auth_key
    return headers


def _read_http_response(
    url: str, headers: dict[str, str], timeout_seconds: float
) -> tuple[bytes, datetime | None]:
    req = Request(url, headers=headers)
    with urlopen(req, timeout=timeout_seconds) as resp:
        status = getattr(resp, "status", 200)
        if not 200 <= status < 300:
            raise OSError(f"Opta endpoint returned HTTP {status}")
        raw = bytes(resp.read())
        if resp.headers.get("Content-Encoding", "").casefold() == "gzip":
            raw = gzip.decompress(raw)
        return raw, _parse_http_last_modified(resp.headers.get("Last-Modified"))


def _http_get_bytes(
    url: str,
    config: OptaPowerRankingsConfig,
    *,
    accept: str = "application/json",
    sleep_fn: callable = time.sleep,  # type: ignore[valid-type]
) -> tuple[bytes, datetime | None]:
    headers = _build_headers(url, config, accept=accept)
    for attempt in range(config.max_retries + 1):
        try:
            return _read_http_response(url, headers, config.timeout_seconds)
        except HTTPError as err:
            if err.code in (401, 403):
                raise OptaAccessBlockedError(
                    f"Opta endpoint returned HTTP {err.code} for {url}"
                ) from err
            if err.code != 429 and not (500 <= err.code < 600):
                raise
            if attempt >= config.max_retries:
                if err.code == 429:
                    raise OptaRateLimitError(f"Opta rate limit exceeded for {url}") from err
                raise OSError(f"Opta endpoint failed with HTTP {err.code} for {url}") from err
        except (URLError, TimeoutError, OSError):
            if attempt >= config.max_retries:
                raise
        sleep_fn(config.backoff_seconds * (2**attempt))
    raise AssertionError("unreachable")


def fetch_public_opta_clubs_bundle(
    config: OptaPowerRankingsConfig,
    *,
    sleep_fn: callable = time.sleep,  # type: ignore[valid-type]
) -> PublicOptaBundle:
    """Fetch and decode the full men's and women's club arrays from Analyst index.js."""
    raw_bytes, last_mod = _http_get_bytes(
        config.index_js_url,
        config,
        accept="application/javascript, text/javascript, */*",
        sleep_fn=sleep_fn,
    )
    js_text = raw_bytes.decode("utf-8", "replace")
    pub_date = _extract_bundle_date(js_text)
    if pub_date is None and last_mod is not None:
        pub_date = last_mod.astimezone(UTC).date()

    starts = [m.start() for m in _CLUB_ARRAY_START_RE.finditer(js_text)]
    if len(starts) < 2:
        raise OptaParseError(
            f"Expected 2 embedded club ranking arrays in {config.index_js_url}, found {len(starts)}"
        )
    decoder = json.JSONDecoder()
    men_arr, _ = decoder.raw_decode(js_text, starts[0])
    women_arr, _ = decoder.raw_decode(js_text, starts[1])
    if not isinstance(men_arr, list) or not isinstance(women_arr, list):
        raise OptaParseError("Decoded Opta bundle arrays are not JSON lists")

    return PublicOptaBundle(
        source_url=config.index_js_url,
        source_published_date=pub_date,
        source_updated_at=last_mod,
        men_clubs=men_arr,
        women_clubs=women_arr,
    )


def fetch_opta_json_payload(
    url: str,
    config: OptaPowerRankingsConfig,
    *,
    sleep_fn: callable = time.sleep,  # type: ignore[valid-type]
) -> tuple[object, datetime | None, str]:
    """Fetch a JSON object or array from a public dataviz or authenticated TM14 endpoint."""
    raw_bytes, last_mod = _http_get_bytes(
        url, config, accept="application/json", sleep_fn=sleep_fn
    )
    parsed = json.loads(raw_bytes.decode("utf-8", "replace"))
    if not isinstance(parsed, (dict, list)):
        raise OptaParseError(f"Opta JSON response from {url} must be an object or array")
    return parsed, last_mod, url


def evaluate_snapshot_freshness(
    *,
    expected_date: date,
    source_published_date: date | None,
    source_updated_at: datetime | None,
    now_utc: datetime,
    awaiting_window_hours: int = 18,
) -> FreshnessStatus:
    """Distinguish a current publication from an older/stale snapshot."""
    effective_pub_date = source_published_date
    if effective_pub_date is None and source_updated_at is not None:
        effective_pub_date = source_updated_at.astimezone(UTC).date()
    if effective_pub_date is None:
        return "UNKNOWN"
    if effective_pub_date >= expected_date:
        return "CURRENT"
    if effective_pub_date == expected_date - timedelta(days=1):
        day_start = datetime(
            expected_date.year, expected_date.month, expected_date.day, tzinfo=UTC
        )
        if now_utc.astimezone(UTC) - day_start <= timedelta(hours=awaiting_window_hours):
            return "AWAITING_PUBLICATION"
    return "STALE"


def parse_opta_club_rankings(
    payload: object,
    *,
    gender: OptaGender,
    fallback_date: date | None = None,
    source_published_date: date | None = None,
    source_updated_at: datetime | None = None,
    source_url: str | None = None,
) -> OptaClubSnapshot:
    """Parse and validate a men's or women's Opta club rankings payload (list or dict)."""
    _validate_gender(gender)
    raw_clubs, meta_pub, meta_upd, expected_count = _unpack_club_payload(payload)
    eff_updated = source_updated_at or meta_upd
    eff_pub_date = source_published_date or meta_pub
    if eff_pub_date is None and eff_updated is not None:
        eff_pub_date = eff_updated.astimezone(UTC).date()
    observed_date = eff_pub_date or fallback_date or datetime.now(UTC).date()

    retrieved_count = len(raw_clubs)
    if retrieved_count == 0:
        raise OptaIncompleteSnapshotError(f"Opta {gender} club snapshot contains 0 clubs")

    seen_ids: set[str] = set()
    clubs: list[OptaClubRating] = []
    rejections: list[OptaRejectionDiagnostic] = []

    for idx, item in enumerate(raw_clubs):
        if not isinstance(item, Mapping):
            rejections.append(
                OptaRejectionDiagnostic(
                    index=idx,
                    contestant_id=None,
                    opta_id=None,
                    league_id=None,
                    reason_code="NON_MAPPING_ROW",
                    reason_detail=f"Expected mapping row, got {type(item).__name__}",
                    raw_summary={"type": type(item).__name__},
                )
            )
            continue
        try:
            row_gender = _clean_opt(item.get("gender"))
            if row_gender is not None and row_gender.upper() != gender:
                raise OptaParseError(f"Mismatched gender {row_gender!r}")
            club = _parse_club_row(item, gender=gender, source_url=source_url)
        except OptaParseError as err:
            rejections.append(_build_rejection_diagnostic(idx, item, err))
            continue

        if club.contestant_id in seen_ids:
            raise OptaIncompleteSnapshotError(
                f"Duplicate Opta {gender} contestantId: {club.contestant_id}"
            )
        seen_ids.add(club.contestant_id)
        clubs.append(club)

    rejected_count = len(rejections)
    accepted_count = len(clubs)
    if accepted_count == 0:
        raise OptaIncompleteSnapshotError(
            f"Opta {gender} club snapshot had {retrieved_count} rows but 0 valid records"
        )
    if expected_count is not None and accepted_count < expected_count:
        raise OptaIncompleteSnapshotError(
            f"Opta {gender} club snapshot truncated: "
            f"got {accepted_count}, expected {expected_count}"
        )

    payload_sha = _canonical_sha256(
        {"gender": gender, "observed_date": observed_date.isoformat(), "clubs": raw_clubs}
    )
    return OptaClubSnapshot(
        gender=gender,
        observed_date=observed_date,
        source_published_date=eff_pub_date,
        source_updated_at=eff_updated,
        source_url=source_url,
        retrieved_count=retrieved_count,
        parsed_count=retrieved_count,
        accepted_count=accepted_count,
        rejected_count=rejected_count,
        expected_club_count=expected_count,
        raw_payload_sha256=payload_sha,
        clubs=tuple(clubs),
        rejections=tuple(rejections),
    )


def parse_opta_league_rankings(
    payload: object,
    *,
    gender: OptaGender,
    fallback_date: date | None = None,
    source_published_date: date | None = None,
    source_updated_at: datetime | None = None,
    source_url: str | None = None,
) -> OptaLeagueSnapshot:
    """Parse and validate native source-reported Opta league rankings (list or dict)."""
    _validate_gender(gender)
    raw_leagues, meta_pub, meta_upd, expected_count = _unpack_league_payload(payload)
    eff_updated = source_updated_at or meta_upd
    eff_pub_date = source_published_date or meta_pub
    if eff_pub_date is None and eff_updated is not None:
        eff_pub_date = eff_updated.astimezone(UTC).date()
    observed_date = eff_pub_date or fallback_date or datetime.now(UTC).date()

    retrieved_count = len(raw_leagues)
    if retrieved_count == 0:
        raise OptaIncompleteSnapshotError(f"Opta {gender} league snapshot contains 0 leagues")

    seen_ids: set[str] = set()
    leagues: list[OptaLeagueRating] = []
    rejections: list[OptaRejectionDiagnostic] = []

    for idx, item in enumerate(raw_leagues):
        if not isinstance(item, Mapping):
            rejections.append(
                OptaRejectionDiagnostic(
                    index=idx,
                    contestant_id=None,
                    opta_id=None,
                    league_id=None,
                    reason_code="NON_MAPPING_ROW",
                    reason_detail=f"Expected mapping row, got {type(item).__name__}",
                    raw_summary={"type": type(item).__name__},
                )
            )
            continue
        try:
            row_gender = _clean_opt(item.get("gender"))
            if row_gender is not None and row_gender.upper() != gender:
                raise OptaParseError(f"Mismatched gender {row_gender!r}")
            league = _parse_league_row(item, gender=gender, source_url=source_url)
        except OptaParseError as err:
            rejections.append(_build_rejection_diagnostic(idx, item, err))
            continue

        if league.league_id in seen_ids:
            raise OptaIncompleteSnapshotError(
                f"Duplicate Opta {gender} leagueId: {league.league_id}"
            )
        seen_ids.add(league.league_id)
        leagues.append(league)

    rejected_count = len(rejections)
    accepted_count = len(leagues)
    if accepted_count == 0:
        raise OptaIncompleteSnapshotError(
            f"Opta {gender} league snapshot had {retrieved_count} rows but 0 valid records"
        )
    if expected_count is not None and accepted_count < expected_count:
        raise OptaIncompleteSnapshotError(
            f"Opta {gender} league snapshot truncated: "
            f"got {accepted_count}, expected {expected_count}"
        )

    payload_sha = _canonical_sha256(
        {"gender": gender, "observed_date": observed_date.isoformat(), "leagues": raw_leagues}
    )
    return OptaLeagueSnapshot(
        gender=gender,
        observed_date=observed_date,
        source_published_date=eff_pub_date,
        source_updated_at=eff_updated,
        source_url=source_url,
        retrieved_count=retrieved_count,
        parsed_count=retrieved_count,
        accepted_count=accepted_count,
        rejected_count=rejected_count,
        expected_league_count=expected_count,
        rating_source="source_reported",
        raw_payload_sha256=payload_sha,
        leagues=tuple(leagues),
        rejections=tuple(rejections),
    )


def derive_league_ratings_from_clubs(club_snapshot: OptaClubSnapshot) -> OptaLeagueSnapshot:
    """Derive league strength metrics from Opta club observations with explicit provenance."""
    grouped: dict[str, list[OptaClubRating]] = {}
    for club in club_snapshot.clubs:
        key = club.league_id or f"{club.country_name or 'Unknown'}:{club.league_name or 'Unknown'}"
        grouped.setdefault(key, []).append(club)

    derived_rows: list[OptaLeagueRating] = []
    for league_id, clubs in grouped.items():
        ratings = sorted((c.current_rating for c in clubs), reverse=True)
        n = len(ratings)
        avg = round(sum(ratings) / n, 4)
        top10 = round(sum(ratings[:10]) / 10, 4) if n >= 10 else None
        top5 = round(sum(ratings[:5]) / 5, 4) if n >= 5 else None
        sample = clubs[0]
        derived_rows.append(
            OptaLeagueRating(
                league_id=league_id,
                league_name=sample.league_name or league_id,
                gender=club_snapshot.gender,
                country_id=sample.country_id,
                country_name=sample.country_name,
                confederation_id=sample.confederation_id,
                confederation_name=sample.confederation_name,
                league_size=n,
                global_rank=None,
                last_week_global_rank=None,
                confederation_rank=None,
                last_week_confederation_rank=None,
                season_average_rating=avg,
                last_week_season_average_rating=None,
                top_10_rating=top10,
                top_5_rating=top5,
                rank_7d_delta=None,
                rating_7d_delta=None,
                rating_source="derived_from_opta_club_ratings",
                derivation_method="mean_and_top_k_from_opta_club_snapshot",
                completeness_ratio=1.0,
                source_url=club_snapshot.source_url,
            )
        )

    derived_rows.sort(key=lambda r: r.season_average_rating, reverse=True)
    ranked = tuple(
        replace(row, global_rank=idx) for idx, row in enumerate(derived_rows, start=1)
    )
    return OptaLeagueSnapshot(
        gender=club_snapshot.gender,
        observed_date=club_snapshot.observed_date,
        source_published_date=club_snapshot.source_published_date,
        source_updated_at=club_snapshot.source_updated_at,
        source_url=club_snapshot.source_url,
        retrieved_count=len(ranked),
        parsed_count=len(ranked),
        accepted_count=len(ranked),
        rejected_count=0,
        expected_league_count=len(ranked),
        rating_source="derived_from_opta_club_ratings",
        raw_payload_sha256=club_snapshot.raw_payload_sha256,
        leagues=ranked,
    )


def to_team_rating_observations(
    snapshot: OptaClubSnapshot,
    *,
    provenance: ObservationProvenance,
    acquired_at: datetime,
) -> tuple[TeamRatingObservationV3, ...]:
    """Emit gender-scoped TeamRatingObservationV3 records for an Opta club snapshot."""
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
                provider_native_id=club.contestant_id,
                source_record_key=(
                    f"{OPTA_PROVIDER_CODE}:{snapshot.gender.lower()}:"
                    f"{snapshot.observed_date}:{club.contestant_id}"
                ),
            ),
            time=obs_time,
            versions=ObservationVersionsV3(
                adapter_version="opta-power-rankings-2.0",
                normalizer_version="opta-power-rankings-2.0",
            ),
            team=EntityReferenceV2(provider_native_id=club.contestant_id),
            rating_date=snapshot.observed_date,
            rating=club.current_rating,
            rating_system=f"OptaPowerRankings:{snapshot.gender}",
        )
        for club in snapshot.clubs
    )


def _first_present(mapping: Mapping[str, object], keys: tuple[str, ...]) -> object:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _unpack_club_payload(
    payload: object,
) -> tuple[list[object], date | None, datetime | None, int | None]:
    if isinstance(payload, list):
        return payload, None, None, None
    if isinstance(payload, Mapping):
        raw = _first_present(payload, ("clubs", "contestants", "rankings"))
        if not isinstance(raw, list):
            raise OptaParseError("Opta club payload must contain a list")
        pub = _parse_iso_date(
            payload.get("source_published_date") or payload.get("published_date")
        )
        upd = _parse_iso_utc(payload.get("source_updated_at") or payload.get("lastUpdated"))
        exp = _parse_optional_int(payload.get("expected_club_count") or payload.get("total_count"))
        return raw, pub, upd, exp
    raise OptaParseError("Opta club payload must be a list or object")


def _unpack_league_payload(
    payload: object,
) -> tuple[list[object], date | None, datetime | None, int | None]:
    if isinstance(payload, list):
        return payload, None, None, None
    if isinstance(payload, Mapping):
        raw = _first_present(payload, ("leagues", "competitions", "rankings"))
        if not isinstance(raw, list):
            raise OptaParseError("Opta league payload must contain a list")
        pub = _parse_iso_date(
            payload.get("source_published_date") or payload.get("published_date")
        )
        upd = _parse_iso_utc(payload.get("source_updated_at") or payload.get("lastUpdated"))
        exp = _parse_optional_int(
            payload.get("expected_league_count") or payload.get("total_count")
        )
        return raw, pub, upd, exp
    raise OptaParseError("Opta league payload must be a list or object")


def _parse_club_row(
    item: Mapping[str, object], *, gender: OptaGender, source_url: str | None
) -> OptaClubRating:
    contestant_id = _require_str(
        item.get("contestantId") or item.get("opta_team_id") or item.get("id"),
        "contestantId",
    )
    club_name = _clean_opt(
        item.get("contestantName")
        or item.get("contestantClubName")
        or item.get("contestantShortName")
        or item.get("club_name")
        or item.get("name")
    )
    raw_rating = item.get("currentRating")
    if raw_rating is None:
        raw_rating = item.get("power_rating")
    if raw_rating is None:
        raw_rating = item.get("rating")
    current_rating = _require_finite_float(
        raw_rating, "currentRating", min_val=0.0, max_val=100.0
    )
    raw_rank = item.get("currentGlobalRank")
    if raw_rank is None:
        raw_rank = item.get("rank") if item.get("rank") is not None else item.get("global_rank")
    global_rank = _require_positive_int(raw_rank, "rank")

    last_week_rating = _parse_optional_float(item.get("lastWeekRating"))
    last_week_global_rank = _parse_optional_int(item.get("lastWeekGlobalRank"))
    rank_7d_delta = _parse_optional_int(item.get("rank_7d_delta"))
    if rank_7d_delta is None and last_week_global_rank is not None:
        rank_7d_delta = last_week_global_rank - global_rank
    rating_7d_delta = _parse_optional_float(item.get("rating_7d_delta"))
    if rating_7d_delta is None and last_week_rating is not None:
        rating_7d_delta = round(current_rating - last_week_rating, 4)

    tournaments_raw = item.get("tournaments")
    tournaments = (
        tuple(str(t) for t in tournaments_raw if str(t).strip())
        if isinstance(tournaments_raw, list)
        else ()
    )

    return OptaClubRating(
        contestant_id=contestant_id,
        opta_id=_parse_optional_int(item.get("optaId")),
        club_name=club_name,
        short_name=_clean_opt(item.get("contestantShortName")),
        full_club_name=_clean_opt(item.get("contestantClubName")),
        club_code=_clean_opt(item.get("contestantCode") or item.get("club_abbreviation")),
        gender=gender,
        country_id=_clean_opt(item.get("countryId")),
        country_name=_clean_opt(item.get("country") or item.get("country_name")),
        confederation_id=_clean_opt(item.get("confederationId")),
        confederation_name=_clean_opt(item.get("confederation") or item.get("region")),
        league_id=_clean_opt(item.get("leagueId") or item.get("opta_competition_id")),
        league_name=_clean_opt(item.get("league") or item.get("domestic_league")),
        global_rank=global_rank,
        confederation_rank=_parse_positive_opt_int(item.get("currentConfederationRank")),
        league_global_rank=_parse_positive_opt_int(item.get("leagueGlobalRank")),
        league_confederation_rank=_parse_positive_opt_int(item.get("leagueConfederationRank")),
        current_rating=current_rating,
        highest_season_rating=_parse_optional_float(item.get("highestSeasonRating")),
        lowest_season_rating=_parse_optional_float(item.get("lowestSeasonRating")),
        season_average_rating=_parse_optional_float(item.get("seasonAverageRating")),
        last_week_rating=last_week_rating,
        last_week_global_rank=last_week_global_rank,
        last_week_confederation_rank=_parse_optional_int(item.get("lastWeekConfederationRank")),
        rank_7d_delta=rank_7d_delta,
        rating_7d_delta=rating_7d_delta,
        tournaments=tournaments,
        source_url=source_url,
    )


def _parse_league_row(
    item: Mapping[str, object], *, gender: OptaGender, source_url: str | None
) -> OptaLeagueRating:
    league_id = _require_str(
        item.get("leagueId") or item.get("opta_competition_id") or item.get("id"),
        "leagueId",
    )
    league_name = _require_str(
        item.get("leagueName") or item.get("competition_name") or item.get("name"),
        "leagueName",
    )
    raw_avg = item.get("seasonAverageRating")
    if raw_avg is None:
        raw_avg = item.get("average_rating")
    if raw_avg is None:
        raw_avg = item.get("rating")
    season_avg = _require_finite_float(
        raw_avg, "seasonAverageRating", min_val=0.0, max_val=100.0
    )
    league_size = _require_positive_int(
        item.get("leagueSize") or item.get("club_count") or 1, "leagueSize"
    )
    global_rank = _parse_positive_opt_int(item.get("globalRank") or item.get("league_rank"))
    last_week_rank = _parse_optional_int(item.get("lastWeekGlobalRank"))
    last_week_avg = _parse_optional_float(item.get("lastWeekSeasonAverageRating"))
    rank_delta = _parse_optional_int(item.get("rank_delta"))
    if rank_delta is None and global_rank is not None and last_week_rank is not None:
        rank_delta = last_week_rank - global_rank
    rating_delta = round(season_avg - last_week_avg, 4) if last_week_avg is not None else None

    return OptaLeagueRating(
        league_id=league_id,
        league_name=league_name,
        gender=gender,
        country_id=_clean_opt(item.get("countryId")),
        country_name=_clean_opt(item.get("countryName") or item.get("country")),
        confederation_id=_clean_opt(item.get("confederationId")),
        confederation_name=_clean_opt(item.get("confederationName") or item.get("confederation")),
        league_size=league_size,
        global_rank=global_rank,
        last_week_global_rank=last_week_rank,
        confederation_rank=_parse_positive_opt_int(item.get("confederationRank")),
        last_week_confederation_rank=_parse_optional_int(item.get("lastWeekConfederationRank")),
        season_average_rating=season_avg,
        last_week_season_average_rating=last_week_avg,
        top_10_rating=_parse_optional_float(
            item.get("top10Rating") or item.get("top_10_average_rating")
        ),
        top_5_rating=_parse_optional_float(
            item.get("top5Rating") or item.get("top_5_average_rating")
        ),
        rank_7d_delta=rank_delta,
        rating_7d_delta=rating_delta,
        rating_source="source_reported",
        derivation_method=None,
        completeness_ratio=1.0,
        source_url=source_url,
    )


def _extract_bundle_date(js_text: str) -> date | None:
    for pattern in (_LAST_UPDATED_VAR_RE, _LAST_UPDATED_RE):
        match = pattern.search(js_text)
        if match:
            try:
                return datetime.strptime(match.group(1), "%b %d, %Y").date()
            except ValueError:
                continue
    return None


def _parse_http_last_modified(header_val: str | None) -> datetime | None:
    if not header_val:
        return None
    try:
        dt = parsedate_to_datetime(header_val.strip())
    except (TypeError, ValueError):
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _validate_gender(gender: str) -> None:
    if gender not in ("MEN", "WOMEN"):
        raise OptaParseError(f"Invalid Opta gender: {gender!r}")


def _clean_opt(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().casefold() in ("1", "true", "yes", "on")


def _require_str(value: object, field: str) -> str:
    text = _clean_opt(value)
    if text is None:
        raise OptaParseError(f"Missing required Opta field: {field}")
    return text


def _require_finite_float(
    value: object, field: str, *, min_val: float | None = None, max_val: float | None = None
) -> float:
    if value is None:
        raise OptaParseError(f"Missing required numeric Opta field: {field}")
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as err:
        raise OptaParseError(f"Invalid numeric Opta field {field}: {value!r}") from err
    if not math.isfinite(num):
        raise OptaParseError(f"Non-finite Opta field {field}: {value!r}")
    if min_val is not None and num < min_val:
        raise OptaParseError(f"Opta field {field} below minimum {min_val}: {num}")
    if max_val is not None and num > max_val:
        raise OptaParseError(f"Opta field {field} above maximum {max_val}: {num}")
    return num


def _require_positive_int(value: object, field: str) -> int:
    if value is None:
        raise OptaParseError(f"Missing required integer Opta field: {field}")
    try:
        num = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as err:
        raise OptaParseError(f"Invalid integer Opta field {field}: {value!r}") from err
    if num <= 0:
        raise OptaParseError(f"Opta field {field} must be positive: {num}")
    return num


def _parse_positive_opt_int(value: object) -> int | None:
    parsed = _parse_optional_int(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def _parse_optional_int(value: object) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as err:
        raise OptaParseError(f"Invalid integer value: {value!r}") from err


def _parse_optional_float(value: object) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as err:
        raise OptaParseError(f"Invalid float value: {value!r}") from err
    if not math.isfinite(num):
        raise OptaParseError(f"Non-finite float value: {value!r}")
    return num


def _parse_iso_utc(value: object) -> datetime | None:
    text = _clean_opt(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _parse_iso_date(value: object) -> date | None:
    text = _clean_opt(value)
    if text is None:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _build_rejection_diagnostic(
    index: int, item: Mapping[str, object], err: OptaParseError
) -> OptaRejectionDiagnostic:
    detail = str(err)
    reason_code = "VALIDATION_ERROR"
    if "Mismatched gender" in detail:
        reason_code = "GENDER_MISMATCH"
    elif "Missing required Opta field" in detail:
        reason_code = "MISSING_REQUIRED_FIELD"
    elif (
        "Missing required numeric" in detail
        or "Invalid numeric" in detail
        or "Non-finite" in detail
    ):
        reason_code = "INVALID_RATING"
    elif "below minimum" in detail or "above maximum" in detail:
        reason_code = "RATING_OUT_OF_RANGE"
    elif (
        "Missing required integer" in detail
        or "Invalid integer" in detail
        or "must be positive" in detail
    ):
        reason_code = "INVALID_RANK_OR_INT"

    opta_id: int | None = None
    try:
        opta_id = _parse_optional_int(item.get("optaId"))
    except OptaParseError:
        opta_id = None

    summary: dict[str, object] = {}
    for key in (
        "contestantId",
        "optaId",
        "contestantName",
        "leagueId",
        "league",
        "leagueName",
        "country",
        "countryName",
        "rank",
        "currentGlobalRank",
        "currentRating",
        "seasonAverageRating",
    ):
        if key in item and item[key] is not None:
            summary[key] = item[key]

    return OptaRejectionDiagnostic(
        index=index,
        contestant_id=_clean_opt(
            item.get("contestantId") or item.get("opta_team_id") or item.get("id")
        ),
        opta_id=opta_id,
        league_id=_clean_opt(
            item.get("leagueId") or item.get("opta_competition_id") or item.get("id")
        ),
        reason_code=reason_code,
        reason_detail=detail,
        raw_summary=summary,
    )


def _canonical_sha256(obj: object) -> str:
    encoded = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
