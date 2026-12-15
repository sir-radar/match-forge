"""SoccerVital public livescores, match result, and timed-event client."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

from football.providers.base import ProviderFetchError


class _RequestBudgetProtocol(Protocol):
    def before_request(self) -> None: ...
    def record_http_error(self, error: HTTPError) -> None: ...

SOCCERVITAL_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "SUPPORTED": (
        "LIVE_SCORES",
        "FINAL_RESULTS",
        "TIMED_EVENTS",
        "FIXTURE_DISCOVERY",
        "HISTORICAL_TEAM_STATS",
    ),
    "UNSUPPORTED": (
        "LINEUPS",
        "IN_MATCH_STATS",
        "ASSISTS",
        "ET_PEN_BREAKDOWN",
    ),
}

_BASE_URL = "https://www.soccervital.com"
_USER_AGENT = "MatchForgeProviderSync"
_TIMEOUT_SECONDS = 8.0
_SCORE_RE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")
_TIME_RE = re.compile(r"^(?:[01]?\d|2[0-3]):[0-5]\d$")
_LIVE_MIN_RE = re.compile(r"^(\d+)(?:\+(\d+))?[´'’]?$")
_INLINE_MIN_RE = re.compile(r"^(\d+)(?:\+(\d+))?[´'’]\s*(.*)$")
_DETAIL_ID_RE = re.compile(r"-m([A-Za-z0-9_-]+)$")
_PREDICTION_ID_RE = re.compile(r"-([A-Za-z0-9_]+)\.html$")
_STATIC_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_SUB_RE = re.compile(r"^(.+?)\s+for\s+(.+?)$", re.IGNORECASE)
_LOADSCORE_RE = re.compile(r"loadscorenew\.php\?([^\"'\s<>]+)", re.IGNORECASE)
_LOADSCORE_TEAM_RE = re.compile(
    r"loadscorenew\.php\?[^\"'<>\n]*?\bteam=([A-Za-z0-9_-]+)", re.IGNORECASE
)
_VAR1_RE = re.compile(r"""var\s+(?:var1|static_id)\s*=\s*["']([A-Za-z0-9_-]+)["']""", re.IGNORECASE)
_PAST_DAYS = -30
_FUTURE_DAYS = 2


class SoccervitalRefusedError(ProviderFetchError):
    """The site refused access (401, 403 or 429); the run stops instead of retrying."""


HttpFetch = Callable[[str, bytes | None], tuple[bytes, str]]


@dataclass(frozen=True, slots=True)
class SoccervitalResponse:
    resource_url: str
    fetched_at: datetime
    sha256: str
    raw: bytes
    content_type: str


@dataclass(frozen=True, slots=True)
class SoccervitalLivescoreRow:
    provider_match_id: str
    competition: str
    country: str | None
    home_team: str
    away_team: str
    status_text: str
    home_score: int | None
    away_score: int | None
    detail_url: str | None
    home_team_id: str | None = None


@dataclass(frozen=True, slots=True)
class SoccervitalEvent:
    minute: int
    added_minutes: int | None
    event_type: str
    side: str
    player: str
    secondary_player: str | None
    raw_icon: str
    ordinal: int
    own_goal: bool = False
    penalty: bool = False
    missed_penalty: bool = False
    period: str | None = None


def _default_http_fetch(
    url: str, body: bytes | None = None, extra_headers: dict[str, str] | None = None
) -> tuple[bytes, str]:
    method = "POST" if body is not None else "GET"
    headers = {"User-Agent": _USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "text/html; charset=utf-8")
            return raw, ctype
    except HTTPError as exc:
        if exc.code in {401, 403, 429}:
            raise SoccervitalRefusedError(f"SoccerVital refused {url}: HTTP {exc.code}") from exc
        raise ProviderFetchError(f"SoccerVital fetch failed for {url}: {exc}") from exc
    except (URLError, OSError) as exc:
        raise ProviderFetchError(f"SoccerVital fetch failed for {url}: {exc}") from exc


class SoccervitalClient:
    """Bounded HTTP client for verified SoccerVital football data endpoints."""

    def __init__(
        self,
        fetcher: HttpFetch | None = None,
        base_url: str = _BASE_URL,
        *,
        request_budget: _RequestBudgetProtocol | None = None,
    ) -> None:
        self._fetch = fetcher or _default_http_fetch
        self._base_url = base_url.rstrip("/")
        self._request_budget = request_budget

    def fetch_livescores(self, *, live_only: bool = False) -> SoccervitalResponse:
        path = "/livescores/live" if live_only else "/livescores/"
        return self._get(f"{self._base_url}{path}")

    def fetch_schedule_by_date(
        self, target_date: date, *, today: date | None = None
    ) -> SoccervitalResponse:
        ref = today or datetime.now(UTC).date()
        offset = (target_date - ref).days
        if offset < _PAST_DAYS or offset > _FUTURE_DAYS:
            raise ValueError(
                f"SoccerVital date {target_date.isoformat()} outside supported window "
                f"({_PAST_DAYS}..+{_FUTURE_DAYS} days)"
            )
        if target_date == ref:
            return self._get(f"{self._base_url}/")
        return self._get(f"{self._base_url}/soccer-games/?date={target_date.strftime('%d-%m-%Y')}")

    def fetch_match_page(self, detail_url: str) -> SoccervitalResponse:
        resolved = urljoin(f"{self._base_url}/", detail_url)
        base_parts = urlsplit(self._base_url)
        target_parts = urlsplit(resolved)
        if (target_parts.scheme, target_parts.netloc.lower()) != (
            base_parts.scheme,
            base_parts.netloc.lower(),
        ):
            raise ValueError("Invalid SoccerVital detail_url host")
        return self._get(resolved)

    def fetch_live_scores_delta(self) -> tuple[dict[str, str], ...]:
        url = f"{self._base_url}/scoresgo"
        raw, _ = self._perform_fetch(url, b"")
        return parse_scoresgo_json(raw.decode("utf-8", errors="replace"))

    def fetch_match_result(
        self, static_id: str, *, referer: str | None = None
    ) -> SoccervitalResponse:
        if not _STATIC_ID_RE.fullmatch(static_id):
            raise ValueError("Invalid SoccerVital static_id")
        query = urlencode({"static_id": static_id})
        return self._get(
            f"{self._base_url}/loadresultnew.php?{query}",
            extra_headers={
                "Referer": referer or f"{self._base_url}/livescores/",
                "X-Requested-With": "XMLHttpRequest",
            },
        )

    def fetch_match_events(
        self, static_id: str, home_team_id: str, *, referer: str | None = None
    ) -> SoccervitalResponse:
        if not _STATIC_ID_RE.fullmatch(static_id) or not _STATIC_ID_RE.fullmatch(home_team_id):
            raise ValueError("Invalid SoccerVital static_id or home_team_id")
        query = urlencode({"team": home_team_id, "static_id": static_id})
        return self._get(
            f"{self._base_url}/loadscorenew.php?{query}",
            extra_headers={
                "Referer": referer or f"{self._base_url}/livescores/",
                "X-Requested-With": "XMLHttpRequest",
            },
        )

    def _perform_fetch(
        self, url: str, body: bytes | None = None, extra_headers: dict[str, str] | None = None
    ) -> tuple[bytes, str]:
        if self._request_budget is not None:
            self._request_budget.before_request()
        try:
            if self._fetch is _default_http_fetch and extra_headers:
                return _default_http_fetch(url, body, extra_headers=extra_headers)
            return self._fetch(url, body)
        except SoccervitalRefusedError as exc:
            cause = exc.__cause__
            if (
                self._request_budget is not None
                and isinstance(cause, HTTPError)
                and cause.code == 429
            ):
                self._request_budget.record_http_error(cause)
            raise

    def _get(self, url: str, *, extra_headers: dict[str, str] | None = None) -> SoccervitalResponse:
        raw, content_type = self._perform_fetch(url, None, extra_headers=extra_headers)
        return SoccervitalResponse(
            resource_url=url,
            fetched_at=datetime.now(UTC),
            sha256=hashlib.sha256(raw).hexdigest(),
            raw=raw,
            content_type=content_type,
        )


@dataclass(slots=True)
class _Node:
    tag: str
    attrs: dict[str, str]
    children: list[_Node]
    data: list[str]


class _HTMLTree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {}, [], [])
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, {k: v or "" for k, v in attrs}, [], [])
        self.stack[-1].children.append(node)
        if tag not in {"area", "base", "br", "embed", "hr", "img", "input", "link", "meta"}:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if self.stack[-1].tag == tag:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == tag:
                del self.stack[idx:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].data.append(data)


def _parse_tree(html: str) -> _Node:
    parser = _HTMLTree()
    parser.feed(html)
    parser.close()
    return parser.root


def _walk(node: _Node) -> Iterator[_Node]:
    for child in node.children:
        yield child
        yield from _walk(child)


def _node_text(node: _Node) -> str:
    parts = list(node.data)
    for child in node.children:
        parts.append(_node_text(child))
    return " ".join(" ".join(parts).replace("\xa0", " ").split())


def _has_class(node: _Node, name: str) -> bool:
    return name in node.attrs.get("class", "").split()


def parse_scoresgo_json(body: str) -> tuple[dict[str, str], ...]:
    """Parse POST /scoresgo JSON delta rows; a started match's value is an HTML fragment."""
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise ProviderFetchError("Malformed SoccerVital /scoresgo JSON") from exc
    if not isinstance(payload, list):
        raise ProviderFetchError("Expected list from SoccerVital /scoresgo")
    rows: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("fixture_id"):
            continue
        rows.append(
            {
                "fixture_id": str(item["fixture_id"]).strip(),
                "value": _node_text(_parse_tree(str(item.get("value", "")))),
                "goalsgame": str(item.get("goalsgame", "")),
            }
        )
    return tuple(rows)


def parse_match_result_html(html: str) -> tuple[str, int | None, int | None]:
    """Parse loadresultnew.php fragment -> (status_text, home_score, away_score)."""
    root = _parse_tree(html)
    score_text = ""
    status_text = ""
    for node in _walk(root):
        if _has_class(node, "resultitle"):
            score_text = _node_text(node)
        elif _has_class(node, "timeresult") or _has_class(node, "liveresult"):
            status_text = _node_text(node)
    if not status_text and not score_text:
        raise ProviderFetchError("Malformed SoccerVital loadresultnew.php response")
    home_score, away_score = _parse_score(score_text)
    return status_text, home_score, away_score


def parse_livescores_html(
    html: str, base_url: str = f"{_BASE_URL}/livescores/"
) -> tuple[SoccervitalLivescoreRow, ...]:
    """Parse /livescores/ or /livescores/live HTML table."""
    root = _parse_tree(html)
    rows: list[SoccervitalLivescoreRow] = []
    competition = ""
    country: str | None = None
    for tr in (node for node in _walk(root) if node.tag == "tr"):
        header = _livescore_header(tr)
        if header is not None:
            competition, country = header
            continue
        parsed = _livescore_row(tr, competition, country, base_url)
        if parsed is not None:
            rows.append(parsed)
    return tuple(rows)


def parse_match_page_params(html: str) -> tuple[str | None, str | None]:
    """Extract (static_id, home_team_id) for loadscorenew.php from a match page."""
    for match in _LOADSCORE_RE.finditer(html):
        params = parse_qs(match[1], keep_blank_values=False)
        static_id = (params.get("static_id") or [None])[0]
        team_id = (params.get("team") or [None])[0]
        if (
            static_id
            and team_id
            and _STATIC_ID_RE.fullmatch(static_id)
            and _STATIC_ID_RE.fullmatch(team_id)
        ):
            return static_id, team_id
    team_match = _LOADSCORE_TEAM_RE.search(html)
    var_match = _VAR1_RE.search(html)
    if team_match and var_match:
        return var_match[1], team_match[1]
    return None, None


def parse_schedule_html(
    html: str, *, base_url: str = f"{_BASE_URL}/"
) -> tuple[SoccervitalLivescoreRow, ...]:
    """Parse / or /soccer-games/?date=DD-MM-YYYY schedule table rows."""
    root = _parse_tree(html)
    table = next((n for n in _walk(root) if n.tag == "table" and _has_class(n, "main")), None)
    if table is None:
        return ()
    rows: list[SoccervitalLivescoreRow] = []
    competition = ""
    country: str | None = None
    for tr in (node for node in _walk(table) if node.tag == "tr"):
        header = _schedule_header(tr)
        if header is not None:
            competition, country = header
            continue
        parsed = _schedule_row(tr, competition, country, base_url)
        if parsed is not None:
            rows.append(parsed)
    return tuple(rows)


def parse_match_events_html(html: str) -> tuple[SoccervitalEvent, ...]:
    """Parse loadscorenew.php timed match events, keeping distinct same-minute events."""
    root = _parse_tree(html)
    events: list[SoccervitalEvent] = []
    ordinal = 0
    for tr in (node for node in _walk(root) if node.tag == "tr"):
        tds = [child for child in tr.children if child.tag == "td"]
        if len(tds) < 2:
            continue
        event = _parse_event_row(tds, ordinal)
        if event is not None:
            events.append(event)
            ordinal += 1
    return tuple(events)


def _livescore_header(tr: _Node) -> tuple[str, str | None] | None:
    has_flag = any(_has_class(node, "imgscore") or _has_class(node, "td35") for node in _walk(tr))
    if not has_flag:
        return None
    text = _node_text(tr)
    if not text:
        return None
    parts = text.split(None, 1)
    if len(parts) == 2:
        return text, parts[0]
    return text, None


def _livescore_row(
    tr: _Node, competition: str, country: str | None, base_url: str
) -> SoccervitalLivescoreRow | None:
    status_td = next(
        (node for node in _walk(tr) if node.tag == "td" and _has_class(node, "tdcenter")), None
    )
    home_td = next(
        (node for node in _walk(tr) if node.tag == "td" and _has_class(node, "right")), None
    )
    away_td = next(
        (node for node in _walk(tr) if node.tag == "td" and _has_class(node, "left")), None
    )
    if status_td is None or home_td is None or away_td is None:
        return None
    home_team = _node_text(home_td)
    away_team = _node_text(away_td)
    if not home_team or not away_team:
        return None

    score_span = next(
        (
            node
            for node in _walk(tr)
            if node.tag == "span" and node.attrs.get("id", "").startswith("goalsgame-")
        ),
        None,
    )
    fixture_id = status_td.attrs.get("id", "").strip()
    if not fixture_id and score_span is not None:
        fixture_id = score_span.attrs["id"].removeprefix("goalsgame-").strip()

    detail_link = next(
        (node for node in _walk(tr) if node.tag == "a" and _has_class(node, "pagescores")), None
    )
    detail_url = (
        urljoin(base_url, detail_link.attrs["href"])
        if detail_link and detail_link.attrs.get("href")
        else None
    )
    if not fixture_id and detail_url:
        match = _DETAIL_ID_RE.search(detail_url)
        if match:
            fixture_id = match[1]
    if not fixture_id:
        return None

    score_text = _node_text(score_span) if score_span is not None else ""
    home_score, away_score = _parse_score(score_text)
    home_team_id = status_td.attrs.get("data-home-team-id", "").strip() or None
    if home_team_id is None and detail_url:
        qs_team = parse_qs(urlsplit(detail_url).query).get("team")
        if qs_team and _STATIC_ID_RE.fullmatch(qs_team[0]):
            home_team_id = qs_team[0]
    return SoccervitalLivescoreRow(
        provider_match_id=fixture_id,
        competition=competition or "Unknown Competition",
        country=country,
        home_team=home_team,
        away_team=away_team,
        status_text=_node_text(status_td),
        home_score=home_score,
        away_score=away_score,
        detail_url=detail_url,
        home_team_id=home_team_id,
    )


def _schedule_header(tr: _Node) -> tuple[str, str | None] | None:
    if any(_has_class(node, "hometeam") for node in _walk(tr)):
        return None
    for anchor in (node for node in _walk(tr) if node.tag == "a"):
        href = anchor.attrs.get("href", "")
        if "table-" in href or "soccer-results-and-prediction" in href:
            text = _node_text(anchor)
            if text:
                parts = text.split(None, 1)
                return text, parts[0] if len(parts) == 2 else None
    if any(_has_class(node, "flag") for node in _walk(tr)):
        text = _node_text(tr)
        if text:
            parts = text.split(None, 1)
            return text, parts[0] if len(parts) == 2 else None
    return None


def _schedule_row(
    tr: _Node, competition: str, country: str | None, base_url: str
) -> SoccervitalLivescoreRow | None:
    home_node = next((node for node in _walk(tr) if _has_class(node, "hometeam")), None)
    away_node = next((node for node in _walk(tr) if _has_class(node, "awayteam")), None)
    if home_node is None or away_node is None:
        return None
    home_team = _node_text(home_node)
    away_team = _node_text(away_node)
    if not home_team or not away_team:
        return None
    time_link = next(
        (node for node in _walk(tr) if node.tag == "a" and _has_class(node, "timegame")), None
    )
    if time_link is None:
        time_link = next(
            (
                node
                for node in _walk(tr)
                if node.tag == "a"
                and _DETAIL_ID_RE.search(urlsplit(node.attrs.get("href", "")).path)
            ),
            None,
        )
    status_text = _node_text(time_link) if time_link is not None else ""
    detail_url = (
        urljoin(base_url, time_link.attrs["href"])
        if time_link is not None and time_link.attrs.get("href")
        else None
    )
    fixture_id = ""
    if detail_url:
        path = urlsplit(detail_url).path
        match = _DETAIL_ID_RE.search(path) or _PREDICTION_ID_RE.search(path)
        if match:
            fixture_id = match[1]
    if not fixture_id:
        fixture_id = tr.attrs.get("id", "").strip()
    if not fixture_id:
        return None
    score_node = next((node for node in _walk(tr) if _has_class(node, "resultgame")), None)
    home_score, away_score = _parse_score(_node_text(score_node) if score_node is not None else "")
    return SoccervitalLivescoreRow(
        provider_match_id=fixture_id,
        competition=competition or "Unknown Competition",
        country=country,
        home_team=home_team,
        away_team=away_team,
        status_text=status_text,
        home_score=home_score,
        away_score=away_score,
        detail_url=detail_url,
    )


def _parse_score(score_text: str) -> tuple[int | None, int | None]:
    match = _SCORE_RE.fullmatch(score_text)
    if match is None:
        return None, None
    return int(match[1]), int(match[2])


def _is_away_cell(tds: list[_Node], idx: int) -> bool:
    td = tds[idx]
    align = td.attrs.get("align", "").lower()
    cls = td.attrs.get("class", "").lower()
    if align == "right" or "right" in cls:
        return True
    if idx >= len(tds) // 2 + 1:
        return True
    return (
        len(tds) == 2
        and idx == 1
        and not _node_text(tds[0])
        and not any(n.tag == "img" for n in _walk(tds[0]))
    )


def _extract_event_cells(tds: list[_Node]) -> tuple[str, _Node | None, str, str]:
    minute_text = ""
    img_node: _Node | None = None
    side = "home"
    actor_text = ""
    for idx, td in enumerate(tds):
        text = _node_text(td)
        if not minute_text and _LIVE_MIN_RE.fullmatch(text):
            minute_text = text
            continue
        imgs = [node for node in _walk(td) if node.tag == "img"]
        if not minute_text and imgs and (inline := _INLINE_MIN_RE.match(text)):
            minute_text = f"{inline[1]}+{inline[2]}" if inline[2] else inline[1]
            img_node = imgs[0]
            if _is_away_cell(tds, idx):
                side = "away"
            actor_text = inline[3].strip()
            continue
        if imgs and img_node is None:
            img_node = imgs[0]
            if _is_away_cell(tds, idx):
                side = "away"
            if text:
                actor_text = text
        elif text and not actor_text:
            actor_text = text
            if _is_away_cell(tds, idx):
                side = "away"
    return minute_text, img_node, side, actor_text


def _parse_event_row(tds: list[_Node], ordinal: int) -> SoccervitalEvent | None:
    minute_text, img_node, side, actor_text = _extract_event_cells(tds)
    if not minute_text or img_node is None:
        return None
    min_match = _LIVE_MIN_RE.fullmatch(minute_text)
    if min_match is None:
        return None
    src = img_node.attrs.get("src", "").lower()
    alt = img_node.attrs.get("alt", "").lower()
    kind, own_goal, penalty, missed_penalty = _classify_event(src, alt, actor_text)
    if kind is None:
        return None
    minute = int(min_match[1])
    added = int(min_match[2]) if min_match[2] else None
    player = actor_text.strip()
    secondary: str | None = None
    if kind == "SUBSTITUTION" and (sub_match := _SUB_RE.fullmatch(player)):
        player, secondary = sub_match[1].strip(), sub_match[2].strip()
    return SoccervitalEvent(
        minute=minute,
        added_minutes=added,
        event_type=kind,
        side=side,
        player=player,
        secondary_player=secondary,
        raw_icon=src or alt,
        ordinal=ordinal,
        own_goal=own_goal,
        penalty=penalty,
        missed_penalty=missed_penalty,
        period=_infer_period(minute),
    )


def _infer_period(minute: int) -> str:
    if minute <= 45:
        return "1H"
    if minute <= 90:
        return "2H"
    return "ET"


def _classify_event(src: str, alt: str, actor_text: str) -> tuple[str | None, bool, bool, bool]:
    token = f"{src} {alt}"
    text_lower = actor_text.lower()
    if "pm.gif" in token or "pen_miss" in token or "missed pen" in f"{token} {text_lower}":
        return "MISSED_PENALTY", False, True, True
    if "og.gif" in token or "own goal" in f"{token} {text_lower}" or "(og)" in text_lower:
        return "GOAL", True, False, False
    if (
        "pg.gif" in token
        or "pen.gif" in token
        or "penalty" in token
        or "(p)" in text_lower
        or "(pen)" in text_lower
    ):
        return "GOAL", False, True, False
    if "g.gif" in token or "goal" in token:
        return "GOAL", False, False, False
    if "yrc.gif" in token or "yellow-red" in token or "second yellow" in token:
        return "RED_CARD", False, False, False
    if "rc.gif" in token or "red" in token:
        return "RED_CARD", False, False, False
    if "yc.gif" in token or "yellow" in token:
        return "YELLOW_CARD", False, False, False
    if "sub.gif" in token or "subst" in token:
        return "SUBSTITUTION", False, False, False
    if "var.gif" in token or "var" in token:
        return "VAR", False, False, False
    return None, False, False, False
