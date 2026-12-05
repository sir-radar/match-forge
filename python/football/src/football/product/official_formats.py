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
import json
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from football.contracts.observations import FixtureStatus, ScoreBasis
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


def strip_weekday(value: str) -> str:
    """Drop a weekday around a date: "(Sat)", "(金・祝)" after it or "ons." before it."""
    text = re.sub(r"\s*[(（][^)）]*[)）]\s*$", "", clean(value))
    return re.sub(r"^[^\W\d_]{2,9}\.?,?\s+(?=\d)", "", text)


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
        text = strip_weekday(value)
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
    status: FixtureStatus | None = None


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
        status=match.status or ("FINISHED" if match.goals is not None else "SCHEDULED"),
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
                # Section rows ("Round 2") are shorter; some layouts append a
                # hidden summary cell after the mapped columns.
                if len(row) < len(header):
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


# --- Structured match data --------------------------------------------------
#
# Many publisher sites render fixtures from data embedded in the page: schema.org
# SportsEvent JSON-LD, a framework's JSON state (__NEXT_DATA__) or a public JSON
# endpoint. One reader covers them: an object is a match when it names two
# different teams and a date. A result is emitted only when the object says the
# match finished and gives both goals as whole numbers; a live or unknown state
# is kept as a fixture. A stated UTC offset makes the kickoff exact.

MAX_JSON_NODES = 200_000
MAX_JSON_DEPTH = 40
_HOME_KEYS = (
    "homeTeam",
    "home_team",
    "homeTeamName",
    "home_team_name",
    "homeClub",
    "teamHome",
    "localTeam",
    "home",
    "team1",
)
_AWAY_KEYS = (
    "awayTeam",
    "away_team",
    "awayTeamName",
    "away_team_name",
    "visitingTeamName",
    "visitorTeamName",
    "guestTeamName",
    "awayClub",
    "teamAway",
    "visitorTeam",
    "visitingTeam",
    "away",
    "team2",
)
_DATE_KEYS = (
    "kickOffDateUTC",
    "kickoffDateUtc",
    "kickoffUtc",
    "dateUtc",
    "utcDate",
    "planned_kickoff_time",
    "plannedKickoffTime",
    "startTimestamp",
    "kickoffTimestamp",
    "timestamp",
    "startDate",
    "kickoff",
    # The scheduled time identifies the fixture; "kickOff" may be the actual whistle.
    "plannedKickOff",
    "kickOff",
    "kickoffTime",
    "kickOffTime",
    "kickoff_at",
    "matchDateTime",
    "matchDate",
    "match_date",
    "dateTime",
    "datetime",
    "utcDate",
    "startTime",
    "start_time",
    "date",
)
_NAME_KEYS = (
    "name",
    "internationalName",
    "officialName",
    "displayName",
    "teamName",
    "team_name",
    "clubName",
    "nameFull",
    "shortName",
)
_ID_KEYS = ("matchId", "match_id", "fixtureId", "fixture_id", "gameId", "eventId", "id", "@id")
_ROUND_KEYS = ("round", "roundName", "matchday", "matchDay", "gameweek", "week")
_SCORE_PAIRS = (
    ("homeScore", "awayScore"),
    ("home_score", "away_score"),
    ("homeGoals", "awayGoals"),
    ("home_goals", "away_goals"),
    ("scoreHome", "scoreAway"),
    ("goalsHome", "goalsAway"),
    ("home_team_goals", "away_team_goals"),
    ("homeTeamScore", "awayTeamScore"),
    ("homeTeamScore", "visitingTeamScore"),
    ("home_score", "visitor_score"),
    ("homeTeamGoals", "awayTeamGoals"),
)
_STATUS_KEYS = (
    "status",
    "matchStatus",
    "match_status",
    "matchPeriod",
    "eventStatus",
    "state",
    "statusCode",
    # Last: some feeds state completion only as the period ("FullTime").
    "period",
)
_FINISHED = {
    "finished",
    "ft",
    "fulltime",
    "full_time",
    "full-time",
    "played",
    "complete",
    "completed",
    "final",
    "post",
    "result",
    "closed",
    "ended",
    "finalwhistle",
    "final_whistle",
    "fulltimefinal",
}
_NOT_HELD: dict[str, FixtureStatus] = {
    "cancel": "CANCELLED",
    "postpon": "POSTPONED",
    "abandon": "ABANDONED",
    "suspend": "SUSPENDED",
    "annul": "CANCELLED",
    "void": "CANCELLED",
}
_ISO = re.compile(
    r"(?P<day>\d{4}-\d{2}-\d{2})(?:[T ](?P<time>\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?"
    r"(?P<offset>Z|[+-]\d{2}:?\d{2})?)?"
)


def _scripts(raw: bytes) -> Iterator[object]:
    """JSON-LD and framework JSON embedded in an HTML page."""
    soup = BeautifulSoup(raw, "html.parser")
    for script in soup.find_all("script"):
        kind = str(script.get("type") or "").lower()
        if kind not in {"application/ld+json", "application/json"} and script.get("id") != (
            "__NEXT_DATA__"
        ):
            continue
        try:
            yield json.loads(script.string or "")
        except (json.JSONDecodeError, RecursionError):
            continue


def json_documents(raw: bytes) -> Iterator[object]:
    """The JSON a resource carries: the whole body, or the documents embedded in HTML."""
    text = raw.lstrip()[:1]
    if text in {b"{", b"["}:
        try:
            yield json.loads(raw)
            return
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            pass
    yield from _scripts(raw)


def _walk(
    document: object, closed: Callable[[dict[str, Any]], bool] | None = None
) -> Iterator[dict[str, Any]]:
    """Every object of a JSON document, depth first.

    ``closed`` is asked after the caller has handled an object; an object it
    closes is not descended into.
    """
    stack: list[tuple[object, int]] = [(document, 0)]
    seen = 0
    while stack and seen < MAX_JSON_NODES:
        node, depth = stack.pop()
        seen += 1
        if depth > MAX_JSON_DEPTH:
            continue
        if isinstance(node, dict):
            yield node
            if closed is not None and closed(node):
                continue
            stack.extend((value, depth + 1) for value in reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend((value, depth + 1) for value in reversed(node))


def _first(node: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if node.get(key) not in (None, "", [], {}):
            return node[key]
    return None


def _team_name(value: object, directory: Mapping[str, str] | None = None) -> str | None:
    if isinstance(value, dict):
        named = _first(value, _NAME_KEYS)
        # A record may identify a team only by id; the publisher's directory names it.
        if named is None and directory and isinstance(value.get("id"), str | int):
            named = directory.get(str(value["id"]))
        value = named
        if isinstance(value, dict):
            value = _first(value, _NAME_KEYS)
    if not isinstance(value, str):
        return None
    name = clean(value)[:MAX_CELL_CHARS]
    # Placeholders such as "#fff", "TBD" or "Winner of match 3" are not teams.
    if len(name) < 2 or not re.search(r"[^\W\d_]{2}", name) or name.casefold() in {"tbd", "tba"}:
        return None
    return name


def _status(node: Mapping[str, Any]) -> str:
    value = _first(node, _STATUS_KEYS)
    if isinstance(value, dict):
        value = _first(value, ("type", "name", "code", "short", "long", "description"))
    return str(value or "").rsplit("/", 1)[-1].casefold()


def _whole(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 0 <= value < 100:
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{1,2}", value.strip()):
        return int(value)
    return None


def _goals(node: Mapping[str, Any], home: object, away: object) -> tuple[int, int] | None:
    for home_key, away_key in _SCORE_PAIRS:
        pair = _whole(node.get(home_key)), _whole(node.get(away_key))
        if pair[0] is not None and pair[1] is not None:
            return pair[0], pair[1]
    score = node.get("score")
    if isinstance(score, dict):
        # "regular" is the score after 90 minutes where a record also has a total.
        score = score.get("fullTime") or score.get("ft") or score.get("regular") or score
        if isinstance(score, dict):
            home_side, away_side = score.get("home"), score.get("away")
            if isinstance(home_side, dict) and isinstance(away_side, dict):
                # {"home": {"fulltime": 1, "halftime": 0, "live": 1}} (DFL)
                home_side, away_side = home_side.get("fulltime"), away_side.get("fulltime")
            pair = _whole(home_side), _whole(away_side)
            if pair[0] is not None and pair[1] is not None:
                return pair[0], pair[1]
    if isinstance(home, dict) and isinstance(away, dict):
        for key in ("score", "goals"):
            pair = _whole(home.get(key)), _whole(away.get(key))
            if pair[0] is not None and pair[1] is not None:
                return pair[0], pair[1]
    return None


def _total_score(node: Mapping[str, Any]) -> tuple[int, int] | None:
    score = node.get("score")
    total = score.get("total") if isinstance(score, dict) else None
    if not isinstance(total, dict):
        return None
    home, away = _whole(total.get("home")), _whole(total.get("away"))
    return (home, away) if home is not None and away is not None else None


def _moment(node: Mapping[str, Any]) -> tuple[date, str | None] | None:
    """The match day and local time (with offset when stated) from the first date key.

    A key named for UTC (``kickOffDateUTC``) without an offset is UTC; a Unix
    timestamp (seconds or milliseconds) is UTC; any other offset-less time is
    local and needs the scope's verified timezone to become exact.
    """
    for key in _DATE_KEYS:
        value = node.get(key)
        if isinstance(value, dict):
            # {"dateTime": "...Z", "date": "..."}: the most precise field wins.
            value = _first(value, ("dateTime", "utc", "dateTimeUtc", "date"))
        if isinstance(value, bool) or value in (None, ""):
            continue
        if isinstance(value, int | float):
            seconds = value / 1000 if value > 10**11 else value
            if not 946_684_800 <= seconds <= 4_102_444_800:
                return None
            moment = datetime.fromtimestamp(seconds, tz=UTC)
            return moment.date(), moment.strftime("%H:%M") + "Z"
        found = _ISO.match(value.strip()) if isinstance(value, str) else None
        if found is None:
            return None
        offset = found["offset"] or ("Z" if key.casefold().endswith("utc") else "")
        return date.fromisoformat(found["day"]), found["time"] and found["time"] + offset
    return None


def _decided_beyond_90(node: Mapping[str, Any]) -> bool:
    """Whether the record says extra time or penalties decided the match."""
    text = " ".join(
        str(node.get(key) or "") for key in ("resultType", "result_type", "decidedBy", "winType")
    ).casefold()
    if any(word in text for word in ("penalt", "extra", "aet", "shootout")):
        return True
    score = node.get("score")
    if isinstance(score, dict):
        for key in ("penalties", "penalty", "extraTime", "penaltyShootout"):
            part = score.get(key)
            if isinstance(part, dict) and any(v not in (None, 0) for v in part.values()):
                return True
    for side in (_first(node, _HOME_KEYS), _first(node, _AWAY_KEYS)):
        if isinstance(side, dict) and side.get("penaltyScore") not in (None, ""):
            return True
    return False


def _structured_match(
    node: Mapping[str, Any], directory: Mapping[str, str] | None = None
) -> Match | None:
    home_value, away_value = _first(node, _HOME_KEYS), _first(node, _AWAY_KEYS)
    teams = node.get("teams")
    if home_value is None and away_value is None and isinstance(teams, dict):
        # {"teams": {"home": {...}, "away": {...}}} (DFL)
        home_value, away_value = teams.get("home"), teams.get("away")
    home, away = _team_name(home_value, directory), _team_name(away_value, directory)
    moment = _moment(node)
    if home is None or away is None or moment is None or home.casefold() == away.casefold():
        return None
    status = _status(node)
    not_held: FixtureStatus | None = (
        "AWARDED"
        if status in {"awarded", "forfeit", "forfeited"}
        else next((value for marker, value in _NOT_HELD.items() if marker in status), None)
    )
    native = _first(node, _ID_KEYS)
    native_id = clean(str(native))[:120] if isinstance(native, str | int) else None
    goals = _goals(node, home_value, away_value)
    finished = (
        status.replace(" ", "") in _FINISHED
        or node.get("isFinished") is True
        # Liga Portugal codes its states: 3 in play, 4 finished but provisional,
        # 5 confirmed final (observed against kickoff times, 2026-12-05).
        or node.get("fixtureStateTypeId") == 5
    )
    # A result decided after 90 minutes needs a scope whose basis says so; keep the fixture.
    if not_held is not None or _decided_beyond_90(node):
        goals = None
    day, time_text = moment
    round_value = _first(node, _ROUND_KEYS)
    if isinstance(round_value, dict):
        round_value = _first(round_value, ("name", "number"))
    return Match(
        key=f"match:{native_id}" if native_id else f"match:{day}/{home}/{away}",
        day=day,
        local_time=time_text or None,
        home=home,
        away=away,
        goals=goals if finished else None,
        native_id=native_id,
        round=clean(str(round_value))[:80] if isinstance(round_value, str | int) else None,
        status=not_held,
    )


def team_directory(settings: Mapping[str, Any] | None) -> dict[str, str] | None:
    """The team id -> name directory stored in a scope's extraction settings, if any."""
    names = (settings or {}).get("team_names")
    if not isinstance(names, dict):
        return None
    return {str(key): clean(str(value))[:MAX_CELL_CHARS] for key, value in names.items()}


def _efl_match_packet(
    node: Mapping[str, Any], competition: str, season: str | None
) -> Match | None:
    """Read an EFL club match centre's published single-match record."""
    teams = node.get("teamData")
    native = node.get("matchID")
    if (
        node.get("published") != 1
        or node.get("matchType") != "Regular"
        or not isinstance(native, str)
        or not re.fullmatch(r"g[0-9]+", native)
        or not isinstance(teams, list)
        or len(teams) != 2
    ):
        return None
    native_competition = str(node.get("competitionID"))
    if not native_competition.isdecimal() or competition != native_competition:
        return None
    native_season = str(node.get("seasonID"))
    if not re.fullmatch(r"[0-9]{4}", native_season) or (season or "")[:4] != native_season:
        return None
    sides = {
        side: team
        for team in teams
        if isinstance(team, dict) and isinstance(side := team.get("side"), str)
    }
    home, away = sides.get("Home"), sides.get("Away")
    if (
        home is None
        or away is None
        or not isinstance(home.get("teamID"), str)
        or not isinstance(away.get("teamID"), str)
        or home["teamID"] == away["teamID"]
        or home["teamID"] != node.get("homeTeamID")
        or away["teamID"] != node.get("awayTeamID")
    ):
        return None
    return _structured_match(
        {
            "matchId": native,
            "kickoff": node.get("kickOffUTC"),
            "homeTeam": {"name": home.get("teamName")},
            "awayTeam": {"name": away.get("teamName")},
            "status": node.get("period"),
            "round": node.get("matchDay"),
            "score": {
                "regular": {"home": home.get("score"), "away": away.get("score")},
                "extraTime": {"home": home.get("extraScore"), "away": away.get("extraScore")},
                "penalties": {"home": home.get("penaltyScore"), "away": away.get("penaltyScore")},
            },
        }
    )


# Words too common in club names to tell two clubs apart.
_TEAM_FILLER = {
    "fc",
    "cf",
    "sc",
    "ac",
    "afc",
    "cd",
    "ud",
    "sd",
    "rcd",
    "sad",
    "club",
    "de",
    "del",
    "la",
    "el",
    "the",
    "real",
    "deportivo",
    "atletico",
    "union",
    "sporting",
    "united",
    "city",
    "futbol",
    "football",
    "calcio",
    "sport",
    "sports",
    "athletic",
}


def _team_words(name: str) -> tuple[set[str], set[str]]:
    """A club name's distinctive words, and all its words."""
    folded = unicodedata.normalize("NFKD", name.casefold())
    plain = "".join(c for c in folded if not unicodedata.combining(c))
    words = {w for w in re.findall(r"[a-z0-9]+", plain) if len(w) > 2}
    # "Athletic Club" or "RC Deportivo" is all filler; then its own words identify it.
    return (words - _TEAM_FILLER) or words, words


def _same_side(left: str, right: str) -> bool:
    (left_key, left_all), (right_key, right_all) = _team_words(left), _team_words(right)
    return bool(left_key & right_all or right_key & left_all)


def _shadowed(match: Match, records: list[Match]) -> bool:
    """A record without a native id restating a richer record of the same match.

    Pages often carry both schema.org JSON-LD and the framework's own records
    for each match (LaLiga); the JSON-LD copy lacks the id and the score, and
    the club names differ ("Celta" / "RC Celta de Vigo").
    """
    if match.native_id is not None:
        return False
    return any(
        other.native_id is not None
        and other.day == match.day
        and (other.local_time or "")[:5] == (match.local_time or "")[:5]
        and _same_side(other.home, match.home)
        and _same_side(other.away, match.away)
        for other in records
    )


def _document_matches(
    output: ObservationCollector, payload: bytes, directory: Mapping[str, str] | None
) -> list[tuple[Match, tuple[int, int] | None]]:
    """Each distinct match record of the payload's JSON documents, with its total score."""
    context = output.context
    found: list[tuple[Match, tuple[int, int] | None]] = []
    keys: set[str] = set()
    for document in json_documents(payload):
        # A match record's own nested records (head-to-head history, recent
        # form) are other matches, not this feed's fixtures. Object ids are
        # only unique while the document holds them, so the set is per document.
        matched: set[int] = set()

        def closed(item: dict[str, Any], seen: set[int] = matched) -> bool:
            return id(item) in seen

        for node in _walk(document, closed):
            if context.provenance.provider == "official_efl" and "teamData" in node:
                match = _efl_match_packet(
                    node, context.competition_native_id or "", context.season_label
                )
            else:
                match = _structured_match(node, directory)
            if match is None:
                continue
            matched.add(id(node))
            if match.key not in keys and len(keys) < MAX_ROWS:
                keys.add(match.key)
                found.append((match, _total_score(node)))
    return found


def round_state(raw: bytes, today: date, margin: timedelta = timedelta(days=3)) -> str:
    """Whether a round's page can be reused: SETTLED, FUTURE, CURRENT or EMPTY.

    SETTLED: every match ended (scored or not held) more than ``margin`` ago.
    FUTURE: every match starts more than ``margin`` from now. Anything else,
    or a page without matches, is read again on every acquisition.
    """
    matches = [
        match
        for document in json_documents(raw)
        for node in _walk(document)
        if (match := _structured_match(node)) is not None
    ]
    if not matches:
        return "EMPTY"
    if (
        all((m.goals is not None or m.status is not None) for m in matches)
        and max(m.day for m in matches) < today - margin
    ):
        return "SETTLED"
    if min(m.day for m in matches) > today + margin:
        return "FUTURE"
    return "CURRENT"


def structured_matches(
    score_basis: ScoreBasis, directory: Mapping[str, str] | None = None
) -> Callable[[ObservationCollector, object], None]:
    def normalize(output: ObservationCollector, payload: object) -> None:
        if not isinstance(payload, bytes):
            raise ValueError("Structured extraction requires source bytes")
        found = _document_matches(output, payload, directory)
        records = [match for match, _total in found]
        for match, total in found:
            if _shadowed(match, records):
                continue
            with output.record(match.key):
                if (
                    score_basis == "REGULATION_90"
                    and match.goals is not None
                    and total is not None
                    and total != match.goals
                ):
                    output.finding(
                        "OFFICIAL_SCORE_CONFLICT",
                        match.key + "/score",
                        "The regulation score and final total disagree",
                        severity="WARNING",
                        evidence={"regulation": list(match.goals), "total": list(total)},
                    )
                    match = replace(match, goals=None)
                emit(output, match, score_basis)

    return normalize
