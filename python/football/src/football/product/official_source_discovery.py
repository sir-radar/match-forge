"""Nominate official sources for MatchForge competitions that have none.

Evidence comes from Wikidata (CC0): a football competition (sport P641 = Q2736,
not a season P3450) with an organizer (P664) that has an official website (P856).
Queries look up the gap competitions' names (English label or alias) in small
batches; a global scan of football competitions times out. A candidate is
nominated only when exactly one such competition matches in the same country.
Candidates start DISCOVERED: nothing here trusts a publisher, binds an identity
or writes football data.

The job is bounded by the configured candidate limit, repeatable, and resumes
where it stopped because existing and previously rejected candidates are skipped.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.external_source_http import source_url
from football.product.official_source_catalog import canonical_domain
from football.storage.raw import ImmutableFileStore

WIKIDATA_ENDPOINT = "https://query.wikidata.org/sparql"
ENTITY = "https://www.wikidata.org/wiki/"
USER_AGENT = "MatchForge/1.0 (official source discovery)"
ACTOR = "system:official-source-discovery"
MAX_RESPONSE_BYTES = 5_000_000
BATCH_SIZE = 25
MAX_GAPS = 500
WIKIDATA_QUERY = """
SELECT ?name ?comp ?compLabel ?countryLabel ?countryCode ?org ?orgLabel ?orgSite ?compSite WHERE {
  VALUES ?name { %s }
  { ?comp rdfs:label ?name } UNION { ?comp skos:altLabel ?name }
  ?comp wdt:P641 wd:Q2736 ; wdt:P664 ?org .
  FILTER NOT EXISTS { ?comp wdt:P3450 ?parent }
  ?org wdt:P856 ?orgSite .
  OPTIONAL { ?comp wdt:P856 ?compSite }
  OPTIONAL { ?comp wdt:P17 ?country . OPTIONAL { ?country wdt:P297 ?countryCode } }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}
LIMIT 5000
"""
# MatchForge names home nations; Wikidata usually records the sovereign state.
_COUNTRY_ALIASES = {
    "england": "united kingdom",
    "scotland": "united kingdom",
    "wales": "united kingdom",
    "northern ireland": "united kingdom",
}
_REGIONS = {
    "europe": "EUROPE",
    "africa": "AFRICA",
    "asia": "ASIA",
    "oceania": "OCEANIA",
    "north america": "AMERICAS",
    "south america": "AMERICAS",
    "americas": "AMERICAS",
}


@dataclass
class WikidataCompetition:
    item: str
    label: str
    names: set[str]
    country: str | None
    country_code: str | None
    organizer: str
    organizer_label: str
    organizer_site: str
    competition_site: str | None


@dataclass
class DiscoverySummary:
    operation: str = "discover"
    evidence: list[str] = field(default_factory=list)
    wikidata_competitions: int = 0
    gaps_checked: int = 0
    nominated: list[str] = field(default_factory=list)
    skipped_existing: int = 0
    unmatched_gaps: int = 0
    limit: int = 0
    limit_reached: bool = False
    # Name batches not queried because Wikidata refused or failed; the next run retries them.
    batches_skipped: int = 0
    lookup_error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        result = self.__dict__ | {"nominated_count": len(self.nominated)}
        if self.lookup_error is not None and not self.evidence:
            result |= {"status": "FAILED", "issue": f"Wikidata lookup failed: {self.lookup_error}"}
        elif self.lookup_error is not None:
            result["status"] = "COMPLETED_WITH_ERRORS"
            result["errors"] = {"wikidata": self.lookup_error}
        return result


def normalize(value: str) -> str:
    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _literal(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"@en'


_RETRYABLE = {429, 503, 504}
_MAX_RETRY_AFTER = 90.0


def fetch_wikidata(names: list[str], timeout: float = 60.0) -> bytes:
    """One query; a refusal waits once for Retry-After (at most 90 s), then raises."""
    query = WIKIDATA_QUERY % " ".join(_literal(name) for name in names)
    url = WIKIDATA_ENDPOINT + "?" + urllib.parse.urlencode({"query": query})
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/sparql-results+json"}
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload: bytes = response.read(MAX_RESPONSE_BYTES + 1)
            break
        except urllib.error.HTTPError as error:
            retry_after = error.headers.get("Retry-After", "") if error.headers else ""
            if attempt or error.code not in _RETRYABLE or not retry_after.isdigit():
                raise
            time.sleep(min(float(retry_after), _MAX_RETRY_AFTER))
    if len(payload) > MAX_RESPONSE_BYTES:
        raise ValueError("Wikidata response exceeds the discovery limit")
    return payload


def parse_wikidata(payload: bytes) -> dict[str, WikidataCompetition]:
    competitions: dict[str, WikidataCompetition] = {}
    for row in json.loads(payload)["results"]["bindings"]:

        def value(key: str, row: dict[str, Any] = row) -> str | None:
            item = row.get(key)
            return str(item["value"]) if item else None

        item, label, site = value("comp"), value("compLabel"), value("orgSite")
        if not item or not label or not site:
            continue
        qid = item.rsplit("/", 1)[-1]
        if not _https(site) or re.fullmatch(r"Q\d+", label):
            continue
        found = competitions.get(qid)
        if found is None:
            organizer = value("org") or ""
            competition_site = value("compSite")
            found = WikidataCompetition(
                item=qid,
                label=label,
                names={normalize(label)},
                country=value("countryLabel"),
                country_code=value("countryCode"),
                organizer=organizer.rsplit("/", 1)[-1],
                organizer_label=value("orgLabel") or label,
                organizer_site=site,
                competition_site=competition_site if _https(competition_site) else None,
            )
            competitions[qid] = found
        if name := value("name"):
            found.names.add(normalize(name))
    return competitions


def _https(value: str | None) -> bool:
    if not value:
        return False
    try:
        source_url(value)
    except ValueError:
        return False
    return True


def _country_matches(product_country: str, candidate: WikidataCompetition) -> bool:
    if candidate.country is None:
        return False
    wanted = normalize(product_country)
    actual = normalize(candidate.country)
    return actual in {wanted, _COUNTRY_ALIASES.get(wanted)}


def _code(value: str, prefix: str) -> str:
    slug = "_".join(normalize(value).split())[:48]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", slug):
        slug = f"{prefix}_{hashlib.sha256(value.encode()).hexdigest()[:10]}"
    return slug


def _gaps(connection: Connection[Any]) -> list[tuple[str, str, str, str, int]]:
    """Covered MatchForge competitions with no official scope or candidate yet."""
    return list(
        connection.execute(
            """SELECT c.competition_id::text, c.name, c.country, c.continent, count(f.fixture_id)
               FROM football.product_competitions c
               JOIN football.product_fixtures f USING (competition_id)
               WHERE NOT EXISTS (
                   SELECT 1 FROM football.official_source_scopes s
                   WHERE s.competition_id = c.competition_id
                      OR s.discovery->>'competition_id' = c.competition_id::text)
               GROUP BY c.competition_id
               ORDER BY count(f.fixture_id) DESC, c.competition_id
               LIMIT %s""",
            (MAX_GAPS,),
        ).fetchall()
    )


def _known_item(connection: Connection[Any], item: str) -> bool:
    return (
        connection.execute(
            """SELECT 1 FROM football.official_source_scopes
               WHERE discovery->>'wikidata_competition' = %s""",
            (item,),
        ).fetchone()
        is not None
    )


def _publisher(
    connection: Connection[Any], candidate: WikidataCompetition, continent: str
) -> tuple[str, bool]:
    domain = canonical_domain(candidate.organizer_site)
    existing = connection.execute(
        "SELECT publisher_code FROM football.official_source_publishers WHERE canonical_domain=%s",
        (domain,),
    ).fetchone()
    if existing is not None:
        return str(existing[0]), False
    code = _code(domain.replace(".", " ").replace("-", " "), "publisher")
    if connection.execute(
        "SELECT 1 FROM football.official_source_publishers WHERE publisher_code=%s", (code,)
    ).fetchone():
        code = f"{code[:50]}_{hashlib.sha256(domain.encode()).hexdigest()[:8]}"
    connection.execute(
        """INSERT INTO football.official_source_publishers
           (publisher_code, publisher_name, region, country_code, website, canonical_domain,
            ownership_evidence_urls, origin)
           VALUES (%s,%s,%s,%s,%s,%s,%s,'DISCOVERY')""",
        (
            code,
            candidate.organizer_label[:200],
            _REGIONS.get(normalize(continent), "GLOBAL"),
            candidate.country_code
            if candidate.country_code and re.fullmatch(r"[A-Z]{2}", candidate.country_code)
            else None,
            candidate.organizer_site,
            domain,
            [ENTITY + candidate.organizer],
        ),
    )
    return code, True


def _lookup(
    names: list[str],
    data_root: Path,
    fetch: Callable[[list[str]], bytes],
    summary: DiscoverySummary,
) -> tuple[dict[str, WikidataCompetition], dict[str, str]]:
    """Query names in batches, keeping each raw response as immutable evidence."""
    competitions: dict[str, WikidataCompetition] = {}
    evidence: dict[str, str] = {}
    batches = range(0, len(names), BATCH_SIZE)
    for index, start in enumerate(batches):
        try:
            payload = fetch(names[start : start + BATCH_SIZE])
        except (OSError, ValueError) as error:
            # Keep what earlier batches found; refusals are not retried in a loop.
            summary.lookup_error = str(error)
            summary.batches_skipped = len(batches) - index
            break
        digest = hashlib.sha256(payload).hexdigest()
        relative = f"raw/official-sources/discovery/wikidata-{digest}.json"
        ImmutableFileStore(data_root).publish(relative, payload)
        summary.evidence.append(relative)
        for item, found in parse_wikidata(payload).items():
            evidence.setdefault(item, relative)
            if item in competitions:
                competitions[item].names |= found.names
            else:
                competitions[item] = found
    summary.wikidata_competitions = len(competitions)
    return competitions, evidence


def discover(
    connection: Connection[Any],
    data_root: Path,
    fetch: Callable[[list[str]], bytes] = fetch_wikidata,
) -> dict[str, Any]:
    settings = connection.execute(
        "SELECT discovery_max_candidates FROM football.official_source_settings"
    ).fetchone()
    limit = int(settings[0]) if settings else 25
    summary = DiscoverySummary(limit=limit)
    gaps = _gaps(connection)
    competitions, evidence = _lookup(
        sorted({name for _id, name, *_rest in gaps}), data_root, fetch, summary
    )
    by_name: dict[str, list[WikidataCompetition]] = {}
    for candidate in competitions.values():
        for name in candidate.names:
            by_name.setdefault(name, []).append(candidate)
    with connection.transaction():
        for competition_id, name, country, continent, _fixtures in gaps:
            summary.gaps_checked += 1
            matches = [
                item for item in by_name.get(normalize(name), []) if _country_matches(country, item)
            ]
            # Two organizers for one name is ambiguous; nominate nothing.
            if len(matches) != 1:
                summary.unmatched_gaps += 1
                continue
            candidate = matches[0]
            if _known_item(connection, candidate.item):
                summary.skipped_existing += 1
                continue
            if len(summary.nominated) >= limit:
                summary.limit_reached = True
                break
            if _nominate(
                connection,
                candidate,
                competition_id,
                name,
                country,
                continent,
                evidence[candidate.item],
            ):
                summary.nominated.append(f"{candidate.item}:{name}")
            else:
                summary.skipped_existing += 1
    return summary.as_dict()


def _nominate(
    connection: Connection[Any],
    candidate: WikidataCompetition,
    competition_id: str,
    name: str,
    country: str,
    continent: str,
    evidence_path: str,
) -> bool:
    """Add a DISCOVERED scope, reusing the publisher that owns the organizer's domain."""
    if connection.execute(
        """SELECT 1 FROM football.official_source_scopes s
           JOIN football.official_source_publishers p USING (publisher_code)
           WHERE p.canonical_domain=%s AND lower(s.name)=lower(%s)""",
        (canonical_domain(candidate.organizer_site), candidate.label[:200]),
    ).fetchone():
        return False
    publisher, created = _publisher(connection, candidate, continent)
    if created:
        connection.execute(
            """INSERT INTO football.official_source_events
               (publisher_code, action, to_status, actor, reason, details)
               VALUES (%s,'DISCOVERED',NULL,%s,%s,%s)""",
            (
                publisher,
                ACTOR,
                f"Wikidata lists {candidate.organizer_label} as organizer of {candidate.label}",
                Jsonb({"wikidata_organizer": candidate.organizer}),
            ),
        )
    scope = _code(candidate.label, "scope")
    taken = {
        row[0]
        for row in connection.execute(
            "SELECT scope_code FROM football.official_source_scopes WHERE publisher_code=%s",
            (publisher,),
        )
    }
    base, suffix = scope[:56], 2
    while scope in taken:
        scope, suffix = f"{base}_{suffix}", suffix + 1
    reason = (
        f"MatchForge covers {name} ({country}) without an official source. Wikidata names "
        f"{candidate.organizer_label} as organizer with website {candidate.organizer_site}. "
        "Ownership, resources and access are unverified."
    )
    connection.execute(
        """INSERT INTO football.official_source_scopes
           (publisher_code, scope_code, name, url, status, reason_code, reason, evidence_urls,
            origin, discovery)
           VALUES (%s,%s,%s,%s,'DISCOVERED','WIKIDATA_ORGANIZER_GAP',%s,%s,'DISCOVERY',%s)""",
        (
            publisher,
            scope,
            candidate.label[:200],
            candidate.competition_site or candidate.organizer_site,
            reason,
            [ENTITY + candidate.item, ENTITY + candidate.organizer],
            Jsonb(
                {
                    "competition_id": competition_id,
                    "competition_name": name,
                    "wikidata_competition": candidate.item,
                    "wikidata_organizer": candidate.organizer,
                    "evidence_path": evidence_path,
                }
            ),
        ),
    )
    connection.execute(
        """INSERT INTO football.official_source_events
           (publisher_code, scope_code, action, to_status, actor, reason, details)
           VALUES (%s,%s,'DISCOVERED','DISCOVERED',%s,%s,%s)""",
        (publisher, scope, ACTOR, reason, Jsonb({"wikidata_competition": candidate.item})),
    )
    return True
