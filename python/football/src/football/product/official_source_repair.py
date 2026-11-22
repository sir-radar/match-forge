"""Repair guidance recorded by official-source inspection.

Inspection keeps the exact bytes it read. From those bytes this module derives
what an Admin needs to fix a scope whose resource does not parse: the tables on
the page (with a suggested declarative mapping for a results table), the
publisher's own links that look more specific to the competition, and a
concrete development task. Everything here is advisory: a suggested link is
unverified until an Admin saves it and inspection reads it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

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
