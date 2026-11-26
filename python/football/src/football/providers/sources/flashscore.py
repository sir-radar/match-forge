"""Bounded public league/match pages and source-verified statistics requests."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import partial
from urllib.error import HTTPError, URLError
from urllib.request import Request

from football.providers.base import (
    HttpResponseTransport,
    HttpResponseV1,
    ProviderFetchError,
    UrllibHttpTransport,
    open_bounded,
    read_bounded,
)
from football.providers.native.flashscore import FlashscoreMatchPage, environment_bytes
from football.providers.native.reader import native_json, native_record
from football.providers.sources.contracts import ProviderPayload

FeedTransport = Callable[[str, Mapping[str, str]], HttpResponseV1]


class FlashscoreSource:
    PROVIDER = "flashscore"
    BASE_URL = "https://www.flashscore.com/"
    LEAGUE_PREFIX = "football/"
    PROJECT_ID = 2

    def __init__(
        self,
        *,
        transport: HttpResponseTransport | None = None,
        request_guard: Callable[[], None] | None = None,
        feed_transport: FeedTransport | None = None,
        http_error_observer: Callable[[HTTPError], None] | None = None,
    ) -> None:
        self._transport = transport or UrllibHttpTransport(
            accept="text/html",
            request_guard=request_guard,
            http_error_observer=http_error_observer,
        )
        self._guard = request_guard if transport is not None else None
        self._request_guard = request_guard
        self._feed_transport = feed_transport or partial(
            _feed_get, http_error_observer=http_error_observer
        )

    def league(self, country_slug: str, competition_slug: str) -> ProviderPayload:
        if any(
            re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", part) is None
            for part in (country_slug, competition_slug)
        ):
            raise ValueError(f"{self.PROVIDER} league requires native country/competition slugs")
        key = f"{self.LEAGUE_PREFIX}{country_slug}/{competition_slug}/results"
        if self._guard is not None:
            self._guard()
        response = self._transport.get_response(
            self.BASE_URL + key + "/", timeout_seconds=30, max_bytes=8 * 1024 * 1024
        )
        return _payload(self.PROVIDER, key, response)

    def match(self, provider_match_id: str) -> ProviderPayload:
        if re.fullmatch(r"[A-Za-z0-9]+", provider_match_id) is None:
            raise ValueError(f"{self.PROVIDER} match requires its native ID")
        key = "match/" + provider_match_id
        if self._guard is not None:
            self._guard()
        response = self._transport.get_response(
            self.BASE_URL + key + "/", timeout_seconds=30, max_bytes=8 * 1024 * 1024
        )
        return _payload(self.PROVIDER, key, response)

    def results_page(self, route: str) -> ProviderPayload:
        """A competition's (or archived season's) public results page, e.g.
        ``england/premier-league`` or ``england/premier-league-2015-2016``."""
        return self._competition_page(route, "results")

    def _competition_page(self, route: str, section: str) -> ProviderPayload:
        if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*/[a-z0-9]+(?:-[a-z0-9]+)*", route) is None:
            raise ValueError(
                f"{self.PROVIDER} {section} page requires a native country/league route"
            )
        key = f"{self.LEAGUE_PREFIX}{route}/{section}"
        if self._guard is not None:
            self._guard()
        response = self._transport.get_response(
            self.BASE_URL + key + "/", timeout_seconds=30, max_bytes=8 * 1024 * 1024
        )
        return _payload(self.PROVIDER, key, response)

    def feed(self, key: str, page: ProviderPayload) -> ProviderPayload:
        """A public list feed signed by ``page``: ``f_`` daily listings, ``tr_`` result
        pages, or ``r_1_1``, the football changes of the last few minutes.

        Only the supported list and live-change families are requested; the
        feed origin and project are verified from the retained page first.
        """
        if (
            re.fullmatch(r"f_1_-?\d_0_en_1|t[rf]_1_\d+_[A-Za-z0-9]+_\d+_\d+_0_en_1|r_1_1", key)
            is None
        ):
            raise ValueError(f"{self.PROVIDER} list feed key is not a supported family")
        signature = self.feed_signature(page)
        if self._request_guard is not None:
            self._request_guard()
        response = self._feed_transport(
            f"https://global.flashscore.ninja/{self.PROJECT_ID}/x/feed/{key}",
            {"x-fsign": signature, "Accept": "text/plain", "Referer": self.BASE_URL},
        )
        return _payload(self.PROVIDER, key, response)

    def feed_signature(self, page: ProviderPayload) -> str:
        """The page's own public feed header, after verifying its origin and project."""
        if page.provider != self.PROVIDER:
            raise ValueError(f"{self.PROVIDER} feed requires its own retained page")
        app = json.loads(environment_bytes(page.raw))["config"]["app"]
        if (
            app["feed_resolver"]["default_url"] != "https://global.flashscore.ninja"
            or app["project"]["id"] != self.PROJECT_ID
        ):
            raise ValueError(f"{self.PROVIDER} page has an unverified feed origin/project")
        signature = app["feed_sign"]
        if not isinstance(signature, str) or not signature or any(c in signature for c in "\r\n"):
            raise ValueError(f"{self.PROVIDER} page has an invalid public feed header")
        return signature

    def home_page(self) -> ProviderPayload:
        """The public home page; it carries the feed header for daily listings."""
        if self._guard is not None:
            self._guard()
        response = self._transport.get_response(
            self.BASE_URL, timeout_seconds=30, max_bytes=8 * 1024 * 1024
        )
        return _payload(self.PROVIDER, "home", response)

    def statistics(self, match_page: ProviderPayload) -> ProviderPayload:
        return self._match_feed(match_page, "st")

    def events(self, match_page: ProviderPayload) -> ProviderPayload:
        return self._match_feed(match_page, "sui")

    def lineups(self, match_page: ProviderPayload) -> ProviderPayload:
        return self._match_feed(match_page, "li")

    def summary(self, match_page: ProviderPayload) -> ProviderPayload:
        return self._match_feed(match_page, "sur")

    def _match_feed(self, match_page: ProviderPayload, suffix: str) -> ProviderPayload:
        scope = re.fullmatch(r"match/([A-Za-z0-9]+)", match_page.resource_key)
        if match_page.provider != self.PROVIDER or scope is None:
            raise ValueError(f"{self.PROVIDER} feed requires its retained native match page")
        page = native_record(FlashscoreMatchPage, native_json(environment_bytes(match_page.raw)))
        app = page["config"]["app"]
        if (page["event_id_c"], page["sport_id"], app["project_type"]["id"]) != (scope[1], 1, 1):
            raise ValueError(f"{self.PROVIDER} match/page or football scope conflicts")
        if (
            app["feed_resolver"]["default_url"] != "https://global.flashscore.ninja"
            or app["project"]["id"] != self.PROJECT_ID
        ):
            raise ValueError(f"{self.PROVIDER} page has an unverified feed origin/project")
        signature = app["feed_sign"]
        if not signature or any(c in signature for c in "\r\n"):
            raise ValueError(f"{self.PROVIDER} page has an invalid public feed header")
        key = "df_" + suffix + "_1_" + scope[1]
        if self._request_guard is not None:
            self._request_guard()
        response = self._feed_transport(
            f"https://global.flashscore.ninja/{app['project']['id']}/x/feed/{key}",
            {"x-fsign": signature, "Accept": "text/plain"},
        )
        return _payload(self.PROVIDER, key, response)


def _payload(provider: str, key: str, response: HttpResponseV1) -> ProviderPayload:
    if not 200 <= response.status < 300:
        raise ProviderFetchError(f"{provider} returned HTTP {response.status}")
    return ProviderPayload(
        provider=provider,
        resource_key=key,
        acquired_at=datetime.now(UTC),
        raw=response.payload,
        media_type=response.content_type,
    )


def _feed_get(
    url: str,
    headers: Mapping[str, str],
    *,
    http_error_observer: Callable[[HTTPError], None] | None = None,
) -> HttpResponseV1:
    request = Request(
        url, headers={**headers, "User-Agent": "football-forecasting/0.1 source-acquisition"}
    )
    try:
        with open_bounded(request, timeout=30) as response:
            raw = read_bounded(response, max_bytes=8 * 1024 * 1024, timeout_seconds=30)
            return HttpResponseV1(
                raw,
                response.status,
                response.headers.get_content_type(),
                response.headers.get("ETag"),
                response.headers.get("Last-Modified"),
            )
    except HTTPError as error:
        try:
            if http_error_observer is not None:
                http_error_observer(error)
        finally:
            error.close()
        raise ProviderFetchError(f"Source feed returned HTTP {error.code}") from error
    except (OSError, URLError) as error:
        raise ProviderFetchError("Source feed request failed") from error
