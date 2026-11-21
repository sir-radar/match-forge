"""Public external-prediction adapters for the private local MVP."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from email.message import Message
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

from football.product.domain import map_external_market
from football.product.external_predictions import (
    ImportedPrediction,
    provider_fixture_reference,
    r2bet_match_id,
)
from football.providers.base import ProviderFetchError, UrllibHttpTransport

FetchPage = Callable[[str], str]
Parser = Callable[[str, date, str, Counter[str]], tuple[ImportedPrediction, ...]]
PredictionKey = tuple[date, str, str, str, str, str]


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
            reference,
        )
        previous = self.rows.get(key)
        if previous is None:
            self.rows[key] = row
        elif previous.selection != row.selection:
            self.conflicted.add(key)
        else:
            self.duplicates += 1

    def accepted(self) -> tuple[ImportedPrediction, ...]:
        return tuple(row for key, row in self.rows.items() if key not in self.conflicted)


@dataclass(frozen=True, slots=True)
class SourceAdapter:
    source_code: str
    page_url: Callable[[date, date], str | None]
    parser: Parser
    additional_page_urls: tuple[str, ...] = ()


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
) -> ImportedPrediction | None:
    selection_text = raw_selection.strip()
    if not selection_text:
        return None
    mapped = map_external_market(raw_selection)
    if mapped is None:
        market, selection = unmapped_market, selection_text
    else:
        market, selection = mapped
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
                raw_selection=_slybet_selection(unmapped_market, raw_selection),
                unmapped_market=unmapped_market,
                original_selection=raw_selection,
            )
            if row is not None:
                rows.append(_fixture_metadata(row, item))
    return rows


def _slybet_selection(market: str, value: str) -> str:
    if market == "TOTAL_GOALS":
        return {"+2.5": "Over 2.5", "-2.5": "Under 2.5"}.get(value, value)
    if market == "BTTS" and value.casefold() in {"yes", "gg", "btts"}:
        return "BTTS"
    return value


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


def fetch_page(url: str) -> str:
    response = UrllibHttpTransport(
        user_agent="MatchForge/1.0 (private-local-analysis)"
    ).get_response(url, timeout_seconds=30, max_bytes=8 * 1024 * 1024)
    content_type = Message()
    content_type["Content-Type"] = response.headers.get("content-type", response.content_type)
    charset = content_type.get_content_charset() or "utf-8"
    return response.payload.decode(charset, errors="replace")


def collect_sources(
    prediction_date: date,
    *,
    requested_source: str | None = None,
    fetcher: FetchPage = fetch_page,
    today: date,
    observed_at: datetime | None = None,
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
        results.append(_collect_source(adapter, prediction_date, local_today, fetcher))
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
    adapter: SourceAdapter, prediction_date: date, today: date, fetcher: FetchPage
) -> SourceCollection:
    source_page = adapter.page_url(prediction_date, today)
    if source_page is None:
        return SourceCollection(
            adapter.source_code,
            "",
            "NO_DATE_PAGE",
            error="The source has no published page for the requested date",
        )
    pages = [
        _parse_source_page(adapter, prediction_date, page, fetcher)
        for page in (source_page, *adapter.additional_page_urls)
    ]
    return _merge_source_pages(pages)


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
        "TECHNICALLY_UNAVAILABLE",
        error="Source page could not be opened",
        operational_error=True,
    )


def _merge_source_pages(pages: list[SourceCollection]) -> SourceCollection:
    parsed_pages = [page for page in pages if page.detected is not None]
    failures = [
        page
        for page in pages
        if page.operational_error or page.status in {"DATE_MISMATCH", "PARSER_BROKEN"}
    ]
    if not parsed_pages:
        return (failures or pages)[0]
    # Alternative URLs are fallback copies of a prediction day, not pagination.
    selected = next((page for page in parsed_pages if page.rows or page.rejected), parsed_pages[0])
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


_ADAPTERS = (
    SourceAdapter(
        "r2bet",
        lambda target, _: (
            "https://r2bet.com/index.php/best_football_prediction?dt=" + target.isoformat()
        ),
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
)
_KNOWN_SOURCES = frozenset(adapter.source_code for adapter in _ADAPTERS) | {"forebet"}
