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
import json
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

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
from football.product import official_formats, official_source_repair
from football.product.external_source_http import Page, SourceAccessError, SourceReader
from football.product.official_source_catalog import (
    CATALOG_PATH,
    canonical_domain,
    load_catalog,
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
# Binary formats the bounded reader may return for official scopes.
READER_TYPES = frozenset({"application/pdf"})


def official_reader(base: str) -> Callable[[str], Page]:
    return SourceReader(base, READER_TYPES)


def canonical_writes() -> dict[str, str]:
    """Whether official results may change canonical data. Read, never decided, here."""
    status = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    federation = status.get("official_source_federation", {})
    gate_g1, gate_g2 = federation.get("gate_g1"), federation.get("gate_g2")
    if gate_g1 == "PASS" and gate_g2 == "PASS":
        return {"status": "ALLOWED", "reason": "G1 and G2 passed"}
    return {
        "status": "GATED",
        "reason": f"Canonical writes wait for G1 and G2 (G1 {gate_g1 or 'NOT_STARTED'}, "
        f"G2 {gate_g2 or 'NOT_STARTED'}). Snapshots and parsed counts are kept for review.",
    }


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
    only while no Admin action has touched it (revision 1), and a catalog publisher
    only until an Admin edits it (a PUBLISHER_EDITED event). Rows added by Admin or
    discovery are never changed here, so a corrected URL survives every reseed.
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
        connection.execute(
            """UPDATE football.official_source_settings
               SET catalog_sha256=%s, catalog_reconciled_at=statement_timestamp(),
                   updated_at=statement_timestamp()""",
            (digest,),
        )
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
            """SELECT s.*, c.name AS competition_name, p.publisher_name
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


def _detect(page: Page, scope: dict[str, Any]) -> tuple[Adapter | None, dict[str, Any]]:
    """Return the first registered adapter that parses fixtures from this resource."""
    tried: dict[str, Any] = {}
    for adapter in ADAPTERS.values():
        if page.content_type not in adapter.content_types:
            continue
        # A declarative adapter is tried only once its mapping is declared.
        if adapter.needs_settings and not scope.get("extraction"):
            tried[adapter.code] = {"skipped": "Declare the extraction mapping to try this adapter"}
            continue
        result = adapter.parse(
            page.raw,
            publisher=scope["publisher_code"],
            competition=_source_competition(scope),
            season=scope.get("season_label"),
            kickoff_timezone=scope.get("kickoff_timezone"),
            options=_options(scope, page.url),
        )
        counts = _parsed_counts(result, None, None)
        tried[adapter.code] = counts
        if counts["fixtures"] > 0:
            return adapter, tried
    return None, tried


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
) -> dict[str, Any]:
    """Check access and format, then admit the scope when its integrity evidence is complete.

    The resource URL is tried first, then same-domain evidence pages, and every
    attempt is recorded. Under the owner's data-acquisition policy no per-source
    approval is needed: a scope whose adapter parses fixtures, whose competition
    is mapped (by an Admin or by matching team names against the discovered
    competition), and which has a score basis and official evidence is admitted
    and scheduled automatically. Canonical writes stay behind the G2 checks.
    """
    summary: dict[str, Any] = {"operation": "inspect", "publisher": publisher, "scope": scope_code}
    with connection.transaction():
        scope = _scope(connection, publisher, scope_code)
        if scope["status"] in {"RETIRED", "REJECTED"}:
            raise ValueError(f"{publisher}/{scope_code} is {scope['status']}; reopen it first")
        checked_at = datetime.now(UTC).isoformat()
        inspection: dict[str, Any] = {"checked_at": checked_at, "url": scope["url"]}
        try:
            page = _fetch_first(scope, reader, inspection)
        except SourceAccessError as error:
            inspection |= {"access": error.code, "message": str(error)}
            status, reason_code, reason = _access_outcome(error)
        else:
            status, reason_code, reason = _page_outcome(
                connection, scope, page, data_root, inspection
            )
        before = scope["status"]
        # Admitted scopes keep their runtime state; inspection only records evidence.
        if before in _RUNNABLE:
            status, reason_code, reason = before, scope["reason_code"], scope["reason"]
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
                for key in ("access", "content_type", "sha256", "adapter", "attempts")
                if key in inspection
            },
        )
        if status == "EXTRACTABLE":
            scope["adapter"] = adapter_code
            status, reason_code, reason = _auto_admit(
                connection, scope, status, reason_code, reason
            )
    return summary | {"status_after": status, "reason_code": reason_code, "reason": reason}


def _access_outcome(error: SourceAccessError) -> tuple[str, str, str]:
    if error.code in _RESTRICTED:
        return "ACCESS_RESTRICTED", error.code, str(error)
    if error.code in _FORMAT_ERRORS:
        return "ADAPTER_REQUIRED", error.code, str(error)
    return "INSPECTION_REQUIRED", error.code, str(error)


def _page_outcome(
    connection: Connection[Any],
    scope: dict[str, Any],
    page: Page,
    data_root: Path,
    inspection: dict[str, Any],
) -> tuple[str, str, str]:
    publisher, scope_code = scope["publisher_code"], scope["scope_code"]
    adapter, tried = _detect(page, scope)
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
    tables = official_source_repair.tables_summary(page)
    if tables:
        inspection["tables"] = tables
    exclude = [scope["url"], *(link.get("url", "") for link in scope.get("resource_links") or [])]
    candidates = official_source_repair.link_candidates(page, scope, exclude)
    if candidates:
        inspection["link_candidates"] = candidates
    unreadable = any(
        finding.get("rule") == "MF_NORM_EXTRACTION_UNAVAILABLE"
        for counts in tried.values()
        for finding in counts.get("findings", [])
    )
    if adapter is None:
        status = "ADAPTER_REQUIRED"
        reason_code = "EXTRACTION_UNAVAILABLE" if unreadable else "NO_SUPPORTED_ADAPTER"
        reason = (
            f"The resource ({page.content_type}) does not match a supported adapter "
            f"({', '.join(ADAPTERS)}). Parsing it needs a new adapter in "
            "football.product.official_sources.ADAPTERS."
        )
        if tried:
            reason += " Closest: " + "; ".join(
                f"{code}: {_tried_note(counts)}" for code, counts in tried.items()
            )
        task = official_source_repair.development_task(
            page, tables, candidates, inspection["sha256"], bool(scope.get("extraction"))
        )
        inspection["development_task"] = {
            "title": f"{task['title']} for {publisher}/{scope_code}",
            "body": task["body"],
        }
        reason += " Next: " + task["title"].lower() + "."
        inspection["raw_path"] = _publish_raw(data_root, scope, page, "bin")
    else:
        inspection["adapter"] = adapter.code
        inspection["raw_path"] = _publish_raw(data_root, scope, page, adapter.extension)
        if page.url != scope["url"] and page.url.split("?")[0] != scope["url"].split("?")[0]:
            _use_resource(connection, scope, page.url)
        if scope["competition_id"] is None:
            _auto_map(connection, scope, adapter, page, inspection)
        mismatch = (
            _mapped_team_mismatch(connection, scope, adapter, page, inspection)
            if scope["competition_id"] is not None
            else None
        )
        if mismatch is not None:
            status, reason_code, reason = "MAPPING_REQUIRED", "COMPETITION_MISMATCH", mismatch
        elif scope["competition_id"] is None:
            status, reason_code = "MAPPING_REQUIRED", "COMPETITION_NOT_MAPPED"
            reason = (
                f"{adapter.code} parses {tried[adapter.code]['fixtures']} fixtures. "
                "Map the scope to a MatchForge competition before admission."
            )
        else:
            status, reason_code = "EXTRACTABLE", "ADAPTER_VERIFIED"
            reason = (
                f"{adapter.code} parses {tried[adapter.code]['fixtures']} fixtures for "
                f"{scope['competition_name']}."
            )
    return status, reason_code, reason


MAX_ALTERNATES = 3
AUTO_SCHEDULE_HOURS = 24
# Team-name agreement needed to map a discovered scope to its competition.
MIN_MATCHED_TEAMS = 4
MIN_MATCHED_SHARE = 0.5


def _fetch_first(
    scope: Mapping[str, Any],
    reader: Callable[[str], Callable[[str], Page]],
    inspection: dict[str, Any],
) -> Page:
    """Read the scope URL, else the first readable same-domain evidence page.

    Each attempt is recorded. A refusal is never retried around: robots, login
    and HTTP denials are reported for that URL and the next candidate is tried.
    """
    domain = canonical_domain(scope["url"])
    # Secondary resources an Admin marked as fixtures, results or archive come
    # before plain evidence pages; announcement pages are never tried as feeds.
    roles = {link["url"]: link.get("role") for link in scope.get("resource_links") or []}
    alternates = [
        url
        for url in dict.fromkeys(scope.get("evidence_urls") or [])
        if url != scope["url"]
        and url.startswith("https://")
        and canonical_domain(url) == domain
        and roles.get(url) not in _NOT_FEEDS
    ]
    alternates.sort(key=lambda url: 0 if roles.get(url) in _FEED_ROLES else 1)
    candidates = [scope["url"]] + alternates[:MAX_ALTERNATES]
    attempts: list[dict[str, str]] = []
    inspection["attempts"] = attempts
    error: SourceAccessError | None = None
    for url in candidates:
        try:
            page = reader(url)(url)
        except SourceAccessError as failure:
            attempts.append({"url": url, "access": failure.code, "message": str(failure)})
            error = error or failure
            continue
        attempts.append({"url": url, "access": "OK"})
        return page
    assert error is not None
    raise error


def _use_resource(connection: Connection[Any], scope: dict[str, Any], url: str) -> None:
    connection.execute(
        """UPDATE football.official_source_scopes SET url=%s, updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (url, scope["publisher_code"], scope["scope_code"]),
    )
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "RESOURCE_SWITCHED",
        f"The listed resource was unreadable; {url} on the same publisher domain was readable",
        details={"from": scope["url"], "to": url},
    )
    scope["url"] = url


def _team_key(name: str) -> str:
    from football.product.official_source_discovery import normalize

    return normalize(name)


def _auto_map(
    connection: Connection[Any],
    scope: dict[str, Any],
    adapter: Adapter,
    page: Page,
    inspection: dict[str, Any],
) -> None:
    """Map a discovered scope when its parsed teams are the competition's teams."""
    candidate = (scope.get("discovery") or {}).get("competition_id")
    if candidate is None:
        return
    result = adapter.parse(
        page.raw,
        publisher=scope["publisher_code"],
        competition=_source_competition(scope),
        season=scope.get("season_label"),
        kickoff_timezone=scope.get("kickoff_timezone"),
        options=_options(scope, page.url),
    )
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
    basis = scope["score_basis"] or ("REGULATION_90" if row[1] == "LEAGUE" else None)
    connection.execute(
        """UPDATE football.official_source_scopes SET competition_id=%s, score_basis=%s,
             updated_at=statement_timestamp()
           WHERE publisher_code=%s AND scope_code=%s""",
        (candidate, basis, scope["publisher_code"], scope["scope_code"]),
    )
    _event(
        connection,
        scope["publisher_code"],
        scope["scope_code"],
        "AUTO_MAPPED",
        f"{len(matched)} of {len(parsed)} parsed teams are {row[0]} teams in MatchForge",
        details={"competition_id": str(candidate), "matched": sorted(matched)[:40]},
    )
    scope["competition_id"], scope["competition_name"], scope["score_basis"] = (
        candidate,
        row[0],
        basis,
    )


def _mapped_team_mismatch(
    connection: Connection[Any],
    scope: dict[str, Any],
    adapter: Adapter,
    page: Page,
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
    result = adapter.parse(
        page.raw,
        publisher=scope["publisher_code"],
        competition=_source_competition(scope),
        season=scope.get("season_label"),
        kickoff_timezone=scope.get("kickoff_timezone"),
        options=_options(scope, page.url),
    )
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
    if scope["score_basis"] is None:
        return status, "SCORE_BASIS_REQUIRED", reason + " Record the score basis it reports."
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
    reader: Callable[[str], Callable[[str], Page]] = official_reader,
) -> dict[str, Any]:
    """Acquire one admitted scope, then reconcile its official results."""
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
    )
    if summary.get("status") == "FAILED" or "snapshot" not in summary:
        return summary
    return _with_results(connection, summary, publisher, scope_code, data_root)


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
    reader: Callable[[str], Callable[[str], Page]] = official_reader,
) -> dict[str, Any]:
    """Acquire one admitted scope. Identical bytes are recorded once."""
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
    try:
        page = reader(scope["url"])(scope["url"])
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
    connection: Connection[Any], publisher: str, scope_code: str, data_root: Path
) -> dict[str, Any]:
    """Reconcile the scope's latest official snapshot with canonical results (G2).

    Decisions are always recorded; RECOVER and CORRECT apply only while
    canonical_writes() allows it. See football.product.official_results.
    """
    from football.product.official_results import reconcile_scope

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

    allowed = canonical_writes()["status"] == "ALLOWED"
    return reconcile_scope(connection, scope, data_root, parse=parse, allowed=allowed)


def _with_results(
    connection: Connection[Any],
    summary: dict[str, Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
) -> dict[str, Any]:
    """Add result reconciliation to an acquisition summary; a failure is reported, not raised."""
    try:
        results = reconcile_results(connection, publisher, scope_code, data_root)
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
    """Re-extract retained snapshots, then reconcile the latest one's results."""
    summary = _reextract_scope(connection, publisher, scope_code, data_root, run_id=run_id)
    if not summary.get("snapshots"):
        return summary
    return _with_results(connection, summary, publisher, scope_code, data_root)


def _reextract_scope(
    connection: Connection[Any],
    publisher: str,
    scope_code: str,
    data_root: Path,
    *,
    run_id: str | None,
) -> dict[str, Any]:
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
            }
        timezone = scope.get("kickoff_timezone")
        snapshots = connection.execute(
            """SELECT snapshot_id::text, raw_path, sha256, url
               FROM football.official_source_snapshots
               WHERE publisher_code=%s AND scope_code=%s AND adapter=%s ORDER BY acquired_at""",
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
    }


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
        return inspect_scope(connection, publisher, scope, data_root)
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
        )
    raise ValueError(f"Unknown official source operation {operation}")
