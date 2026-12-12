"""R02: scoped roles from the ownership matrix enforce writers, deny DDL and roll back cleanly."""

import os
import secrets
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from scripts import v3_roles

URL = os.environ["TEST_DATABASE_URL"]
MATRIX = v3_roles.load_matrix()
PREFIX = f"mf_t{os.getpid()}_"


def _role(name: str) -> str:
    return PREFIX + name


@pytest.fixture(scope="module")
def provisioned() -> Iterator[dict[str, str]]:
    passwords = {n: secrets.token_hex(16) for n, s in MATRIX["roles"].items() if s["login"]}
    with psycopg.connect(URL, autocommit=True) as conn:
        bootstrap = str(conn.execute("SELECT current_user").fetchone()[0])  # type: ignore[index]
        v3_roles.run(conn, v3_roles.provision_statements(MATRIX, PREFIX, bootstrap, passwords))
    try:
        yield passwords
    finally:
        with psycopg.connect(URL, autocommit=True) as conn:
            v3_roles.run(conn, v3_roles.rollback_statements(MATRIX, PREFIX, bootstrap))
            left = conn.execute(
                "SELECT count(*) FROM pg_roles WHERE rolname LIKE %s", (PREFIX + "%",)
            ).fetchone()
            owners = conn.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'football' AND pg_get_userbyid(c.relowner) <> %s",
                (bootstrap,),
            ).fetchone()
        assert left == (0,) and owners == (0,)


def _connect(name: str, passwords: dict[str, str]) -> psycopg.Connection[Any]:
    return psycopg.connect(
        make_conninfo(URL, user=_role(name), password=passwords[name]), autocommit=True
    )


def test_roles_are_unprivileged_and_own_nothing_but_the_owner(
    provisioned: dict[str, str],
) -> None:
    with psycopg.connect(URL) as conn:
        privileged = conn.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname LIKE %s AND (rolsuper OR rolcreatedb"
            " OR rolcreaterole OR rolbypassrls OR rolreplication)",
            (PREFIX + "%",),
        ).fetchone()
        owners = conn.execute(
            "SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'football'"
        ).fetchall()
    assert privileged == (0,)
    assert owners == [(_role("matchforge_owner"),)]


def test_every_table_grants_writes_exactly_to_its_declared_writers(
    provisioned: dict[str, str],
) -> None:
    candidates = ("matchforge_api", "matchforge_worker", "matchforge_read", "matchforge_evaluation")
    with psycopg.connect(URL) as conn:
        for table, entry in MATRIX["tables"].items():
            expected = set(v3_roles.writers(entry))
            if entry["domain"] == "science":
                expected.add("matchforge_evaluation")
            granted = {
                name
                for name in candidates
                if conn.execute(
                    "SELECT has_table_privilege(%s, %s, 'INSERT')",
                    (_role(name), f"football.{table}"),
                ).fetchone()
                == (True,)
            }
            assert granted == expected, table


def test_runtime_roles_cannot_run_ddl_truncate_or_cross_domain_writes(
    provisioned: dict[str, str],
) -> None:
    api_only = next(
        t
        for t, e in MATRIX["tables"].items()
        if e["writer"] == "matchforge_api" and not e.get("legacy_writers")
    )
    with _connect("matchforge_api", provisioned) as api:
        # The shard's shared database may already hold rows from earlier test files.
        before = api.execute("SELECT count(*) FROM football.matches").fetchone()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            api.execute("CREATE TABLE football.r02_probe (id int)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            api.execute("TRUNCATE football.matches")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            api.execute("DELETE FROM football.matches")
        assert api.execute("SELECT count(*) FROM football.matches").fetchone() == before
    with (
        _connect("matchforge_worker", provisioned) as worker,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        worker.execute(f"DELETE FROM football.{api_only}")
    with (
        _connect("matchforge_read", provisioned) as read,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        read.execute("UPDATE football.matches SET id = id")
    results = next(t for t, e in MATRIX["tables"].items() if e["domain"] == "results")
    with (
        _connect("matchforge_evaluation", provisioned) as evaluation,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        evaluation.execute(f"SELECT 1 FROM football.{results} LIMIT 1")


def test_migration_role_creates_owner_objects_readable_by_runtimes(
    provisioned: dict[str, str],
) -> None:
    with _connect("matchforge_migrate", provisioned) as migrate:
        migrate.execute(f"SET ROLE {_role('matchforge_owner')}")
        migrate.execute("CREATE TABLE football.r02_new_table (id int)")
    try:
        with _connect("matchforge_api", provisioned) as api:
            assert api.execute("SELECT count(*) FROM football.r02_new_table").fetchone() == (0,)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                api.execute("INSERT INTO football.r02_new_table VALUES (1)")
    finally:
        with psycopg.connect(URL, autocommit=True) as conn:
            conn.execute("DROP TABLE football.r02_new_table")


def test_recovery_role_takes_a_complete_backup_without_write_access(
    provisioned: dict[str, str],
) -> None:
    database = str(psycopg.conninfo.conninfo_to_dict(URL)["dbname"])
    dump = subprocess.run(
        [
            str(Path(__file__).parents[2] / "scripts/compose.sh"),
            "exec",
            "-T",
            "-e",
            f"PGPASSWORD={provisioned['matchforge_recovery']}",
            "postgres",
            "pg_dump",
            "-h",
            "127.0.0.1",
            "-U",
            _role("matchforge_recovery"),
            "-Fc",
            database,
        ],
        capture_output=True,
        check=False,
    )
    assert dump.returncode == 0, dump.stderr.decode()
    listing = subprocess.run(
        [
            str(Path(__file__).parents[2] / "scripts/compose.sh"),
            "exec",
            "-T",
            "postgres",
            "pg_restore",
            "--list",
        ],
        input=dump.stdout,
        capture_output=True,
        check=True,
    ).stdout.decode()
    data = {line.split()[-2] for line in listing.splitlines() if " TABLE DATA football " in line}
    assert data == set(MATRIX["tables"])
    assert " TABLE DATA public goose_db_version " in listing
    with _connect("matchforge_recovery", provisioned) as recovery:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            recovery.execute("INSERT INTO football.matches DEFAULT VALUES")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            recovery.execute("SELECT nextval('public.goose_db_version_id_seq')")


def test_worker_refreshes_the_read_model_only_through_the_owner_function(
    provisioned: dict[str, str],
) -> None:
    with _connect("matchforge_worker", provisioned) as worker:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker.execute("REFRESH MATERIALIZED VIEW football.fixture_read_model")
        # Rolled back so the shared test database keeps an unbuilt projection.
        with worker.transaction(force_rollback=True):
            worker.execute("SELECT football.refresh_fixture_read_model()")
    with (
        _connect("matchforge_read", provisioned) as read,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        read.execute("SELECT football.refresh_fixture_read_model()")


def test_only_the_api_records_owner_confirmations(provisioned: dict[str, str]) -> None:
    """Provider Integrity Center, owner confirmations: only matchforge_api may execute the
    writer, and no runtime may insert into the table directly."""
    signature = "football.record_owner_confirmation(text, jsonb, jsonb, timestamptz)"
    with psycopg.connect(URL) as conn:
        allowed = {
            name: conn.execute(
                "SELECT has_function_privilege(%s, %s, 'EXECUTE'),"
                " has_table_privilege(%s, 'football.owner_confirmations', 'INSERT')",
                (_role(name), signature, _role(name)),
            ).fetchone()
            for name in ("matchforge_api", "matchforge_worker", "matchforge_read")
        }
    assert allowed == {
        "matchforge_api": (True, False),
        "matchforge_worker": (False, False),
        "matchforge_read": (False, False),
    }


def test_evaluation_role_reads_only_science_and_the_boundary_checked_routine(
    provisioned: dict[str, str],
) -> None:
    """M15: deny-by-default label isolation, including views (they run as their owner)."""
    evaluation = _role("matchforge_evaluation")
    science = set(v3_roles.science_tables(MATRIX))
    with psycopg.connect(URL) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'football' AND c.relkind IN ('r', 'p')
                     AND has_table_privilege(%s, c.oid, 'SELECT')""",
                (evaluation,),
            ).fetchall()
        }
        outcome_views = conn.execute(
            """SELECT DISTINCT c.relname FROM pg_class c
               JOIN pg_namespace n ON n.oid = c.relnamespace
               JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
               WHERE n.nspname = 'football' AND c.relkind IN ('v', 'm')
                 AND has_table_privilege(%s, c.oid, 'SELECT')
                 AND a.attname ~ '(score|goals|result|settlement|outcome|correct|won)'""",
            (evaluation,),
        ).fetchall()
    assert tables <= science and "product_fixtures" not in tables
    assert outcome_views == []
    with _connect("matchforge_evaluation", provisioned) as conn:
        for relation in (
            "product_fixtures",
            "product_team_match_history",
            "product_eligible_match_history",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"SELECT 1 FROM football.{relation} LIMIT 1")
        args = ("00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002")
        # Data after the authorized boundary (2025-06-30) is refused.
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="scientific access"):
            conn.execute(
                "SELECT * FROM football.science_qualified_history(%s, %s, now(), now())", args
            )
    with psycopg.connect(URL, autocommit=True) as admin:
        boundary = admin.execute(
            """INSERT INTO football.science_access_boundaries
                   (label_cutoff, authorization_reference)
               VALUES (now() - interval '30 days', 'test-only') RETURNING boundary_id"""
        ).fetchone()
        assert boundary is not None
        try:
            with _connect("matchforge_evaluation", provisioned) as conn:
                conn.execute(
                    "SELECT * FROM football.science_qualified_history("
                    "%s, %s, now() - interval '31 days', now() - interval '31 days')",
                    args,
                ).fetchall()
                with pytest.raises(psycopg.errors.InsufficientPrivilege, match="must not follow"):
                    conn.execute(
                        "SELECT * FROM football.science_qualified_history(%s, %s, now(), now())",
                        args,
                    )
            # A recorded boundary can never be edited.
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute("UPDATE football.science_access_boundaries SET label_cutoff = now()")
        finally:
            admin.execute("ALTER TABLE football.science_access_boundaries DISABLE TRIGGER USER")
            admin.execute(
                "DELETE FROM football.science_access_boundaries WHERE boundary_id = %s", boundary
            )
            admin.execute("ALTER TABLE football.science_access_boundaries ENABLE TRIGGER USER")


R13_TABLES = {
    "official_source_scopes": "matchforge_worker",
    "official_source_events": "matchforge_worker",
    "official_source_publishers": "matchforge_worker",
    "official_source_settings": "matchforge_api",
    "external_source_settings": "matchforge_api",
    "external_source_versions": "matchforge_api",
    "rivalry_definitions": "matchforge_worker",
    "rivalry_events": "matchforge_worker",
    "rivalry_link_suggestions": "matchforge_worker",
    "rivalry_team_bindings": "matchforge_worker",
}


def test_r13_tables_have_one_writer_and_the_other_runtime_uses_owner_routines(
    provisioned: dict[str, str],
) -> None:
    """R13: no legacy writer is left; the other runtime is denied direct writes and row
    locks, and its owner routines write and lock on its behalf."""
    for table, writer in R13_TABLES.items():
        entry = MATRIX["tables"][table]
        assert entry["writer"] == writer and "legacy_writers" not in entry, table
        other = "matchforge_api" if writer == "matchforge_worker" else "matchforge_worker"
        with _connect(other, provisioned) as conn:
            for statement in (
                f"DELETE FROM football.{table}",
                f"UPDATE football.{table} SET {_first_column(table)} = {_first_column(table)}",
                f"SELECT 1 FROM football.{table} LIMIT 1 FOR UPDATE",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(statement)
    with _connect("matchforge_api", provisioned) as api, api.transaction(force_rollback=True):
        api.execute(
            "SELECT football.official_source_admin_create_publisher("
            "'r13_probe','R13 probe','EUROPE','GB','https://r13.example','r13.example',"
            "ARRAY['https://r13.example/about'],NULL)"
        )
        api.execute(
            "SELECT football.official_source_admin_propose_scope("
            "'r13_probe','league','League','https://r13.example/league','Proposed by Admin.',"
            "ARRAY['https://r13.example/a'],NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL)"
        )
        locked = api.execute(
            "SELECT * FROM football.official_source_admin_lock_scope('r13_probe','league')"
        ).fetchone()
        assert locked == ("INSPECTION_REQUIRED", 1, None, None)
        api.execute(
            "SELECT football.official_source_admin_set_status("
            "'r13_probe','league','MAPPING_REQUIRED','ADMIN_MAPPING','Map it.')"
        )
        api.execute(
            "SELECT football.official_source_admin_record_event("
            "'r13_probe','league','MAP','INSPECTION_REQUIRED','MAPPING_REQUIRED','admin','r','{}')"
        )
        assert api.execute(
            "SELECT status, revision FROM football.official_source_scopes"
            " WHERE publisher_code='r13_probe'"
        ).fetchone() == ("MAPPING_REQUIRED", 2)
        team = "00000000-0000-0000-0000-0000000000a1"
        assert api.execute(
            "SELECT football.rivalry_admin_decide_binding('release','club',%s,'','admin')", (team,)
        ).fetchone() == (0,)
        assert api.execute("SELECT * FROM football.rivalry_admin_lock('absent')").fetchone() is None
        # The API still writes the tables it owns directly.
        api.execute("UPDATE football.official_source_settings SET discovery_enabled = false")
    with (
        _connect("matchforge_worker", provisioned) as worker,
        worker.transaction(force_rollback=True),
    ):
        worker.execute("SELECT football.official_source_record_catalog(%s)", ("a" * 64,))
        assert worker.execute(
            "SELECT catalog_sha256 FROM football.official_source_settings"
        ).fetchone() == ("a" * 64,)
        assert (
            worker.execute("SELECT * FROM football.external_source_lock('absent', true)").fetchone()
            is None
        )
        worker.execute(
            "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor)"
            " VALUES ('RIVALRY','r13','PROBE','worker')"
        )


def _first_column(table: str) -> str:
    with psycopg.connect(URL) as conn:
        row = conn.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0"
            " AND NOT attisdropped AND attidentity = '' AND attgenerated = ''"
            " ORDER BY attnum LIMIT 1",
            (f"football.{table}",),
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_grants_rederive_runtime_writes_from_the_matrix(provisioned: dict[str, str]) -> None:
    """`scripts/v3_roles.py grants` revokes a stale legacy write and keeps every writer."""
    api, worker = _role("matchforge_api"), _role("matchforge_worker")
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute(f"GRANT INSERT, UPDATE, DELETE ON football.rivalry_events TO {api}")
        v3_roles.run(conn, v3_roles.write_grant_statements(MATRIX, PREFIX))
        for role, expected in ((api, False), (worker, True)):
            assert conn.execute(
                "SELECT has_table_privilege(%s, 'football.rivalry_events', 'INSERT')", (role,)
            ).fetchone() == (expected,)
    test_every_table_grants_writes_exactly_to_its_declared_writers(provisioned)


POST_G1_TABLES = {
    "science_access_boundaries": set(),
    "science_evaluation_reservations": set(),
    "native_identity_states": set(),
    "native_latest_mapping_decisions": set(),
    "product_fixture_effects": set(),
    "runtime_model_scopes": {"matchforge_worker"},
    "identity_reconciliation_outcomes": {"matchforge_worker"},
}


def test_definer_and_owner_written_tables_grant_no_runtime_writes(
    provisioned: dict[str, str],
) -> None:
    """Tables written only by definer routines or an owner authorization (M10_PRE) give no
    runtime a direct write, and `grants-check` reports drift until `grants` removes it."""
    api, worker = _role("matchforge_api"), _role("matchforge_worker")
    with psycopg.connect(URL, autocommit=True) as conn:
        for table, expected in POST_G1_TABLES.items():
            assert set(v3_roles.writers(MATRIX["tables"][table])) == expected, table
            for runtime in v3_roles.RUNTIMES:
                for privilege in v3_roles.WRITE_PRIVILEGES:
                    assert conn.execute(
                        "SELECT has_table_privilege(%s, %s, %s)",
                        (_role(runtime), f"football.{table}", privilege),
                    ).fetchone() == (runtime in expected,), (table, runtime, privilege)
        assert v3_roles.write_grant_drift(conn, MATRIX, PREFIX) == {}
        conn.execute(f"GRANT INSERT ON football.science_access_boundaries TO {worker}")
        conn.execute(f"REVOKE DELETE ON football.runtime_model_scopes FROM {worker}")
        conn.execute(f"GRANT UPDATE ON football.native_identity_states TO {api}")
        assert v3_roles.write_grant_drift(conn, MATRIX, PREFIX) == {
            "native_identity_states": {"revoke:matchforge_api": ["UPDATE"]},
            "runtime_model_scopes": {"grant:matchforge_worker": ["DELETE"]},
            "science_access_boundaries": {"revoke:matchforge_worker": ["INSERT"]},
        }
        v3_roles.run(conn, v3_roles.write_grant_statements(MATRIX, PREFIX))
        assert v3_roles.write_grant_drift(conn, MATRIX, PREFIX) == {}


def test_release_reconciliation_restores_a_migration_table_missing_its_writer_grant(
    provisioned: dict[str, str],
) -> None:
    """A migration that forgot the worker's GRANT (provider_history_requalification, 5 Dec)
    left every PUBLIC_REPORTS run failing; the release agent's reconciliation repairs only
    the drift, and leaves nothing to do on the next release."""
    worker = _role("matchforge_worker")
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute(
            "REVOKE INSERT, UPDATE, DELETE ON football.provider_history_requalification"
            f" FROM {worker}"
        )
        assert v3_roles.reconcile_write_grants(conn, MATRIX, PREFIX) == {
            "provider_history_requalification": {
                "grant:matchforge_worker": ["INSERT", "UPDATE", "DELETE"]
            }
        }
        assert v3_roles.reconcile_write_grants(conn, MATRIX, PREFIX) == {}


def test_a_migration_applied_as_the_bootstrap_role_is_detected_and_repaired(
    provisioned: dict[str, str],
) -> None:
    """20261211032653 ran as the bootstrap role: no reader grants, so settlement failed with
    42501 and pg_dump refused the whole database until the table was re-owned."""
    with psycopg.connect(URL, autocommit=True) as conn:
        assert v3_roles.object_drift(conn, MATRIX, PREFIX).problems() == []
        bootstrap = str(conn.execute("SELECT current_user").fetchone()[0])  # type: ignore[index]
        conn.execute("CREATE TABLE football.ungoverned_probe (id int)")
        conn.execute(
            "CREATE FUNCTION football.ungoverned_probe_fn() RETURNS int LANGUAGE sql AS 'SELECT 1'"
        )
        try:
            drift = v3_roles.object_drift(conn, MATRIX, PREFIX)
            assert drift.misowned == [
                ("FUNCTION", "football.ungoverned_probe_fn()", bootstrap),
                ("TABLE", "football.ungoverned_probe", bootstrap),
            ]
            assert {role for _, _, role in drift.unreadable} == {
                _role(name) for name in v3_roles.READERS
            }
            assert drift.undeclared == ["ungoverned_probe"]
            v3_roles.run(conn, v3_roles.object_repair_statements(drift, PREFIX))
            repaired = v3_roles.object_drift(conn, MATRIX, PREFIX)
            # The matrix entry is a reviewed decision, so the repair never invents one.
            assert (repaired.misowned, repaired.unreadable) == ([], [])
            assert repaired.undeclared == ["ungoverned_probe"]
            with _connect("matchforge_recovery", provisioned) as recovery:
                assert recovery.execute(
                    "SELECT count(*) FROM football.ungoverned_probe"
                ).fetchone() == (0,)
        finally:
            conn.execute("DROP TABLE football.ungoverned_probe")
            conn.execute("DROP FUNCTION football.ungoverned_probe_fn()")


def test_only_the_owner_role_may_apply_migrations_where_the_roles_exist(
    provisioned: dict[str, str],
) -> None:
    with psycopg.connect(URL) as conn:
        refusal = v3_roles.migration_role_refusal(conn, PREFIX)
        assert refusal is not None and "release agent" in refusal
        assert v3_roles.migration_role_refusal(conn, "absent_") is None
    with _connect("matchforge_migrate", provisioned) as migrate:
        migrate.execute(f"SET ROLE {_role('matchforge_owner')}")
        assert v3_roles.migration_role_refusal(migrate, PREFIX) is None
