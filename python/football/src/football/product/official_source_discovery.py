"""Nominate official sources for MatchForge competitions that have none.

Evidence comes from Wikidata (CC0): a football competition (sport P641 = Q2736,
not a season P3450) with an organizer (P664) that has an official website (P856).
Queries look up the gap competitions' names (English label or alias) in small
batches; a global scan of football competitions times out. A candidate is
nominated only when exactly one such competition matches in the same country.
Candidates start DISCOVERED: nothing here trusts a publisher, binds an identity
or writes football data.

Lookups are bounded, cached and resumable (see official_source_lookup): the
SPARQL service is tried first in adaptive batches, the Wikidata Action API
answers names the service could not, and each name's outcome is checkpointed.
When Wikidata is unavailable, a gap whose country already has exactly one
admitted official publisher is nominated under that publisher instead.

Nomination is bounded by the configured candidate limit, repeatable, and never
renominates existing or previously rejected candidates.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product import official_source_lookup as lookup
from football.product.external_source_http import source_url
from football.product.official_source_catalog import canonical_domain

ENTITY = "https://www.wikidata.org/wiki/"
ACTOR = "system:official-source-discovery"
MAX_GAPS = 500
FOOTBALL = "Q2736"
_RUNNABLE = ("ADMITTED", "ENABLED", "PAUSED")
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
    # SPARQL batches not answered because Wikidata refused or failed.
    batches_skipped: int = 0
    lookup_error: str | None = None
    # Candidates nominated under the country's one admitted publisher.
    registry_nominated: int = 0
    # Earliest time a deferred or failed name may be looked up again.
    resume_at: str | None = None
    lookup: dict[str, Any] = field(default_factory=dict)

    def later(self, moment: datetime) -> None:
        value = moment.isoformat()
        self.resume_at = value if self.resume_at is None else min(self.resume_at, value)

    def as_dict(self) -> dict[str, Any]:
        result = self.__dict__ | {"nominated_count": len(self.nominated)}
        answered = self.evidence or self.lookup.get("cache_hits")
        if self.lookup_error is not None and not answered and not self.nominated:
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


def wikidata_query(names: list[str]) -> str:
    return WIKIDATA_QUERY % " ".join(_literal(name) for name in names)


def fetch_wikidata(names: list[str], timeout: float = 60.0) -> bytes:
    """One query-service request for a batch of names; never retries by itself."""
    return lookup.fetch_sparql(wikidata_query(names), timeout)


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


def _claims(entity: dict[str, Any], prop: str) -> list[Any]:
    values = []
    for claim in entity.get("claims", {}).get(prop, []):
        if claim.get("rank") == "deprecated":
            continue
        value = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
        if value is not None:
            values.append(value["id"] if isinstance(value, dict) and "id" in value else value)
    return values


def _label(entity: dict[str, Any]) -> str | None:
    label = entity.get("labels", {}).get("en", {}).get("value")
    return str(label) if label else None


def action_bundle(
    name: str, fetch: Callable[[dict[str, str]], bytes], run: Callable[..., bytes]
) -> bytes:
    """Answer one name through the Action API; returns the evidence bundle."""
    search = run(
        lambda: fetch(
            {
                "action": "wbsearchentities",
                "search": name,
                "language": "en",
                "type": "item",
                "limit": "10",
            }
        )
    )
    wanted = normalize(name)
    ids = [
        item["id"]
        for item in json.loads(search).get("search", [])
        if wanted
        in {
            normalize(str(item.get("label", ""))),
            normalize(str(item.get("match", {}).get("text", ""))),
        }
    ][:10]
    entities: bytes = b"{}"
    related: bytes = b"{}"
    if ids:
        entities = run(
            lambda: fetch(
                {
                    "action": "wbgetentities",
                    "ids": "|".join(ids),
                    "props": "claims|labels|aliases",
                    "languages": "en",
                }
            )
        )
        linked: set[str] = set()
        for entity in json.loads(entities).get("entities", {}).values():
            if FOOTBALL in _claims(entity, "P641") and not _claims(entity, "P3450"):
                linked |= set(_claims(entity, "P664")[:5]) | set(_claims(entity, "P17")[:2])
        if linked:
            related = run(
                lambda: fetch(
                    {
                        "action": "wbgetentities",
                        "ids": "|".join(sorted(linked)[:50]),
                        "props": "claims|labels",
                        "languages": "en",
                    }
                )
            )
    bundle = {
        "form": lookup.ACTION_API,
        "name": name,
        "search": json.loads(search),
        "entities": json.loads(entities),
        "related": json.loads(related),
    }
    return json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()


def parse_action_bundle(payload: bytes) -> dict[str, WikidataCompetition]:
    """The same facts as parse_wikidata, read from an Action API evidence bundle."""
    bundle = json.loads(payload)
    wanted = normalize(bundle["name"])
    related = bundle.get("related", {}).get("entities", {})
    competitions: dict[str, WikidataCompetition] = {}
    for qid, entity in bundle.get("entities", {}).get("entities", {}).items():
        label = _label(entity)
        aliases = {normalize(item["value"]) for item in entity.get("aliases", {}).get("en", [])}
        names = {normalize(label or "")} | aliases
        if (
            label is None
            or wanted not in names
            or FOOTBALL not in _claims(entity, "P641")
            or _claims(entity, "P3450")
        ):
            continue
        country_id = next(iter(_claims(entity, "P17")), None)
        country = related.get(country_id, {}) if country_id else {}
        codes = _claims(country, "P297") if country else []
        competition_sites = [site for site in _claims(entity, "P856") if _https(site)]
        for organizer in _claims(entity, "P664"):
            org = related.get(organizer)
            sites = [site for site in _claims(org, "P856") if _https(site)] if org else []
            if not org or not sites:
                continue
            competitions[qid] = WikidataCompetition(
                item=qid,
                label=label,
                names=names - {""},
                country=_label(country) if country else None,
                country_code=str(codes[0]) if codes else None,
                organizer=organizer,
                organizer_label=_label(org) or label,
                organizer_site=sites[0],
                competition_site=competition_sites[0] if competition_sites else None,
            )
            break
    return competitions


def _parse(evidence: lookup.Evidence) -> dict[str, WikidataCompetition]:
    if evidence.form == lookup.ACTION_API:
        return parse_action_bundle(evidence.payload)
    return parse_wikidata(evidence.payload)


class _Found:
    """Competitions found so far and the evidence that first showed each."""

    def __init__(self) -> None:
        self.competitions: dict[str, WikidataCompetition] = {}
        self.evidence: dict[str, str] = {}

    def add(self, evidence: lookup.Evidence) -> set[str]:
        names: set[str] = set()
        for item, found in _parse(evidence).items():
            self.evidence.setdefault(item, evidence.path)
            names |= found.names
            if item in self.competitions:
                self.competitions[item].names |= found.names
            else:
                self.competitions[item] = found
        return names


def _from_cache(
    names: list[str],
    data_root: Path,
    checkpoints: lookup.Checkpoints,
    clock: lookup.Clock,
    found: _Found,
    report: lookup.LookupReport,
    summary: DiscoverySummary,
) -> list[str]:
    """Answer fresh names from kept evidence, defer names in backoff, return the rest."""
    by_key = {normalize(name): name for name in names if normalize(name)}
    state = checkpoints.load(by_key)
    now = clock.now()
    pending: list[str] = []
    for key, name in sorted(by_key.items()):
        row = state.get(key, {})
        path, looked_up, retry = (
            row.get("evidence_path"),
            row.get("looked_up_at"),
            row.get("next_attempt_at"),
        )
        if (
            path
            and looked_up
            and looked_up > now - lookup.CACHE_TTL
            and (data_root / path).is_file()
        ):
            found.add(lookup.Evidence(path, row["evidence_form"], (data_root / path).read_bytes()))
            report.cache_hits += 1
        elif retry is not None and retry > now:
            report.deferred += 1
            summary.later(retry)
        else:
            pending.append(name)
    return pending


def _lookup(
    connection: Connection[Any],
    names: list[str],
    data_root: Path,
    fetch: Callable[[list[str]], bytes],
    fetch_action: Callable[[dict[str, str]], bytes],
    clock: lookup.Clock,
    summary: DiscoverySummary,
) -> _Found:
    """Resolve gap names from cache, the SPARQL service, then the Action API."""
    report = lookup.LookupReport()
    budget = lookup.Budget(clock, report)
    checkpoints = lookup.Checkpoints(connection, clock)
    found = _Found()
    pending = _from_cache(names, data_root, checkpoints, clock, found, report, summary)

    def answered(evidence: lookup.Evidence, batch: list[str]) -> None:
        summary.evidence.append(evidence.path)
        matched = found.add(evidence)
        for name in batch:
            hit = normalize(name) in matched
            report.found += int(hit)
            report.no_match += int(not hit)
            checkpoints.answered(normalize(name), name, hit, evidence)

    fallback: list[str] = []
    size = lookup.BATCH_SIZE
    queue = [pending[i : i + size] for i in range(0, len(pending), size)]
    while queue:
        batch = queue.pop(0)
        record = lookup.QueryRecord(lookup.SPARQL, len(batch))
        report.queries.append(record)
        try:
            payload = lookup.attempt(
                functools.partial(fetch, batch),
                record,
                budget,
                clock,
                split_on_timeout=len(batch) > 1,
            )
        except lookup.LookupRequestError as error:
            summary.lookup_error = f"{error.code}: {error}"
            if error.code in {"QUERY_TIMEOUT", "TIMEOUT"} and len(batch) > 1:
                # A smaller query is likelier to finish; later batches shrink too.
                half = len(batch) // 2
                size = max(1, half)
                rest = [name for later in queue for name in later]
                queue = [batch[:half], batch[half:]]
                queue += [rest[i : i + size] for i in range(0, len(rest), size)]
                report.batch_size_final = size
                continue
            fallback += batch
            if error.code in {"RATE_LIMITED", "UNAVAILABLE", "REFUSED", "BUDGET_EXHAUSTED"}:
                # Stop asking the query service in this run.
                report.stopped_reason = report.stopped_reason or f"SPARQL_{error.code}"
                summary.batches_skipped += 1 + len(queue)
                fallback += [name for later in queue for name in later]
                queue = []
            else:
                summary.batches_skipped += 1
            continue
        record.results = len(parse_wikidata(payload))
        answered(lookup.keep(data_root, lookup.SPARQL, payload), batch)

    _fallback(
        fallback, data_root, fetch_action, clock, budget, checkpoints, report, summary, answered
    )
    summary.lookup = report.as_dict()
    summary.wikidata_competitions = len(found.competitions)
    return found


def _fallback(
    names: list[str],
    data_root: Path,
    fetch_action: Callable[[dict[str, str]], bytes],
    clock: lookup.Clock,
    budget: lookup.Budget,
    checkpoints: lookup.Checkpoints,
    report: lookup.LookupReport,
    summary: DiscoverySummary,
    answered: Callable[[lookup.Evidence, list[str]], None],
) -> None:
    """Answer names the query service could not, one bounded Action API lookup each."""
    stop: lookup.LookupRequestError | None = None
    for index, name in enumerate(names):
        if stop is None and index >= lookup.ACTION_API_MAX_NAMES:
            stop = lookup.LookupRequestError("NAME_LIMIT", "Action API name limit reached")
        if stop is not None:
            retry = checkpoints.failed(normalize(name), name, stop, stop.retry_after or 0.0)
            report.failed += 1
            summary.later(retry)
            continue
        record = lookup.QueryRecord(lookup.ACTION_API, 1)
        report.queries.append(record)
        report.action_api_names += 1
        try:
            payload = action_bundle(
                name,
                fetch_action,
                lambda request, record=record: lookup.attempt(
                    request, record, budget, clock, split_on_timeout=False
                ),
            )
        except (lookup.LookupRequestError, ValueError, KeyError) as raw:
            error = lookup.classify(raw)
            summary.lookup_error = f"{error.code}: {error}"
            retry = checkpoints.failed(normalize(name), name, error, error.retry_after or 0.0)
            report.failed += 1
            summary.later(retry)
            if error.code in {"RATE_LIMITED", "UNAVAILABLE", "REFUSED", "BUDGET_EXHAUSTED"}:
                report.stopped_reason = f"ACTION_API_{error.code}"
                stop = error
            continue
        evidence = lookup.keep(data_root, lookup.ACTION_API, payload)
        record.results = len(parse_action_bundle(payload))
        answered(evidence, [name])


def _registry_candidates(connection: Connection[Any]) -> dict[str, tuple[str, str, str]]:
    """Countries with one admitted official publisher: country -> (publisher, scope, url)."""
    rows = connection.execute(
        """SELECT lower(c.country), min(s.publisher_code), min(s.scope_code), min(p.website),
                  count(DISTINCT s.publisher_code)
           FROM football.official_source_scopes s
           JOIN football.official_source_publishers p USING (publisher_code)
           JOIN football.product_competitions c USING (competition_id)
           WHERE s.status = ANY(%s)
           GROUP BY lower(c.country)""",
        (list(_RUNNABLE),),
    ).fetchall()
    return {row[0]: (row[1], row[2], row[3]) for row in rows if row[4] == 1}


def discover(
    connection: Connection[Any],
    data_root: Path,
    fetch: Callable[[list[str]], bytes] = fetch_wikidata,
    *,
    fetch_action: Callable[[dict[str, str]], bytes] = lookup.fetch_action,
    clock: lookup.Clock | None = None,
) -> dict[str, Any]:
    settings = connection.execute(
        "SELECT discovery_max_candidates FROM football.official_source_settings"
    ).fetchone()
    limit = int(settings[0]) if settings else 25
    summary = DiscoverySummary(limit=limit)
    gaps = _gaps(connection)
    with connection.transaction():
        found = _lookup(
            connection,
            sorted({name for _id, name, *_rest in gaps}),
            data_root,
            fetch,
            fetch_action,
            clock or lookup.Clock(),
            summary,
        )
    with connection.transaction():
        _nominate_gaps(connection, gaps, found, summary, limit)
    return summary.as_dict()


def _nominate_gaps(
    connection: Connection[Any],
    gaps: list[tuple[str, str, str, str, int]],
    found: _Found,
    summary: DiscoverySummary,
    limit: int,
) -> None:
    by_name: dict[str, list[WikidataCompetition]] = {}
    for candidate in found.competitions.values():
        for name in candidate.names:
            by_name.setdefault(name, []).append(candidate)
    registry = _registry_candidates(connection)
    for competition_id, name, country, continent, _fixtures in gaps:
        summary.gaps_checked += 1
        matches = [
            item for item in by_name.get(normalize(name), []) if _country_matches(country, item)
        ]
        holder = registry.get(country.lower()) if not matches else None
        if len(summary.nominated) >= limit and (len(matches) == 1 or holder is not None):
            summary.limit_reached = True
            return
        if len(matches) != 1:
            # Two organizers for one name is ambiguous; nominate nothing from Wikidata.
            if holder is not None and _nominate_registry(
                connection, holder, competition_id, name, country
            ):
                summary.nominated.append(f"{holder[0]}:{name}")
                summary.registry_nominated += 1
            else:
                summary.unmatched_gaps += 1
            continue
        candidate = matches[0]
        if not _known_item(connection, candidate.item) and _nominate(
            connection,
            candidate,
            competition_id,
            name,
            country,
            continent,
            found.evidence[candidate.item],
        ):
            summary.nominated.append(f"{candidate.item}:{name}")
        else:
            summary.skipped_existing += 1


def _nominate_registry(
    connection: Connection[Any],
    holder: tuple[str, str, str],
    competition_id: str,
    name: str,
    country: str,
) -> bool:
    """Nominate a gap under the one admitted official publisher of its country."""
    publisher, admitted_scope, website = holder
    if connection.execute(
        """SELECT 1 FROM football.official_source_scopes
           WHERE publisher_code=%s AND lower(name)=lower(%s)""",
        (publisher, name[:200]),
    ).fetchone():
        return False
    taken = {
        row[0]
        for row in connection.execute(
            "SELECT scope_code FROM football.official_source_scopes WHERE publisher_code=%s",
            (publisher,),
        )
    }
    scope = base = _code(name, "scope")[:56]
    suffix = 2
    while scope in taken:
        scope, suffix = f"{base}_{suffix}", suffix + 1
    reason = (
        f"MatchForge covers {name} ({country}) without an official source. {publisher} is the "
        f"only admitted official publisher for {country} (scope {admitted_scope}); whether it "
        "publishes this competition, and where, is unverified."
    )
    connection.execute(
        """INSERT INTO football.official_source_scopes
           (publisher_code, scope_code, name, url, status, reason_code, reason, evidence_urls,
            origin, discovery)
           VALUES (%s,%s,%s,%s,'DISCOVERED','REGISTRY_COUNTRY_PUBLISHER',%s,'{}','DISCOVERY',%s)""",
        (
            publisher,
            scope,
            name[:200],
            website,
            reason,
            Jsonb(
                {
                    "competition_id": competition_id,
                    "competition_name": name,
                    "basis": "REGISTRY_COUNTRY_PUBLISHER",
                    "admitted_scope": f"{publisher}/{admitted_scope}",
                }
            ),
        ),
    )
    connection.execute(
        """INSERT INTO football.official_source_events
           (publisher_code, scope_code, action, to_status, actor, reason, details)
           VALUES (%s,%s,'DISCOVERED','DISCOVERED',%s,%s,%s)""",
        (publisher, scope, ACTOR, reason, Jsonb({"admitted_scope": admitted_scope})),
    )
    return True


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
