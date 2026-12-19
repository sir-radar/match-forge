"""Idempotent operational fixture sync for FotMob, PitchAPI and republished feeds."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from football.product.operational_details import OperationalDetailMixin
from football.product.operational_reviewed import OperationalReviewedMappingMixin
from football.product.operational_store import relink_provider_resource_observations
from football.product.operational_support import FixtureObservation
from football.product.pitchapi_live import (
    DEFAULT_FALLBACK_AFTER,
    DEFAULT_LIVE_MAX_MATCHES,
    PitchApiLivePollMixin,
)
from football.product.provider_admission import provider_permission
from football.product.shared_feed_identity import FEED_ORIGIN, origin_fixture

__all__ = ["FixtureObservation", "OperationalProviderSync"]
from football.providers.fotmob import (
    FotmobClient,
    normalize_daily_matches,
)
from football.providers.pitchapi import (
    PitchApiClient,
    normalize_pitchapi_matches,
)
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks


class OperationalProviderSync(
    PitchApiLivePollMixin, OperationalReviewedMappingMixin, OperationalDetailMixin
):
    def _resolve_fixture(
        self, row: FixtureObservation, snapshot_id: UUID | None = None
    ) -> UUID | None:
        if self.provider_code in FEED_ORIGIN:
            return self._resolve_republished_fixture(row, snapshot_id)
        return super()._resolve_fixture(row, snapshot_id)

    def _resolve_republished_fixture(
        self, row: FixtureObservation, snapshot_id: UUID | None
    ) -> UUID | None:
        """Bind a republished feed's match to the fixture its origin provider serves."""
        origin = FEED_ORIGIN[self.provider_code]
        fixture_id, reason = origin_fixture(self.connection, origin, row, self.kickoff_tolerance)
        if fixture_id is None or snapshot_id is None:
            return fixture_id
        if not provider_permission(self.connection, self.provider_code, "CANONICAL").allows("FULL"):
            return None  # Staging only: keep the observation, bind nothing.
        if self.score_only:
            has_mapping = self.connection.execute(
                """SELECT 1 FROM football.match_provider_mappings m
                    JOIN football.providers p ON p.id = m.provider_id AND p.code = %s
                    WHERE m.provider_match_id = %s AND m.valid_to IS NULL LIMIT 1""",
                (self.provider_code, row.provider_match_id),
            ).fetchone()
            if has_mapping is None:
                self.missing_mappings_detected.append(
                    {
                        "provider": self.provider_code,
                        "provider_match_id": row.provider_match_id,
                        "fixture_id": str(fixture_id),
                        "reason": "feed_origin_missing_mapping",
                    }
                )
            return fixture_id
        provider: Any = self.connection.execute(
            "SELECT id FROM football.providers WHERE code = %s", (self.provider_code,)
        ).fetchone()
        provider_id = provider[0]
        bound = self.connection.execute(
            """SELECT match_id FROM football.match_provider_mappings
                WHERE provider_id = %s AND provider_match_id = %s AND valid_to IS NULL""",
            (provider_id, row.provider_match_id),
        ).fetchone()
        if bound is not None and bound[0] == fixture_id:
            relink_provider_resource_observations(
                self.connection,
                self.provider_code,
                row.provider_match_id,
                fixture_id,
                datetime.now(UTC),
                only_unlinked=True,
            )
            return fixture_id
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        fixture_id, reason = origin_fixture(self.connection, origin, row, self.kickoff_tolerance)
        if fixture_id is None:
            return None
        bound = self.connection.execute(
            """SELECT match_id FROM football.match_provider_mappings
                WHERE provider_id = %s AND provider_match_id = %s AND valid_to IS NULL""",
            (provider_id, row.provider_match_id),
        ).fetchone()
        if bound is not None and bound[0] == fixture_id:
            relink_provider_resource_observations(
                self.connection,
                self.provider_code,
                row.provider_match_id,
                fixture_id,
                datetime.now(UTC),
                only_unlinked=True,
            )
            return fixture_id
        now = datetime.now(UTC)
        if bound is not None:
            # The origin's accepted mapping moved, for example after a duplicate was resolved.
            self.connection.execute(
                """UPDATE football.match_provider_mappings SET valid_to = %s
                    WHERE provider_id = %s AND provider_match_id = %s AND valid_to IS NULL""",
                (now, provider_id, row.provider_match_id),
            )
        self.connection.execute(
            """INSERT INTO football.match_provider_mappings (
                   match_id, provider_id, provider_match_id, valid_from, first_seen_at,
                   last_seen_at, mapping_method, mapping_confidence, source_snapshot_id)
               VALUES (%s, %s, %s, %s, %s, %s, 'explicit_crosswalk', 1, %s)""",
            (fixture_id, provider_id, row.provider_match_id, now, now, now, snapshot_id),
        )
        relink_provider_resource_observations(
            self.connection,
            self.provider_code,
            row.provider_match_id,
            fixture_id,
            now,
        )
        self._record_mapping_decision(
            row,
            snapshot_id,
            fixture_id,
            "AUTO_ACCEPTED",
            reason,
            {"rule": "REPUBLISHED_FEED_NATIVE_ID", "origin_provider": origin},
        )
        return fixture_id

    def sync_fotmob(
        self,
        client: FotmobClient,
        from_date: date,
        through_date: date,
        *,
        details_limit: int = 10,
        live_details_limit: int = 10,
        competition_id: str | None = None,
    ) -> dict[str, object]:
        # Local import: provider_history_scopes imports this module.
        from football.product.provider_history_scopes import RetainedLeaguePages

        pages = RetainedLeaguePages(self)
        client.attach_page_cache(pages)
        try:
            if client._access_approved and pages.load_sitemap_leagues() is None:
                try:
                    discovered = client.discover_sitemap_leagues()
                    if discovered:
                        pages.store_sitemap_leagues(discovered)
                except Exception:
                    pass
            result = self._fotmob_dates(
                client, from_date, through_date, details_limit, live_details_limit, competition_id
            )
        finally:
            client.attach_page_cache(None)
        # Which method served this run, and why the API was skipped, for Admin/PIC.
        result["acquisition"] = client.acquisition.to_dict()
        return result

    def _fotmob_dates(
        self,
        client: FotmobClient,
        from_date: date,
        through_date: date,
        details_limit: int,
        live_details_limit: int,
        competition_id: str | None,
    ) -> dict[str, object]:
        if through_date >= from_date and (through_date - from_date).days <= 366:
            today = datetime.now(UTC).date()
            all_days = [
                through_date - timedelta(days=offset)
                for offset in range((through_date - from_date).days + 1)
            ]
            priority = [today, today - timedelta(days=1), today + timedelta(days=1)]
            ordered_days = [d for d in priority if d in all_days] + [
                d for d in all_days if d not in priority
            ]
            client.prefetch_web_leagues(ordered_days)
        return self._sync_dates(
            from_date,
            through_date,
            fetch=client.matches_by_date,
            normalize=normalize_daily_matches,
            detail=lambda item: self._fotmob_details(client, item),
            details_limit=details_limit,
            live_details_limit=live_details_limit,
            competition_id=competition_id,
        )

    def sync_pitchapi(
        self,
        client: PitchApiClient,
        from_date: date,
        through_date: date,
        *,
        details_limit: int = 10,
        live_details_limit: int = 10,
        competition_id: str | None = None,
        live_client: PitchApiClient | None = None,
        live_enabled: bool = False,
        live_max_matches: int = DEFAULT_LIVE_MAX_MATCHES,
        live_mode: str = "fallback",
        live_fallback_after: timedelta = DEFAULT_FALLBACK_AFTER,
    ) -> dict[str, object]:
        """Listings, then live snapshots for qualified in-play bindings when enabled.

        ``live_client`` should not retry: each live request counts against the
        per-key allowance. Without one, ``client`` is used.
        """
        return self._sync_dates(
            from_date,
            through_date,
            fetch=lambda day: client.matches_by_date(day, status="all"),
            live_poll=lambda: self.poll_pitchapi_live(
                live_client or client,
                datetime.now(UTC),
                enabled=live_enabled and competition_id is None,
                max_matches=live_max_matches,
                mode=live_mode,
                fallback_after=live_fallback_after,
            ),
            normalize=normalize_pitchapi_matches,
            detail=lambda item: self._pitchapi_details(client, item),
            details_limit=details_limit,
            live_details_limit=live_details_limit,
            competition_id=competition_id,
        )
