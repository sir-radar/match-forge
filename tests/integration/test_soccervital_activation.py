"""SoccerVital live scores and daily post-match retrieval on a disposable database.

The site is simulated from its real page shapes; API-Football's fixtures, identity,
canonical results and observation storage run against the real schema.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from football.product import provider_assessed_admission as assessed
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.provider_admission import ProviderDecisionError, provider_permission
from football.product.provider_integrity import policies
from football.product.soccervital_sync import run_post_match, run_soccervital_live
from football.providers.base import ProviderFetchError
from football.providers.soccervital import SoccervitalClient, SoccervitalRefusedError

from tests.integration.provider_control import admit_provider
from tests.integration.test_operational_recovery import (
    recovery_connection as recovery_connection,
)
from tests.integration.test_result_recovery import ApiFootballWorld

NOW = datetime.now(UTC).replace(second=0, microsecond=0)
GOAL = '<img src="/img/g.gif" alt="goal" />'
Connection = psycopg.Connection[Any]


class Site:
    """The site's match list, live page, and result and event pages by match ID."""

    def __init__(self) -> None:
        self.listed: dict[int, tuple[str, str]] = {}
        self.live: dict[int, tuple[str, str]] = {}
        self.results: dict[int, tuple[str, str]] = {}
        self.deltas: list[dict[str, str]] = []
        self.broken: set[int] = set()
        self.refuse_after: int | None = None
        self.requests: Counter[str] = Counter()

    def _table(self, matches: dict[int, tuple[str, str]]) -> str:
        rows = "".join(
            f"""<tr><td class="td35"><img class="imgscore" /></td>
                  <td colspan="5">England League {number}</td></tr>
                <tr><td class="tdcenter" id="{number}">{status}</td>
                  <td class="right">Home {number}</td>
                  <td class="center sizescore"><span id="goalsgame-{number}">{score}</span></td>
                  <td class="left">Away {number}</td></tr>"""
            for number, (status, score) in matches.items()
        )
        return f"<table>{rows}</table>"

    def fetch(self, url: str, _body: bytes | None) -> tuple[bytes, str]:
        parts = urlsplit(url)
        kind = parts.path.strip("/")
        self.requests[kind] += 1
        if self.refuse_after is not None and self.requests.total() > self.refuse_after:
            raise SoccervitalRefusedError("SoccerVital refused: HTTP 429")
        if kind == "scoresgo":
            return json.dumps(self.deltas).encode(), "application/json"
        if kind in {"livescores", "livescores/live"}:
            shown = self._table(self.live if kind.endswith("live") else self.listed)
            return shown.encode(), "text/html"
        number = int(parse_qs(parts.query)["static_id"][0])
        if number in self.broken:
            raise ProviderFetchError("SoccerVital fetch failed: HTTP 500")
        if kind == "loadresultnew.php":
            status, score = self.results[number]
            page = f'<div class="resultitle">{score}</div><div class="timeresult">{status}</div>'
            return page.encode(), "text/html"
        assert parse_qs(parts.query)["team"] == [str(number * 10)], "the home side decides sides"
        row = f"<tr><td>{number % 90 + 1}´</td><td>{GOAL} Scorer</td><td></td></tr>"
        return f"<table>{row}</table>".encode(), "text/html"


class World:
    def __init__(
        self,
        connection: Connection,
        path: Path,
        patch: pytest.MonkeyPatch,
        kickoffs: dict[int, Any],
    ) -> None:
        self.c = connection
        self.api = ApiFootballWorld(
            connection, path, patch, {n: (kickoff, "NS") for n, kickoff in kickoffs.items()}
        )
        self.site = Site()
        self.client = SoccervitalClient(self.site.fetch)
        self.sync = OperationalProviderSync(
            connection, path, provider_code="soccervital", minimum_interval_seconds=0
        )
        # Registered by migration as a new provider; admitted as the owner decided.
        admit_provider(connection, "soccervital")
        connection.commit()
        # Each match was listed with its kickoff before it started, as the site shows it.
        self.site.listed = {
            n: (k.strftime("%H:%M"), "-") for n, k in kickoffs.items() if k.date() == NOW.date()
        }
        for number, kickoff in kickoffs.items():
            self.observe_listed(number, kickoff)

    def observe_listed(self, number: int, kickoff: datetime) -> None:
        self.c.execute(
            """INSERT INTO football.product_provider_fixture_observations
               SELECT (jsonb_populate_record(o, jsonb_build_object(
                   'observation_id', gen_random_uuid(), 'provider_code', 'soccervital',
                   'canonical_fixture_id', NULL, 'provider_competition_id', 'England League',
                   'semantic_sha256', encode(sha256(convert_to(%s::text, 'UTF8')), 'hex'),
                   'observed_at', %s::timestamptz, 'last_fetched_at', %s::timestamptz))).*
               FROM football.product_provider_fixture_observations o
               WHERE provider_code='api_football' AND provider_match_id=%s""",
            (number, kickoff - timedelta(hours=2), kickoff - timedelta(hours=2), str(number)),
        )
        self.c.commit()

    def canonical(self, number: int) -> tuple[Any, ...]:
        row = self.c.execute(
            """SELECT status,home_score,away_score FROM football.product_fixtures
               WHERE fixture_id=%s""",
            (self.api.fixture(number),),
        ).fetchone()
        self.c.commit()
        assert row is not None
        return tuple(row)

    def count(self, table: str, where: str = "true") -> int:
        row = self.c.execute(f"SELECT count(*) FROM football.{table} WHERE {where}").fetchone()  # noqa: S608
        self.c.commit()
        assert row is not None
        return int(row[0])

    def post_match(self) -> dict[str, Any]:
        return run_post_match(self.sync, self.client)


def test_live_scores_update_the_existing_fixture_and_departed_matches_get_their_final(
    recovery_connection: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = NOW - timedelta(minutes=70)
    world = World(recovery_connection, tmp_path, monkeypatch, {701: kickoff, 702: kickoff})
    fixtures = world.count("product_fixtures")
    world.site.live = {701: ("61 ´", "1 - 0"), 702: ("60 ´", "0 - 0")}
    first = run_soccervital_live(world.sync, world.client)
    assert first["live_matches"] == 2
    # The score-change feed wraps the clock in markup; an unreadable value changes nothing.
    clock = '<span class="red">62</span><span class="islive">´</span>'
    world.site.deltas = [
        {"fixture_id": "701", "value": clock, "goalsgame": "1 - 0"},
        {"fixture_id": "702", "value": "<b>new wording</b>", "goalsgame": "0 - 0"},
    ]
    merged = run_soccervital_live(world.sync, world.client)
    assert merged["live_matches"] == 2 and not merged["deferred_reasons"]
    world.site.deltas = []
    assert world.canonical(701) == ("LIVE", 1, 0)

    # 701 left the live page: its own result page decides, never an assumption.
    world.site.live = {702: ("75 ´", "0 - 1")}
    world.site.results = {701: ("FT", "2 - 0")}
    second = run_soccervital_live(world.sync, world.client)
    assert second["finals_recorded"] == 1
    assert world.canonical(701) == ("FINISHED", 2, 0)
    assert world.canonical(702) == ("LIVE", 0, 1)
    assert world.count("product_fixtures") == fixtures
    # The day's full list is read once, not on every poll.
    assert world.site.requests["livescores"] == 1
    world.site.live = {702: ("new wording", "0 - 1")}
    with pytest.raises(ProviderFetchError, match="no status"):
        run_soccervital_live(world.sync, world.client)
    assert (
        world.count(
            "match_provider_mappings m JOIN football.providers p ON p.id=m.provider_id",
            "p.code='soccervital' AND m.valid_to IS NULL",
        )
        == 2
    )


def test_post_match_crosses_midnight_isolates_failures_and_repeats_without_duplicates(
    recovery_connection: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    midnight = NOW.replace(hour=0, minute=0)
    before = midnight - timedelta(hours=2, minutes=5)  # ended just before midnight
    across = midnight - timedelta(minutes=30)  # kicked off before, ended after midnight
    older = midnight - timedelta(days=3)
    world = World(
        recovery_connection,
        tmp_path,
        monkeypatch,
        {711: before, 712: across, 713: older, 714: before},
    )
    if NOW - across < timedelta(minutes=105):
        pytest.skip("the match that crosses midnight has not ended yet")
    world.site.listed = {719: ("23:59", "-")}
    world.site.results = {
        711: ("FT", "1 - 1"),
        712: ("FT", "3 - 2"),
        713: ("AET", "2 - 1"),
        714: ("FT", "0 - 0"),
    }
    world.site.broken = {714}
    fixtures = world.count("product_fixtures")
    first = world.post_match()
    assert first["matches_processed"] == 3 and first["matches_failed"] == 1
    assert first["matches_discovered"] == 4 and first["backlog"] == 1
    assert first["competitions_failed"] and first["failed"] == 0
    assert world.canonical(711) == ("FINISHED", 1, 1)
    assert world.canonical(712) == ("FINISHED", 3, 2)
    assert world.canonical(714)[0] != "FINISHED"

    events = "product_provider_resource_observations"
    stored = world.count(events, "provider_code='soccervital'")
    observations = world.count(
        "product_provider_fixture_observations", "provider_code='soccervital'"
    )
    assert stored == 6  # raw and normalized events of three matches

    # The next run resumes with the failed match only.
    world.site.broken = set()
    world.site.requests.clear()
    second = world.post_match()
    assert second["matches_discovered"] == 1 and second["backlog"] == 0
    assert world.site.requests["loadresultnew.php"] == 1
    assert world.canonical(714) == ("FINISHED", 0, 0)
    third = world.post_match()
    assert third["matches_discovered"] == 0
    assert world.count(events, "provider_code='soccervital'") == stored + 2
    assert (
        world.count("product_provider_fixture_observations", "provider_code='soccervital'")
        == observations + 1
    )
    assert world.count("product_fixtures") == fixtures


def test_an_interrupted_run_resumes_and_a_refusal_stops_it(
    recovery_connection: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = NOW - timedelta(hours=5)
    world = World(
        recovery_connection, tmp_path, monkeypatch, dict.fromkeys((721, 722, 723), kickoff)
    )
    world.site.results = dict.fromkeys((721, 722, 723), ("FT", "1 - 0"))
    # One list, then a result and events page per match: refused inside the second match.
    world.site.refuse_after = 4
    world.site.listed = {729: ("23:59", "-")}
    first = world.post_match()
    assert first["stopped"] == "ACCESS_REFUSED" and first["failed"] >= 1
    assert first["status"] == "COMPLETED_WITH_ERRORS" and "refused" in first["issue"]
    assert first["matches_processed"] == 1
    world.site.refuse_after = None
    second = world.post_match()
    assert second["stopped"] is None and second["matches_discovered"] == 2
    assert second["backlog"] == 0
    for number in (721, 722, 723):
        assert world.canonical(number) == ("FINISHED", 1, 0)
        rows = world.count(
            "product_provider_fixture_observations",
            f"provider_code='soccervital' AND provider_match_id='{number}'"
            " AND canonical_status='FINISHED'",
        )
        assert rows == 1


def test_a_match_the_feed_origin_does_not_confirm_stays_unbound(
    recovery_connection: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = NOW - timedelta(hours=4)
    world = World(recovery_connection, tmp_path, monkeypatch, {731: kickoff})
    world.c.execute(
        """UPDATE football.product_provider_fixture_observations
              SET provider_home_team_name='Another Club'
            WHERE provider_code='soccervital'"""
    )
    world.c.commit()
    world.site.results = {731: ("FT", "4 - 4")}
    world.site.listed = {739: ("23:59", "-")}
    before = world.canonical(731), world.count("product_fixtures")
    world.post_match()
    assert (world.canonical(731), world.count("product_fixtures")) == before


def test_a_final_live_polling_stored_wrong_is_corrected_by_the_nightly_run(
    recovery_connection: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(recovery_connection, tmp_path, monkeypatch, {741: NOW - timedelta(hours=7)})
    world.site.listed = {749: ("23:59", "-")}
    world.site.results = {741: ("FT", "0 - 0")}
    world.post_match()
    world.c.execute(
        """UPDATE football.product_provider_fixture_observations
              SET observed_at = observed_at - interval '4 hours',
                  last_fetched_at = last_fetched_at - interval '4 hours'
            WHERE provider_code='soccervital'"""
    )
    world.c.commit()
    world.site.results = {741: ("FT", "0 - 1")}
    assert world.post_match()["matches_processed"] == 1
    assert world.canonical(741) == ("FINISHED", 0, 1)


def test_the_admission_operation_admits_only_on_a_clean_assessment(
    recovery_connection: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = recovery_connection
    numbers = range(8000, 8101)
    kickoff = NOW - timedelta(days=1)
    ApiFootballWorld(c, tmp_path, monkeypatch, {n: (kickoff, "NS") for n in numbers})
    admit_provider(c, "soccerway")
    copy = """INSERT INTO football.product_provider_fixture_observations
              SELECT (jsonb_populate_record(o, jsonb_build_object(
                  'observation_id', gen_random_uuid(), 'provider_code', %(code)s::text,
                  'semantic_sha256', encode(sha256(convert_to(
                      %(code)s::text || o.provider_match_id, 'UTF8')), 'hex'),
                  'canonical_fixture_id', CASE WHEN %(code)s::text = 'soccerway'
                      THEN o.canonical_fixture_id END,
                  'canonical_status', 'FINISHED', 'home_score', 1, 'away_score', 0,
                  'result_score_basis', 'REGULATION_90',
                  'observed_at', %(at)s::timestamptz, 'last_fetched_at', %(at)s::timestamptz))).*
              FROM football.product_provider_fixture_observations o
              WHERE provider_code = 'api_football'"""
    for code in ("soccervital", "soccerway"):
        c.execute(copy, {"code": code, "at": kickoff + timedelta(hours=3)})
    wrong = "UPDATE football.product_provider_fixture_observations SET home_score = %s"
    wrong += " WHERE provider_code = 'soccervital' AND provider_match_id = '8000'"
    c.execute(wrong, (2,))
    policy = policies.load_policy(Path(policies.POLICY_V1))
    policies.register(c, policy)
    c.commit()
    manifest = {
        "provider": "soccervital",
        "owner_decision": "test owner decision",
        "reason": "test admission",
        "canonical_level": "FULL",
        "model_input_level": "FULL",
    }
    operation = "admit-soccervital"
    held = assessed.admit(c, manifest, policy, operation)
    assert (held["findings"], held["records"], held["decision_id"]) == (1, ["8000"], None)
    assert assessed.state(c, "soccervital", operation) == "NEW"
    assert provider_permission(c, "soccervital", "CANONICAL").level == "STAGING_ONLY"

    c.execute(wrong, (1,))
    c.commit()
    admitted = assessed.admit(c, manifest, policy, operation)
    assert admitted["findings"] == 0 and admitted["decision_id"]
    assert provider_permission(c, "soccervital", "CANONICAL").level == "FULL"
    assert provider_permission(c, "soccervital", "MODEL_INPUT").level == "FULL"
    assert assessed.state(c, "soccervital", operation) == "ADMITTED"
    # Another operation never repeats or overrides a decision made since registration.
    assert assessed.state(c, "soccervital", "another-operation") == "DECIDED"


def test_too_few_verified_finals_admit_nothing(
    recovery_connection: Connection, tmp_path: Path
) -> None:
    c = recovery_connection
    policy = policies.load_policy(Path(policies.POLICY_V1))
    policies.register(c, policy)
    c.commit()
    manifest = {
        "provider": "soccervital",
        "owner_decision": "test owner decision",
        "reason": "test admission",
        "canonical_level": "FULL",
        "model_input_level": "FULL",
    }
    with pytest.raises(ProviderDecisionError):
        assessed.admit(c, manifest, policy, "admit-soccervital")
    assert assessed.state(c, "soccervital", "admit-soccervital") == "NEW"
