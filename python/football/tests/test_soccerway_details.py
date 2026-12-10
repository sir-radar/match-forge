from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID

import pytest
from football.contracts.observations import ObservationProvenance, ObservationTime
from football.contracts.observations_v2 import LineupObservationV2
from football.contracts.observations_v3 import PlayerStatisticObservationV3
from football.providers.base import HttpResponseV1
from football.providers.normalization.common import NormalizationContext, NormalizationResult
from football.providers.normalization.pipeline import normalize_resource
from football.providers.sources.contracts import ProviderPayload
from football.providers.sources.soccerway import DETAIL_SERVICE_URL, DetailFeed, SoccerwaySource

NOW = datetime(2026, 11, 26, tzinfo=UTC)
TEAMS = ("home01", "away01")
SIDES = ("homeEntry", "awayEntry")


def match_page(
    fixture: str = "match001",
    kickoff: datetime = NOW,
    teams: tuple[str, str] = TEAMS,
    *,
    origin: str = DETAIL_SERVICE_URL,
) -> ProviderPayload:
    html = {
        "event_id_c": fixture,
        "sport_id": 1,
        "eventStageId": 3,
        "common_feed": [{"DC": int(kickoff.timestamp())}, {"DX": "ST,LI,PMS"}],
        "hasLiveCentre": True,
        "event_info": {"hasStats": True, "hasPlayerStats": True},
        "participantsData": {
            side: [{"id": team, "eventParticipantId": participant, "is_team": True}]
            for side, team, participant in zip(("home", "away"), teams, SIDES, strict=True)
        },
        "config": {
            "app": {
                "project": {"id": 2020},
                "project_type": {"id": 1},
                "feed_resolver": {"default_url": "https://global.flashscore.ninja"},
                "feed_sign": "public",
                "fsds": {"client_urls": {"default": origin}},
            }
        },
    }
    return ProviderPayload(
        provider="soccerway",
        resource_key="match/" + fixture,
        acquired_at=NOW,
        raw=("<script>window.environment = " + json.dumps(html) + ";</script>").encode(),
        media_type="text/html",
    )


def lineups(away_id: str = SIDES[1]) -> dict[str, object]:
    return {
        "data": {
            "findEventById": {
                "eventStage": {"eventStage": 3},
                "eventParticipants": [
                    {
                        "id": team,
                        "type": {"side": side},
                        "lineup": {
                            "formation": {"name": "4-3-3"},
                            "groups": [
                                {"name": "Starting Lineups", "sortKey": 11, "playerIds": [player]}
                            ],
                            "players": [
                                {"id": player, "participantId": player, "listName": "Player"}
                            ],
                        },
                    }
                    for team, side, player in (
                        (SIDES[0], "HOME", "homePlayer"),
                        (away_id, "AWAY", "awayPlayer"),
                    )
                ],
            }
        }
    }


def player_statistics(*measures: tuple[str, str, str]) -> dict[str, object]:
    return {
        "data": {
            "findEventPMSById": {
                "eventCurrentStage": {"eventStageTypeForLivenessEvaluation": 3},
                "stats": {
                    "entries": [
                        {"playerId": player, "typeId": field, "rawValue": value}
                        for player, field, value in measures
                    ]
                },
            }
        }
    }


def normalize(family: DetailFeed, body: Mapping[str, object]) -> NormalizationResult:
    payload = ProviderPayload(
        provider="soccerway",
        acquired_at=NOW,
        raw=json.dumps(body).encode(),
        resource_key=SoccerwaySource().detail_resource_key("match001", family),
        media_type="application/json",
    )
    context = NormalizationContext(
        provenance=ObservationProvenance(
            "soccerway", None, UUID(int=1), UUID(int=2), payload.sha256
        ),
        time=ObservationTime(observed_at=NOW, known_at=NOW, acquired_at=NOW),
        resource_key=payload.resource_key,
        fixture_native_id="match001",
        source_team_ids=TEAMS,
        source_participant_ids=SIDES,
        source_player_teams={"homePlayer": TEAMS[0], "awayPlayer": TEAMS[1]},
    )
    resource = "match_lineups" if family == "lineups" else family
    result = normalize_resource(context, resource, payload.raw)
    assert result == normalize_resource(context, resource, payload.raw)
    return result


def test_match_page_native_scope_and_shared_request_guard() -> None:
    requests: list[str] = []
    guarded: list[bool] = []

    def fetch(url: str, headers: Mapping[str, str]) -> HttpResponseV1:
        assert headers["Accept"] == "application/json"
        assert len(guarded) == len(requests) + 1
        requests.append(url)
        return HttpResponseV1(b"{}", 200, "application/json", None, None)

    source = SoccerwaySource(feed_transport=fetch, request_guard=lambda: guarded.append(True))
    page = match_page()
    detail = source.match_detail(page)
    assert detail.teams == TEAMS and detail.participants == SIDES and detail.kickoff_at == NOW
    assert detail.feeds == ("summary", "events", "statistics", "lineups", "player_statistics")
    source.match_lineups(page)
    source.player_statistics(page)
    assert requests == [
        DETAIL_SERVICE_URL + "?_hash=dlie2&eventId=match001&projectId=2020",
        DETAIL_SERVICE_URL + "?_hash=epmsd&eventId=match001&providerId=null",
    ]
    with pytest.raises(ValueError, match="unverified public detail origin"):
        source.match_lineups(match_page(origin="https://example.org/pq_graphql"))
    assert len(requests) == len(guarded) == 2


def test_lineups_bind_roles_and_formations_to_page_participants() -> None:
    result = normalize("lineups", lineups())
    assert not result.findings
    home, away = [o for o in result.observations if isinstance(o, LineupObservationV2)]
    assert (home.team.provider_native_id, away.team.provider_native_id) == TEAMS
    assert home.formation == away.formation == "4-3-3"
    assert home.players[0].role == "STARTER"
    assert home.players[0].player.provider_native_id == "homePlayer"
    assert not normalize("lineups", lineups(away_id="otherTeam")).observations


def test_player_statistics_hold_unbound_players_and_conflicting_values() -> None:
    result = normalize(
        "player_statistics",
        player_statistics(
            ("homePlayer", "SHOTS_TOTAL", "2"),
            ("homePlayer", "SHOTS_TOTAL", "3"),
            ("homePlayer", "EXPECTED_GOALS", "0.3065"),
            ("homePlayer", "PASSES_TOTAL", "0"),
            ("awayPlayer", "PASSES_TOTAL", "18"),
            ("unknownPlayer", "GOALS", "5"),
        ),
    )
    rows = [o for o in result.observations if isinstance(o, PlayerStatisticObservationV3)]
    assert len(rows) == 2
    assert (rows[0].passes, rows[0].shots, rows[0].expected_goals) == (0, None, 0.3065)
    assert rows[1].team.provider_native_id == TEAMS[1]
    assert any(f.rule_code == "MF_NORM_PLAYER_ID_UNRESOLVED" for f in result.findings)


def test_unused_substitute_does_not_count_as_played_statistic() -> None:
    result = normalize(
        "player_statistics",
        player_statistics(
            ("homePlayer", "MATCH_MINUTES_PLAYED", "0"),
            ("homePlayer", "SHOTS_TOTAL", "0"),
        ),
    )
    assert not result.observations


def test_player_stats_redirect_to_different_event_is_held() -> None:
    body = {
        "data": {
            "findEventPMSById": {
                "eventCurrentStage": {"eventStageTypeForLivenessEvaluation": 3},
                "subscriptionSubjects": {
                    "updatePMSSubscriptionSubjects": ["/fsds/changes/epmsu/event/pms/other001"],
                },
                "stats": {
                    "entries": [{"playerId": "homePlayer", "typeId": "GOALS", "rawValue": "1"}],
                },
            },
        },
    }
    result = normalize("player_statistics", body)
    assert result.observations == ()
    assert [f.rule_code for f in result.findings] == ["MF_NORM_RESOURCE_INVALID"]


def test_canonical_coach_identity_and_backfill() -> None:
    from datetime import UTC, datetime
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product.soccerway_details import (
        backfill_soccerway_coach_observations,
        canonical_coach_id,
        normalize_coach_name,
    )

    assert normalize_coach_name("  José   Mourinho ") == "jose mourinho"
    assert canonical_coach_id("soccerway", "coach_1") != canonical_coach_id("soccerway", "coach_2")
    assert canonical_coach_id("soccerway", "  ") is None

    team_id = uuid4()
    connection = MagicMock()
    connection.execute.return_value.fetchall.return_value = [
        (
            uuid4(),
            datetime(2026, 12, 9, 15, 0, tzinfo=UTC),
            datetime(2026, 12, 9, 18, 0, tzinfo=UTC),
            uuid4(),
            "a" * 64,
            {
                "observations": [
                    {
                        "team": {"canonical_id": str(team_id)},
                        "coach": {"provider_native_id": "sw_c1", "name": "Mikel Arteta"},
                    }
                ]
            },
        )
    ]
    connection.execute.return_value.rowcount = 1
    result = backfill_soccerway_coach_observations(connection, limit=10)
    assert result == {"checked": 1, "inserted": 1}
    select_sql = connection.execute.call_args_list[0].args[0]
    assert "r.last_fetched_at" in select_sql
    assert "r.fetched_at" not in select_sql
