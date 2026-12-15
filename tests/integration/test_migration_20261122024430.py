"""Official result precedence (G2, #376): recovery, correction, holds and replay.

Fixtures come from the operational and external-prediction suites, so the real
triggers for history decisions, disputes, quarantine, review cases and
settlement revisions run.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import official_sources as registry
from football.product import result_review
from football.product.external_prediction_recovery import settle_pending_predictions
from football.product.external_source_http import Page
from football.product.official_results import team_names
from psycopg import Connection

from tests.integration.test_external_prediction_recovery import report_database, settle
from tests.integration.test_live_context import FIXTURE, KICKOFF, OBSERVED, PROVIDER, SNAPSHOT
from tests.integration.test_operational_provider_sync import (
    _finished_with_history,
    api_football_verified_fixture,
    connection,
    seed_reviewed_operational_fixture,
)
from tests.integration.test_public_reports import PREDICTION

__all__ = ["connection", "report_database"]

OPERATIONAL_KICKOFF = datetime(2026, 10, 9, 18, tzinfo=UTC)


@pytest.fixture
def writes_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        registry, "canonical_writes", lambda: {"status": "ALLOWED", "reason": "test"}
    )


def _scope(connection: Connection[Any], fixture_id: UUID, *, code: str = "example_fa") -> None:
    competition = connection.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s", (fixture_id,)
    ).fetchone()
    assert competition is not None
    connection.execute(
        """INSERT INTO football.official_source_publishers
           (publisher_code,publisher_name,region,website,canonical_domain,origin)
           VALUES (%s,'Example FA','EUROPE','https://example-fa.org/','example-fa.org','ADMIN')""",
        (code,),
    )
    connection.execute(
        """INSERT INTO football.official_source_scopes
           (publisher_code,scope_code,name,url,status,reason_code,reason,evidence_urls,origin,
            adapter,source_competition_code,score_basis,competition_id,schedule_interval_hours)
           VALUES (%s,'league','Example League','https://example-fa.org/results.json','ENABLED',
                   'AUTO_ADMITTED','Admitted','{https://example-fa.org/about}','ADMIN',
                   'STRUCTURED_MATCH_DATA','X1','REGULATION_90',%s,24)""",
        (code, competition[0]),
    )


def _feed(*rows: tuple[datetime, str, str, int, int], omit_native: bool = False) -> bytes:
    return json.dumps(
        [
            {
                **({} if omit_native else {"id": str(index)}),
                "kickoff": kickoff.isoformat(),
                "homeTeam": home,
                "awayTeam": away,
                "status": "FINISHED",
                "score": {"regular": {"home": h, "away": a}},
            }
            for index, (kickoff, home, away, h, a) in enumerate(rows, start=1)
        ]
    ).encode()


def _reader(raw: bytes) -> Callable[[str], Callable[[str], Page]]:
    return lambda _base: lambda url: Page(url, "application/json", raw.decode(), len(raw), 1, raw)


def _sync(connection: Connection[Any], tmp_path: Path, raw: bytes) -> dict[str, Any]:
    return registry.sync_scope(
        connection,
        "example_fa",
        "league",
        tmp_path,
        run_id=None,
        scheduled=True,
        reader=_reader(raw),
    )


def _state(connection: Connection[Any], fixture_id: UUID) -> tuple[Any, ...]:
    row = connection.execute(
        """SELECT f.status, f.home_score, f.away_score, h.home_goals, h.away_goals,
                  h.source_provider_code,
                  (SELECT count(*) FROM football.official_result_applications a
                    WHERE a.fixture_id=f.fixture_id)
             FROM football.product_fixtures f
             LEFT JOIN football.product_team_match_history h USING (fixture_id)
            WHERE f.fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def _outcomes(connection: Connection[Any]) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT outcome FROM football.official_result_decisions "
            "ORDER BY decided_at, decision_id"
        )
    ]


def test_official_womens_scope_finds_secondary_teams_with_w_suffix(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _, fixture_id, _, _ = _finished_with_history(connection, tmp_path)
    fixture = connection.execute(
        "SELECT home_team_id,competition_id FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone()
    assert fixture is not None
    home, competition = fixture
    connection.execute(
        "UPDATE football.product_teams SET name='Example City W' WHERE team_id=%s", (home,)
    )
    women = team_names(connection, competition, gender="WOMEN")
    assert women["example city w"] == women["example city"] == {home}
    assert "example city" not in team_names(connection, competition, gender="MEN")
    assert "example city" not in team_names(connection, competition, gender=None)


@pytest.mark.parametrize(
    ("newer_id", "newer_status", "expected"),
    [
        ("2", "FINISHED", (3, 1)),
        ("1", "FINISHED", (0, 0)),
        ("1", "CANCELLED", (2, 1)),
    ],
)
def test_reparse_reconciles_disjoint_windows_without_replaying_superseded_finals(
    connection: Connection[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    newer_id: str,
    newer_status: str,
    expected: tuple[int, int],
) -> None:
    _, fixture_id, _, _ = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    monkeypatch.setattr(registry, "canonical_writes", lambda: {"status": "GATED", "reason": "test"})
    _sync(
        connection,
        tmp_path,
        _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1)),
    )
    newer = json.loads(_feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 0, 0)))
    newer[0]["id"] = newer_id
    newer[0]["status"] = newer_status
    if newer_id == "2":
        newer[0]["kickoff"] = (OPERATIONAL_KICKOFF + timedelta(days=7)).isoformat()
    _sync(connection, tmp_path, json.dumps(newer).encode())
    assert _state(connection, fixture_id)[1:3] == (2, 1)

    monkeypatch.setattr(
        registry, "canonical_writes", lambda: {"status": "ALLOWED", "reason": "test"}
    )
    first = registry.reparse_scope(connection, "example_fa", "league", tmp_path, run_id=None)
    again = registry.reparse_scope(connection, "example_fa", "league", tmp_path, run_id=None)
    assert first["snapshots"] == 2
    assert first["official_results"]["applied"] == int(newer_status == "FINISHED")
    assert again["official_results"]["applied"] == 0
    assert _state(connection, fixture_id)[1:3] == expected


def test_official_revision_corrects_history_and_stale_secondaries_cannot_reverse_it(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    sync, fixture_id, snapshot_id, finished = _finished_with_history(connection, tmp_path)
    assert _state(connection, fixture_id) == ("FINISHED", 2, 1, 2, 1, "pitchapi", 0)
    decisions_before = connection.execute(
        "SELECT count(*) FROM football.product_match_history_decisions WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone()
    before = connection.execute("SELECT clock_timestamp()").fetchone()
    assert decisions_before is not None and before is not None
    _scope(connection, fixture_id)
    official = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1))

    summary = _sync(connection, tmp_path, official)
    assert summary["official_results"]["outcomes"] == {"CORRECT": 1}
    assert summary["official_results"]["applied"] == 1
    assert _state(connection, fixture_id) == ("FINISHED", 3, 1, 3, 1, "official_example_fa", 1)
    # History triggers appended decisions, so a read as of earlier keeps 2-1.
    after = connection.execute(
        "SELECT count(*) FROM football.product_match_history_decisions WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone()
    assert after is not None and after[0] > decisions_before[0]

    # Replaying the same official revision decides CONFIRMED once and applies nothing.
    for _ in range(2):
        _sync(connection, tmp_path, official)
    assert _outcomes(connection) == ["CORRECT", "CONFIRMED"]
    assert _state(connection, fixture_id)[-1] == 1

    # A newer secondary final with the old score never restores it.
    stale = replace(
        finished,
        observed_at=finished.observed_at + timedelta(days=2),
        source_updated_at=finished.observed_at + timedelta(days=2),
    )
    sync._store_observation(stale, snapshot_id, fixture_id)
    sync._update_canonical_fixture(stale, fixture_id, snapshot_id)
    connection.execute(
        "UPDATE football.product_fixtures SET home_score=2, away_score=1, "
        "updated_at=clock_timestamp() WHERE fixture_id=%s",
        (fixture_id,),
    )
    connection.execute(
        "UPDATE football.product_team_match_history SET home_goals=2, away_goals=1, "
        "source_provider_code='pitchapi' WHERE fixture_id=%s",
        (fixture_id,),
    )
    assert _state(connection, fixture_id) == ("FINISHED", 3, 1, 3, 1, "official_example_fa", 1)
    refusals = connection.execute(
        "SELECT target FROM football.official_result_refusals WHERE fixture_id=%s ORDER BY 1",
        (fixture_id,),
    ).fetchall()
    assert [row[0] for row in refusals] == ["FIXTURE", "HISTORY"]
    # Secondary disagreement with the official result in force is not a dispute.
    assert connection.execute(
        "SELECT count(*) FROM football.product_result_disputes WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == (0,)
    assert connection.execute(
        """SELECT count(*) FROM football.product_result_quarantines
            WHERE fixture_id=%s AND released_at IS NULL""",
        (fixture_id,),
    ).fetchone() == (0,)


def test_official_final_recovers_a_missing_result(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _sync_object, fixture_id, *_rest = seed_reviewed_operational_fixture(connection, tmp_path)
    # A live 1-0 that never received its final.
    assert _state(connection, fixture_id)[0] == "LIVE"
    _scope(connection, fixture_id)
    summary = _sync(
        connection,
        tmp_path,
        _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 1, 0)),
    )
    assert summary["official_results"]["outcomes"] == {"RECOVER": 1}
    status, home, away, history_home, history_away, provider, applied = _state(
        connection, fixture_id
    )
    assert (status, home, away, applied) == ("FINISHED", 1, 0, 1)
    assert (history_home, history_away, provider) == (1, 0, "official_example_fa")
    observation = connection.execute(
        """SELECT provider_status, result_score_basis
             FROM football.product_provider_fixture_observations
            WHERE canonical_fixture_id=%s AND provider_code='official_example_fa'""",
        (fixture_id,),
    ).fetchall()
    assert observation == [("OFFICIAL_FINAL", "REGULATION_90")]


def test_gated_holds_and_unknown_teams_never_change_canonical_results(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync_object, fixture_id, *_rest = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    official = _feed(
        (OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1),
        (OPERATIONAL_KICKOFF, "Somebody", "Operational Away", 0, 0),
    )
    planned = _sync(connection, tmp_path, official)
    assert planned["official_results"]["canonical_writes"] == "PLANNED"
    assert planned["official_results"]["outcomes"] == {"CORRECT": 1, "UNMATCHED": 1}
    assert _state(connection, fixture_id) == ("FINISHED", 2, 1, 2, 1, "pitchapi", 0)

    # Independent disputed evidence holds the fixture until a reviewer decides it.
    result_review.register(
        connection,
        fixture_id,
        {
            "summary": "A tribunal decision is pending.",
            "conflict": "APPEAL_PENDING",
            "claims": [
                {
                    "claim_id": "tribunal",
                    "source": "Disciplinary committee",
                    "authority": "OFFICIAL",
                    "home": 0,
                    "away": 3,
                    "score_basis": "AWARDED",
                    "finality": "UNDER_APPEAL",
                    "citations": [{"url": "https://example-fa.org/decisions/1"}],
                }
            ],
        },
        "agent:g1-audit",
    )
    monkeypatch.setattr(
        registry, "canonical_writes", lambda: {"status": "ALLOWED", "reason": "test"}
    )
    held = _sync(connection, tmp_path, official)
    assert held["official_results"]["outcomes"] == {"HELD": 1, "UNMATCHED": 1}
    assert held["official_results"]["applied"] == 0
    assert _state(connection, fixture_id) == ("FINISHED", 2, 1, 2, 1, "pitchapi", 0)
    # The official result joined the case as evidence for the reviewer.
    assert connection.execute(
        """SELECT count(*) FROM football.product_result_review_revisions r
             JOIN football.product_result_review_cases c USING (case_id)
            WHERE c.fixture_id=%s AND r.submitted_by='agent:official-results'""",
        (fixture_id,),
    ).fetchone() == (1,)


def test_verified_registered_final_is_applied_without_admin_approval(
    report_database: str, tmp_path: Path, writes_allowed: None
) -> None:
    official = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1))
    evidence = {
        "summary": "Organizer result differs from the served secondary score.",
        "conflict": "OFFICIAL_RECORD_CONFLICT",
        "claims": [
            {
                "claim_id": "organizer",
                "source": "Example FA",
                "authority": "OFFICIAL",
                "home": 3,
                "away": 1,
                "score_basis": "REGULATION_90",
                "finality": "FINAL",
                "citations": [{"url": "https://example-fa.org/results.json", "sha256": "f" * 64}],
            }
        ],
    }
    with psycopg.connect(report_database, autocommit=True) as connection:
        with connection.transaction():
            _sync_object, fixture_id, *_rest = _finished_with_history(connection, tmp_path)
            _scope(connection, fixture_id)
            result_review.register(connection, fixture_id, evidence, "agent:g1-audit")
        held = _sync(connection, tmp_path, official)
        assert held["official_results"]["outcomes"] == {"HELD": 1}
        assert _state(connection, fixture_id)[-1] == 0

        evidence["claims"][0]["citations"][0]["sha256"] = hashlib.sha256(official).hexdigest()
        result_review.register(connection, fixture_id, evidence, "agent:g1-audit")

        barrier = Barrier(2)

        def reconcile() -> dict[str, Any]:
            with psycopg.connect(report_database, autocommit=True) as worker:
                barrier.wait(timeout=10)
                return registry.reconcile_results(
                    worker,
                    "example_fa",
                    "league",
                    tmp_path,
                    snapshot_id=held["snapshot_id"],
                    target=(fixture_id, "1"),
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(reconcile) for _ in range(2)]
            reports = [future.result(timeout=30) for future in futures]
        assert sorted(report["applied"] for report in reports) == [0, 1]
        assert _state(connection, fixture_id) == ("FINISHED", 3, 1, 3, 1, "official_example_fa", 1)
        case = result_review.detail(connection, f"result_review:{fixture_id}")
        assert case["status"] == "RESOLVED_VERIFIED"
        assert case["state"]["decision_actor"] == "agent:official-results"
        assert connection.execute(
            "SELECT count(*) FROM football.resolution_review_events WHERE case_key=%s",
            (case["case_key"],),
        ).fetchone() == (1,)


def test_canary_can_write_only_its_authorized_fixture_after_g1_acceptance(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync_object, fixture_id, *_rest = seed_reviewed_operational_fixture(connection, tmp_path)
    _scope(connection, fixture_id)
    official = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 1, 0))
    snapshot_id = _sync(connection, tmp_path, official)["snapshot_id"]
    path = tmp_path / "status.json"
    monkeypatch.setattr(registry, "STATUS_PATH", path)
    federation = {
        "gate_g1": "IN_PROGRESS",
        "gate_g2": "CANARY",
        "g2_canaries": [
            {
                "publisher": "example_fa",
                "scope": "league",
                "snapshot_id": snapshot_id,
                "fixture_id": str(fixture_id),
                "native_id": "1",
            }
        ],
    }

    def replay() -> dict[str, Any]:
        path.write_text(json.dumps({"official_source_federation": federation}))
        return registry.reconcile_results(
            connection,
            "example_fa",
            "league",
            tmp_path,
            snapshot_id=snapshot_id,
            target=(fixture_id, "1"),
        )

    assert replay()["applied"] == 0
    federation["gate_g1"] = "PASS"
    federation["g2_canaries"][0]["native_id"] = "2"
    assert replay()["applied"] == 0
    assert _sync(connection, tmp_path, official)["official_results"]["applied"] == 0
    federation["g2_canaries"][0]["native_id"] = "1"
    assert replay()["applied"] == 1
    assert replay()["applied"] == 0
    assert registry.canonical_writes()["status"] == "GATED"


def test_official_correction_revises_external_settlement_once(
    report_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        registry, "canonical_writes", lambda: {"status": "ALLOWED", "reason": "test"}
    )
    with psycopg.connect(report_database) as c:
        assert settle(c, limit=1) == 1
        _scope(c, FIXTURE)
        c.execute(
            """INSERT INTO football.match_provider_mappings
              (match_id,provider_id,provider_match_id,first_seen_at,last_seen_at,mapping_method,
               mapping_confidence,source_snapshot_id)
            VALUES (%s,%s,'independent-schedule',%s,%s,'explicit_crosswalk',1,%s)""",
            (FIXTURE, PROVIDER, OBSERVED, OBSERVED, SNAPSHOT),
        )
        c.execute(
            """INSERT INTO football.product_provider_fixture_observations
              (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
               canonical_fixture_id,source_snapshot_id,kickoff_at,canonical_status,
               provider_home_team_id,provider_away_team_id,observed_at,stale_after,last_fetched_at)
            VALUES (%s,'live_context_test','independent-schedule','test',%s,%s,%s,
                    'SCHEDULED','home','away',clock_timestamp(),clock_timestamp(),clock_timestamp())""",
            ("a" * 64, FIXTURE, SNAPSHOT, KICKOFF),
        )
        c.commit()
        official = _feed((KICKOFF, "Home", "Away", 0, 1))
        summary = _sync(c, tmp_path, official)
        c.commit()
        assert summary["official_results"]["outcomes"] == {"CORRECT": 1}
        assert c.execute(
            "SELECT home_score, away_score FROM football.product_fixtures WHERE fixture_id=%s",
            (FIXTURE,),
        ).fetchone() == (0, 1)
        assert settle_pending_predictions(c, KICKOFF - timedelta(days=100), limit=5) == 1
        c.commit()
        for _ in range(2):
            _sync(c, tmp_path, official)
            c.commit()
            assert settle(c) == 0
        states = c.execute(
            """SELECT settlement_state FROM football.external_prediction_result_revisions
                WHERE prediction_id=%s ORDER BY revision_sequence""",
            (PREDICTION,),
        ).fetchall()
        assert [row[0] for row in states] == ["WON", "LOST"]
        # The effective settlement is the latest revision; the original settlement
        # evidence is kept unchanged.
        assert c.execute(
            "SELECT correct FROM football.external_prediction_results WHERE prediction_id=%s",
            (PREDICTION,),
        ).fetchone() == (True,)


def _duplicate_team_fixture(
    connection: Connection[Any], fixture_id: UUID, number: int, *, day_offset: int
) -> UUID:
    """A provisional duplicate of the fixture's home team (same name) with its own fixture."""
    competition, home, away, kickoff, season = connection.execute(
        """SELECT f.competition_id, f.home_team_id, f.away_team_id, f.kickoff_at, m.season_id
             FROM football.product_fixtures f JOIN football.matches m ON m.id=f.fixture_id
            WHERE f.fixture_id=%s""",
        (fixture_id,),
    ).fetchone()  # type: ignore[misc]
    team = UUID(int=486_001)
    if number == 1:
        connection.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        connection.execute(
            """INSERT INTO football.product_teams (team_id,name,updated_at)
               SELECT %s, name, clock_timestamp() FROM football.product_teams WHERE team_id=%s""",
            (team, home),
        )
    other = UUID(int=486_100 + number)
    connection.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (other, competition, season),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures
           (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
            identity_status,forecast_availability,updated_at)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','PROVISIONAL','NOT_ENOUGH_HISTORY',
                   clock_timestamp())""",
        (other, competition, team, away, kickoff + timedelta(days=day_offset)),
    )
    return other


def test_a_name_shared_with_a_provisional_duplicate_is_identified_by_its_one_fixture(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync_object, fixture_id, *_rest = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    # "Operational Home" now names two teams: the verified one and a provisional
    # duplicate that plays on another date. The one fixture on the official date decides.
    _duplicate_team_fixture(connection, fixture_id, 1, day_offset=30)
    official = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 2, 1))
    summary = _sync(connection, tmp_path, official)
    assert summary["official_results"]["outcomes"] == {"CONFIRMED": 1}
    decided = connection.execute(
        "SELECT fixture_id FROM football.official_result_decisions WHERE outcome='CONFIRMED'"
    ).fetchall()
    assert decided == [(fixture_id,)]

    # A second fixture of the same match on that date (a split duplicate) stays ambiguous.
    _duplicate_team_fixture(connection, fixture_id, 2, day_offset=0)
    summary = _sync(
        connection,
        tmp_path,
        _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 2, 2)),
    )
    assert summary["official_results"]["outcomes"] == {"AMBIGUOUS": 1}
    assert _state(connection, fixture_id)[:3] == ("FINISHED", 2, 1)


@pytest.mark.parametrize(
    ("scope_kind", "begins", "ends", "held"),
    [
        ("LEAGUE", None, None, False),
        ("LEAGUE", "2026-10-09", "2026-10-09", False),
        ("CLUB_CUP", None, None, True),
        ("LEAGUE", "2026-10-10", None, True),
        ("LEAGUE", None, "2026-10-08", True),
    ],
)
def test_official_write_checks_competition_category_and_recorded_season_bounds(
    connection: Connection[Any],
    tmp_path: Path,
    writes_allowed: None,
    scope_kind: str,
    begins: str | None,
    ends: str | None,
    held: bool,
) -> None:
    _, fixture_id, _, _ = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    connection.execute(
        "UPDATE football.official_source_scopes SET competition_type=%s WHERE scope_code='league'",
        (scope_kind,),
    )
    connection.execute(
        """UPDATE football.seasons SET start_date=%s,end_date=%s
           WHERE id=(SELECT season_id FROM football.matches WHERE id=%s)""",
        (begins, ends, fixture_id),
    )
    result = _sync(
        connection,
        tmp_path,
        _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1)),
    )
    assert result["official_results"]["outcomes"] == ({"HELD": 1} if held else {"CORRECT": 1})
    assert result["official_results"]["applied"] == int(not held)
    assert _state(connection, fixture_id)[1:3] == ((2, 1) if held else (3, 1))


@pytest.mark.parametrize("missing_native", [False, True])
def test_uncorroborated_native_identity_holds_the_fixture(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None, missing_native: bool
) -> None:
    _sync_object, fixture_id, *_rest = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    kickoff = OPERATIONAL_KICKOFF if missing_native else OPERATIONAL_KICKOFF + timedelta(hours=1)
    official = _feed(
        (kickoff, "Operational Home", "Operational Away", 3, 1), omit_native=missing_native
    )
    summary = _sync(connection, tmp_path, official)["official_results"]

    assert summary["outcomes"] == {"HELD": 1}
    assert summary["applied"] == 0
    assert _state(connection, fixture_id) == ("FINISHED", 2, 1, 2, 1, "pitchapi", 0)


@pytest.mark.parametrize("block", [None, "kickoff", "team", "season", "category", "bounds"])
def test_archived_independent_schedule_proof_allows_official_recovery(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None, block: str | None
) -> None:
    competition, home, _, fixture = api_football_verified_fixture(
        connection,
        tmp_path,
        (19609020, "Archive League", "England"),
        ((19609021, "Archive Home"), (19609022, "Archive Away")),
        19609023,
        kickoff=OPERATIONAL_KICKOFF,
        round_name="Regular Season - 12",
    )
    _scope(connection, fixture)
    # No observation the live path admits: API-Football records its own observation
    # since #1118, but only explicit_crosswalk or manual mappings corroborate there,
    # so the archived schedule is the only proof.
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_fixture_observations o
             JOIN football.providers p ON p.code=o.provider_code
             JOIN football.match_provider_mappings m
               ON (m.match_id,m.provider_id,m.provider_match_id)
                 =(o.canonical_fixture_id,p.id,o.provider_match_id)
            WHERE o.canonical_fixture_id=%s
              AND m.mapping_method IN ('explicit_crosswalk','manual')""",
        (fixture,),
    ).fetchone() == (0,)
    kickoff = OPERATIONAL_KICKOFF
    if block == "kickoff":
        kickoff += timedelta(minutes=5)
    if block == "team":
        connection.execute(
            """UPDATE football.team_provider_mappings
               SET valid_to=clock_timestamp() WHERE team_id=%s""",
            (home,),
        )
    if block == "season":
        new_season = UUID(int=19609024)
        connection.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
            (new_season, competition),
        )
        connection.execute(
            "UPDATE football.matches SET season_id=%s WHERE id=%s", (new_season, fixture)
        )
    if block == "category":
        connection.execute(
            "UPDATE football.official_source_scopes SET competition_type='LEAGUE'"
            " WHERE publisher_code='example_fa'"
        )
    if block == "bounds":
        connection.execute(
            """UPDATE football.seasons SET start_date='2026-10-10'
                 WHERE id=(SELECT season_id FROM football.matches WHERE id=%s)""",
            (fixture,),
        )
    official = _feed((kickoff, "Archive Home", "Archive Away", 3, 1))
    summary = _sync(connection, tmp_path, official)["official_results"]
    if block:
        assert summary["outcomes"] == {"HELD": 1}
        assert _state(connection, fixture)[:3] == ("SCHEDULED", None, None)
        return
    assert summary["outcomes"] == {"RECOVER": 1} and summary["applied"] == 1
    assert _state(connection, fixture) == ("FINISHED", 3, 1, 3, 1, "official_example_fa", 1)
    proof = connection.execute(
        """SELECT d.evidence FROM football.official_result_applications a
             JOIN football.official_result_decisions d USING (decision_id)
            WHERE a.fixture_id=%s""",
        (fixture,),
    ).fetchone()
    assert proof and len(proof[0]["corroborating_schedule_sha256"]) == 64
    assert "corroborating_observation_id" not in proof[0]
    assert _sync(connection, tmp_path, official)["official_results"]["applied"] == 0


def test_native_admission_is_scoped_and_idempotent(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync_object, fixture_id, *_rest = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    result = _sync(
        connection,
        tmp_path,
        _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1)),
    )
    snapshot_id = result["official_results"]["snapshot_id"]
    with pytest.raises(ValueError, match="requested native ID"):
        registry.reconcile_results(
            connection,
            "example_fa",
            "league",
            tmp_path,
            snapshot_id=snapshot_id,
            target=(fixture_id, "other"),
            admit_only=True,
        )
    for count in (1, 0):
        summary = registry.reconcile_results(
            connection,
            "example_fa",
            "league",
            tmp_path,
            snapshot_id=snapshot_id,
            target=(fixture_id, "1"),
            admit_only=True,
        )
        assert summary["admitted"] == count
        assert summary["applied"] == 0
    assert _state(connection, fixture_id) == ("FINISHED", 2, 1, 2, 1, "pitchapi", 0)
    assert connection.execute(
        """SELECT m.match_id,m.provider_match_id,d.disposition
             FROM football.match_provider_mappings m
             JOIN football.providers p ON p.id=m.provider_id
             JOIN football.product_provider_mapping_decisions d
              ON (d.provider_code,d.provider_match_id)=(p.code,m.provider_match_id)
            WHERE p.code='official_example_fa'"""
    ).fetchall() == [(fixture_id, "league:1", "AUTO_ACCEPTED")]


def test_new_fetch_without_verified_revision_cannot_replace_official_final(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _sync_object, fixture_id, *_rest = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    final = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1))
    assert _sync(connection, tmp_path, final)["official_results"]["applied"] == 1
    contradictory = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 2, 1))
    for _ in range(2):
        summary = _sync(connection, tmp_path, contradictory)["official_results"]
        assert summary["outcomes"] == {"HELD": 1}
        assert summary["applied"] == 0
    assert _state(connection, fixture_id) == ("FINISHED", 3, 1, 3, 1, "official_example_fa", 1)


def test_scoped_old_replay_cannot_replace_a_newer_confirmed_official_final(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync_object, fixture_id, *_rest = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    outdated = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 1, 1))
    older = _sync(connection, tmp_path, outdated)["official_results"]["snapshot_id"]
    confirmed = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 2, 1))
    assert _sync(connection, tmp_path, confirmed)["official_results"]["outcomes"] == {
        "CONFIRMED": 1
    }
    monkeypatch.setattr(
        registry, "canonical_writes", lambda: {"status": "ALLOWED", "reason": "test"}
    )
    replay = registry.reconcile_results(
        connection,
        "example_fa",
        "league",
        tmp_path,
        snapshot_id=older,
    )
    assert replay["outcomes"] == {"STALE": 1}
    assert replay["applied"] == 0
    assert _state(connection, fixture_id) == ("FINISHED", 2, 1, 2, 1, "pitchapi", 0)


def test_official_correction_includes_newly_eligible_history_in_standings(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    connection.execute(
        """INSERT INTO football.product_result_quarantines (fixture_id,reason,evidence)
           VALUES (%s,'PROVIDER_FINAL_DISAGREEMENT','{}')""",
        (fixture_id,),
    )
    official = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 0, 0))

    assert _sync(connection, tmp_path, official)["official_results"]["applied"] == 1
    assert connection.execute(
        """SELECT standings_rows FROM football.official_result_applications
            WHERE fixture_id=%s""",
        (fixture_id,),
    ).fetchone() == (2,)
    assert connection.execute(
        """SELECT played,drawn,goals_for,goals_against,points
             FROM football.product_standings WHERE competition_id=(
                 SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s)""",
        (fixture_id,),
    ).fetchall() == [(1, 1, 0, 0, 1), (1, 1, 0, 0, 1)]
    assert _sync(connection, tmp_path, official)["official_results"]["applied"] == 0


def test_official_correction_preserves_operator_quarantine(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _, fixture_id, *_ = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    connection.execute(
        """INSERT INTO football.product_result_quarantines (fixture_id,reason,evidence)
           VALUES (%s,'OPERATOR_HOLD','{}')""",
        (fixture_id,),
    )
    official = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 0, 0))

    assert _sync(connection, tmp_path, official)["official_results"]["outcomes"] == {"HELD": 1}
    assert _state(connection, fixture_id) == ("FINISHED", 2, 1, 2, 1, "pitchapi", 0)
    assert connection.execute(
        """SELECT released_at FROM football.product_result_quarantines
            WHERE fixture_id=%s AND reason='OPERATOR_HOLD'""",
        (fixture_id,),
    ).fetchone() == (None,)


def test_correction_in_previous_season_keeps_current_standings(
    connection: Connection[Any], tmp_path: Path, writes_allowed: None
) -> None:
    _sync_object, fixture_id, *_rest = _finished_with_history(connection, tmp_path)
    _scope(connection, fixture_id)
    connection.execute(
        """UPDATE football.product_competitions SET season_label='2027'
            WHERE competition_id=(
                SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s)""",
        (fixture_id,),
    )
    connection.execute(
        """INSERT INTO football.product_standings
             (competition_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,
              goal_difference,points,source_provider_code,updated_at)
           SELECT competition_id,home_team_id,1,2,2,0,0,4,1,3,6,
                  'matchforge_results',clock_timestamp()
             FROM football.product_fixtures WHERE fixture_id=%s""",
        (fixture_id,),
    )
    official = _feed((OPERATIONAL_KICKOFF, "Operational Home", "Operational Away", 3, 1))

    assert _sync(connection, tmp_path, official)["official_results"]["applied"] == 1
    assert _state(connection, fixture_id) == ("FINISHED", 3, 1, 3, 1, "official_example_fa", 1)
    assert connection.execute(
        """SELECT played,points FROM football.product_standings WHERE competition_id=(
               SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s)""",
        (fixture_id,),
    ).fetchall() == [(2, 6)]
