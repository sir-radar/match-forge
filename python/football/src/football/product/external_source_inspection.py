"""Inspection proposes a mapping. Only explicit tests can qualify it for approval."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path
from xml.etree import ElementTree

from football.product.external_prediction_sources import _elements, _own_text, _tree
from football.product.external_source_config import Config, Engine, extract, validate_config
from football.product.external_source_http import SourceReader, source_url

_FIELDS = {
    "home": "home",
    "away": "away",
    "date": "date",
    "selection": "prediction",
}


def candidate(
    engine: Engine,
    rows: str,
    fields: dict[str, str],
    *,
    timezone: str,
    section: str = "",
    date_format: str = "iso",
    date_prefix: str = "",
    selection_format: str = "plain",
) -> Config:
    return validate_config(
        {
            "version": 1,
            "engine": engine,
            "timezone": timezone,
            "fields": fields,
            "rows": rows,
            "section": section,
            "date_format": date_format,
            "date_prefix": date_prefix,
            "fixture_separator": " - ",
            "selection_format": selection_format,
            "empty": "",
            "page_path": "",
            "next_page": "",
            "max_pages": 1,
            "aliases": {},
        }
    )


def inspect(body: str, content_type: str, timezone: str) -> tuple[Config | None, str]:
    if content_type == "application/json":
        return _inspect_json(body, timezone)
    if content_type == "text/csv":
        headers = csv.DictReader(io.StringIO(body)).fieldnames or []
        if set(_FIELDS.values()) <= set(headers):
            return candidate("csv", "", _FIELDS, timezone=timezone), "CSV header fields match"
        return None, "CSV headers require field mapping"
    if content_type in {"application/xml", "text/xml", "application/rss+xml"}:
        return _inspect_xml(body, timezone)
    if content_type in {"text/html", "application/xhtml+xml"}:
        return _inspect_html(body, timezone)
    return None, "Choose a structured mapping or use a reviewed custom adapter"


def _inspect_json(body: str, timezone: str) -> tuple[Config | None, str]:
    data = json.loads(body)
    for key in ("", "predictions", "picks", "data", "items"):
        rows = data.get(key) if key and isinstance(data, dict) else data
        if (
            isinstance(rows, list)
            and rows
            and isinstance(rows[0], dict)
            and set(_FIELDS.values()) <= rows[0].keys()
        ):
            return candidate("json", key, _FIELDS, timezone=timezone), "JSON field names match"
    return None, "JSON keys require field mapping"


def _inspect_xml(body: str, timezone: str) -> tuple[Config | None, str]:
    if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", body, re.IGNORECASE):
        return None, "XML with external declarations requires review"
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return None, "Source returned malformed XML"
    for row in root:
        if set(_FIELDS.values()) <= {child.tag for child in row}:
            return candidate("xml", row.tag, _FIELDS, timezone=timezone), "XML child fields match"
    return None, "XML child fields require mapping"


def _inspect_html(body: str, timezone: str) -> tuple[Config | None, str]:
    root = _tree(body)
    if _elements(root, class_name="fst-tips-table"):
        return candidate(
            "html",
            "tr",
            {
                "home": ".fst-team1",
                "away": ".fst-team2",
                "date": ".fst-th-date",
                "selection": "td.fst-col-prediction",
                "reference": "a.fst-game-link@href",
            },
            timezone=timezone,
            section="table.fst-tips-table",
            date_format="day_month_short_year",
            date_prefix="Date: ",
            selection_format="score_suffix",
        ), "Dated table with separate team, prediction and price cells"
    if _elements(root, class_name="ffmp-picks-table"):
        return candidate(
            "html",
            "tr",
            {
                "date": "h3",
                "fixture": "td.ffmp-col-match@own",
                "selection": "td.ffmp-col-match@own",
            },
            timezone=timezone,
            section="div.ffmp-table-wrap",
            date_format="day_month_year",
            date_prefix="Date ",
            selection_format="match_cell",
        ), "Dated table with grouped selections and separate price spans"
    for script in _elements(root, tag="script"):
        if result := _embedded_candidate(script.attrs, _own_text(script), timezone):
            return result, "Embedded JSON field names match"
    return None, "No known table structure. Supply a mapping or use a reviewed custom adapter"


def _embedded_candidate(attrs: dict[str, str], text: str, timezone: str) -> Config | None:
    script_id = attrs.get("id", "")
    if attrs.get("type") not in {"application/json", "application/ld+json"} or not re.fullmatch(
        r"[a-zA-Z0-9_-]{1,100}", script_id
    ):
        return None
    try:
        result, _ = _inspect_json(text, timezone)
    except ValueError:
        return None
    if result is None:
        return None
    return validate_config({**result, "engine": "embedded_json", "section": f"script#{script_id}"})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--timezone", required=True)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--content-type", default="text/html")
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    try:
        result = preview(args)
    except (OSError, ValueError, RecursionError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, default=str))
    return 0


def preview(args: argparse.Namespace) -> dict[str, object]:
    url = source_url(args.url).geturl()
    if args.sample:
        with args.sample.open("rb") as source:
            body = source.read(2_000_001).decode("utf-8")
        content_type = args.content_type
    else:
        page = SourceReader(url)(url)
        url, body, content_type = page.url, page.body, page.content_type
    config, evidence = (
        (validate_config(json.loads(args.config.read_text())), "Owner-supplied mapping")
        if args.config
        else inspect(body, content_type, args.timezone)
    )
    if config is None:
        return {"state": "CUSTOM_ADAPTER_REQUIRED", "evidence": evidence, "url": url}
    result = extract(body, config, args.date, url)
    return {
        "state": "CANDIDATE",
        "url": url,
        "evidence": evidence,
        "configuration": config,
        "passed_sample": result.passed,
        "extraction": asdict(result),
    }


if __name__ == "__main__":
    raise SystemExit(main())
