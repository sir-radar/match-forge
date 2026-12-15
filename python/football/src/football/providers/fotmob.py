"""Optional, backend-only FotMob adapter for ordinary accessible JSON endpoints.

Since 30 November 2026 FotMob refuses unsigned ``/api/data`` requests with HTTP 401
(``x-mas-rejected: missing``) and robots.txt disallows ``/api/*`` for generic agents.
MatchForge does not forge that signature. The same JSON is server-rendered into the
public league and match pages (``__NEXT_DATA__``), which robots.txt allows, so the
client can acquire league seasons, match details and daily listings from those pages
under the same provider identity and native IDs.

This module supports the operational sync while preserving provider IDs and timestamps
for the existing resolution layer. Detailed observations remain development-only.
The upstream MIT project and operational limits are documented in
docs/source-acquisition.md.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time as clock
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, as_completed, wait
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol, cast
from urllib.parse import urlencode

from football.contracts.observations import played_scores
from football.providers.base import (
    HttpResponseTransport,
    HttpTransport,
    ProviderFetchError,
    UrllibHttpTransport,
)
from football.providers.native.fotmob import FotmobFixture
from football.providers.native.reader import NativeRecordError, native_record

_BASE_URL = "https://www.fotmob.com/api/data"
_WEB_BASE_URL = "https://www.fotmob.com"
_ID_PATTERN = re.compile(r"^[0-9]{1,20}$")
_NEXT_DATA = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.*?)</script>', re.S
)
_API_REFUSED = re.compile(r"http_status=(401|403)\b")
ACQUISITION_METHODS = ("auto", "api", "web")
API = "API"
WEB_PAGE = "WEB_PAGE"
WEB_LEAGUE_PAGES = "WEB_LEAGUE_PAGES"
SITEMAP = "SITEMAP"
BROWSER_DOM = "BROWSER_DOM"


class FotmobAccessError(RuntimeError):
    """FotMob access has not been explicitly enabled for this installation."""


class FotmobPayloadError(ValueError):
    """A provider payload is missing required match identity or timing data."""


class FotmobNoLeaguePage(FotmobPayloadError):
    """The ID is not a primary league (for example a stage ID): no page to read."""


class FotmobPageCache(Protocol):
    """Durable acquisition state shared across runs.

    Retained league and match pages, failure cooldowns, the API's refusal backoff
    and stage-to-parent league relations proven by match pages.
    """

    def load(self, league_id: str) -> FotmobResponse | None: ...

    def store(self, league_id: str, response: FotmobResponse) -> None: ...

    def failed(self, league_id: str, reason: str, *, permanent: bool) -> None: ...

    def load_match(self, match_id: str) -> FotmobResponse | None: ...

    def store_match(self, match_id: str, response: FotmobResponse) -> None: ...

    def api_due(self) -> bool: ...

    def api_refused(self, reason: str) -> None: ...

    def api_recovered(self) -> None: ...

    def stage_match(self, league_id: str) -> str | None: ...

    def record_parent(self, league_id: str, parent_id: str, match_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class FotmobResponse:
    resource_url: str
    fetched_at: datetime
    sha256: str
    raw: bytes
    data: Mapping[str, Any] | list[Any]
    cache_max_age_seconds: int | None = None
    content_type: str = "application/json"
    acquisition_method: str = API
    source_freshness_class: str = "UNKNOWN"
    response_age_seconds: int | None = None


@dataclass(slots=True)
class FotmobAcquisitionState:
    """Per-client (per-run) method health; a new run reassesses the API once."""

    preferred: str
    api: str = "UNTESTED"
    api_refusal: str | None = None
    web_requests: int = 0
    web_failures: list[str] = field(default_factory=list)
    browser_activations: int = 0
    browser_successes: int = 0
    browser_failures: list[str] = field(default_factory=list)
    browser_reasons: dict[str, int] = field(default_factory=dict)
    unique_pathway_recoveries: dict[str, int] = field(default_factory=dict)
    cross_path_discrepancies: int = 0
    sitemap_leagues_discovered: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "preferred": self.preferred,
            "api": self.api,
            "api_refusal": self.api_refusal,
            "web_requests": self.web_requests,
            "web_failures": self.web_failures[-20:],
            "browser_activations": self.browser_activations,
            "browser_successes": self.browser_successes,
            "browser_failures": self.browser_failures[-20:],
            "browser_reasons": dict(self.browser_reasons),
            "unique_pathway_recoveries": dict(self.unique_pathway_recoveries),
            "cross_path_discrepancies": self.cross_path_discrepancies,
            "sitemap_leagues_discovered": self.sitemap_leagues_discovered,
        }


@dataclass(frozen=True, slots=True)
class FotmobLiveScore:
    """Provider-only observation; NOT a verified MatchForge canonical fixture."""

    provider_match_id: str
    provider_competition_id: str
    provider_home_team_id: str
    provider_away_team_id: str
    home_team_name: str
    away_team_name: str
    kickoff_at: datetime
    status: str
    provider_status: str | None
    home_score: int | None
    away_score: int | None
    clock: str | None
    minute: int | None
    added_time: int | None
    period: str | None
    source_updated_at: datetime | None
    cache_expires_at: datetime | None
    observed_at: datetime
    provider_competition_name: str | None = None
    result_score_basis: str = "UNKNOWN"
    round_name: str | None = None
    season_label: str | None = None
    country_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result.pop("round_name")
        result.pop("season_label")
        result.pop("country_code")
        for key in (
            "kickoff_at",
            "source_updated_at",
            "cache_expires_at",
            "observed_at",
        ):
            value = result[key]
            result[key] = value.isoformat() if isinstance(value, datetime) else None
        return result


class FotmobClient:
    """Subset of the upstream read-only API with controlled backend acquisition.

    No method performs network I/O unless ``access_approved`` is True. This
    flag is an explicit deployment opt-in.
    No browser headers, signing, anti-bot workarounds, or fallback hosts exist.

    ``acquisition`` selects ``api``, ``web`` (public pages) or ``auto``: try the
    API once per client and, after an HTTP 401/403 refusal, use the public pages
    for the rest of the run. Resources without a page equivalent stay API-only.
    """

    def __init__(
        self,
        *,
        access_approved: bool = False,
        transport: HttpTransport | None = None,
        timeout_seconds: float = 10.0,
        max_bytes: int = 4_000_000,
        acquisition: str = "auto",
        web_transport: HttpTransport | None = None,
        web_league_ids: Callable[[date], Iterable[str]] | None = None,
        web_max_bytes: int = 8_000_000,
        web_max_leagues: int = 200,
        web_min_interval_seconds: float = 1.0,
        web_max_tbd_checks: int = 40,
        browser_league_fetcher: Callable[[str, str | None], FotmobResponse] | None = None,
        browser_match_fetcher: Callable[[str], FotmobResponse] | None = None,
        max_browser_fallbacks: int = 5,
        web_concurrency: int = 1,
        web_daily_deadline_seconds: float | None = None,
        preserve_league_order: bool = False,
    ) -> None:
        if timeout_seconds <= 0 or max_bytes <= 0 or web_max_bytes <= 0:
            raise ValueError("FotMob transport limits must be positive")
        if acquisition not in ACQUISITION_METHODS:
            raise ValueError(f"FotMob acquisition must be one of {ACQUISITION_METHODS}")
        if web_max_leagues < 1 or web_min_interval_seconds < 0:
            raise ValueError("FotMob web limits must be positive")
        self._access_approved = access_approved
        self._transport = transport or UrllibHttpTransport(
            user_agent="MatchForge/0.1 approved-provider-adapter",
            accept="application/json",
        )
        self._web_transport = web_transport or UrllibHttpTransport(
            user_agent="MatchForge/0.1 approved-provider-adapter",
            accept="text/html",
            compressed=True,
            keep_alive=True,
        )
        self._timeout_seconds = timeout_seconds
        self._max_bytes = max_bytes
        self._web_max_bytes = web_max_bytes
        self._web_league_ids = web_league_ids
        self._web_max_leagues = web_max_leagues
        self._web_min_interval = web_min_interval_seconds
        self._web_last_request: float | None = None
        self._league_pages: dict[tuple[str, str | None], FotmobResponse] = {}
        self._league_failures: dict[str, str] = {}
        self._page_cache: FotmobPageCache | None = None
        self._tbd_checks = 0
        self._web_max_tbd_checks = web_max_tbd_checks
        self._browser_league_fetcher = browser_league_fetcher
        self._browser_match_fetcher = browser_match_fetcher
        self._max_browser_fallbacks = max(0, max_browser_fallbacks)
        self._web_concurrency = max(1, int(web_concurrency))
        self._web_daily_deadline_seconds = web_daily_deadline_seconds
        self._preserve_league_order = preserve_league_order
        self._last_deferred_leagues: list[dict[str, str]] = []
        self._web_lock = threading.Lock()
        self.acquisition = FotmobAcquisitionState(preferred=acquisition)

    @property
    def last_deferred_leagues(self) -> list[dict[str, str]]:
        return [dict(item) for item in self._last_deferred_leagues]

    def matches_by_date(self, day: date) -> FotmobResponse:
        return self._dispatch(
            lambda: self._get("matches", {"date": day.strftime("%Y%m%d")}),
            lambda: self._web_daily(day),
        )

    def match_details(self, match_id: int | str) -> FotmobResponse:
        native = _provider_id(match_id)
        return self._dispatch(
            lambda: self._get("matchDetails", {"matchId": native}),
            lambda: self._web_match(native),
        )

    def league_data_for_match(self, match_id: int | str, league_id: int | str) -> FotmobResponse:
        return self._get(
            "leagueDataForMatch",
            {"matchId": _provider_id(match_id), "leagueId": _provider_id(league_id)},
        )

    def league(self, league_id: int | str, season: str | None = None) -> FotmobResponse:
        params = {"id": _provider_id(league_id)}
        if season is not None:
            if not re.fullmatch(r"\d{4}(?:/\d{4})?(?: - (?:Apertura|Clausura))?", season):
                raise ValueError("invalid FotMob season")
            params["season"] = season
        native = params["id"]
        return self._dispatch(
            lambda: self._get("leagues", params),
            lambda: self._web_league(native, season),
        )

    def league_seasons(self, league_id: int | str) -> FotmobResponse:
        return self._get("leagueseasondeepstats", {"id": _provider_id(league_id)})

    def table(self, league_id: int | str) -> FotmobResponse:
        return self._get("tltable", {"leagueId": _provider_id(league_id)})

    def fixtures(self, league_id: int | str) -> FotmobResponse:
        return self._get("fixtures", {"id": _provider_id(league_id)})

    def team(self, team_id: int | str) -> FotmobResponse:
        return self._get("teams", {"id": _provider_id(team_id)})

    def player(self, player_id: int | str) -> FotmobResponse:
        return self._get("playerData", {"id": _provider_id(player_id)})

    def all_leagues(self) -> FotmobResponse:
        return self._get("allLeagues", {})

    def search(self, term: str) -> FotmobResponse:
        if not term.strip() or len(term) > 100 or any(ord(c) < 32 for c in term):
            raise ValueError("search term must be 1–100 printable characters")
        return self._get("search/suggest", {"term": term})

    def transfers(self, page: int = 1) -> FotmobResponse:
        if type(page) is not int or page < 1 or page > 1000:
            raise ValueError("invalid FotMob transfers page")
        return self._get("transfers", {"page": str(page)})

    def attach_page_cache(self, cache: FotmobPageCache | None) -> None:
        self._page_cache = cache

    def discover_sitemap_leagues(self, *, max_shards: int = 11) -> list[dict[str, Any]]:
        """Discover public FotMob league IDs, slugs, and seasons from XML sitemaps."""
        if not self._access_approved:
            raise FotmobAccessError("FotMob access disabled: enable the development provider")
        index_url = f"{_WEB_BASE_URL}/sitemap/en/leagues.xml"
        raw_index, _ = self._throttled_web_fetch(index_url)
        shard_urls = _parse_sitemap_locs(raw_index)[:max_shards]
        leagues: dict[str, dict[str, Any]] = {}
        for shard_url in shard_urls:
            if not shard_url.startswith(f"{_WEB_BASE_URL}/sitemap/"):
                continue
            try:
                raw_shard, _ = self._throttled_web_fetch(shard_url)
            except (ProviderFetchError, OSError, ValueError) as error:
                with self._web_lock:
                    self.acquisition.web_failures.append(f"sitemap: {str(error)[:150]}")
                continue
            for loc in _parse_sitemap_locs(raw_shard):
                parsed = _parse_sitemap_league_url(loc)
                if parsed is None:
                    continue
                lid, slug, season = parsed
                entry = leagues.setdefault(lid, {"league_id": lid, "slug": slug, "seasons": []})
                if season and season not in entry["seasons"]:
                    entry["seasons"].append(season)
        result = sorted(leagues.values(), key=lambda item: int(item["league_id"]))
        self.acquisition.sitemap_leagues_discovered = len(result)
        return result

    def _reserve_web_slot(self) -> None:
        """Reserve the next rate-limited request slot under lock, then sleep outside lock."""
        wait = 0.0
        with self._web_lock:
            now = clock.monotonic()
            if self._web_last_request is not None:
                target = max(now, self._web_last_request + self._web_min_interval)
                wait = target - now
                self._web_last_request = target
            else:
                self._web_last_request = now
            self.acquisition.web_requests += 1
        if wait > 0:
            clock.sleep(wait)

    def _throttled_web_fetch(self, url: str) -> tuple[bytes, str | None]:
        self._reserve_web_slot()
        raw, cache_control, _ = self._web_fetch_with_age(url)
        return raw, cache_control

    def prefetch_web_leagues(self, days: Sequence[date], *, max_workers: int = 4) -> None:
        """Prefetch deduplicated FotMob league pages across ``days`` with incremental caching."""
        if not self._should_prefetch_web(days):
            return
        to_fetch = self._uncached_league_ids(days)
        if not to_fetch:
            return
        workers = max(1, min(max_workers, len(to_fetch)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(self._web_league, lid, None): lid for lid in to_fetch}
            for future in as_completed(futures):
                lid = futures[future]
                try:
                    result: FotmobResponse | Exception = future.result()
                except (ProviderFetchError, FotmobPayloadError) as error:
                    result = error
                self._store_prefetched_leagues([(lid, result)])

    def _should_prefetch_web(self, days: Sequence[date]) -> bool:
        if not self._access_approved or self._web_league_ids is None or not days:
            return False
        state = self.acquisition
        cache = self._page_cache
        if (
            state.preferred == "auto"
            and state.api == "UNTESTED"
            and cache is not None
            and not cache.api_due()
        ):
            state.api = "COOLING"
        return state.preferred != "api" and (
            state.preferred != "auto" or state.api in {"REFUSED", "COOLING"}
        )

    def _uncached_league_ids(self, days: Sequence[date]) -> list[str]:
        assert self._web_league_ids is not None
        cache = self._page_cache
        seen_ids: set[str] = set()
        to_fetch: list[str] = []
        for day in days:
            day_ids = sorted({_provider_id(v) for v in self._web_league_ids(day)}, key=int)
            for lid in day_ids[: self._web_max_leagues]:
                if lid in seen_ids:
                    continue
                seen_ids.add(lid)
                if (lid, None) in self._league_pages or lid in self._league_failures:
                    continue
                if cache is not None and (cached := cache.load(lid)) is not None:
                    self._league_pages[(lid, None)] = cached
                    continue
                to_fetch.append(lid)
        return to_fetch

    def _store_prefetched_leagues(
        self, fetched: Sequence[tuple[str, FotmobResponse | Exception]]
    ) -> None:
        cache = self._page_cache
        for lid, result in fetched:
            if isinstance(result, Exception):
                reason = str(result)[:200]
                self._league_failures[lid] = reason
                if cache is not None:
                    cache.failed(lid, reason, permanent=isinstance(result, FotmobNoLeaguePage))
            elif cache is not None:
                cache.store(lid, result)

    def _dispatch(
        self, api: Callable[[], FotmobResponse], web: Callable[[], FotmobResponse]
    ) -> FotmobResponse:
        state = self.acquisition
        cache = self._page_cache
        if (
            state.preferred == "auto"
            and state.api == "UNTESTED"
            and cache is not None
            and not cache.api_due()
        ):
            # Refused by an earlier run and still backing off: no probe this run.
            state.api = "COOLING"
        if state.preferred == "web" or (
            state.preferred == "auto" and state.api in {"REFUSED", "COOLING"}
        ):
            return web()
        try:
            response = api()
        except ProviderFetchError as error:
            if state.preferred == "api" or not _API_REFUSED.search(str(error)):
                raise
            # Refusal, not an outage: no retry against the API for this run.
            state.api = "REFUSED"
            state.api_refusal = str(error)[:300]
            if cache is not None:
                cache.api_refused(state.api_refusal)
            return web()
        if state.api != "AVAILABLE" and cache is not None:
            cache.api_recovered()
        state.api = "AVAILABLE"
        return response

    def _web_page(self, path: str, params: Mapping[str, str]) -> tuple[Mapping[str, Any], str, str]:
        if not self._access_approved:
            raise FotmobAccessError("FotMob access disabled: enable the development provider")
        url = f"{_WEB_BASE_URL}{path}"
        if params:
            url += "?" + urlencode(sorted(params.items()))
        self._reserve_web_slot()
        try:
            raw, cache_control, age_seconds = self._web_fetch_with_age(url)
        except ProviderFetchError as error:
            with self._web_lock:
                self.acquisition.web_failures.append(f"{path}: {str(error)[:200]}")
            raise
        except (OSError, ValueError) as error:
            with self._web_lock:
                self.acquisition.web_failures.append(f"{path}: {type(error).__name__}")
            raise ProviderFetchError("FotMob page transport failed") from error
        if len(raw) > self._web_max_bytes:
            raise FotmobPayloadError("FotMob page exceeded configured byte limit")
        self._last_age_seconds = age_seconds
        return _page_props(raw, path), url, cache_control or ""

    def _web_fetch_with_age(self, url: str) -> tuple[bytes, str | None, int | None]:
        if not hasattr(self._web_transport, "get_response"):
            raw = self._web_transport.get(
                url, timeout_seconds=self._timeout_seconds, max_bytes=self._web_max_bytes
            )
            return raw, None, None
        result = cast(HttpResponseTransport, self._web_transport).get_response(
            url, timeout_seconds=self._timeout_seconds, max_bytes=self._web_max_bytes
        )
        age_header = result.headers.get("age") or result.headers.get("Age")
        age = int(age_header) if age_header and age_header.strip().isdigit() else None
        return result.payload, result.cache_control, age

    def _web_response(
        self, url: str, data: Mapping[str, Any], cache_control: str, method: str = WEB_PAGE
    ) -> FotmobResponse:
        raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        max_age = _cache_max_age(cache_control or None)
        freshness = (
            "CACHED_DELAYED"
            if max_age is not None and max_age >= 300
            else ("LIVE_CAPABLE" if max_age is not None else "UNKNOWN")
        )
        return FotmobResponse(
            resource_url=url,
            fetched_at=datetime.now(UTC),
            sha256=hashlib.sha256(raw).hexdigest(),
            raw=raw,
            data=data,
            cache_max_age_seconds=max_age,
            acquisition_method=method,
            source_freshness_class=freshness,
            response_age_seconds=getattr(self, "_last_age_seconds", None),
        )

    def _try_browser_fallback(
        self, reason: str, fetch: Callable[[], FotmobResponse]
    ) -> FotmobResponse | None:
        with self._web_lock:
            if self.acquisition.browser_activations >= self._max_browser_fallbacks:
                return None
            self.acquisition.browser_activations += 1
            self.acquisition.browser_reasons[reason] = (
                self.acquisition.browser_reasons.get(reason, 0) + 1
            )
        try:
            response = fetch()
        except Exception as error:
            with self._web_lock:
                self.acquisition.browser_failures.append(f"{reason}: {str(error)[:160]}")
            return None
        with self._web_lock:
            self.acquisition.browser_successes += 1
        return response

    def _web_league_fallback(
        self, key: tuple[str, str | None], league_id: str, season: str | None, reason: str
    ) -> FotmobResponse | None:
        if self._browser_league_fetcher is None:
            return None
        fallback = self._try_browser_fallback(
            reason,
            lambda: self._browser_league_fetcher(league_id, season),  # type: ignore[misc]
        )
        if fallback is not None:
            with self._web_lock:
                self._league_pages[key] = fallback
        return fallback

    def _web_league(self, league_id: str, season: str | None) -> FotmobResponse:
        key = (league_id, season)
        if key in self._league_pages:
            return self._league_pages[key]
        try:
            props, url, cache = self._web_page(
                f"/leagues/{league_id}", {"season": season} if season else {}
            )
        except ProviderFetchError as error:
            if "http_status=404" in str(error):
                # Stage IDs have no league page; FotMob answers 404 for them.
                raise FotmobNoLeaguePage(f"FotMob has no league page for {league_id}") from error
            if (
                fallback := self._web_league_fallback(key, league_id, season, "league_fetch_error")
            ) is not None:
                return fallback
            raise
        except FotmobPayloadError:
            if (
                fallback := self._web_league_fallback(
                    key, league_id, season, "league_payload_error"
                )
            ) is not None:
                return fallback
            raise
        return self._build_league_response(key, league_id, season, props, url, cache)

    def _build_league_response(
        self,
        key: tuple[str, str | None],
        league_id: str,
        season: str | None,
        props: Mapping[str, Any],
        url: str,
        cache: str,
    ) -> FotmobResponse:
        details = props.get("details")
        if not isinstance(details, Mapping) or not details.get("id"):
            raise FotmobNoLeaguePage(f"FotMob has no league page for {league_id}")
        if str(details.get("id")) != league_id:
            raise FotmobPayloadError("FotMob league page returned a different league")
        if season is not None and details.get("selectedSeason") != season:
            raise FotmobPayloadError("FotMob league page returned a different season")
        fixtures = _object(props.get("fixtures"), "league fixtures")
        if not isinstance(fixtures.get("allMatches"), list):
            raise FotmobPayloadError("FotMob page layout changed: league fixtures missing")
        data = {k: v for k, v in props.items() if k not in {"appFallback", "seo"}}
        data["fixtures"] = {
            **fixtures,
            "allMatches": _mark_unconfirmed_kickoffs(fixtures["allMatches"]),
        }
        response = self._web_response(url, data, cache)
        with self._web_lock:
            self._league_pages[key] = response
        return response

    def _web_match(self, match_id: str) -> FotmobResponse:
        try:
            props, url, cache = self._web_page(f"/match/{match_id}", {})
        except (ProviderFetchError, FotmobPayloadError) as error:
            if "http_status=404" not in str(error) and self._browser_match_fetcher is not None:
                fallback = self._try_browser_fallback(
                    "match_web_error",
                    lambda: self._browser_match_fetcher(match_id),  # type: ignore[misc]
                )
                if fallback is not None:
                    return fallback
            raise
        general = _object(props.get("general"), "match page general")
        if str(general.get("matchId")) != match_id:
            raise FotmobPayloadError("FotMob match page returned a different match")
        for key in ("header", "content"):
            _object(props.get(key), f"match page {key}")
        data = {k: v for k, v in props.items() if k not in {"appFallback", "seo", "nav"}}
        return self._web_response(url, data, cache)

    def _cached_league_page(self, league_id: str) -> FotmobResponse:
        """A fresh retained page from an earlier run before any request."""
        key = (league_id, None)
        if key not in self._league_pages and self._page_cache is not None:
            cached = self._page_cache.load(league_id)
            if cached is not None:
                self._league_pages[key] = cached
                return cached
        fetched = key not in self._league_pages
        page = self._web_league(league_id, None)
        if fetched and self._page_cache is not None:
            self._page_cache.store(league_id, page)
        return page

    def _match_page(self, match_id: str) -> FotmobResponse:
        cache = self._page_cache
        cached = cache.load_match(match_id) if cache is not None else None
        if cached is not None:
            return cached
        page = self._web_match(match_id)
        if cache is not None:
            cache.store_match(match_id, page)
        return page

    def _stage_parent(self, league_id: str) -> str | None:
        """The parent league a retained match of this stage ID names on its page."""
        cache = self._page_cache
        match_id = cache.stage_match(league_id) if cache is not None else None
        if cache is None or match_id is None:
            return None
        try:
            general = _object(self._match_page(match_id).data.get("general"), "general")  # type: ignore[union-attr]
        except (ProviderFetchError, FotmobPayloadError) as error:
            self.acquisition.web_failures.append(f"stage {league_id}: {str(error)[:150]}")
            return None
        if str(general.get("leagueId")) != league_id:
            return None
        parent = general.get("parentLeagueId")
        if type(parent) not in (int, str) or str(parent) == league_id:
            return None
        parent_id = _provider_id(parent)
        cache.record_parent(league_id, parent_id, match_id)
        return parent_id

    def _with_kickoff_evidence(
        self, row: Mapping[str, Any], status: Mapping[str, Any], kickoff: datetime
    ) -> Mapping[str, Any]:
        """Ask the match page whether an unplayed midnight kickoff is real.

        League rows omit ``matchDateTbd``; without the page the kickoff stays
        date-only. Bounded per run; pages are retained and reused across runs.
        """
        if status.get("kickoffTimeUnconfirmed") is not True or "matchDateTbd" in status:
            return row
        if self._tbd_checks >= self._web_max_tbd_checks:
            return row
        self._tbd_checks += 1
        try:
            page = self._match_page(_provider_id(row.get("id")))
            header = _object(page.data.get("header"), "match header")  # type: ignore[union-attr]
            flag = _object(header.get("status"), "match header status").get("matchDateTbd")
        except (ProviderFetchError, FotmobPayloadError) as error:
            self.acquisition.web_failures.append(f"kickoff {row.get('id')}: {str(error)[:150]}")
            return row
        # A page without the flag states a fixed time; only an explicit flag is TBD.
        return {**row, "status": {**status, "matchDateTbd": flag is True}}

    def _daily_league_page(
        self, league_id: str, queue: list[str], skipped: list[dict[str, str]]
    ) -> FotmobResponse | None:
        """One league page for a daily listing; a stage ID queues its parent instead."""
        if league_id in self._league_failures:
            # A page that failed this run is not requested again until the next run.
            skipped.append({"league": league_id, "reason": self._league_failures[league_id]})
            return None
        try:
            return self._cached_league_page(league_id)
        except (ProviderFetchError, FotmobPayloadError) as error:
            reason = str(error)[:200]
            self._league_failures[league_id] = reason
            skipped.append({"league": league_id, "reason": reason})
            stage = isinstance(error, FotmobNoLeaguePage)
            if self._page_cache is not None:
                self._page_cache.failed(league_id, reason, permanent=stage)
            parent = self._stage_parent(league_id) if stage else None
            if parent is not None and parent not in queue:
                # The parent page lists the stage's matches under its own ID, as the
                # API's daily listing did with ``primaryId``.
                queue.append(parent)
            return None

    def _partition_cached_daily_leagues(
        self, ids: list[str]
    ) -> tuple[list[tuple[str, FotmobResponse]], list[dict[str, str]], list[str]]:
        pages: list[tuple[str, FotmobResponse]] = []
        skipped: list[dict[str, str]] = []
        pending_ids: list[str] = []
        for lid in ids:
            if lid in self._league_failures:
                skipped.append({"league": lid, "reason": self._league_failures[lid]})
                continue
            key = (lid, None)
            cached = self._league_pages.get(key)
            if cached is None and self._page_cache is not None:
                cached = self._page_cache.load(lid)
                if cached is not None:
                    self._league_pages[key] = cached
            if cached is not None:
                pages.append((lid, cached))
            else:
                pending_ids.append(lid)
        return pages, skipped, pending_ids

    def _handle_daily_future(
        self,
        fut: Future[FotmobResponse],
        lid: str,
        pages: list[tuple[str, FotmobResponse]],
        skipped: list[dict[str, str]],
        deferred: list[dict[str, str]],
    ) -> str | None:
        try:
            page = fut.result()
        except (ProviderFetchError, FotmobPayloadError) as error:
            refusal = _is_rate_or_access_refusal(error)
            if refusal is not None:
                deferred.append({"league_id": lid, "reason": refusal})
                return refusal
            reason = str(error)[:200]
            self._league_failures[lid] = reason
            skipped.append({"league": lid, "reason": reason})
            if self._page_cache is not None:
                is_stage = isinstance(error, FotmobNoLeaguePage)
                self._page_cache.failed(lid, reason, permanent=is_stage)
            return None
        if self._page_cache is not None:
            self._page_cache.store(lid, page)
        pages.append((lid, page))
        return None

    def _collect_daily_pages_bounded(
        self, ids: list[str]
    ) -> tuple[list[tuple[str, FotmobResponse]], list[dict[str, str]], list[dict[str, str]]]:
        pages, skipped, pending_ids = self._partition_cached_daily_leagues(ids)
        deferred: list[dict[str, str]] = []
        if not pending_ids:
            return pages, skipped, deferred
        deadline = (
            clock.monotonic() + self._web_daily_deadline_seconds
            if self._web_daily_deadline_seconds is not None
            else None
        )
        executor = ThreadPoolExecutor(
            max_workers=min(self._web_concurrency, len(pending_ids)),
            thread_name_prefix="fotmob-web",
        )
        future_to_id = {executor.submit(self._web_league, lid, None): lid for lid in pending_ids}
        remaining: set[Future[FotmobResponse]] = set(future_to_id)
        abort_reason: str | None = None
        while remaining:
            timeout = max(0.0, deadline - clock.monotonic()) if deadline is not None else None
            if timeout is not None and timeout == 0.0:
                abort_reason = "deadline_exceeded"
                break
            done, remaining = wait(remaining, timeout=timeout, return_when=FIRST_COMPLETED)
            if not done:
                abort_reason = "deadline_exceeded"
                break
            for fut in done:
                abort_reason = self._handle_daily_future(
                    fut, future_to_id[fut], pages, skipped, deferred
                )
                if abort_reason is not None:
                    break
            if abort_reason is not None:
                break
        if remaining:
            for fut in remaining:
                fut.cancel()
                deferred.append(
                    {"league_id": future_to_id[fut], "reason": abort_reason or "deadline_exceeded"}
                )
            executor.shutdown(wait=False, cancel_futures=True)
        else:
            executor.shutdown(wait=True)
        order = {lid: idx for idx, lid in enumerate(ids)}
        pages.sort(key=lambda item: order.get(item[0], len(order)))
        return pages, skipped, deferred

    def _assemble_daily_leagues(
        self, day: date, pages: Sequence[tuple[str, FotmobResponse]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        leagues: list[dict[str, Any]] = []
        sources: list[dict[str, str]] = []
        seen: set[str] = set()
        for league_id, page in pages:
            data = cast(Mapping[str, Any], page.data)
            sources.append({"url": page.resource_url, "sha256": page.sha256})
            rows = []
            for row in data["fixtures"]["allMatches"]:
                status = _object(_object(row, "match row").get("status"), "match status")
                kickoff = _optional_datetime(status.get("utcTime"))
                if kickoff is None or kickoff.date() != day or str(row.get("id")) in seen:
                    continue
                seen.add(str(row.get("id")))
                rows.append(self._with_kickoff_evidence(row, status, kickoff))
            if rows:
                details = data["details"]
                entry: dict[str, Any] = {
                    "id": league_id,
                    "primaryId": league_id,
                    "name": details.get("name"),
                    "matches": rows,
                }
                selected = details.get("selectedSeason")
                if isinstance(selected, str) and selected.strip():
                    entry["season"] = selected.strip()
                country = details.get("country")
                if isinstance(country, str) and country.strip():
                    entry["ccode"] = country.strip()
                leagues.append(entry)
        return leagues, sources

    def _web_daily(self, day: date) -> FotmobResponse:
        """A daily listing assembled from the league pages that schedule matches that day.

        Rows are copied verbatim, except that an unplayed midnight row gains the
        ``matchDateTbd`` flag its match page states; ``sources`` records every page.
        One failed league page is skipped and reported, not fatal to the others.
        """
        if self._web_league_ids is None:
            raise ProviderFetchError("FotMob web daily listing needs a league scope")
        all_ids = _dedupe_league_ids(
            self._web_league_ids(day), preserve_order=self._preserve_league_order
        )
        ids = all_ids[: self._web_max_leagues]
        deferred = [
            {"league_id": lid, "reason": "max_leagues_cap"}
            for lid in all_ids[self._web_max_leagues :]
        ]
        if self._web_concurrency == 1 and self._web_daily_deadline_seconds is None:
            pages: list[tuple[str, FotmobResponse]] = []
            skipped: list[dict[str, str]] = []
            queue = list(ids)
            for league_id in queue:
                page = self._daily_league_page(league_id, queue, skipped)
                if page is not None:
                    pages.append((league_id, page))
        else:
            pages, skipped, extra_deferred = self._collect_daily_pages_bounded(ids)
            deferred.extend(extra_deferred)
        self._last_deferred_leagues = deferred
        leagues, sources = self._assemble_daily_leagues(day, pages)
        if ids and not sources:
            if deferred:
                raise ProviderFetchError(
                    f"FotMob league pages deferred for {day.isoformat()}: {deferred[0]['reason']}"
                )
            raise ProviderFetchError(f"every FotMob league page failed for {day.isoformat()}")
        payload: dict[str, Any] = {
            "acquisition": WEB_LEAGUE_PAGES,
            "date": day.isoformat(),
            "leagues": leagues,
            "sources": sources,
            "skipped": skipped,
        }
        if deferred:
            payload["deferred_leagues"] = deferred
        return self._web_response(
            f"{_WEB_BASE_URL}/leagues?date={day.strftime('%Y%m%d')}",
            payload,
            "max-age=3600",
            WEB_LEAGUE_PAGES,
        )

    def _get(self, path: str, params: Mapping[str, str]) -> FotmobResponse:
        if not self._access_approved:
            raise FotmobAccessError("FotMob access disabled: enable the development provider")
        url = f"{_BASE_URL}/{path}"
        if params:
            url += "?" + urlencode(sorted(params.items()))
        try:
            raw, content_type, cache_control = self._fetch_transport(url)
        except ProviderFetchError:
            raise
        except FotmobPayloadError:
            raise
        except (OSError, ValueError) as error:
            raise ProviderFetchError("FotMob transport failed") from error
        if len(raw) > self._max_bytes:
            raise FotmobPayloadError("FotMob payload exceeded configured byte limit")
        try:
            data = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise FotmobPayloadError("FotMob response was not JSON") from error
        if not isinstance(data, (dict, list)):
            raise FotmobPayloadError("FotMob response must be an object or array")
        return FotmobResponse(
            resource_url=url,
            fetched_at=datetime.now(UTC),
            sha256=hashlib.sha256(raw).hexdigest(),
            raw=raw,
            data=cast(Mapping[str, Any] | list[Any], data),
            cache_max_age_seconds=_cache_max_age(cache_control),
            content_type=content_type,
        )

    def _fetch_transport(self, url: str) -> tuple[bytes, str, str | None]:
        if not hasattr(self._transport, "get_response"):
            raw = self._transport.get(
                url, timeout_seconds=self._timeout_seconds, max_bytes=self._max_bytes
            )
            return raw, "application/json", None
        result = cast(HttpResponseTransport, self._transport).get_response(
            url, timeout_seconds=self._timeout_seconds, max_bytes=self._max_bytes
        )
        if not _json_content_type(result.content_type):
            raise FotmobPayloadError(
                f"FotMob response content type was not JSON: {result.content_type}"
            )
        return result.payload, result.content_type, result.cache_control


def _optional_str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def normalize_daily_matches(response: FotmobResponse) -> tuple[FotmobLiveScore, ...]:
    """Fail closed on malformed rows; do not guess canonical team or fixture IDs."""
    if not isinstance(response.data, Mapping):
        raise FotmobPayloadError("daily match response must be an object")
    leagues = response.data.get("leagues")
    if not isinstance(leagues, list):
        raise FotmobPayloadError("daily match response is missing leagues")
    observations: list[FotmobLiveScore] = []
    seen: set[str] = set()
    for league in leagues:
        if not isinstance(league, Mapping) or not isinstance(league.get("matches"), list):
            raise FotmobPayloadError("invalid league match list")
        league_id = _provider_id(league.get("primaryId", league.get("id")))
        league_name = _optional_str(league.get("name"))
        season_label = _optional_str(league.get("season"))
        country_code = _optional_str(league.get("ccode"))
        for row in league["matches"]:
            if not isinstance(row, Mapping):
                raise FotmobPayloadError("invalid match row")
            observation = _normalize_match(
                row,
                league_id,
                response.fetched_at,
                response.cache_max_age_seconds,
                league_name,
                season_label=season_label,
                country_code=country_code,
            )
            if observation.provider_match_id in seen:
                raise FotmobPayloadError("duplicate FotMob match ID")
            seen.add(observation.provider_match_id)
            observations.append(observation)
    return tuple(observations)


def parse_fotmob_fixture(row: Mapping[str, Any]) -> FotmobFixture:
    """Read native fields before status, clock or score-basis normalization."""
    home = _object(row.get("home"), "home team")
    away = _object(row.get("away"), "away team")
    status = _object(row.get("status"), "status")
    for key in ("started", "finished", "cancelled"):
        if not isinstance(status.get(key), bool):
            raise FotmobPayloadError(f"FotMob match status missing boolean {key}")
    _provider_id(row.get("id"))
    for team in (home, away):
        _provider_id(team.get("id"))
        _score(team.get("score"))
    try:
        return native_record(FotmobFixture, row)
    except NativeRecordError as error:
        raise FotmobPayloadError(str(error)) from error


def _normalize_match(
    row: Mapping[str, Any],
    league_id: str,
    observed_at: datetime,
    cache_max_age_seconds: int | None,
    league_name: str | None,
    *,
    season_label: str | None = None,
    country_code: str | None = None,
) -> FotmobLiveScore:
    home = _object(row.get("home"), "home team")
    away = _object(row.get("away"), "away team")
    status = _object(row.get("status"), "status")
    utc_time = status.get("utcTime")
    if not isinstance(utc_time, str):
        raise FotmobPayloadError("match kickoff must include a UTC timestamp")
    try:
        kickoff = datetime.fromisoformat(utc_time.replace("Z", "+00:00"))
    except ValueError as error:
        raise FotmobPayloadError("invalid match kickoff timestamp") from error
    if kickoff.tzinfo is None or kickoff.utcoffset() is None:
        raise FotmobPayloadError("match kickoff timezone is required")
    kickoff = _known_kickoff(kickoff.astimezone(UTC), status)
    live_time = status.get("liveTime")
    provider_clock, minute, added_time = _live_clock(live_time)
    reason = status.get("reason")
    provider_status = reason.get("short") if isinstance(reason, Mapping) else None
    if not isinstance(provider_status, str):
        provider_status = provider_clock if isinstance(provider_clock, str) else None
    if isinstance(provider_clock, str) and len(provider_clock) > 20:
        provider_clock = None
    source_updated_at = _optional_datetime(status.get("updatedAt"))
    match_status = _match_status(status, provider_status)
    home_score, away_score = played_scores(match_status, *_match_scores(home, away, status))
    round_name = row.get("round", row.get("tournamentStage"))
    return FotmobLiveScore(
        provider_match_id=_provider_id(row.get("id")),
        round_name=str(round_name).strip() if type(round_name) in {str, int} else None,
        provider_competition_id=league_id,
        provider_home_team_id=_provider_id(home.get("id")),
        provider_away_team_id=_provider_id(away.get("id")),
        home_team_name=_team_name(home),
        away_team_name=_team_name(away),
        kickoff_at=kickoff.astimezone(UTC),
        status=match_status,
        provider_status=provider_status,
        home_score=home_score,
        away_score=away_score,
        clock=provider_clock if isinstance(provider_clock, str) else None,
        minute=minute,
        added_time=added_time,
        period=_period(status, provider_status),
        source_updated_at=source_updated_at,
        cache_expires_at=(
            observed_at + timedelta(seconds=cache_max_age_seconds)
            if cache_max_age_seconds is not None
            else None
        ),
        observed_at=observed_at,
        provider_competition_name=league_name,
        result_score_basis=_result_score_basis(provider_status, status),
        season_label=season_label,
        country_code=country_code,
    )


def _match_scores(
    home: Mapping[str, Any], away: Mapping[str, Any], status: Mapping[str, Any]
) -> tuple[int | None, int | None]:
    """League fixtures carry scoreStr; daily listings also carry team score fields."""
    scores = (_score(home.get("score")), _score(away.get("score")))
    text = status.get("scoreStr")
    parsed = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", text) if isinstance(text, str) else None
    if parsed is None:
        return scores
    aggregate = (int(parsed[1]), int(parsed[2]))
    if any(
        score is not None and score != value for score, value in zip(scores, aggregate, strict=True)
    ):
        raise FotmobPayloadError("FotMob score fields contradict scoreStr")
    return aggregate


def _result_score_basis(provider_status: str | None, status: Mapping[str, Any]) -> str:
    if not status.get("finished"):
        return "UNKNOWN"
    label = (provider_status or "").upper()
    if label in {"AET", "AFTER EXTRA TIME"}:
        return "EXTRA_TIME"
    if label in {"AP", "PEN", "PENS", "AFTER PENALTIES"}:
        return "PENALTY_SHOOTOUT"
    if label in {"FT", "FULL TIME", "FULL-TIME"}:
        return "REGULATION_90"
    return "UNKNOWN"


def _match_status(status: Mapping[str, Any], provider_status: str | None) -> str:
    for key in ("started", "finished", "cancelled"):
        if not isinstance(status.get(key), bool):
            raise FotmobPayloadError(f"FotMob match status missing boolean {key}")
    label = (provider_status or "").upper()
    mapped = {
        "HT": "HALF_TIME",
        "HALF TIME": "HALF_TIME",
        "HALF-TIME": "HALF_TIME",
        "SUSP": "SUSPENDED",
        "SUSPENDED": "SUSPENDED",
        "INT": "INTERRUPTED",
        "INTERRUPTED": "INTERRUPTED",
        "PP": "POSTPONED",
        "PST": "POSTPONED",
        "POSTPONED": "POSTPONED",
        "AB": "ABANDONED",
        "ABD": "ABANDONED",
        "ABANDONED": "ABANDONED",
        "CAN": "CANCELLED",
        "CANCELLED": "CANCELLED",
        "CANCELED": "CANCELLED",
        "AWD": "AWARDED",
        "AW": "AWARDED",
        "AWARDED": "AWARDED",
    }.get(label)
    if mapped is not None:
        return mapped
    if status["cancelled"]:
        # FotMob flags postponed, abandoned and cancelled matches alike; only the
        # reason code tells them apart, and CANCELLED is terminal. An unknown
        # reason is refused rather than guessed.
        raise FotmobPayloadError(f"unknown FotMob cancellation reason {provider_status!r}")
    if status["finished"]:
        return "FINISHED"
    if status["started"]:
        return "LIVE"
    return "SCHEDULED"


def _clock_parts(value: str | None) -> tuple[int | None, int | None]:
    if value is None:
        return None, None
    match = re.fullmatch(r"\s*(\d{1,3})(?:\s*\+\s*(\d{1,2}))?'?\s*", value)
    if match is None:
        return None, None
    minute = int(match.group(1))
    added = int(match.group(2)) if match.group(2) is not None else None
    if minute > 180 or (added is not None and added > 30):
        return None, None
    return minute, added


def _live_clock(value: Any) -> tuple[str | None, int | None, int | None]:
    if not isinstance(value, Mapping):
        return None, None, None
    short = value.get("short")
    provider_clock = short if isinstance(short, str) and len(short) <= 20 else None
    minute, added_time = _clock_parts(provider_clock)
    if minute is not None:
        return provider_clock, minute, added_time

    # FotMob may put a phase label such as HT in ``short`` while retaining the
    # numeric provider clock in ``long``. Use only that reported clock; never
    # infer a minute from kickoff time or local elapsed time.
    long_clock = value.get("long")
    if not isinstance(long_clock, str):
        return provider_clock, None, None
    match = re.fullmatch(
        r"\s*(\d{1,3})(?::\d{1,2})?(?:\s*\+\s*(\d{1,2})(?::\d{1,2})?)?'?\s*",
        long_clock,
    )
    if match is None:
        return provider_clock, None, None
    minute = int(match.group(1))
    added_time = int(match.group(2)) if match.group(2) is not None else None
    if minute > 180 or (added_time is not None and added_time > 30):
        return provider_clock, None, None
    return provider_clock, minute, added_time


def _period(status: Mapping[str, Any], provider_status: str | None) -> str | None:
    for key in ("period", "currentPeriod"):
        value = status.get(key)
        if isinstance(value, str) and value.strip():
            return value[:40]
    if provider_status in {"HT", "FT"}:
        return provider_status
    return None


def _known_kickoff(kickoff: datetime, status: Mapping[str, Any]) -> datetime:
    """Keep a kickoff whose time FotMob has not set date-only.

    FotMob stamps an unset time as 00:00 UTC. Match pages flag it (``matchDateTbd``);
    league pages do not, so the page reader marks such rows ``kickoffTimeUnconfirmed``
    until a match page decides. Those rows use the repository's 23:59:59.999999
    date-only stamp; an explicit ``matchDateTbd: false`` keeps the time.
    """
    flag = status.get("matchDateTbd")
    if flag is False:
        return kickoff
    if flag is True or status.get("kickoffTimeUnconfirmed") is True:
        return datetime.combine(kickoff.date(), time.max, UTC)
    return kickoff


def _unconfirmed_midnight(status: Mapping[str, Any]) -> bool:
    kickoff = _optional_datetime(status.get("utcTime"))
    return (
        kickoff is not None
        and (kickoff.hour, kickoff.minute, kickoff.second, kickoff.microsecond) == (0, 0, 0, 0)
        and not status.get("started")
        and not status.get("finished")
        and "matchDateTbd" not in status
    )


def _mark_unconfirmed_kickoffs(rows: list[Any]) -> list[Any]:
    """League pages omit ``matchDateTbd``; an unplayed midnight row may be a placeholder."""
    marked = []
    for row in rows:
        status = row.get("status") if isinstance(row, Mapping) else None
        if isinstance(status, Mapping) and _unconfirmed_midnight(status):
            row = {**row, "status": {**status, "kickoffTimeUnconfirmed": True}}
        marked.append(row)
    return marked


def _page_props(raw: bytes, path: str) -> Mapping[str, Any]:
    """The server-rendered Next.js state; any other shape is a layout change."""
    try:
        page = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise FotmobPayloadError("FotMob page was not UTF-8") from error
    match = _NEXT_DATA.search(page)
    if match is None:
        raise FotmobPayloadError(f"FotMob page layout changed: no embedded data at {path}")
    try:
        props = json.loads(match.group(1))["props"]["pageProps"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise FotmobPayloadError(f"FotMob page layout changed: no state at {path}") from error
    if not isinstance(props, Mapping):
        raise FotmobPayloadError(f"FotMob page layout changed: pageProps at {path}")
    return cast(Mapping[str, Any], props)


def _optional_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else None


def _cache_max_age(value: str | None) -> int | None:
    if value is None:
        return None
    match = re.search(r"(?:^|,)\s*(?:s-maxage|max-age)=(\d+)", value, re.IGNORECASE)
    if match is None:
        return None
    return min(int(match.group(1)), 86_400)


def _json_content_type(value: str) -> bool:
    return value in {"application/json", "text/json"} or value.endswith("+json")


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FotmobPayloadError(f"missing {label} object")
    return cast(Mapping[str, Any], value)


def _provider_id(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise FotmobPayloadError("invalid FotMob numeric identifier")
    text = str(value)
    if not _ID_PATTERN.fullmatch(text):
        raise FotmobPayloadError("invalid FotMob numeric identifier")
    return text


def _team_name(team: Mapping[str, Any]) -> str:
    value = team.get("name")
    if not isinstance(value, str) or not value.strip():
        raise FotmobPayloadError("team name is missing")
    return value


def _score(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise FotmobPayloadError("invalid match score")
    return value


def _parse_sitemap_locs(raw: bytes) -> list[str]:
    """Extract <loc> URLs from a FotMob XML sitemap or sitemap index."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as error:
        raise FotmobPayloadError("FotMob sitemap was not valid XML") from error
    locs: list[str] = []
    for elem in root.iter():
        if elem.tag.endswith("loc") and elem.text and elem.text.strip():
            locs.append(elem.text.strip())
    return locs


def _parse_sitemap_league_url(url: str) -> tuple[str, str, str | None] | None:
    """Parse /leagues/<id>/overview/<slug>[?season=<season>] from a sitemap URL."""
    from urllib.parse import parse_qs, urlparse

    parsed = urlparse(url)
    match = re.match(r"^/leagues/(\d{1,20})/[^/]+/([^/?#]+)", parsed.path)
    if match is None:
        return None
    qs = parse_qs(parsed.query)
    season_vals = qs.get("season")
    season = season_vals[0].strip() if season_vals and season_vals[0].strip() else None
    return match.group(1), match.group(2), season


def infer_season_from_league_page(
    data: Mapping[str, Any], kickoff_at: datetime, match_id: str | None = None
) -> str | None:
    """Return the FotMob season label when a cached league page proves it."""
    details = data.get("details")
    fixtures = data.get("fixtures")
    if not isinstance(details, Mapping) or not isinstance(fixtures, Mapping):
        return None
    selected = details.get("selectedSeason")
    if not isinstance(selected, str) or not selected.strip():
        return None
    selected = selected.strip()
    matches = fixtures.get("allMatches")
    if not isinstance(matches, list):
        return None
    if match_id is not None:
        for row in matches:
            if isinstance(row, Mapping) and str(row.get("id")) == match_id:
                return selected
    kickoffs = [
        ko
        for row in matches
        if isinstance(row, Mapping)
        and isinstance(row.get("status"), Mapping)
        and (ko := _optional_datetime(row["status"].get("utcTime"))) is not None
    ]
    if kickoffs and (
        min(kickoffs) - timedelta(days=2) <= kickoff_at <= max(kickoffs) + timedelta(days=2)
    ):
        return selected
    return None


def _dedupe_league_ids(raw_ids: Iterable[str], *, preserve_order: bool) -> list[str]:
    """Normalize and deduplicate FotMob league IDs."""
    if preserve_order:
        return list(dict.fromkeys(_provider_id(value) for value in raw_ids))
    return sorted({_provider_id(value) for value in raw_ids}, key=int)


def _is_rate_or_access_refusal(error: BaseException) -> str | None:
    """Classify errors that must stop further FotMob requests immediately."""
    if isinstance(error, FotmobAccessError):
        return "access_refused"
    message = str(error)
    if "http_status=403" in message:
        return "access_refused"
    if (
        type(error).__name__ == "HistoryDeferred"
        or "http_status=429" in message
        or "PROVIDER_RETRY_AFTER" in message
        or "PROVIDER_BUDGET_EXHAUSTED" in message
    ):
        return "rate_limited"
    return None
