"""Official HTML and PDF result formats.

Two kinds of adapter live here:

* Declarative tables (``HTML_RESULTS_TABLE``, ``PDF_RESULTS_TABLE``). An Admin
  maps a results table's column headers to fixture fields in the scope's
  ``extraction`` settings. Only that mapping is configurable: header names,
  date formats from a fixed directive set and an optional table index. No
  expressions or code are accepted.
* Code-owned layouts for one publisher's documents, such as the WE League
  scoresheet PDF. A new layout is a reviewed code change.

Every parse is bounded (page, row and character limits), keeps the source row
as the record key and emits the same observation contracts as the CSV adapter.
A row whose score cannot be read exactly is refused, never guessed; a PDF with
no text layer reports EXTRACTION_UNAVAILABLE instead of being OCRed.
"""

from __future__ import annotations

import io
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from football.contracts.observations import ScoreBasis
from football.contracts.observations_v2 import (
    FixtureObservationV2,
    ResultObservationV2,
    TeamObservationV2,
)
from football.contracts.observations_v3 import PeriodScoreObservationV3
from football.product import kickoff_time
from football.providers.normalization.common import ObservationCollector

MAX_ROWS = 5000
MAX_PDF_PAGES = 40
MAX_TEXT_CHARS = 2_000_000
MAX_CELL_CHARS = 200
FIELDS = ("date", "time", "home", "away", "score", "home_goals", "away_goals", "match_id", "round")
# strftime directives an Admin may use; anything else is refused.
_DATE_DIRECTIVES = {"%d", "%m", "%y", "%Y", "%b", "%B", "%j"}
_SCORE = re.compile(r"(\d{1,2})\s*[-–—:]\s*(\d{1,2})")
_NOT_PLAYED = {"", "-", "vs", "v", "–", "—"}


class ExtractionUnavailable(ValueError):
    """The resource has no machine-readable text (for example a scanned PDF)."""


def clean(value: str) -> str:
    """NFKC (full-width digits and letters to ASCII) and collapsed whitespace."""
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _columns(columns: object) -> dict[str, str]:
    if not isinstance(columns, dict) or set(columns) - set(FIELDS):
        raise ValueError(f"Columns may map only {', '.join(FIELDS)}")
    if not all(isinstance(v, str) and 0 < len(v) <= 80 for v in columns.values()):
        raise ValueError("Each column header must be text up to 80 characters")
    if not {"date", "home", "away"} <= set(columns):
        raise ValueError("Map at least the date, home and away columns")
    if ("score" in columns) == ({"home_goals", "away_goals"} <= set(columns)):
        raise ValueError("Map either one score column or both goal columns")
    return columns


def _date_formats(formats: object) -> list[str]:
    if not isinstance(formats, list) or not 0 < len(formats) <= 5:
        raise ValueError("Give one to five date formats")
    for item in formats:
        directives = set(re.findall(r"%.", item)) if isinstance(item, str) else {"?"}
        if not directives or directives - _DATE_DIRECTIVES or len(item) > 30:
            raise ValueError(f"Date format {item!r} may use only {sorted(_DATE_DIRECTIVES)}")
    return formats


@dataclass(frozen=True)
class TableMapping:
    """A validated, declarative results-table mapping."""

    columns: Mapping[str, str]
    date_formats: tuple[str, ...]
    table_index: int | None = None

    @classmethod
    def parse(cls, settings: Mapping[str, Any] | None) -> TableMapping:
        if not settings:
            raise ValueError("Declare the results table mapping in the scope's extraction settings")
        unknown = set(settings) - {"version", "columns", "date_formats", "table_index"}
        if unknown or settings.get("version") != 1:
            raise ValueError("Extraction settings must be version 1 with known keys only")
        columns = _columns(settings.get("columns"))
        formats = _date_formats(settings.get("date_formats"))
        index = settings.get("table_index")
        if index is not None and (not isinstance(index, int) or not 0 <= index < 50):
            raise ValueError("table_index must be between 0 and 49")
        return cls({k: clean(v) for k, v in columns.items()}, tuple(formats), index)

    def header_positions(self, header: list[str]) -> dict[str, int] | None:
        cells = [clean(cell) for cell in header]
        positions = {}
        for field, name in self.columns.items():
            if cells.count(name) != 1:
                return None
            positions[field] = cells.index(name)
        return positions

    def day(self, value: str) -> date:
        # Drop a trailing weekday such as "(Sat)" or "(金・祝)".
        text = re.sub(r"\s*[(（][^)）]*[)）]\s*$", "", clean(value))
        for pattern in self.date_formats:
            try:
                return datetime.strptime(text, pattern).date()
            except ValueError:
                continue
        raise ValueError(f"Date {value!r} matches none of the declared formats")


def _score(value: str) -> tuple[int, int] | None:
    text = clean(value)
    if text.casefold() in _NOT_PLAYED:
        return None
    match = _SCORE.fullmatch(text)
    if match is None:
        # Penalties, awarded or abandoned notes need a reviewed layout.
        raise ValueError(f"Score {value!r} is not a plain final score")
    return int(match[1]), int(match[2])


def _goal(value: str) -> int | None:
    text = clean(value)
    if text.casefold() in _NOT_PLAYED:
        return None
    if not re.fullmatch(r"\d{1,2}", text):
        raise ValueError(f"Goals {value!r} are not a whole number")
    return int(text)


@dataclass(frozen=True)
class Match:
    """One fixture read from an official document."""

    key: str
    day: date
    local_time: str | None
    home: str
    away: str
    goals: tuple[int, int] | None
    native_id: str | None = None
    round: str | None = None
    halves: tuple[tuple[int, int], tuple[int, int]] | None = None


def emit(output: ObservationCollector, match: Match, score_basis: ScoreBasis) -> None:
    """Emit the fixture, teams, competition and (when final) result for one match."""
    if match.home == match.away:
        raise ValueError("Source fixture contains identical team names")
    context = output.context
    resolved = kickoff_time.resolve(match.day, match.local_time, context.kickoff_timezone)
    if resolved.issue is not None:
        output.finding(
            resolved.issue,
            match.key + "/time",
            f"Kickoff {resolved.local_time!r} on {match.day} kept as DATE_ONLY",
            severity="WARNING",
            evidence=resolved.as_dict(),
        )
    refs = [context.reference(None, f"{match.key}/{side}") for side in ("home", "away")]
    for ref, name in zip(refs, (match.home, match.away), strict=True):
        output.emit(TeamObservationV2, ref.source_record_key or match.key, team=ref, name=name)
    # The scope maps the competition; the document only references it.
    competition = context.reference(context.competition_native_id, "request:competition")
    fixture = context.reference(match.native_id, match.key)
    output.emit(
        FixtureObservationV2,
        match.key,
        match.native_id,
        fixture=fixture,
        competition=competition,
        home_team=refs[0],
        away_team=refs[1],
        kickoff_at=resolved.kickoff_at,
        kickoff_precision=resolved.precision,
        status="FINISHED" if match.goals is not None else "SCHEDULED",
        season_label=context.season_label,
        round=match.round,
    )
    if match.goals is None:
        return
    output.emit(
        ResultObservationV2,
        match.key,
        fixture=fixture,
        status="FINISHED",
        score_basis=score_basis,
        home_goals=match.goals[0],
        away_goals=match.goals[1],
    )
    for period, (home, away) in zip(
        ("FIRST_HALF", "SECOND_HALF"), match.halves or (), strict=False
    ):
        output.emit(
            PeriodScoreObservationV3,
            f"{match.key}/{period.lower()}",
            fixture=fixture,
            period=period,
            # Halves are regulation periods whatever the scope's final-score basis.
            score_basis="REGULATION_90",
            home_goals=home,
            away_goals=away,
            period_complete=True,
        )


# --- Declarative tables ------------------------------------------------------


def html_tables(raw: bytes) -> Iterator[list[list[str]]]:
    soup = BeautifulSoup(raw, "html.parser")
    for table in soup.find_all("table"):
        rows = []
        for row in table.find_all("tr")[: MAX_ROWS + 1]:
            rows.append(
                [
                    cell.get_text(" ", strip=True)[:MAX_CELL_CHARS]
                    for cell in row.find_all(["th", "td"])
                ]
            )
        yield rows


def pdf_text(raw: bytes) -> str:
    """The text layer of a bounded, unencrypted PDF, in reading layout."""
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ExtractionUnavailable("The PDF is encrypted")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ValueError(f"The PDF has more than {MAX_PDF_PAGES} pages")
        text = "\n".join(page.extract_text(extraction_mode="layout") or "" for page in reader.pages)
    except PdfReadError as error:
        raise ValueError(f"The PDF cannot be read: {error}") from error
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError("The PDF text exceeds the extraction limit")
    if not text.strip():
        raise ExtractionUnavailable("The PDF has no text layer (scanned image); OCR is not enabled")
    return text


def pdf_tables(raw: bytes) -> Iterator[list[list[str]]]:
    """Rows of a text-layer PDF, cells split on runs of two or more spaces."""
    rows = [
        re.split(r"\s{2,}", line.strip()) for line in pdf_text(raw).splitlines() if line.strip()
    ]
    yield rows[:MAX_ROWS]


def _table_matches(
    tables: Iterator[list[list[str]]], mapping: TableMapping
) -> Iterator[tuple[str, dict[str, str]]]:
    for index, rows in enumerate(tables):
        if mapping.table_index is not None and index != mapping.table_index:
            continue
        for start, header in enumerate(rows):
            positions = mapping.header_positions(header)
            if positions is None:
                continue
            for number, row in enumerate(rows[start + 1 :], start=start + 2):
                if len(row) != len(header):
                    continue
                yield f"table:{index}/row/{number}", {f: row[i] for f, i in positions.items()}
            return
    raise ValueError("No table has every mapped column header exactly once")


def table_normalizer(
    settings: Mapping[str, Any] | None, *, pdf: bool, score_basis: ScoreBasis
) -> Callable[[ObservationCollector, object], None]:
    mapping = TableMapping.parse(settings)

    def normalize(output: ObservationCollector, payload: object) -> None:
        if not isinstance(payload, bytes):
            raise ValueError("Table extraction requires source bytes")
        tables = pdf_tables(payload) if pdf else html_tables(payload)
        for key, cells in _table_matches(tables, mapping):
            with output.record(key):
                if "score" in cells:
                    goals = _score(cells["score"])
                else:
                    pair = _goal(cells["home_goals"]), _goal(cells["away_goals"])
                    if (pair[0] is None) != (pair[1] is None):
                        raise ValueError("Both goal columns or neither must be filled")
                    goals = None if pair[0] is None or pair[1] is None else (pair[0], pair[1])
                match_id = clean(cells.get("match_id", "")) or None
                time_text = clean(cells.get("time", "")) or None
                emit(
                    output,
                    Match(
                        key=key,
                        day=mapping.day(cells["date"]),
                        local_time=time_text,
                        home=clean(cells["home"]),
                        away=clean(cells["away"]),
                        goals=goals,
                        native_id=match_id,
                        round=clean(cells.get("round", "")) or None,
                    ),
                    score_basis,
                )

    return normalize


# --- WE League scoresheet ---------------------------------------------------

_WE_DATE = re.compile(
    r"on (\d{1,2} [A-Za-z]+ \d{4})\s+(\d{1,2}:\d{2}) Kick-Off(?:\s{2,}(?P<venue>.+))?$"
)
_WE_SEASON = re.compile(r"^(\d{4}/\d{2}) (WE LEAGUE)\s{2,}(?P<round>.+)$")
_WE_FIRST = re.compile(r"^\(Home Team\)\s+(\d{1,2})\s+1st Half\s+(\d{1,2})\s+\(Visiting Team\)$")
_WE_SECOND = re.compile(
    r"^(?P<home>\S.*?)\s{2,}(\d{1,2})\s+2nd Half\s+(\d{1,2})\s{2,}(?P<away>\S.*)$"
)
_WE_TOTAL = re.compile(r"^KICK OFF\s+(\d{1,2})\s{2,}(\d{1,2})$")


def _scoresheet_facts(lines: list[str]) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    patterns = {
        "date": _WE_DATE,
        "season": _WE_SEASON,
        "first": _WE_FIRST,
        "second": _WE_SECOND,
        "total": _WE_TOTAL,
    }
    for line in lines:
        for name, pattern in patterns.items():
            if name not in facts and (found := pattern.search(line)):
                facts[name] = found
        if line.startswith("[Duration of match]"):
            facts["duration"] = line.split("]", 1)[1].strip()
    return facts


def weleague_scoresheet(
    *, native_id: str | None, score_basis: ScoreBasis
) -> Callable[[ObservationCollector, object], None]:
    """The WE League scoresheet: one match per PDF, halves and final score.

    The final score is accepted only when it equals the sum of the two halves and
    the recorded duration is 90 minutes; extra time or penalties need review.
    """

    def normalize(output: ObservationCollector, payload: object) -> None:
        if not isinstance(payload, bytes):
            raise ValueError("Scoresheet extraction requires source bytes")
        lines = [line.strip() for line in pdf_text(payload).splitlines() if line.strip()]
        key = f"scoresheet:{native_id or 'unknown'}"
        with output.record(key):
            if "Scoresheet" not in lines[:3]:
                raise ValueError("Not a WE League scoresheet")
            facts = _scoresheet_facts(lines[:40])
            missing = {"date", "first", "second", "total", "duration"} - set(facts)
            if missing:
                raise ValueError(f"Scoresheet lacks {', '.join(sorted(missing))}")
            first = int(facts["first"][1]), int(facts["first"][2])
            second = int(facts["second"][2]), int(facts["second"][3])
            total = int(facts["total"][1]), int(facts["total"][2])
            if facts["duration"] != "90min":
                raise ValueError(f"Match duration {facts['duration']} needs score-basis review")
            if (first[0] + second[0], first[1] + second[1]) != total:
                raise ValueError("Half scores do not add up to the final score")
            season = facts.get("season")
            emit(
                output,
                Match(
                    key=key,
                    day=datetime.strptime(facts["date"][1], "%d %B %Y").date(),
                    local_time=facts["date"][2],
                    home=clean(facts["second"]["home"]),
                    away=clean(facts["second"]["away"]),
                    goals=total,
                    native_id=native_id,
                    round=clean(season["round"]) if season else None,
                    halves=(first, second),
                ),
                score_basis,
            )

    return normalize
