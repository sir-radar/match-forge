"""R01/M01 ownership invariants: every table has one declared owner and every writer is declared."""

import json
from pathlib import Path

from scripts.v3_census import migration_tables, repository_writers

ROOT = Path(__file__).resolve().parents[1]
MATRIX = json.loads((ROOT / "config/v3-ownership-matrix.json").read_text())
RUNTIME_ROLE = {"go": "matchforge_api", "python": "matchforge_worker", "sql": "matchforge_worker"}


def test_every_migrated_table_has_exactly_one_declared_owner() -> None:
    tables = MATRIX["tables"]
    assert set(tables) == migration_tables(ROOT)
    for name, entry in tables.items():
        assert entry["domain"] in MATRIX["domains"], name
        assert entry["writer"] == "routine" or entry["writer"] in MATRIX["roles"], name
        if entry.get("legacy_writers"):
            assert entry["legacy_removal_phase"], name
            assert entry["writer"] not in entry["legacy_writers"], name


def test_tables_without_direct_runtime_writes_are_declared_explicitly() -> None:
    """direct_writes false is only for definer-routine tables; owner-written tables are the
    separately authorized science access boundary and audit tables only migrations write
    (kickoff_zone_repairs, filled once by 20261130041139; provider_model_input_fence, by
    20261205091210; resolution_disposition_transitions, seeded by 20261206150000), and
    standing_deletion_authorizations, written only through the owner's grant and revoke
    routines."""
    tables = MATRIX["tables"]
    for name, entry in tables.items():
        if "direct_writes" in entry:
            assert entry["writer"] == "routine" and entry["direct_writes"] is False, name
    owner_written = {n for n, e in tables.items() if e["writer"] == "matchforge_owner"}
    assert owner_written == {
        "science_access_boundaries",
        "kickoff_zone_repairs",
        "provider_model_input_fence",
        "resolution_disposition_transitions",
        "standing_deletion_authorizations",
    }


def test_runtime_writers_are_declared_owners_or_scheduled_legacy_writers() -> None:
    tables = MATRIX["tables"]
    undeclared = {
        f"{table}:{language}"
        for table, languages in repository_writers(ROOT, set(tables)).items()
        for language in languages
        if RUNTIME_ROLE[language]
        not in {tables[table]["writer"], *tables[table].get("legacy_writers", [])}
    }
    assert not undeclared, "Declare the writer in config/v3-ownership-matrix.json or route it"


def test_specialist_families_never_read_each_other() -> None:
    families = MATRIX["model_boundaries"]["families"]
    specialists = {name for name in families if name != "team_elo"}
    for name, family in families.items():
        assert name not in family["may_read"]
        assert specialists - {name} <= set(family["must_not_read"]), name
        assert not set(family["may_read"]) & set(family["must_not_read"]), name


def test_every_migration_table_is_declared() -> None:
    """A table without a declared writer gets no reviewed grants or routines."""
    from scripts.v3_census import migration_tables

    assert not migration_tables(ROOT) - set(MATRIX["tables"])


def test_a_release_whose_migration_table_is_undeclared_is_named(tmp_path: Path) -> None:
    from scripts.v3_roles import undeclared_tables

    migrations = tmp_path / "infrastructure/migrations"
    migrations.mkdir(parents=True)
    (migrations / "1_x.sql").write_text("CREATE TABLE football.matches (id int);")
    assert undeclared_tables(tmp_path, MATRIX) == []
    (migrations / "2_x.sql").write_text("CREATE TABLE football.forgotten (id int);")
    assert undeclared_tables(tmp_path, MATRIX) == ["forgotten"]
