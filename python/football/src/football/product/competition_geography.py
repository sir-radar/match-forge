"""Fill provisional display geography from verified retained provider bytes.

This current product metadata never establishes identity or history eligibility.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from psycopg import Connection

from football.identity.names import fold
from football.product.api_football import continent_for_country
from football.product.domain import stable_id
from football.storage.raw import ImmutableFileStore

# Football country codes used in retained FotMob daily/league responses and the
# PitchAPI catalogue. Names follow the canonical MatchForge vocabulary.
# Unsupported codes stay unresolved; INT describes World/international competitions.
_COUNTRIES = {
    "ALB": "Albania",
    "ALG": "Algeria",
    "ARG": "Argentina",
    "ARM": "Armenia",
    "AUS": "Australia",
    "AUT": "Austria",
    "AZE": "Azerbaijan",
    "BAN": "Bangladesh",
    "BEL": "Belgium",
    "BIH": "Bosnia and Herzegovina",
    "BLR": "Belarus",
    "BOL": "Bolivia",
    "BRA": "Brazil",
    "BUL": "Bulgaria",
    "CAN": "Canada",
    "CHI": "Chile",
    "CHN": "China",
    "COL": "Colombia",
    "CRC": "Costa Rica",
    "CRO": "Croatia",
    "CYP": "Cyprus",
    "CZE": "Czech Republic",
    "DEN": "Denmark",
    "ECU": "Ecuador",
    "EGY": "Egypt",
    "ENG": "England",
    "ESP": "Spain",
    "EST": "Estonia",
    "FIN": "Finland",
    "FRA": "France",
    "FRO": "Faroe Islands",
    "GEO": "Georgia",
    "GER": "Germany",
    "GHA": "Ghana",
    "GRE": "Greece",
    "GUA": "Guatemala",
    "HON": "Honduras",
    "HUN": "Hungary",
    "IDN": "Indonesia",
    "IND": "India",
    "INT": "International",
    "INT-2": "International",
    "IRL": "Ireland",
    "IRN": "Iran",
    "IRQ": "Iraq",
    "ISL": "Iceland",
    "ISR": "Israel",
    "ITA": "Italy",
    "JPN": "Japan",
    "KAZ": "Kazakhstan",
    "KOR": "South Korea",
    "KSA": "Saudi Arabia",
    "KUW": "Kuwait",
    "LTU": "Lithuania",
    "LUX": "Luxembourg",
    "LVA": "Latvia",
    "MAR": "Morocco",
    "MDA": "Moldova",
    "MEX": "Mexico",
    "MKD": "North Macedonia",
    "MNE": "Montenegro",
    "NED": "Netherlands",
    "NGA": "Nigeria",
    "NIR": "Northern Ireland",
    "NOR": "Norway",
    "NZL": "New Zealand",
    "PAN": "Panama",
    "PAR": "Paraguay",
    "PER": "Peru",
    "POL": "Poland",
    "POR": "Portugal",
    "QAT": "Qatar",
    "ROU": "Romania",
    "RSA": "South Africa",
    "RUS": "Russia",
    "SCO": "Scotland",
    "SEY": "Seychelles",
    "SIN": "Singapore",
    "SLV": "El Salvador",
    "SRB": "Serbia",
    "SUI": "Switzerland",
    "SVK": "Slovakia",
    "SVN": "Slovenia",
    "SWE": "Sweden",
    "TAN": "Tanzania",
    "THA": "Thailand",
    "TPE": "Chinese Taipei",
    "TUN": "Tunisia",
    "TUR": "Turkey",
    "UAE": "United Arab Emirates",
    "UKR": "Ukraine",
    "URU": "Uruguay",
    "USA": "USA",
    "UZB": "Uzbekistan",
    "VEN": "Venezuela",
    "VIE": "Vietnam",
    "WAL": "Wales",
}


def country_name(code: Any) -> str | None:
    return _COUNTRIES.get(code.strip().upper()) if isinstance(code, str) else None


_REGIONAL_SCOPE_CONTINENTS: dict[str, tuple[str, str]] = {
    "world": ("International", "World"),
    "international": ("International", "World"),
    "europe": ("Europe", "Europe"),
    "africa": ("Africa", "Africa"),
    "asia": ("Asia", "Asia"),
    "south america": ("South America", "South America"),
    "north & central america": ("North & Central America", "North/Central America"),
    "north/central america": ("North & Central America", "North/Central America"),
    "north central america": ("North & Central America", "North/Central America"),
    "australia & oceania": ("Oceania", "Oceania"),
    "oceania": ("Oceania", "Oceania"),
}

_CANONICAL_COUNTRIES: dict[str, str] = {
    "antigua and barbuda": "Antigua and Barbuda",
    "bosnia": "Bosnia and Herzegovina",
    "bosnia and herzegovina": "Bosnia and Herzegovina",
    "burkina faso": "Burkina Faso",
    "chinese taipei": "Chinese Taipei",
    "congo dr": "DR Congo",
    "costa rica": "Costa Rica",
    "cote d ivoire": "Ivory Coast",
    "cote d'ivoire": "Ivory Coast",
    "czech republic": "Czech Republic",
    "czechia": "Czech Republic",
    "dominican republic": "Dominican Republic",
    "dr congo": "DR Congo",
    "el salvador": "El Salvador",
    "england": "England",
    "faroe islands": "Faroe Islands",
    "hong kong": "Hong Kong",
    "ivory coast": "Ivory Coast",
    "korea republic": "South Korea",
    "macao": "Macao",
    "macau": "Macao",
    "macedonia": "North Macedonia",
    "new zealand": "New Zealand",
    "north macedonia": "North Macedonia",
    "northern ireland": "Northern Ireland",
    "papua new guinea": "Papua New Guinea",
    "republic of korea": "South Korea",
    "san marino": "San Marino",
    "saudi arabia": "Saudi Arabia",
    "scotland": "Scotland",
    "sierra leone": "Sierra Leone",
    "south africa": "South Africa",
    "south korea": "South Korea",
    "sri lanka": "Sri Lanka",
    "taiwan": "Chinese Taipei",
    "trinidad and tobago": "Trinidad and Tobago",
    "turkiye": "Turkey",
    "united arab emirates": "United Arab Emirates",
    "united states": "USA",
    "usa": "USA",
    "wales": "Wales",
}

_EXTRA_COUNTRY_CONTINENTS: dict[str, str] = {
    "Antigua and Barbuda": "North/Central America",
    "Bosnia and Herzegovina": "Europe",
    "Cape Verde": "Africa",
    "Chad": "Africa",
    "Chinese Taipei": "Asia",
    "DR Congo": "Africa",
    "Gabon": "Africa",
    "Ivory Coast": "Africa",
    "Lesotho": "Africa",
    "Macao": "Asia",
    "Madagascar": "Africa",
    "Martinique": "North/Central America",
    "Mauritania": "Africa",
    "Mozambique": "Africa",
    "Namibia": "Africa",
    "Niger": "Africa",
    "North Macedonia": "Europe",
    "Seychelles": "Africa",
    "Sierra Leone": "Africa",
    "South Sudan": "Africa",
    "Sri Lanka": "Asia",
    "Sudan": "Africa",
    "Togo": "Africa",
    "Trinidad and Tobago": "North/Central America",
    "USA": "North/Central America",
}

_KNOWN_SINGLE_WORD_COUNTRIES = frozenset(
    {
        "albania",
        "algeria",
        "andorra",
        "angola",
        "argentina",
        "armenia",
        "aruba",
        "australia",
        "austria",
        "azerbaijan",
        "bahrain",
        "bangladesh",
        "barbados",
        "belarus",
        "belgium",
        "belize",
        "benin",
        "bermuda",
        "bhutan",
        "bolivia",
        "botswana",
        "brazil",
        "bulgaria",
        "burundi",
        "cambodia",
        "cameroon",
        "canada",
        "chad",
        "chile",
        "china",
        "colombia",
        "congo",
        "croatia",
        "cuba",
        "curacao",
        "cyprus",
        "denmark",
        "ecuador",
        "egypt",
        "england",
        "estonia",
        "eswatini",
        "ethiopia",
        "fiji",
        "finland",
        "france",
        "gabon",
        "gambia",
        "georgia",
        "germany",
        "ghana",
        "gibraltar",
        "greece",
        "grenada",
        "guatemala",
        "guinea",
        "haiti",
        "honduras",
        "hungary",
        "iceland",
        "india",
        "indonesia",
        "iran",
        "iraq",
        "ireland",
        "israel",
        "italy",
        "jamaica",
        "japan",
        "jordan",
        "kazakhstan",
        "kenya",
        "kosovo",
        "kuwait",
        "kyrgyzstan",
        "laos",
        "latvia",
        "lebanon",
        "lesotho",
        "liberia",
        "libya",
        "liechtenstein",
        "lithuania",
        "luxembourg",
        "macao",
        "madagascar",
        "malawi",
        "malaysia",
        "maldives",
        "mali",
        "malta",
        "martinique",
        "mauritania",
        "mauritius",
        "mexico",
        "moldova",
        "mongolia",
        "montenegro",
        "morocco",
        "mozambique",
        "myanmar",
        "namibia",
        "nepal",
        "netherlands",
        "nicaragua",
        "niger",
        "nigeria",
        "norway",
        "oman",
        "pakistan",
        "palestine",
        "panama",
        "paraguay",
        "peru",
        "philippines",
        "poland",
        "portugal",
        "qatar",
        "romania",
        "russia",
        "rwanda",
        "scotland",
        "senegal",
        "serbia",
        "seychelles",
        "singapore",
        "slovakia",
        "slovenia",
        "somalia",
        "spain",
        "sudan",
        "suriname",
        "sweden",
        "switzerland",
        "syria",
        "tahiti",
        "tajikistan",
        "tanzania",
        "thailand",
        "togo",
        "tunisia",
        "turkey",
        "turkmenistan",
        "uganda",
        "ukraine",
        "uruguay",
        "uzbekistan",
        "venezuela",
        "vietnam",
        "wales",
        "yemen",
        "zambia",
        "zimbabwe",
    }
)


def _continent_for(canonical_country: str) -> str:
    if canonical_country in _EXTRA_COUNTRY_CONTINENTS:
        return _EXTRA_COUNTRY_CONTINENTS[canonical_country]
    direct = continent_for_country(canonical_country)
    if direct != "Other":
        return direct
    hyphenated = continent_for_country(canonical_country.replace(" ", "-"))
    if hyphenated != "Other":
        return hyphenated
    return "Other"


def normalize_geography(value: str | None) -> tuple[str | None, str | None]:
    """Normalize a country, territory, or continental scope to (canonical_scope, continent).

    Returns (None, None) when value is empty or Unknown. Preserves distinct UK
    football associations (England, Scotland, Wales, Northern Ireland) and distinct
    continental scopes (Europe, Africa, Asia, South America, North & Central America,
    Oceania, World).
    """
    if not isinstance(value, str):
        return None, None
    cleaned = " ".join(unicodedata.normalize("NFKC", value).strip().split())
    if not cleaned or cleaned.casefold() == "unknown":
        return None, None
    upper = cleaned.upper()
    if upper in _COUNTRIES:
        scope = _COUNTRIES[upper]
        if scope == "International":
            return "International", "World"
        return scope, _continent_for(scope)
    key = fold(cleaned.replace("-", " "))
    key = " ".join(key.split())
    if key in _REGIONAL_SCOPE_CONTINENTS:
        return _REGIONAL_SCOPE_CONTINENTS[key]
    key_and = " ".join(key.replace("&", " and ").split())
    if key in _CANONICAL_COUNTRIES:
        scope = _CANONICAL_COUNTRIES[key]
        return scope, _continent_for(scope)
    if key_and in _CANONICAL_COUNTRIES:
        scope = _CANONICAL_COUNTRIES[key_and]
        return scope, _continent_for(scope)
    if key in _KNOWN_SINGLE_WORD_COUNTRIES:
        scope = key.title()
        return scope, _continent_for(scope)
    # Fallback for any valid country name already in continent_for_country
    titled = " ".join(part.capitalize() for part in cleaned.replace("-", " ").split())
    cont = _continent_for(titled)
    if cont != "Other":
        return titled, cont
    return None, None


def is_valid_geography_prefix(prefix: str) -> bool:
    """True only when prefix is a recognized country, territory, or continental scope."""
    scope, _ = normalize_geography(prefix)
    return scope is not None


def infer_competition_geography(
    provider_code: str, provider_competition_name: str | None
) -> str | None:
    """Derive a canonical geographic scope from a provider's validated competition name prefix."""
    del provider_code
    if not provider_competition_name:
        return None
    text = unicodedata.normalize("NFKC", provider_competition_name).strip()
    prefix = ""
    if ": " in text:
        prefix, _, _ = text.partition(": ")
    elif " | " in text:
        prefix, _, _ = text.partition(" | ")
    else:
        return None
    scope, _ = normalize_geography(prefix)
    return scope


def db_geographic_scope(scope: str | None) -> str | None:
    """Map canonical scope to a value permitted by product_competitions_geographic_scope_check."""
    if scope is None:
        return None
    cleaned = scope.strip()
    if not cleaned or cleaned.casefold() == "unknown":
        return None
    if cleaned.casefold() == "world":
        return "International"
    return cleaned


def canonical_geographic_scope(provider: str, identifier: str, country: str | None) -> str | None:
    """Classify competition geography without changing legacy identity inputs or venues."""
    if provider == "football_data_uk" and identifier in {"SC1", "SC2", "SC3"}:
        return "Scotland"
    if provider == "openfootball":
        domestic = {
            "ar": "Argentina",
            "au": "Australia",
            "cn": "China",
            "co": "Colombia",
            "dz": "Algeria",
            "eg": "Egypt",
            "hu": "Hungary",
            "ma": "Morocco",
        }
        prefix = identifier.split(".", 1)[0]
        if prefix in domestic:
            return domestic[prefix]
    scope, _ = normalize_geography(country)
    if scope is None and isinstance(country, str):
        cleaned = country.strip()
        if cleaned and cleaned.casefold() != "unknown":
            return cleaned
    return scope


def geography_rows(provider: str, payload: Any) -> list[tuple[str, str]]:
    if not isinstance(payload, Mapping):
        return []
    if provider == "fotmob":
        details = payload.get("details")
        if isinstance(details, Mapping):
            return _league_rows([details], "country")
        return _league_rows(payload.get("leagues"), "ccode")
    if provider == "pitchapi":
        data = payload.get("data")
        return (
            _league_rows(data.get("leagues"), "country_code") if isinstance(data, Mapping) else []
        )
    raise ValueError("unsupported geography provider")


def _league_rows(values: Any, country_field: str) -> list[tuple[str, str]]:
    if not isinstance(values, list):
        return []
    result = []
    for value in values:
        if not isinstance(value, Mapping):
            continue
        identifier, code = value.get("id"), value.get(country_field)
        if type(identifier) not in (str, int) or not isinstance(code, str) or not code.strip():
            continue
        result.append((str(identifier), code.strip().upper()))
        if country_field == "ccode" and type(value.get("primaryId")) in (str, int):
            result.append((str(value["primaryId"]), code.strip().upper()))
    return result


def _snapshot_geography(
    root: Path, provider: str, snapshot: tuple[Any, ...]
) -> list[tuple[str, str]]:
    _, relative, checksum, resource_checksum, size = snapshot
    if checksum != resource_checksum or not 0 < size <= 8_000_000:
        raise ValueError("geography snapshot registration is invalid")
    path = ImmutableFileStore(root).path_for(relative)
    if path.is_symlink():
        raise ValueError("geography snapshot must not be a symlink")
    with path.open("rb") as stream:
        raw = stream.read(size + 1)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
        raise ValueError("geography snapshot checksum or size mismatch")
    return geography_rows(provider, json.loads(raw))


def _retained_geography(
    connection: Connection[Any],
    data_root: Path,
    provider: str,
    evidence: dict[str, dict[str, set[str]]],
    *,
    all_identifiers: bool = False,
) -> list[str]:
    invalid = []
    snapshots = connection.execute(
        """SELECT s.id, s.manifest_path, s.manifest_sha256, r.sha256, r.size_bytes
           FROM football.source_snapshots s
           JOIN football.providers p ON p.id=s.provider_id
           JOIN football.source_resources r ON r.source_snapshot_id=s.id
             AND r.provider_path=s.source_identity
           WHERE p.code=%s AND s.status='validated' AND s.acquired_at <= statement_timestamp()
             AND r.parse_status='parsed' AND r.validation_status IN ('valid','warnings')
             AND (s.source_identity LIKE 'fixtures-%%' OR s.source_identity LIKE 'league-%%')
           ORDER BY s.acquired_at, s.id""",
        (provider,),
    ).fetchall()
    for snapshot in snapshots:
        try:
            rows = _snapshot_geography(data_root, provider, snapshot)
        except (OSError, ValueError):
            invalid.append(str(snapshot[0]))
            continue
        for identifier, code in rows:
            if identifier in evidence or all_identifiers:
                evidence.setdefault(identifier, {}).setdefault(code, set()).add(str(snapshot[0]))
    return invalid


def verified_geographic_scopes(
    connection: Connection[Any], data_root: Path, provider: str
) -> dict[str, str | None]:
    """One retained-byte scan per operation; missing or conflicting evidence stays unresolved."""
    evidence: dict[str, dict[str, set[str]]] = {}
    _retained_geography(connection, data_root, provider, evidence, all_identifiers=True)
    result = {}
    for identifier, codes in evidence.items():
        names = {country_name(code) for code in codes}
        result[identifier] = names.pop() if len(names) == 1 and None not in names else None
    return result


def _fill_country(
    connection: Connection[Any], competition: Any, country: str, codes: dict[str, set[str]]
) -> dict[str, Any] | None:
    scope, continent = normalize_geography(country)
    resolved_country = scope or country
    resolved_continent = continent or continent_for_country(resolved_country)
    updated = connection.execute(
        """UPDATE football.product_competitions SET country=%s, continent=%s,
                geographic_scope=COALESCE(geographic_scope, %s),
                updated_at=GREATEST(updated_at, clock_timestamp())
           WHERE competition_id=%s AND metadata_status='PROVISIONAL'
             AND lower(country)='unknown' RETURNING competition_id""",
        (resolved_country, resolved_continent, resolved_country, competition),
    ).fetchone()
    if updated is None:
        return None
    return {
        "competition_id": str(competition),
        "country": resolved_country,
        "continent": resolved_continent,
        "source_snapshots": sorted({snapshot for ids in codes.values() for snapshot in ids}),
    }


def refresh_competition_geography(
    connection: Connection[Any], data_root: Path, provider: str
) -> dict[str, Any]:
    """Replay retained metadata without requests, identity admissions or forecasts."""
    if provider not in {"fotmob", "pitchapi"}:
        raise ValueError("unsupported geography provider")
    pending = connection.execute(
        """SELECT c.competition_id, m.provider_competition_id
           FROM football.product_competitions c
           JOIN football.competition_provider_mappings m ON m.competition_id=c.competition_id
           JOIN football.providers p ON p.id=m.provider_id
           WHERE p.code=%s AND m.valid_to IS NULL
             AND c.metadata_status='PROVISIONAL' AND lower(c.country)='unknown'
           ORDER BY c.competition_id""",
        (provider,),
    ).fetchall()
    pending = [
        row
        for row in pending
        if row[0] == stable_id("provider-scoped-competition", provider, row[1])
    ]
    evidence: dict[str, dict[str, set[str]]] = {row[1]: {} for row in pending}
    report: dict[str, Any] = {
        "updated": [],
        "unresolved": 0,
        "conflicting": [],
        "invalid_snapshots": [],
        "unsupported_codes": [],
    }
    if not pending:
        return report
    report["invalid_snapshots"] = _retained_geography(connection, data_root, provider, evidence)
    report["unsupported_codes"] = sorted(
        {code for codes in evidence.values() for code in codes if country_name(code) is None}
    )
    for competition, identifier in pending:
        codes = evidence[identifier]
        names = {country_name(code) for code in codes}
        if len(names) != 1 or None in names:
            report["unresolved"] += 1
            if len(names) > 1:
                report["conflicting"].append(identifier)
            continue
        country = names.pop()
        assert country is not None
        updated = _fill_country(connection, competition, country, codes)
        if updated is not None:
            report["updated"].append(updated)
    return report
