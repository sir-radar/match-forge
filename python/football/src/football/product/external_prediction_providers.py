"""SoccerVital, PredictZ, and BTFStats public external-prediction adapters."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime
from urllib.parse import urljoin, urlsplit

from football.markets.scoreline_derivation import PROVENANCE_PROVIDER_NATIVE
from football.product.external_prediction_derivation import (
    materialize_scoreline_derived_predictions,
    parse_correct_score_selection,
)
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


def parse_predictz_html(
    html: str,
    source_page: str,
    rejected: Counter[str] | None = None,
) -> tuple[date, tuple[ImportedPrediction, ...]]:
    """Parse PredictZ daily or /all-games/ HTML in a single DOM pass, returning (date, rows)."""
    root = _tree(html)
    page_date, date_text = _predictz_page_date(root)
    return page_date, _parse_predictz_tree(
        root=root,
        prediction_date=page_date,
        date_text=date_text,
        source_page=source_page,
        rejected=rejected,
    )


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
    return _parse_predictz_tree(
        root=root,
        prediction_date=prediction_date,
        date_text=date_text,
        source_page=source_page,
        rejected=rejected,
    )


def _parse_predictz_tree(
    *,
    root: Element,
    prediction_date: date,
    date_text: str,
    source_page: str,
    rejected: Counter[str] | None,
) -> tuple[ImportedPrediction, ...]:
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
    pred = _mapped_prediction(
        source_page=source_page,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        competition=competition,
        home_team=home_team,
        away_team=away_team,
        raw_selection=cleaned,
        original_selection=cleaned,
        provider_code="soccervital",
    )
    if pred is None:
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
        provider_code="predictz",
    )
    if one_x_two is None:
        _rejected_row(rejected, "unmapped 1x2 outcome")
        return []

    score_text = f"{home_goals}-{away_goals}"
    one_x_two_row = ImportedPrediction(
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
        provider_metadata={
            "provenance": PROVENANCE_PROVIDER_NATIVE,
            "predicted_scoreline": score_text,
        },
    )
    cs_row = ImportedPrediction(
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
        provider_metadata={
            "provenance": PROVENANCE_PROVIDER_NATIVE,
            "predicted_scoreline": score_text,
        },
    )
    updated_cs, derived_rows = materialize_scoreline_derived_predictions(
        cs_row,
        home_goals,
        away_goals,
        provider_name="predictz",
        existing_native=(one_x_two_row,),
    )
    return [one_x_two_row, updated_cs, *derived_rows]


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


_BTFSTATS_MARKET_HINTS = {
    0: "1X2",
    1: "OVER_UNDER",
    4: "BTTS",
}
_BTFSTATS_BTTS_SELECTIONS = {
    "GG": "BTTS Yes",
    "NG": "BTTS No",
}
_BTFSTATS_SCORELINE_RE = re.compile(r"^\s*(\d+)\s*[-–:]\s*(\d+)\s*$")
_BTFSTATS_AVG_GOAL_KEYS = (
    "home_last5",
    "away_last5",
    "home_venue_last5",
    "away_venue_last5",
)
_BTFSTATS_CARD_PROB_KEYS = (
    ("p1", "home_win_pct"),
    ("px", "draw_pct"),
    ("p2", "away_win_pct"),
    ("o15", "over_1_5_pct"),
    ("o25", "over_2_5_pct"),
    ("o35", "over_3_5_pct"),
    ("bts", "btts_pct"),
)


def btfstats_page_url(target: date, _today: date) -> str:
    return f"https://www.btfstats.com/ajax/matchesData.php?date={target.isoformat()}&timezone=UTC"


def _btfstats_unix_utc(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value <= 0:
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=UTC)
    except (OSError, OverflowError, ValueError):
        return None


def _btfstats_positive_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def _btfstats_non_negative_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


def _btfstats_non_negative_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _btfstats_scoreline(value: object) -> tuple[int, int] | None:
    if isinstance(value, list | tuple) and len(value) == 2:
        h = _btfstats_non_negative_int(value[0])
        a = _btfstats_non_negative_int(value[1])
        return (h, a) if h is not None and a is not None else None
    if isinstance(value, dict):
        h = _btfstats_non_negative_int(value.get("home"))
        a = _btfstats_non_negative_int(value.get("away"))
        return (h, a) if h is not None and a is not None else None
    if isinstance(value, str):
        match = _BTFSTATS_SCORELINE_RE.fullmatch(value)
        return (int(match[1]), int(match[2])) if match else None
    return None


def _btfstats_avg_goals(value: object) -> dict[str, float] | None:
    if not isinstance(value, list):
        return None
    parsed: dict[str, float] = {}
    for key, raw in zip(_BTFSTATS_AVG_GOAL_KEYS, value, strict=False):
        num = _btfstats_non_negative_float(raw)
        if num is not None:
            parsed[key] = num
    return parsed or None


def _btfstats_expected_goals(card: dict[str, object], proj: object) -> dict[str, float] | None:
    xh = _btfstats_non_negative_float(card.get("xh"))
    xa = _btfstats_non_negative_float(card.get("xa"))
    if (xh is None or xa is None) and isinstance(proj, dict):
        xh = xh if xh is not None else _btfstats_non_negative_float(proj.get("xh"))
        xa = xa if xa is not None else _btfstats_non_negative_float(proj.get("xa"))
    if xh is None or xa is None:
        return None
    return {"home": xh, "away": xa}


def _btfstats_card_probabilities(card: dict[str, object]) -> dict[str, float] | None:
    probs: dict[str, float] = {}
    for src_key, dst_key in _BTFSTATS_CARD_PROB_KEYS:
        num = _btfstats_non_negative_float(card.get(src_key))
        if num is not None:
            probs[dst_key] = num
    return probs or None


def _btfstats_venue_scenario(cardv: object) -> dict[str, object] | None:
    if not isinstance(cardv, dict):
        return None
    score = _btfstats_scoreline(cardv.get("sc"))
    if score is None:
        return None
    summary: dict[str, object] = {"score": f"{score[0]}-{score[1]}"}
    if (prob := _btfstats_non_negative_float(cardv.get("scp"))) is not None:
        summary["prob_pct"] = prob
    rule = cardv.get("rule")
    if isinstance(rule, str) and rule.strip():
        summary["rule"] = rule.strip()
    if (xg := _btfstats_expected_goals(cardv, None)) is not None:
        summary["expected_goals"] = xg
    return summary


def _btfstats_provider_fixture_id(fixture: dict[str, object]) -> str | None:
    raw_id = fixture.get("id")
    if raw_id is None or isinstance(raw_id, bool):
        return None
    return str(raw_id).strip() or None


def _btfstats_selection_input(raw_sel: str, period: str) -> tuple[str, str]:
    normalized = _BTFSTATS_BTTS_SELECTIONS.get(raw_sel.upper(), raw_sel)
    original = f"{period} {raw_sel}".strip() if period and period != "FT" else raw_sel
    if period and period != "FT" and not normalized.upper().startswith(f"{period} "):
        normalized = f"{period} {normalized}"
    return normalized, original


def parse_btfstats(
    body: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str],
) -> list[ImportedPrediction]:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as error:
        raise ParserBrokenError("BTFStats payload is not valid JSON") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("fixtures"), list):
        raise ParserBrokenError("BTFStats payload is missing fixtures list")

    payload_date = payload.get("date")
    cleaned_date = payload_date.strip() if isinstance(payload_date, str) else ""
    if cleaned_date and cleaned_date != prediction_date.isoformat():
        raise SourceDateMismatchError(
            f"BTFStats returned date {cleaned_date} instead of {prediction_date.isoformat()}"
        )

    original_date_text = cleaned_date or prediction_date.isoformat()
    rows: list[ImportedPrediction] = []
    for fixture in payload["fixtures"]:
        rows.extend(
            _parse_btfstats_fixture(
                fixture,
                prediction_date=prediction_date,
                original_date_text=original_date_text,
                source_page=source_page,
                rejected=rejected,
            )
        )
    return rows


def _parse_btfstats_fixture(
    fixture: object,
    *,
    prediction_date: date,
    original_date_text: str,
    source_page: str,
    rejected: Counter[str],
) -> list[ImportedPrediction]:
    if not isinstance(fixture, dict):
        _rejected_row(rejected, "invalid_fixture")
        return []
    raw_tips = fixture.get("tips")
    tips: list[object] = []
    if raw_tips is not None:
        if not isinstance(raw_tips, list):
            _rejected_row(rejected, "invalid_tips")
        else:
            tips = raw_tips
    has_card = fixture.get("card") is not None and fixture.get("little") is not True
    if not tips and not has_card:
        return []

    home = str(fixture.get("home") or "").strip()
    away = str(fixture.get("away") or "").strip()
    if not home or not away:
        _rejected_row(rejected, "missing_teams")
        return []

    country = str(fixture.get("country") or "").strip()
    league = str(fixture.get("league") or "").strip()
    competition = f"{country}: {league}" if country and league else (league or country or "Unknown")

    rows: list[ImportedPrediction] = []
    for tip in tips:
        parsed = _parse_btfstats_tip(
            tip,
            fixture=fixture,
            competition=competition,
            home=home,
            away=away,
            prediction_date=prediction_date,
            original_date_text=original_date_text,
            source_page=source_page,
            rejected=rejected,
        )
        if parsed is not None:
            rows.append(parsed)
    _append_btfstats_scoreline_and_derived(
        rows=rows,
        fixture=fixture,
        competition=competition,
        home=home,
        away=away,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        source_page=source_page,
        rejected=rejected,
    )
    return rows


def _append_btfstats_scoreline_and_derived(
    *,
    rows: list[ImportedPrediction],
    fixture: dict[str, object],
    competition: str,
    home: str,
    away: str,
    prediction_date: date,
    original_date_text: str,
    source_page: str,
    rejected: Counter[str],
) -> None:
    preserved_keys = ("provider_league_id", "provider_home_id", "provider_away_id")
    native_cs_index = next(
        (idx for idx, row in enumerate(rows) if row.market == "CORRECT_SCORE"),
        None,
    )
    if native_cs_index is not None:
        native_cs = rows[native_cs_index]
        parsed_score = parse_correct_score_selection(native_cs.selection)
        if parsed_score is None:
            return
        updated_cs, derived_rows = materialize_scoreline_derived_predictions(
            native_cs,
            parsed_score[0],
            parsed_score[1],
            provider_name="btfstats",
            existing_native=rows,
            preserved_metadata_keys=preserved_keys,
        )
        rows[native_cs_index] = updated_cs
        rows.extend(derived_rows)
        return

    scenario = _parse_btfstats_scenario(
        fixture=fixture,
        competition=competition,
        home=home,
        away=away,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        source_page=source_page,
        rejected=rejected,
    )
    if scenario is None:
        return
    parsed_score = parse_correct_score_selection(scenario.selection)
    if parsed_score is None:
        rows.append(scenario)
        return
    updated_cs, derived_rows = materialize_scoreline_derived_predictions(
        scenario,
        parsed_score[0],
        parsed_score[1],
        provider_name="btfstats",
        existing_native=rows,
        preserved_metadata_keys=preserved_keys,
    )
    rows.append(updated_cs)
    rows.extend(derived_rows)


def _parse_btfstats_scenario(
    *,
    fixture: dict[str, object],
    competition: str,
    home: str,
    away: str,
    prediction_date: date,
    original_date_text: str,
    source_page: str,
    rejected: Counter[str],
) -> ImportedPrediction | None:
    if fixture.get("little") is True:
        return None
    card = fixture.get("card")
    if card is None:
        return None
    if not isinstance(card, dict):
        _rejected_row(rejected, "invalid_card")
        return None
    raw_sc = card.get("sc")
    if raw_sc is None:
        return None
    score = _btfstats_scoreline(raw_sc)
    if score is None:
        _rejected_row(rejected, "invalid_scenario")
        return None

    home_goals, away_goals = score
    score_text = f"{home_goals}-{away_goals}"
    mapped = _mapped_prediction(
        source_page=source_page,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        competition=competition,
        home_team=home,
        away_team=away,
        raw_selection=score_text,
        original_selection=f"Scenario {score_text}",
        provider_code="btfstats",
        market_hint="CORRECT_SCORE",
    )
    if mapped is None:
        _rejected_row(rejected, "invalid_scenario")
        return None

    kickoff_at = _btfstats_unix_utc(fixture.get("ts"))
    provider_fixture_id = _btfstats_provider_fixture_id(fixture)
    rule_raw = card.get("rule")
    scenario_rule = rule_raw.strip() if isinstance(rule_raw, str) and rule_raw.strip() else None
    raw_meta: dict[str, object] = {
        "provenance": PROVENANCE_PROVIDER_NATIVE,
        "prediction_kind": "scenario",
        "scenario_score": score_text,
        "scenario_prob_pct": _btfstats_non_negative_float(card.get("scp")),
        "scenario_rule": scenario_rule,
        "expected_goals": _btfstats_expected_goals(card, fixture.get("proj")),
        "avg_goals": _btfstats_avg_goals(fixture.get("g5")),
        "card_probabilities": _btfstats_card_probabilities(card),
        "venue_scenario": _btfstats_venue_scenario(fixture.get("cardv")),
        "provider_league_id": fixture.get("lid"),
        "provider_home_id": fixture.get("hid"),
        "provider_away_id": fixture.get("aid"),
    }
    provider_metadata = {k: v for k, v in raw_meta.items() if v is not None}

    return replace(
        mapped,
        kickoff_at=kickoff_at,
        source_timezone="UTC" if kickoff_at is not None else None,
        provider_code="btfstats" if provider_fixture_id else None,
        provider_fixture_id=provider_fixture_id,
        provider_metadata=provider_metadata or None,
    )


def _parse_btfstats_tip(
    tip: object,
    *,
    fixture: dict[str, object],
    competition: str,
    home: str,
    away: str,
    prediction_date: date,
    original_date_text: str,
    source_page: str,
    rejected: Counter[str],
) -> ImportedPrediction | None:
    if not isinstance(tip, dict):
        _rejected_row(rejected, "invalid_tip")
        return None
    raw_sel = str(tip.get("sel") or "").strip()
    if not raw_sel:
        _rejected_row(rejected, "missing_selection")
        return None
    period = str(tip.get("p") or "").strip().upper()
    sel_input, original_sel = _btfstats_selection_input(raw_sel, period)
    type_code = tip.get("type") if isinstance(tip.get("type"), int) else None
    market_hint = _BTFSTATS_MARKET_HINTS.get(type_code) if type_code is not None else None

    mapped = _mapped_prediction(
        source_page=source_page,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        competition=competition,
        home_team=home,
        away_team=away,
        raw_selection=sel_input,
        original_selection=original_sel,
        provider_code="btfstats",
        market_hint=market_hint,
    )
    if mapped is None:
        _rejected_row(rejected, "empty_selection")
        return None

    kickoff_at = _btfstats_unix_utc(fixture.get("ts"))
    provider_fixture_id = _btfstats_provider_fixture_id(fixture)
    bookmaker_raw = tip.get("b")
    source_bookmaker = (
        bookmaker_raw.strip() if isinstance(bookmaker_raw, str) and bookmaker_raw.strip() else None
    )
    raw_meta = {
        "provenance": PROVENANCE_PROVIDER_NATIVE,
        "tier": tip.get("tier"),
        "free": tip.get("free"),
        "vip": tip.get("vip"),
        "period": period or None,
        "type_code": type_code,
        "rationale": tip.get("e"),
        "strength": tip.get("str"),
        "model_prob_pct": tip.get("mp"),
        "provider_result_code": tip.get("r"),
        "target_odds": tip.get("tg"),
        "avg_goals": _btfstats_avg_goals(fixture.get("g5")),
        "provider_league_id": fixture.get("lid"),
        "provider_home_id": fixture.get("hid"),
        "provider_away_id": fixture.get("aid"),
    }
    provider_metadata = {k: v for k, v in raw_meta.items() if v is not None}

    return replace(
        mapped,
        kickoff_at=kickoff_at,
        source_timezone="UTC" if kickoff_at is not None else None,
        provider_code="btfstats" if provider_fixture_id else None,
        provider_fixture_id=provider_fixture_id,
        source_odds=_btfstats_positive_float(tip.get("o")),
        source_bookmaker=source_bookmaker,
        source_published_at=_btfstats_unix_utc(tip.get("at")),
        provider_metadata=provider_metadata or None,
    )
