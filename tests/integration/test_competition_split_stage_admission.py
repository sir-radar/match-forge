"""A provider competition naming no split stage never gains trust in an Apertura/Clausura one."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from football.product.competition_discovery import apply_plan, discover
from football.product.competition_structure import Stage, normalize_round
from football.product.fixture_schedule import retained_fotmob_schedule
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.providers.fotmob import FotmobResponse, normalize_daily_matches
from psycopg import Connection

from tests.integration.test_operational_provider_sync import (
    api_football_verified_fixture,
    connection,  # noqa: F401 - pytest fixture
)


def retain(
    sync: OperationalProviderSync,
    number: int,
    league: str,
    stage: str,
    kickoff: datetime,
    home: tuple[int, str],
    away: tuple[int, str],
) -> UUID:
    payload = {
        "leagues": [
            {
                "id": 199,
                "name": league,
                "ccode": "PAR",
                "matches": [
                    {
                        "id": number,
                        "round": stage,
                        "home": {"id": home[0], "name": home[1]},
                        "away": {"id": away[0], "name": away[1]},
                        "status": {
                            "utcTime": kickoff.isoformat(),
                            "started": False,
                            "finished": False,
                            "cancelled": False,
                        },
                    }
                ],
            }
        ]
    }
    raw = json.dumps(payload).encode()
    response = FotmobResponse(
        "/matches", kickoff - timedelta(hours=1), hashlib.sha256(raw).hexdigest(), raw, payload
    )
    snapshot = sync._record_response(f"fixtures-{number}", response)
    rows = normalize_daily_matches(response)
    assert len(rows) == 1
    counts = SyncCounts()
    assert sync._ingest_observations(rows, snapshot, counts, create_missing=False) == [
        (rows[0], None)
    ]
    assert counts.inserted == 1
    return snapshot


@pytest.mark.parametrize(
    ("league", "unmatched_round", "decision"),
    [
        ("Division Profesional", "Clausura - Round 4", "REVIEW"),
        ("Division Profesional", "Apertura - Round 4", "REVIEW"),
        ("Division Profesional - Clausura", "Clausura - Round 4", "ADMIT"),
    ],
)
def test_aggregate_provider_competition_is_not_admitted_into_a_split_stage(
    connection: Connection[Any],  # noqa: F811
    tmp_path: Path,
    league: str,
    unmatched_round: str,
    decision: str,
) -> None:
    sync = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    kickoff = datetime(2026, 9, 5, 16, tzinfo=UTC)
    teams = ((59001, "Test Aurora"), (59002, "Test Oriente"), (59003, "Test Sol"))
    snapshots = []
    target = None
    for number, (home, away) in enumerate(
        [(teams[0], teams[1]), (teams[1], teams[2]), (teams[2], teams[0])], 100
    ):
        day = kickoff + timedelta(weeks=number - 100)
        target, _, _, _ = api_football_verified_fixture(
            connection,
            tmp_path,
            (252, "Division Profesional - Clausura", "Paraguay"),
            (home, away),
            number,
            day,
            round_name=f"Clausura - {number - 99}",
        )
        stage = f"Clausura - Round {number - 99}"
        snapshots.append((number, retain(sync, number, league, stage, day, home, away)))
    snapshots.append(
        (
            103,
            retain(
                sync, 103, league, unmatched_round, kickoff - timedelta(weeks=4), teams[0], teams[1]
            ),
        )
    )
    retained_stages = []
    for number, snapshot in snapshots:
        fact = retained_fotmob_schedule(connection, tmp_path, snapshot, str(number))
        assert fact is not None
        retained_stages.append(normalize_round(fact.round_name).stage)
    assert retained_stages == [Stage.CLAUSURA] * 3 + [normalize_round(unmatched_round).stage]

    plan = discover(connection, "fotmob")
    (record,) = plan["competitions"]
    assert (record["supporting_matches"], record["target_canonical_id"]) == (3, str(target))
    assert record["decision"] == decision
    if decision == "REVIEW":
        assert record["reason"] == "AGGREGATE_INTO_SPLIT_STAGE"

    apply_plan(connection, tmp_path, plan, "SYNTHETIC_TEST_ONLY")
    trusted = connection.execute(
        """SELECT football.product_mapping_trusted('competition',mapping.id,mapping.competition_id)
             FROM football.competition_provider_mappings mapping
             JOIN football.providers provider ON provider.id=mapping.provider_id
            WHERE provider.code='fotmob' AND mapping.provider_competition_id='199'
              AND mapping.valid_to IS NULL"""
    ).fetchall()
    assert trusted == ([(True,)] if decision == "ADMIT" else [])
