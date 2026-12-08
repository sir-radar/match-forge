"""Official source registry jobs: catalog reconciliation, inspection and acquisition.

Each job runs as an OFFICIAL_SOURCES sync run in its own lane. Inspection and
acquisition read publisher resources through the bounded HTTPS reader used for
external sources (public addresses only, robots policy, request and size limits),
keep the exact bytes immutably and parse them with an existing normalizer. A new
publisher therefore needs no code when its resource matches a registered adapter;
any other format is recorded as ADAPTER_REQUIRED.

Nothing here writes canonical football data. Official precedence and corrections
stay disabled until the federation gates in docs/project-status.json allow them.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.contracts.observations import ObservationProvenance, ObservationTime, ScoreBasis
from football.contracts.observations_v2 import (
    FixtureObservationV2,
    ResultObservationV2,
    TeamObservationV2,
)
from football.product import official_formats, official_source_browser
from football.product import official_source_repair as repair
from football.product.external_source_http import Page, SourceAccessError, SourceReader
from football.product.official_source_catalog import (
    CATALOG_PATH,
    canonical_domain,
    load_catalog,
)
from football.product.provider_admission import (
    ProviderSuspendedError,
    require_provider_permission,
)
from football.providers.native.reader import native_json
from football.providers.normalization import files
from football.providers.normalization.common import (
    NormalizationContext,
    NormalizationResult,
    ObservationCollector,
)
from football.storage.raw import ImmutableFileStore

STATUS_PATH = Path(__file__).resolve().parents[5] / "docs/project-status.json"
SYSTEM_ACTOR = "system:official-sources"
# Access refusals are kept as ACCESS_RESTRICTED rather than retried as transient.
_RESTRICTED = {
    "AUTH_REQUIRED",
    "PAID_ONLY",
    "ACCESS_DENIED",
    "ROBOTS_DENIED",
    "RESTRICTED_DESTINATION",
    "REDIRECT_REVIEW",
}
_FORMAT_ERRORS = {"UNSUPPORTED_CONTENT", "RESPONSE_LIMIT"}
_RUNNABLE = {"ADMITTED", "ENABLED", "PAUSED"}
# Resource roles recorded by Admin source edits (SOURCE_REVISED events).
_FEED_ROLES = {"FIXTURES_AND_RESULTS", "FIXTURE_SCHEDULE", "MATCH_RESULTS", "ARCHIVE"}
_NOT_FEEDS = {"ANNOUNCEMENT", "STANDINGS", "MATCH_REPORT", "CORRECTION_NOTICES"}
_FINDING_SAMPLE = 20


@dataclass(frozen=True)
class ParseOptions:
    """Per-scope inputs a configurable adapter reads."""

    extraction: Mapping[str, Any] | None = None
    resource_url: str | None = None
    score_basis: str | None = None

    @property
    def basis(self) -> ScoreBasis:
        return cast(ScoreBasis, self.score_basis or "UNKNOWN")


def _options(scope: Mapping[str, Any], url: str) -> ParseOptions:
    return ParseOptions(scope.get("extraction"), url, scope.get("score_basis"))


def settings_digest(scope: Mapping[str, Any]) -> str:
    """Identifies the declarative mapping an extraction used ('' when none)."""
    settings = scope.get("extraction")
    if not settings:
        return ""
    canonical = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _native_document_id(url: str | None) -> str | None:
    """The publisher's document number in a URL path, such as 2026101809.pdf."""
    if not url:
        return None
    found = re.search(r"/(\d{6,16})\.pdf$", urlsplit(url).path)
    return found[1] if found else None


@dataclass(frozen=True)
class Adapter:
    """A code-owned parser an Admin can assign to a scope without code changes."""

    code: str
    description: str
    content_types: frozenset[str]
    normalizer: Callable[[ObservationCollector, object], None] | None
    decode_json: bool
    extension: str
    # Bumped whenever the parse of the same bytes could change, so a re-extraction
    # is recorded beside, not over, the earlier one.
    version: str = "1"
    # Builds the normalizer from the scope's declarative extraction settings,
    # resource URL and score basis, for adapters that need them.
    configure: Callable[[ParseOptions], Callable[[ObservationCollector, object], None]] | None = (
        None
    )
    # Declarative adapters are tried during inspection only when settings exist.
    needs_settings: bool = False

    def parse(
        self,
        raw: bytes,
        *,
        publisher: str,
        competition: str | None,
        season: str | None,
        kickoff_timezone: str | None = None,
        options: ParseOptions | None = None,
    ) -> NormalizationResult:
        now = datetime.now(UTC)
        context = NormalizationContext(
            provenance=ObservationProvenance(
                provider=f"official_{publisher}",
                provider_native_id=None,
                source_snapshot_id=uuid.uuid4(),
                source_resource_id=uuid.uuid4(),
                source_sha256=hashlib.sha256(raw).hexdigest(),
            ),
            time=ObservationTime(observed_at=now, acquired_at=now, known_at=now),
            resource_key=self.code,
            competition_native_id=competition,
            season_label=season,
            # Official scopes use only a timezone verified for the scope; no country default.
            kickoff_timezone=kickoff_timezone,
            verified_timezone_only=True,
        )
        output = ObservationCollector(context, "results")
        try:
            if self.configure is not None:
                normalizer = self.configure(options or ParseOptions())
            else:
                assert self.normalizer is not None
                normalizer = self.normalizer
            normalizer(output, native_json(raw) if self.decode_json else raw)
        except official_formats.ExtractionUnavailable as error:
            output.finding("EXTRACTION_UNAVAILABLE", "resource", str(error))
        except ValueError as error:
            output.finding("RESOURCE_INVALID", "resource", str(error))
        return output.result()


# Resource formats an existing MatchForge normalizer already reads. Adding an
# entry is the only code change a new format needs.
ADAPTERS: dict[str, Adapter] = {
    "OPENFOOTBALL_JSON": Adapter(
        "OPENFOOTBALL_JSON",
        "football.json fixtures and results (a matches list with team1, team2 and score.ft)",
        frozenset({"application/json", "text/plain"}),
        files.openfootball,
        decode_json=True,
        extension="json",
    ),
    "FOOTBALL_DATA_CSV": Adapter(
        "FOOTBALL_DATA_CSV",
        "Results CSV with Div, Date, HomeTeam, AwayTeam, FTHG and FTAG columns",
        frozenset({"text/csv", "text/plain"}),
        files.football_data_uk,
        decode_json=False,
        extension="csv",
        version="2",
    ),
    "HTML_RESULTS_TABLE": Adapter(
        "HTML_RESULTS_TABLE",
        "An HTML results table mapped column by column in the scope's extraction settings",
        frozenset({"text/html", "application/xhtml+xml"}),
        None,
        decode_json=False,
        extension="html",
        configure=lambda options: official_formats.table_normalizer(
            options.extraction, pdf=False, score_basis=options.basis
        ),
        needs_settings=True,
        version="2",
    ),
    "PDF_RESULTS_TABLE": Adapter(
        "PDF_RESULTS_TABLE",
        "A text-layer PDF results table mapped column by column in the extraction settings",
        frozenset({"application/pdf"}),
        None,
        decode_json=False,
        extension="pdf",
        configure=lambda options: official_formats.table_normalizer(
            options.extraction, pdf=True, score_basis=options.basis
        ),
        needs_settings=True,
        version="2",
    ),
    "STRUCTURED_MATCH_DATA": Adapter(
        "STRUCTURED_MATCH_DATA",
        "Matches in schema.org SportsEvent JSON-LD, page JSON (__NEXT_DATA__) or a JSON endpoint",
        frozenset({"text/html", "application/xhtml+xml", "application/json", "text/plain"}),
        None,
        decode_json=False,
        extension="data",
        configure=lambda options: official_formats.structured_matches(
            options.basis, official_formats.team_directory(options.extraction)
        ),
        version="9",
    ),
    "WELEAGUE_SCORESHEET_PDF": Adapter(
        "WELEAGUE_SCORESHEET_PDF",
        "WE League match scoresheet PDF (halves, final score, kickoff); one match per file",
        frozenset({"application/pdf"}),
        None,
        decode_json=False,
        extension="pdf",
        configure=lambda options: official_formats.weleague_scoresheet(
            native_id=_native_document_id(options.resource_url), score_basis=options.basis
        ),
    ),
}
# Renders a publisher page and returns what it produced (see official_source_browser).
Browser = Callable[[str], list[official_source_browser.Document]]
# Binary formats the bounded reader may return for official scopes.
READER_TYPES = frozenset({"application/pdf"})


def official_reader(base: str) -> Callable[[str], Page]:
    return SourceReader(base, READER_TYPES)


# A season feed may take a page per round (Liga Portugal: 34) plus its cursor pages.
FEED_REQUESTS = repair.MAX_ROUNDS + repair.MAX_PAGES + 4


def official_feed_reader(base: str) -> Callable[[str], Page]:
    """The reader that acquires a scope's feed, with room for every page of a season."""
    return SourceReader(base, READER_TYPES, max_requests=FEED_REQUESTS)


def _federation_status() -> dict[str, Any]:
    status = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    return cast(dict[str, Any], status.get("official_source_federation", {}))


def canonical_writes() -> dict[str, str]:
    """Whether to apply routine official results, as recorded in project status."""
    federation = _federation_status()
    gate_g1, gate_g2 = federation.get("gate_g1"), federation.get("gate_g2")
    if gate_g1 == "PASS" and gate_g2 == "PASS":
        return {"status": "ALLOWED", "reason": "G1 and G2 passed"}
    return {
        "status": "GATED",
        "reason": f"Canonical writes wait for G1 and G2 (G1 {gate_g1 or 'NOT_STARTED'}, "
        f"G2 {gate_g2 or 'NOT_STARTED'}). Snapshots and parsed counts are kept for review.",
    }


def _authorized_canary(
    publisher: str, scope: str, snapshot_id: str | None, target: tuple[UUID, str] | None
) -> bool:
    if snapshot_id is None or target is None:
        return False
    federation = _federation_status()
    if federation.get("gate_g1") != "PASS" or federation.get("gate_g2") != "CANARY":
        return False
    fixture_id, native_id = target
    return {
        "publisher": publisher,
        "scope": scope,
        "snapshot_id": snapshot_id,
        "fixture_id": str(fixture_id),
        "native_id": native_id,
    } in federation.get("g2_canaries", [])


def _event(
    connection: Connection[Any],
    publisher: str,
    scope: str | None,
    action: str,
    reason: str,
    *,
    before: str | None = None,
    after: str | None = None,
    details: dict[str, Any] | None = None,
    actor: str = SYSTEM_ACTOR,
) -> None:
    connection.execute(
        """INSERT INTO football.official_source_events
           (publisher_code, scope_code, action, from_status, to_status, actor, reason, details)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (publisher, scope, action, before, after, actor, reason, Jsonb(details or {})),
    )


# --- Catalog reconciliation -------------------------------------------------


def reconcile_catalog(connection: Connection[Any], path: Path = CATALOG_PATH) -> dict[str, Any]:
    """Seed the registry from the catalog. Repeatable; never overrides Admin decisions.

    Catalog rows are inserted when missing. An existing catalog scope is refreshed
    only while no Admin action or automatic repair has touched it (revision 1), and
    a catalog publisher only until an Admin edits it (a PUBLISHER_EDITED event).
    Rows added by Admin or discovery are never changed here, so a corrected URL
    survives every reseed.
    """
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    catalog = load_catalog(path)
    summary: dict[str, Any] = {
        "operation": "reconcile",
        "catalog_sha256": digest,
        "publishers_added": 0,
        "scopes_added": 0,
        "scopes_refreshed": 0,
        "conflicts": [],
    }
    with connection.transaction():
        for source in catalog["sources"]:
            _reconcile_publisher(connection, source, summary)
        # Admin owns the discovery settings (V3 R13); the worker records the catalog
        # digest through the owner routine.
        connection.execute("SELECT football.official_source_record_catalog(%s)", (digest,))
    return summary


def _reconcile_publisher(
    connection: Connection[Any], source: dict[str, Any], summary: dict[str, Any]
) -> None:
    code, domain = source["publisher_code"], canonical_domain(source["website"])
    holder = connection.execute(
        "SELECT publisher_code FROM football.official_source_publishers WHERE canonical_domain=%s",
        (domain,),
    ).fetchone()
    if holder is not None and holder[0] != code:
        summary["conflicts"].append(
            {"publisher_code": code, "reason": f"{domain} already belongs to {holder[0]}"}
        )
        return
    inserted = connection.execute(
        """INSERT INTO football.official_source_publishers
           (publisher_code, publisher_name, region, country_code, website, canonical_domain,
            ownership_evidence_urls, terms_url, terms_notes, origin)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'CATALOG')
           ON CONFLICT (publisher_code) DO UPDATE SET
             publisher_name=EXCLUDED.publisher_name, region=EXCLUDED.region,
             country_code=EXCLUDED.country_code, website=EXCLUDED.website,
             canonical_domain=EXCLUDED.canonical_domain,
             ownership_evidence_urls=EXCLUDED.ownership_evidence_urls,
             terms_url=EXCLUDED.terms_url, terms_notes=EXCLUDED.terms_notes,
             updated_at=statement_timestamp()
           WHERE official_source_publishers.origin='CATALOG'
             AND NOT EXISTS (SELECT 1 FROM football.official_source_events e
               WHERE e.publisher_code=official_source_publishers.publisher_code
                 AND e.scope_code IS NULL AND e.action='PUBLISHER_EDITED')
             AND (
             official_source_publishers.publisher_name, official_source_publishers.region,
             official_source_publishers.country_code, official_source_publishers.website,
             official_source_publishers.ownership_evidence_urls,
             official_source_publishers.terms_url, official_source_publishers.terms_notes)
             IS DISTINCT FROM (EXCLUDED.publisher_name, EXCLUDED.region, EXCLUDED.country_code,
             EXCLUDED.website, EXCLUDED.ownership_evidence_urls, EXCLUDED.terms_url,
             EXCLUDED.terms_notes)
           RETURNING (xmax = 0)""",
        (
            code,
            source["publisher_name"],
            source["region"],
            source.get("country_code"),
            source["website"],
            domain,
            source.get("ownership_evidence_urls", []),
            source.get("terms_url"),
            source.get("terms_notes"),
        ),
    ).fetchone()
    if inserted is not None and inserted[0]:
        summary["publishers_added"] += 1
        _event(connection, code, None, "CATALOG_SEEDED", "Added from the seed catalog")
    for scope in source["scopes"]:
        _reconcile_scope(connection, code, scope, summary)


def _reconcile_scope(
    connection: Connection[Any], publisher: str, scope: dict[str, Any], summary: dict[str, Any]
) -> None:
    row = connection.execute(
        """INSERT INTO football.official_source_scopes
           (publisher_code, scope_code, name, url, status, reason_code, reason, evidence_urls,
            competition_type, gender, age_category, acquisition_method, resources, origin)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'CATALOG')
           ON CONFLICT (publisher_code, scope_code) DO UPDATE SET
             name=EXCLUDED.name, url=EXCLUDED.url, status=EXCLUDED.status,
             reason_code=EXCLUDED.reason_code, reason=EXCLUDED.reason,
             evidence_urls=EXCLUDED.evidence_urls, competition_type=EXCLUDED.competition_type,
             gender=EXCLUDED.gender, age_category=EXCLUDED.age_category,
             acquisition_method=EXCLUDED.acquisition_method, resources=EXCLUDED.resources,
             updated_at=statement_timestamp()
           WHERE official_source_scopes.origin='CATALOG' AND official_source_scopes.revision=1
             AND (official_source_scopes.name, official_source_scopes.url,
                  official_source_scopes.status, official_source_scopes.reason_code,
                  official_source_scopes.reason, official_source_scopes.evidence_urls,
                  official_source_scopes.competition_type, official_source_scopes.gender,
                  official_source_scopes.age_category, official_source_scopes.acquisition_method,
                  official_source_scopes.resources)
             IS DISTINCT FROM (EXCLUDED.name, EXCLUDED.url, EXCLUDED.status,
                  EXCLUDED.reason_code, EXCLUDED.reason, EXCLUDED.evidence_urls,
                  EXCLUDED.competition_type, EXCLUDED.gender, EXCLUDED.age_category,
                  EXCLUDED.acquisition_method, EXCLUDED.resources)
           RETURNING (xmax = 0), status""",
        (
            publisher,
            scope["scope_code"],
            scope["name"],
            scope["url"],
            scope["status"],
            scope["reason_code"],
            scope["reason"],
            scope["evidence_urls"],
            scope.get("competition_type"),
            scope.get("gender"),
            scope.get("age_category"),
            scope.get("acquisition_method"),
            scope.get("resources"),
        ),
    ).fetchone()
    if row is None:
        return
    if row[0]:
        summary["scopes_added"] += 1
        _event(
            connection,
            publisher,
            scope["scope_code"],
            "CATALOG_SEEDED",
            "Added from the seed catalog",
            after=row[1],
        )
    else:
        summary["scopes_refreshed"] += 1
        _event(
            connection,
            publisher,
            scope["scope_code"],
            "CATALOG_REFRESHED",
            "Seed catalog research changed",
            after=row[1],
        )


# --- Inspection and acquisition --------------------------------------------


def _scope(connection: Connection[Any], publisher: str, scope: str) -> dict[str, Any]:
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """SELECT s.*, c.name AS competition_name, p.publisher_name,
                      p.canonical_domain AS publisher_domain, p.website AS publisher_website
               FROM football.official_source_scopes s
               JOIN football.official_source_publishers p USING (publisher_code)
               LEFT JOIN football.product_competitions c USING (competition_id)
               WHERE s.publisher_code=%s AND s.scope_code=%s FOR UPDATE OF s""",
            (publisher, scope),
        ).fetchone()
    if row is None:
        raise ValueError(f"Unknown official source scope {publisher}/{scope}")
    links = connection.execute(
        """SELECT details->'after'->'resources' FROM football.official_source_events
           WHERE publisher_code=%s AND scope_code=%s AND action='SOURCE_REVISED'
           ORDER BY event_id DESC LIMIT 1""",
        (publisher, scope),
    ).fetchone()
    row["resource_links"] = links[0] if links and isinstance(links[0], list) else []
    return row


def _with_siblings(connection: Connection[Any], scope: dict[str, Any]) -> None:
    """The publisher's other scopes and the clubs their recorded results name.

    A survey must not take a sibling competition's resource for this scope.
    """
    rows = connection.execute(
        """SELECT scope_code, name FROM football.official_source_scopes
           WHERE publisher_code=%s AND scope_code<>%s""",
        (scope["publisher_code"], scope["scope_code"]),
    ).fetchall()
    scope["siblings"] = [(code, name) for code, name in rows]
    teams: dict[str, set[str]] = {}
    for code, team in connection.execute(
        """SELECT DISTINCT scope_code, lower(side) FROM football.official_result_decisions d,
                  LATERAL (VALUES (d.evidence->>'home'), (d.evidence->>'away')) AS v(side)
           WHERE publisher_code=%s AND scope_code<>%s AND side IS NOT NULL
             AND decided_at > statement_timestamp() - interval '400 days'""",
        (scope["publisher_code"], scope["scope_code"]),
    ).fetchall():
        teams.setdefault(code, set()).add(team)
    scope["sibling_teams"] = teams


def _role(scope: Mapping[str, Any], url: str) -> str | None:
    for link in scope.get("resource_links") or []:
        if link.get("url") == url:
            return cast(str | None, link.get("role"))
    return None


def _source_competition(scope: dict[str, Any]) -> str:
    """The competition code inside the resource (a CSV Div or a football.json code)."""
    return str(scope["source_competition_code"] or scope["scope_code"])


def _parsed_counts(
    result: NormalizationResult, from_date: date | None, to_date: date | None
) -> dict[str, Any]:
    def in_range(moment: datetime | None) -> bool:
        if moment is None:
            return from_date is None and to_date is None
        day = moment.date()
        return (from_date is None or day >= from_date) and (to_date is None or day <= to_date)

    fixtures = [
        item
        for item in result.observations
        if isinstance(item, FixtureObservationV2) and in_range(item.kickoff_at)
    ]
    keys = {item.fixture.source_record_key for item in fixtures}
    results = [
        item
        for item in result.observations
        if isinstance(item, ResultObservationV2) and item.fixture.source_record_key in keys
    ]
    return {
        "records_seen": result.records_seen,
        "fixtures": len(fixtures),
        "results": len(results),
        "findings": [
            {"rule": finding.rule_code, "message": finding.message}
            for finding in result.findings[:_FINDING_SAMPLE]
        ],
        "finding_count": len(result.findings),
    }


def _extraction_counts(result: NormalizationResult) -> dict[str, Any]:
    counts = _parsed_counts(result, None, None)
    fixtures = [item for item in result.observations if isinstance(item, FixtureObservationV2)]
    rules: dict[str, int] = {}
    for finding in result.findings:
        rules[finding.rule_code] = rules.get(finding.rule_code, 0) + 1
    exact = sum(1 for item in fixtures if item.kickoff_precision == "EXACT")
    return counts | {
        "exact_kickoffs": exact,
        "date_only_kickoffs": len(fixtures) - exact,
        "finding_counts": rules,
    }


def _record_extraction(
    connection: Connection[Any],
    snapshot_id: str,
    adapter: Adapter,
    timezone: str | None,
    result: NormalizationResult,
    run_id: str | None,
    settings: str = "",
) -> tuple[str, bool]:
    """Record one parse of a snapshot.

    One row per adapter version, timezone and declarative mapping (by digest).
    """
    counts = _extraction_counts(result)
    row = connection.execute(
        """INSERT INTO football.official_source_extractions
           (snapshot_id, adapter, extraction_version, kickoff_timezone, settings_sha256, run_id,
            records_seen,
            fixtures, results, exact_kickoffs, date_only_kickoffs, finding_counts, findings)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT DO NOTHING RETURNING extraction_id""",
        (
            snapshot_id,
            adapter.code,
            adapter.version,
            timezone,
            settings,
            run_id,
            counts["records_seen"],
            counts["fixtures"],
            counts["results"],
            counts["exact_kickoffs"],
            counts["date_only_kickoffs"],
            Jsonb(counts["finding_counts"]),
            Jsonb(counts["findings"]),
        ),
    ).fetchone()
    if row is not None:
        return str(row[0]), True
    existing = connection.execute(
        """SELECT extraction_id FROM football.official_source_extractions
           WHERE snapshot_id=%s AND adapter=%s AND extraction_version=%s
             AND coalesce(kickoff_timezone,'')=coalesce(%s,'')
             AND coalesce(settings_sha256,'')=%s""",
        (snapshot_id, adapter.code, adapter.version, timezone, settings),
    ).fetchone()
    assert existing is not None
    return str(existing[0]), False


def _detect(
    page: Page, scope: dict[str, Any], directory: Mapping[str, str] | None = None
) -> tuple[Adapter | None, Mapping[str, Any] | None, dict[str, Any], NormalizationResult | None]:
    """The adapter (and mapping) that reads the most fixtures and results from a resource.

    A declarative table adapter uses the scope's mapping, or, when none is
    declared, mappings inferred from the resource's own headers. An inferred
    mapping counts only if the adapter then parses fixtures with it.
    """
    tried: dict[str, Any] = {}
    best: tuple[tuple[int, int], Adapter, Mapping[str, Any] | None, NormalizationResult] | None
    best = None
    for adapter in ADAPTERS.values():
        if page.content_type not in adapter.content_types:
            continue
        options = _settings_options(adapter, page, scope, directory)
        if not options:
            tried[adapter.code] = {"skipped": "No results table with recognisable headers"}
            continue
        for settings in options:
            result = adapter.parse(
                page.raw,
                publisher=scope["publisher_code"],
                competition=_source_competition(scope),
                season=scope.get("season_label"),
                kickoff_timezone=scope.get("kickoff_timezone"),
                options=ParseOptions(
                    settings if settings is not None else scope.get("extraction"),
                    page.url,
                    scope.get("score_basis"),
                ),
            )
            counts = _parsed_counts(result, None, None)
            if settings is not None and not scope.get("extraction"):
                counts["inferred_mapping"] = settings
            if adapter.code not in tried or counts["fixtures"] > tried[adapter.code]["fixtures"]:
                tried[adapter.code] = counts
            rank = (counts["results"], counts["fixtures"])
            if counts["fixtures"] > 0 and (best is None or rank > best[0]):
                inferred = (
                    settings if settings is not None and not scope.get("extraction") else None
                )
                best = (rank, adapter, inferred, result)
    if best is None:
        return None, None, tried, None
    return best[1], best[2], tried, best[3]


def _settings_options(
    adapter: Adapter, page: Page, scope: dict[str, Any], directory: Mapping[str, str] | None
) -> list[Mapping[str, Any] | None]:
    """The settings to try an adapter with; empty when a table adapter has none."""
    declared = scope.get("extraction")
    if adapter.needs_settings:
        if declared:
            return [declared]
        return list(repair.infer_table_settings(page.raw, pdf=adapter.extension == "pdf")[:3])
    if adapter.code == "STRUCTURED_MATCH_DATA" and directory and not declared:
        # Records that name teams only by id are read with the publisher's directory.
        used = {key: name for key, name in directory.items() if f'"{key}"'.encode() in page.raw}
        if used:
            return [None, {"version": 1, "team_names": used}]
    return [None]


def _tried_note(counts: Mapping[str, Any]) -> str:
    if "skipped" in counts:
        return str(counts["skipped"])
    findings = counts.get("findings") or []
    return "parsed no fixtures" + (f" ({findings[0]['message']})" if findings else "")


def _publish_raw(data_root: Path, scope: dict[str, Any], page: Page, extension: str) -> str:
    digest = hashlib.sha256(page.raw).hexdigest()
    relative = (
        f"raw/official-sources/{scope['publisher_code']}/{scope['scope_code']}/{digest}.{extension}"
    )
    ImmutableFileStore(data_root).publish(relative, page.raw)
    return relative


def inspect_scope(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    reader: Callable[[str], Callable[[str], Page]] = official_reader,
    browser: Browser | None = None,
) -> dict[str, Any]:
    """Find a working resource for the scope, map it and admit it when its evidence is complete.

    Every plausible resource is read within a fixed budget: the listed URL,
    same-publisher evidence pages, the publisher's site and the fixture or
    result links they contain. The resource that parses the most results and
    fixtures without naming another gender or age group is kept, together with
    a mapping inferred from its headers when the scope has none. Each attempt
    is recorded. Under the owner's data-acquisition policy no per-source
    approval is needed: a scope whose resource parses fixtures, whose
    competition is mapped (by an Admin, by discovery or by fixture identity),
    and which has a score basis and official evidence is admitted and
    scheduled automatically. Canonical writes stay behind the G2 checks.
    """
    summary: dict[str, Any] = {"operation": "inspect", "publisher": publisher, "scope": scope_code}
    # Read scope metadata in a short read transaction so HTTP crawling and headless
    # browser rendering in _survey() never hold an open PostgreSQL transaction.
    with connection.transaction():
        scope = _scope(connection, publisher, scope_code)
        if scope["status"] in {"RETIRED", "REJECTED"}:
            raise ValueError(f"{publisher}/{scope_code} is {scope['status']}; reopen it first")
        _with_siblings(connection, scope)
    now = datetime.now(UTC)
    inspection: dict[str, Any] = {"checked_at": now.isoformat(), "url": scope["url"]}
    survey = _survey(scope, reader, inspection, browser)
    with connection.transaction():
        scope = _scope(connection, publisher, scope_code)
        if scope["status"] in {"RETIRED", "REJECTED"}:
            raise ValueError(f"{publisher}/{scope_code} is {scope['status']}; reopen it first")
        _with_siblings(connection, scope)
        previous = scope.get("inspection") or {}
        if survey.best is not None:
            best = _choose(connection, scope, survey, inspection)
            status, reason_code, reason = _page_outcome(
                connection, scope, best, data_root, inspection
            )
        elif survey.readable is not None:
            status, reason_code, reason = _unparsed_outcome(scope, survey, data_root, inspection)
        else:
            assert survey.error is not None
            error = survey.error
            inspection |= {"access": error.code, "message": str(error)}
            status, reason_code, reason = _access_outcome(error)
        before = scope["status"]
        # Admitted scopes keep their runtime state; inspection only records evidence.
        if before in _RUNNABLE:
            status, reason_code, reason = before, scope["reason_code"], scope["reason"]
        _schedule_retry(inspection, previous, status, reason_code, now)
        adapter_code = inspection.get("adapter", scope["adapter"])
        connection.execute(
            """UPDATE football.official_source_scopes
               SET status=%s, reason_code=%s, reason=%s, inspection=%s, adapter=%s,
                   inspected_at=statement_timestamp(), updated_at=statement_timestamp()
               WHERE publisher_code=%s AND scope_code=%s""",
            (
                status,
                reason_code,
                reason,
                Jsonb(inspection),
                adapter_code,
                publisher,
                scope_code,
            ),
        )
        _event(
            connection,
            publisher,
            scope_code,
            "INSPECTED",
            reason,
            before=before,
            after=status,
            details={
                key: inspection[key]
                for key in ("access", "content_type", "sha256", "adapter", "attempts", "diagnosis")
                if key in inspection
            },
        )
        if status == "EXTRACTABLE":
            scope["adapter"] = adapter_code
            status, reason_code, reason = _auto_admit(
                connection, scope, status, reason_code, reason
            )
            if status == "ENABLED":
                inspection["diagnosis"] = {"code": "ACTIVATED", "detail": reason}
                connection.execute(
                    """UPDATE football.official_source_scopes SET inspection=%s
                       WHERE publisher_code=%s AND scope_code=%s""",
                    (Jsonb(inspection), publisher, scope_code),
                )
    return summary | {
        "status_after": status,
        "reason_code": reason_code,
        "reason": reason,
        "resource": scope["url"],
    }


def _schedule_retry(
    inspection: dict[str, Any],
    previous: Mapping[str, Any],
    status: str,
    reason_code: str,
    now: datetime,
) -> None:
    """Back off a scope whose engine, resource and outcome did not change.

    A newer engine (a new adapter, mapping rule or route word) resets the
    count, and the scheduler re-inspects every unresolved scope once.
    """
    engine = repair.engine_digest()
    unchanged = (
        previous.get("engine") == engine
        and previous.get("outcome") == [status, reason_code]
        and previous.get("url") == inspection["url"]
    )
    failures = int(previous.get("failures", 0)) + 1 if unchanged else 1
    inspection |= {
        "engine": engine,
        "outcome": [status, reason_code],
        "failures": failures,
        "next_attempt_at": repair.next_attempt(failures, now).isoformat(),
    }


def _access_outcome(error: SourceAccessError) -> tuple[str, str, str]:
    if error.code in _RESTRICTED:
        return "ACCESS_RESTRICTED", error.code, str(error)
    if error.code in _FORMAT_ERRORS:
        return "ADAPTER_REQUIRED", error.code, str(error)
    return "INSPECTION_REQUIRED", error.code, str(error)


def _unparsed_outcome(
    scope: dict[str, Any], survey: _Survey, data_root: Path, inspection: dict[str, Any]
) -> tuple[str, str, str]:
    """Resources were readable but none parsed: a specific adapter task, not a retry loop."""
    page, tried = survey.readable, survey.readable_tried
    assert page is not None
    publisher, scope_code = scope["publisher_code"], scope["scope_code"]
    inspection |= {
        "access": "OK",
        "final_url": page.url,
        "content_type": page.content_type,
        "size_bytes": page.size,
        "sha256": hashlib.sha256(page.raw).hexdigest(),
        "requests": page.requests,
        "adapters_tried": tried,
        "resource_role": _role(scope, page.url),
    }
    tables = repair.tables_summary(page)
    if tables:
        inspection["tables"] = tables
    exclude = [scope["url"], *(link.get("url", "") for link in scope.get("resource_links") or [])]
    candidates = repair.link_candidates(page, scope, exclude)
    if candidates:
        inspection["link_candidates"] = candidates
    unreadable = any(
        finding.get("rule") == "MF_NORM_EXTRACTION_UNAVAILABLE"
        for counts in tried.values()
        for finding in counts.get("findings", [])
    )
    reason_code = "EXTRACTION_UNAVAILABLE" if unreadable else "NO_SUPPORTED_ADAPTER"
    read = sum(1 for item in inspection["attempts"] if item["access"] == "OK")
    reason = (
        f"Read {read} publisher resource(s); none matches a supported adapter "
        f"({', '.join(ADAPTERS)}). Parsing it needs a new adapter in "
        "football.product.official_sources.ADAPTERS."
    )
    if tried:
        reason += " Closest: " + "; ".join(
            f"{code}: {_tried_note(counts)}" for code, counts in tried.items()
        )
    routes = [
        item["url"]
        for item in inspection["attempts"]
        if item["access"] == "OK" and repair.link_score(scope, item["url"]) > 0
    ]
    inspection["diagnosis"] = {
        # A fixture route that parses nothing is filled in by the browser from an
        # API the page calls; it needs that API's adapter, not another retry.
        "code": "FIXTURE_ROUTE_CLIENT_RENDERED" if routes else "NO_FIXTURE_ROUTE_FOUND",
        "detail": f"{read} readable resource(s), {survey.links} link(s) followed, none parsed",
        "family": page.content_type,
        "routes": routes[:5],
    }
    task = repair.development_task(
        page, tables, candidates, inspection["sha256"], bool(scope.get("extraction"))
    )
    inspection["development_task"] = {
        "title": f"{task['title']} for {publisher}/{scope_code}",
        "body": task["body"],
    }
    reason += " Next: " + task["title"].lower() + "."
    inspection["raw_path"] = _publish_raw(data_root, scope, page, "bin")
    return "ADAPTER_REQUIRED", reason_code, reason


def _page_outcome(
    connection: Connection[Any],
    scope: dict[str, Any],
    best: _Candidate,
    data_root: Path,
    inspection: dict[str, Any],
) -> tuple[str, str, str]:
    """Map the best resource, then keep it (and its inferred mapping) for the scope.

    The scope's URL and mapping change only once the competition is known and
    the resource's fixtures are that competition's, so a page about another
    division or competition never replaces the listed resource.
    """
    page, adapter, tried = best.page, best.adapter, best.tried
    inspection |= {
        "access": "OK",
        "final_url": page.url,
        "content_type": page.content_type,
        "size_bytes": page.size,
        "sha256": hashlib.sha256(page.raw).hexdigest(),
        "requests": page.requests,
        "adapters_tried": tried,
        "adapter": adapter.code,
        "resource_role": _role(scope, page.url),
        "raw_path": _publish_raw(data_root, scope, page, adapter.extension),
    }
    counts = tried[adapter.code]
    parsed = f"{adapter.code} parses {counts['fixtures']} fixtures and {counts['results']} results"
    if scope["competition_id"] is None:
        _auto_map(connection, scope, best.result, inspection)
    else:
        conflict = _other_competition(connection, scope, best.result, inspection)
        conflict = conflict or _mapped_team_mismatch(connection, scope, best.result, inspection)
        if conflict is not None:
            inspection["diagnosis"] = {"code": "COMPETITION_MISMATCH", "detail": conflict}
            inspection["candidate_resource"] = page.url
            return "MAPPING_REQUIRED", "COMPETITION_MISMATCH", conflict
    if scope["competition_id"] is None:
        match = inspection.get("competition_match") or {}
        inspection["diagnosis"] = {
            "code": "COMPETITION_" + str(match.get("outcome", "NOT_MAPPED")),
            "detail": _mapping_note(match),
        }
        inspection["candidate_resource"] = page.url
        return (
            "MAPPING_REQUIRED",
            "COMPETITION_NOT_MAPPED",
            f"{parsed} at {page.url}. {_mapping_note(match)} Map the scope to a MatchForge "
            "competition before admission.",
        )
    if page.url.split("?")[0] != scope["url"].split("?")[0] or best.referrer:
        _use_resource(connection, scope, page.url, best.depth)
    _use_method(connection, scope, best, inspection)
    stated = repair.family_basis(page.url)
    if scope["score_basis"] is None and stated is not None:
        _use_basis(connection, scope, *stated)
    if best.settings is not None:
        _use_extraction(connection, scope, adapter, best.settings, counts)
    inspection["diagnosis"] = {"code": "EXTRACTABLE", "detail": parsed}
    return "EXTRACTABLE", "ADAPTER_VERIFIED", f"{parsed} for {scope['competition_name']}."


MAX_MAPPING_CANDIDATES = 4


def _choose(
    connection: Connection[Any], scope: dict[str, Any], survey: _Survey, inspection: dict[str, Any]
) -> _Candidate:
    """The best-ranked candidate whose fixtures identify the scope's competition.

    A publisher's pages often reach several competitions' feeds (the men's
    competition from a women's page). The candidate that parses most is used
    unless a lower-ranked one is the right competition.
    """
    assert survey.best is not None
    ordered = [
        item for _rank, item in sorted(survey.ranked, key=lambda pair: pair[0], reverse=True)
    ]
    for candidate in ordered[:MAX_MAPPING_CANDIDATES]:
        found, _evidence = repair.match_competition(
            connection, scope, candidate.result.observations
        )
        wanted = scope["competition_id"]
        if found is not None and (wanted is None or found["competition_id"] == str(wanted)):
            if candidate is not survey.best:
                inspection["chosen_over"] = survey.best.page.url
            return candidate
    return survey.best


def _other_competition(
    connection: Connection[Any],
    scope: dict[str, Any],
    result: NormalizationResult,
    inspection: dict[str, Any],
) -> str | None:
    """Why the resource belongs to another competition than the mapped one, if it does."""
    found, evidence = repair.match_competition(
        connection,
        {**scope, "name": scope.get("competition_name") or scope["name"]},
        result.observations,
    )
    inspection["competition_match"] = evidence
    if found is None or found["competition_id"] == str(scope["competition_id"]):
        return None
    return (
        f"Its fixtures are {found['name']} fixtures in MatchForge, not "
        f"{scope['competition_name']}; the resource was not used."
    )


def _mapped_team_mismatch(
    connection: Connection[Any],
    scope: dict[str, Any],
    result: NormalizationResult,
    inspection: dict[str, Any],
) -> str | None:
    """Explain why the parsed teams are not the mapped competition's teams.

    A resource that parses is not automatically the right one: after a resource
    change the same adapter could read another competition (a men's feed for a
    women's scope). When MatchForge knows enough of the competition's teams, the
    parsed teams must agree with them before the scope can be admitted.
    """
    known = {
        _team_key(row[0])
        for row in connection.execute(
            """SELECT DISTINCT t.name FROM football.product_fixtures f
               JOIN football.product_teams t ON t.team_id IN (f.home_team_id, f.away_team_id)
               WHERE f.competition_id=%s""",
            (scope["competition_id"],),
        )
    }
    if len(known) < MIN_MATCHED_TEAMS:
        return None
    parsed = {
        _team_key(item.name) for item in result.observations if isinstance(item, TeamObservationV2)
    }
    matched = parsed & known
    share = len(matched) / len(parsed) if parsed else 0.0
    inspection["mapped_team_match"] = {
        "parsed": len(parsed),
        "matched": len(matched),
        "share": share,
    }
    if share >= MIN_MATCHED_SHARE:
        return None
    return (
        f"Only {len(matched)} of {len(parsed)} parsed teams are {scope['competition_name']} "
        "teams in MatchForge. Check that the resource covers this competition, or map "
        "the scope to the competition it does cover."
    )


def _mapping_note(match: Mapping[str, Any]) -> str:
    outcome = match.get("outcome")
    notes = {
        "TOO_FEW_FIXTURES": "Too few parsed fixtures to identify the competition.",
        "NO_MATCHING_COMPETITION": "No MatchForge competition of the same gender and age "
        "has these fixtures.",
        "WEAK_MATCH": f"Only {match.get('matched')} parsed fixtures match the closest competition.",
        "AMBIGUOUS": "Two MatchForge competitions match these fixtures equally well.",
    }
    return notes.get(str(outcome), "The competition is not identified yet.")


MAX_ALTERNATES = 3
MAX_SURVEY_PAGES = 8
# Rendering is the fallback for fixture pages that load matches in the browser.
MAX_RENDERS = 2
MAX_REPLAYS = 12
MAX_SURVEY_DEPTH = 2
LINKS_PER_PAGE = 6
AUTO_SCHEDULE_HOURS = 24
# Team-name agreement needed to map a discovered scope to its competition.
MIN_MATCHED_TEAMS = 4
MIN_MATCHED_SHARE = 0.5


@dataclass(frozen=True)
class _Candidate:
    page: Page
    adapter: Adapter
    settings: Mapping[str, Any] | None
    tried: dict[str, Any]
    result: NormalizationResult
    depth: int
    # The publisher page whose script called this resource (an API on another host).
    referrer: str | None = None
    # Set when the resource can only be read by rendering this page.
    browser_page: str | None = None


@dataclass
class _Survey:
    best: _Candidate | None = None
    # Every parsing candidate with its rank; the best one that maps is used.
    ranked: list[tuple[tuple[int, int, int], _Candidate]] = field(default_factory=list)
    readable: Page | None = None
    readable_tried: dict[str, Any] = field(default_factory=dict)
    error: SourceAccessError | None = None
    links: int = 0


def _title(page: Page) -> str:
    if "html" not in page.content_type:
        return ""
    found = re.search(rb"<title[^>]*>(.{0,300}?)</title>", page.raw, re.S | re.I)
    return found[1].decode("utf-8", "replace") if found else ""


def _survey(
    scope: Mapping[str, Any],
    reader: Callable[[str], Callable[[str], Page]],
    inspection: dict[str, Any],
    browser: Browser | None = None,
) -> _Survey:
    """Read the scope's candidate resources best first and keep the one that parses best.

    Only the publisher's own hosts are read. A refusal (robots, login, HTTP
    denial) is recorded for that URL and never retried around; other public
    routes of the same publisher are still tried.
    """
    walk = _Walk(scope, reader)
    inspection["attempts"] = walk.attempts
    while walk.queue and len(walk.attempts) < MAX_SURVEY_PAGES:
        _priority, _order, url, depth = heapq.heappop(walk.queue)
        if url not in walk.seen:
            walk.visit(url, depth)
    if walk.survey.best is None and browser is not None:
        walk.browse(browser)
    survey = walk.survey
    if survey.best is None and survey.readable is None and survey.error is None:
        survey.error = SourceAccessError(
            "NO_RELEVANT_RESOURCE", "Every readable resource belongs to another competition"
        )
    return survey


class _Walk:
    """Bounded best-first reading of one publisher's candidate resources."""

    def __init__(
        self, scope: Mapping[str, Any], reader: Callable[[str], Callable[[str], Page]]
    ) -> None:
        self.scope, self.reader = scope, reader
        self.domain = scope.get("publisher_domain") or canonical_domain(scope["url"])
        self.hosts = {self.domain, canonical_domain(scope["url"])}
        # Secondary resources an Admin marked as fixtures, results or archive come
        # before plain evidence pages; announcement pages are never tried as feeds.
        roles = {link["url"]: link.get("role") for link in scope.get("resource_links") or []}
        alternates = [
            url
            for url in dict.fromkeys(scope.get("evidence_urls") or [])
            if url != scope["url"] and self.own(url) and roles.get(url) not in _NOT_FEEDS
        ]
        alternates.sort(key=lambda url: 0 if roles.get(url) in _FEED_ROLES else 1)
        route = repair.season_route(
            scope.get("publisher_code", ""), scope.get("scope_code", ""), datetime.now(UTC).date()
        )
        seeds = [*([route] if route else []), scope["url"], *alternates[:MAX_ALTERNATES]]
        if scope.get("publisher_website") and self.own(scope["publisher_website"]):
            seeds.append(scope["publisher_website"])
        self.queue: list[tuple[int, int, str, int]] = []
        for order, url in enumerate(dict.fromkeys(seeds)):
            heapq.heappush(self.queue, (-1000 + order, order, url, 0))
        self.sequence = len(seeds)
        self.seen: set[str] = set()
        self.readers: dict[str, Callable[[str], Page]] = {}
        self.attempts: list[dict[str, Any]] = []
        # Endpoints built from a publisher page: the page is their provenance.
        self.referrers: dict[str, str] = {}
        # Team id -> name pairs the publisher's pages and scripts carry.
        self.directory: dict[str, str] = {}
        self.survey = _Survey()
        self.ranked: tuple[int, int, int] | None = None

    def own(self, url: str) -> bool:
        if not url.startswith("https://"):
            return False
        host = canonical_domain(url)
        return any(host == item or host.endswith("." + item) for item in self.hosts)

    def visit(self, url: str, depth: int) -> None:
        self.seen.add(url)
        try:
            host = urlsplit(url).hostname or ""
            if host not in self.readers:
                self.readers[host] = self.reader(url)
            page = self.readers[host](url)
        except SourceAccessError as failure:
            self.attempts.append({"url": url, "access": failure.code, "message": str(failure)})
            self.survey.error = self.survey.error or failure
            return
        except ValueError as failure:
            self.attempts.append({"url": url, "access": "INVALID_URL", "message": str(failure)})
            return
        attempt: dict[str, Any] = {"url": url, "access": "OK", "depth": depth}
        if page.url != url:
            attempt["final_url"] = page.url
        self.consider(page, depth, attempt, referrer=self.referrers.get(url))
        self.attempts.append(attempt)
        if "html" in page.content_type:
            self.expand(page, depth)

    def push(self, url: str, score: int, depth: int) -> None:
        self.sequence += 1
        heapq.heappush(self.queue, (-score, self.sequence, url, depth))

    def expand(self, page: Page, depth: int) -> None:
        """Queue the API endpoints a page names and, within the depth limit, its links."""
        for endpoint in repair.family_endpoints(page.raw, datetime.now(UTC).date()):
            if endpoint not in self.seen and endpoint not in self.referrers:
                self.referrers[endpoint] = page.url
                self.push(endpoint, 100, depth + 1)
        if depth >= MAX_SURVEY_DEPTH:
            return
        for link in repair.follow_links(
            self.scope, page.url, page.raw, self.domain, LINKS_PER_PAGE
        ):
            if link.url not in self.seen:
                self.survey.links += 1
                self.push(link.url, link.score, depth + 1)

    def browse(self, browser: Browser) -> None:
        """Render the best fixture routes; prefer replaying their APIs over the browser.

        Each JSON response a page receives is replayed directly, first over a
        season-long window, then as captured. Only when no replay parses does
        the browser itself become the acquisition route.
        """
        routes = sorted(
            (
                item["url"]
                for item in self.attempts
                if item["access"] == "OK" and repair.link_score(self.scope, item["url"]) > 0
            ),
            key=lambda url: -repair.link_score(self.scope, url),
        )
        today = datetime.now(UTC).date()
        for route in list(dict.fromkeys([*routes, self.scope["url"]]))[:MAX_RENDERS]:
            try:
                documents = browser(route)
            except SourceAccessError as failure:
                self.attempts.append(
                    {
                        "url": route,
                        "access": failure.code,
                        "message": str(failure),
                        "via": "BROWSER",
                    }
                )
                continue
            self.directory |= repair.team_directory_from(item.raw for item in documents)
            replays = 0
            for document in documents:
                if document.method == "SCRIPT":
                    continue
                page = Page(
                    document.url, document.content_type, "", len(document.raw), 1, document.raw
                )
                attempt: dict[str, Any] = {
                    "url": document.url,
                    "access": "OK",
                    "depth": 3,
                    "via": "BROWSER",
                    "method": document.method,
                    "page": route,
                }
                if document.method == "GET" and replays < MAX_REPLAYS and _match_like(document.raw):
                    replays += 1
                    if self.replay(document.url, route, today, attempt):
                        self.attempts.append(attempt)
                        continue
                self.consider(page, 3, attempt, referrer=route, browser_page=route)
                if "fixtures" in attempt or document.method == "RENDER":
                    self.attempts.append(attempt)

    def replay(self, url: str, route: str, today: date, attempt: dict[str, Any]) -> bool:
        """Read a captured API directly; True when a direct read parses fixtures."""
        for target in [item for item in (repair.widen(url, today), url) if item]:
            try:
                host = urlsplit(target).hostname or ""
                if host not in self.readers:
                    self.readers[host] = self.reader(target)
                page = self.readers[host](target)
            except (SourceAccessError, ValueError) as failure:
                attempt["replay"] = getattr(failure, "code", "INVALID_URL")
                continue
            direct: dict[str, Any] = {}
            self.consider(page, 2, direct, referrer=route)
            if "fixtures" in direct:
                attempt |= direct | {"replayed": target, "via": "API"}
                return True
        return False

    def consider(
        self,
        page: Page,
        depth: int,
        attempt: dict[str, Any],
        referrer: str | None = None,
        browser_page: str | None = None,
    ) -> None:
        scope = dict(self.scope)
        adapter, settings, tried, result = _detect(page, scope, self.directory)
        conflict = repair.conflicts(scope, f"{urlsplit(page.url).path} {_title(page)}")
        if self.survey.readable is None and not conflict:
            self.survey.readable, self.survey.readable_tried = page, tried
        if adapter is None or result is None:
            return
        counts = tried[adapter.code]
        attempt |= {
            "adapter": adapter.code,
            "fixtures": counts["fixtures"],
            "results": counts["results"],
        }
        if conflict:
            attempt["rejected"] = "The page names another gender or age group"
            return
        teams = {
            item.name.casefold()
            for item in result.observations
            if isinstance(item, TeamObservationV2)
        }
        sibling = repair.sibling_named(scope, page.url) or repair.sibling_teams(scope, teams)
        if sibling:
            attempt["rejected"] = f"The resource belongs to the publisher's {sibling} scope"
            return
        rank = (counts["results"], counts["fixtures"], -depth)
        candidate = _Candidate(
            page, adapter, settings, tried, result, depth, referrer, browser_page
        )
        self.survey.ranked.append((rank, candidate))
        if self.ranked is None or rank > self.ranked:
            self.ranked = rank
            self.survey.best = candidate


_MATCH_LIKE = re.compile(rb'"(?:home|away|visit)[A-Za-z_]*"\s*:', re.I)


def _match_like(raw: bytes) -> bool:
    """Whether a JSON body names home or away sides (worth replaying as a feed)."""
    return _MATCH_LIKE.search(raw[:MAX_MATCH_SCAN]) is not None


MAX_MATCH_SCAN = 500_000


def _use_resource(connection: Connection[Any], scope: dict[str, Any], url: str, depth: int) -> None:
    """Point the scope at the resource that parsed; the old URL stays in the event history."""
    connection.execute(
        """UPDATE football.official_source_scopes SET url=%s, revision=revision+1,
             updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (url, scope["publisher_code"], scope["scope_code"]),
    )
    how = "linked from the publisher's pages" if depth else "listed for the publisher"
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "RESOURCE_SWITCHED",
        f"{url} ({how}) parses fixtures; {scope['url']} did not parse as well",
        details={"from": scope["url"], "to": url, "depth": depth},
    )
    scope["url"] = url


def _use_method(
    connection: Connection[Any], scope: dict[str, Any], best: _Candidate, inspection: dict[str, Any]
) -> None:
    """Record how the resource is read: over plain HTTPS, or by rendering a publisher page."""
    if best.referrer:
        # The publisher's own page calls this resource: that page is its provenance.
        inspection["referrer"] = best.referrer
        scope["referrer"] = best.referrer
    method = "BROWSER" if best.browser_page else None
    if best.browser_page:
        inspection["browser_page"] = best.browser_page
    current = scope.get("acquisition_method")
    if method == current or (method is None and current != "BROWSER"):
        return
    connection.execute(
        """UPDATE football.official_source_scopes SET acquisition_method=%s,
             revision=revision+1, updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (method, scope["publisher_code"], scope["scope_code"]),
    )
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "ACQUISITION_METHOD_SET",
        f"Acquired by rendering {best.browser_page}: its API cannot be read directly"
        if method
        else "Acquired directly over HTTPS; rendering is no longer needed",
        details={"from": current, "to": method, "page": best.browser_page},
    )
    scope["acquisition_method"] = method


def _use_basis(connection: Connection[Any], scope: dict[str, Any], basis: str, why: str) -> None:
    """Record the score basis the resource itself states."""
    connection.execute(
        """UPDATE football.official_source_scopes SET score_basis=%s, revision=revision+1,
             updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (basis, scope["publisher_code"], scope["scope_code"]),
    )
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "SCORE_BASIS_SET",
        f"{basis}: {why}",
        details={"score_basis": basis, "resource": scope["url"]},
    )
    scope["score_basis"] = basis


def _use_extraction(
    connection: Connection[Any],
    scope: dict[str, Any],
    adapter: Adapter,
    settings: Mapping[str, Any],
    counts: Mapping[str, Any],
) -> None:
    connection.execute(
        """UPDATE football.official_source_scopes SET extraction=%s, revision=revision+1,
             updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (Jsonb(dict(settings)), scope["publisher_code"], scope["scope_code"]),
    )
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "EXTRACTION_INFERRED",
        f"{adapter.code} settings inferred from the resource and its publisher's pages parse "
        f"{counts['fixtures']} fixtures and {counts['results']} results",
        details={"adapter": adapter.code, "settings": dict(settings)},
    )
    scope["extraction"] = dict(settings)


def _team_key(name: str) -> str:
    from football.product.official_source_discovery import normalize

    return normalize(name)


def _auto_map(
    connection: Connection[Any],
    scope: dict[str, Any],
    result: NormalizationResult,
    inspection: dict[str, Any],
) -> None:
    """Map the scope from discovery's candidate (by teams) or by fixture identity."""
    candidate = (scope.get("discovery") or {}).get("competition_id")
    if candidate is not None:
        _map_discovered(connection, scope, result, inspection, candidate)
        return
    found, evidence = repair.match_competition(connection, scope, result.observations)
    inspection["competition_match"] = evidence
    if found is None:
        return
    _set_competition(
        connection,
        scope,
        found["competition_id"],
        found["name"],
        found["competition_type"],
        f"{evidence['matched']} of {evidence['parsed_fixtures']} parsed fixtures are "
        f"{found['name']} fixtures in MatchForge (same teams, same date)",
        evidence,
    )


def _map_discovered(
    connection: Connection[Any],
    scope: dict[str, Any],
    result: NormalizationResult,
    inspection: dict[str, Any],
    candidate: str,
) -> None:
    parsed = {
        _team_key(item.name) for item in result.observations if isinstance(item, TeamObservationV2)
    }
    known = {
        _team_key(row[0])
        for row in connection.execute(
            """SELECT DISTINCT t.name FROM football.product_fixtures f
               JOIN football.product_teams t ON t.team_id IN (f.home_team_id, f.away_team_id)
               WHERE f.competition_id=%s""",
            (candidate,),
        )
    }
    matched = parsed & known
    share = len(matched) / len(parsed) if parsed else 0.0
    inspection["team_match"] = {"parsed": len(parsed), "matched": len(matched), "share": share}
    if len(matched) < MIN_MATCHED_TEAMS or share < MIN_MATCHED_SHARE:
        return
    row = connection.execute(
        """SELECT name, competition_type FROM football.product_competitions
           WHERE competition_id=%s""",
        (candidate,),
    ).fetchone()
    if row is None:
        return
    _set_competition(
        connection,
        scope,
        candidate,
        row[0],
        row[1],
        f"{len(matched)} of {len(parsed)} parsed teams are {row[0]} teams in MatchForge",
        {"competition_id": str(candidate), "matched": sorted(matched)[:40]},
    )


def _set_competition(
    connection: Connection[Any],
    scope: dict[str, Any],
    competition: Any,
    name: str,
    kind: str,
    reason: str,
    details: dict[str, Any],
) -> None:
    # A league's table rows are 90-minute results; a cup's basis needs evidence.
    basis = scope["score_basis"] or ("REGULATION_90" if kind == "LEAGUE" else None)
    connection.execute(
        """UPDATE football.official_source_scopes SET competition_id=%s, score_basis=%s,
             revision=revision+1, updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (competition, basis, scope["publisher_code"], scope["scope_code"]),
    )
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "AUTO_MAPPED",
        reason,
        details=details,
    )
    scope["competition_id"], scope["competition_name"], scope["score_basis"] = (
        competition,
        name,
        basis,
    )


def _auto_admit(
    connection: Connection[Any],
    scope: dict[str, Any],
    status: str,
    reason_code: str,
    reason: str,
) -> tuple[str, str, str]:
    """Admit and schedule an EXTRACTABLE scope whose integrity evidence is complete.

    Missing integrity facts (score basis, official evidence) leave it EXTRACTABLE
    with the reason; there is no per-source approval.
    """
    evidence = list(scope.get("evidence_urls") or [])
    if not evidence:
        owner = connection.execute(
            """SELECT ownership_evidence_urls FROM football.official_source_publishers
               WHERE publisher_code=%s""",
            (scope["publisher_code"],),
        ).fetchone()
        evidence = list(owner[0]) if owner and owner[0] else []
    domain = scope.get("publisher_domain")
    host = canonical_domain(scope["url"])
    if not evidence and domain and (host == domain or host.endswith("." + domain)):
        # A resource served from the publisher's own domain is its own provenance.
        evidence = [scope["url"]]
    referrer = scope.get("referrer")
    if not evidence and domain and referrer and canonical_domain(referrer).endswith(domain):
        # An API on another host that the publisher's own page calls.
        evidence = [referrer, scope["url"]]
    if scope["score_basis"] is None:
        return status, "SCORE_BASIS_REQUIRED", reason + " Record the score basis it reports."
    holder = _feed_holder(connection, scope)
    if holder is not None:
        duplicate = (
            reason + f" {holder} already acquires this resource for the same competition; "
            "this scope needs a resource of its own."
        )
        connection.execute(
            """UPDATE football.official_source_scopes
               SET status='MAPPING_REQUIRED', reason_code='DUPLICATE_RESOURCE', reason=%s,
                   updated_at=statement_timestamp()
               WHERE publisher_code=%s AND scope_code=%s""",
            (duplicate, scope["publisher_code"], scope["scope_code"]),
        )
        _event(
            connection,
            scope["publisher_code"],
            scope["scope_code"],
            "DUPLICATE_RESOURCE",
            duplicate,
            before=status,
            after="MAPPING_REQUIRED",
            details={"holder": holder, "url": scope["url"]},
        )
        return "MAPPING_REQUIRED", "DUPLICATE_RESOURCE", duplicate
    if not evidence:
        return status, "EVIDENCE_REQUIRED", reason + " Add official ownership or resource evidence."
    interval = scope["schedule_interval_hours"] or AUTO_SCHEDULE_HOURS
    note = f"Admitted automatically and acquired every {interval} hours."
    connection.execute(
        """UPDATE football.official_source_scopes
           SET status='ENABLED', reason_code='AUTO_ADMITTED', reason=%s, evidence_urls=%s,
               schedule_interval_hours=%s, revision=revision+1, updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (reason + " " + note, evidence, interval, scope["publisher_code"], scope["scope_code"]),
    )
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "AUTO_ADMITTED",
        note,
        before=status,
        after="ENABLED",
        details={"adapter": scope.get("adapter"), "competition_id": str(scope["competition_id"])},
    )
    return "ENABLED", "AUTO_ADMITTED", reason + " " + note


def _feed_holder(
    connection: Connection[Any], scope: Mapping[str, Any], *, admitted_before: bool = False
) -> str | None:
    """Another runnable scope of the publisher that reads this resource for this competition.

    A page that links its sibling competition's feed can make a scope's fixtures
    identify that competition (the League Cup scope reading the Championship
    feed, #486); the second scope would only repeat the first one's evidence under
    another name. With ``admitted_before`` only a scope admitted earlier counts,
    so of two such scopes the first keeps the feed.
    """
    if scope.get("competition_id") is None:
        return None
    rows = connection.execute(
        """SELECT o.scope_code, o.url,
                  (SELECT min(e.recorded_at) FROM football.official_source_events e
                    WHERE (e.publisher_code, e.scope_code) = (o.publisher_code, o.scope_code)
                      AND e.to_status IN ('ADMITTED','ENABLED')) AS admitted_at,
                  (SELECT min(e.recorded_at) FROM football.official_source_events e
                    WHERE (e.publisher_code, e.scope_code) = (%(p)s, %(s)s)
                      AND e.to_status IN ('ADMITTED','ENABLED')) AS own_admitted_at
             FROM football.official_source_scopes o
            WHERE o.publisher_code=%(p)s AND o.scope_code<>%(s)s AND o.competition_id=%(c)s
              AND o.status IN ('ADMITTED','ENABLED','PAUSED')
            ORDER BY 3 NULLS LAST, 1""",
        {"p": scope["publisher_code"], "s": scope["scope_code"], "c": scope["competition_id"]},
    ).fetchall()
    own = repair.resource_identity(scope["url"])
    for code, url, admitted_at, own_admitted_at in rows:
        if repair.resource_identity(url) != own:
            continue
        if admitted_before and not (
            admitted_at is not None and (own_admitted_at is None or admitted_at < own_admitted_at)
        ):
            continue
        return f"{scope['publisher_code']}/{code}"
    return None


def _demote_duplicate(connection: Connection[Any], scope: Mapping[str, Any]) -> str | None:
    """Return an admitted scope that only repeats an earlier scope's feed to mapping."""
    holder = _feed_holder(connection, scope, admitted_before=True)
    if holder is None:
        return None
    reason = (
        f"{holder} already acquires this resource for the same competition; this scope "
        "needs a resource of its own."
    )
    connection.execute(
        """UPDATE football.official_source_scopes
           SET status='MAPPING_REQUIRED', reason_code='DUPLICATE_RESOURCE', reason=%s,
               revision=revision+1, updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (reason, scope["publisher_code"], scope["scope_code"]),
    )
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "DUPLICATE_RESOURCE",
        reason,
        before=scope["status"],
        after="MAPPING_REQUIRED",
        details={"holder": holder, "url": scope["url"]},
    )
    return holder


def _not_permitted(connection: Connection[Any], publisher: str) -> str | None:
    """The refusal reason when the publisher's provider may not fetch now, else None."""
    try:
        require_provider_permission(connection, f"official_{publisher}")
    except ProviderSuspendedError as refused:
        return f"PROVIDER_NOT_PERMITTED: {refused.reason}"
    return None


def sync_scope(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    *,
    run_id: str | None,
    scheduled: bool,
    from_date: date | None = None,
    to_date: date | None = None,
    reader: Callable[[str], Callable[[str], Page]] = official_feed_reader,
    browser: Browser | None = None,
) -> dict[str, Any]:
    """Acquire one admitted scope, then reconcile its official results.

    A date-windowed API is read in page-safe windows (see ``acquire_windows``),
    so a long season window is never cut to the API's first page.
    """
    with connection.transaction():
        scope = _scope(connection, publisher, scope_code)
        holder = _demote_duplicate(connection, scope) if scope["status"] in _RUNNABLE else None
    if holder is not None:
        return {
            "operation": "sync",
            "publisher": publisher,
            "scope": scope_code,
            "status": "FAILED",
            "issue": f"DUPLICATE_RESOURCE: {holder} already acquires this resource",
        }
    window = None
    if scope.get("acquisition_method") != "BROWSER":
        window = repair.date_window(repair.recenter(scope["url"], datetime.now(UTC).date()))
    if window is None:
        summary = _acquire_scope(
            connection,
            publisher,
            scope_code,
            data_root,
            run_id=run_id,
            scheduled=scheduled,
            from_date=from_date,
            to_date=to_date,
            reader=reader,
            browser=browser,
        )
        if summary.get("status") == "FAILED" or "snapshot" not in summary:
            return summary
        return _with_results(connection, summary, publisher, scope_code, data_root)
    return acquire_windows(
        connection,
        publisher,
        scope_code,
        data_root,
        begin=window[0],
        end=window[1],
        run_id=run_id,
        scheduled=scheduled,
        reader=reader,
    )


def acquire_season(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    url: str,
    *,
    reader: Callable[[str], Callable[[str], Page]] = official_feed_reader,
) -> dict[str, Any]:
    """Acquire an earlier season of a scope (its URL with the season stepped back).

    The season is its own snapshot and is reconciled like any acquisition; an
    unchanged season is recorded once.
    """
    summary = _acquire_scope(
        connection,
        publisher,
        scope_code,
        data_root,
        run_id=None,
        scheduled=False,
        reader=reader,
        url=url,
    )
    if summary.get("status") == "FAILED" or "snapshot" not in summary:
        return summary
    return _with_results(connection, summary, publisher, scope_code, data_root)


MAX_WINDOW_DAYS = 31
# Windows split while an answer fills the requested page; a day is the floor.
MAX_WINDOW_READS = 120


def acquire_windows(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    *,
    begin: date,
    end: date,
    run_id: str | None,
    scheduled: bool,
    reader: Callable[[str], Callable[[str], Page]] = official_feed_reader,
    history: bool = False,
) -> dict[str, Any]:
    """Acquire a date-windowed scope over [begin, end] and reconcile each window.

    The range is read in windows of at most ``MAX_WINDOW_DAYS``. An answer with
    as many records as the page size it was asked for may be cut short, so it
    is not stored; its window is halved and read again. Each stored window is a
    snapshot of its own and is reconciled on its own, because reconciliation of
    the latest snapshot alone would leave the other windows unread. ``history``
    marks a backfill read. A window without fixtures (an off-season) is skipped;
    only a range in which no window has fixtures is an acquisition failure, and a
    backfill range before a competition's first season is not even that.
    """
    with connection.transaction():
        scope = _scope(connection, publisher, scope_code)
    pending: list[tuple[date, date]] = []
    start = begin
    while start <= end:
        stop = min(end, start + timedelta(days=MAX_WINDOW_DAYS - 1))
        pending.append((start, stop))
        start = stop + timedelta(days=1)
    summary: dict[str, Any] = {
        "operation": "sync",
        "publisher": publisher,
        "scope": scope_code,
        "scheduled": scheduled,
        "from_date": begin.isoformat(),
        "date": end.isoformat(),
        "canonical_writes": canonical_writes(),
        "windows": [],
        "fixtures": 0,
        "results": 0,
    }
    reads = 0
    while pending and reads < MAX_WINDOW_READS:
        first, last = pending.pop(0)
        reads += 1
        url = repair.rewindow(scope["url"], first, last)
        window = _acquire_scope(
            connection,
            publisher,
            scope_code,
            data_root,
            run_id=run_id,
            scheduled=scheduled,
            reader=reader,
            url=url,
            empty_ok=True,
        )
        if window.get("status") == "TRUNCATED" and first < last:
            middle = first + (last - first) // 2
            pending[:0] = [(first, middle), (middle + timedelta(days=1), last)]
            continue
        entry = {
            "from": first.isoformat(),
            "to": last.isoformat(),
            **{
                key: window.get(key)
                for key in ("status", "issue", "snapshot", "snapshot_id", "fixtures", "results")
                if window.get(key) is not None
            },
        }
        if "snapshot_id" in window:
            summary["fixtures"] += int(window.get("fixtures") or 0)
            summary["results"] += int(window.get("results") or 0)
            reconciled = _with_results(
                connection,
                window,
                publisher,
                scope_code,
                data_root,
                snapshot_id=window["snapshot_id"],
            )
            entry["official_results"] = reconciled.get("official_results")
            if reconciled.get("status") == "COMPLETED_WITH_ERRORS":
                summary["status"] = "COMPLETED_WITH_ERRORS"
        summary["windows"].append(entry)
    if pending:
        summary["unread_windows"] = [[a.isoformat(), b.isoformat()] for a, b in pending]
    stored = [item for item in summary["windows"] if "snapshot_id" in item]
    if not stored:
        failures = [item for item in summary["windows"] if item.get("status") == "FAILED"]
        if not history or failures:
            summary["status"] = "FAILED"
            summary["issue"] = (
                failures[0].get("issue") if failures else "No window returned fixtures"
            )
            if not failures:
                with connection.transaction():
                    _event(
                        connection,
                        publisher,
                        scope_code,
                        "ACQUISITION_FAILED",
                        f"No window from {begin} to {end} parsed fixtures; the publisher "
                        "format may have changed",
                        details={"run_id": run_id},
                    )
        return summary
    summary["snapshot"] = "NEW" if any(i["snapshot"] == "NEW" for i in stored) else "UNCHANGED"
    summary["snapshot_id"] = stored[-1]["snapshot_id"]
    summary["official_results"] = _merge_results([i.get("official_results") for i in stored])
    return summary


def _merge_results(items: list[Any]) -> dict[str, Any]:
    """One summary of several windows' reconciliations."""
    merged: dict[str, Any] = {"applied": 0, "decisions": 0, "replayed": 0, "reviews": 0}
    outcomes: dict[str, int] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        for key in ("applied", "decisions", "replayed", "reviews"):
            merged[key] += int(item.get(key) or 0)
        for outcome, count in (item.get("outcomes") or {}).items():
            outcomes[outcome] = outcomes.get(outcome, 0) + int(count)
        if item.get("canonical_writes"):
            merged["canonical_writes"] = item["canonical_writes"]
        if item.get("error"):
            merged.setdefault("errors", []).append(item["error"])
    return merged | {"outcomes": outcomes}


def _acquire_scope(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    *,
    run_id: str | None,
    scheduled: bool,
    from_date: date | None = None,
    to_date: date | None = None,
    reader: Callable[[str], Callable[[str], Page]] = official_feed_reader,
    browser: Browser | None = None,
    url: str | None = None,
    empty_ok: bool = False,
) -> dict[str, Any]:
    """Acquire one admitted scope. Identical bytes are recorded once.

    ``url`` reads one window of a date-windowed resource instead of the window
    around today. An answer that fills the page it asked for is TRUNCATED and
    not stored. With ``empty_ok`` a window without fixtures is EMPTY, not a failure.
    """
    summary: dict[str, Any] = {
        "operation": "sync",
        "publisher": publisher,
        "scope": scope_code,
        "scheduled": scheduled,
        "from_date": from_date.isoformat() if from_date else None,
        "date": to_date.isoformat() if to_date else None,
        "canonical_writes": canonical_writes(),
    }
    with connection.transaction():
        scope = _scope(connection, publisher, scope_code)
        allowed = {"ENABLED"} if scheduled else _RUNNABLE
        if scope["status"] not in allowed:
            return summary | {
                "status": "FAILED",
                "issue": f"{publisher}/{scope_code} is {scope['status']}; only "
                f"{', '.join(sorted(allowed))} scopes can be acquired"
                + (" on schedule" if scheduled else ""),
            }
        adapter = ADAPTERS.get(scope["adapter"] or "")
        if adapter is None:
            return summary | {
                "status": "FAILED",
                "issue": f"Adapter {scope['adapter']} is not registered in this build",
            }
        # Every official fetch, windowed or not, is checked here before it reads.
        refused = _not_permitted(connection, publisher)
        if refused is not None:
            return summary | {"status": "FAILED", "issue": refused}
    try:
        rounds = RoundStore(Path(data_root) / "official-rounds" / publisher / scope_code)
        page, complete = _fetch_resource(scope, reader, browser, url, rounds)
    except SourceAccessError as error:
        with connection.transaction():
            _event(
                connection,
                publisher,
                scope_code,
                "ACQUISITION_FAILED",
                str(error),
                details={"access": error.code, "run_id": run_id},
            )
        return summary | {"status": "FAILED", "issue": f"{error.code}: {error}"}
    digest = hashlib.sha256(page.raw).hexdigest()
    fenced = _revised_during_fetch(connection, scope)
    if fenced is not None:
        return summary | {"status": "FAILED", "issue": fenced}
    timezone = scope.get("kickoff_timezone")
    result = adapter.parse(
        page.raw,
        publisher=publisher,
        competition=_source_competition(scope),
        season=scope.get("season_label"),
        kickoff_timezone=timezone,
        options=_options(scope, page.url),
    )
    counts = _parsed_counts(result, from_date, to_date)
    size = repair.page_size(page.url) if url is not None else None
    if size is not None and not complete and result.records_seen >= size:
        return summary | {
            "status": "TRUNCATED",
            "issue": f"{result.records_seen} records fill the requested page of {size}",
        }
    summary |= {
        "sha256": digest,
        "content_type": page.content_type,
        "adapter": adapter.code,
        "extraction_version": adapter.version,
        "kickoff_timezone": timezone,
    }
    summary |= counts
    with connection.transaction():
        existing = connection.execute(
            """SELECT snapshot_id FROM football.official_source_snapshots
               WHERE publisher_code=%s AND scope_code=%s AND sha256=%s""",
            (publisher, scope_code, digest),
        ).fetchone()
        if existing is not None:
            # Same bytes: only a new adapter version or verified timezone adds an extraction.
            extraction, created = _record_extraction(
                connection,
                str(existing[0]),
                adapter,
                timezone,
                result,
                run_id,
                settings_digest(scope),
            )
            return summary | {
                "snapshot": "UNCHANGED",
                "snapshot_id": str(existing[0]),
                "extraction_id": extraction,
                "extraction": "NEW" if created else "UNCHANGED",
            }
        if _parsed_counts(result, None, None)["fixtures"] == 0:
            if empty_ok:
                return summary | {"status": "EMPTY"}
            _event(
                connection,
                publisher,
                scope_code,
                "ACQUISITION_FAILED",
                f"{adapter.code} parsed no fixtures from the current resource",
                details={"sha256": digest, "run_id": run_id},
            )
            return summary | {
                "status": "FAILED",
                "issue": f"{adapter.code} parsed no fixtures; the publisher format may have "
                "changed. Re-inspect the scope.",
            }
        raw_path = _publish_raw(data_root, scope, page, adapter.extension)
        all_counts = _parsed_counts(result, None, None)
        snapshot = connection.execute(
            """INSERT INTO football.official_source_snapshots
               (publisher_code, scope_code, run_id, url, sha256, size_bytes, content_type,
                raw_path, adapter, records_seen, fixtures, results, findings)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING snapshot_id""",
            (
                publisher,
                scope_code,
                run_id,
                page.url,
                digest,
                page.size,
                page.content_type,
                raw_path,
                adapter.code,
                all_counts["records_seen"],
                all_counts["fixtures"],
                all_counts["results"],
                Jsonb(all_counts["findings"]),
            ),
        ).fetchone()
        assert snapshot is not None
        extraction, _created = _record_extraction(
            connection,
            str(snapshot[0]),
            adapter,
            timezone,
            result,
            run_id,
            settings_digest(scope),
        )
        _event(
            connection,
            publisher,
            scope_code,
            "SNAPSHOT_ACQUIRED",
            f"Acquired {all_counts['fixtures']} fixtures and {all_counts['results']} results",
            details={"snapshot_id": str(snapshot[0]), "sha256": digest, "run_id": run_id},
        )
    return summary | {
        "snapshot": "NEW",
        "snapshot_id": str(snapshot[0]),
        "raw_path": raw_path,
        "extraction_id": extraction,
        "extraction": "NEW",
    }


MAX_FEED_BYTES = 16_000_000
# A season read round by round: 42 rounds of ~0.45 MB pages (LaLiga Hypermotion)
# with room to spare. Beyond it the sweep fails rather than store a partial season.
MAX_SWEEP_BYTES = 64_000_000


def _json_document(raw: bytes) -> object:
    if raw.lstrip()[:1] not in {b"{", b"["}:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        return None


def _combined(pages: list[Page]) -> Page:
    """One page, or every page read as one resource: a JSON array, or HTML pages in turn."""
    if len(pages) == 1:
        return pages[0]
    if all(page.raw.lstrip()[:1] in {b"{", b"["} for page in pages):
        raw = b"[" + b",".join(page.raw for page in pages) + b"]"
    else:
        raw = b"\n".join(page.raw for page in pages)
    first = pages[0]
    return Page(first.url, first.content_type, "", len(raw), sum(p.requests for p in pages), raw)


PAGE_PAUSE_SECONDS = 0.5


def _polite_pause() -> None:
    time.sleep(PAGE_PAUSE_SECONDS)


def _read_pages(
    read: Callable[[str], Page], url: str, pause: Callable[[], None] = _polite_pause
) -> tuple[list[Page], bool]:
    """Every page of a paginated feed, and whether its cursor ran out within the bounds."""
    pages = [read(url)]
    while True:
        following = repair.next_page(url, _json_document(pages[-1].raw))
        if following is None:
            return pages, True
        if len(pages) >= repair.MAX_PAGES or sum(p.size for p in pages) >= MAX_FEED_BYTES:
            return pages, False
        url = following
        pause()
        pages.append(read(url))


def _read_feed(
    read: Callable[[str], Page],
    url: str,
    pause: Callable[[], None] = _polite_pause,
    rounds: RoundStore | None = None,
) -> tuple[Page, bool]:
    """The whole season a feed URL reaches, and whether every page of it was read.

    A feed pinned to one round ("week=15") reads the season instead: without
    the pin when the open query answers several rounds (Ekstraklasa), otherwise
    one round at a time until a round has no matches (Liga Portugal). A page
    whose path names its round ("/2026-27/jornada-15", LaLiga) is swept the
    same way. Settled and future rounds are reused from ``rounds``.
    """
    if repair.path_round(url) is not None:
        return _sweep_rounds(
            read, url, lambda number: repair.with_path_round(url, number), pause, rounds
        )
    key = repair.round_pin(url)
    open_url = url if key is None else repair.with_query(url, key, None)
    pages, exhausted = _read_pages(read, open_url, pause)
    if key is None or len(repair.round_values(_json_document(pages[0].raw))) > 1:
        # One page without a cursor proves nothing: a full page may be truncated.
        return _combined(pages), exhausted and len(pages) > 1
    return _sweep_rounds(
        read, url, lambda number: repair.with_query(url, key, str(number)), pause, rounds
    )


class RoundStore:
    """Round pages that need not be read again: settled rounds for 30 days, future ones a day.

    Kept under the data root per scope, so a season sweep reads only the rounds
    in play (LaLiga asks 30 s between requests; 38 rounds would take 19 minutes).
    """

    KEEP = {"SETTLED": timedelta(days=30), "FUTURE": timedelta(days=1)}

    def __init__(self, root: Path | None, today: date | None = None) -> None:
        self.root = root
        self.today = today or datetime.now(UTC).date()

    def _path(self, url: str) -> Path | None:
        if self.root is None:
            return None
        return self.root / hashlib.sha256(url.encode()).hexdigest()

    def get(self, url: str) -> Page | None:
        path = self._path(url)
        if path is None or not path.with_suffix(".json").is_file():
            return None
        try:
            meta = json.loads(path.with_suffix(".json").read_text())
            if datetime.fromisoformat(meta["until"]) <= datetime.now(UTC):
                return None
            raw = path.with_suffix(".data").read_bytes()
        except (OSError, ValueError, KeyError):
            return None
        if hashlib.sha256(raw).hexdigest() != meta.get("sha256"):
            return None
        return Page(url, meta.get("content_type", ""), "", len(raw), 0, raw)

    def put(self, page: Page, url: str) -> None:
        path = self._path(url)
        keep = self.KEEP.get(official_formats.round_state(page.raw, self.today))
        if path is None or keep is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = {
            "url": url,
            "content_type": page.content_type,
            "sha256": hashlib.sha256(page.raw).hexdigest(),
            "until": (datetime.now(UTC) + keep).isoformat(),
        }
        for suffix, payload in ((".data", page.raw), (".json", json.dumps(meta).encode())):
            temporary = path.with_suffix(suffix + ".tmp")
            temporary.write_bytes(payload)
            temporary.replace(path.with_suffix(suffix))


def _sweep_rounds(
    read: Callable[[str], Page],
    url: str,
    round_url: Callable[[int], str],
    pause: Callable[[], None],
    rounds: RoundStore | None,
) -> tuple[Page, bool]:
    """Every round from the first until one has no matches or no longer exists."""
    pages: list[Page] = []
    complete = False
    for number in range(1, repair.MAX_ROUNDS + 1):
        target = round_url(number)
        cached = rounds.get(target) if rounds is not None else None
        if cached is not None:
            found, whole = [cached], True
        else:
            pause()
            try:
                found, whole = _read_pages(read, target, pause)
            except SourceAccessError as error:
                # A season ends where its next round page does not exist.
                if pages and error.code == "HTTP_ERROR" and "HTTP 404" in str(error):
                    complete = True
                    break
                raise
            if rounds is not None and len(found) == 1:
                rounds.put(found[0], target)
        if not any(_match_like(page.raw) for page in found):
            complete = True
            break
        pages.extend(found)
        # A season is read whole or not at all: a partial one would look settled.
        if not whole:
            raise SourceAccessError("FEED_INCOMPLETE", f"{target} was not read to its last page")
        if sum(p.size for p in pages) > MAX_SWEEP_BYTES:
            raise SourceAccessError(
                "FEED_TOO_LARGE", f"{url}: rounds 1-{number} exceed {MAX_SWEEP_BYTES} bytes"
            )
    if not pages:
        raise SourceAccessError("FEED_EMPTY", f"{url} has no rounds with matches")
    return _combined(pages), complete


def _fetch_resource(
    scope: Mapping[str, Any],
    reader: Callable[[str], Callable[[str], Page]],
    browser: Browser | None,
    url: str | None = None,
    rounds: RoundStore | None = None,
) -> tuple[Page, bool]:
    """Read the scope's resource directly, or by rendering its page when it needs that.

    The flag says the feed was read to its last page, so a full page is no sign
    of truncation.
    """
    today = datetime.now(UTC).date()
    route = repair.season_route(scope["publisher_code"], scope["scope_code"], today)
    if url is None and route is not None:
        # The current season, or the one just finished before the next is published.
        last = repair.previous_season(route)
        for target in (route, last) if last else (route,):
            try:
                return _read_feed(reader(target), target, rounds=rounds)
            except SourceAccessError as error:
                unpublished = error.code == "FEED_EMPTY" or "HTTP 404" in str(error)
                if not unpublished or target != route:
                    raise
    if scope.get("acquisition_method") != "BROWSER":
        url = url or repair.recenter(scope["url"], today)
        return _read_feed(reader(url), url, rounds=rounds)
    page_url = (scope.get("inspection") or {}).get("browser_page")
    if browser is None or not page_url:
        raise SourceAccessError("BROWSER_UNAVAILABLE", "This scope is read by rendering its page")
    wanted = urlsplit(scope["url"])
    # The page may ask for a different date window each day, so host and path
    # identify the API. One endpoint (GraphQL) can answer several queries; the
    # match-shaped, largest answer is the match list.
    found = [
        document
        for document in browser(page_url)
        if (urlsplit(document.url).hostname, urlsplit(document.url).path)
        == (wanted.hostname, wanted.path)
    ]
    if found:
        best = max(found, key=lambda item: (_match_like(item.raw), len(item.raw)))
        return Page(best.url, best.content_type, "", len(best.raw), 1, best.raw), False
    raise SourceAccessError(
        "BROWSER_RESOURCE_MISSING", f"{page_url} no longer requests {wanted.path}"
    )


def _revised_during_fetch(connection: Connection[Any], scope: Mapping[str, Any]) -> str | None:
    """Refuse bytes fetched under a resource configuration that has since changed.

    Admin edits wait for the scope's lane, so this only fires if one slipped in
    between reading the scope and storing the snapshot; the next run reads the
    revised resource, and no snapshot is attributed to the wrong URL.
    """
    row = connection.execute(
        """SELECT url, adapter, extraction FROM football.official_source_scopes
           WHERE publisher_code=%s AND scope_code=%s""",
        (scope["publisher_code"], scope["scope_code"]),
    ).fetchone()
    if row is None or (row[0], row[1], row[2]) == (
        scope["url"],
        scope["adapter"],
        scope.get("extraction"),
    ):
        return None
    return (
        "SOURCE_REVISED: the scope's resource changed while this run was fetching; "
        "nothing was stored and the next run reads the revised resource"
    )


def reconcile_results(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    *,
    snapshot_id: str | None = None,
    target: tuple[UUID, str] | None = None,
    admit_only: bool = False,
    duplicate_only: bool = False,
    newer_native_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Reconcile one official snapshot (the latest by default) with canonical results (G2).

    Decisions are always recorded; RECOVER and CORRECT apply only while
    canonical_writes() allows it. See football.product.official_results.
    """
    from football.product.official_results import reconcile_scope

    if (target is not None and snapshot_id is None) or (
        (admit_only or duplicate_only) and target is None
    ):
        raise ValueError("Scoped official reconciliation requires an exact fixture and snapshot")
    with connection.transaction():
        scope = _scope(connection, publisher, scope_code)
    adapter = ADAPTERS.get(scope["adapter"] or "")
    if scope["status"] not in _RUNNABLE or adapter is None:
        return {"skipped": f"{publisher}/{scope_code} is {scope['status']}"}

    def parse(raw: bytes, snapshot: dict[str, Any]) -> tuple[list[object], str]:
        result = adapter.parse(
            raw,
            publisher=publisher,
            competition=_source_competition(scope),
            season=scope.get("season_label"),
            kickoff_timezone=scope.get("kickoff_timezone"),
            options=_options(scope, snapshot["url"]),
        )
        with connection.transaction():
            extraction, _new = _record_extraction(
                connection,
                str(snapshot["snapshot_id"]),
                adapter,
                scope.get("kickoff_timezone"),
                result,
                None,
                settings_digest(scope),
            )
        return list(result.observations), extraction

    allowed = scope["status"] == "ENABLED" and (
        canonical_writes()["status"] == "ALLOWED"
        or _authorized_canary(publisher, scope_code, snapshot_id, target)
    )
    return reconcile_scope(
        connection,
        scope,
        data_root,
        parse=parse,
        allowed=allowed,
        snapshot_id=snapshot_id,
        target=target,
        admit_only=admit_only,
        duplicate_only=duplicate_only,
        newer_native_ids=newer_native_ids,
    )


def _with_results(
    connection: Connection[Any],
    summary: dict[str, Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    *,
    snapshot_id: str | None = None,
    newer_native_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Add result reconciliation to an acquisition summary; a failure is reported, not raised."""
    try:
        results = reconcile_results(
            connection,
            publisher,
            scope_code,
            data_root,
            snapshot_id=snapshot_id,
            newer_native_ids=newer_native_ids,
        )
    except (ValueError, OSError, psycopg.Error) as error:
        _event(
            connection,
            publisher,
            scope_code,
            "RESULT_RECONCILIATION_FAILED",
            f"Official result reconciliation failed: {error}",
        )
        return summary | {
            "status": "COMPLETED_WITH_ERRORS",
            "official_results": {"error": str(error)},
        }
    return summary | {"official_results": results}


def reparse_scope(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    *,
    run_id: str | None,
) -> dict[str, Any]:
    """Re-extract retained snapshots, then reconcile all retained fixture windows."""
    summary, snapshots = _reextract_scope(
        connection, publisher, scope_code, data_root, run_id=run_id
    )
    if not snapshots:
        return summary
    newer_native_ids: set[str] = set()
    results = []
    for snapshot_id in snapshots:
        reconciled = _with_results(
            connection,
            summary,
            publisher,
            scope_code,
            data_root,
            snapshot_id=snapshot_id,
            newer_native_ids=newer_native_ids,
        )
        results.append(reconciled.get("official_results"))
        if reconciled.get("status") == "COMPLETED_WITH_ERRORS":
            # A failed newer snapshot may contain a revision to a result in an older one.
            summary["status"] = "COMPLETED_WITH_ERRORS"
            break
    return summary | {"official_results": _merge_results(results)}


def _reextract_scope(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    *,
    run_id: str | None,
) -> tuple[dict[str, Any], list[str]]:
    """Re-extract retained snapshots under the scope's current adapter and timezone.

    Reads only the immutable bytes already kept; nothing is fetched. Earlier
    extractions stay, so reads as of an earlier time are unchanged. Repeating it
    records nothing new.
    """
    summary: dict[str, Any] = {
        "operation": "reparse",
        "publisher": publisher,
        "scope": scope_code,
        "canonical_writes": canonical_writes(),
    }
    with connection.transaction():
        scope = _scope(connection, publisher, scope_code)
        adapter = ADAPTERS.get(scope["adapter"] or "")
        if adapter is None:
            # Nothing retained was parsed by a registered adapter; inspection comes first.
            return summary | {
                "snapshots": 0,
                "extractions_created": 0,
                "note": "No registered adapter for this scope; nothing to re-extract",
            }, []
        timezone = scope.get("kickoff_timezone")
        snapshots = connection.execute(
            """SELECT snapshot_id::text, raw_path, sha256, url
               FROM football.official_source_snapshots
               WHERE publisher_code=%s AND scope_code=%s AND adapter=%s
               ORDER BY acquired_at DESC, snapshot_id DESC""",
            (publisher, scope_code, adapter.code),
        ).fetchall()
        created = 0
        for snapshot_id, raw_path, sha256, url in snapshots:
            raw = (data_root / raw_path).read_bytes()
            if hashlib.sha256(raw).hexdigest() != sha256:
                raise ValueError(f"Snapshot {snapshot_id} bytes do not match their checksum")
            result = adapter.parse(
                raw,
                publisher=publisher,
                competition=_source_competition(scope),
                season=scope.get("season_label"),
                kickoff_timezone=timezone,
                options=_options(scope, url),
            )
            _extraction, new = _record_extraction(
                connection, snapshot_id, adapter, timezone, result, run_id, settings_digest(scope)
            )
            created += int(new)
        if created:
            _event(
                connection,
                publisher,
                scope_code,
                "REEXTRACTED",
                f"Re-extracted {created} snapshot(s) with {adapter.code} v{adapter.version}"
                + (f" in {timezone}" if timezone else " without a verified timezone"),
                details={"run_id": run_id, "kickoff_timezone": timezone, "created": created},
            )
    return summary | {
        "snapshots": len(snapshots),
        "extractions_created": created,
        "adapter": adapter.code,
        "extraction_version": adapter.version,
        "kickoff_timezone": timezone,
    }, [snapshot[0] for snapshot in snapshots]


def run_operation(
    connection: Connection[Any],
    operation: str,
    *,
    data_root: Path,
    publisher: str | None = None,
    scope: str | None = None,
    run_id: str | None = None,
    scheduled: bool = False,
    from_date: date | None = None,
    to_date: date | None = None,
    discover: Callable[[Connection[Any], Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Entry point for `football.product.cli official-sources`."""
    if operation == "reconcile":
        return reconcile_catalog(connection)
    if operation == "discover":
        from football.product.official_source_discovery import discover as wikidata_discovery

        return (discover or wikidata_discovery)(connection, data_root)
    if publisher is None or scope is None:
        raise ValueError(f"{operation} needs --source and --scope")
    if operation == "inspect":
        return inspect_scope(
            connection, publisher, scope, data_root, browser=official_source_browser.render
        )
    if operation == "reparse":
        return reparse_scope(connection, publisher, scope, data_root, run_id=run_id)
    if operation == "sync":
        return sync_scope(
            connection,
            publisher,
            scope,
            data_root,
            run_id=run_id,
            scheduled=scheduled,
            from_date=from_date,
            to_date=to_date,
            browser=official_source_browser.render,
        )
    raise ValueError(f"Unknown official source operation {operation}")
