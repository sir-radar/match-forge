"""SoccerVital and PredictZ public external-prediction adapters."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import UTC, date, datetime
from urllib.parse import urljoin, urlsplit

from football.product.external_prediction_sources import (
    Element,
    ParserBrokenError,
    _elements,
    _first,
    _has_class,
    _mapped_prediction,
    _rejected_row,
    _text,
    _tree,
    _walk,
)
from football.product.external_prediction_sources import (
    SourceDateMismatchError as SourceDateMismatchError,
)
from football.product.external_predictions import ImportedPrediction

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_ODDS_RE = re.compile(r"^\d+\.\d+$")
_SCORE_RE = re.compile(r"^(\d+)\s*[:-]\s*(\d+)$")
_TIME_RE = re.compile(r"^(?:[01]?\d|2[0-3]):[0-5]\d$")
_PREDICTZ_TIP_RE = re.compile(r"^(Home|Away|Draw)\s+(\d+)-(\d+)$", re.IGNORECASE)
_SOCCERVITAL_DATEPICKER_RE = re.compile(
    r"\.datepicker\(\s*['\"]setDate['\"]\s*,\s*['\"](\d{2})-(\d{2})-(\d{4})['\"]\s*\)"
)
_SOCCERVITAL_PAST_DAYS = -30
_SOCCERVITAL_FUTURE_DAYS = 2


def soccervital_page_url(target: date, today: date) -> str | None:
    """Return the SoccerVital daily listing URL if within its supported window."""
    offset = (target - today).days
    if offset < _SOCCERVITAL_PAST_DAYS or offset > _SOCCERVITAL_FUTURE_DAYS:
        return None
    if target == today:
        return "https://www.soccervital.com/"
    return f"https://www.soccervital.com/soccer-games/?date={target.strftime('%d-%m-%Y')}"


def predictz_page_url(target: date, today: date) -> str | None:
    """Return the PredictZ daily listing URL for today or a YYYYMMDD partition."""
    if target == today:
        return "https://www.predictz.com/predictions/"
    return f"https://www.predictz.com/predictions/{target.strftime('%Y%m%d')}/"


def find_predictz_all_games_url(html: str, target: date, base_url: str) -> str | None:
    """Return the full-day /all-games/ URL for target if linked on the listing."""
    expected_path = f"/predictions/{target.strftime('%Y%m%d')}/all-games/"
    root = _tree(html)
    for anchor in _elements(root, tag="a"):
        href = anchor.attrs.get("href", "").strip()
        if not href:
            continue
        resolved = urljoin(base_url, href)
        path = urlsplit(resolved).path.rstrip("/") + "/"
        if path == expected_path:
            return resolved
    return None


def extract_predictz_match_kickoff(html: str) -> datetime | None:
    """Extract UTC kickoff timestamp from PredictZ SportsEvent JSON-LD if present."""
    root = _tree(html)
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
        for item in _iter_json_ld_objects(payload):
            start_date = item.get("startDate")
            if item.get("@type") == "SportsEvent" and isinstance(start_date, str):
                parsed = _parse_iso_utc(start_date)
                if parsed is not None:
                    return parsed
    return None


def parse_soccervital(
    html: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str] | None = None,
) -> tuple[ImportedPrediction, ...]:
    """Parse SoccerVital's mathematical prediction table and verify its date."""
    root = _tree(html)
    page_date, date_text = _soccervital_page_date(root)
    if page_date != prediction_date:
        raise SourceDateMismatchError(
            f"SoccerVital page date {page_date} does not match {prediction_date}"
        )
    table = _first(root, tag="table", class_name="main")
    if table is None:
        raise ParserBrokenError("SoccerVital main prediction table was not found")

    rows: list[ImportedPrediction] = []
    competition = ""
    for tr in _elements(table, tag="tr"):
        header_comp = _soccervital_competition(tr)
        if header_comp:
            competition = header_comp
            continue
        home_el = _first(tr, class_name="hometeam")
        away_el = _first(tr, class_name="awayteam")
        if home_el is None or away_el is None:
            continue
        home_team = _text(home_el)
        away_team = _text(away_el)
        if not home_team or not away_team or not competition:
            _rejected_row(rejected, "missing fixture metadata")
            continue
        rows.extend(
            _soccervital_row_predictions(
                tr=tr,
                source_page=source_page,
                prediction_date=prediction_date,
                original_date_text=date_text,
                competition=competition,
                home_team=home_team,
                away_team=away_team,
                rejected=rejected,
            )
        )

    if not rows and not rejected:
        raise ParserBrokenError("SoccerVital prediction table contained no match rows")
    return tuple(rows)


def detect_predictz_page_date(html: str) -> date:
    """Extract the published prediction date from a PredictZ listing HTML document."""
    page_date, _ = _predictz_page_date(_tree(html))
    return page_date


def parse_predictz(
    html: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str] | None = None,
) -> tuple[ImportedPrediction, ...]:
    """Parse PredictZ daily or /all-games/ prediction listings and verify the date."""
    root = _tree(html)
    page_date, date_text = _predictz_page_date(root)
    if page_date != prediction_date:
        raise SourceDateMismatchError(
            f"PredictZ page date {page_date} does not match {prediction_date}"
        )
    tables = _elements(root, tag="div", class_name="pttable")
    if not tables:
        raise ParserBrokenError("PredictZ prediction tables were not found")

    rows: list[ImportedPrediction] = []
    for table in tables:
        competition = ""
        for node in _walk(table):
            if _has_class(node, "ptlg"):
                competition = _predictz_competition(node)
            elif node.tag == "div" and _has_class(node, "pttr") and _has_class(node, "ptcnt"):
                rows.extend(
                    _predictz_row_predictions(
                        row=node,
                        source_page=source_page,
                        prediction_date=prediction_date,
                        original_date_text=date_text,
                        competition=competition,
                        rejected=rejected,
                    )
                )

    if not rows and not rejected:
        raise ParserBrokenError("PredictZ listing contained no prediction rows")
    return tuple(rows)


def _parse_dmy_dash(value: str) -> date | None:
    match = re.fullmatch(r"(\d{2})-(\d{2})-(\d{4})", value.strip())
    if not match:
        return None
    try:
        return date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError:
        return None


def _soccervital_page_date(root: Element) -> tuple[date, str]:
    for inp in _elements(root, tag="input"):
        if (
            inp.attrs.get("id") == "date_picker"
            and (val := inp.attrs.get("value", "").strip())
            and (parsed := _parse_dmy_dash(val))
        ):
            return parsed, val
    for script in _elements(root, tag="script"):
        if match := _SOCCERVITAL_DATEPICKER_RE.search(_text(script)):
            raw = f"{match[1]}-{match[2]}-{match[3]}"
            if parsed := _parse_dmy_dash(raw):
                return parsed, raw
    for tag in ("h1", "h2", "title"):
        for node in _elements(root, tag=tag):
            text = _text(node)
            if parsed := _parse_english_date(text):
                return parsed, text
    raise ParserBrokenError("SoccerVital prediction date was not found")


def _soccervital_competition(tr: Element) -> str:
    if _first(tr, class_name="hometeam") is not None:
        return ""
    for anchor in _elements(tr, tag="a"):
        href = anchor.attrs.get("href", "")
        if "table-" in href or "soccer-results-and-prediction" in href:
            return _text(anchor)
    if _first(tr, class_name="flag") is not None:
        return _text(tr)
    return ""


def _soccervital_row_predictions(
    *,
    tr: Element,
    source_page: str,
    prediction_date: date,
    original_date_text: str,
    competition: str,
    home_team: str,
    away_team: str,
    rejected: Counter[str] | None,
) -> list[ImportedPrediction]:
    time_link = _first(tr, tag="a", class_name="timegame")
    kickoff_text = None
    ref_url = None
    if time_link is not None:
        raw_time = _text(time_link)
        if _TIME_RE.fullmatch(raw_time):
            kickoff_text = raw_time
        if href := time_link.attrs.get("href", "").strip():
            ref_url = urljoin(source_page, href)

    tip_cells = _soccervital_tip_cells(tr)
    emitted: list[ImportedPrediction] = []
    for raw_tip in tip_cells:
        pred = _soccervital_tip_to_prediction(
            raw_tip=raw_tip,
            source_page=source_page,
            prediction_date=prediction_date,
            original_date_text=original_date_text,
            competition=competition,
            home_team=home_team,
            away_team=away_team,
            kickoff_text=kickoff_text,
            ref_url=ref_url,
        )
        if pred is not None:
            emitted.append(pred)
    if not emitted:
        _rejected_row(rejected, "no supported tip cells")
    return emitted


def _soccervital_tip_cells(tr: Element) -> list[str]:
    cells = [
        _text(td)
        for td in _elements(tr, tag="td", class_name="center32")
        if _text(td) and _text(td) != "-"
    ]
    # SoccerVital's table.main places 3 decimal odds cells before the 3 tip cells.
    if len(cells) >= 6:
        cells = cells[3:]
    return [cell for cell in cells if not _ODDS_RE.fullmatch(cell)]


def _soccervital_tip_to_prediction(
    *,
    raw_tip: str,
    source_page: str,
    prediction_date: date,
    original_date_text: str,
    competition: str,
    home_team: str,
    away_team: str,
    kickoff_text: str | None,
    ref_url: str | None,
) -> ImportedPrediction | None:
    cleaned = raw_tip.strip()
    upper = cleaned.upper()
    if upper == "O":
        normalized = "over 2.5"
    elif upper == "U":
        normalized = "under 2.5"
    elif score_match := _SCORE_RE.fullmatch(cleaned):
        return ImportedPrediction(
            source_page=source_page,
            prediction_date=prediction_date,
            original_date_text=original_date_text,
            competition=competition,
            home_team=home_team,
            away_team=away_team,
            market="CORRECT_SCORE",
            selection=f"SCORE_{int(score_match[1])}_{int(score_match[2])}",
            fixture_reference_url=ref_url,
            source_kickoff_text=kickoff_text,
            original_selection=cleaned,
        )
    else:
        normalized = cleaned

    pred = _mapped_prediction(
        source_page=source_page,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        competition=competition,
        home_team=home_team,
        away_team=away_team,
        raw_selection=normalized,
        original_selection=cleaned,
    )
    if pred is None or pred.market == "UNMAPPED":
        return None
    return ImportedPrediction(
        source_page=pred.source_page,
        prediction_date=pred.prediction_date,
        original_date_text=pred.original_date_text,
        competition=pred.competition,
        home_team=pred.home_team,
        away_team=pred.away_team,
        market=pred.market,
        selection=pred.selection,
        fixture_reference_url=ref_url,
        source_kickoff_text=kickoff_text,
        original_selection=cleaned,
    )


def _predictz_page_date(root: Element) -> tuple[date, str]:
    for tag in ("h1", "h2", "p", "title"):
        for node in _elements(root, tag=tag):
            text = _text(node)
            if parsed := _parse_english_date(text):
                return parsed, text
    raise ParserBrokenError("PredictZ prediction date was not found")


def _predictz_competition(header: Element) -> str:
    anchor = _first(header, tag="a")
    name = _text(anchor) if anchor is not None else _text(header)
    return re.sub(r"\s+Tips$", "", name, flags=re.IGNORECASE).strip()


def _predictz_row_predictions(
    *,
    row: Element,
    source_page: str,
    prediction_date: date,
    original_date_text: str,
    competition: str,
    rejected: Counter[str] | None,
) -> list[ImportedPrediction]:
    game_cell = _first(row, class_name="ptgame")
    game_link = _first(game_cell, tag="a") if game_cell is not None else None
    if game_link is None:
        _rejected_row(rejected, "missing match link")
        return []
    ref_url = urljoin(source_page, game_link.attrs.get("href", "").strip()) or None
    home_team, away_team = _predictz_teams(row, _text(game_link))
    if not home_team or not away_team or not competition:
        _rejected_row(rejected, "missing fixture metadata")
        return []

    tip_box = _first(row, class_name="ptpredboxsml")
    tip_text = _text(tip_box) if tip_box is not None else ""
    tip_match = _PREDICTZ_TIP_RE.fullmatch(tip_text)
    if tip_match is None:
        _rejected_row(rejected, "unrecognized predictz tip")
        return []

    outcome_label, home_goals, away_goals = tip_match[1], int(tip_match[2]), int(tip_match[3])
    one_x_two = _mapped_prediction(
        source_page=source_page,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        competition=competition,
        home_team=home_team,
        away_team=away_team,
        raw_selection=outcome_label,
        original_selection=tip_text,
    )
    if one_x_two is None or one_x_two.market == "UNMAPPED":
        _rejected_row(rejected, "unmapped 1x2 outcome")
        return []

    return [
        ImportedPrediction(
            source_page=one_x_two.source_page,
            prediction_date=one_x_two.prediction_date,
            original_date_text=one_x_two.original_date_text,
            competition=one_x_two.competition,
            home_team=one_x_two.home_team,
            away_team=one_x_two.away_team,
            market=one_x_two.market,
            selection=one_x_two.selection,
            fixture_reference_url=ref_url,
            original_selection=tip_text,
        ),
        ImportedPrediction(
            source_page=source_page,
            prediction_date=prediction_date,
            original_date_text=original_date_text,
            competition=competition,
            home_team=home_team,
            away_team=away_team,
            market="CORRECT_SCORE",
            selection=f"SCORE_{home_goals}_{away_goals}",
            fixture_reference_url=ref_url,
            original_selection=tip_text,
        ),
    ]


def _predictz_teams(row: Element, link_text: str) -> tuple[str, str]:
    for anchor in _elements(row, tag="a", class_name="btnstsm"):
        home = anchor.attrs.get("data-home", "").strip()
        away = anchor.attrs.get("data-away", "").strip()
        if home and away:
            return home, away
    parts = re.split(r"\s+(?:vs?\.?)\s+", link_text.strip(), maxsplit=1, flags=re.IGNORECASE)
    if len(parts) == 2 and all(parts):
        return parts[0].strip(), parts[1].strip()
    return "", ""


def _parse_english_date(text: str) -> date | None:
    cleaned = text.strip()
    # Format: "December 12th, 2026" or "Dec 12, 2026"
    mdy = re.search(
        r"\b([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", cleaned, re.IGNORECASE
    )
    if mdy and (month := _MONTHS.get(mdy[1].casefold())):
        try:
            return date(int(mdy[3]), month, int(mdy[2]))
        except ValueError:
            return None
    # Format: "12th December 2026", "11th of December 2026", or "10 Dec 2026"
    dmy = re.search(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([A-Za-z]+),?\s+(\d{4})\b", cleaned, re.IGNORECASE
    )
    if dmy and (month := _MONTHS.get(dmy[2].casefold())):
        try:
            return date(int(dmy[3]), month, int(dmy[1]))
        except ValueError:
            return None
    iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", cleaned)
    if iso:
        try:
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
        except ValueError:
            return None
    return None


def _iter_json_ld_objects(payload: object) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    if isinstance(payload, dict):
        found.append(payload)
        graph = payload.get("@graph")
        if isinstance(graph, list):
            for entry in graph:
                if isinstance(entry, dict):
                    found.append(entry)
    elif isinstance(payload, list):
        for entry in payload:
            found.extend(_iter_json_ld_objects(entry))
    return found


def _parse_iso_utc(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)
