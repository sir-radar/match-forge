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
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            api.execute("CREATE TABLE football.r02_probe (id int)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            api.execute("TRUNCATE football.matches")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            api.execute("DELETE FROM football.matches")
        assert api.execute("SELECT count(*) FROM football.matches").fetchone() == (0,)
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
        # No boundary is authorized yet: every call is refused.
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="no scientific access"):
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
