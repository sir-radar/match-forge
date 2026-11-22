"""Official result precedence (G2, #376): recovery, correction, holds and replay.

Fixtures come from the operational and external-prediction suites, so the real
triggers for history decisions, disputes, quarantine, review cases and
settlement revisions run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import official_sources as registry
from football.product import result_review
from football.product.external_prediction_recovery import settle_pending_predictions
from football.product.external_source_http import Page
from psycopg import Connection

from tests.integration.test_external_prediction_recovery import report_database, settle
from tests.integration.test_live_context import FIXTURE, KICKOFF
from tests.integration.test_operational_provider_sync import (
    _finished_with_history,
    connection,
    seed_reviewed_operational_fixture,
)
from tests.integration.test_public_reports import PREDICTION

__all__ = ["connection", "report_database"]

DAY = "09/10/2026"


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
           VALUES (%s,'league','Example League','https://example-fa.org/results.csv','ENABLED',
                   'AUTO_ADMITTED','Admitted','{https://example-fa.org/about}','ADMIN',
                   'FOOTBALL_DATA_CSV','X1','REGULATION_90',%s,24)""",
        (code, competition[0]),
    )


def _csv(*rows: tuple[str, str, str, int, int]) -> bytes:
    lines = ["Div,Date,HomeTeam,AwayTeam,FTHG,FTAG"]
    lines += [f"X1,{day},{home},{away},{h},{a}" for day, home, away, h, a in rows]
    return ("\n".join(lines) + "\n").encode()


def _reader(raw: bytes) -> Callable[[str], Callable[[str], Page]]:
    return lambda _base: lambda url: Page(url, "text/csv", raw.decode(), len(raw), 1, raw)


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
    official = _csv((DAY, "Operational Home", "Operational Away", 3, 1))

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
    summary = _sync(connection, tmp_path, _csv((DAY, "Operational Home", "Operational Away", 1, 0)))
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
    official = _csv(
        (DAY, "Operational Home", "Operational Away", 3, 1),
        (DAY, "Somebody", "Operational Away", 0, 0),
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


def test_official_correction_revises_external_settlement_once(
    report_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        registry, "canonical_writes", lambda: {"status": "ALLOWED", "reason": "test"}
    )
    with psycopg.connect(report_database) as c:
        assert settle(c, limit=1) == 1
        _scope(c, FIXTURE)
        c.commit()
        official = _csv((KICKOFF.strftime("%d/%m/%Y"), "Home", "Away", 0, 1))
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
    official = _csv((DAY, "Operational Home", "Operational Away", 2, 1))
    summary = _sync(connection, tmp_path, official)
    assert summary["official_results"]["outcomes"] == {"CONFIRMED": 1}
    decided = connection.execute(
        "SELECT fixture_id FROM football.official_result_decisions WHERE outcome='CONFIRMED'"
    ).fetchall()
    assert decided == [(fixture_id,)]

    # A second fixture of the same match on that date (a split duplicate) stays ambiguous.
    _duplicate_team_fixture(connection, fixture_id, 2, day_offset=0)
    summary = _sync(connection, tmp_path, _csv((DAY, "Operational Home", "Operational Away", 2, 2)))
    assert summary["official_results"]["outcomes"] == {"AMBIGUOUS": 1}
    assert _state(connection, fixture_id)[:3] == ("FINISHED", 2, 1)
