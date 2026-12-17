"""Soccerway public result listings for operational result recovery.

Soccerway is a Livesport service: its pages and list feeds share Flashscore's
format and native IDs, so the two never corroborate each other. Each HTTP
response is kept byte for byte; this module only reads them.

Stage IDs and score keys are the client's own: ``eventStageTranslations`` on
every match page names each stage, and the client constants name ``AT``/``AU``
the full-time (90-minute) result, ``REA``/``REB`` the result after extra time,
``RPA``/``RPB`` the shootout and ``AG``/``AH`` the current result.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

from football.providers.base import ProviderFetchError
from football.providers.native.flashscore import environment_bytes
from football.providers.native.flashscore import feed_cells as _feed_cells
from football.providers.native.reader import native_json
from football.providers.pitchapi import PitchApiFixture
from football.providers.sources.contracts import ProviderPayload
from football.providers.sources.soccerway import DetailFeed, SoccerwayMatchDetail, SoccerwaySource

# The daily listing serves seven calendar offsets on either side of today.
# The source publishes each fixture's own UTC kickoff, including on adjacent dates.
DAY_WINDOW = 7
# Stage ID -> (MatchForge status, score basis, label). Labels are the client's.
STAGES: Mapping[str, tuple[str, str, str]] = {
    "1": ("SCHEDULED", "UNKNOWN", "Not started"),
    "43": ("SCHEDULED", "UNKNOWN", "Delayed"),
    "2": ("LIVE", "UNKNOWN", "Live"),
    "12": ("LIVE", "UNKNOWN", "1st Half"),
    "13": ("LIVE", "UNKNOWN", "2nd Half"),
    "6": ("LIVE", "UNKNOWN", "Extra Time"),
    "7": ("LIVE", "UNKNOWN", "Penalties"),
    "46": ("LIVE", "UNKNOWN", "Break Time"),
    "38": ("HALF_TIME", "UNKNOWN", "Half Time"),
    "3": ("FINISHED", "REGULATION_90", "Full-time"),
    "10": ("FINISHED", "EXTRA_TIME", "After Extra Time"),
    "11": ("FINISHED", "PENALTY_SHOOTOUT", "After Penalties"),
    "4": ("POSTPONED", "UNKNOWN", "Postponed"),
    "5": ("CANCELLED", "UNKNOWN", "Cancelled"),
    "36": ("INTERRUPTED", "UNKNOWN", "Interrupted"),
    "45": ("INTERRUPTED", "UNKNOWN", "To finish"),
    "37": ("ABANDONED", "UNKNOWN", "Abandoned"),
    "54": ("AWARDED", "UNKNOWN", "Awarded"),
    "9": ("AWARDED", "UNKNOWN", "Walkover"),
}
# "Awaiting updates": the source has not settled the state; nothing is observed.
HELD_STAGES = frozenset({"42"})
_FINAL_SCORE_KEYS = {"3": ("AT", "AU"), "10": ("REA", "REB"), "11": ("RPA", "RPB")}
PAGE_SIZE = 100
# A long-lived results page that embeds the feed header when the home page does not.
SIGNING_ROUTE = "england/premier-league"
_ID = re.compile(r"[A-Za-z0-9]+")


class SoccerwayIncomplete(ProviderFetchError):
    """A competition's result pages did not add up to the count the source states."""


@dataclass(frozen=True, slots=True)
class SoccerwayResponse:
    resource_url: str
    fetched_at: datetime
    sha256: str
    raw: bytes
    content_type: str
    # The feed text this response carries: the raw feed, or a page's embedded feeds.
    feeds: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SoccerwayCompetition:
    """A competition as the listing names it; ``route`` locates its result pages."""

    provider_competition_id: str
    name: str
    country: str | None
    route: str | None


@dataclass(frozen=True, slots=True)
class SoccerwayStandingRow:
    """One team row parsed from a Soccerway standings feed."""

    position: int
    provider_team_id: str
    team_name: str
    played: int
    won: int
    drawn: int
    lost: int
    goals_for: int
    goals_against: int
    goal_difference: int
    points: int


@dataclass(frozen=True, slots=True)
class SoccerwayStandingTable:
    """One group or stage standings table parsed from a Soccerway standings feed."""

    stage_name: str
    group_name: str
    rows: tuple[SoccerwayStandingRow, ...]
    fetched_at: datetime | None = None


def _parse_int_field(fields: Mapping[str, str], key: str) -> int | None:
    raw = fields.get(key, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_goals_pair(raw: str) -> tuple[int, int] | None:
    if ":" not in raw:
        return None
    left, _, right = raw.partition(":")
    try:
        return int(left.strip()), int(right.strip())
    except ValueError:
        return None


def _parse_standing_record(fields: Mapping[str, str]) -> SoccerwayStandingRow | None:
    pos = _parse_int_field(fields, "TR")
    team_id = fields.get("TI", "").strip()
    team_name = fields.get("TN", "").strip()
    played = _parse_int_field(fields, "TM")
    won = _parse_int_field(fields, "TW")
    drawn = _parse_int_field(fields, "TDR")
    lost = _parse_int_field(fields, "TL")
    points = _parse_int_field(fields, "TP")
    goals = _parse_goals_pair(fields.get("TG", ""))
    if (
        pos is None
        or not team_id
        or not team_name
        or played is None
        or won is None
        or drawn is None
        or lost is None
        or points is None
        or goals is None
    ):
        return None
    goals_for, goals_against = goals
    goal_diff = _parse_int_field(fields, "TPF")
    if goal_diff is None:
        goal_diff = goals_for - goals_against
    return SoccerwayStandingRow(
        position=pos,
        provider_team_id=team_id,
        team_name=team_name,
        played=played,
        won=won,
        drawn=drawn,
        lost=lost,
        goals_for=goals_for,
        goals_against=goals_against,
        goal_difference=goal_diff,
        points=points,
    )


def parse_standings_feed(
    feed: str, *, stage_name: str = "", fetched_at: datetime | None = None
) -> list[SoccerwayStandingTable]:
    """Parse a Soccerway ``to_<tid>_<sid>_1`` standings feed into tables."""
    current_group = ""
    grouped: dict[str, list[SoccerwayStandingRow]] = {}
    seen_exact: dict[str, set[SoccerwayStandingRow]] = {}
    for record in feed.split("~"):
        if not record:
            continue
        fields: dict[str, str] = {}
        for part in record.split("¬"):
            if "÷" not in part:
                continue
            key, _, val = part.partition("÷")
            fields[key] = val
        if ("TE" in fields or "TC" in fields) and "TR" not in fields:
            current_group = (fields.get("TE") or fields.get("TC") or "").strip()
            continue
        if "TR" not in fields:
            continue
        row = _parse_standing_record(fields)
        if row is not None:
            group_seen = seen_exact.setdefault(current_group, set())
            if row in group_seen:
                continue
            group_seen.add(row)
            grouped.setdefault(current_group, []).append(row)
    return [
        SoccerwayStandingTable(
            stage_name=stage_name,
            group_name=group_name,
            rows=tuple(rows),
            fetched_at=fetched_at,
        )
        for group_name, rows in grouped.items()
        if rows
    ]


_NON_COMPETITION_PREFIXES = frozenset(
    {"terms-of-use", "terms-of-use-mobile", "privacy-policy", "rankings"}
)
_COMPETITION_ROUTE_PATH = re.compile(
    r"/([a-z0-9-]+/[a-z0-9-]+)(?:/(?:fixtures|results|standings))?/"
)


def _parse_sitemap_locs(raw: bytes) -> tuple[str, list[str]]:
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("Soccerway sitemap contains a document type or entity")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as error:
        raise ValueError("Soccerway sitemap cannot be parsed") from error
    namespaces = (
        "{http://www.sitemaps.org/schemas/sitemap/0.9}",
        "{https://www.sitemaps.org/schemas/sitemap/0.9}",
    )
    namespace = next((ns for ns in namespaces if root.tag.startswith(ns)), None)
    if namespace is None:
        raise ValueError("Soccerway sitemap is not a valid sitemap document")
    kind = root.tag.removeprefix(namespace)
    if kind not in {"urlset", "sitemapindex"}:
        raise ValueError("Soccerway sitemap is not a URL list or sitemap index")
    locs = [loc.text for loc in root.iter(namespace + "loc") if loc.text]
    return kind, locs


class SoccerwayClient:
    """Bounded reads of the daily listing and complete competition result pages."""

    def __init__(
        self,
        source: SoccerwaySource | None = None,
        *,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ) -> None:
        self._source = source or SoccerwaySource()
        self._today = today
        self._signed: ProviderPayload | None = None

    def match_page(self, match_id: str) -> ProviderPayload:
        return self._source.match(match_id)

    def match_detail(self, page: ProviderPayload) -> SoccerwayMatchDetail:
        return self._source.match_detail(page)

    def detail_feed(self, page: ProviderPayload, family: DetailFeed) -> ProviderPayload:
        fetch = {
            "statistics": self._source.statistics,
            "events": self._source.events,
            "lineups": self._source.match_lineups,
            "player_statistics": self._source.player_statistics,
            "summary": self._source.summary,
        }
        return fetch[family](page)

    def detail_resource_key(self, fixture: str, family: DetailFeed) -> str:
        return self._source.detail_resource_key(fixture, family)

    @staticmethod
    def retained_detail(payload: ProviderPayload) -> SoccerwayResponse:
        key = payload.resource_key
        if key.startswith("match/"):
            url = SoccerwaySource.BASE_URL + key + "/"
        elif key.startswith("https://"):
            url = key
        else:
            url = _feed_url(key)
        return _response(url, payload, ())

    def requestable(self, day: date) -> bool:
        return abs((self._today() - day).days) <= DAY_WINDOW

    def matches_by_date(self, day: date) -> SoccerwayResponse:
        offset = (day - self._today()).days
        if abs(offset) > DAY_WINDOW:
            raise ValueError(
                "Soccerway daily listing serves seven calendar days on either side of today"
            )
        key = f"f_1_{offset}_0_en_1"
        payload = self._source.feed(key, self._signature_page())
        return _response(_feed_url(key), payload, (payload.raw.decode("utf-8"),))

    def live_changes(self) -> SoccerwayResponse:
        """Football changes of the last few minutes (``r_1_1``), served uncached.

        Each row names a match and only the facts that changed, with ``AR`` the
        source's own update time. Measured on 23 November 2026, a change stays in
        the feed for about 280 seconds and appears 6-16 seconds after ``AR``.
        """
        payload = self._source.feed("r_1_1", self._signature_page())
        return _response(_feed_url("r_1_1"), payload, (payload.raw.decode("utf-8"),))

    def competition_catalog(self) -> tuple[SoccerwayResponse, set[str]]:
        """Public competition route candidates, before learning their native IDs."""
        page = self._source.competition_catalog()
        kind, locs = _parse_sitemap_locs(page.raw)
        if kind != "urlset":
            raise ValueError("Soccerway sitemap is not a URL list")
        routes: set[str] = set()
        for text in locs:
            parts = urlsplit(text)
            if (parts.scheme, parts.netloc) != ("https", "www.soccerway.com"):
                continue
            matched = _COMPETITION_ROUTE_PATH.fullmatch(parts.path)
            if not matched:
                continue
            route = matched.group(1)
            prefix = route.partition("/")[0]
            if prefix not in _NON_COMPETITION_PREFIXES:
                routes.add(route)
        if not routes:
            raise ValueError("Soccerway sitemap names no competition routes")
        return _response(self._source.BASE_URL + page.resource_key, page, ()), routes

    def sitemap_index_urls(self) -> list[str]:
        """Discover child sitemap URLs from Soccerway's root sitemap.xml."""
        page = self._source.sitemap_index()
        kind, locs = _parse_sitemap_locs(page.raw)
        if kind != "sitemapindex":
            raise ValueError("Soccerway sitemap.xml is not a sitemap index")
        return [
            loc
            for loc in locs
            if urlsplit(loc).scheme == "https" and urlsplit(loc).netloc == "www.soccerway.com"
        ]

    def competition_results(self, route: str) -> list[SoccerwayResponse]:
        """Every result of one competition season, or ``SoccerwayIncomplete``.

        The page embeds the newest results and states how many exist; older ones
        come from the source's own paging feed. Coverage is complete only when the
        distinct results reach the stated count; one page is never a season.
        """
        return self._competition_listing(route, "results", "tr", self._source.results_page(route))

    def competition_fixtures(self, route: str) -> list[SoccerwayResponse]:
        """Every scheduled match from a competition fixture page and its advertised feed."""
        return self._competition_listing(route, "fixtures", "tf", self._source.fixtures_page(route))

    def _competition_listing(
        self, route: str, section: str, family: str, page: ProviderPayload
    ) -> list[SoccerwayResponse]:
        self._signed = page
        text = page.raw.decode("utf-8")
        embedded = _embedded_feed(text, section)
        expected = _stated_count(text, section)
        responses = [_response(f"{self._source.BASE_URL}{page.resource_key}/", page, (embedded,))]
        seen = set(_match_ids(embedded))
        if expected is None:
            raise SoccerwayIncomplete(f"Soccerway {section} page {route} states no event count")
        if not seen and expected == 0:
            return responses
        header = _header(embedded)
        if len(seen) == expected:
            return responses
        season = _season_id(text)
        for number in range(1, expected // PAGE_SIZE + 3):
            if len(seen) >= expected:
                break
            key = f"{family}_1_{header['ZB']}_{header['ZEE']}_{season}_{number}_0_en_1"
            payload = self._source.feed(key, page)
            feed = payload.raw.decode("utf-8")
            added = set(_match_ids(feed)) - seen
            if not added:
                break
            seen |= added
            responses.append(_response(_feed_url(key), payload, (feed,)))
        if len(seen) != expected:
            raise SoccerwayIncomplete(
                f"Soccerway {route} returned {len(seen)} of {expected} stated {section}"
            )
        return responses

    def archive_routes(self, route: str) -> dict[str, str]:
        """Season label -> archived results route, from the competition's own page."""
        # The page competition_results just read carries the archive; reuse it.
        if self._signed is None or self._signed.resource_key not in {
            f"{route}/results",
            f"{route}/fixtures",
        }:
            page = self._source.results_page(route)
            self._signed = page
        text = self._signed.raw.decode("utf-8")
        archives = list(re.finditer(r"var\s+league_archive_data\s*=\s*", text))
        if len(archives) != 1:
            return {}
        value, _ = json.JSONDecoder().raw_decode(text, archives[0].end())
        routes: dict[str, str] = {}
        for season in value.get("seasons", []) if isinstance(value, dict) else []:
            url = str(season.get("url") or "").strip("/")
            label = re.search(r"(\d{4}(?:/\d{4})?)$", str(season.get("name") or ""))
            if label and re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+", url):
                routes[label[1]] = url
        return routes

    def standings(self, route: str) -> list[SoccerwayStandingTable]:
        """Current standings tables for all table-bearing stages of ``route``."""
        page = self._source.standings_page(route)
        env = native_json(environment_bytes(page.raw))
        if not isinstance(env, dict):
            return []
        stats2 = env.get("stats2_config")
        if not isinstance(stats2, dict):
            return []
        tournament_id = str(stats2.get("tournament") or "").strip()
        default_stage_id = str(stats2.get("tournamentStage") or "").strip()
        if not tournament_id:
            return []

        raw_stages = (
            env.get("stages_group", {}).get("stages", [])
            if isinstance(env.get("stages_group"), dict)
            else []
        )
        table_stages: list[tuple[str, str]] = [
            (str(st.get("id") or "").strip(), str(st.get("name") or "").strip())
            for st in raw_stages
            if isinstance(st, dict) and st.get("statsType") == "table" and st.get("id")
        ]
        if not table_stages and default_stage_id:
            table_stages = [(default_stage_id, "")]

        name_counts: dict[str, int] = {}
        for _, stage_name in table_stages:
            key = stage_name.strip().lower()
            name_counts[key] = name_counts.get(key, 0) + 1

        tables: list[SoccerwayStandingTable] = []
        for stage_id, stage_name in table_stages:
            effective_stage = stage_name
            if name_counts.get(stage_name.strip().lower(), 0) > 1:
                effective_stage = f"{stage_name} ({stage_id})" if stage_name else stage_id
            feed_payload = self._source.standings_feed(tournament_id, stage_id, page)
            feed_text = feed_payload.raw.decode("utf-8", errors="replace")
            tables.extend(
                parse_standings_feed(
                    feed_text, stage_name=effective_stage, fetched_at=feed_payload.acquired_at
                )
            )
        return tables

    def _signature_page(self) -> ProviderPayload:
        """A retained page that carries the public feed header.

        Since 23 November 2026 the home page loads its configuration from a
        script instead of embedding it, so a page without the header gives way to
        a competition results page, which still embeds it.
        """
        if self._signed is None:
            home = self._source.home_page()
            try:
                self._source.feed_signature(home)
            except ValueError:
                home = self._source.results_page(SIGNING_ROUTE)
            self._signed = home
        return self._signed


def _response(url: str, payload: ProviderPayload, feeds: tuple[str, ...]) -> SoccerwayResponse:
    return SoccerwayResponse(
        resource_url=url,
        fetched_at=payload.acquired_at,
        sha256=hashlib.sha256(payload.raw).hexdigest(),
        raw=payload.raw,
        content_type=payload.media_type or "text/plain",
        feeds=feeds,
    )


def _feed_url(key: str) -> str:
    return f"https://global.flashscore.ninja/{SoccerwaySource.PROJECT_ID}/x/feed/{key}"


def _embedded_feed(page: str, name: str) -> str:
    pattern = r"cjs\.initialFeeds\[(['\"])" + name + r"\1\]\s*=\s*\{\s*data:\s*`([^`]*)`"
    matches = re.findall(pattern, page)
    if len(matches) != 1 or "${" in matches[0][1]:
        raise ValueError("Soccerway page feed is absent, ambiguous or interpolated")
    return str(matches[0][1])


def embedded_soccerway_schedule(raw: bytes) -> tuple[str, bool] | None:
    """Read the schedule embedded in a retained page and check its advertised count."""
    try:
        page = raw.decode("utf-8")
        feed = _embedded_feed(page, "fixtures")
        expected = _stated_count(page, "fixtures")
        count = len(set(_match_ids(feed)))
        if count:
            _header(feed)
    except ValueError:
        return None
    if expected is None or count > expected:
        return None
    return feed, count == expected


def _cells(feed: str) -> list[list[tuple[str, str]]]:
    # A results page's embedded feed closes with an empty record ("¬~~").
    return _feed_cells(feed.removesuffix("~"))


def _stated_count(page: str, section: str) -> int | None:
    """The event count stated beside the embedded feed."""
    pattern = r"cjs\.initialFeeds\[(['\"])" + section + r"\1\]\s*=\s*\{\s*data:\s*`[^`]*`\s*,"
    pattern += r"\s*allEventsCount:\s*(\d+)\s*,"
    counts = re.findall(pattern, page)
    return int(counts[0][1]) if len(counts) == 1 else None


def _season_id(page: str) -> str:
    seasons = set(re.findall(r"\bseasonId:\s*(\d+)\s*,", page))
    if len(seasons) != 1:
        raise ValueError("Soccerway results page has no single season ID")
    return str(seasons.pop())


def _header(feed: str) -> dict[str, str]:
    headers = [dict(block) for block in _cells(feed) if block[0][0] == "ZA"]
    if len({(h.get("ZEE"), h.get("ZB")) for h in headers}) != 1:
        raise ValueError("Soccerway results feed must name exactly one competition")
    header = headers[0]
    if _ID.fullmatch(header.get("ZEE", "")) is None or not header.get("ZB", "").isdigit():
        raise ValueError("Soccerway competition header lacks native IDs")
    return header


def _match_ids(feed: str) -> Iterable[str]:
    for block in _cells(feed):
        if block[0][0] == "AA":
            yield block[0][1]


def response_competitions(response: SoccerwayResponse) -> list[SoccerwayCompetition]:
    """Competitions named by the response's league headers, with their routes."""
    found: dict[str, SoccerwayCompetition] = {}
    for feed in response.feeds:
        for block in _cells(feed):
            cells = dict(block)
            if block[0][0] != "ZA" or _ID.fullmatch(cells.get("ZEE", "")) is None:
                continue
            route = cells.get("ZL", "").strip("/")
            found[cells["ZEE"]] = SoccerwayCompetition(
                cells["ZEE"],
                cells["ZA"],
                cells.get("ZY") or None,
                route if re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+", route) else None,
            )
    return list(found.values())


def normalize_soccerway_matches(
    response: SoccerwayResponse,
    rejected: dict[str, str] | None = None,
    *,
    requested_day: date | None = None,
) -> list[PitchApiFixture]:
    """One observation per listed match; unsettled stages are not observed.

    A match whose facts are malformed or contradictory is left out and named in
    ``rejected`` with the reason; it never becomes an observation or a guess.
    """
    rows: dict[str, PitchApiFixture] = {}
    for feed in response.feeds:
        competition: Mapping[str, str] | None = None
        for block in _cells(feed):
            key = block[0][0]
            if key == "ZA":
                competition = dict(block)
                continue
            if key != "AA":
                continue
            if competition is None or _ID.fullmatch(competition.get("ZEE", "")) is None:
                raise ValueError("Soccerway match precedes its competition header")
            try:
                row = _match(
                    dict(_first_cells(block)),
                    competition,
                    response.fetched_at,
                    requested_day=requested_day,
                )
            except ValueError as error:
                if rejected is None:
                    raise
                rejected[block[0][1]] = str(error)
                continue
            if row is not None:
                previous = rows.get(row.provider_match_id)
                if previous is not None and previous != row:
                    raise ValueError("Soccerway lists one match with conflicting facts")
                rows[row.provider_match_id] = row
    return list(rows.values())


def _first_cells(block: list[tuple[str, str]]) -> Iterable[tuple[str, str]]:
    # A few presentation keys repeat per side (winner flags); facts never do.
    seen: set[str] = set()
    for key, value in block:
        if key in seen:
            if key in _FACTS:
                raise ValueError(f"Soccerway match repeats fact {key}")
            continue
        seen.add(key)
        yield key, value


_FACTS = frozenset(
    {"AA", "AD", "AB", "AC", "AE", "AF", "AR", "PX", "PY", "AG", "AH", "AT", "AU"}
    | {"REA", "REB", "RPA", "RPB"}
)


def _match(
    cells: Mapping[str, str],
    competition: Mapping[str, str],
    observed_at: datetime,
    *,
    requested_day: date | None = None,
) -> PitchApiFixture | None:
    stage = cells.get("AC", "")
    if stage in HELD_STAGES:
        return None
    if stage not in STAGES:
        raise ValueError(f"Soccerway stage {stage!r} is not in the verified stage table")
    status, basis, label = STAGES[stage]
    native = (cells.get("AA", ""), cells.get("PX", ""), cells.get("PY", ""))
    if any(_ID.fullmatch(value) is None for value in native) or native[1] == native[2]:
        raise ValueError("Soccerway match requires distinct native match and team IDs")
    if not cells.get("AE") or not cells.get("AF"):
        raise ValueError("Soccerway match requires both team names")
    kickoff = _kickoff_epoch(cells.get("AD", ""))
    _check_listing_day(kickoff, requested_day)
    home, away = _score(cells, stage) if status == "FINISHED" else (None, None)
    return PitchApiFixture(
        provider_match_id=native[0],
        provider_competition_id=competition["ZEE"],
        provider_home_team_id=native[1],
        provider_away_team_id=native[2],
        home_team_name=cells["AE"],
        away_team_name=cells["AF"],
        kickoff_at=kickoff,
        status=status,
        provider_status=label,
        home_score=home,
        away_score=away,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=observed_at,
        provider_competition_name=competition["ZA"],
        result_score_basis=basis,
    )


def _kickoff_epoch(value: str) -> datetime:
    if not value.isascii() or not value.isdecimal():
        raise ValueError("Soccerway match requires a start epoch")
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except (ValueError, OverflowError, OSError) as error:
        raise ValueError("Soccerway start epoch is out of range") from error


def _check_listing_day(kickoff: datetime, requested_day: date | None) -> None:
    if requested_day is not None and abs((kickoff.date() - requested_day).days) > 1:
        raise ValueError("Soccerway kickoff outside requested UTC date")


def _score(cells: Mapping[str, str], stage: str) -> tuple[int, int]:
    def pair(home: str, away: str) -> tuple[int, int] | None:
        values = (cells.get(home), cells.get(away))
        if values == (None, None):
            return None
        if not all(value is not None and value.isdigit() for value in values):
            raise ValueError(f"Soccerway score {home}/{away} is incomplete")
        return int(values[0] or 0), int(values[1] or 0)

    full_time, extra_time = pair("AT", "AU"), pair("REA", "REB")
    current, shootout = pair("AG", "AH"), pair("RPA", "RPB")
    if stage == "3":
        if full_time is None or current != full_time:
            raise ValueError("Soccerway full-time result is absent or contradicts the current")
        return full_time
    if stage == "10":
        if extra_time is None or current != extra_time:
            raise ValueError("Soccerway extra-time result is absent or contradicts the current")
        return extra_time
    played = extra_time or full_time
    if played is None or shootout is None or shootout[0] == shootout[1]:
        raise ValueError("Soccerway shootout result requires played and shootout scores")
    return played


@dataclass(slots=True)
class LiveMatch:
    """One match's merged facts: a daily listing's row, then every later change."""

    cells: dict[str, str]
    competition: Mapping[str, str]
    # The newest change applied, by the source's own clock (``AR``); None while
    # only the listing's row is known.
    updated_at: datetime | None = None
    awaiting_final_score: bool = False


def listing_matches(
    response: SoccerwayResponse, *, requested_day: date | None = None
) -> dict[str, LiveMatch]:
    """Every listed match's facts, keyed by native match ID."""
    matches: dict[str, LiveMatch] = {}
    for feed in response.feeds:
        competition: Mapping[str, str] | None = None
        for block in _cells(feed):
            if block[0][0] == "ZA":
                competition = dict(block)
            elif block[0][0] == "AA" and competition is not None:
                facts = dict(_first_cells(block))
                if requested_day is not None:
                    try:
                        _check_listing_day(_kickoff_epoch(facts.get("AD", "")), requested_day)
                    except ValueError:
                        continue
                matches[block[0][1]] = LiveMatch(facts, competition)
    return matches


def apply_live_changes(
    matches: dict[str, LiveMatch],
    response: SoccerwayResponse,
    *,
    unclocked: set[str] | None = None,
) -> dict[str, dict[str, str]]:
    """Merge the change feed into ``matches``; return each changed match's own row.

    A change older than the one already applied is ignored. A match the listings
    do not name cannot be merged and is left out. Apply the response as a unit
    so a rejected row cannot consume an earlier change before it is retained.
    Unclocked rows cannot change the score or confirm an unchanged score if
    they differ from the known result.
    """
    staged: dict[str, LiveMatch] = {}
    uncertain: set[str] = set()
    changed: dict[str, dict[str, str]] = {}
    for row in _live_change_rows(response):
        native_id = row["AA"]
        match = staged.get(native_id) or matches.get(native_id)
        if match is None:
            continue
        stamp = row.get("AR", "")
        if not stamp:
            if any(key in _FACTS and value != match.cells.get(key) for key, value in row.items()):
                uncertain.add(native_id)
            continue
        if not stamp.isascii() or not stamp.isdecimal():
            raise ValueError("Soccerway change has an invalid source timestamp")
        updated = datetime.fromtimestamp(int(stamp), UTC)
        if match.updated_at is not None and (
            updated < match.updated_at
            or (updated == match.updated_at and not _same_clock_progress(match, row))
        ):
            continue
        candidate = replace(match, cells=match.cells.copy())
        _apply_live_delta(candidate, row, updated)
        staged[native_id] = candidate
        changed[native_id] = row
    for native_id in uncertain:
        staged.pop(native_id, None)
        changed.pop(native_id, None)
    matches.update(staged)
    if unclocked is not None:
        unclocked.update(uncertain)
    return changed


def _live_change_rows(response: SoccerwayResponse) -> Iterator[dict[str, str]]:
    for feed in response.feeds:
        for block in _cells(feed):
            if block[0][0] == "AA":
                yield dict(_first_cells(block))


def _apply_live_delta(match: LiveMatch, row: Mapping[str, str], updated: datetime) -> None:
    previous = match.cells.get("AC")
    stage = row.get("AC", previous)
    match.awaiting_final_score = (
        stage in _FINAL_SCORE_KEYS
        and (match.awaiting_final_score or stage != previous)
        and not _complete_final_delta(match, row, stage)
    )
    match.cells.update(row)
    match.updated_at = updated


def _live_score(cells: Mapping[str, str], home: str, away: str) -> tuple[int, int] | None:
    x, y = cells.get(home, ""), cells.get(away, "")
    return (int(x), int(y)) if x.isdigit() and y.isdigit() else None


def _complete_live_score(cells: Mapping[str, str]) -> tuple[int, int] | None:
    score = _live_score(cells, "AG", "AH")
    return score if score == _live_score(cells, "AT", "AU") else None


def _same_clock_progress(match: LiveMatch, delta: Mapping[str, str]) -> bool:
    stage = match.cells.get("AC", "")
    if delta.get("AC", stage) != stage:
        return False
    if any(key in delta and delta[key] != match.cells.get(key) for key in ("AD", "PX", "PY")):
        return False
    if stage in _FINAL_SCORE_KEYS:
        return match.awaiting_final_score and _complete_final_delta(match, delta, stage)
    if STAGES.get(stage, ("", "", ""))[0] != "LIVE":
        return False
    previous = _live_score(match.cells, "AG", "AH")
    incoming = _complete_live_score(delta)
    return (
        previous is not None
        and incoming is not None
        and incoming != previous
        and incoming[0] >= previous[0]
        and incoming[1] >= previous[1]
    )


def _complete_final_delta(match: LiveMatch, delta: Mapping[str, str], stage: str | None) -> bool:
    keys = _FINAL_SCORE_KEYS.get(stage or "")
    if keys is None or _live_score(delta, *keys) is None:
        return False
    try:
        _score({**match.cells, **delta}, stage or "")
    except ValueError:
        return False
    return True


def live_observation(
    match: LiveMatch, observed_at: datetime, change: Mapping[str, str] | None
) -> PitchApiFixture | None:
    """The match as an observation, or None when its facts are not yet settled.

    In-play rows carry the current score (``AG``/``AH``). A final is observed only
    when the change that finished the match itself states the final score; the
    source sends the stage first and the score seconds later, so a merged stage
    with an older score never declares a result. ``source_updated_at`` is the
    source's clock only for a match the change feed has touched.
    """
    cells = match.cells
    stage = cells.get("AC", "")
    final_keys = _FINAL_SCORE_KEYS.get(stage)
    if final_keys is not None and change is not None and _live_score(change, *final_keys) is None:
        return None
    row = _match(cells, match.competition, observed_at)
    if row is None:
        return None
    if row.status in {"LIVE", "HALF_TIME"}:
        score = _live_score(cells, "AG", "AH")
        if score is not None:
            row = replace(
                row,
                home_score=score[0],
                away_score=score[1],
                live_score_pairs_agree=change is not None and _complete_live_score(change) == score,
            )
    return replace(row, source_updated_at=match.updated_at)


def payload_identifiers(payload: bytes) -> dict[str, set[str]]:
    """Native competition and team IDs present in a retained Soccerway response."""
    text = payload.decode("utf-8")
    feeds = (
        [
            _embedded_feed(text, name)
            for name in ("results", "fixtures")
            if f"initialFeeds['{name}']" in text or f'initialFeeds["{name}"]' in text
        ]
        if "cjs.initialFeeds" in text
        else [text]
    )
    identifiers: dict[str, set[str]] = {"competition": set(), "team": set()}
    for feed in feeds:
        for block in _cells(feed):
            cells: dict[str, Any] = dict(block)
            if block[0][0] == "ZA" and _ID.fullmatch(cells.get("ZEE", "")):
                identifiers["competition"].add(cells["ZEE"])
            if block[0][0] == "AA":
                identifiers["team"].update(
                    value for value in (cells.get("PX"), cells.get("PY")) if value
                )
    return identifiers
