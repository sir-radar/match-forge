"""Versioned, declarative extraction for approved external prediction sources."""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, TypedDict, cast
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator

from football.product.domain import map_external_market
from football.product.external_prediction_sources import (
    Element,
    PredictionGroups,
    PredictionKey,
    _elements,
    _own_text,
    _text,
    _tree,
)
from football.product.external_predictions import ImportedPrediction

Engine = Literal["html", "json", "embedded_json", "csv", "xml"]
FORMAT = {"iso": "%Y-%m-%d", "day_month_year": "%d.%m.%Y", "day_month_short_year": "%d.%m.%y"}
FIELD_NAMES = (
    "home",
    "away",
    "fixture",
    "competition",
    "selection",
    "date",
    "reference",
    "kickoff",
)
MAX_ROWS = 1000
MAX_SAMPLE_BYTES = 2_000_000
PRICE_FIELD = re.compile(r"(?:^|[.\/#_\s-])(?:odds?|price|bookmaker)(?:$|[.\/#_\s@-])", re.I)
SELECTOR = re.compile(r"(?P<tag>[a-z][a-z0-9-]*)?(?:\.(?P<class>[\w-]+))?(?:#(?P<id>[\w-]+))?")


class Config(TypedDict):
    version: Literal[1]
    engine: Engine
    timezone: str
    fields: dict[str, str]
    rows: str
    section: str
    date_format: str
    date_prefix: str
    fixture_separator: str
    selection_format: str
    empty: str
    page_path: str
    next_page: str
    max_pages: int
    aliases: dict[str, str]


_CONFIG_SCHEMA = {
    "type": "object",
    "required": list(Config.__annotations__),
    "additionalProperties": False,
    "properties": {
        "version": {"const": 1},
        "engine": {"enum": ["html", "json", "embedded_json", "csv", "xml"]},
        "timezone": {"type": "string", "minLength": 1, "maxLength": 100},
        "fields": {
            "type": "object",
            "additionalProperties": False,
            "required": ["date", "selection"],
            "properties": {
                name: {"type": "string", "minLength": 1, "maxLength": 160} for name in FIELD_NAMES
            },
            "oneOf": [{"required": ["fixture"]}, {"required": ["home", "away"]}],
        },
        "rows": {"type": "string", "maxLength": 160},
        "section": {"type": "string", "maxLength": 160},
        "date_format": {"enum": list(FORMAT)},
        "date_prefix": {"type": "string", "maxLength": 40},
        "fixture_separator": {"enum": [" - ", " – ", " vs "]},
        "selection_format": {"enum": ["plain", "score_suffix", "match_cell"]},
        "empty": {"type": "string", "maxLength": 160},
        "page_path": {"type": "string", "maxLength": 512},
        "next_page": {"type": "string", "maxLength": 160},
        "max_pages": {"type": "integer", "minimum": 1, "maximum": 5},
        "aliases": {
            "type": "object",
            "maxProperties": 32,
            "propertyNames": {"maxLength": 64},
            "additionalProperties": {"type": "string", "maxLength": 64},
        },
    },
}
_VALIDATOR = Draft202012Validator(_CONFIG_SCHEMA)


def validate_config(value: object) -> Config:
    error = next(_VALIDATOR.iter_errors(value), None)
    if error is not None:
        location = ".".join(map(str, error.absolute_path)) or "configuration"
        raise ValueError(f"Invalid {location} ({error.validator})")
    config = cast(Config, value)
    try:
        ZoneInfo(config["timezone"])
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError("Use a valid IANA timezone") from error
    if any(PRICE_FIELD.search(key) for key in config["fields"].values()):
        raise ValueError("Odds and price fields are excluded")
    if any(re.fullmatch(r"[0-9]+[.,][0-9]+", key) for key in config["aliases"]):
        raise ValueError("Prices cannot be mapped as market labels")
    if not all(map_external_market(value) for value in config["aliases"].values()):
        raise ValueError("Market aliases must map to a recognized selection")
    validate_page_path(config["page_path"])
    if config["engine"] == "html":
        validate_html_selectors(config)
    return config


def validate_page_path(path: str) -> None:
    if not path:
        return
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        raise ValueError("Page path must be relative to the approved website")
    if "{" in path.replace("{date}", "") or "}" in path.replace("{date}", ""):
        raise ValueError("Only {date} may be substituted in a page path")


def validate_html_selectors(config: Config) -> None:
    selectors = [
        config["section"],
        config["rows"],
        config["empty"],
        config["next_page"],
        *config["fields"].values(),
    ]
    if not config["rows"] or any(
        value and not SELECTOR.fullmatch(value.partition("@")[0]) for value in selectors
    ):
        raise ValueError("HTML selectors support tag, class and id")
    if any(
        "@" in value and value.partition("@")[2] not in {"href", "datetime", "own"}
        for value in selectors
    ):
        raise ValueError("Unsupported HTML field attribute")


@dataclass(frozen=True)
class Extraction:
    rows: tuple[ImportedPrediction, ...]
    detected: int
    rejected: dict[str, int]
    duplicates: int
    conflicts: int
    empty: bool
    next_page: str | None = None
    conflict_keys: frozenset[PredictionKey] = frozenset()
    outside_window: bool = False

    @property
    def passed(self) -> bool:
        return (bool(self.rows) or self.empty) and not self.rejected and not self.conflicts


def _select(root: Element, selector: str) -> list[Element]:
    match = SELECTOR.fullmatch(selector.partition("@")[0])
    if not match:
        raise ValueError("Invalid selector")
    return [
        node
        for node in _elements(root, tag=match["tag"], class_name=match["class"])
        if not match["id"] or node.attrs.get("id") == match["id"]
    ]


def _html_field(node: Element, selector: str) -> str:
    attr = selector.partition("@")[2]
    items = _select(node, selector)
    if len(items) != 1:
        return ""
    if attr == "own":
        return _own_text(items[0])
    return items[0].attrs.get(attr, "") if attr else _text(items[0])


def _date_text(config: Config, target: date) -> str:
    return config["date_prefix"] + target.strftime(FORMAT[config["date_format"]])


def _valid_date_text(value: str, config: Config) -> bool:
    if not value.startswith(config["date_prefix"]):
        return False
    try:
        parsed = datetime.strptime(
            value.removeprefix(config["date_prefix"]), FORMAT[config["date_format"]]
        ).date()
    except ValueError:
        return False
    return value == _date_text(config, parsed)


def _html_rows(
    html: str, config: Config, target: date
) -> tuple[list[dict[str, str]], bool, str, bool]:
    root = _tree(html)
    sections = _select(root, config["section"]) if config["section"] else [root]
    fields = config["fields"]
    expected = _date_text(config, target)
    output: list[dict[str, str]] = []
    other_sections = 0
    empty = False
    for section in sections:
        heading = _html_field(section, fields["date"])
        if config["section"] and heading != expected and _valid_date_text(heading, config):
            other_sections += 1
            continue
        rows = [
            node
            for node in _select(section, config["rows"])
            if _html_field(node, fields["selection"])
            or not (node.tag == "tr" and _elements(node, tag="th"))
        ]
        output.extend(_html_records(rows, config, heading))
        empty |= bool(config["empty"] and _select(section, config["empty"]))
    next_page = _html_field(root, config["next_page"]) if config["next_page"] else ""
    outside_window = bool(other_sections and other_sections == len(sections))
    return output, empty, next_page, outside_window


def _html_records(rows: list[Element], config: Config, heading: str) -> list[dict[str, str]]:
    fields = config["fields"]
    if config["selection_format"] != "match_cell":
        return [_html_record(row, fields, heading) for row in rows]
    records = []
    group = ""
    for row in rows:
        values = _html_record(row, fields, heading)
        label = values["selection"]
        if _html_field(row, "td.ffmp-col-score") == "Score Predictions":
            group = label
            continue
        if group.casefold() == "both teams to score":
            values = {
                **values,
                "selection": "BTTS",
                "fixture": label,
                "group_pick": "true",
                "original_selection": group,
            }
        records.append(values)
    return records


def _html_record(row: Element, fields: dict[str, str], heading: str) -> dict[str, str]:
    values = {name: _html_field(row, selector) for name, selector in fields.items()}
    if not values["date"]:
        values["date"] = heading
    return values


def _path(data: object, path: str) -> object:
    for key in path.split(".") if path else ():
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _structured_rows(body: str, config: Config) -> tuple[list[dict[str, str]], bool, str]:
    engine = config["engine"]
    empty = False
    next_page = ""
    if engine == "csv":
        values: object = list(csv.DictReader(io.StringIO(body)))
    elif engine == "xml":
        if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", body, re.IGNORECASE):
            raise ValueError("XML declarations with entities are excluded")
        root = ElementTree.fromstring(body)
        values = [
            {child.tag: child.text for child in node} for node in root if node.tag == config["rows"]
        ]
    else:
        if engine == "embedded_json":
            scripts = _select(_tree(body), config["section"])
            if len(scripts) != 1 or scripts[0].tag != "script":
                raise ValueError("Embedded JSON element is missing or ambiguous")
            body = _own_text(scripts[0])
        document = json.loads(body)
        values = _path(document, config["rows"])
        if config["empty"]:
            empty = _path(document, config["empty"]) is True
        if config["next_page"]:
            link = _path(document, config["next_page"])
            if link is not None and not isinstance(link, str):
                raise ValueError("Configured next-page link is not text")
            next_page = link or ""
    if not isinstance(values, list):
        raise ValueError("Configured row list was not found")
    records = [
        {field: _scalar(_path(item, path)) for field, path in config["fields"].items()}
        for item in values
    ]
    return records, empty, next_page


def _scalar(value: object) -> str:
    return str(value) if isinstance(value, str | int) and not isinstance(value, bool) else ""


def _fixture(values: dict[str, str], config: Config) -> tuple[str, str, str]:
    selection = values["selection"].strip()
    if config["selection_format"] == "score_suffix":
        selection = re.sub(r"\s*\(\d+\s*:\s*\d+\)\s*$", "", selection)
    if config["selection_format"] == "match_cell" and not values.get("group_pick"):
        match = re.fullmatch(
            r"(.+?)\s+(1X|X2|1|X|2|(?:Over|Under) \d+\.5)(?: goals)?",
            selection,
            re.IGNORECASE,
        )
        if not match:
            raise ValueError("fixture or selection is missing")
        values = {**values, "fixture": match[1]}
        selection = match[2]
    if "fixture" in values:
        teams = values["fixture"].split(config["fixture_separator"])
        if len(teams) != 2:
            raise ValueError("fixture teams are missing or ambiguous")
        return teams[0].strip(), teams[1].strip(), selection
    return values["home"].strip(), values["away"].strip(), selection


def _same_origin_reference(page: str, reference: str) -> str | None:
    if not reference:
        return None
    url = urlsplit(urljoin(page, reference))
    origin = urlsplit(page)
    if url.scheme != "https" or url.netloc != origin.netloc or url.query or url.fragment:
        return None
    return url.geturl()


def _prediction(
    values: dict[str, str],
    config: Config,
    target: date,
    page: str,
) -> ImportedPrediction:
    expected = _date_text(config, target)
    if not values["date"]:
        raise ValueError("missing date")
    if values["date"] != expected:
        raise ValueError("invalid date")
    home, away, selection = _fixture(values, config)
    if not home or not away or len(home) > 140 or len(away) > 140:
        raise ValueError("invalid fixture teams")
    source_selection = config["aliases"].get(selection, selection)
    # Deployed score-suffix mappings predate these explicit market labels.
    if config["selection_format"] == "score_suffix":
        source_selection = {"btts yes": "BTTS", "x2 dc": "X2"}.get(
            source_selection.casefold(), source_selection
        )
    mapped = map_external_market(source_selection)
    if mapped is None:
        raise ValueError("unsupported market or selection")
    return ImportedPrediction(
        source_page=page,
        prediction_date=target,
        original_date_text=expected,
        competition=values.get("competition", "")[:140],
        home_team=home,
        away_team=away,
        market=mapped[0],
        selection=mapped[1],
        original_selection=values.get(
            "original_selection",
            selection if config["selection_format"] == "match_cell" else values["selection"],
        ),
        source_timezone=config["timezone"],
        fixture_reference_url=_same_origin_reference(page, values.get("reference", "")),
        kickoff_at=_kickoff(values.get("kickoff", ""), config["timezone"]),
    )


def _kickoff(value: str, timezone: str) -> datetime | None:
    if not value:
        return None
    try:
        kickoff = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("invalid kickoff") from error
    if "T" not in value:
        raise ValueError("invalid kickoff")
    if kickoff.tzinfo is not None:
        return kickoff
    local = kickoff.replace(tzinfo=ZoneInfo(timezone))
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("Ambiguous or nonexistent local kickoff requires an explicit offset")
    return local


def extract(body: str, config: Config, target: date, page: str) -> Extraction:
    if len(body) > MAX_SAMPLE_BYTES:
        raise ValueError("Sample exceeds the response limit")
    outside_window = False
    try:
        if config["engine"] == "html":
            values, empty, next_page, outside_window = _html_rows(body, config, target)
        else:
            values, empty, next_page = _structured_rows(body, config)
    except (ElementTree.ParseError, RecursionError, csv.Error) as error:
        raise ValueError("Malformed source document") from error
    if len(values) > MAX_ROWS:
        raise ValueError("Sample exceeds the row limit")
    return _normalize(values, config, target, page, empty, next_page, outside_window)


def _normalize(
    values: list[dict[str, str]],
    config: Config,
    target: date,
    page: str,
    empty: bool,
    next_page: str,
    outside_window: bool,
) -> Extraction:
    groups = PredictionGroups()
    rejected: dict[str, int] = {}
    outside_rows = 0
    expected = _date_text(config, target)
    for value in values:
        if value["date"] != expected and _valid_date_text(value["date"], config):
            outside_rows += 1
            continue
        try:
            groups.add(_prediction(value, config, target, page))
        except ValueError as error:
            message = str(error)
            rejected[message] = rejected.get(message, 0) + 1
    return Extraction(
        groups.accepted(),
        len(values) - outside_rows,
        rejected,
        groups.duplicates,
        len(groups.conflicted),
        empty and not values,
        next_page or None,
        frozenset(groups.conflicted),
        outside_window or bool(values and outside_rows == len(values)),
    )
