"""Idempotent operational fixture sync for FotMob and PitchAPI."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from football.product.operational_details import OperationalDetailMixin
from football.product.operational_reviewed import OperationalReviewedMappingMixin
from football.product.operational_support import FixtureObservation
from football.product.pitchapi_live import (
    DEFAULT_FALLBACK_AFTER,
    DEFAULT_LIVE_MAX_MATCHES,
    PitchApiLivePollMixin,
)

__all__ = ["FixtureObservation", "OperationalProviderSync"]
from football.providers.fotmob import (
    FotmobClient,
    normalize_daily_matches,
)
from football.providers.pitchapi import (
    PitchApiClient,
    normalize_pitchapi_matches,
)


class OperationalProviderSync(
    PitchApiLivePollMixin, OperationalReviewedMappingMixin, OperationalDetailMixin
):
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
