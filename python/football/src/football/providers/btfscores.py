"""BTFScores public livescores, fixture schedule, and match-detail client."""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from time import monotonic
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

from football.product.external_prediction_sources import (
    Element,
    _has_class,
    _text,
    _tree,
    _walk,
)
from football.providers.base import ProviderFetchError

BTFSCORES_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "SUPPORTED": (
        "LIVE_SCORES",
        "FINAL_RESULTS",
        "TIMED_EVENTS",
        "FIXTURE_DISCOVERY",
    ),
    "UNSUPPORTED": (
        "LINEUPS",
        "IN_MATCH_STATS",
        "ASSISTS",
        "ET_PEN_BREAKDOWN",
    ),
}

_BASE_URL = "https://www.btfscores.com"
_USER_AGENT = "MatchForgeProviderSync"
_TIMEOUT_SECONDS = 10.0
_CONNECT_TIMEOUT_SECONDS = 3.0
_LEAGUE_ROW_RE = re.compile(r"^l(\d+)$")
_MATCH_ROW_RE = re.compile(r"^m(\d+)$")
_MINUTE_LINE_RE = re.compile(r"^(\d{1,3})(?:\+(\d+))?['´’]\s*(.+)$")


def _ipv4_first_addresses(host: str, port: int) -> tuple[tuple[int, str], ...]:
    """Order IPv4 addresses before IPv6 so hosts without IPv6 routes do not stall."""
    raw = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ipv4: list[tuple[int, str]] = []
    ipv6: list[tuple[int, str]] = []
    seen: set[str] = set()
    for family, _socktype, _proto, _canon, sockaddr in raw:
        addr = str(sockaddr[0])
        if addr in seen:
            continue
        seen.add(addr)
        if family == socket.AF_INET:
            ipv4.append((family, addr))
        elif family == socket.AF_INET6:
            ipv6.append((family, addr))
    return tuple(ipv4 + ipv6)


def _connect_ipv4_first(host: str, port: int, timeout: float) -> socket.socket:
    addresses = _ipv4_first_addresses(host, port)
    if not addresses:
        raise OSError(f"No addresses resolved for {host}:{port}")
    failure: OSError = TimeoutError(f"Connection deadline expired for {host}:{port}")
    deadline = monotonic() + timeout
    for _family, addr in addresses:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            sock = socket.create_connection((addr, port), min(_CONNECT_TIMEOUT_SECONDS, remaining))
            sock.settimeout(timeout)
            return sock
        except OSError as error:
            failure = error
    raise failure


class _IPv4FirstHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that prefers IPv4 addresses before IPv6."""

    def connect(self) -> None:
        assert self.host is not None
        sock = _connect_ipv4_first(self.host, self.port, float(self.timeout or _TIMEOUT_SECONDS))
        context = ssl.create_default_context()
        try:
            self.sock = context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


class _IPv4FirstHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that prefers IPv4 addresses before IPv6."""

    def connect(self) -> None:
        assert self.host is not None
        self.sock = _connect_ipv4_first(
            self.host, self.port, float(self.timeout or _TIMEOUT_SECONDS)
        )


def _fetch_ipv4_first(
    url: str, headers: dict[str, str], timeout: float
) -> tuple[int, bytes]:
    parsed = urlsplit(url)
    host = parsed.hostname
    if not host:
        raise ValueError(f"Invalid BTFScores URL: {url}")
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    if parsed.scheme == "https":
        conn: http.client.HTTPConnection = _IPv4FirstHTTPSConnection(
            host, parsed.port or 443, timeout=timeout
        )
    elif parsed.scheme == "http":
        conn = _IPv4FirstHTTPConnection(host, parsed.port or 80, timeout=timeout)
    else:
        raise ValueError(f"Unsupported BTFScores URL scheme: {parsed.scheme}")
    try:
        conn.request("GET", target, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status >= 400:
            raise HTTPError(url, resp.status, resp.reason, resp.headers, None)
        return int(resp.status), raw
    finally:
        conn.close()


class _RequestBudgetProtocol(Protocol):
    def before_request(self) -> None: ...
    def record_http_error(self, error: HTTPError) -> None: ...


class BTFScoresRefusedError(ProviderFetchError):
    """Raised when BTFScores refuses automated access (401/403/429)."""


@dataclass(frozen=True, slots=True)
class BTFScoresResponse:
    url: str
    path: str
    status: int
    content_type: str
    raw: bytes
    sha256: str
    fetched_at: datetime

    @property
    def observed_at(self) -> datetime:
        return self.fetched_at


@dataclass(frozen=True, slots=True)
class BTFScoresRow:
    provider_match_id: str
    league_id: str
    country: str
    league_name: str
    kickoff_text: str
    status_text: str
    home_team: str
    away_team: str
    score_text: str
    halftime_score_text: str


@dataclass(frozen=True, slots=True)
class BTFScoresEvent:
    minute: int
    added_time: int | None
    player_name: str
    half: str | None = None


@dataclass(frozen=True, slots=True)
class BTFScoresMatchDetail:
    provider_match_id: str
    first_half_score: str | None
    second_half_score: str | None
    events: tuple[BTFScoresEvent, ...]
    has_detail: bool


class BTFScoresClient:
    """Bounded HTTP client for BTFScores schedule, live delta, and match-detail endpoints."""

    def __init__(
        self,
        *,
        base_url: str = _BASE_URL,
        timeout: float = _TIMEOUT_SECONDS,
        opener: Callable[[Request, float], tuple[int, bytes]] | None = None,
        budget: _RequestBudgetProtocol | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._opener = opener
        self._budget = budget

    def _get(self, path: str, *, xhr: bool = True) -> BTFScoresResponse:
        url = f"{self.base_url}{path}"
        headers = {
            "User-Agent": _USER_AGENT,
            "Referer": f"{self.base_url}/",
            "Accept-Encoding": "identity",
        }
        if xhr:
            headers["X-Requested-With"] = "XMLHttpRequest"
        req = Request(url, headers=headers)
        if self._budget is not None:
            self._budget.before_request()
        observed_at = datetime.now(UTC)
        try:
            if self._opener is not None:
                status, raw = self._opener(req, self.timeout)
            else:
                status, raw = _fetch_ipv4_first(url, headers, self.timeout)
        except HTTPError as error:
            if self._budget is not None:
                self._budget.record_http_error(error)
            if error.code in {401, 403, 429}:
                raise BTFScoresRefusedError(
                    f"BTFScores refused access ({error.code}) for {url}"
                ) from error
            raise ProviderFetchError(f"BTFScores HTTP {error.code} for {url}") from error
        except (URLError, http.client.HTTPException, TimeoutError, OSError) as error:
            raise ProviderFetchError(f"BTFScores transport failure for {url}: {error}") from error
        return BTFScoresResponse(
            url=url,
            path=path,
            status=status,
            content_type="application/json" if "soccer-5.php" in path else "text/html",
            raw=raw,
            sha256=hashlib.sha256(raw).hexdigest(),
            fetched_at=observed_at,
        )

    def fetch_day(self, day: date) -> BTFScoresResponse:
        query = urlencode({"timezone": "UTC", "date": day.isoformat(), "sort": "Sort league"})
        return self._get(f"/classes/sports/soccer-0.php?{query}")

    def fetch_live_delta(self, day: date, since_ts: int) -> BTFScoresResponse:
        query = urlencode(
            {
                "timezone": "UTC",
                "date": day.isoformat(),
                "sort": "Sort league",
                "type": "0",
                "last": str(since_ts),
            }
        )
        return self._get(f"/classes/sports/soccer-5.php?{query}")

    def fetch_match_detail(self, match_id: str) -> BTFScoresResponse:
        clean_id = match_id.lstrip("m")
        return self._get(f"/match/soccer.php?m=m{clean_id}", xhr=False)


def _split_country_league(raw_title: str) -> tuple[str, str]:
    cleaned = " ".join(raw_title.split())
    if ":" in cleaned:
        country, league = cleaned.split(":", 1)
        return country.strip() or "World", league.strip() or cleaned
    return "World", cleaned or "Unknown"


def _extract_league_header(tr: Element) -> tuple[str, str, str] | None:
    row_id = tr.attrs.get("id") or ""
    match = _LEAGUE_ROW_RE.fullmatch(row_id)
    if not match:
        return None
    league_id = match[1]
    title = ""
    for child in _walk(tr):
        if child.tag == "span" and child.attrs.get("title"):
            title = child.attrs["title"]
            break
    if not title:
        title = _text(tr)
    country, league_name = _split_country_league(title)
    return league_id, country, league_name


def _extract_match_row(
    tr: Element,
    *,
    match_id: str,
    kickoff_text: str,
    league_id: str,
    country: str,
    league_name: str,
) -> BTFScoresRow | None:
    cells = [child for child in tr.children if child.tag == "td"]
    if len(cells) < 6:
        return None
    status_text = _text(cells[1])
    home_team = _text(cells[2])
    score_text = _text(cells[3])
    away_team = _text(cells[4])
    ht_text = _text(cells[5])
    if not home_team or not away_team:
        return None
    return BTFScoresRow(
        provider_match_id=match_id,
        league_id=league_id,
        country=country,
        league_name=league_name,
        kickoff_text=kickoff_text,
        status_text=status_text,
        home_team=home_team,
        away_team=away_team,
        score_text=score_text,
        halftime_score_text=ht_text,
    )


def parse_schedule_html(html: str) -> tuple[BTFScoresRow, ...]:
    root = _tree(html)
    rows: list[BTFScoresRow] = []
    current_league = ("0", "World", "Unknown")
    for el in _walk(root):
        if el.tag != "tr":
            continue
        row_id = el.attrs.get("id") or ""
        if league_info := _extract_league_header(el):
            current_league = league_info
            continue
        if match := _MATCH_ROW_RE.fullmatch(row_id):
            kickoff_text = (el.attrs.get("data-ko") or "").strip()
            parsed = _extract_match_row(
                el,
                match_id=match[1],
                kickoff_text=kickoff_text,
                league_id=current_league[0],
                country=current_league[1],
                league_name=current_league[2],
            )
            if parsed is not None:
                rows.append(parsed)
    return tuple(rows)


def parse_live_delta_json(raw_json: str) -> tuple[BTFScoresRow, ...]:
    if not raw_json.strip():
        return ()
    payload = json.loads(raw_json)
    if not isinstance(payload, dict):
        return ()
    rows: list[BTFScoresRow] = []
    for match_id, entry in payload.items():
        if not isinstance(entry, dict):
            continue
        cells_html = entry.get("m")
        if not isinstance(cells_html, str) or not cells_html.strip():
            continue
        ko = str(entry.get("ko") or "").strip()
        league_id = str(entry.get("l") or "0").strip()
        lb_html = str(entry.get("lb") or "")
        country, league_name = _extract_label_country_league(lb_html)
        fragment = _tree(f"<table><tr>{cells_html}</tr></table>")
        tr = next((el for el in _walk(fragment) if el.tag == "tr"), None)
        if tr is None:
            continue
        parsed = _extract_match_row(
            tr,
            match_id=str(match_id).lstrip("m"),
            kickoff_text=ko,
            league_id=league_id,
            country=country,
            league_name=league_name,
        )
        if parsed is not None:
            rows.append(parsed)
    return tuple(rows)


def _extract_label_country_league(lb_html: str) -> tuple[str, str]:
    if not lb_html.strip():
        return "World", "Unknown"
    root = _tree(lb_html)
    for el in _walk(root):
        if el.tag == "span" and el.attrs.get("title"):
            return _split_country_league(el.attrs["title"])
    text = _text(root)
    return _split_country_league(text)


def _detail_lines(root: Element) -> list[str]:
    lines: list[str] = []
    for el in _walk(root):
        if el.tag not in {"tr", "div", "p", "li"}:
            continue
        if el.tag == "div" and _has_class(el, "container"):
            continue
        if line := _text(el):
            lines.append(line)
    return lines


def parse_match_detail_html(match_id: str, html: str) -> BTFScoresMatchDetail:
    root = _tree(html)
    has_detail = "No minute-by-minute detail for this match." not in _text(root)
    first_half: str | None = None
    second_half: str | None = None
    events: list[BTFScoresEvent] = []
    current_half: str | None = None

    for line in _detail_lines(root):
        if "1st Half" in line:
            current_half = "1H"
            if score_m := re.search(r"1st Half\s+(\d+\s*-\s*\d+)", line):
                first_half = score_m[1].replace(" ", "")
        elif "2nd Half" in line:
            current_half = "2H"
            if score_m := re.search(r"2nd Half\s+(\d+\s*-\s*\d+)", line):
                second_half = score_m[1].replace(" ", "")
        if ev_m := _MINUTE_LINE_RE.match(line):
            event = BTFScoresEvent(
                minute=int(ev_m[1]),
                added_time=int(ev_m[2]) if ev_m[2] else None,
                player_name=ev_m[3].strip(),
                half=current_half,
            )
            if event not in events:
                events.append(event)

    return BTFScoresMatchDetail(
        provider_match_id=match_id.lstrip("m"),
        first_half_score=first_half,
        second_half_score=second_half,
        events=tuple(events),
        has_detail=has_detail,
    )
