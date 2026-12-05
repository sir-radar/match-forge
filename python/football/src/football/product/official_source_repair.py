"""Repair of official source scopes: guidance for Admins and automatic repair.

Inspection keeps the exact bytes it read. From those bytes this module derives

* advisory guidance for an Admin (``tables_summary``, ``link_candidates`` and
  ``development_task``): the tables on a page with a suggested mapping, the
  publisher's own links that look more specific to the competition, and a
  concrete next step. A suggested link is unverified until it is read;
* the automatic repair inspection performs without an Admin:
  ``follow_links`` ranks same-publisher links that look like fixture or result
  lists (multilingual route words, the scope's competition name, gender and
  age; news, video, standings and account pages penalised);
  ``infer_table_settings`` proposes the declarative mapping the table adapters
  already validate from a table's headers and date cells; and
  ``match_competition`` maps a scope only when parsed fixtures (both teams on
  the same date) are a MatchForge competition's fixtures, its gender, age and
  division agree with the scope's, and no second competition matches nearly
  as well.

Each automatic decision is explained in the returned evidence, and nothing is
accepted until an adapter parses fixtures from the same bytes.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from psycopg import Connection

from football.contracts.observations_v2 import FixtureObservationV2, TeamObservationV2
from football.product import official_formats
from football.product.external_source_http import Page
from football.product.official_source_catalog import canonical_domain

MAX_TABLES = 8
SAMPLE_ROWS = 3
MAX_CANDIDATES = 8
MAX_LINKS_SCANNED = 2000
# Cells kept in the inspection record; a mapping needs the full header text,
# which html_tables already bounds.
SUMMARY_CELL = 120

# Header words that identify a column; compared after lowercasing and dropping punctuation.
_HEADER_WORDS: dict[str, tuple[str, ...]] = {
    "date": ("date", "match date", "fecha", "datum", "data", "day"),
    "time": ("time", "kick off", "kickoff", "ko", "hora", "heure"),
    "home": ("home", "home team", "host", "hosts", "local", "team 1", "team a"),
    "away": ("away", "away team", "visitor", "visitors", "guest", "team 2", "team b"),
    "score": ("score", "result", "results", "ft", "final", "full time", "resultado"),
    "round": ("round", "matchday", "md", "week", "jornada"),
}
_STANDINGS = {"pts", "points", "gp", "mp", "played", "pld", "gd", "w", "d", "l"}
_WOMEN = re.compile(r"women|womens|woman|ladies|female|girls|feminin|femenin|frauen|wnl|wfc")
_FEED_WORDS = {
    "fixture": "FIXTURE_SCHEDULE",
    "fixtures": "FIXTURE_SCHEDULE",
    "schedule": "FIXTURE_SCHEDULE",
    "calendar": "FIXTURE_SCHEDULE",
    "result": "MATCH_RESULTS",
    "results": "MATCH_RESULTS",
    "standings": "STANDINGS",
    "table": "STANDINGS",
    "archive": "ARCHIVE",
}
_FEED_ROLES = {"FIXTURE_SCHEDULE", "MATCH_RESULTS", "ARCHIVE"}
_STOP = {"the", "and", "of", "de", "la", "le", "fc", "cup", "league", "football", "s"}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower().replace("'", "").replace("’", ""))


def _header_key(cell: str) -> str:
    return " ".join(_words(cell))


def _classify(header: list[str]) -> str:
    keys = {_header_key(cell) for cell in header}
    if len(keys & _STANDINGS) >= 3:
        return "STANDINGS"
    found = {field for field, words in _HEADER_WORDS.items() if keys & set(words)}
    if {"home", "away"} <= found or ("score" in found and "date" in found):
        return "RESULTS"
    return "OTHER"


def _suggested_mapping(header: list[str], index: int) -> dict[str, Any] | None:
    columns: dict[str, str] = {}
    for field, words in _HEADER_WORDS.items():
        for cell in header:
            if _header_key(cell) in words and field not in columns:
                columns[field] = cell
    if not {"date", "home", "away", "score"} <= columns.keys():
        return None
    return {"version": 1, "columns": columns, "date_formats": ["%d/%m/%Y"], "table_index": index}


def tables_summary(page: Page) -> list[dict[str, Any]]:
    """Headers, a few sample rows and a kind for each table on the page."""
    try:
        if page.content_type == "application/pdf":
            tables = list(official_formats.pdf_tables(page.raw))
        elif page.content_type in {"text/html", "application/xhtml+xml"}:
            tables = list(official_formats.html_tables(page.raw))
        else:
            return []
    except (ValueError, official_formats.ExtractionUnavailable):
        return []
    summary: list[dict[str, Any]] = []
    for index, rows in enumerate(tables[:MAX_TABLES]):
        rows = [row for row in rows if any(cell for cell in row)]
        if not rows:
            continue
        header = rows[0]
        kind = _classify(header)
        item: dict[str, Any] = {
            "index": index,
            "kind": kind,
            "rows": len(rows) - 1,
            "headers": [cell[:SUMMARY_CELL] for cell in header[:20]],
            "sample_rows": [
                [cell[:SUMMARY_CELL] for cell in row[:20]] for row in rows[1 : 1 + SAMPLE_ROWS]
            ],
        }
        if kind == "RESULTS":
            item["suggested_mapping"] = _suggested_mapping(header, index)
        summary.append(item)
    return summary


def _canonical(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username or port not in {None, 443}:
        return None
    return urlunsplit(("https", parts.hostname.lower(), parts.path or "/", parts.query, ""))


def link_candidates(
    page: Page, scope: Mapping[str, Any], exclude: Iterable[str] = ()
) -> list[dict[str, Any]]:
    """Same-domain links on the publisher's page that name this competition.

    A link must share two distinctive words with the scope name (one for a
    one-word name), and a
    women's scope only accepts links that name a women's competition (and a
    men's scope rejects them). Links naming fixtures or results rank higher.
    """
    if page.content_type not in {"text/html", "application/xhtml+xml"}:
        return []
    domain = canonical_domain(page.url)
    skip = {_canonical(url) for url in exclude} | {_canonical(page.url)}
    name_words = {word for word in _words(str(scope.get("name") or "")) if word not in _STOP}
    gender = scope.get("gender")
    soup = BeautifulSoup(page.raw, "html.parser")
    found: dict[str, dict[str, Any]] = {}
    for anchor in soup.find_all("a", href=True)[:MAX_LINKS_SCANNED]:
        url = _canonical(urljoin(page.url, str(anchor["href"])))
        if url is None or url in skip or canonical_domain(url) != domain:
            continue
        text = anchor.get_text(" ", strip=True)[:120]
        words = set(_words(urlsplit(url).path + " " + text))
        women = bool(_WOMEN.search(" ".join(words)))
        if (gender == "WOMEN" and not women) or (gender == "MEN" and women):
            continue
        matched = sorted(name_words & words)
        if not matched or len(matched) < min(2, len(name_words)):
            continue
        role = next((_FEED_WORDS[word] for word in _FEED_WORDS if word in words), "UNSPECIFIED")
        score = len(matched) + (2 if role in _FEED_ROLES else 0)
        best = found.get(url)
        if best is None or score > best["score"]:
            found[url] = {
                "url": url,
                "text": text or urlsplit(url).path,
                "role": role,
                "score": score,
                "reason": "Names "
                + ", ".join(matched)
                + ("; looks like a fixtures/results page" if score > len(matched) else ""),
            }
    return sorted(found.values(), key=lambda item: (-item["score"], item["url"]))[:MAX_CANDIDATES]


def development_task(
    page: Page,
    tables: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    digest: str,
    has_mapping: bool,
) -> dict[str, str]:
    """A specific next step for a resource no adapter reads."""
    kinds = {table["kind"] for table in tables}
    location = f"{page.url} ({page.content_type}, {page.size} bytes, sha256 {digest[:12]}…)"
    if "RESULTS" in kinds and not has_mapping:
        title, body = (
            "Declare the results-table mapping",
            f"{location} has a results table. Map its date, home, away and score columns "
            "in the Extraction tab; the HTML/PDF table adapter then reads it without code.",
        )
    elif "RESULTS" in kinds:
        title, body = (
            "Correct the results-table mapping",
            f"{location} has a results table, but the declared mapping parsed no fixtures. "
            "Check the column headers and date formats against the sample rows.",
        )
    elif kinds == {"STANDINGS"}:
        title, body = (
            "Use a fixtures or results resource",
            f"{location} has only a standings table ({', '.join(tables[0]['headers'][:10])}). "
            "Standings cannot produce match results. Choose the publisher's fixtures or "
            "results page as the primary resource, or add an adapter for its match reports.",
        )
    else:
        title, body = (
            "Use a fixtures or results resource, or add an adapter",
            f"{location} has no results table; it reads as a news or announcement page. "
            "Choose a fixtures or results page as the primary resource, or add a normalizer "
            "that emits FixtureObservationV2 and ResultObservationV2 to "
            "football.product.official_sources.ADAPTERS.",
        )
    if candidates:
        body += " Candidate pages on the publisher's site (unverified): " + ", ".join(
            item["url"] for item in candidates[:3]
        )
    return {"title": title, "body": body}


# --- Engine identity --------------------------------------------------------

_ENGINE_FILES = (
    "official_source_repair.py",
    "official_formats.py",
    "official_sources.py",
    "external_source_http.py",
    "official_source_browser.py",
)


def engine_digest() -> str:
    """Identifies this repair engine; the scheduler re-inspects scopes a newer engine may fix.

    go/api/internal/app/official_source_schedule.go hashes the same files in the
    same order.
    """
    digest = hashlib.sha256()
    for name in _ENGINE_FILES:
        digest.update((Path(__file__).parent / name).read_bytes())
    return digest.hexdigest()


# Unchanged failures are retried with growing delay instead of every week.
RETRY_BASE = timedelta(hours=6)
RETRY_MAX = timedelta(days=7)


def next_attempt(failures: int, now: datetime) -> datetime:
    """When an unchanged scope that failed ``failures`` times in a row is retried."""
    delay = min(RETRY_MAX, RETRY_BASE * (2 ** max(0, failures - 1)))
    return cast(datetime, now + delay)


# --- Text helpers -----------------------------------------------------------


def words(value: str) -> list[str]:
    """Casefolded letter/digit runs, accents removed, any script kept."""
    text = unicodedata.normalize("NFKC", value).casefold()
    text = "".join(
        char for char in unicodedata.normalize("NFKD", text) if not unicodedata.combining(char)
    )
    return re.findall(r"[^\W_]+", text)


_ORDINALS = {"first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5"}
_WOMEN_WORDS = {
    "women",
    "womens",
    "woman",
    "frauen",
    "damen",
    "dam",
    "damallsvenskan",
    "femenina",
    "femenino",
    "feminina",
    "feminino",
    "feminine",
    "feminin",
    "femminile",
    "kvinde",
    "kvinder",
    "kvindeliga",
    "ladies",
    "girls",
    "wsl",
    "nwsl",
    "w",
    "vrouwen",
    "naisten",
}
_MEN_WORDS = {"men", "mens", "herren", "masculino", "masculin", "hommes", "maschile"}
_YOUTH_WORDS = {"youth", "junior", "juniors", "juvenil", "jugend", "academy", "reserves"}


def gender(text: str) -> str | None:
    tokens = set(words(text))
    if tokens & _WOMEN_WORDS or "liga f" in " ".join(words(text)):
        return "WOMEN"
    if tokens & _MEN_WORDS:
        return "MEN"
    return None


def age(text: str) -> str | None:
    """U17, U20 ... when the text names an age group, YOUTH for a generic one."""
    tokens = words(text)
    for previous, token in zip(["", *tokens], tokens, strict=False):
        found = re.fullmatch(r"u(1[3-9]|2[0-3])", token) or (
            re.fullmatch(r"(1[3-9]|2[0-3])", token) if previous in {"u", "sub", "under"} else None
        )
        if found:
            return f"U{found.group(1)}"
    return "YOUTH" if set(tokens) & _YOUTH_WORDS else None


def _scope_gender(scope: Mapping[str, Any]) -> str | None:
    return scope.get("gender") or gender(scope.get("name") or "")


def _scope_age(scope: Mapping[str, Any]) -> str | None:
    value = (scope.get("age_category") or "").upper()
    return None if value in {"", "SENIOR"} else value


def conflicts(scope: Mapping[str, Any], text: str) -> bool:
    """True when ``text`` explicitly names another gender or age group than the scope."""
    found_gender, scope_gender = gender(text), _scope_gender(scope)
    if found_gender is not None and found_gender != (scope_gender or "MEN"):
        return True
    found_age, scope_age = age(text), _scope_age(scope)
    return found_age is not None and found_age not in {scope_age, "YOUTH" if scope_age else ""}


def sibling_named(scope: Mapping[str, Any], url: str) -> str | None:
    """The publisher's other scope a URL path segment names ("/caribbean-cup/"), if any."""
    own = set(words(scope.get("name") or ""))
    listed = _competition_slug(str(scope.get("url") or ""))
    found = _competition_slug(url)
    if listed and found and listed[0] == found[0] and listed[1] != found[1]:
        # The scope's own URL names its competition at /competitions/<slug>/;
        # the same place in this URL names another one.
        return found[1]
    for code, name in scope.get("siblings") or ():
        theirs = set(words(name))
        for segment in urlsplit(url).path.split("/"):
            named = set(words(segment))
            if len(named) >= 2 and named <= theirs and not named <= own:
                return str(code)
    return None


_COMPETITION_PARENTS = frozenset(
    {"competitions", "competition", "tournaments", "tournament", "competiciones", "torneos"}
)


def _competition_slug(url: str) -> tuple[str, str] | None:
    """The host and competition slug of a /competitions/<slug>/ path."""
    parts = urlsplit(url)
    segments = [segment.casefold() for segment in parts.path.split("/") if segment]
    for parent, slug in zip(segments, segments[1:], strict=False):
        if parent in _COMPETITION_PARENTS:
            return canonical_domain(url), slug
    return None


# Share of a resource's clubs that must already be another scope's for the
# resource to be that scope's competition. A cup draws clubs from several
# leagues, so it stays well under this against any one of them.
SIBLING_TEAM_SHARE = 0.8


def sibling_teams(scope: Mapping[str, Any], teams: set[str]) -> str | None:
    """The publisher's other scope whose recorded results name nearly all ``teams``."""
    if len(teams) < 4:
        return None
    for code, known in (scope.get("sibling_teams") or {}).items():
        if len(teams & known) >= SIBLING_TEAM_SHARE * len(teams):
            return str(code)
    return None


_DIVISION_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "primera": 1,
    "segunda": 2,
    "tercera": 3,
    "second": 2,
    "third": 3,
    "zweite": 2,
    "dritte": 3,
    "ii": 2,
    "iii": 3,
}


def divisions(text: str) -> set[int]:
    """Division numbers a competition name states: "2. Bundesliga", "Segunda", "Liga 3"."""
    found = set()
    for token in words(text):
        if token in _DIVISION_WORDS:
            found.add(_DIVISION_WORDS[token])
        elif re.fullmatch(r"[1-5]", token):
            found.add(int(token))
    return found


_GENERIC = {
    "uefa",
    "fifa",
    "afc",
    "caf",
    "concacaf",
    "conmebol",
    "ofc",
    "the",
    "of",
    "de",
    "la",
    "le",
    "fc",
    "football",
    "futbol",
    "soccer",
    "league",
    "liga",
    "cup",
    "copa",
    "pokal",
    "coupe",
    "championship",
    "champions",
    "women",
    "womens",
    "men",
    "mens",
    "competition",
    "catalogue",
    "national",
    "senior",
    "season",
    "tournament",
    "u17",
    "u19",
    "u20",
    "u21",
    "u23",
}


def _distinct(text: str) -> set[str]:
    return {
        token
        for token in words(text)
        if token not in _GENERIC and not token.isdigit() and len(token) > 1
    }


def _acronym(name: str) -> str:
    """Initials of a name of three or more words ("Major League Soccer" -> "mls")."""
    tokens = [token for token in words(name) if not token.isdigit()]
    return "".join(token[0] for token in tokens) if len(tokens) >= 3 else "\0"


def names_agree(scope_name: str, competition_name: str) -> bool:
    """False when both names have distinctive words and share none ("Europa" vs "Nations").

    Spacing differs between publishers ("LaLiga" and "La Liga"), so a word may
    also match inside the other name with its spaces removed.
    """
    if _acronym(scope_name) in set(words(competition_name)) or _acronym(competition_name) in set(
        words(scope_name)
    ):
        return True  # "MLS" and "Major League Soccer"
    left, right = _distinct(scope_name), _distinct(competition_name)
    if not left or not right:
        return True
    joined_left, joined_right = "".join(words(scope_name)), "".join(words(competition_name))
    return bool(
        left & right
        or any(token in joined_right for token in left if len(token) > 3)
        or any(token in joined_left for token in right if len(token) > 3)
    )


def _competition_words(scope: Mapping[str, Any]) -> str:
    """The scope name without its publisher's words ("APF competition catalogue" names none)."""
    publisher = set(
        words(f"{scope.get('publisher_code') or ''} {scope.get('publisher_name') or ''}")
    )
    text = f"{scope.get('name') or ''} {scope.get('scope_code') or ''}"
    return " ".join(token for token in words(text) if token not in publisher)


def compatible(scope: Mapping[str, Any], competition_name: str) -> bool:
    """A competition may be mapped only when its name has the scope's gender, age and division.

    Club names are shared between men's, women's and youth teams, and the same
    clubs move between divisions, so an unmarked competition name is a senior
    men's top division here.
    """
    scope_division = divisions(f"{scope.get('name') or ''} {scope.get('scope_code') or ''}")
    found_division = divisions(competition_name)
    if (found_division or {1}) != (scope_division or {1}):
        return False
    found_gender = gender(competition_name) or "MEN"
    if found_gender != (_scope_gender(scope) or "MEN"):
        return False
    if not names_agree(_competition_words(scope), competition_name):
        return False
    found_age, scope_age = age(competition_name), _scope_age(scope)
    if scope_age is None:
        return found_age is None
    return found_age in {scope_age, "YOUTH"}


# --- Link discovery ---------------------------------------------------------

_ROUTE_WORDS = {
    "fixture",
    "fixtures",
    "result",
    "results",
    "schedule",
    "schedules",
    "calendar",
    "matches",
    "matchcentre",
    "matchcenter",
    "scores",
    "games",
    "spielplan",
    "spieltag",
    "ergebnisse",
    "resultados",
    "resultado",
    "calendario",
    "partidos",
    "jornadas",
    "kampprogram",
    "kampe",
    "resultater",
    "terminliste",
    "matcher",
    "program",
    "wedstrijden",
    "uitslagen",
    "programma",
    "risultati",
    "calendrier",
    "resultats",
    "jogos",
    "rozpis",
    "raspored",
    "terminarz",
    "wyniki",
    "otteluohjelma",
    "日程",
    "試合",
    "結果",
    "日程結果",
    "スケジュール",
    "赛程",
    "赛果",
}
_NOISE = {
    "news",
    "article",
    "articles",
    "noticias",
    "nachrichten",
    "video",
    "videos",
    "highlight",
    "highlights",
    "gallery",
    "photos",
    "interview",
    "tickets",
    "ticket",
    "shop",
    "store",
    "login",
    "signin",
    "account",
    "register",
    "privacy",
    "cookie",
    "cookies",
    "standings",
    "ladder",
    "table",
    "tabelle",
    "clasificacion",
    "posiciones",
    "stilling",
    "players",
    "player",
    "liveticker",
    "live",
    "blog",
    "press",
    "sponsor",
    "partners",
}
_SKIP_SUFFIX = (".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".css", ".js", ".ico", ".mp4")
_NAME_STOP = {
    "the",
    "of",
    "de",
    "la",
    "le",
    "der",
    "die",
    "fc",
    "football",
    "futbol",
    "soccer",
    "association",
    "federation",
    "official",
}
_URL_IN_TEXT = re.compile(r"https://[^\s\"'<>\\]{8,300}")


def name_tokens(scope: Mapping[str, Any]) -> set[str]:
    """Distinctive tokens of the scope's competition (gender words excluded)."""
    tokens = set()
    for token in words(f"{scope.get('name') or ''} {scope.get('scope_code') or ''}"):
        token = _ORDINALS.get(token, token)
        gendered = token in _WOMEN_WORDS or token in _MEN_WORDS
        if token.isdigit() or (token not in _NAME_STOP and not gendered and len(token) > 1):
            tokens.add(token)
    return tokens


def _same_publisher(url: str, domain: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    return host == domain or host.endswith("." + domain)


_ROUTE_PHRASE = re.compile(r"match[-_ ]?(?:hub|cent(?:er|re)|day|es)|fixtures|results", re.I)


def link_score(scope: Mapping[str, Any], url: str, text: str = "") -> int:
    """How likely a link is to list the scope's matches; 0 or less is not followed."""
    path = urlsplit(url)
    route = words(f"{path.path} {path.query}")
    label = words(text)
    tokens = set(route) | set(label)
    route_hits = len(set(route) & _ROUTE_WORDS) + bool(_ROUTE_PHRASE.search(path.path))
    label_hits = len(set(label) & _ROUTE_WORDS) + bool(_ROUTE_PHRASE.search(text))
    if not route_hits and not label_hits:
        return 0
    score = 4 * min(2, route_hits) + 2 * min(1, label_hits)
    score += 2 * min(3, len(tokens & name_tokens(scope)))
    score -= 6 * min(1, len(tokens & _NOISE))
    if conflicts(scope, f"{path.path} {text}"):
        score -= 20
    # One match's page is less useful than a list of them.
    if "vs" in tokens or re.search(r"/\d{5,}(?:/|$)", path.path):
        score -= 3
    return score


@dataclass(frozen=True)
class Link:
    url: str
    score: int
    text: str


def follow_links(
    scope: Mapping[str, Any], page_url: str, raw: bytes, domain: str, limit: int
) -> list[Link]:
    """Same-publisher links (and URLs named in scripts) most likely to list matches."""
    found: dict[str, Link] = {}

    def offer(href: str, text: str) -> None:
        url = urljoin(page_url, href.strip()).split("#", 1)[0]
        if not url.startswith("https://") or not _same_publisher(url, domain):
            return
        if url.lower().split("?", 1)[0].endswith(_SKIP_SUFFIX) or url == page_url:
            return
        score = link_score(scope, url, text)
        if score > 0 and (url not in found or found[url].score < score):
            found[url] = Link(url, score, text[:120])

    soup = BeautifulSoup(raw, "html.parser")
    for anchor in soup.find_all("a", href=True)[:3000]:
        offer(str(anchor["href"]), anchor.get_text(" ", strip=True))
    for script in soup.find_all("script")[:200]:
        # Serialized page state escapes slashes ("https:\u002F\u002F", "https:\/\/").
        text = (script.string or "").replace("\\u002F", "/").replace("\\/", "/")
        for url in _URL_IN_TEXT.findall(text)[:200]:
            offer(url, "")
    return sorted(found.values(), key=lambda link: (-link.score, link.url))[:limit]


# --- Table mapping inference ------------------------------------------------

_HEADER_NAMES: dict[str, set[str]] = {
    "date": {
        "date",
        "datum",
        "dato",
        "fecha",
        "data",
        "day",
        "match date",
        "kick off date",
        "日付",
        "試合日",
        "日程",
        "日時",
        "日期",
    },
    "time": {
        "time",
        "tid",
        "zeit",
        "uhrzeit",
        "hora",
        "heure",
        "ora",
        "orario",
        "kick off",
        "kickoff",
        "ko",
        "k o",
        "anstoss",
        "avspark",
        "時間",
        "k o時刻",
        "ko時刻",
        "キックオフ",
        "时间",
    },
    "home": {
        "home",
        "home team",
        "home club",
        "hjemme",
        "hjemmehold",
        "heim",
        "heimteam",
        "heimmannschaft",
        "local",
        "equipo local",
        "casa",
        "mandante",
        "domicile",
        "domicilio",
        "hemma",
        "hemmalag",
        "thuis",
        "thuisploeg",
        "team 1",
        "team1",
        "ホーム",
        "主队",
    },
    "away": {
        "away",
        "away team",
        "away club",
        "ude",
        "udehold",
        "gast",
        "gaste",
        "gastmannschaft",
        "visitante",
        "visita",
        "equipo visitante",
        "trasferta",
        "ospite",
        "exterieur",
        "borta",
        "bortalag",
        "uit",
        "uitploeg",
        "visitor",
        "visitors",
        "team 2",
        "team2",
        "アウェイ",
        "アウェー",
        "客队",
    },
    "score": {
        "score",
        "result",
        "results",
        "resultat",
        "resultado",
        "ergebnis",
        "risultato",
        "uitslag",
        "marcador",
        "placar",
        "rezultat",
        "ft",
        "final score",
        "full time",
        "スコア",
        "結果",
        "比分",
    },
    "match_id": {
        "match no",
        "match number",
        "match id",
        "kampnr",
        "kamp nr",
        "spielnr",
        "spiel nr",
        "game no",
        "no",
        "nr",
        "試合番号",
    },
    "round": {
        "round",
        "runde",
        "spieltag",
        "jornada",
        "matchday",
        "md",
        "journee",
        "giornata",
        "rodada",
        "ronda",
        "gameweek",
        "week",
        "stage",
        "節",
        "轮次",
    },
}
DATE_FORMATS = (
    "%d-%m %Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%Y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%d.%m.%y",
    "%d/%m/%y",
    "%y/%m/%d",
    "%m/%d/%Y",
    "%d %B %Y",
    "%d %b %Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%Y年%m月%d日",
)
MIN_DATE_SHARE = 0.9


def _header_field(cell: str) -> str | None:
    key = " ".join(words(cell))
    for field, names in _HEADER_NAMES.items():
        if key in names:
            return field
    return None


def _date_format(values: list[str]) -> str | None:
    """The one listed format that reads the column's dates, or None when unclear.

    Formats that read the same cells differently (day/month against month/day)
    make the column ambiguous unless one of them reads clearly more cells.
    """
    cells = [official_formats.strip_weekday(value) for value in values if value.strip()]
    if not cells:
        return None
    readings: dict[str, list[date | None]] = {}
    for pattern in DATE_FORMATS:
        parsed: list[date | None] = []
        for cell in cells:
            try:
                parsed.append(datetime.strptime(cell, pattern).date())
            except ValueError:
                parsed.append(None)
        if sum(item is not None for item in parsed) >= MIN_DATE_SHARE * len(cells):
            readings[pattern] = parsed
    if not readings:
        return None
    ranked = sorted(readings, key=lambda p: -sum(item is not None for item in readings[p]))
    best = ranked[0]
    best_count = sum(item is not None for item in readings[best])
    for other in ranked[1:]:
        same_count = sum(item is not None for item in readings[other]) == best_count
        if same_count and readings[other] != readings[best]:
            return None
    return best


def _table_settings(rows: list[list[str]], index: int | None) -> dict[str, Any] | None:
    for start, header in enumerate(rows[:10]):
        fields: dict[str, str] = {}
        for cell in header:
            field = _header_field(cell)
            if field is not None and field not in fields:
                fields[field] = official_formats.clean(cell)
        names = list(fields.values())
        if not {"date", "home", "away", "score"} <= set(fields):
            continue
        if any(names.count(name) > 1 for name in names) or any(
            [official_formats.clean(cell) for cell in header].count(name) != 1 for name in names
        ):
            continue
        position = [official_formats.clean(cell) for cell in header].index(fields["date"])
        values = [row[position] for row in rows[start + 1 :] if len(row) >= len(header)]
        pattern = _date_format(values)
        if pattern is None:
            continue
        settings: dict[str, Any] = {"version": 1, "columns": fields, "date_formats": [pattern]}
        if index is not None:
            settings["table_index"] = index
        return settings
    return None


def infer_table_settings(raw: bytes, *, pdf: bool) -> list[dict[str, Any]]:
    """Candidate declarative mappings for the result tables in a resource, best first."""
    try:
        tables = list(
            official_formats.pdf_tables(raw) if pdf else official_formats.html_tables(raw)
        )
    except ValueError:
        return []
    found = []
    for index, rows in enumerate(tables[:50]):
        settings = _table_settings(rows, None if pdf else index)
        if settings is not None:
            found.append((len(rows), settings))
    return [settings for _rows, settings in sorted(found, key=lambda item: -item[0])]


# --- Competition mapping ----------------------------------------------------

MIN_FIXTURE_MATCHES = 3
MIN_FIXTURE_SHARE = 0.5
# A second competition this close to the best makes the mapping ambiguous.
AMBIGUOUS_SHARE = 0.8
_AFFIXES = {
    "fc",
    "cf",
    "sc",
    "ac",
    "afc",
    "if",
    "bk",
    "fk",
    "sk",
    "cd",
    "club",
    "de",
    "the",
    "sv",
    "vfl",
    "vfb",
    "tsv",
    "ssv",
    "fsv",
    "ca",
    "cs",
    "sd",
    "ud",
    "rcd",
    "football",
    "futbol",
    "calcio",
    "women",
    "womens",
    "ladies",
    "frauen",
    "femenino",
    "w",
}


def team_key(name: str) -> frozenset[str]:
    """Distinctive name tokens, singular ("Red Bulls" and "Red Bull" agree)."""
    tokens = [token for token in words(name) if token not in _AFFIXES] or words(name)
    return frozenset(
        token[:-1] if len(token) > 3 and token.endswith("s") else token for token in tokens
    )


def same_team(left: frozenset[str], right: frozenset[str]) -> bool:
    return bool(left and right) and (left <= right or right <= left)


@dataclass(frozen=True)
class Parsed:
    day: date
    home: frozenset[str]
    away: frozenset[str]


def parsed_fixtures(observations: Iterable[object]) -> list[Parsed]:
    names: dict[str, str] = {}
    items = list(observations)
    for item in items:
        if isinstance(item, TeamObservationV2) and item.team.source_record_key:
            names[item.team.source_record_key] = item.name
    found = []
    for item in items:
        if not isinstance(item, FixtureObservationV2) or item.kickoff_at is None:
            continue
        home = names.get(item.home_team.source_record_key or "")
        away = names.get(item.away_team.source_record_key or "")
        if home and away:
            found.append(Parsed(item.kickoff_at.date(), team_key(home), team_key(away)))
    return found


MIXED_SHARE = 0.2
STRONG_MATCHES = 15


def match_competition(
    connection: Connection[Any], scope: Mapping[str, Any], observations: Iterable[object]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The MatchForge competition whose fixtures these parsed fixtures are, with evidence.

    The share is measured over the parsed fixtures on days the competition has
    fixtures in MatchForge, so sparse MatchForge coverage does not hide a
    match. A feed whose identified fixtures belong to several competitions is
    not mapped to one of them.
    """
    fixtures = parsed_fixtures(observations)
    evidence: dict[str, Any] = {"method": "FIXTURE_IDENTITY", "parsed_fixtures": len(fixtures)}
    if len(fixtures) < MIN_FIXTURE_MATCHES:
        evidence["outcome"] = "TOO_FEW_FIXTURES"
        return None, evidence
    hits, days, competitions = _fixture_hits(connection, fixtures)
    ranked, rejected = _rank(scope, hits, competitions)
    evidence["candidates"] = [
        {"competition": name, "competition_id": competition, "matched": count}
        for competition, count, name, _kind, _country in ranked[:5]
    ]
    if rejected:
        evidence["rejected"] = rejected[:5]
    if not ranked:
        evidence["outcome"] = "NO_MATCHING_COMPETITION"
        return None, evidence
    competition, count, name, kind, country = ranked[0]
    comparable = sum(
        1
        for item in fixtures
        if any(item.day + timedelta(days=shift) in days[competition] for shift in (-1, 0, 1))
    )
    # Several MatchForge records of one competition (one per provider) are aliases:
    # their fixtures neither mix the feed nor make the mapping ambiguous.
    aliases = {
        other
        for other, _count, other_name, _kind, _country in ranked
        if other != competition and names_agree(name, other_name)
    }
    others = sum(1 for found in hits if found and not found & ({competition} | aliases))
    share = count / comparable if comparable else 0.0
    evidence |= {"matched": count, "comparable": comparable, "share": round(share, 3)}
    evidence["other_competitions"] = others
    # Many identical fixtures are decisive even when spelling differs for the rest
    # ("GNK Dinamo" for Dinamo Zagreb); the ambiguity and mixed-feed checks still apply.
    if count < MIN_FIXTURE_MATCHES or (share < MIN_FIXTURE_SHARE and count < STRONG_MATCHES):
        evidence["outcome"] = "WEAK_MATCH"
        return None, evidence
    rivals = [item for item in ranked[1:] if item[0] not in aliases]
    if rivals and rivals[0][1] >= AMBIGUOUS_SHARE * count:
        evidence["outcome"] = "AMBIGUOUS"
        return None, evidence
    if others > MIXED_SHARE * (count + others):
        evidence["outcome"] = "MIXED_COMPETITIONS"
        return None, evidence
    evidence["outcome"] = "MAPPED"
    return {
        "competition_id": competition,
        "name": name,
        "competition_type": kind,
        "country": country,
    }, evidence


def _rank(
    scope: Mapping[str, Any],
    hits: list[set[str]],
    competitions: dict[str, tuple[str, str, str]],
) -> tuple[list[tuple[str, int, str, str, str]], list[dict[str, Any]]]:
    """Competitions by matched fixtures, split into compatible and rejected ones."""
    matched: dict[str, int] = {}
    for found in hits:
        for competition in found:
            matched[competition] = matched.get(competition, 0) + 1
    ranked, rejected = [], []
    for competition, count in sorted(matched.items(), key=lambda pair: -pair[1]):
        name, kind, country = competitions[competition]
        if compatible(scope, name):
            ranked.append((competition, count, name, kind, country))
        else:
            rejected.append(
                {
                    "competition": name,
                    "matched": count,
                    "why": "gender, age, division or name differs",
                }
            )
    return ranked, rejected


def _fixture_hits(
    connection: Connection[Any], fixtures: list[Parsed]
) -> tuple[list[set[str]], dict[str, set[date]], dict[str, tuple[str, str, str]]]:
    """Per parsed fixture, the competitions that have it (same teams, date within a day);
    the days each competition has fixtures on; and each competition's name, type and country.
    """
    span = sorted({item.day + timedelta(days=shift) for item in fixtures for shift in (-1, 0, 1)})
    rows = connection.execute(
        """SELECT f.competition_id::text, c.name, c.competition_type, c.country,
                  (f.kickoff_at AT TIME ZONE 'UTC')::date, ht.name, at.name
           FROM football.product_fixtures f
           JOIN football.product_competitions c USING (competition_id)
           JOIN football.product_teams ht ON ht.team_id = f.home_team_id
           JOIN football.product_teams at ON at.team_id = f.away_team_id
           WHERE (f.kickoff_at AT TIME ZONE 'UTC')::date = ANY(%s::date[])""",
        (span,),
    ).fetchall()
    by_day: dict[date, list[tuple[str, frozenset[str], frozenset[str]]]] = {}
    days: dict[str, set[date]] = {}
    competitions: dict[str, tuple[str, str, str]] = {}
    for competition, name, kind, country, day, home, away in rows:
        by_day.setdefault(day, []).append((competition, team_key(home), team_key(away)))
        days.setdefault(competition, set()).add(day)
        competitions[competition] = (name, kind, country)
    hits = [
        {
            competition
            for shift in (-1, 0, 1)
            for competition, home, away in by_day.get(item.day + timedelta(days=shift), [])
            if same_team(item.home, home) and same_team(item.away, away)
        }
        for item in fixtures
    ]
    return hits, days, competitions


# --- Captured API endpoints -------------------------------------------------

# A captured API call often asks for today's matches only. Widening its date
# window (and page size) turns it into a season feed when the API allows it.
SEASON_WINDOW = timedelta(days=240)
MAX_PAGE_SIZE = 200
_FROM_WORDS = {"from", "start", "since", "gte", "after"}
_TO_WORDS = {"to", "end", "until", "lte", "before"}
_DATE_VALUE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _key_words(key: str) -> set[str]:
    """Words of a query parameter name: "fromDate", "match_date[gte]", "page.size"."""
    return set(re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", key).casefold()))


def _from_key(key: str) -> bool:
    return bool(_key_words(key) & _FROM_WORDS)


def _to_key(key: str) -> bool:
    return bool(_key_words(key) & _TO_WORDS) and not _from_key(key)


def _size_key(key: str) -> bool:
    found = _key_words(key)
    return bool(found & {"size", "limit"}) or {"per", "page"} <= found


def widen(url: str, today: date) -> str | None:
    """The same API call over a season-long window, or None when nothing could widen."""
    from urllib.parse import parse_qsl, urlencode

    parts = urlsplit(url)
    changed = False
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if _DATE_VALUE.match(value) and (_from_key(key) or _to_key(key)):
            day = today - SEASON_WINDOW if _from_key(key) else today + SEASON_WINDOW
            value = day.isoformat() + value[10:]
            changed = True
        elif _size_key(key) and value.isdigit() and int(value) < MAX_PAGE_SIZE:
            value = str(MAX_PAGE_SIZE)
            changed = True
        query.append((key, value))
    if not changed:
        return None
    return parts._replace(query=urlencode(query, safe=":[]")).geturl()


def date_window(url: str) -> tuple[date, date] | None:
    """The one from/to date pair of a date-windowed API call, or None."""
    from urllib.parse import parse_qsl

    pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    starts = [v for k, v in pairs if _DATE_VALUE.match(v) and _from_key(k)]
    ends = [v for k, v in pairs if _DATE_VALUE.match(v) and _to_key(k)]
    if len(starts) != 1 or len(ends) != 1:
        return None
    begin, end = date.fromisoformat(starts[0][:10]), date.fromisoformat(ends[0][:10])
    return (begin, end) if begin <= end else None


def rewindow(url: str, begin: date, end: date) -> str:
    """The same date-windowed API call over [begin, end]; other URLs are returned unchanged."""
    if date_window(url) is None:
        return url
    from urllib.parse import parse_qsl, urlencode

    parts = urlsplit(url)
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if _DATE_VALUE.match(value) and _from_key(key):
            value = begin.isoformat() + value[10:]
        elif _DATE_VALUE.match(value) and _to_key(key):
            value = end.isoformat() + value[10:]
        query.append((key, value))
    return parts._replace(query=urlencode(query, safe=":[]")).geturl()


def resource_identity(url: str) -> tuple[str, str, tuple[tuple[str, str], ...]]:
    """What a resource reads, apart from its date window, season and page size.

    Two scopes whose URLs share it read the same feed, whatever days or season
    they ask for (the EFL Trophy scope read the Championship feed with an added
    seasonID, #486).
    """
    from urllib.parse import parse_qsl

    parts = urlsplit(url)
    query = tuple(
        sorted(
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not (_DATE_VALUE.match(value) and (_from_key(key) or _to_key(key)))
            and not _size_key(key)
            and "season" not in _key_words(key)
        )
    )
    return (parts.hostname or "").casefold(), parts.path.rstrip("/"), query


def page_size(url: str) -> int | None:
    """The page size an API call asks for, when its query names one."""
    from urllib.parse import parse_qsl

    for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True):
        if _size_key(key) and value.isdigit() and int(value) > 0:
            return int(value)
    return None


MAX_PAGES = 12
MAX_ROUNDS = 50
_ROUND_KEYS = frozenset({"week", "round", "matchday", "gameweek", "matchweek", "jornada"})


def with_query(url: str, key: str, value: str | None) -> str:
    """The URL with one query parameter set, added, or (with None) removed."""
    from urllib.parse import parse_qsl, urlencode

    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != key]
    if value is not None:
        query.append((key, value))
    return parts._replace(query=urlencode(query, safe=":[]")).geturl()


def round_pin(url: str) -> str | None:
    """The query parameter that pins a feed to one round or week ("week=15"), if any."""
    from urllib.parse import parse_qsl

    pins = [
        key
        for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True)
        if key.casefold() in _ROUND_KEYS and value.isdigit()
    ]
    return pins[0] if len(pins) == 1 else None


_PATH_ROUND = re.compile(
    r"^(?P<word>jornada|gameweek|matchday|matchweek|round|fecha|journee|spieltag|rodada|"
    r"giornata|speelronde|kolejka)-(?P<number>\d{1,2})$",
    re.I,
)


def path_round(url: str) -> int | None:
    """The round a page path names in its last segment ("/2026-27/jornada-15"), if any."""
    found = _PATH_ROUND.match(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    return int(found["number"]) if found else None


def with_path_round(url: str, number: int) -> str:
    """The same page for another round."""
    parts = urlsplit(url)
    head, last = parts.path.rstrip("/").rsplit("/", 1)
    found = _PATH_ROUND.match(last)
    if found is None:
        return url
    return parts._replace(path=f"{head}/{found['word']}-{number}").geturl()


_SEASON_SEGMENT = re.compile(r"^(?P<first>\d{4})(?P<sep>[-_/]?)(?P<second>\d{2}|\d{4})$")


def _earlier(value: str) -> str | None:
    """The season before "2025-26", "2025-2026", "20252026" or "2026"."""
    if re.fullmatch(r"(19|20)\d{2}", value):
        return str(int(value) - 1)
    found = _SEASON_SEGMENT.match(value)
    if found is None:
        return None
    first, second = int(found["first"]), int(found["second"])
    if len(found["second"]) == 2 and second != (first + 1) % 100:
        return None
    if len(found["second"]) == 4 and second != first + 1:
        return None
    later = f"{second - 1:02d}" if len(found["second"]) == 2 else str(second - 1)
    if later == "-1":
        later = "99"
    return f"{first - 1}{found['sep']}{later}"


def previous_season(url: str) -> str | None:
    """The same resource for the season before, when the URL names its season plainly.

    A path segment ("/2026-27/") or a query parameter named for the season
    ("season=2026", "season=20262027") is stepped back; opaque season ids
    (DFL-SEA-…, UUIDs) are not guessed.
    """
    from urllib.parse import parse_qsl, urlencode

    parts = urlsplit(url)
    segments = parts.path.split("/")
    for index, segment in enumerate(segments):
        if _SEASON_SEGMENT.match(segment) and (earlier := _earlier(segment)):
            segments[index] = earlier
            return parts._replace(path="/".join(segments)).geturl()
    query = parse_qsl(parts.query, keep_blank_values=True)
    for index, (key, value) in enumerate(query):
        if "season" in _key_words(key) and (earlier := _earlier(value)):
            query[index] = (key, earlier)
            return parts._replace(query=urlencode(query, safe=":[]")).geturl()
    return None


def round_values(document: object) -> set[int]:
    """The round or week numbers the match records of a JSON document name."""
    found: set[int] = set()
    stack: list[tuple[object, int]] = [(document, 0)]
    while stack and len(found) <= MAX_ROUNDS:
        node, depth = stack.pop()
        if depth > official_formats.MAX_JSON_DEPTH:
            continue
        if isinstance(node, dict):
            for key, value in node.items():
                if key.casefold() in _ROUND_KEYS and isinstance(value, int):
                    found.add(value)
                elif isinstance(value, dict | list):
                    stack.append((value, depth + 1))
        elif isinstance(node, list):
            stack.extend((value, depth + 1) for value in node)
    return found


def next_page(url: str, document: object) -> str | None:
    """The request for the page after this one, from the cursor the response gives.

    Two cursor shapes are read: ``pagination._next`` (pulselive, request param
    ``_next``) and ``meta.page_token`` (request param ``page_token``), plus a
    ``next`` link on the same host and path. Anything else is one page.
    """
    if not isinstance(document, dict):
        return None
    following: str | None = None

    def part(key: str) -> dict[str, Any]:
        value = document.get(key)
        return value if isinstance(value, dict) else {}

    pagination, meta, links = part("pagination"), part("meta"), part("links")
    if isinstance(cursor := pagination.get("_next"), str) and cursor:
        following = with_query(url, "_next", cursor)
    elif isinstance(cursor := meta.get("page_token"), str) and cursor:
        following = with_query(url, "page_token", cursor)
    elif isinstance(link := links.get("next") or document.get("next"), str) and link:
        target, here = urlsplit(urljoin(url, link)), urlsplit(url)
        if (target.scheme, target.hostname, target.path) == (here.scheme, here.hostname, here.path):
            following = target.geturl()
    return following if following and following != url else None


# Publisher routes that serve one round of one season per URL without linking
# them from their pages. LaLiga's locale-free /resultados/ pages are allowed by
# its robots file (the /en-GB/ ones are not) and carry fixtures, scores and
# referees in the page; its subscription API is not used.
SEASON_ROUTES: dict[tuple[str, str], str] = {
    ("laliga", "primera"): "https://www.laliga.com/laliga-easports/resultados/{season}/jornada-1",
    (
        "laliga",
        "segunda",
    ): "https://www.laliga.com/laliga-hypermotion/resultados/{season}/jornada-1",
}


def season_label(today: date) -> str:
    """The August-to-May season running on ``today``, written 2026-27."""
    year = today.year if today.month >= 7 else today.year - 1
    return f"{year}-{(year + 1) % 100:02d}"


def season_route(publisher: str, scope: str, today: date) -> str | None:
    """The first round of the current season for a scope read round by round."""
    template = SEASON_ROUTES.get((publisher, scope))
    return template.format(season=season_label(today)) if template else None


def recenter(url: str, today: date) -> str:
    """The same date-windowed API call over a window of the same length around today.

    A resource stored with absolute dates would drift out of season; each
    acquisition reads the window around the day it runs.
    """
    window = date_window(url)
    if window is None:
        return url
    span = window[1] - window[0]
    begin = today - span // 2
    return rewindow(url, begin, begin + span)


@dataclass(frozen=True)
class ApiFamily:
    """A match API several publishers' pages name, with the parameters a page gives it.

    A page that names ``base`` and every parameter yields the endpoint, which is
    then read and verified like any other candidate.
    """

    base: str
    template: str
    parameters: Mapping[str, re.Pattern[bytes]]
    window: timedelta
    # The basis of the scores the reader takes from this API, when the API states it.
    score_basis: str | None = None
    basis_evidence: str = ""


API_FAMILIES = (
    # UEFA competition pages name match.uefa.com with their competition and season.
    ApiFamily(
        base="https://match.uefa.com/",
        template=(
            "https://match.uefa.com/v5/matches?competitionId={competitionId}"
            "&seasonYear={seasonYear}&fromDate={from}&toDate={to}&limit=200&offset=0&order=ASC"
        ),
        parameters={
            "competitionId": re.compile(rb"competitionId\s*=\s*'(\d{1,5})'"),
            "seasonYear": re.compile(rb"seasonYear(?:&quot;|\")\s*:\s*(\d{4})"),
        },
        # About 22 KB a match: a six-week window stays within the 2 MB read limit
        # even in the busiest weeks of a league phase.
        window=timedelta(days=21),
        # Records give score.regular (after 90 minutes) apart from score.total;
        # the reader takes regular, and keeps no result when penalties decided.
        score_basis="REGULATION_90",
        basis_evidence="match.uefa.com v5 score.regular is the score after 90 minutes",
    ),
)


def family_endpoints(raw: bytes, today: date) -> list[str]:
    """Match API endpoints that known API families build from a publisher page."""
    found = []
    for family in API_FAMILIES:
        if family.base.encode() not in raw:
            continue
        values: dict[str, str] = {}
        for name, pattern in family.parameters.items():
            match = pattern.search(raw)
            if match is None:
                break
            values[name] = match[1].decode()
        else:
            values |= {
                "from": (today - family.window).isoformat(),
                "to": (today + family.window).isoformat(),
            }
            found.append(family.template.format(**values))
    return found


def family_basis(url: str) -> tuple[str, str] | None:
    """The score basis (and why) a known API family states for a resource URL."""
    for family in API_FAMILIES:
        if url.startswith(family.base) and family.score_basis:
            return family.score_basis, family.basis_evidence
    return None


# --- Team directories ---------------------------------------------------------

MAX_DIRECTORY = 2000
_SWITCH = re.compile(rb'((?:case"[A-Za-z0-9_-]{8,40}":)+)return"([a-z][a-z0-9-]{2,60})"')
_CASE = re.compile(rb'case"([A-Za-z0-9_-]{8,40})":')
_TEAM_NAMES = ("name", "officialName", "teamName", "displayName", "shortName", "clubName")


def team_directory_from(documents: Iterable[bytes]) -> dict[str, str]:
    """Team id -> name pairs a publisher's responses and scripts carry.

    JSON objects with an id and a name give names; a minified script switch
    (``case"<id>":return"<club-slug>"``) gives slugs, used only when no JSON
    names the id. A directory only names ids; it never creates a match.
    """
    from football.product import official_formats

    named: dict[str, str] = {}
    slugs: dict[str, str] = {}
    for raw in documents:
        for found in _SWITCH.finditer(raw[: 4 * 1024 * 1024]):
            slug = found[2].decode().replace("-", " ")
            for case in _CASE.finditer(found[1]):
                slugs.setdefault(case[1].decode(), slug)
        for document in official_formats.json_documents(raw):
            for node in official_formats._walk(document):
                identifier, name = (
                    node.get("id"),
                    next(
                        (node[key] for key in _TEAM_NAMES if isinstance(node.get(key), str)), None
                    ),
                )
                if isinstance(identifier, str | int) and name and len(node) <= 40:
                    named.setdefault(str(identifier), name)
    directory = slugs | named
    return dict(list(directory.items())[:MAX_DIRECTORY])
