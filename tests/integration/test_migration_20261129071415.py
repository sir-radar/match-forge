"""R09_STATS: cross-provider reconciliation of count statistics under the scoped worker.

Football-Data, FotMob and PitchAPI report one match. In-play captures are typed as
PROVISIONAL and never decide; independent agreement is ACCEPTED; any independent
disagreement is DISPUTED with no value; FotMob card events split second-yellow from
straight-red dismissals without counting staff cards; decisions are append-only,
idempotent and point-in-time readable; a later final correction supersedes.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from football.product.domain import stable_id
from football.product.fixture_statistic_reconciliation import (
    project_live_observations,
    reconcile,
)
from football.product.fixture_statistics import publish_football_data_statistics

from tests.integration.test_migration_20261129022904 import scoped

__all__ = ["scoped"]

FINISHED_AT = datetime(2026, 11, 25, 17, tzinfo=UTC)


def _snapshot(c: psycopg.Connection[Any], provider: str, name: str) -> UUID:
    digest = hashlib.sha256(f"{provider}:{name}".encode()).hexdigest()
    provider_id = stable_id("provider", provider)
    c.execute(
        "INSERT INTO football.providers (id, code, name, source_type) VALUES (%s,%s,%s,'http_api')"
        " ON CONFLICT (code) DO NOTHING",
        (provider_id, provider, provider),
    )
    snapshot = uuid4()
    c.execute(
        """INSERT INTO football.source_snapshots (id, provider_id, source_identity,
               source_revision, acquired_at, manifest_path, manifest_sha256, status)
           VALUES (%s, (SELECT id FROM football.providers WHERE code=%s), %s, %s, %s, %s, %s,
                   'validated')""",
        (snapshot, provider, name, digest, FINISHED_AT, f"operational/{digest}.json", digest),
    )
    return snapshot


def _fixture_observation(
    c: psycopg.Connection[Any], provider: str, native: str, fixture: UUID, status: str, at: datetime
) -> None:
    snapshot = _snapshot(c, provider, f"fixtures-{native}-{status}")
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (
               semantic_sha256, provider_code, provider_match_id, provider_competition_id,
               source_snapshot_id, kickoff_at, canonical_status, observed_at, stale_after,
               last_fetched_at, canonical_fixture_id)
           VALUES (%s, %s, %s, 'league', %s, %s, %s, %s, %s, %s, %s)""",
        (
            hashlib.sha256(f"{provider}{native}{status}".encode()).hexdigest(),
            provider,
            native,
            snapshot,
            FINISHED_AT - timedelta(hours=2),
            status,
            at,
            at + timedelta(minutes=5),
            at,
            fixture,
        ),
    )


def _resource(
    c: psycopg.Connection[Any],
    provider: str,
    native: str,
    fixture: UUID,
    kind: str,
    payload: dict[str, Any],
    known_at: datetime,
) -> None:
    snapshot = _snapshot(c, provider, f"{kind}-{native}-{known_at.isoformat()}")
    c.execute(
        """INSERT INTO football.product_provider_resource_observations (
               semantic_sha256, provider_code, provider_match_id, canonical_fixture_id,
               resource_type, availability_status, source_snapshot_id, source_checksum,
               observed_at, known_at, point_in_time_eligibility, payload, last_fetched_at)
           VALUES (%s,%s,%s,%s,%s,'AVAILABLE',%s,%s,%s,%s,'ELIGIBLE',%s,%s)""",
        (
            hashlib.sha256(f"{provider}{native}{kind}{known_at}".encode()).hexdigest(),
            provider,
            native,
            fixture,
            kind,
            snapshot,
            "0" * 64,
            known_at,
            known_at,
            json.dumps(payload),
            known_at,
        ),
    )


def _stats(
    corners: tuple[int, int], yellow: tuple[int, int], red: tuple[int, int]
) -> dict[str, Any]:
    rows = [
        {"metric": metric, "period": "FULL_MATCH", "home": value[0], "away": value[1]}
        for metric, value in (("corners", corners), ("yellow_cards", yellow), ("red_cards", red))
    ]
    return {"statistics": rows}


def _card(kind: str, home: bool, player: str | None = "p1") -> dict[str, Any]:
    return {"type": "Card", "card": kind, "isHome": home, "player": {"id": player}}


def _seed_live_providers(url: str) -> UUID:
    """FotMob and PitchAPI observations of the 2-1 Football-Data match."""
    with psycopg.connect(url) as c:
        row = c.execute(
            """SELECT fixture_id, competition_id, home_team_id, away_team_id, kickoff_at
               FROM football.product_team_match_history WHERE home_goals = 2"""
        ).fetchone()
        assert row is not None
        fixture = row[0]
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id, competition_id, home_team_id,
                   away_team_id, kickoff_at, status, home_score, away_score,
                   forecast_availability, updated_at, result_score_basis)
               VALUES (%s,%s,%s,%s,%s,'FINISHED',2,1,'TEMPORARILY_UNAVAILABLE',%s,
                       'REGULATION_90')""",
            (*row, FINISHED_AT),
        )
        for provider in ("fotmob", "pitchapi"):
            _fixture_observation(c, provider, f"{provider}-a", fixture, "FINISHED", FINISHED_AT)
        # In play: captured before FotMob reported the match finished.
        _resource(
            c,
            "fotmob",
            "fotmob-a",
            fixture,
            "NORMALIZED_STATISTICS",
            _stats((4, 1), (1, 1), (0, 0)),
            FINISHED_AT - timedelta(minutes=30),
        )
        _resource(
            c,
            "fotmob",
            "fotmob-a",
            fixture,
            "NORMALIZED_STATISTICS",
            _stats((7, 3), (2, 1), (0, 1)),
            FINISHED_AT + timedelta(minutes=10),
        )
        _resource(
            c,
            "pitchapi",
            "pitchapi-a",
            fixture,
            "NORMALIZED_STATISTICS",
            _stats((6, 3), (2, 1), (0, 1)),
            FINISHED_AT + timedelta(minutes=12),
        )
        events = [
            _card("Yellow", True),
            _card("Yellow", True, "p2"),
            _card("Yellow", False),
            _card("Red", False, "p3"),
            _card("Yellow", True, None),  # a coach: not a player card
        ]
        _resource(
            c,
            "fotmob",
            "fotmob-a",
            fixture,
            "EVENTS",
            {"events": {"events": events}},
            FINISHED_AT + timedelta(minutes=10),
        )
        c.commit()
    return fixture


def _decisions(url: str, fixture: UUID) -> dict[str, tuple[Any, ...]]:
    with psycopg.connect(url) as c:
        rows = c.execute(
            """SELECT metric, disposition, home_value, away_value, provider_families, known_at
               FROM football.fixture_statistic_facts_at(clock_timestamp())
               WHERE fixture_id = %s""",
            (fixture,),
        ).fetchall()
    return {row[0]: tuple(row[1:]) for row in rows}


def test_reconciliation_accepts_agreement_and_disputes_disagreement(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, acquired = scoped
    fixture = _seed_live_providers(url)
    with psycopg.connect(worker) as c:
        publish_football_data_statistics(c, root)
        projection = project_live_observations(c)
        first = reconcile(c)
    assert projection["statistics"]["resources_with_counts"] == {"FINAL": 2, "PROVISIONAL": 1}  # type: ignore[index]
    assert projection["events"]["observations_written"] == 4  # type: ignore[index]
    decided = _decisions(url, fixture)
    families = ["football_data_uk", "fotmob", "pitchapi"]
    assert decided["corners"][:4] == ("DISPUTED", None, None, families)
    assert decided["yellow_cards"][:4] == ("ACCEPTED", 2, 1, families)
    assert decided["red_cards"][:4] == ("ACCEPTED", 0, 1, families)
    assert decided["second_yellow_red_cards"][:4] == ("SINGLE_SOURCE", 0, 0, ["fotmob"])
    assert decided["straight_red_cards"][:4] == ("SINGLE_SOURCE", 0, 1, ["fotmob"])
    # The decision is known only when its latest evidence was available.
    assert decided["corners"][4] == FINISHED_AT + timedelta(minutes=12)
    assert first["dispositions"]["corners"] == {"DISPUTED": 1, "SINGLE_SOURCE": 1}  # type: ignore[index]
    with psycopg.connect(url) as c:
        cited = c.execute(
            """SELECT count(*) FROM football.fixture_statistic_decisions d
               JOIN football.fixture_statistic_observations o
                 ON o.observation_id = ANY(d.observation_ids)
               WHERE o.capture_state = 'PROVISIONAL'"""
        ).fetchone()
        assert cited == (0,)
        assert c.execute(
            "SELECT count(*) FROM football.fixture_statistic_facts_at(%s)",
            (acquired - timedelta(days=1),),
        ).fetchone() == (0,)
    with psycopg.connect(worker) as c:
        again = project_live_observations(c), reconcile(c)
    assert again[0]["statistics"]["observations_written"] == 0  # type: ignore[index]
    assert again[1]["decisions_written"] == 0 and again[1]["fixtures_considered"] == 0


def test_a_later_final_correction_supersedes_the_dispute(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, _ = scoped
    fixture = _seed_live_providers(url)
    with psycopg.connect(worker) as c:
        publish_football_data_statistics(c, root)
        project_live_observations(c)
        reconcile(c)
    with psycopg.connect(url) as c:
        _resource(
            c,
            "pitchapi",
            "pitchapi-a",
            fixture,
            "NORMALIZED_STATISTICS",
            _stats((7, 3), (2, 1), (0, 1)),
            FINISHED_AT + timedelta(hours=3),
        )
        c.commit()
    with psycopg.connect(worker) as c:
        project_live_observations(c)
        report = reconcile(c)
    assert report["fixtures_considered"] == 1
    corners = _decisions(url, fixture)["corners"]
    assert corners[:3] == ("ACCEPTED", 7, 3)
    assert corners[4] == FINISHED_AT + timedelta(hours=3)
    with psycopg.connect(url) as c:
        history = c.execute(
            """SELECT disposition FROM football.fixture_statistic_decisions
               WHERE fixture_id = %s AND metric = 'corners' ORDER BY decided_at""",
            (fixture,),
        ).fetchall()
    assert history == [("DISPUTED",), ("ACCEPTED",)]


def test_decisions_are_append_only_and_cite_only_final_evidence(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, _ = scoped
    fixture = _seed_live_providers(url)
    with psycopg.connect(worker) as c:
        publish_football_data_statistics(c, root)
        project_live_observations(c)
        reconcile(c)
    with psycopg.connect(url) as c:
        for statement in (
            "UPDATE football.fixture_statistic_decisions SET reason = 'x'",
            "DELETE FROM football.fixture_statistic_decisions",
        ):
            try:
                c.execute(statement)
            except psycopg.Error:
                c.rollback()
            else:
                raise AssertionError(statement)
        provisional = c.execute(
            """SELECT observation_id FROM football.fixture_statistic_observations
               WHERE capture_state = 'PROVISIONAL' AND metric = 'corners'"""
        ).fetchone()
        assert provisional is not None
    forged = [
        {
            "fixture_id": str(fixture),
            "metric": "corners",
            "period": "FULL_MATCH",
            "rule_version": "forged",
            "disposition": "SINGLE_SOURCE",
            "home_value": 4,
            "away_value": 1,
            "provider_families": ["fotmob"],
            "observation_ids": [str(provisional[0])],
            "evidence": [],
            "reason": "forged",
        }
    ]
    with psycopg.connect(worker) as c:
        try:
            c.execute("SELECT football.decide_fixture_statistics(%s::jsonb)", (json.dumps(forged),))
        except psycopg.errors.RaiseException:
            pass
        else:
            raise AssertionError("a provisional capture decided a value")
