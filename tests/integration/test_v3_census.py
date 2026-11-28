import json
import os
from pathlib import Path

import psycopg
import pytest

from scripts import v3_census

DATABASE_URL = os.environ["TEST_DATABASE_URL"]


def test_census_receipt_matches_migrated_catalogue_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    output = tmp_path / "census.json"

    assert v3_census.main(["--output", str(output)]) == 0
    receipt = json.loads(output.read_text())

    with psycopg.connect(DATABASE_URL) as conn:
        tables = conn.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'football'"
        ).fetchone()
        head = conn.execute(
            "SELECT max(version_id) FROM goose_db_version WHERE is_applied"
        ).fetchone()
    db = receipt["database"]
    assert receipt["contract"] == "MatchForgeV3CensusV1"
    assert sum(r["kind"] == "r" for r in db["relations"]) == tables[0]
    assert db["migrations"]["head"] == head[0]
    assert db["lifecycle"]["served_fixtures"] == 0
    # Known writers are found in runtime code and in live routines.
    assert "product_fixtures" in receipt["repository"]["writers"]
    assert db["routine_writers"]
    # R01: the ownership matrix covers exactly the migrated catalogue.
    matrix = json.loads(Path("config/v3-ownership-matrix.json").read_text())
    assert set(matrix["tables"]) == {r["name"] for r in db["relations"] if r["kind"] == "r"}
    # M00: lineage is measured on the empty database and dispositions mirror project status.
    assert db["model_lineage"]["cutoffs"]["forecasts"] == 0
    status = json.loads(Path("docs/project-status.json").read_text())
    dispositions = receipt["repository"]["scientific_dispositions"]
    assert len(dispositions["tracks"]) == len(status["evaluation_tracks"])
    privileged = all(r["superuser"] or r["bypass_rls"] for r in db["login_roles"])
    assert ("R00-F01" in {f["id"] for f in receipt["findings"]}) == privileged


def test_census_connection_rejects_writes() -> None:
    with (
        v3_census.open_read_only(DATABASE_URL) as conn,
        pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
    ):
        conn.execute("CREATE TABLE football.v3_census_probe (id int)")
