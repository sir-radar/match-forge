"""Validate and list the official source seed catalog without contacting publishers.

The catalog seeds the durable registry (football.product.official_sources); it is not
a whitelist. Admin proposals and discovery add publishers and scopes to the registry.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from jsonschema import FormatChecker, ValidationError, validate

_REPO_ROOT = Path(__file__).resolve().parents[5]
CATALOG_PATH = _REPO_ROOT / "config/official-source-catalog.json"
_SCHEMA_PATH = _REPO_ROOT / "schemas/contracts/official-source-catalog.schema.json"
_FORMATS = FormatChecker()


def _https_url(value: object) -> bool:
    if not isinstance(value, str):
        return True
    if "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        return False
    url = urlsplit(value)
    return url.scheme == "https" and bool(url.hostname) and url.username is None


_FORMATS.checks("https-url", raises=ValueError)(_https_url)


def canonical_domain(url: str) -> str:
    """One publisher per domain: lowercase hostname without a leading www."""
    host = urlsplit(url).hostname
    if not host:
        raise ValueError(f"URL has no hostname: {url}")
    return host.lower().removeprefix("www.")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate catalog field: {key}")
        obj[key] = value
    return obj


def _require_unique(codes: Iterable[str], label: str) -> None:
    seen: set[str] = set()
    for code in codes:
        if code in seen:
            raise ValueError(f"Duplicate {label}: {code}")
        seen.add(code)


def load_catalog(path: Path = CATALOG_PATH) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    try:
        validate(raw, schema, format_checker=_FORMATS)
    except ValidationError as error:
        raise ValueError(f"{error.json_path}: {error.message}") from error

    catalog = cast(dict[str, Any], raw)
    sources = catalog["sources"]
    _require_unique((source["publisher_code"] for source in sources), "publisher code")
    for source in sources:
        _require_unique(
            (scope["scope_code"] for scope in source["scopes"]),
            f"scope code in {source['publisher_code']}",
        )
    return catalog


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    parser.add_argument("--publisher", help="List scopes for a single publisher code.")
    args = parser.parse_args(argv)
    try:
        catalog = load_catalog(args.catalog)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    if args.publisher is not None:
        catalog["sources"] = [
            source for source in catalog["sources"] if source["publisher_code"] == args.publisher
        ]
        if not catalog["sources"]:
            parser.error(f"Unknown publisher code: {args.publisher}")
    print(json.dumps(catalog, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
