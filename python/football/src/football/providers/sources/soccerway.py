"""Soccerway's independently verified project uses the shared source client format."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlencode

from football.providers.base import ProviderFetchError
from football.providers.native.flashscore import environment_bytes
from football.providers.native.reader import native_json
from football.providers.sources.contracts import ProviderPayload
from football.providers.sources.flashscore import FlashscoreSource, _payload

type DetailFeed = Literal["statistics", "events", "lineups", "summary", "player_statistics"]

DETAIL_SERVICE_URL = "https://2020.ds.lsapp.eu/pq_graphql"


@dataclass(frozen=True, slots=True)
class SoccerwayMatchDetail:
    kickoff_at: datetime
    stage: int
    teams: tuple[str, str]
    participants: tuple[str, str]
    feeds: tuple[DetailFeed, ...]


class SoccerwaySource(FlashscoreSource):
    PROVIDER = "soccerway"
    BASE_URL = "https://www.soccerway.com/"
    LEAGUE_PREFIX = ""
    PROJECT_ID = 2020

    def fixtures_page(self, route: str) -> ProviderPayload:
        return self._competition_page(route, "fixtures")

    def standings_page(self, route: str) -> ProviderPayload:
        return self._competition_page(route, "standings")

    def standings_feed(
        self, tournament_id: str, stage_id: str, page: ProviderPayload
    ) -> ProviderPayload:
        if not re.fullmatch(r"[A-Za-z0-9]+", tournament_id) or not re.fullmatch(
            r"[A-Za-z0-9]+", stage_id
        ):
            raise ValueError(
                "Soccerway standings feed requires alphanumeric tournament and stage IDs"
            )
        key = f"to_{tournament_id}_{stage_id}_1"
        signature = self.feed_signature(page)
        if self._request_guard is not None:
            self._request_guard()
        response = self._feed_transport(
            f"https://global.flashscore.ninja/{self.PROJECT_ID}/x/feed/{key}",
            {"x-fsign": signature, "Accept": "text/plain", "Referer": self.BASE_URL},
        )
        return _payload(self.PROVIDER, key, response)

    def competition_catalog(self) -> ProviderPayload:
        return self.sitemap("sitemap/core.xml")

    def sitemap_index(self) -> ProviderPayload:
        return self.sitemap("sitemap.xml")

    def sitemap(self, key: str) -> ProviderPayload:
        if self._guard is not None:
            self._guard()
        response = self._transport.get_response(
            self.BASE_URL + key, timeout_seconds=30, max_bytes=8 * 1024 * 1024
        )
        return _payload(self.PROVIDER, key, response)

    def match_detail(self, page: ProviderPayload) -> SoccerwayMatchDetail:
        self._verified_match_page(page)
        root = native_json(environment_bytes(page.raw))
        if not isinstance(root, dict):
            raise ValueError("Soccerway match page requires an object")
        participants = root.get("participantsData")
        if not isinstance(participants, dict):
            raise ValueError("Soccerway match page is missing participants")
        home, home_participant = _team_ids(participants.get("home"))
        away, away_participant = _team_ids(participants.get("away"))
        if home == away or home_participant == away_participant:
            raise ValueError("Soccerway match page has identical sides")
        kickoff, tabs = _match_feed_metadata(root.get("common_feed"))
        stage = root.get("eventStageId")
        if type(stage) is not int:
            raise ValueError("Soccerway match page is missing its native stage")
        flags = root.get("event_info")
        if not isinstance(flags, dict):
            raise ValueError("Soccerway match page is missing its resource flags")
        feeds: list[DetailFeed] = ["summary"]
        if root.get("hasLiveCentre") is True:
            feeds.append("events")
        if "ST" in tabs and flags.get("hasStats") is True:
            feeds.append("statistics")
        if "LI" in tabs:
            feeds.append("lineups")
        if "PMS" in tabs and flags.get("hasPlayerStats") is True:
            feeds.append("player_statistics")
        return SoccerwayMatchDetail(
            datetime.fromtimestamp(kickoff, UTC),
            stage,
            (home, away),
            (home_participant, away_participant),
            tuple(feeds),
        )

    def detail_resource_key(self, fixture: str, family: DetailFeed) -> str:
        match family:
            case "lineups":
                query = {"_hash": "dlie2", "eventId": fixture, "projectId": str(self.PROJECT_ID)}
            case "player_statistics":
                query = {"_hash": "epmsd", "eventId": fixture, "providerId": "null"}
            case _:
                prefix = {"statistics": "st", "events": "sui", "summary": "sur"}[family]
                return f"df_{prefix}_1_{fixture}"
        return DETAIL_SERVICE_URL + "?" + urlencode(query)

    def match_lineups(self, match_page: ProviderPayload) -> ProviderPayload:
        return self._public_match_query(match_page, "lineups")

    def player_statistics(self, match_page: ProviderPayload) -> ProviderPayload:
        return self._public_match_query(match_page, "player_statistics")

    def _public_match_query(self, page: ProviderPayload, family: DetailFeed) -> ProviderPayload:
        fixture = self._verified_match_page(page)["event_id_c"]
        root = native_json(environment_bytes(page.raw))
        if not isinstance(root, dict):
            raise ValueError("Soccerway match page requires an object")
        try:
            origin = root["config"]["app"]["fsds"]["client_urls"]["default"]
        except (KeyError, TypeError) as error:
            raise ValueError("Soccerway page has no public detail origin") from error
        if origin != DETAIL_SERVICE_URL:
            raise ValueError("Soccerway page has an unverified public detail origin")
        url = self.detail_resource_key(fixture, family)
        if self._request_guard is not None:
            self._request_guard()
        response = self._feed_transport(
            url, {"Accept": "application/json", "Referer": self.BASE_URL}
        )
        if response.status == 202:
            raise ProviderFetchError("Soccerway detail response is pending (HTTP 202)")
        return _payload(self.PROVIDER, url, response)


def _team_ids(value: object) -> tuple[str, str]:
    if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
        raise ValueError("Soccerway match page needs one explicit team per side")
    team = value[0]
    native_id = team.get("id")
    if team.get("is_team") is not True or not isinstance(native_id, str) or not native_id.isalnum():
        raise ValueError("Soccerway match page needs a native team ID")
    participant_id = team.get("eventParticipantId")
    if not isinstance(participant_id, str) or not participant_id.isalnum():
        raise ValueError("Soccerway match page needs a native event participant ID")
    return native_id, participant_id


def _match_feed_metadata(value: object) -> tuple[int, set[str]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("Soccerway match page is missing its feed metadata")
    kickoffs = [row["DC"] for row in value if "DC" in row]
    tabs = [row["DX"] for row in value if "DX" in row]
    if len(kickoffs) != 1 or type(kickoffs[0]) is not int:
        raise ValueError("Soccerway match page needs one native kickoff timestamp")
    if len(tabs) > 1 or (tabs and not isinstance(tabs[0], str)):
        raise ValueError("Soccerway match page has ambiguous resource tabs")
    return kickoffs[0], set(tabs[0].split(",")) if tabs else set()
