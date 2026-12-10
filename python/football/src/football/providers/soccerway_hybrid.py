"""Hybrid three-path Soccerway acquisition, telemetry, and cross-path reconciliation."""

from __future__ import annotations

import hashlib
import html as html_lib
import re
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from football.product.external_source_http import SourceAccessError
from football.product.official_source_browser import (
    _BLOCKED_TYPES,
    _LAUNCH_ARGS,
    NAVIGATION_TIMEOUT_MS,
    NETWORK_IDLE_MS,
    SETTLE_MS,
    _exclusive,
    _PublicHosts,
)
from football.providers.pitchapi import PitchApiFixture
from football.providers.soccerway import (
    SoccerwayResponse,
    _embedded_feed,
    embedded_soccerway_schedule,
)

PATHWAY_DIRECT_FEED = "DIRECT_FEED"
PATHWAY_HTML_EMBEDDED = "HTML_EMBEDDED"
PATHWAY_BROWSER_RENDERED = "BROWSER_RENDERED"
SOCCERWAY_BROWSER_LOCK = Path(tempfile.gettempdir()) / "matchforge-soccerway-browser.lock"


@dataclass(frozen=True, slots=True)
class CrossPathDiscrepancy:
    provider_match_id: str
    field: str
    primary_pathway: str
    secondary_pathway: str
    primary_value: str
    secondary_value: str

    def to_dict(self) -> dict[str, str]:
        return {
            "provider_match_id": self.provider_match_id,
            "field": self.field,
            "primary_pathway": self.primary_pathway,
            "secondary_pathway": self.secondary_pathway,
            "primary_value": self.primary_value,
            "secondary_value": self.secondary_value,
        }


@dataclass(slots=True)
class HybridPathTelemetry:
    pathway_used: str = PATHWAY_DIRECT_FEED
    discovered_by_pathway: dict[str, int] = field(default_factory=dict)
    unique_recovered_by_pathway: dict[str, int] = field(default_factory=dict)
    duration_seconds_by_pathway: dict[str, float] = field(default_factory=dict)
    discrepancies: list[CrossPathDiscrepancy] = field(default_factory=list)
    browser_activations: int = 0
    browser_successes: int = 0
    browser_failures: int = 0
    activation_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "pathway_used": self.pathway_used,
            "discovered_by_pathway": dict(self.discovered_by_pathway),
            "unique_recovered_by_pathway": dict(self.unique_recovered_by_pathway),
            "duration_seconds_by_pathway": {
                k: round(v, 3) for k, v in self.duration_seconds_by_pathway.items()
            },
            "discrepancy_count": len(self.discrepancies),
            "discrepancies": [d.to_dict() for d in self.discrepancies[:50]],
            "browser_activations": self.browser_activations,
            "browser_successes": self.browser_successes,
            "browser_failures": self.browser_failures,
            "activation_reasons": list(self.activation_reasons),
        }


def should_activate_browser(
    *,
    enumeration_complete: bool = True,
    primary_failed: bool = False,
    missing_expected: int = 0,
    ambiguous_holds: int = 0,
    unmatched_predictions: int = 0,
    audit_due: bool = False,
) -> str | None:
    """Return an explicit browser-activation reason only when primary paths need fallback."""
    if primary_failed:
        return "PRIMARY_FAILED"
    if not enumeration_complete:
        return "INCOMPLETE_ENUMERATION"
    if missing_expected > 0:
        return "MISSING_EXPECTED_FIXTURES"
    if ambiguous_holds > 0:
        return "AMBIGUOUS_HOLDS"
    if unmatched_predictions > 0:
        return "UNMATCHED_PREDICTIONS"
    if audit_due:
        return "SCHEDULED_AUDIT"
    return None


def reconcile_cross_path(
    primary_rows: Sequence[PitchApiFixture],
    secondary_rows: Sequence[PitchApiFixture],
    *,
    primary_pathway: str = PATHWAY_DIRECT_FEED,
    secondary_pathway: str = PATHWAY_BROWSER_RENDERED,
) -> tuple[list[PitchApiFixture], list[CrossPathDiscrepancy], int]:
    """Deduplicate cross-path Soccerway rows, recover unique additions, and flag conflicts."""
    by_id: dict[str, PitchApiFixture] = {}
    for row in primary_rows:
        if row.provider_match_id not in by_id:
            by_id[row.provider_match_id] = row

    discrepancies: list[CrossPathDiscrepancy] = []
    recovered = 0
    seen_secondary: set[str] = set()
    for row in secondary_rows:
        mid = row.provider_match_id
        if mid in seen_secondary:
            continue
        seen_secondary.add(mid)
        existing = by_id.get(mid)
        if existing is None:
            by_id[mid] = row
            recovered += 1
            continue
        for field_name, p_val, s_val in (
            ("kickoff_at", existing.kickoff_at.isoformat(), row.kickoff_at.isoformat()),
            ("status", existing.status, row.status),
            (
                "score",
                f"{existing.home_score}:{existing.away_score}",
                f"{row.home_score}:{row.away_score}",
            ),
        ):
            if p_val != s_val:
                discrepancies.append(
                    CrossPathDiscrepancy(
                        provider_match_id=mid,
                        field=field_name,
                        primary_pathway=primary_pathway,
                        secondary_pathway=secondary_pathway,
                        primary_value=p_val,
                        secondary_value=s_val,
                    )
                )
    return list(by_id.values()), discrepancies, recovered


_CANONICAL_LINK_RE = re.compile(
    r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']', re.IGNORECASE
)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_BREADCRUMB_RE = re.compile(
    r'<[^>]+class=["\'][^"\']*breadcrumb[^"\']*["\'][^>]*>(.*?)</(?:nav|ol|ul|div)>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class RenderedCompetitionEvidence:
    url: str
    canonical_url: str | None
    heading: str | None
    breadcrumbs: tuple[str, ...]


def extract_rendered_competition_evidence(html: str, url: str) -> RenderedCompetitionEvidence:
    """Extract visible canonical URL, heading, and breadcrumbs from a Soccerway page."""
    canonical_match = _CANONICAL_LINK_RE.search(html)
    canonical_url = html_lib.unescape(canonical_match.group(1).strip()) if canonical_match else None
    h1_match = _H1_RE.search(html)
    heading = (
        " ".join(html_lib.unescape(_TAG_RE.sub(" ", h1_match.group(1))).split())
        if h1_match
        else None
    )
    crumbs: list[str] = []
    bc_match = _BREADCRUMB_RE.search(html)
    if bc_match:
        for part in re.split(r"</(?:li|a|span)>|[›»]", bc_match.group(1)):
            cleaned = " ".join(html_lib.unescape(_TAG_RE.sub(" ", part)).split())
            if cleaned and cleaned not in crumbs:
                crumbs.append(cleaned)
    return RenderedCompetitionEvidence(
        url=url,
        canonical_url=canonical_url or None,
        heading=heading or None,
        breadcrumbs=tuple(crumbs),
    )


def _extract_embedded_feeds(html_raw: bytes) -> tuple[str, ...]:
    """Extract embedded fixtures/results feeds from Soccerway HTML bytes."""
    feeds: list[str] = []
    parsed = embedded_soccerway_schedule(html_raw)
    if parsed is not None:
        feed_text, _complete = parsed
        if feed_text:
            feeds.append(feed_text)
    html_text = html_raw.decode("utf-8", errors="ignore")
    for section in ("results", "fixtures"):
        try:
            feed = _embedded_feed(html_text, section)
        except ValueError:
            continue
        if feed and feed not in feeds:
            feeds.append(feed)
    return tuple(feeds)


_EXPAND_SELECTORS = (
    "a.event__more",
    ".event__expander--close",
    "[data-testid='wcl-accordion-header'][aria-expanded='false']",
)


def _expand_collapsed_sections(
    page: Any, playwright_error: type[BaseException], max_clicks: int = 8
) -> None:
    """Bounded click-through for collapsed competition groups and 'Show more' paginators."""
    clicks = 0
    for selector in _EXPAND_SELECTORS:
        if clicks >= max_clicks:
            break
        with suppress(playwright_error):
            locator = page.locator(selector)
            count = min(locator.count(), max_clicks - clicks)
            for idx in range(count):
                with suppress(playwright_error):
                    locator.nth(idx).click(timeout=2000)
                    clicks += 1
                    page.wait_for_timeout(300)


def _capture_rendered_responses(
    page: Any,
    url: str,
    public: _PublicHosts,
    playwright_error: type[BaseException],
) -> list[SoccerwayResponse]:
    captured: list[SoccerwayResponse] = []

    def handle_route(handle: Any) -> None:
        req = handle.request
        if req.resource_type in _BLOCKED_TYPES or not public(req.url):
            handle.abort()
        else:
            handle.continue_()

    def handle_response(resp: Any) -> None:
        if resp.status != 200 or "/x/feed/" not in resp.url:
            return
        try:
            raw = resp.body()
            text = raw.decode("utf-8", errors="ignore")
        except playwright_error:
            return
        if text:
            captured.append(
                SoccerwayResponse(
                    resource_url=resp.url,
                    fetched_at=datetime.now(UTC),
                    sha256=hashlib.sha256(raw).hexdigest(),
                    raw=raw,
                    content_type="text/plain",
                    feeds=(text,),
                )
            )

    page.route("**/*", handle_route)
    page.on("response", handle_response)
    page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
    with suppress(playwright_error):
        page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_MS)
    _expand_collapsed_sections(page, playwright_error)
    page.wait_for_timeout(SETTLE_MS)
    html_raw = page.content().encode("utf-8")
    feeds = _extract_embedded_feeds(html_raw)
    if feeds:
        captured.append(
            SoccerwayResponse(
                resource_url=page.url,
                fetched_at=datetime.now(UTC),
                sha256=hashlib.sha256(html_raw).hexdigest(),
                raw=html_raw,
                content_type="text/html",
                feeds=feeds,
            )
        )
    return captured


def render_soccerway_fallback(
    url: str,
    *,
    lock_path: Path = SOCCERWAY_BROWSER_LOCK,
    wait: float = 30.0,
) -> list[SoccerwayResponse]:
    """Bounded Playwright fallback capturing Soccerway feed responses and embedded schedules.

    Never raises on browser/transport errors so primary acquisition is never blocked.
    """
    try:
        public = _PublicHosts()
        if not public(url):
            return []
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except (ImportError, SourceAccessError, OSError, ValueError):
        return []

    try:
        with _exclusive(lock_path, wait), sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=_LAUNCH_ARGS)
            try:
                context = browser.new_context(service_workers="block")
                page = context.new_page()
                return _capture_rendered_responses(page, url, public, PlaywrightError)
            finally:
                browser.close()
    except (PlaywrightError, SourceAccessError, OSError, ValueError):
        return []


@dataclass(frozen=True, slots=True)
class DiscrepancyRecord:
    provider_match_id: str
    competition_name: str
    home_team: str
    away_team: str
    kickoff_at: str
    classification: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {
            "provider_match_id": self.provider_match_id,
            "competition_name": self.competition_name,
            "home_team": self.home_team,
            "away_team": self.away_team,
            "kickoff_at": self.kickoff_at,
            "classification": self.classification,
            "detail": self.detail,
        }


@dataclass(slots=True)
class DiscrepancyAuditReport:
    source_count: int
    observed_count: int
    mapped_count: int
    frontend_visible_count: int
    by_classification: dict[str, int] = field(default_factory=dict)
    records: list[DiscrepancyRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "source_count": self.source_count,
            "observed_count": self.observed_count,
            "mapped_count": self.mapped_count,
            "frontend_visible_count": self.frontend_visible_count,
            "by_classification": dict(sorted(self.by_classification.items())),
            "sample_records": [r.to_dict() for r in self.records[:100]],
        }


def audit_soccerway_discrepancies(
    source_rows: Sequence[PitchApiFixture],
    *,
    observed_ids: set[str],
    mapped_fixture_by_match: Mapping[str, str],
    decision_by_match: Mapping[str, tuple[str, str]] | None = None,
    frontend_visible_fixtures: set[str] | None = None,
) -> DiscrepancyAuditReport:
    """Compare enumerated Soccerway fixtures against DB observations, mappings, and frontend."""
    decisions = dict(decision_by_match) if decision_by_match else {}
    by_class: dict[str, int] = {}
    records: list[DiscrepancyRecord] = []
    observed_count = 0
    mapped_count = 0
    frontend_count = 0

    for row in source_rows:
        mid = row.provider_match_id
        is_observed = mid in observed_ids
        fixture_id = mapped_fixture_by_match.get(mid)
        if is_observed:
            observed_count += 1
        if fixture_id is not None:
            mapped_count += 1
            if frontend_visible_fixtures is None or fixture_id in frontend_visible_fixtures:
                frontend_count += 1
                continue
            cls = "FRONTEND_VISIBILITY_GAP"
            detail = f"mapped to {fixture_id} but absent from frontend inventory"
        elif not is_observed:
            cls = "ACQUISITION_OR_PERSISTENCE_GAP"
            detail = "present on Soccerway source but missing from provider observations"
        else:
            disp, reason = decisions.get(mid, ("UNDECIDED", "awaiting alignment or convergence"))
            cls = (
                "IDENTITY_VERIFICATION_HOLD"
                if disp in {"REVIEW_REQUIRED", "CONTRADICTORY"}
                else "UNMAPPED_OBSERVATION"
            )
            detail = f"{disp}: {reason}"
        by_class[cls] = by_class.get(cls, 0) + 1
        records.append(
            DiscrepancyRecord(
                provider_match_id=mid,
                competition_name=row.provider_competition_name or row.provider_competition_id,
                home_team=row.home_team_name,
                away_team=row.away_team_name,
                kickoff_at=row.kickoff_at.isoformat(),
                classification=cls,
                detail=detail,
            )
        )

    return DiscrepancyAuditReport(
        source_count=len(source_rows),
        observed_count=observed_count,
        mapped_count=mapped_count,
        frontend_visible_count=frontend_count,
        by_classification=by_class,
        records=records,
    )
