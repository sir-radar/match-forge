"""OpenFootball FULL, VERIFICATION and TRIAL assessments on a disposable database.

OpenFootball and Football-Data.co.uk rows are imported from real retained bytes (a
football.json mirror file and a CSV), so the VERIFICATION run re-derives from those
bytes. The assessment writes only provider integrity rows.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
import pytest
from football.product import openfootball
from football.product.football_data_uk import parse_csv_resource
from football.product.historical_backfill import HistoricalBackfillStore
from football.product.historical_manifest import publish_manifest
from football.product.provider_integrity import openfootball as assessment
from football.product.provider_integrity import policies
from psycopg import Connection

POLICY = policies.load_policy(Path(policies.POLICY_V1))
REVISION = "e" * 40
ACQUIRED = datetime(2026, 11, 30, tzinfo=UTC)
SOURCE = "2025-26/en.3.json"
MATCHES = [
    # Contradicted by Football-Data.co.uk (1-0).
    {
        "date": "2025-11-08",
        "time": "15:00",
        "team1": "Hull City AFC",
        "team2": "Ipswich Town FC",
        "score": {"ft": [2, 0]},
    },
    # Agreed by Football-Data.co.uk.
    {
        "date": "2025-08-09",
        "time": "15:00",
        "team1": "Ipswich Town FC",
        "team2": "Hull City AFC",
        "score": {"ft": [1, 1]},
    },
]
CSV = (
    "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\n"
    "E2,08/11/2025,15:00,Hull,Ipswich,1,0\n"
    "E2,09/08/2025,15:00,Ipswich,Hull,1,1\n"
)
PRODUCT_TABLES = (
    "product_team_match_history",
    "product_match_history_decisions",
    "match_provider_mappings",
    "product_fixtures",
    "product_result_quarantines",
)


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def _snapshot(
    store: HistoricalBackfillStore,
    root: Path,
    provider_path: str,
    raw_path: str,
    payload: bytes,
    identity: str,
    revision: str,
    git_sha: str | None = None,
) -> UUID:
    store.data_root = root
    manifest = publish_manifest(
        root,
        provider=store.provider_code,
        source_identity=identity,
        source_revision=revision,
        acquired_at=ACQUIRED,
        resources=[(provider_path, raw_path, payload)],
    )
    snapshot = store.ensure_snapshot(
        source_identity=identity,
        source_revision=revision,
        acquired_at=ACQUIRED,
        manifest_path=manifest,
        git_sha=git_sha,
    )
    store.record_resource(
        snapshot_id=snapshot,
        provider_path=provider_path,
        payload=payload,
        media_type="application/json" if provider_path.endswith(".json") else "text/csv",
        acquired_at=ACQUIRED,
    )
    return snapshot


def _import(connection: Connection[Any], root: Path) -> None:
    mirror = root / "mirror"
    (mirror / "2025-26").mkdir(parents=True)
    source_file = mirror / SOURCE
    source_file.write_text(json.dumps({"name": "League One 2025/26", "matches": MATCHES}))
    payload = source_file.read_bytes()
    store = HistoricalBackfillStore(
        connection, "openfootball", "OpenFootball", "openfootball-product-v2"
    )
    snapshot = _snapshot(
        store,
        root,
        SOURCE,
        f"openfootball/{REVISION}/{SOURCE}",
        payload,
        openfootball.REPOSITORY_URL,
        REVISION,
        REVISION,
    )
    entry = openfootball.OpenFootballCatalogEntry(
        "openfootball", REVISION, "2025-26", source_file, "League One 2025/26", 2, 2
    )
    for match, raw in zip(openfootball.parse_competition(entry), MATCHES, strict=True):
        # Parser v2 stored this file's times as exact; it is read date-only since v5.
        kickoff = datetime.fromisoformat(f"{raw['date']}T{raw['time']}")
        stored = replace(
            match,
            kickoff_at=kickoff.replace(tzinfo=ZoneInfo("Europe/London")),
            kickoff_precision="EXACT",
        )
        assert store.import_match(stored, snapshot, ACQUIRED) == "inserted"
    csv_bytes = CSV.encode()
    digest = hashlib.sha256(csv_bytes).hexdigest()
    fduk = HistoricalBackfillStore(
        connection, "football_data_uk", "Football-Data.co.uk", "football-data-uk-product-v3"
    )
    path = "mmz4281/2526/E2.csv"
    fd_snapshot = _snapshot(
        fduk,
        root,
        path,
        f"football_data_uk/2025-2026/{digest}.csv",
        csv_bytes,
        f"https://example.test/{path}",
        digest,
    )
    for match in parse_csv_resource(csv_bytes, source_path=path, season="2025-2026"):
        fduk.import_match(match, fd_snapshot, ACQUIRED)


def _counts(connection: Connection[Any]) -> dict[str, int]:
    return {
        table: connection.execute(f"SELECT count(*) FROM football.{table}").fetchone()[0]  # type: ignore[index]
        for table in PRODUCT_TABLES
    }


def _findings(connection: Connection[Any], assessment_id: str) -> list[tuple[Any, ...]]:
    return connection.execute(
        """SELECT provider_native_id, check_code, status, outcome, root_cause_key
             FROM football.provider_integrity_findings WHERE assessment_id = %s
            ORDER BY provider_native_id, check_code""",
        (assessment_id,),
    ).fetchall()


def test_full_then_verification_confirms_only_from_retained_bytes(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _import(connection, tmp_path)
    policies.register(connection, POLICY)
    before = _counts(connection)

    full = assessment.assess(
        connection, kind="FULL", policy=POLICY, data_root=tmp_path, actor="test"
    )
    assert full["population_count"] == 2
    provider = full["outcome_counts"]["provider"]
    assert provider["SUSPECTED_INVALID"] == 1 and provider["VERIFIED"] == 1
    assert sum(provider.values()) == 2
    assert full["coverage"]["provider"] == {
        "acquired": 2,
        "assessed": 2,
        "ratio": 1.0,
        "denominator": "assessed",
    }
    assert full["health"]["provider"]["health"] in {"WARNING", "INSUFFICIENT_EVIDENCE"}
    full_findings = _findings(connection, full["assessment_id"])
    assert (
        f"{SOURCE}#Hull City AFC|Ipswich Town FC|1",
        "SCORE_CONTRADICTION",
        "SUSPECTED",
        "SUSPECTED_INVALID",
        "UPSTREAM_2025_26_EN3_EN4_RESULT_BLOCK",
    ) in full_findings
    assert not [
        row for row in full_findings if row[0] == f"{SOURCE}#Ipswich Town FC|Hull City AFC|1"
    ]

    verification = assessment.assess(
        connection, kind="VERIFICATION", policy=POLICY, data_root=tmp_path, actor="test"
    )
    counts = verification["outcome_counts"]["provider"]
    assert counts["CONFIRMED_INVALID"] == 1 and counts["NOT_ASSESSED"] == 1
    assert verification["coverage"]["provider"]["assessed"] == 1
    assert verification["summary"]["reconciliation"]["SCORE_CONTRADICTION"] == {
        "basis": 1,
        "CONFIRMED": 1,
    }
    confirmed = _findings(connection, verification["assessment_id"])
    assert (
        f"{SOURCE}#Hull City AFC|Ipswich Town FC|1",
        "SCORE_CONTRADICTION",
        "CONFIRMED",
        "CONFIRMED_INVALID",
        "UPSTREAM_2025_26_EN3_EN4_RESULT_BLOCK",
    ) in confirmed
    row = connection.execute(
        """SELECT kind, status, basis_assessment_id::text, population_sha256 IS NOT NULL,
                  evidence_sha256 IS NOT NULL
             FROM football.provider_integrity_assessments WHERE assessment_id = %s""",
        (verification["assessment_id"],),
    ).fetchone()
    assert row == ("VERIFICATION", "COMPLETED", full["assessment_id"], True, True)
    # Read-only against product data.
    assert _counts(connection) == before


def test_missing_raw_bytes_never_confirm(connection: Connection[Any], tmp_path: Path) -> None:
    _import(connection, tmp_path)
    policies.register(connection, POLICY)
    assessment.assess(connection, kind="FULL", policy=POLICY, data_root=tmp_path, actor="test")
    empty = tmp_path / "empty"
    empty.mkdir()
    verification = assessment.assess(
        connection, kind="VERIFICATION", policy=POLICY, data_root=empty, actor="test"
    )
    assert verification["outcome_counts"]["provider"]["CONFIRMED_INVALID"] == 0


def test_trial_reads_an_unimported_revision(connection: Connection[Any], tmp_path: Path) -> None:
    connection.execute(
        """INSERT INTO football.providers (code, name, source_type)
           VALUES ('openfootball', 'OpenFootball', 'git_repository') ON CONFLICT DO NOTHING"""
    )
    policies.register(connection, POLICY)
    mirror = tmp_path / "mirror"
    (mirror / "2019-20").mkdir(parents=True)
    (mirror / "2019-20" / "en.1.json").write_text(
        json.dumps(
            {
                "name": "PL",
                "matches": [
                    {
                        "date": "2019-08-09",
                        "round": "Matchday 1",
                        "team1": "A",
                        "team2": "B",
                        "score": {"ft": [1, 0]},
                    },
                    {
                        "date": "2019-07-01",
                        "round": "Matchday 32",
                        "team1": "C",
                        "team2": "D",
                        "score": {"ft": [2, 2]},
                    },
                ],
            }
        )
    )
    for command in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.email=t@example.test", "-c", "user.name=t", "commit", "-qm", "t"],
    ):
        subprocess.run(["git", "-C", str(mirror), *command], check=True)
    revision = assessment.mirror_revision(mirror)
    before = _counts(connection)
    result = assessment.trial(
        connection, mirror=mirror, policy=POLICY, actor="test", revision=revision
    )
    assert result["population_count"] == 2
    assert result["outcome_counts"]["provider"]["SUSPECTED_INVALID"] == 1
    findings = _findings(connection, result["assessment_id"])
    assert findings == [
        (
            "2019-20/en.1.json#C|D|1",
            "ROUND_ORDER",
            "SUSPECTED",
            "SUSPECTED_INVALID",
            "UPSTREAM_2019_20_RESTART_DATED_WRONG_YEAR",
        )
    ]
    assert _counts(connection) == before
    with pytest.raises(ValueError, match="not the requested revision"):
        assessment.trial(connection, mirror=mirror, policy=POLICY, actor="test", revision="0" * 40)
