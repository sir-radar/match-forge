"""Hybrid three-path Soccerway acquisition, telemetry, and cross-path reconciliation."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from football.product.external_source_http import SourceAccessError, SourceReader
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
from football.providers.soccerway import SoccerwayResponse, embedded_soccerway_schedule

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
    page.wait_for_timeout(SETTLE_MS)
    html_raw = page.content().encode("utf-8")
    feeds = embedded_soccerway_schedule(html_raw.decode("utf-8", errors="ignore"))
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
        if not SourceReader(url).allows(url):
            return []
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
