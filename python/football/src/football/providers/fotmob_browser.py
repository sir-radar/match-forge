"""Path C rendered browser extraction and cross-path reconciliation for FotMob.

Reuses ``official_source_browser.render`` (robots.txt, public-IP DNS guard,
host-wide exclusive browser lock, and bounded Chromium memory/network rules).
Never forges API signatures or bypasses access controls.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from football.product.official_source_browser import Document, render
from football.providers.base import ProviderFetchError
from football.providers.fotmob import (
    BROWSER_DOM,
    FotmobPayloadError,
    FotmobResponse,
    _page_props,
)

_WEB_BASE_URL = "https://www.fotmob.com"
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_MATCH_LINK_RE = re.compile(r'href="/matches/[^"]+/(\d{1,20})(?:#[^"]*)?"')
_SEASON_OPT_RE = re.compile(
    r"<option[^>]*>\s*(\d{4}(?:/\d{4})?(?:\s*-\s*(?:Apertura|Clausura))?)\s*</option>"
)


def _strip_tags(text: str) -> str:
    return " ".join(html_lib.unescape(_TAG_RE.sub(" ", text)).split())


def extract_dom_league_summary(rendered_html: bytes) -> dict[str, Any]:
    """Extract visible league heading, season options, and match IDs from rendered DOM."""
    text = rendered_html.decode("utf-8", errors="replace")
    h1_match = _H1_RE.search(text)
    title_match = _TITLE_RE.search(text)
    heading = _strip_tags(h1_match.group(1)) if h1_match else None
    title = _strip_tags(title_match.group(1)) if title_match else None
    seasons = list(dict.fromkeys(_SEASON_OPT_RE.findall(text)))
    match_ids = list(dict.fromkeys(_MATCH_LINK_RE.findall(text)))
    return {
        "heading": heading or None,
        "title": title or None,
        "seasons": seasons,
        "visible_match_ids": match_ids,
    }


def _rendered_html_doc(documents: Sequence[Document]) -> Document:
    for doc in documents:
        if doc.method == "RENDER":
            return doc
    raise FotmobPayloadError("FotMob browser render produced no HTML document")


def _captured_json_payloads(documents: Sequence[Document]) -> list[tuple[str, Mapping[str, Any]]]:
    payloads: list[tuple[str, Mapping[str, Any]]] = []
    for doc in documents:
        if doc.method not in {"GET", "POST"} or "json" not in doc.content_type:
            continue
        try:
            parsed = json.loads(doc.raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(parsed, Mapping):
            payloads.append((doc.url, parsed))
    return payloads


def fetch_league_via_browser(
    league_id: str,
    season: str | None = None,
    *,
    render_fn: Callable[[str], Sequence[Document]] = render,
) -> FotmobResponse:
    """Render a FotMob public league page and extract structured + DOM data."""
    url = f"{_WEB_BASE_URL}/leagues/{league_id}"
    if season:
        url += "?" + urlencode({"season": season})
    try:
        docs = render_fn(url)
    except Exception as error:
        if isinstance(error, (FotmobPayloadError, ProviderFetchError)):
            raise
        raise ProviderFetchError(f"FotMob browser render failed: {error}") from error
    html_doc = _rendered_html_doc(docs)
    dom_summary = extract_dom_league_summary(html_doc.raw)
    props: dict[str, Any] = {}
    try:
        props = dict(_page_props(html_doc.raw, f"/leagues/{league_id}"))
    except FotmobPayloadError:
        for _, payload in _captured_json_payloads(docs):
            if isinstance(payload.get("details"), Mapping) and isinstance(
                payload.get("fixtures"), Mapping
            ):
                props = dict(payload)
                break
    if not props and not dom_summary["visible_match_ids"]:
        raise FotmobPayloadError(f"FotMob browser render found no league data for {league_id}")
    data: dict[str, Any] = {
        **{k: v for k, v in props.items() if k not in {"appFallback", "seo"}},
        "_browser_dom": dom_summary,
    }
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return FotmobResponse(
        resource_url=html_doc.url or url,
        fetched_at=datetime.now(UTC),
        sha256=hashlib.sha256(raw).hexdigest(),
        raw=raw,
        data=data,
        acquisition_method=BROWSER_DOM,
    )


def fetch_match_via_browser(
    match_id: str,
    *,
    render_fn: Callable[[str], Sequence[Document]] = render,
) -> FotmobResponse:
    """Render a FotMob public match page and extract structured + DOM data."""
    url = f"{_WEB_BASE_URL}/match/{match_id}"
    try:
        docs = render_fn(url)
    except Exception as error:
        if isinstance(error, (FotmobPayloadError, ProviderFetchError)):
            raise
        raise ProviderFetchError(f"FotMob browser match render failed: {error}") from error
    html_doc = _rendered_html_doc(docs)
    props: dict[str, Any] = {}
    try:
        props = dict(_page_props(html_doc.raw, f"/match/{match_id}"))
    except FotmobPayloadError:
        for _, payload in _captured_json_payloads(docs):
            if isinstance(payload.get("general"), Mapping) and isinstance(
                payload.get("content"), Mapping
            ):
                props = dict(payload)
                break
    if not isinstance(props.get("general"), Mapping):
        raise FotmobPayloadError(f"FotMob browser render found no match data for {match_id}")
    data = {k: v for k, v in props.items() if k not in {"appFallback", "seo", "nav"}}
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return FotmobResponse(
        resource_url=html_doc.url or url,
        fetched_at=datetime.now(UTC),
        sha256=hashlib.sha256(raw).hexdigest(),
        raw=raw,
        data=data,
        acquisition_method=BROWSER_DOM,
    )


def reconcile_fotmob_pathways(
    web_data: Mapping[str, Any],
    browser_data: Mapping[str, Any],
    *,
    entity_type: str = "league",
) -> dict[str, Any]:
    """Compare Path B (__NEXT_DATA__) against Path C (rendered DOM) for silent omissions."""
    discrepancies: list[str] = []
    recovered: dict[str, Any] = {}
    if entity_type == "league":
        web_matches = {
            str(m.get("id"))
            for m in (web_data.get("fixtures") or {}).get("allMatches", [])
            if isinstance(m, Mapping) and m.get("id") is not None
        }
        dom = browser_data.get("_browser_dom") or {}
        dom_matches = {str(mid) for mid in dom.get("visible_match_ids", [])}
        browser_matches = {
            str(m.get("id"))
            for m in (browser_data.get("fixtures") or {}).get("allMatches", [])
            if isinstance(m, Mapping) and m.get("id") is not None
        }
        missing_in_web = sorted((dom_matches | browser_matches) - web_matches)
        if missing_in_web:
            discrepancies.append(f"league_missing_matches:{len(missing_in_web)}")
            recovered["extra_match_ids"] = missing_in_web
        web_seasons = set(web_data.get("allAvailableSeasons") or [])
        dom_seasons = set(dom.get("seasons") or [])
        missing_seasons = sorted(dom_seasons - web_seasons)
        if missing_seasons:
            discrepancies.append(f"league_missing_seasons:{len(missing_seasons)}")
            recovered["extra_seasons"] = missing_seasons
        return {"discrepancies": discrepancies, "recovered": recovered}

    raw_web = web_data.get("content")
    web_content: Mapping[str, Any] = raw_web if isinstance(raw_web, Mapping) else {}
    raw_br = browser_data.get("content")
    br_content: Mapping[str, Any] = raw_br if isinstance(raw_br, Mapping) else {}
    for key in ("stats", "lineup", "shotmap", "matchFacts", "h2h", "momentum"):
        if not web_content.get(key) and br_content.get(key):
            discrepancies.append(f"match_missing_{key}")
            recovered[key] = br_content[key]
    return {"discrepancies": discrepancies, "recovered": recovered}
