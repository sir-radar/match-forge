"""V3 R08: coverage against the organizer's own schedule, an independent denominator."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from football.product.official_coverage import _default_parser, official_coverage
from football.product.official_results import official_results
from psycopg.rows import dict_row

from tests.integration.test_official_sources import CSV, CUP, LEAGUE, _admit, connection

__all__ = ["connection"]

FIXTURE = UUID(int=9730)


def _snapshot(conn: psycopg.Connection[Any], root: Path, raw: bytes, sha256: str) -> UUID:
    path = Path("official/example_fa") / f"{sha256}.csv"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(raw)
    row = conn.execute(
        """INSERT INTO football.official_source_snapshots (publisher_code,scope_code,url,sha256,
               size_bytes,content_type,raw_path,adapter,records_seen,fixtures,results)
           VALUES ('example_fa','premier','https://example-fa.org/results.csv',%s,%s,'text/csv',
                   %s,'FOOTBALL_DATA_CSV',2,2,2) RETURNING snapshot_id""",
        (sha256, len(raw), str(path)),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def test_official_schedule_counts_matched_missing_and_unknown(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _admit(connection, "ENABLED")
    good = _snapshot(connection, tmp_path, CSV, hashlib.sha256(CSV).hexdigest())
    # A retained file that no longer matches its checksum is reported, never parsed.
    _snapshot(connection, tmp_path, CSV + b"X1,15/08/2030,Alpha,Beta,9,9\n", "0" * 64)
    with connection.cursor(row_factory=dict_row) as cursor:
        scope = cursor.execute(
            "SELECT * FROM football.official_source_scopes WHERE publisher_code='example_fa'"
        ).fetchone()
    assert scope is not None
    keys = [
        result.key
        for result in official_results(
            _default_parser(scope, CSV, {"url": "https://example-fa.org/results.csv"})
        )
    ]
    assert len(keys) == 2
    extraction = connection.execute(
        """INSERT INTO football.official_source_extractions (snapshot_id,adapter,
               extraction_version,records_seen,fixtures,results,exact_kickoffs,date_only_kickoffs)
           VALUES (%s,'FOOTBALL_DATA_CSV','test',2,2,2,0,2) RETURNING extraction_id""",
        (good,),
    ).fetchone()
    assert extraction is not None
    # One official result is bound to a MatchForge fixture; the other has no decision yet.
    connection.execute(
        """INSERT INTO football.official_result_decisions (publisher_code,scope_code,snapshot_id,
               extraction_id,official_match_key,fixture_id,outcome,score_basis,reason,evidence,
               decided_at)
           VALUES ('example_fa','premier',%s,%s,%s,%s,'CONFIRMED','REGULATION_90','test',
                   '{}'::jsonb,clock_timestamp())""",
        (good, extraction[0], keys[0], FIXTURE),
    )
    connection.execute(
        """UPDATE football.product_fixtures SET status='FINISHED',home_score=2,away_score=1,
               result_score_basis='REGULATION_90'
           WHERE fixture_id=%s""",
        (FIXTURE,),
    )

    report = official_coverage(connection, tmp_path)

    [measured] = [item for item in report["scopes"] if item["scope"] == "example_fa/premier"]
    [season] = measured["seasons"]
    assert season["season"] == "2030 (calendar)"
    assert (season["expected"], season["matched"], season["undecided"]) == (2, 1, 1)
    assert (season["matchforge_finished"], season["missing_lower_bound"]) == (1, 1)
    assert [item["reason"] for item in measured["unreadable_snapshots"]] == ["CHECKSUM"]
    assert report["denominator"] == "OFFICIAL_ORGANIZER_SCHEDULE"
    # The cup has fixtures but no official schedule: its denominator is unknown, not zero.
    assert str(CUP) not in {item["competition_id"] for item in report["scopes"]}
    assert str(LEAGUE) == measured["competition_id"]
    assert report["competitions_with_unknown_denominator"] >= 1
    # The report only reads.
    assert connection.execute(
        "SELECT count(*) FROM football.official_source_extractions WHERE snapshot_id=%s",
        (good,),
    ).fetchone() == (1,)


def test_enabled_scope_without_usable_results_has_unknown_denominator(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    before = official_coverage(connection, tmp_path)
    _admit(connection, "ENABLED")
    _snapshot(connection, tmp_path, CSV, "0" * 64)

    report = official_coverage(connection, tmp_path)

    [scope] = [item for item in report["scopes"] if item["scope"] == "example_fa/premier"]
    assert scope["expected"] is None
    assert scope["retained_snapshots"] == 1
    assert scope["seasons"] == []
    assert [item["reason"] for item in scope["unreadable_snapshots"]] == ["CHECKSUM"]
    assert report["competitions_measured"] == before["competitions_measured"]
    assert (
        report["competitions_with_unknown_denominator"]
        == before["competitions_with_unknown_denominator"]
    )
