"""EaglePredict public external-prediction adapter."""

from __future__ import annotations

import html as html_lib
import json
import re
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, time
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from football.product.external_prediction_sources import (
    Element,
    ParserBrokenError,
    SourceDateMismatchError,
    _elements,
    _first,
    _has_class,
    _mapped_prediction,
    _rejected_row,
    _text,
    _tree,
)
from football.product.external_predictions import ImportedPrediction

EAGLEPREDICT_BASE_URL = "https://eaglepredict.com"
EAGLEPREDICT_MARKET_SLUGS: tuple[str, ...] = (
    "straight-win",
    "draw",
    "double-chance",
    "both-teams-to-score",
    "over-15",
    "over-25-goals",
    "under-35-goals",
    "under-45",
    "correct-score",
    "dnb",
    "half-time-full-time",
    "handicap",
    "win-either-halves",
    "most-scoring-halves",
    "multigoals",
    "over-95-corners",
    "under-95-corners",
)

_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_HANDICAP_RE = re.compile(r"^handicap:\s*(.+?)\s*\(([+-]?\d+(?:\.\d+)?)\)$", re.IGNORECASE)
_HALF_WIN_RE = re.compile(r"^(1st|2nd)\s+half\s+(.+?)\s+win$", re.IGNORECASE)
_CORRECT_SCORE_PREFIX_RE = re.compile(r"^correct\s+score:\s*", re.IGNORECASE)
_DNB_PREFIX_RE = re.compile(r"^dnb:\s*(.+?)\s+win$", re.IGNORECASE)
_DC_PREFIX_RE = re.compile(r"^double\s+chance:\s*(.+)$", re.IGNORECASE)
_COMP_TRAILING_DATE_RE = re.compile(
    r"\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s*-\s*(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})$",
    re.IGNORECASE,
)


def eaglepredict_page_url(target: date, today: date) -> str | None:
    """Return the primary EaglePredict listing URL for today's predictions."""
    if target != today:
        return None
    return f"{EAGLEPREDICT_BASE_URL}/predictions/straight-win/"


def eaglepredict_market_urls(base_url: str = EAGLEPREDICT_BASE_URL) -> tuple[str, ...]:
    """Return all supported EaglePredict market page URLs."""
    root = base_url.rstrip("/")
    return tuple(f"{root}/predictions/{slug}/" for slug in EAGLEPREDICT_MARKET_SLUGS)


def parse_eaglepredict(
    html: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str] | None = None,
) -> tuple[ImportedPrediction, ...]:
    """Parse an EaglePredict market page, verifying its Livewire selectedDate."""
    snapshot = _extract_livewire_snapshot(html)
    selected_date_raw = snapshot.get("selectedDate")
    if not isinstance(selected_date_raw, str):
        raise ParserBrokenError("EaglePredict wire:snapshot selectedDate was not found")
    try:
        page_date = date.fromisoformat(selected_date_raw)
    except ValueError as error:
        raise ParserBrokenError(
            f"EaglePredict selectedDate is invalid: {selected_date_raw}"
        ) from error
    if page_date != prediction_date:
        raise SourceDateMismatchError(
            f"EaglePredict page date {page_date} does not match {prediction_date}"
        )

    timezone_name = snapshot.get("timezone")
    source_tz = (
        timezone_name if isinstance(timezone_name, str) and timezone_name else "Africa/Lagos"
    )
    market_hint = _market_hint_from_page(source_page, snapshot)

    root = _tree(html)
    events_by_pair = _extract_sports_events(root)
    cards = _find_match_cards(root)
    if not cards and not events_by_pair:
        # Valid empty market day (e.g., half-time-full-time with 0 fixtures).
        return ()

    rows: list[ImportedPrediction] = []
    for card, competition, header_date in cards:
        parsed = _parse_match_card(
            card=card,
            competition=competition,
            header_date=header_date,
            prediction_date=prediction_date,
            original_date_text=selected_date_raw,
            source_page=source_page,
            source_tz=source_tz,
            market_hint=market_hint,
            events_by_pair=events_by_pair,
            rejected=rejected,
        )
        if parsed is not None:
            rows.append(parsed)
    return tuple(rows)


def _extract_livewire_snapshot(html: str) -> dict[str, object]:
    for match in re.finditer(r'wire:snapshot="([^"]+)"', html):
        raw = html_lib.unescape(match.group(1))
        try:
            payload = json.loads(raw)
        except ValueError:
            continue
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict) and "selectedDate" in data:
            return data
    raise ParserBrokenError("EaglePredict Livewire prediction snapshot was not found")


def _market_hint_from_page(source_page: str, snapshot: dict[str, object]) -> str | None:
    path_parts = [p for p in urlsplit(source_page).path.split("/") if p]
    if len(path_parts) >= 2 and path_parts[0] == "predictions":
        return path_parts[1]
    filters = snapshot.get("filters")
    if isinstance(filters, list) and filters and isinstance(filters[0], dict):
        market = filters[0].get("market")
        if isinstance(market, str) and market.startswith("Prediction - "):
            return market.removeprefix("Prediction - ").strip()
    return None


def _extract_sports_events(root: Element) -> dict[tuple[str, str], tuple[datetime | None, str]]:
    events: dict[tuple[str, str], tuple[datetime | None, str]] = {}
    for script in _elements(root, tag="script"):
        if script.attrs.get("type", "").strip().lower() != "application/ld+json":
            continue
        raw = _text(script)
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except ValueError:
            continue
        for item in _iter_ld_objects(payload):
            if item.get("@type") != "SportsEvent":
                continue
            home = _ld_name(item.get("homeTeam"))
            away = _ld_name(item.get("awayTeam"))
            if not home or not away:
                continue
            kickoff = _parse_iso_utc(item.get("startDate"))
            league = _ld_name(item.get("location")) or ""
            events[(home.casefold(), away.casefold())] = (kickoff, league)
    return events


def _iter_ld_objects(payload: object) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    if isinstance(payload, dict):
        out.append(payload)
        for key in ("itemListElement", "@graph"):
            if key in payload:
                out.extend(_iter_ld_objects(payload[key]))
    elif isinstance(payload, list):
        for item in payload:
            out.extend(_iter_ld_objects(item))
    return out


def _ld_name(value: object) -> str | None:
    if isinstance(value, dict):
        name = value.get("name")
        return name.strip() if isinstance(name, str) and name.strip() else None
    return None


def _parse_iso_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _parse_header_date(raw: str) -> date | None:
    match = _COMP_TRAILING_DATE_RE.search(raw)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%d %b %Y").date()
    except ValueError:
        return None


def _find_match_cards(root: Element) -> list[tuple[Element, str, date | None]]:
    """Pair each match card container (holding data-f-id) with its competition header & date."""
    cards: list[tuple[Element, str, date | None]] = []
    current_competition = ""
    current_header_date: date | None = None

    def visit(el: Element) -> None:
        nonlocal current_competition, current_header_date
        # Competition headers appear as links to /predictions/league/<slug>/
        if el.tag == "a" and "/predictions/league/" in el.attrs.get("href", ""):
            raw_text = _text(el)
            header_date = _parse_header_date(raw_text)
            comp_text = _COMP_TRAILING_DATE_RE.sub("", raw_text).strip()
            if comp_text:
                current_competition = comp_text
                current_header_date = header_date
        if _first_with_attr(el, "data-f-id") is not None and _has_direct_prediction_badge(el):
            cards.append((el, current_competition, current_header_date))
            return
        for child in el.children:
            visit(child)

    visit(root)
    return cards


def _first_with_attr(element: Element, attr: str) -> Element | None:
    if attr in element.attrs:
        return element
    for child in element.children:
        found = _first_with_attr(child, attr)
        if found is not None:
            return found
    return None


def _has_direct_prediction_badge(element: Element) -> bool:
    # A card wrapper contains exactly one data-f-id row and one .btn-prediction-calendar badge.
    fids = [el for el in _elements(element) if "data-f-id" in el.attrs]
    if len(fids) != 1:
        return False
    return _first(element, class_name="btn-prediction-calendar") is not None


def _parse_match_card(
    *,
    card: Element,
    competition: str,
    header_date: date | None = None,
    prediction_date: date,
    original_date_text: str,
    source_page: str,
    source_tz: str,
    market_hint: str | None,
    events_by_pair: dict[tuple[str, str], tuple[datetime | None, str]],
    rejected: Counter[str] | None,
) -> ImportedPrediction | None:
    row_el = _first_with_attr(card, "data-f-id")
    if row_el is None:
        _rejected_row(rejected, "missing fixture container")
        return None
    provider_fixture_id = row_el.attrs.get("data-f-id", "").strip() or None

    home_el = _first(row_el, tag="div", class_name="text-right")
    away_el = _find_away_team_div(row_el)
    home_team = _text(home_el) if home_el is not None else ""
    away_team = _text(away_el) if away_el is not None else ""
    if not home_team or not away_team:
        _rejected_row(rejected, "missing team names")
        return None

    event_info = events_by_pair.get((home_team.casefold(), away_team.casefold()))
    comp = competition or (event_info[1] if event_info else "")
    if not comp:
        _rejected_row(rejected, "missing competition")
        return None

    badge = _first(card, class_name="btn-prediction-calendar")
    raw_badge = _text(badge) if badge is not None else ""
    if not raw_badge:
        _rejected_row(rejected, "missing prediction selection")
        return None

    normalized_input = _normalize_eaglepredict_selection(raw_badge, home_team, away_team)
    pred = _mapped_prediction(
        source_page=source_page,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        competition=comp,
        home_team=home_team,
        away_team=away_team,
        raw_selection=normalized_input,
        original_selection=raw_badge,
        provider_code="eaglepredict",
        market_hint=market_hint,
    )
    if pred is None:
        _rejected_row(rejected, "empty prediction selection")
        return None

    kickoff_text = _extract_kickoff_text(row_el)
    event_kickoff = event_info[0] if event_info else None
    if event_kickoff is not None:
        try:
            local_tz = ZoneInfo(source_tz)
        except Exception:
            local_tz = ZoneInfo("Africa/Lagos")
        if prediction_date not in {event_kickoff.date(), event_kickoff.astimezone(local_tz).date()}:
            _rejected_row(rejected, "section date mismatch")
            return None
    elif header_date is not None and header_date != prediction_date:
        _rejected_row(rejected, "section date mismatch")
        return None
    kickoff_at = (
        event_kickoff
        if event_kickoff is not None
        else _local_kickoff_utc(prediction_date, kickoff_text, source_tz)
    )
    ref_url = _extract_match_url(card, source_page)
    return replace(
        pred,
        provider_code="eaglepredict" if provider_fixture_id else None,
        provider_fixture_id=provider_fixture_id,
        fixture_reference_url=ref_url,
        kickoff_at=kickoff_at,
        source_timezone=source_tz,
        source_kickoff_text=kickoff_text,
    )


def _find_away_team_div(row_el: Element) -> Element | None:
    # The away team container is the third grid column containing an <img> and a team <div>.
    cols = [c for c in row_el.children if c.tag == "div"]
    if len(cols) >= 3:
        away_col = cols[2]
        for child in away_col.children:
            if child.tag == "div" and not _has_class(child, "text-xs") and _text(child):
                return child
    return None


def _extract_kickoff_text(row_el: Element) -> str | None:
    for p in _elements(row_el, tag="p"):
        txt = _text(p)
        if _TIME_RE.fullmatch(txt):
            return txt
    return None


def _local_kickoff_utc(
    prediction_date: date, kickoff_text: str | None, source_tz: str
) -> datetime | None:
    if not kickoff_text:
        return None
    match = _TIME_RE.fullmatch(kickoff_text)
    if match is None:
        return None
    try:
        tz = ZoneInfo(source_tz)
    except Exception:
        tz = ZoneInfo("Africa/Lagos")
    local_dt = datetime.combine(prediction_date, time(int(match[1]), int(match[2])), tzinfo=tz)
    return local_dt.astimezone(UTC)


def _extract_match_url(card: Element, source_page: str) -> str | None:
    for anchor in _elements(card, tag="a"):
        href = anchor.attrs.get("href", "").strip()
        if "/predictions/match/" in href:
            return urljoin(source_page, href)
    return None


def _normalize_eaglepredict_selection(raw_badge: str, home_team: str, away_team: str) -> str:
    """Map team-named badges to side-neutral tokens while keeping original_selection."""
    text = " ".join(raw_badge.split())
    folded = text.casefold()
    home_f = home_team.casefold()
    away_f = away_team.casefold()

    if folded == f"{home_f} win":
        return "1"
    if folded == f"{away_f} win":
        return "2"

    for helper in (
        _normalize_dnb_selection,
        _normalize_dc_selection,
        _normalize_handicap_selection,
        _normalize_half_win_selection,
    ):
        mapped = helper(text, home_f, away_f)
        if mapped is not None:
            return mapped

    if _CORRECT_SCORE_PREFIX_RE.match(text):
        return _CORRECT_SCORE_PREFIX_RE.sub("", text).strip()
    return text


def _normalize_dnb_selection(text: str, home_f: str, away_f: str) -> str | None:
    dnb = _DNB_PREFIX_RE.fullmatch(text)
    if dnb is None:
        return None
    team_f = dnb[1].strip().casefold()
    return "DNB 1" if team_f == home_f else "DNB 2" if team_f == away_f else None


def _normalize_dc_selection(text: str, home_f: str, away_f: str) -> str | None:
    dc = _DC_PREFIX_RE.fullmatch(text)
    if dc is None:
        return None
    body = dc[1].strip()
    body_f = body.casefold()
    if body_f in {"home or draw", "1x", f"{home_f} or draw"}:
        return "1X"
    if body_f in {"draw or away", "away or draw", "x2", f"draw or {away_f}", f"{away_f} or draw"}:
        return "X2"
    if body_f in {"home or away", "12", f"{home_f} or {away_f}", f"{away_f} or {home_f}"}:
        return "12"
    return body


def _normalize_handicap_selection(text: str, home_f: str, away_f: str) -> str | None:
    ah = _HANDICAP_RE.fullmatch(text)
    if ah is None:
        return None
    team_f = ah[1].strip().casefold()
    line = ah[2].strip()
    if not line.startswith(("+", "-")):
        line = f"+{line}"
    if team_f in {home_f, "home", "1"}:
        return f"AH Home {line}"
    if team_f in {away_f, "away", "2"}:
        return f"AH Away {line}"
    return None


def _normalize_half_win_selection(text: str, home_f: str, away_f: str) -> str | None:
    half_win = _HALF_WIN_RE.fullmatch(text)
    if half_win is None:
        return None
    prefix = "1H" if half_win[1].casefold() == "1st" else "2H"
    team_f = half_win[2].strip().casefold()
    return f"{prefix} 1" if team_f == home_f else f"{prefix} 2" if team_f == away_f else None
