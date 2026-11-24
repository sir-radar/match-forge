"""Soccerway's independently verified project uses the shared source client format."""

from football.providers.sources.contracts import ProviderPayload
from football.providers.sources.flashscore import FlashscoreSource, _payload


class SoccerwaySource(FlashscoreSource):
    PROVIDER = "soccerway"
    BASE_URL = "https://www.soccerway.com/"
    LEAGUE_PREFIX = ""
    PROJECT_ID = 2020

    def fixtures_page(self, route: str) -> ProviderPayload:
        return self._competition_page(route, "fixtures")

    def competition_catalog(self) -> ProviderPayload:
        key = "sitemap/core.xml"
        if self._guard is not None:
            self._guard()
        response = self._transport.get_response(
            self.BASE_URL + key, timeout_seconds=30, max_bytes=8 * 1024 * 1024
        )
        return _payload(self.PROVIDER, key, response)
