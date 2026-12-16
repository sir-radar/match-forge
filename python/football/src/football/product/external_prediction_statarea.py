"""Statarea public external-prediction adapter."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from urllib.parse import urljoin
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

STATAREA_BASE_URL = "https://www.statarea.com"
_PROBABILITY_KEYS: tuple[str, ...] = (
    "1",
    "X",
    "2",
    "H1",
    "HX",
    "H2",
    "1.5",
    "2.5",
    "3.5",
    "BTS",
    "OTS",
)
_DATETIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})$")
_META_DATE_RE = re.compile(r'name=["\']pubdate["\']\s+content=["\'](\d{4}-\d{2}-\d{2})["\']', re.I)
_TIP_ALIASES = {
    "OTS": "NG",
    "BTS": "GG",
    "O1.5": "Over 1.5",
    "O2.5": "Over 2.5",
    "O3.5": "Over 3.5",
    "U1.5": "Under 1.5",
    "U2.5": "Under 2.5",
    "U3.5": "Under 3.5",
}


@dataclass(frozen=True, slots=True)
class StatareaMatchProbabilities:
    """Genuine published percentage probabilities and community votes for one Statarea match."""

    provider_fixture_id: str
    prediction_date: date
    competition: str
    home_team: str
    away_team: str
    tip: str
    probabilities: dict[str, int]
    likes_positive: int | None = None
    likes_negative: int | None = None


@dataclass(frozen=True, slots=True)
class StatareaExpertPick:
    """Expert-attributed Statarea prediction from /expert pages."""

    expert_name: str
    prediction_date: date
    competition: str
    home_team: str
    away_team: str
    selection: str
    source_page: str


def statarea_page_url(target: date, today: date) -> str:
    """Return the Statarea daily or historical listing URL."""
    return f"{STATAREA_BASE_URL}/predictions/date/{target.isoformat()}/competition"


def parse_statarea(
    html: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str] | None = None,
) -> tuple[ImportedPrediction, ...]:
    """Parse Statarea's daily predictions page and verify its date."""
    root = _tree(html)
    competitions = _elements(root, tag="div", class_name="competition")
    if not competitions:
        if "statarea" not in html.casefold():
            raise ParserBrokenError("Statarea competition blocks were not found")
        _verify_meta_date(html, prediction_date)
        return ()

    rows: list[ImportedPrediction] = []
    seen_dates: set[date] = set()
    for comp_el in competitions:
        comp_name = _competition_name(comp_el)
        for match_el in _elements(comp_el, tag="div", class_name="match"):
            parsed, match_date = _parse_match_element(
                match_el=match_el,
                competition=comp_name,
                prediction_date=prediction_date,
                source_page=source_page,
                rejected=rejected,
            )
            if match_date is not None:
                seen_dates.add(match_date)
            if parsed is not None:
                rows.append(parsed)

    if seen_dates and prediction_date not in seen_dates:
        found = ", ".join(sorted(d.isoformat() for d in seen_dates))
        raise SourceDateMismatchError(
            f"Statarea page dates [{found}] do not match {prediction_date}"
        )
    if not seen_dates:
        _verify_meta_date(html, prediction_date)
    return tuple(rows)


def parse_statarea_probabilities(
    html: str, prediction_date: date
) -> tuple[StatareaMatchProbabilities, ...]:
    """Extract Statarea's 11 published probability columns and community votes per match."""
    root = _tree(html)
    out: list[StatareaMatchProbabilities] = []
    for comp_el in _elements(root, tag="div", class_name="competition"):
        comp_name = _competition_name(comp_el)
        for match_el in _elements(comp_el, tag="div", class_name="match"):
            fixture_id = match_el.attrs.get("id", "").strip()
            teams = _extract_teams(match_el)
            tip = _extract_tip(match_el)
            probs = _extract_probabilities(match_el)
            if not fixture_id or teams is None or not tip or not probs:
                continue
            likes_pos, likes_neg = _extract_likes(match_el)
            out.append(
                StatareaMatchProbabilities(
                    provider_fixture_id=fixture_id,
                    prediction_date=prediction_date,
                    competition=comp_name,
                    home_team=teams[0],
                    away_team=teams[1],
                    tip=tip,
                    probabilities=probs,
                    likes_positive=likes_pos,
                    likes_negative=likes_neg,
                )
            )
    return tuple(out)


def parse_statarea_expert(
    html: str,
    prediction_date: date,
    expert_name: str,
    source_page: str,
) -> tuple[StatareaExpertPick, ...]:
    """Extract expert-attributed predictions while preserving author attribution."""
    root = _tree(html)
    picks: list[StatareaExpertPick] = []
    for comp_el in _elements(root, tag="div", class_name="competition"):
        comp_name = _competition_name(comp_el)
        for match_el in _elements(comp_el, tag="div", class_name="match"):
            teams = _extract_teams(match_el)
            tip = _extract_tip(match_el)
            if teams is None or not tip:
                continue
            picks.append(
                StatareaExpertPick(
                    expert_name=expert_name.strip(),
                    prediction_date=prediction_date,
                    competition=comp_name,
                    home_team=teams[0],
                    away_team=teams[1],
                    selection=tip,
                    source_page=source_page,
                )
            )
    return tuple(picks)


def _verify_meta_date(html: str, prediction_date: date) -> None:
    match = _META_DATE_RE.search(html)
    if match is None:
        return
    try:
        meta_date = date.fromisoformat(match[1])
    except ValueError:
        return
    if meta_date != prediction_date:
        raise SourceDateMismatchError(
            f"Statarea pubdate {meta_date} does not match {prediction_date}"
        )


def _competition_name(comp_el: Element) -> str:
    header = _first(comp_el, tag="div", class_name="header")
    if header is not None:
        name_el = _first(header, tag="div", class_name="name")
        if name_el is not None:
            return _text(name_el)
    name_el = _first(comp_el, tag="div", class_name="name")
    return _text(name_el) if name_el is not None else ""


def _parse_match_element(
    *,
    match_el: Element,
    competition: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str] | None,
) -> tuple[ImportedPrediction | None, date | None]:
    fixture_id = match_el.attrs.get("id", "").strip() or None
    teams = _extract_teams(match_el)
    if teams is None or not competition:
        _rejected_row(rejected, "missing fixture metadata")
        return None, None
    home_team, away_team = teams

    kickoff_text, local_date, kickoff_at = _extract_kickoff(match_el)
    match_date = kickoff_at.date() if kickoff_at is not None else local_date
    if (
        match_date is not None
        and local_date is not None
        and prediction_date not in {local_date, match_date}
    ):
        _rejected_row(rejected, "match date mismatch")
        return None, match_date
    tip = _extract_tip(match_el)
    if not tip:
        _rejected_row(rejected, "missing prediction tip")
        return None, match_date

    raw_input = _TIP_ALIASES.get(tip.upper(), tip)
    pred = _mapped_prediction(
        source_page=source_page,
        prediction_date=prediction_date,
        original_date_text=kickoff_text or prediction_date.isoformat(),
        competition=competition,
        home_team=home_team,
        away_team=away_team,
        raw_selection=raw_input,
        original_selection=tip,
        provider_code="statarea",
    )
    if pred is None:
        _rejected_row(rejected, "empty prediction tip")
        return None, match_date

    ref_url = _extract_reference_url(match_el, source_page)
    return (
        replace(
            pred,
            provider_code="statarea" if fixture_id else None,
            provider_fixture_id=fixture_id,
            fixture_reference_url=ref_url,
            kickoff_at=kickoff_at,
            source_timezone="Europe/Berlin" if kickoff_at is not None else None,
            source_kickoff_text=kickoff_text,
        ),
        match_date,
    )


def _extract_teams(match_el: Element) -> tuple[str, str] | None:
    host_el = _first(match_el, tag="div", class_name="hostteam")
    guest_el = _first(match_el, tag="div", class_name="guestteam")
    if host_el is None or guest_el is None:
        return None
    host_name_el = _first(host_el, tag="div", class_name="name")
    guest_name_el = _first(guest_el, tag="div", class_name="name")
    home = _text(host_name_el) if host_name_el is not None else ""
    away = _text(guest_name_el) if guest_name_el is not None else ""
    if not home or not away:
        return None
    return home, away


def _extract_kickoff(match_el: Element) -> tuple[str | None, date | None, datetime | None]:
    teams_el = _first(match_el, tag="div", class_name="teams")
    if teams_el is not None:
        own_header = _first(teams_el, tag="div", class_name="ownheader")
        if own_header is not None:
            text = _text(own_header)
            if match := _DATETIME_RE.fullmatch(text):
                parsed_date = date.fromisoformat(match[1])
                dt = (
                    datetime.strptime(text, "%Y-%m-%d %H:%M")
                    .replace(tzinfo=ZoneInfo("Europe/Berlin"))
                    .astimezone(UTC)
                )
                return text, parsed_date, dt
    return None, None, None


def _extract_tip(match_el: Element) -> str:
    tip_el = _first(match_el, tag="div", class_name="tip")
    if tip_el is None:
        return ""
    val_el = _first(tip_el, tag="div", class_name="value")
    if val_el is None:
        return ""
    return _text(val_el)


def _extract_probabilities(match_el: Element) -> dict[str, int]:
    coefrow = _first(match_el, tag="div", class_name="coefrow")
    if coefrow is None:
        return {}
    boxes = [
        child for child in coefrow.children if child.tag == "div" and _has_class(child, "coefbox")
    ]
    if len(boxes) != len(_PROBABILITY_KEYS):
        return {}
    probs: dict[str, int] = {}
    for key, box in zip(_PROBABILITY_KEYS, boxes, strict=True):
        val_el = _first(box, tag="div", class_name="value")
        raw = _text(val_el) if val_el is not None else _text(box)
        if raw.isdigit():
            probs[key] = int(raw)
    return probs


def _extract_likes(match_el: Element) -> tuple[int | None, int | None]:
    pos_el = _first(match_el, tag="div", class_name="likepositive")
    neg_el = _first(match_el, tag="div", class_name="likenegative")
    pos_val = _first(pos_el, tag="div", class_name="value") if pos_el is not None else None
    neg_val = _first(neg_el, tag="div", class_name="value") if neg_el is not None else None
    pos = int(_text(pos_val)) if pos_val is not None and _text(pos_val).isdigit() else None
    neg = int(_text(neg_val)) if neg_val is not None and _text(neg_val).isdigit() else None
    return pos, neg


def _extract_reference_url(match_el: Element, source_page: str) -> str | None:
    for anchor in _elements(match_el, tag="a"):
        href = anchor.attrs.get("href", "").strip()
        if "/match/info/" in href:
            return urljoin(source_page, href)
    for anchor in _elements(match_el, tag="a"):
        href = anchor.attrs.get("href", "").strip()
        if "/compare/teams/" in href:
            return urljoin(source_page, href)
    return None
