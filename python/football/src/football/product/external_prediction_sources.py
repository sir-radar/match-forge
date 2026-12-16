"""Public external-prediction adapters for the private local MVP."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from functools import lru_cache
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

from football.markets.interpreter import interpret_market
from football.markets.scoreline_derivation import PROVENANCE_SCORELINE_DERIVED, market_slot
from football.product.external_predictions import (
    ImportedPrediction,
    provider_fixture_reference,
    r2bet_match_id,
)
from football.providers.base import ProviderFetchError

if TYPE_CHECKING:
    from football.product.external_source_http import Page

FetchPage = Callable[[str], str]
Parser = Callable[[str, date, str, Counter[str]], tuple[ImportedPrediction, ...]]
PredictionKey = tuple[date, str, str, str, str, str, str]


class ParserBrokenError(ValueError):
    """The public page loaded but no longer matches its adapter contract."""


class SourceDateMismatchError(ParserBrokenError):
    """A displayed calendar date contradicts the requested source partition."""


class SourceDateUnavailableError(ParserBrokenError):
    """The published tables do not include the requested date."""


class SourceNotPublishedError(ParserBrokenError):
    """The source explicitly says this day's predictions are still being added."""


def source_prediction_date(source: str, text: str) -> date:
    """Read complete English source dates without substring or locale matching."""
    if source == "r2bet":
        pattern = (
            r"^(\d{1,2})(?:st|nd|rd|th)\s*,\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
            r"\s+([A-Za-z]{3})\s+(\d{4})$"
        )
    elif source == "tips1960":
        pattern = r"(?<!\d)(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})(?!\d)"
    else:
        raise ValueError("source has no supported full-date parser")
    matches = re.findall(pattern, text.strip(), re.IGNORECASE)
    if len(matches) != 1:
        raise ParserBrokenError("source full prediction date was not found uniquely")
    day, month, year = matches[0]
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    try:
        return date(int(year), months.index(month.title()) + 1, int(day))
    except ValueError as error:
        raise ParserBrokenError("source full prediction date is invalid") from error


@dataclass(slots=True)
class Element:
    tag: str
    attrs: dict[str, str]
    children: list[Element] = field(default_factory=list)
    data: list[str] = field(default_factory=list)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("document", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = Element(tag, {name: value or "" for name, value in attrs})
        self.stack[-1].children.append(element)
        if tag not in {"area", "base", "br", "embed", "hr", "img", "input", "link", "meta"}:
            self.stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if self.stack[-1].tag == tag:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].data.append(data)


@dataclass(frozen=True, slots=True)
class SourceCollection:
    source_code: str
    source_page: str
    status: str
    rows: tuple[ImportedPrediction, ...] = ()
    error: str | None = None
    detected: int | None = None
    rejected: dict[str, int] = field(default_factory=dict)
    duplicates: int | None = None
    conflicts: int | None = None
    operational_error: bool = False
    requests: int | None = None
    response_bytes: int | None = None
    pages: int | None = None
    date_verified: bool = False


@dataclass
class PredictionGroups:
    """Group oriented fixtures and quarantine conflicting picks across pages."""

    rows: dict[PredictionKey, ImportedPrediction] = field(default_factory=dict)
    conflicted: set[PredictionKey] = field(default_factory=set)
    duplicates: int = 0

    def add(self, row: ImportedPrediction) -> None:
        reference = row.fixture_reference_url or (
            row.kickoff_at.isoformat() if row.kickoff_at else ""
        )
        key = (
            row.prediction_date,
            row.competition,
            row.home_team,
            row.away_team,
            row.market,
            market_slot(row.market, row.selection),
            reference,
        )
        previous = self.rows.get(key)
        row_derived = _is_derived(row)
        if previous is None:
            self.rows[key] = row
        elif previous.selection != row.selection:
            prev_derived = _is_derived(previous)
            if prev_derived != row_derived:
                # Native provider picks always take precedence over scoreline-derived
                # selections and must never quarantine unrelated fixture markets.
                if prev_derived:
                    self.rows[key] = row
            else:
                self.conflicted.add(key)
        else:
            if _is_derived(previous) and not row_derived:
                self.rows[key] = row
            self.duplicates += 1

    def accepted(self) -> tuple[ImportedPrediction, ...]:
        return tuple(row for key, row in self.rows.items() if key not in self.conflicted)


def _is_derived(row: ImportedPrediction) -> bool:
    return (
        isinstance(row.provider_metadata, dict)
        and row.provider_metadata.get("provenance") == PROVENANCE_SCORELINE_DERIVED
    )


@dataclass(frozen=True, slots=True)
class SourceAdapter:
    source_code: str
    page_url: Callable[[date, date], str | None]
    parser: Parser
    additional_page_urls: tuple[str, ...] = ()
    rolling_dates: bool = False
    archive_page: str | None = None
    verifies_date: bool = False
    request_headers: tuple[tuple[str, str], ...] = ()


def _tree(value: str) -> Element:
    parser = _TreeBuilder()
    parser.feed(value)
    parser.close()
    return parser.root


def _walk(element: Element) -> Iterator[Element]:
    for child in element.children:
        yield child
        yield from _walk(child)


def _has_class(element: Element, name: str) -> bool:
    return name in element.attrs.get("class", "").split()


def _elements(
    element: Element, *, tag: str | None = None, class_name: str | None = None
) -> list[Element]:
    return [
        item
        for item in _walk(element)
        if (tag is None or item.tag == tag) and (class_name is None or _has_class(item, class_name))
    ]


def _text(element: Element) -> str:
    values = list(element.data)
    for child in element.children:
        values.append(_text(child))
    return " ".join(" ".join(values).replace("\xa0", " ").split())


def _own_text(element: Element) -> str:
    return " ".join(" ".join(element.data).replace("\xa0", " ").split())


def _first(
    element: Element, *, tag: str | None = None, class_name: str | None = None
) -> Element | None:
    return next(iter(_elements(element, tag=tag, class_name=class_name)), None)


def _mapped_prediction(
    *,
    source_page: str,
    prediction_date: date,
    original_date_text: str,
    competition: str,
    home_team: str,
    away_team: str,
    raw_selection: str,
    unmapped_market: str = "UNMAPPED",
    original_selection: str | None = None,
    provider_code: str | None = None,
    market_hint: str | None = None,
) -> ImportedPrediction | None:
    selection_text = raw_selection.strip()
    if not selection_text:
        return None
    interpreted = interpret_market(
        raw_selection,
        provider_code=provider_code,
        market_hint=market_hint,
    )
    if not interpreted.recognized:
        market, selection = unmapped_market, selection_text
    else:
        market, selection = interpreted.market_id, interpreted.selection
    return ImportedPrediction(
        source_page=source_page,
        prediction_date=prediction_date,
        original_date_text=original_date_text,
        competition=competition,
        home_team=home_team,
        away_team=away_team,
        market=market,
        selection=selection,
        original_selection=original_selection or selection_text,
    )


def _fixture_metadata(row: ImportedPrediction, element: Element) -> ImportedPrediction:
    links: set[str] = set()
    native: set[tuple[str, str]] = set()
    for child in _walk(element):
        for attr in ("data-link", "href"):
            if not (value := child.attrs.get(attr)):
                continue
            url = urljoin(row.source_page, value)
            if reference := provider_fixture_reference(url):
                native.add(reference)
                links.add(url)
            elif _r2bet_match_reference(url):
                links.add(url)
    displayed_times = {
        _text(child)
        for child in _walk(element)
        if child.tag in {"time", "p", "span"}
        and re.fullmatch(r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]", _text(child))
    }
    provider, match = next(iter(native)) if len(native) == 1 else (None, None)
    r2bet_ids = {match_id for url in links if (match_id := r2bet_match_id(url))}
    return replace(
        row,
        provider_code=provider,
        provider_fixture_id=match,
        fixture_reference_url=next(iter(links)) if len(links) == 1 else None,
        source_kickoff_text=next(iter(displayed_times)) if len(displayed_times) == 1 else None,
        conflicting_fixture_references=tuple(sorted(links))
        if len(native | {("r2bet", match_id) for match_id in r2bet_ids}) > 1
        else (),
    )


def _r2bet_match_reference(value: str) -> bool:
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    return (
        url.scheme == "https"
        and url.netloc.lower() in {"r2bet.com", "www.r2bet.com"}
        and re.fullmatch(
            r"(?:/match/[^/]+|/index\.php/match-details/[0-9]+-[^/]+/[^/]+)/?", url.path
        )
        is not None
    )


def _split_fixture(value: str) -> tuple[str, str] | None:
    parts = re.split(r"\s+vs\.?\s+", value.strip(), maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2 or not all(parts):
        return None
    return parts[0], parts[1]


def _rejected_row(rejected: Counter[str] | None, reason: str) -> None:
    if rejected is not None:
        rejected[reason] += 1


def parse_r2bet(
    html: str, prediction_date: date, source_page: str, rejected: Counter[str] | None = None
) -> tuple[ImportedPrediction, ...]:
    root = _tree(html)
    best_picks = next(
        (
            section
            for section in _elements(root, tag="section")
            if any(
                _text(heading).casefold() == "best picks"
                for heading in _elements(section, tag="h2")
            )
            and not any(
                _text(heading).casefold() == "recent winnings"
                for heading in _elements(section, tag="h2")
            )
        ),
        None,
    )
    if best_picks is None:
        raise ParserBrokenError("R2Bet Best Picks section was not found")
    date_text = next(
        (
            _text(item)
            for item in _elements(best_picks, tag="p")
            if re.search(r"\d{1,2}(?:st|nd|rd|th)\s*,\s*\w{3}\s+\w{3}\s+\d{4}", _text(item))
        ),
        None,
    )
    if date_text is None:
        raise ParserBrokenError("R2Bet prediction date was not found")
    if source_prediction_date("r2bet", date_text) != prediction_date:
        raise SourceDateMismatchError(
            "R2Bet displayed date does not match requested prediction day"
        )
    rows: list[ImportedPrediction] = []
    for article in _elements(best_picks, tag="article"):
        values = [_text(item) for item in _elements(article, tag="p")]
        pick_index = next(
            (index for index, value in enumerate(values) if value.startswith("Pick:")), None
        )
        odds_index = next(
            (index for index, value in enumerate(values) if value.startswith("Odds:")), None
        )
        if pick_index is None or odds_index is None or odds_index < 3:
            _rejected_row(rejected, "missing R2Bet fixture fields or pick")
            continue
        row = _mapped_prediction(
            source_page=source_page,
            prediction_date=prediction_date,
            original_date_text=date_text,
            competition=values[0],
            home_team=values[odds_index - 2],
            away_team=values[odds_index - 1],
            raw_selection=values[pick_index].removeprefix("Pick:").strip(),
        )
        if row is None or not row.home_team or not row.away_team:
            _rejected_row(rejected, "empty R2Bet team or pick")
            continue
        rows.append(_fixture_metadata(replace(row, source_timezone="Africa/Lagos"), article))
    return tuple(rows)


def parse_1960tips(
    html: str, prediction_date: date, source_page: str, rejected: Counter[str] | None = None
) -> tuple[ImportedPrediction, ...]:
    root = _tree(html)
    heading = next(
        (_text(item) for item in _elements(root, tag="h1") if "Predictions" in _text(item)), None
    )
    if heading is None:
        raise ParserBrokenError("1960Tips prediction date was not found")
    if source_prediction_date("tips1960", heading) != prediction_date:
        raise SourceDateMismatchError(
            "1960Tips displayed date does not match requested prediction day"
        )
    rows: list[ImportedPrediction] = []
    for item in _elements(root, class_name="table-row"):
        competition = _first(item, class_name="tb-league")
        match = _first(item, class_name="tb-match")
        tip = _first(item, class_name="tb-tip")
        if competition is None or match is None or tip is None:
            _rejected_row(rejected, "missing 1960Tips fixture fields or pick")
            continue
        fixture = _split_fixture(_text(match))
        if fixture is None:
            _rejected_row(rejected, "invalid 1960Tips fixture teams")
            continue
        row = _mapped_prediction(
            source_page=source_page,
            prediction_date=prediction_date,
            original_date_text=heading,
            competition=_text(competition),
            home_team=fixture[0],
            away_team=fixture[1],
            raw_selection=_text(tip),
        )
        if row is None:
            _rejected_row(rejected, "empty 1960Tips pick")
            continue
        rows.append(_fixture_metadata(replace(row, source_timezone="UTC"), item))
    publishing_notice = "tips for today's matches are being added"
    if not rows and not rejected and publishing_notice in _text(root).casefold():
        raise SourceNotPublishedError("1960Tips says free predictions are still being added")
    return tuple(rows)


def parse_slybet(
    html: str, prediction_date: date, source_page: str, rejected: Counter[str] | None = None
) -> tuple[ImportedPrediction, ...]:
    root = _tree(html)
    expected = prediction_date.strftime("%d.%m.%y")
    tables = _elements(root, tag="table", class_name="smp-picks-table")
    if not tables:
        raise ParserBrokenError("SlyBet predictions table was not found")
    headings = [tuple(_text(header) for header in _elements(table, tag="th")) for table in tables]
    if not any(
        re.fullmatch(r"\d{2}\.\d{2}\.\d{2}", label) for labels in headings for label in labels
    ):
        raise ParserBrokenError("SlyBet table dates were not found")
    matching = [table for table, labels in zip(tables, headings, strict=True) if expected in labels]
    if not matching:
        raise SourceDateUnavailableError(
            "SlyBet's published tables do not include the requested date"
        )
    return tuple(
        row
        for table in matching
        for row in _slybet_rows(table, prediction_date, expected, source_page, rejected)
    )


def _slybet_rows(
    table: Element,
    prediction_date: date,
    date_text: str,
    source_page: str,
    rejected: Counter[str] | None,
) -> list[ImportedPrediction]:
    rows: list[ImportedPrediction] = []
    for item in _elements(table, tag="tr"):
        home = _first(item, class_name="smp-team1")
        away = _first(item, class_name="smp-team2")
        if home is None or away is None or not _text(home) or not _text(away):
            if _elements(item, tag="td"):
                _rejected_row(rejected, "missing SlyBet fixture teams")
            continue
        date_cell = _first(item, class_name="smp-col-date")
        flag = _first(date_cell, tag="img") if date_cell is not None else None
        competition = flag.attrs.get("alt", "Unknown") if flag is not None else "Unknown"
        raw_values = (
            (
                "RESULT_1X2",
                _text(_first(item, class_name="smp-col-1x2") or Element("td", {})),
            ),
            (
                "TOTAL_GOALS",
                _text(_first(item, class_name="smp-col-ou") or Element("td", {})),
            ),
            (
                "BTTS",
                _text(_first(item, class_name="smp-col-btts") or Element("td", {})),
            ),
        )
        if not any(value for _, value in raw_values):
            _rejected_row(rejected, "empty SlyBet picks")
        for unmapped_market, raw_selection in raw_values:
            row = _mapped_prediction(
                source_page=source_page,
                prediction_date=prediction_date,
                original_date_text=date_text,
                competition=competition,
                home_team=_text(home),
                away_team=_text(away),
                raw_selection=raw_selection,
                unmapped_market=unmapped_market,
                original_selection=raw_selection,
                provider_code="slybet",
                market_hint=unmapped_market,
            )
            if row is not None:
                rows.append(_fixture_metadata(row, item))
    return rows


def parse_matchoutlook(
    html: str, prediction_date: date, source_page: str, rejected: Counter[str] | None = None
) -> tuple[ImportedPrediction, ...]:
    root = _tree(html)
    section_id, title = _matchoutlook_section(source_page)
    heading = next(
        (_text(item) for item in _elements(root, tag="h1") if title in _text(item)), None
    )
    section = next((item for item in _walk(root) if item.attrs.get("id") == section_id), None)
    if heading is None or section is None:
        raise ParserBrokenError("MatchOutlook prediction section was not found")
    rows: list[ImportedPrediction] = []
    for item in _elements(section, class_name="match-section"):
        title_element = _first(item, class_name="match-title")
        content = _first(item, class_name="match-content")
        if title_element is None or content is None:
            _rejected_row(rejected, "missing MatchOutlook fixture fields")
            continue
        direct_bold = [child for child in content.children if child.tag == "b"]
        versus = next(
            (index for index, child in enumerate(direct_bold) if _text(child).casefold() == "vs"),
            None,
        )
        bet = next((child for child in direct_bold if _has_class(child, "our-bet")), None)
        if versus is None or versus == 0 or versus + 1 >= len(direct_bold) or bet is None:
            _rejected_row(rejected, "missing MatchOutlook teams or pick")
            continue
        selection = _text(bet).removeprefix("Best Bet:").strip()
        row = _mapped_prediction(
            source_page=source_page,
            prediction_date=prediction_date,
            original_date_text=heading,
            competition=_own_text(title_element),
            home_team=_text(direct_bold[versus - 1]),
            away_team=_text(direct_bold[versus + 1]),
            raw_selection=selection,
        )
        if row is None or not row.home_team or not row.away_team:
            _rejected_row(rejected, "empty MatchOutlook team or pick")
            continue
        rows.append(_fixture_metadata(row, item))
    return tuple(rows)


def _matchoutlook_section(source_page: str) -> tuple[str, str]:
    if "yesterdays-" in source_page:
        return "yesterday-div", "Yesterday's Football Predictions"
    if "tomorrows-" in source_page:
        return "tomorrow-div", "Tomorrow's Football Predictions"
    return "today-div", "Today's Football Predictions"


def _table_cells(row: Element) -> list[str]:
    return [_text(cell) for cell in row.children if cell.tag in {"td", "th"}]


def _published_date(label: str, *, archive: bool = False) -> date:
    if archive:
        day, month, year = label.split("/")
        return date(2000 + int(year), int(month), int(day))
    return source_prediction_date("tips1960", re.sub(r"\b(\d{2})$", r"20\1", label))


def _pick_table_date(cells: list[str], *, supertips: bool) -> str | None:
    if supertips and cells[2:] in (["Predictions"], ["Predictions", "Odds"]):
        return cells[1].removesuffix(" Free Super Tips")
    if not supertips and len(cells) == 3 and cells[1:] == ["Game", "Pickz"]:
        return cells[0]
    return None


def _dated_pick(
    cells: list[str], day: date, label: str, page: str, rejected: Counter[str]
) -> ImportedPrediction | None:
    if len(cells) not in {3, 4}:
        rejected["unexpected pick table columns"] += 1
        return None
    fixture = re.split(r"\s+[–—-]\s+", cells[1], maxsplit=1)
    if len(fixture) != 2 or not all(fixture) or not cells[2]:
        rejected["missing fixture teams or pick"] += 1
        return None
    original = cells[2]
    # The public FreePickz results archive combines pick and decimal odds.
    selection = re.sub(r"\s+\d+\.\d+$", "", original) if "vip-for-the-day/" in page else original
    return _mapped_prediction(
        source_page=page,
        prediction_date=day,
        original_date_text=label,
        competition="",
        home_team=fixture[0],
        away_team=fixture[1],
        raw_selection=selection,
        original_selection=original,
    )


def _dated_pick_tables(
    html: str, day: date, page: str, rejected: Counter[str], *, supertips: bool
) -> tuple[ImportedPrediction, ...]:
    tables = [_elements(table, tag="tr") for table in _elements(_tree(html), tag="table")]
    matched: list[tuple[str, list[Element]]] = []
    dated = False
    for rows in filter(None, tables):
        label = _pick_table_date(_table_cells(rows[0]), supertips=supertips)
        if label is not None:
            dated = True
            if _published_date(label) == day:
                matched.append((label, rows[1:]))
    if not dated:
        raise ParserBrokenError("The source's dated pick tables were not found")
    if not matched:
        raise SourceDateUnavailableError("The published pick tables do not include the date")
    return tuple(
        row
        for label, records in matched
        for record in records
        if (row := _dated_pick(_table_cells(record), day, label, page, rejected)) is not None
    )


def parse_freepickz(
    html: str, day: date, page: str, rejected: Counter[str]
) -> tuple[ImportedPrediction, ...]:
    if urlsplit(page).path != "/vip-for-the-day/":
        return _dated_pick_tables(html, day, page, rejected, supertips=False)
    archive = _freepickz_archive(html)
    if not archive:
        raise ParserBrokenError("FreePickz's public results archive was not found")
    return _freepickz_archive_rows(archive, day, page, rejected)


@lru_cache(maxsize=1)
def _freepickz_archive(html: str) -> tuple[list[str], ...]:
    tables = [_elements(table, tag="tr") for table in _elements(_tree(html), tag="table")]
    return tuple(
        _table_cells(row)
        for rows in filter(None, tables)
        if _table_cells(rows[0])[1:] == ["Game", "Tip/Odds", "Score"]
        for row in rows[1:]
    )


def _freepickz_archive_rows(
    archive: tuple[list[str], ...], day: date, page: str, rejected: Counter[str]
) -> tuple[ImportedPrediction, ...]:
    matches = []
    confirmed_empty = False
    for cells in archive:
        if _archive_empty_row(cells):
            confirmed_empty |= _empty_archive_day(cells[0], day)
            continue
        if not cells or not re.fullmatch(r"\d{2}/\d{2}/\d{2}", cells[0]):
            if any(cells):
                rejected["unexpected FreePickz archive date"] += 1
            continue
        if _published_date(cells[0], archive=True) == day:
            matches.append(cells)
    if not matches and not confirmed_empty:
        raise SourceDateUnavailableError("The public FreePickz archive does not include the date")
    return tuple(
        row for cells in matches if (row := _dated_pick(cells, day, cells[0], page, rejected))
    )


def _archive_empty_row(cells: list[str]) -> bool:
    return len(cells) == 4 and {
        cells[1].casefold(),
        cells[2].casefold(),
    } in ({"", "no tip"}, {"", "no tips"})


def _empty_archive_day(label: str, day: date) -> bool:
    match = re.fullmatch(r"(\d{2})(?:-(\d{2}))?/(\d{2})/(\d{2})", label)
    if match is None:
        return False
    first, last, month, year = match.groups()
    return (
        2000 + int(year) == day.year
        and int(month) == day.month
        and (int(first) <= day.day <= int(last or first))
    )


def parse_freesupertips(
    html: str, day: date, page: str, rejected: Counter[str]
) -> tuple[ImportedPrediction, ...]:
    return _dated_pick_tables(html, day, page, rejected, supertips=True)


def collect_sources(
    prediction_date: date,
    *,
    requested_source: str | None = None,
    fetcher: FetchPage | None = None,
    today: date,
    observed_at: datetime | None = None,
    cached_pages: dict[str, Page] | None = None,
) -> tuple[SourceCollection, ...]:
    if requested_source is not None and requested_source not in _KNOWN_SOURCES:
        raise ValueError(f"unknown external prediction source: {requested_source}")
    results: list[SourceCollection] = []
    for adapter in _ADAPTERS:
        if requested_source is not None and adapter.source_code != requested_source:
            continue
        local_today = (
            observed_at.astimezone(UTC).date()
            if observed_at and adapter.source_code == "tips1960"
            else today
        )
        results.append(
            _collect_source(adapter, prediction_date, local_today, fetcher, cached_pages)
        )
    if requested_source in {None, "forebet"}:
        results.append(
            SourceCollection(
                source_code="forebet",
                source_page="https://www.forebet.com/en/football-predictions",
                status="TECHNICALLY_UNAVAILABLE",
                error="Managed anti-bot challenge returned HTTP 403; no circumvention attempted.",
            )
        )
    return tuple(results)


def _collect_source(
    adapter: SourceAdapter,
    prediction_date: date,
    today: date,
    fetcher: FetchPage | None,
    cached_pages: dict[str, Page] | None,
) -> SourceCollection:
    source_page = adapter.page_url(prediction_date, today)
    if source_page is None:
        return SourceCollection(
            adapter.source_code,
            "",
            "NO_DATE_PAGE",
            error="The source has no published page for the requested date",
        )
    if fetcher is not None:
        return _collect_pages(adapter, prediction_date, today, source_page, fetcher)
    from football.product.external_source_http import SourceReader

    # Retain the custom collector's existing byte limit for public archives.
    reader = SourceReader(
        source_page,
        max_bytes=8 * 1024 * 1024,
        extra_headers=dict(adapter.request_headers) if adapter.request_headers else None,
    )

    def read(url: str) -> str:
        if cached_pages is None:
            return reader(url).body
        if url not in cached_pages:
            cached_pages[url] = reader(url)
        return cached_pages[url].body

    result = _collect_pages(adapter, prediction_date, today, source_page, read)
    return replace(
        result, requests=reader.requests, response_bytes=reader.bytes_read, pages=reader.pages
    )


def _collect_pages(
    adapter: SourceAdapter, day: date, today: date, source_page: str, fetcher: FetchPage
) -> SourceCollection:
    if adapter.source_code == "predictz":
        return _collect_predictz_pages(adapter, day, source_page, fetcher)
    if adapter.source_code == "eaglepredict":
        return _collect_eaglepredict_pages(adapter, day, source_page, fetcher)
    pages: list[SourceCollection] = []
    urls = (source_page, *adapter.additional_page_urls)
    if adapter.archive_page and day < today:
        urls = (*urls, adapter.archive_page)
    for url in urls:
        if url == adapter.archive_page and any(page.detected is not None for page in pages):
            break
        page = _parse_source_page(adapter, day, url, fetcher)
        pages.append(page)
        if page.detected is not None and adapter.source_code != "slybet":
            break
    result = _merge_source_pages(pages, combine=adapter.source_code == "slybet")
    if day < today and result.status == "NOT_YET_PUBLISHED":
        return replace(
            result, status="NO_DATE_PAGE", error="The collection window expired without publication"
        )
    if adapter.rolling_dates and day >= today and result.status == "NO_DATE_PAGE":
        return replace(
            result, status="NOT_YET_PUBLISHED", error="No dated predictions have been published yet"
        )
    return replace(
        result,
        date_verified=bool(result.rows) and adapter.verifies_date,
    )


def _collect_eaglepredict_pages(
    adapter: SourceAdapter, day: date, source_page: str, fetcher: FetchPage
) -> SourceCollection:
    from football.product.external_prediction_eaglepredict import eaglepredict_market_urls

    urls = eaglepredict_market_urls()
    if source_page not in urls:
        urls = (source_page, *urls)
    pages = [_parse_source_page(adapter, day, url, fetcher) for url in urls]
    merged = _merge_source_pages(pages, combine=True)
    return replace(merged, date_verified=bool(merged.rows))


def _collect_predictz_pages(
    adapter: SourceAdapter, day: date, source_page: str, fetcher: FetchPage
) -> SourceCollection:
    from football.product.external_prediction_providers import find_predictz_all_games_url

    try:
        listing_html = fetcher(source_page)
    except (OSError, ProviderFetchError) as error:
        return _source_fetch_failure(adapter.source_code, source_page, error)
    all_games_url = find_predictz_all_games_url(listing_html, day, source_page)
    if all_games_url:
        full_page = _parse_source_page(adapter, day, all_games_url, fetcher)
        if full_page.rows and not full_page.operational_error and full_page.status == "ENABLED":
            return replace(_finish_source_page(full_page, []), date_verified=True)
        fallback = _parse_source_page(adapter, day, source_page, lambda _url: listing_html)
        if fallback.rows:
            merged = _finish_source_page(fallback, [full_page])
            return replace(merged, status="PARTIAL", date_verified=True)
        return full_page
    base_page = _parse_source_page(adapter, day, source_page, lambda _url: listing_html)
    finished = _finish_source_page(base_page, [])
    return replace(finished, date_verified=bool(finished.rows))


def _parse_source_page(
    adapter: SourceAdapter, day: date, page: str, fetcher: FetchPage
) -> SourceCollection:
    rejected: Counter[str] = Counter()
    try:
        rows = adapter.parser(fetcher(page), day, page, rejected)
    except SourceDateUnavailableError as error:
        return SourceCollection(adapter.source_code, page, "NO_DATE_PAGE", error=str(error))
    except SourceNotPublishedError as error:
        return SourceCollection(adapter.source_code, page, "NOT_YET_PUBLISHED", error=str(error))
    except ParserBrokenError as error:
        status = "DATE_MISMATCH" if isinstance(error, SourceDateMismatchError) else "PARSER_BROKEN"
        return SourceCollection(adapter.source_code, page, status, error=str(error))
    except (ValueError, LookupError, RecursionError):
        return SourceCollection(
            adapter.source_code, page, "PARSER_BROKEN", error="Malformed source document"
        )
    except (OSError, ProviderFetchError) as error:
        return _source_fetch_failure(adapter.source_code, page, error)
    if adapter.source_code == "r2bet" and page == _R2BET_PICKS:
        # Keep the dated publication identity used by existing captures. The
        # actual request URL is recorded separately on the collection attempt.
        rows = tuple(replace(row, source_page=f"{page}?dt={day.isoformat()}") for row in rows)
    return SourceCollection(
        adapter.source_code,
        page,
        "ENABLED" if rows else "NO_PREDICTIONS",
        rows=rows,
        detected=len(rows) + sum(rejected.values()),
        rejected=dict(rejected),
    )


def _source_fetch_failure(
    code: str, page: str, error: OSError | ProviderFetchError
) -> SourceCollection:
    from football.product.external_source_http import SourceAccessError

    if isinstance(error, SourceAccessError):
        return SourceCollection(code, page, error.code, error=str(error), operational_error=True)
    cause = error.__cause__ if isinstance(error, ProviderFetchError) else error
    if isinstance(cause, HTTPError):
        status = {401: "AUTH_REQUIRED", 402: "PAID_ONLY", 403: "ACCESS_DENIED", 429: "RATE_LIMITED"}
        return SourceCollection(
            code,
            page,
            status.get(cause.code, "HTTP_ERROR"),
            error=f"Source returned HTTP {cause.code}",
            operational_error=True,
        )
    return SourceCollection(
        code,
        page,
        "TRANSPORT_FAILED",
        error="Source page could not be opened",
        operational_error=True,
    )


def _merge_source_pages(pages: list[SourceCollection], *, combine: bool) -> SourceCollection:
    parsed_pages = [page for page in pages if page.detected is not None]
    failures = [
        page
        for page in pages
        if page.operational_error or page.status in {"DATE_MISMATCH", "PARSER_BROKEN"}
    ]
    if not parsed_pages:
        return (failures or pages)[0]
    # Pick a canonical page, retaining unique selections from overlapping SlyBet pages.
    selected = next((page for page in parsed_pages if page.rows or page.rejected), parsed_pages[0])
    if combine and len(parsed_pages) > 1:
        reasons: Counter[str] = Counter()
        for page in parsed_pages:
            reasons.update(page.rejected)
        selected = replace(
            selected,
            rows=tuple(row for page in parsed_pages for row in page.rows),
            detected=sum(page.detected or 0 for page in parsed_pages),
            rejected=dict(reasons),
        )
    return _finish_source_page(selected, failures)


def _finish_source_page(
    page: SourceCollection, failures: list[SourceCollection]
) -> SourceCollection:
    groups = PredictionGroups()
    for row in page.rows:
        groups.add(row)
    rows = groups.accepted()
    issues = [failure.error for failure in failures if failure.error]
    issues.extend(f"{reason} ({count})" for reason, count in sorted(page.rejected.items()))
    if groups.conflicted:
        issues.append(f"Conflicting picks for {len(groups.conflicted)} fixture markets")
    if issues and not rows:
        status = "PARSER_BROKEN" if page.rejected or groups.conflicted else failures[0].status
    elif issues:
        status = "PARTIAL"
    else:
        status = page.status
    return replace(
        page,
        status=status,
        rows=rows,
        error="; ".join(issues) or None,
        duplicates=groups.duplicates,
        conflicts=len(groups.conflicted),
        operational_error=any(failure.operational_error for failure in failures),
    )


def _relative_page(
    prediction_date: date, today: date, *, base: str, paths: tuple[str, str, str]
) -> str | None:
    offset = (prediction_date - today).days
    if offset not in {-1, 0, 1}:
        return None
    return f"{base}/{paths[offset + 1]}"


_R2BET_PICKS = "https://r2bet.com/index.php/best_football_prediction"

def _statarea_page_url(target: date, today: date) -> str:
    from football.product.external_prediction_statarea import statarea_page_url

    return statarea_page_url(target, today)


def _parse_statarea_page(
    html: str, prediction_date: date, source_page: str, rejected: Counter[str]
) -> tuple[ImportedPrediction, ...]:
    from football.product.external_prediction_statarea import parse_statarea

    return parse_statarea(html, prediction_date, source_page, rejected)

def _eaglepredict_page_url(target: date, today: date) -> str | None:
    from football.product.external_prediction_eaglepredict import eaglepredict_page_url

    return eaglepredict_page_url(target, today)


def _parse_eaglepredict_page(
    html: str, prediction_date: date, source_page: str, rejected: Counter[str]
) -> tuple[ImportedPrediction, ...]:
    from football.product.external_prediction_eaglepredict import parse_eaglepredict

    return parse_eaglepredict(html, prediction_date, source_page, rejected)


def _soccervital_page_url(target: date, today: date) -> str:
    from football.product.external_prediction_providers import soccervital_page_url

    return soccervital_page_url(target, today)


def _parse_soccervital_page(
    body: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str],
) -> list[ImportedPrediction]:
    from football.product.external_prediction_providers import parse_soccervital

    return parse_soccervital(body, prediction_date, source_page, rejected)


def _predictz_page_url(target: date, today: date) -> str:
    from football.product.external_prediction_providers import predictz_page_url

    return predictz_page_url(target, today)


def _parse_predictz_page(
    body: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str],
) -> list[ImportedPrediction]:
    from football.product.external_prediction_providers import parse_predictz

    return parse_predictz(body, prediction_date, source_page, rejected)


def _btfstats_page_url(target: date, today: date) -> str:
    from football.product.external_prediction_providers import btfstats_page_url

    return btfstats_page_url(target, today)


def _parse_btfstats_page(
    body: str,
    prediction_date: date,
    source_page: str,
    rejected: Counter[str],
) -> list[ImportedPrediction]:
    from football.product.external_prediction_providers import parse_btfstats

    return parse_btfstats(body, prediction_date, source_page, rejected)


_ADAPTERS = (
    SourceAdapter(
        "r2bet",
        lambda target, today: _R2BET_PICKS if target == today else None,
        parse_r2bet,
    ),
    SourceAdapter(
        "tips1960",
        lambda target, today: _relative_page(
            target,
            today,
            base="https://www.1960tips.com",
            paths=("yesterdays-predictions", "todays-predictions", "tomorrows-predictions"),
        ),
        parse_1960tips,
    ),
    SourceAdapter(
        "slybet",
        lambda _target, _today: "https://slybet.net/",
        parse_slybet,
        ("https://slybet.net/football-predictions/",),
        rolling_dates=True,
        archive_page="https://slybet.net/future-games/",
    ),
    SourceAdapter(
        "freepickz_com",
        lambda day, today: (
            "https://freepickz.com/"
            + ("vip-for-the-day/" if day < today else "sample-page/" if day > today else "")
        ),
        parse_freepickz,
        rolling_dates=True,
        verifies_date=True,
    ),
    SourceAdapter(
        "freesupertips_eu",
        lambda _day, _today: "https://freesupertips.eu/next-days-predictions/",
        parse_freesupertips,
        ("https://freesupertips.eu/",),
        rolling_dates=True,
        verifies_date=True,
    ),
    SourceAdapter(
        "matchoutlook",
        lambda target, today: _relative_page(
            target,
            today,
            base="https://www.matchoutlook.com",
            paths=(
                "yesterdays-football-predictions/",
                "todays-football-predictions",
                "tomorrows-football-predictions/",
            ),
        ),
        parse_matchoutlook,
    ),
    SourceAdapter(
        "soccervital", _soccervital_page_url, _parse_soccervital_page, verifies_date=True
    ),
    SourceAdapter("predictz", _predictz_page_url, _parse_predictz_page, verifies_date=True),
    SourceAdapter("statarea", _statarea_page_url, _parse_statarea_page, verifies_date=True),
    SourceAdapter(
        "eaglepredict",
        _eaglepredict_page_url,
        _parse_eaglepredict_page,
        verifies_date=True,
    ),
    SourceAdapter(
        "btfstats",
        _btfstats_page_url,
        _parse_btfstats_page,
        verifies_date=True,
        request_headers=(("X-Requested-With", "XMLHttpRequest"),),
    ),
)
_KNOWN_SOURCES = frozenset(adapter.source_code for adapter in _ADAPTERS) | {"forebet"}
