#!/usr/bin/env python3
"""V3 R02: provision the scoped database roles of config/v3-ownership-matrix.json.

`plan` prints the SQL. `apply` runs it in one transaction on the target database.
`rollback` returns ownership to the bootstrap role and drops the scoped roles.
`--prefix` namespaces the roles (for example `mf_rehearsal_`) so a rehearsal on a
restored copy or a disposable database never touches the operating roles, which
are created only when G1 authorizes the operating rollout.

Writes follow the matrix: each table grants INSERT/UPDATE/DELETE to its writer
and listed legacy writers. Routine-owned tables grant writes to both runtimes
until R05/R06 move them behind owner-defined routines. No scoped role can run
DDL, TRUNCATE or own objects except the non-login owner, and the migration role
acts only through owner membership.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
MATRIX_PATH = ROOT / "config/v3-ownership-matrix.json"
SCHEMA = "football"
RUNTIMES = ("matchforge_api", "matchforge_worker")
READERS = ("matchforge_api", "matchforge_worker", "matchforge_read", "matchforge_recovery")
# Outcome-bearing domains stay closed to the evaluation role until an M10 pre-access receipt.
EVALUATION_DENIED_DOMAINS = {"results", "settlement"}
Statement = sql.Composed | sql.SQL


def load_matrix(path: Path = MATRIX_PATH) -> dict[str, Any]:
    return dict(json.loads(path.read_text()))


def writers(entry: Mapping[str, Any]) -> list[str]:
    if entry["writer"] == "routine":
        return list(RUNTIMES)
    return sorted({entry["writer"], *entry.get("legacy_writers", [])})


def _ident(name: str) -> sql.Identifier:
    return sql.Identifier(name)


def _table(name: str) -> sql.Composed:
    return sql.SQL("{}.{}").format(_ident(SCHEMA), _ident(name))


# Per-object transfer limited to this database's football schema and the Goose table.
# REASSIGN OWNED is avoided: it also moves shared objects such as other databases.
_TRANSFER = """
DO $transfer$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
                WHEN 'm' THEN 'MATERIALIZED VIEW' ELSE 'TABLE' END AS kind,
           c.oid::regclass::text AS obj
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE (n.nspname = 'football' OR (n.nspname = 'public' AND c.relname LIKE 'goose_db_version%%'))
      AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
      AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                      AND d.objid = c.oid AND d.deptype IN ('a', 'i', 'e'))
  LOOP
    EXECUTE format('ALTER %%s %%s OWNER TO %%I', r.kind, r.obj, {role});
  END LOOP;
  FOR r IN
    SELECT CASE p.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END AS kind,
           p.oid::regprocedure::text AS obj
    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = 'football' AND p.prokind IN ('f', 'p')
  LOOP
    EXECUTE format('ALTER %%s %%s OWNER TO %%I', r.kind, r.obj, {role});
  END LOOP;
  FOR r IN
    SELECT t.oid::regtype::text AS obj
    FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
    WHERE n.nspname = 'football' AND (t.typtype IN ('e', 'd', 'r', 'm')
      OR (t.typtype = 'c' AND (SELECT relkind FROM pg_class WHERE oid = t.typrelid) = 'c'))
  LOOP
    EXECUTE format('ALTER TYPE %%s OWNER TO %%I', r.obj, {role});
  END LOOP;
END
$transfer$
"""


def transfer_ownership(role: str) -> sql.Composed:
    return sql.SQL(_TRANSFER.replace("%%", "%")).format(role=sql.Literal(role))


def provision_statements(
    matrix: Mapping[str, Any], prefix: str, bootstrap: str, login_secret: Mapping[str, str]
) -> list[Statement]:
    role = {name: prefix + name for name in matrix["roles"]}
    owner = role["matchforge_owner"]
    out: list[Statement] = []
    for name, spec in matrix["roles"].items():
        login = (
            sql.SQL("LOGIN PASSWORD {}").format(sql.Literal(login_secret[name]))
            if spec["login"]
            else sql.SQL("NOLOGIN")
        )
        out.append(
            sql.SQL(
                "CREATE ROLE {} {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION"
                " NOINHERIT"
            ).format(_ident(role[name]), login)
        )
    out.append(
        sql.SQL("GRANT {} TO {} WITH INHERIT TRUE").format(
            _ident(owner), _ident(role["matchforge_migrate"])
        )
    )
    # The bootstrap role must stay able to manage, restore and roll back owner objects.
    out.append(sql.SQL("GRANT {} TO {}").format(_ident(owner), _ident(bootstrap)))
    out.append(sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(_ident(SCHEMA), _ident(owner)))
    out.append(transfer_ownership(owner))
    runtime_roles = [role[r] for r in READERS + ("matchforge_evaluation",)]
    out.append(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
            _ident(SCHEMA), sql.SQL(", ").join(map(_ident, runtime_roles))
        )
    )
    out.append(
        sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(
            _ident(SCHEMA), sql.SQL(", ").join(_ident(role[r]) for r in READERS)
        )
    )
    out.append(
        sql.SQL("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {} TO {}").format(
            _ident(SCHEMA), sql.SQL(", ").join(_ident(role[r]) for r in RUNTIMES)
        )
    )
    out.append(
        sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(
            _ident(SCHEMA), sql.SQL(", ").join(_ident(role[r]) for r in RUNTIMES)
        )
    )
    # The recovery role reads sequence state for backups; it cannot advance it.
    out.append(
        sql.SQL("GRANT SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(
            _ident(SCHEMA), _ident(role["matchforge_recovery"])
        )
    )
    out.append(
        sql.SQL("GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(
            _ident(role["matchforge_recovery"])
        )
    )
    out.append(
        sql.SQL("GRANT SELECT ON public.goose_db_version TO {}").format(
            sql.SQL(", ").join(_ident(role[r]) for r in READERS)
        )
    )
    for table, entry in sorted(matrix["tables"].items()):
        out.append(
            sql.SQL("GRANT INSERT, UPDATE, DELETE ON {} TO {}").format(
                _table(table), sql.SQL(", ").join(_ident(role[w]) for w in writers(entry))
            )
        )
        if entry["domain"] not in EVALUATION_DENIED_DOMAINS:
            out.append(
                sql.SQL("GRANT SELECT ON {} TO {}").format(
                    _table(table), _ident(role["matchforge_evaluation"])
                )
            )
        if entry["domain"] == "science":
            out.append(
                sql.SQL("GRANT INSERT ON {} TO {}").format(
                    _table(table), _ident(role["matchforge_evaluation"])
                )
            )
    # Views and the materialized view are read models.
    out.append(
        sql.SQL(
            "DO $$ DECLARE r record; BEGIN FOR r IN SELECT c.relname FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = {} AND"
            " c.relkind IN ('v','m') LOOP"
            " EXECUTE format('GRANT SELECT ON %I.%I TO %I', {}, r.relname, {});"
            " END LOOP; END $$"
        ).format(
            sql.Literal(SCHEMA), sql.Literal(SCHEMA), sql.Literal(role["matchforge_evaluation"])
        )
    )
    # Objects created by later migrations get read access; writes need a matrix entry.
    out.append(
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} GRANT SELECT ON TABLES TO {}"
        ).format(
            _ident(owner), _ident(SCHEMA), sql.SQL(", ").join(_ident(role[r]) for r in READERS)
        )
    )
    out.append(
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} GRANT EXECUTE ON FUNCTIONS TO {}"
        ).format(
            _ident(owner), _ident(SCHEMA), sql.SQL(", ").join(_ident(role[r]) for r in RUNTIMES)
        )
    )
    out.append(
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {}"
            " GRANT USAGE, SELECT ON SEQUENCES TO {}"
        ).format(
            _ident(owner), _ident(SCHEMA), sql.SQL(", ").join(_ident(role[r]) for r in RUNTIMES)
        )
    )
    out.append(
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} GRANT SELECT ON SEQUENCES TO {}"
        ).format(_ident(owner), _ident(SCHEMA), _ident(role["matchforge_recovery"]))
    )
    return out


def rollback_statements(matrix: Mapping[str, Any], prefix: str, bootstrap: str) -> list[Statement]:
    out: list[Statement] = [
        sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(_ident(SCHEMA), _ident(bootstrap)),
        transfer_ownership(bootstrap),
    ]
    for name in matrix["roles"]:
        out.append(sql.SQL("DROP OWNED BY {}").format(_ident(prefix + name)))
    for name in matrix["roles"]:
        out.append(sql.SQL("DROP ROLE {}").format(_ident(prefix + name)))
    return out


def run(conn: psycopg.Connection[Any], statements: Iterable[Statement]) -> None:
    with conn.transaction():
        for statement in statements:
            conn.execute(statement)


def _secrets(matrix: Mapping[str, Any]) -> dict[str, str]:
    """Read each login password from MATCHFORGE_DB_PASSWORD_<ROLE>; never from the matrix."""
    found = {}
    for name, spec in matrix["roles"].items():
        if spec["login"]:
            variable = f"MATCHFORGE_DB_PASSWORD_{name.removeprefix('matchforge_').upper()}"
            if not os.environ.get(variable):
                raise SystemExit(f"{variable} is required")
            found[name] = os.environ[variable]
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "apply", "rollback"))
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--prefix", help="role name prefix, e.g. mf_rehearsal_")
    target.add_argument(
        "--operating", action="store_true", help="the unprefixed operating roles (G1 rollout)"
    )
    parser.add_argument(
        "--lock-timeout", default="5s", help="fail instead of queueing behind live work"
    )
    args = parser.parse_args(argv)
    if args.operating:
        args.prefix = ""
    elif not args.prefix.endswith("_") or not args.prefix.isidentifier():
        parser.error("--prefix must be an identifier ending in _")
    matrix = load_matrix()
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True, application_name="matchforge-v3-roles") as conn:
        bootstrap = str(conn.execute("SELECT current_user").fetchone()[0])  # type: ignore[index]
        if args.action == "rollback":
            statements = rollback_statements(matrix, args.prefix, bootstrap)
        else:
            secrets = (
                _secrets(matrix)
                if args.action == "apply"
                else {n: "<secret>" for n, s in matrix["roles"].items() if s["login"]}
            )
            statements = provision_statements(matrix, args.prefix, bootstrap, secrets)
        if args.action == "plan":
            for statement in statements:
                sys.stdout.write(statement.as_string(conn) + ";\n")
            return 0
        conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(args.lock_timeout)))
        run(conn, statements)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
