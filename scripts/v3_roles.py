#!/usr/bin/env python3
"""V3 R02: provision the scoped database roles of config/v3-ownership-matrix.json.

`plan` prints the SQL. `apply` runs it in one transaction on the target database.
`rollback` returns ownership to the bootstrap role and drops the scoped roles.
`grants` re-derives only the runtime roles' table write grants from the matrix, for
an existing rollout whose writers changed (for example V3 R13 removing legacy writers).
`grants-check` compares the live runtime write grants with the matrix, read-only, and
exits 1 on any difference; run it before `grants` to see what a re-derive would change.
`--prefix` namespaces the roles (for example `mf_rehearsal_`) so a rehearsal on a
restored copy or a disposable database never touches the operating roles, which
are created only when G1 authorizes the operating rollout.

Writes follow the matrix: each table grants INSERT/UPDATE/DELETE to its writer
and listed legacy writers. Routine-owned tables grant writes to both runtimes
until R05/R06 move them behind owner-defined routines; a routine table marked
`"direct_writes": false` is already written only by owner-defined (SECURITY DEFINER)
routines or triggers and grants no runtime writes. A table whose writer is
`matchforge_owner` is written only by a separately authorized owner action (for
example the M10_PRE science access boundary) and grants no runtime writes. No
scoped role can run DDL, TRUNCATE or own objects except the non-login owner, and
the migration role acts only through owner membership.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
MATRIX_FILE = "config/v3-ownership-matrix.json"
MATRIX_PATH = ROOT / MATRIX_FILE
SCHEMA = "football"
RUNTIMES = ("matchforge_api", "matchforge_worker")
READERS = ("matchforge_api", "matchforge_worker", "matchforge_read", "matchforge_recovery")
# The evaluation role is deny-by-default (V3 M15): outcomes live in core, analytics,
# evidence and results tables alike, so it reads only its own science tables and reaches
# qualified facts solely through the boundary-checked science routine.
EVALUATION_READABLE_DOMAINS = {"science"}
# Outcome-free metadata the evaluation role must still read: the authoritative-database
# marker that every database-isolation guard checks before it trusts a connection.
EVALUATION_METADATA_TABLES = ("storage_protections",)
# Routines the worker never executes: the owner's confirmation is recorded only by
# POST /v1/admin/owner-confirmations (provider-integrity-center.md, Owner confirmations),
# and only the owner grants or revokes the standing deletion authorization, never the
# worker that deletes (AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1).
API_ONLY_ROUTINES = (
    "record_owner_confirmation(text, jsonb, jsonb, timestamp with time zone)",
    "grant_standing_deletion_authorization(text, text)",
    "revoke_standing_deletion_authorization(text)",
)
SCIENCE_ROUTINES = (
    "science_qualified_history(uuid, uuid, timestamp with time zone, timestamp with time zone)",
    "reserve_science_evaluation(text, text, text, jsonb, timestamp with time zone)",
    "science_match_window(timestamp with time zone, timestamp with time zone)",
    "science_qualified_history_many(integer[], uuid[], uuid[], timestamp with time zone[], "
    "timestamp with time zone)",
)
Statement = sql.Composed | sql.SQL


def load_matrix(path: Path = MATRIX_PATH) -> dict[str, Any]:
    return dict(json.loads(path.read_text()))


def writers(entry: Mapping[str, Any]) -> list[str]:
    """The runtime roles granted direct INSERT/UPDATE/DELETE on a table."""
    if entry["writer"] == "matchforge_owner":
        return []
    if entry["writer"] == "routine":
        return [] if entry.get("direct_writes") is False else list(RUNTIMES)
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
    # Migrations run as the migrate login with role=owner. Without stats access that
    # session cannot read its own pg_stat_activity row, and lock-observing triggers fail.
    out.append(sql.SQL("GRANT pg_read_all_stats TO {} WITH INHERIT TRUE").format(_ident(owner)))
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
        if writers(entry):
            out.append(
                sql.SQL("GRANT INSERT, UPDATE, DELETE ON {} TO {}").format(
                    _table(table), sql.SQL(", ").join(_ident(role[w]) for w in writers(entry))
                )
            )
        if entry["domain"] == "science":
            out.append(
                sql.SQL("GRANT INSERT ON {} TO {}").format(
                    _table(table), _ident(role["matchforge_evaluation"])
                )
            )
    # Views and the materialized view are read models. The evaluation role reads one only
    # if nothing it depends on, directly or through other views, is an outcome-bearing table
    # or a function (function bodies are not tracked as dependencies); all others are revoked.
    out.extend(evaluation_access_statements(matrix, role["matchforge_evaluation"]))
    # A database at an earlier migration may not have the routine yet; revoke it if present.
    for routine in API_ONLY_ROUTINES:
        out.append(
            sql.SQL(
                "DO $revoke$ BEGIN IF to_regprocedure({sig}) IS NOT NULL THEN"
                " EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM %I', {sig}, {role});"
                " END IF; END $revoke$"
            ).format(
                sig=sql.Literal(f"{SCHEMA}.{routine}"),
                role=sql.Literal(role["matchforge_worker"]),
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


def write_grant_statements(matrix: Mapping[str, Any], prefix: str) -> list[Statement]:
    """Revoke every runtime table write, then grant each table's declared writers again.

    Run in one transaction, so no table is ever left without its writer. Writes to a
    table's other runtime then go only through its owner routines.
    """
    runtimes = sql.SQL(", ").join(_ident(prefix + r) for r in RUNTIMES)
    out: list[Statement] = []
    for table, entry in sorted(matrix["tables"].items()):
        out.append(
            sql.SQL("REVOKE INSERT, UPDATE, DELETE ON {} FROM {}").format(_table(table), runtimes)
        )
        if writers(entry):
            out.append(
                sql.SQL("GRANT INSERT, UPDATE, DELETE ON {} TO {}").format(
                    _table(table), sql.SQL(", ").join(_ident(prefix + w) for w in writers(entry))
                )
            )
    return out


WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE")


def write_grant_drift(
    conn: psycopg.Connection[Any], matrix: Mapping[str, Any], prefix: str
) -> dict[str, dict[str, list[str]]]:
    """Per table, the runtime write privileges a `grants` run would add or revoke."""
    drift: dict[str, dict[str, list[str]]] = {}
    for table, entry in sorted(matrix["tables"].items()):
        expected = set(writers(entry))
        changes: dict[str, list[str]] = {}
        for runtime in RUNTIMES:
            held = [
                p
                for p in WRITE_PRIVILEGES
                if conn.execute(
                    "SELECT has_table_privilege(%s, %s, %s)",
                    (prefix + runtime, f"{SCHEMA}.{table}", p),
                ).fetchone()
                == (True,)
            ]
            wanted = list(WRITE_PRIVILEGES) if runtime in expected else []
            add = [p for p in wanted if p not in held]
            revoke = [p for p in held if p not in wanted]
            if add:
                changes[f"grant:{runtime}"] = add
            if revoke:
                changes[f"revoke:{runtime}"] = revoke
        if changes:
            drift[table] = changes
    return drift


def reconcile_write_grants(
    conn: psycopg.Connection[Any], matrix: Mapping[str, Any], prefix: str
) -> dict[str, dict[str, list[str]]]:
    """Grant or revoke only the drifted runtime writes, in one transaction; return the drift.

    Migrations that add a worker-written table without its GRANT left the scoped
    worker failing with permission denied until someone ran `grants` by hand. The
    release agent calls this after every migration so the matrix stays authoritative.
    """
    drift = write_grant_drift(conn, matrix, prefix)
    statements: list[Statement] = []
    for table, changes in drift.items():
        for change, privileges in sorted(changes.items()):
            action, runtime = change.split(":", 1)
            template = "GRANT {} ON {} TO {}" if action == "grant" else "REVOKE {} ON {} FROM {}"
            statements.append(
                sql.SQL(template).format(
                    sql.SQL(", ").join(sql.SQL(p) for p in privileges),
                    _table(table),
                    _ident(prefix + runtime),
                )
            )
    if statements:
        run(conn, statements)
    return drift


# Objects a migration creates belong to matchforge_owner, whose default privileges give the
# runtime, read and recovery roles their access. One applied as another role (Goose run by
# hand as the bootstrap role, 20261211032653 on 11 December 2026) gets neither: settlement
# failed with 42501 and every full backup stopped. Aggregates are outside the transfer.
_MISOWNED = """
SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
            WHEN 'm' THEN 'MATERIALIZED VIEW' ELSE 'TABLE' END AS kind,
       format('%%I.%%I', %(schema)s::text, c.relname) AS object,
       pg_get_userbyid(c.relowner)::text AS owner
FROM pg_class c
WHERE c.relnamespace = %(schema)s::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
  AND c.relowner <> (SELECT oid FROM pg_roles WHERE rolname = %(owner)s)
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                  AND d.objid = c.oid AND d.deptype IN ('a', 'i', 'e'))
UNION ALL
SELECT CASE p.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END,
       format('%%I.%%I(%%s)', %(schema)s::text, p.proname,
              pg_get_function_identity_arguments(p.oid)), pg_get_userbyid(p.proowner)::text
FROM pg_proc p
WHERE p.pronamespace = %(schema)s::regnamespace AND p.prokind IN ('f', 'p')
  AND p.proowner <> (SELECT oid FROM pg_roles WHERE rolname = %(owner)s)
ORDER BY 1, 2
"""
_UNREADABLE = """
SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END AS kind,
       format('%%I.%%I', %(schema)s::text, c.relname) AS object, r.rolname::text AS reader
FROM pg_class c JOIN pg_roles r ON r.rolname = ANY(%(readers)s)
WHERE c.relnamespace = %(schema)s::regnamespace
  AND CASE WHEN c.relkind = 'S'
           THEN r.rolname = %(recovery)s AND NOT has_sequence_privilege(r.oid, c.oid, 'SELECT')
           WHEN c.relkind IN ('r', 'p', 'v', 'm')
           THEN NOT has_table_privilege(r.oid, c.oid, 'SELECT')
           ELSE false END
ORDER BY 2, 3
"""


@dataclass(frozen=True)
class ObjectDrift:
    """Schema objects outside the governed ownership and read access."""

    misowned: list[tuple[str, str, str]]
    unreadable: list[tuple[str, str, str]]
    undeclared: list[str]

    def problems(self) -> list[str]:
        return [
            *(f"{name} is owned by {owner}" for _, name, owner in self.misowned),
            *(f"{role} cannot read {name}" for _, name, role in self.unreadable),
            *(f"{SCHEMA}.{name} is missing from {MATRIX_FILE}" for name in self.undeclared),
        ]


def role_split(conn: psycopg.Connection[Any], prefix: str) -> bool:
    """Whether this database's server has the scoped roles (a plain dev server has none)."""
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s)", (prefix + "matchforge_owner",)
    ).fetchone()
    return row == (True,)


def object_drift(
    conn: psycopg.Connection[Any], matrix: Mapping[str, Any], prefix: str
) -> ObjectDrift:
    """Read-only: every object a migration left without its governed owner, readers or
    declared writer. Empty where the role split is not provisioned."""
    if not role_split(conn, prefix):
        return ObjectDrift([], [], [])
    parameters = {
        "schema": SCHEMA,
        "owner": prefix + "matchforge_owner",
        "readers": [prefix + r for r in READERS],
        "recovery": prefix + "matchforge_recovery",
    }
    tables = conn.execute(
        "SELECT relname::text FROM pg_class WHERE relnamespace = %s::regnamespace"
        " AND relkind IN ('r', 'p') AND NOT relispartition ORDER BY 1",
        (SCHEMA,),
    ).fetchall()
    return ObjectDrift(
        [(str(k), str(n), str(o)) for k, n, o in conn.execute(_MISOWNED, parameters)],
        [(str(k), str(n), str(r)) for k, n, r in conn.execute(_UNREADABLE, parameters)],
        [str(name) for (name,) in tables if name not in matrix["tables"]],
    )


def undeclared_tables(release: Path, matrix: Mapping[str, Any]) -> list[str]:
    """Tables a release's migrations create that its own matrix does not declare."""
    from scripts.v3_census import migration_tables

    return sorted(migration_tables(release) - set(matrix["tables"]))


def _literal(text: str) -> sql.SQL:
    """Catalogue text, already quoted by PostgreSQL, as SQL."""
    return sql.SQL(text)


def object_repair_statements(drift: ObjectDrift, prefix: str) -> list[Statement]:
    """Re-own the misowned objects and restore missing reads; nothing else changes.

    Names come from the catalogue already quoted and schema-qualified.
    """
    owner = _ident(prefix + "matchforge_owner")
    return [
        *(
            sql.SQL("ALTER {} {} OWNER TO {}").format(_literal(kind), _literal(name), owner)
            for kind, name, _ in drift.misowned
        ),
        *(
            sql.SQL("GRANT SELECT ON {} {} TO {}").format(
                _literal(kind),
                _literal(name),
                _ident(role),
            )
            for kind, name, role in drift.unreadable
        ),
    ]


def migration_role_refusal(conn: psycopg.Connection[Any], prefix: str = "") -> str | None:
    """Why this connection must not apply migrations: its objects would not be the owner's."""
    if not role_split(conn, prefix):
        return None
    owner = prefix + "matchforge_owner"
    current = str(conn.execute("SELECT current_user").fetchone()[0])  # type: ignore[index]
    if current == owner:
        return None
    return (
        f"this database has the scoped roles, and migrations run as {current} would create"
        f" objects that {owner} does not own and the runtime and backup roles cannot read."
        " Merge the migration and let the release agent apply it."
    )


def science_tables(matrix: Mapping[str, Any]) -> list[str]:
    """Tables the evaluation role may read: its science domain plus outcome-free metadata."""
    readable = {
        t for t, e in matrix["tables"].items() if e["domain"] in EVALUATION_READABLE_DOMAINS
    }
    return sorted(readable | set(EVALUATION_METADATA_TABLES))


EVALUATION_VIEW_SQL = """
DO $$ DECLARE r record; BEGIN
FOR r IN
  WITH RECURSIVE views AS (
    SELECT c.oid, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = {schema} AND c.relkind IN ('v', 'm')
  ), edges AS (
    SELECT w.ev_class AS view_oid, d.refclassid, d.refobjid FROM pg_rewrite w
    JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = w.oid
    WHERE d.refobjid <> w.ev_class
  ), closure(view_oid, refclassid, refobjid) AS (
    SELECT e.view_oid, e.refclassid, e.refobjid FROM edges e JOIN views v ON v.oid = e.view_oid
    UNION
    SELECT c.view_oid, e.refclassid, e.refobjid FROM closure c
    JOIN edges e ON c.refclassid = 'pg_class'::regclass AND e.view_oid = c.refobjid
  )
  SELECT v.relname, coalesce(bool_or(
      (cl.refclassid = 'pg_class'::regclass AND dc.relkind IN ('r', 'p')
       AND NOT (dn.nspname = {schema} AND dc.relname = ANY({allowed})))
      OR (cl.refclassid = 'pg_proc'::regclass AND pn.nspname = {schema})
    ), false) AS blocked
  FROM views v
  LEFT JOIN closure cl ON cl.view_oid = v.oid
  LEFT JOIN pg_class dc ON cl.refclassid = 'pg_class'::regclass AND dc.oid = cl.refobjid
  LEFT JOIN pg_namespace dn ON dn.oid = dc.relnamespace
  LEFT JOIN pg_proc p ON cl.refclassid = 'pg_proc'::regclass AND p.oid = cl.refobjid
  LEFT JOIN pg_namespace pn ON pn.oid = p.pronamespace
  GROUP BY v.relname
LOOP
  IF r.blocked THEN
    EXECUTE format('REVOKE SELECT ON %I.%I FROM %I', {schema}, r.relname, {role});
  ELSE
    EXECUTE format('GRANT SELECT ON %I.%I TO %I', {schema}, r.relname, {role});
  END IF;
END LOOP; END $$
"""


def evaluation_view_statement(matrix: Mapping[str, Any], role: str) -> sql.Composed:
    """Grant or revoke the evaluation role's read of every view by its dependency closure."""
    return sql.SQL(EVALUATION_VIEW_SQL).format(
        schema=sql.Literal(SCHEMA),
        allowed=sql.Literal(science_tables(matrix)),
        role=sql.Literal(role),
    )


def evaluation_access_statements(matrix: Mapping[str, Any], role: str) -> list[Statement]:
    """The evaluation role's complete read access: science tables, science-only views and
    the science routine. Re-applying it revokes anything granted earlier."""
    out: list[Statement] = [
        sql.SQL("REVOKE SELECT ON ALL TABLES IN SCHEMA {} FROM {}").format(
            _ident(SCHEMA), _ident(role)
        ),
        sql.SQL("REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA {} FROM {}").format(
            _ident(SCHEMA), _ident(role)
        ),
    ]
    for table in science_tables(matrix):
        out.append(sql.SQL("GRANT SELECT ON {} TO {}").format(_table(table), _ident(role)))
    out.append(evaluation_view_statement(matrix, role))
    for routine in SCIENCE_ROUTINES:
        out.append(
            sql.SQL("GRANT EXECUTE ON FUNCTION {}.{} TO {}").format(
                _ident(SCHEMA), sql.SQL(routine), _ident(role)
            )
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


def check(
    conn: psycopg.Connection[Any], matrix: Mapping[str, Any], action: str, prefix: str
) -> int:
    """The read-only actions: print what is wrong and exit 1 on any finding."""
    if action == "migration-guard":
        if refusal := migration_role_refusal(conn, prefix):
            raise SystemExit(f"error: refusing to migrate: {refusal}")
        return 0
    # `grants-check` reports what a `grants` run would change; `objects-check` the objects
    # without the governed owner, reads or matrix entry.
    found: Any = (
        write_grant_drift(conn, matrix, prefix)
        if action == "grants-check"
        else object_drift(conn, matrix, prefix).problems()
    )
    sys.stdout.write(json.dumps(found, indent=2, sort_keys=True) + "\n")
    return 1 if found else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "plan",
            "apply",
            "rollback",
            "evaluation-access",
            "grants",
            "grants-plan",
            "grants-check",
            "objects-check",
            "objects-repair",
            "migration-guard",
        ),
    )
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
        if args.action in ("grants-check", "objects-check", "migration-guard"):
            return check(conn, matrix, args.action, args.prefix)
        if args.action == "objects-repair":
            statements = object_repair_statements(
                object_drift(conn, matrix, args.prefix), args.prefix
            )
        elif args.action == "rollback":
            statements = rollback_statements(matrix, args.prefix, bootstrap)
        elif args.action in ("grants", "grants-plan"):
            # Re-derive only the runtime table write grants; no ownership or role changes.
            statements = write_grant_statements(matrix, args.prefix)
        elif args.action == "evaluation-access":
            # Re-derive only the evaluation role's grants; no ownership or table changes.
            statements = evaluation_access_statements(matrix, args.prefix + "matchforge_evaluation")
        else:
            secrets = (
                _secrets(matrix)
                if args.action == "apply"
                else {n: "<secret>" for n, s in matrix["roles"].items() if s["login"]}
            )
            statements = provision_statements(matrix, args.prefix, bootstrap, secrets)
        if args.action in ("plan", "grants-plan"):
            for statement in statements:
                sys.stdout.write(statement.as_string(conn) + ";\n")
            return 0
        conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(args.lock_timeout)))
        run(conn, statements)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
