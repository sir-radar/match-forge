#!/usr/bin/env python3
"""V3 R00/M00 census: read-only operating database and repository inventory.

The database connection is opened read-only with a statement timeout; the tool
never writes. The output is one canonical JSON receipt plus the derived findings
that later phases (R01 ownership matrix, R02 role rollout) consume.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = "MatchForgeV3CensusV1"
SCHEMA = "football"
# Runtime code that may write to PostgreSQL. Tests and migrations are excluded:
# migrations are schema history and trigger/routine writers come from the live catalogue.
WRITER_ROOTS = ("go", "python", "scripts", "rust", "web")
WRITER_SUFFIXES = {".go", ".py", ".rs", ".ts", ".tsx", ".sql"}
EXCLUDED_PARTS = {"tests", "test", "testdata", "node_modules", "migrations", "fixtures", "target"}
_WRITE = re.compile(
    r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?|MERGE\s+INTO|COPY)\s+"
    r"(?:ONLY\s+)?(?:(football)\s*\.\s*)?\"?([a-z_][a-z0-9_]*)\"?",
    re.IGNORECASE,
)
_CREATE_TABLE = re.compile(
    r"CREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?football\.([a-z_][a-z0-9_]*)",
    re.IGNORECASE,
)


def _language(path: Path) -> str:
    return {".go": "go", ".py": "python", ".rs": "rust", ".ts": "web", ".tsx": "web"}.get(
        path.suffix, "sql"
    )


def migration_tables(root: Path) -> set[str]:
    names: set[str] = set()
    for path in sorted((root / "infrastructure/migrations").glob("*.sql")):
        names.update(m.lower() for m in _CREATE_TABLE.findall(path.read_text(errors="replace")))
    return names


def statement_writes(text: str, tables: set[str]) -> set[tuple[str, str]]:
    """Return (operation, table) pairs for writes to known football tables.

    Unqualified names count only when they are known tables, so prose such as
    "update the cache" is not mistaken for a write.
    """
    found: set[tuple[str, str]] = set()
    for operation, schema, name in _WRITE.findall(text):
        table = name.lower()
        if (schema or table in tables) and table in tables:
            found.add((operation.split()[0].upper(), table))
    return found


def _runtime_files(root: Path) -> Iterable[Path]:
    for top in WRITER_ROOTS:
        for path in sorted((root / top).rglob("*")):
            rel = path.relative_to(root).parts
            if (
                path.suffix in WRITER_SUFFIXES
                and path.is_file()
                and not EXCLUDED_PARTS.intersection(rel)
                and not path.name.endswith(("_test.go", ".test.ts", ".test.tsx"))
                and not path.name.startswith("test_")
            ):
                yield path


def repository_writers(root: Path, tables: set[str]) -> dict[str, Any]:
    by_table: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for path in _runtime_files(root):
        rel = path.relative_to(root).as_posix()
        for operation, table in statement_writes(path.read_text(errors="replace"), tables):
            by_table[table][_language(path)].add(f"{rel}:{operation}")
    return {
        table: {language: sorted(refs) for language, refs in sorted(languages.items())}
        for table, languages in sorted(by_table.items())
    }


def _rows(conn: psycopg.Connection[Any], query: str, *params: object) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]


def _one(conn: psycopg.Connection[Any], query: str, *params: object) -> dict[str, Any]:
    return _rows(conn, query, *params)[0]


def open_read_only(url: str) -> psycopg.Connection[Any]:
    conn = psycopg.connect(url, autocommit=True, application_name="matchforge-v3-census")
    conn.execute("SET default_transaction_read_only = on")
    conn.execute("SET statement_timeout = '120s'")
    conn.execute("SET lock_timeout = '2s'")
    return conn


CATALOGUE = """
SELECT c.relname AS name, c.relkind AS kind, pg_get_userbyid(c.relowner) AS owner,
       pg_total_relation_size(c.oid) AS total_bytes
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relkind IN ('r','p','v','m','S')
ORDER BY c.relname
"""
COUNTS = """
SELECT
  (SELECT count(*) FROM pg_indexes WHERE schemaname = %(s)s) AS indexes,
  (SELECT count(*) FROM pg_constraint k JOIN pg_namespace n ON n.oid = k.connamespace
    WHERE n.nspname = %(s)s AND k.contype = 'f') AS foreign_keys,
  (SELECT count(*) FROM pg_constraint k JOIN pg_namespace n ON n.oid = k.connamespace
    WHERE n.nspname = %(s)s AND NOT k.convalidated) AS unvalidated_constraints,
  (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %(s)s AND NOT t.tgisinternal) AS triggers,
  (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = %(s)s) AS routines
"""
ROLES = """
SELECT rolname AS name, rolsuper AS superuser, rolcreaterole AS create_role,
       rolcreatedb AS create_db, rolbypassrls AS bypass_rls, rolreplication AS replication
FROM pg_roles WHERE rolcanlogin ORDER BY rolname
"""
SESSIONS = """
SELECT usename AS role, (application_name <> '') AS named, count(*) AS sessions
FROM pg_stat_activity
WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()
GROUP BY 1, 2 ORDER BY 1, 2
"""
WRITE_STATS = """
SELECT relname AS name, n_tup_ins AS inserted, n_tup_upd AS updated, n_tup_del AS deleted,
       n_tup_hot_upd AS hot_updated, n_live_tup AS live_rows, n_dead_tup AS dead_rows
FROM pg_stat_user_tables WHERE schemaname = %s ORDER BY relname
"""
ROUTINE_SOURCES = """
SELECT p.proname AS name, p.prosrc AS source
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = %s AND p.prokind IN ('f','p')
"""
TRIGGERS = """
SELECT c.relname AS table_name, p.proname AS routine
FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_proc p ON p.oid = t.tgfoid
WHERE n.nspname = %s AND NOT t.tgisinternal
"""
SETTINGS = """
SELECT version() AS server_version, current_database() AS database,
  (SELECT system_identifier::text FROM pg_control_system()) AS system_identifier,
  current_setting('max_connections') AS max_connections,
  current_setting('shared_buffers') AS shared_buffers,
  current_setting('work_mem') AS work_mem,
  pg_database_size(current_database()) AS database_bytes,
  (SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()) AS stats_reset
"""
MIGRATIONS = """
SELECT max(version_id) AS head, count(*) FILTER (WHERE is_applied) AS applied
FROM public.goose_db_version WHERE version_id > 0
"""
LIFECYCLE = """
SELECT
  count(*) AS served_fixtures,
  count(*) FILTER (WHERE status = 'LIVE') AS live,
  count(*) FILTER (WHERE status = 'LIVE' AND kickoff_at < now() - interval '4 hours')
    AS live_over_4h_after_kickoff,
  count(*) FILTER (WHERE status = 'LIVE' AND kickoff_at > now() + interval '2 hours')
    AS live_over_2h_before_kickoff,
  count(*) FILTER (WHERE status = 'SCHEDULED' AND kickoff_at < now() - interval '4 hours')
    AS scheduled_over_4h_after_kickoff,
  count(*) FILTER (WHERE status = 'FINISHED') AS finished,
  count(*) FILTER (WHERE status = 'FINISHED' AND (home_score IS NULL OR away_score IS NULL))
    AS finished_without_score,
  count(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'UNKNOWN')
    AS finished_unknown_basis
FROM football.product_serving_fixtures
"""
MODEL_TABLES = (
    "model_artifacts",
    "product_model_artifacts",
    "product_model_forecasts",
    "product_forecasts",
    "post_match_evaluation_inputs",
    "post_match_evaluations",
    "product_model_evaluations",
    "runtime_model_registrations",
    "model_promotion_events",
)


FORECAST_ROUTES = """
SELECT model_label, model_algorithm_version, publication_mode, knowledge_mode,
       model_artifact_sha256, count(*) AS forecasts,
       min(created_at) AS first_issued, max(created_at) AS last_issued
FROM football.product_forecasts GROUP BY 1, 2, 3, 4, 5 ORDER BY 6 DESC
"""
FORECAST_CUTOFFS = """
SELECT count(*) AS forecasts,
  count(p.fixture_id) AS with_served_fixture,
  count(*) FILTER (WHERE f.created_at > p.kickoff_at) AS issued_after_current_kickoff,
  count(*) FILTER (WHERE f.knowledge_cutoff > p.kickoff_at) AS knowledge_after_current_kickoff,
  count(*) FILTER (WHERE f.football_cutoff > p.kickoff_at) AS football_after_current_kickoff
FROM football.product_forecasts f
LEFT JOIN football.product_serving_fixtures p ON p.fixture_id = f.fixture_id
"""
ARTIFACTS = """
SELECT model_family, status, count(*) AS artifacts FROM football.model_artifacts
GROUP BY 1, 2 ORDER BY 1, 2
"""
PROMOTIONS = """
SELECT role, designation, count(*) AS events FROM football.model_promotion_events
GROUP BY 1, 2 ORDER BY 1, 2
"""
TRACK_FIELDS = (
    "status",
    "protected_outcomes_loaded",
    "evaluation_outcomes_loaded",
    "evaluation_executed",
    "model_promoted",
    "rerun_authorized",
)


def tracked_artifacts(root: Path) -> dict[str, str]:
    """Map SHA-256 to path for tracked evaluation artifacts, the as-issued lineage targets."""
    return {
        hashlib.sha256(path.read_bytes()).hexdigest(): path.relative_to(root).as_posix()
        for path in sorted((root / "docs/evaluation").rglob("*.json"))
    }


def scientific_dispositions(root: Path) -> dict[str, Any]:
    status = json.loads((root / "docs/project-status.json").read_text())
    return {
        "tracks": [
            {"protocol": t.get("evaluation_protocol_id")}
            | {k: t[k] for k in TRACK_FIELDS if k in t}
            for t in status.get("evaluation_tracks", [])
        ],
        "closed_routes": status.get("closed_routes", []),
        "research_status": status.get("mvp_product", {}).get("research_status"),
    }


def model_lineage(conn: psycopg.Connection[Any], root: Path) -> dict[str, Any] | None:
    if not _existing(conn, "product_forecasts"):
        return None
    tracked = tracked_artifacts(root)
    routes = _rows(conn, FORECAST_ROUTES)
    for route in routes:
        route["tracked_artifact"] = tracked.get(route["model_artifact_sha256"])
    return {
        "routes": routes,
        "cutoffs": _one(conn, FORECAST_CUTOFFS),
        "artifacts": _rows(conn, ARTIFACTS),
        "promotions": _rows(conn, PROMOTIONS),
    }


def _wal_bytes(conn: psycopg.Connection[Any]) -> int | str:
    try:
        return int(_one(conn, "SELECT coalesce(sum(size),0) AS b FROM pg_ls_waldir()")["b"])
    except psycopg.errors.InsufficientPrivilege:
        return "UNAVAILABLE_PRIVILEGE"


def _existing(conn: psycopg.Connection[Any], relation: str) -> bool:
    return bool(
        _one(conn, "SELECT to_regclass(%s) IS NOT NULL AS ok", f"{SCHEMA}.{relation}")["ok"]
    )


def routine_writers(conn: psycopg.Connection[Any], tables: set[str]) -> dict[str, list[str]]:
    writers: dict[str, set[str]] = defaultdict(set)
    for row in _rows(conn, ROUTINE_SOURCES, SCHEMA):
        for operation, table in statement_writes(row["source"] or "", tables):
            writers[table].add(f"{row['name']}:{operation}")
    return {table: sorted(refs) for table, refs in sorted(writers.items())}


def database_census(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    relations = _rows(conn, CATALOGUE, SCHEMA)
    tables = {r["name"] for r in relations if r["kind"] in ("r", "p")}
    lifecycle = _one(conn, LIFECYCLE) if _existing(conn, "product_serving_fixtures") else None
    return {
        "settings": _one(conn, SETTINGS) | {"wal_bytes": _wal_bytes(conn)},
        "migrations": _one(conn, MIGRATIONS),
        "relations": relations,
        "counts": _catalogue_counts(conn),
        "login_roles": _rows(conn, ROLES),
        "sessions": _rows(conn, SESSIONS),
        "write_stats": _rows(conn, WRITE_STATS, SCHEMA),
        "triggers": _rows(conn, TRIGGERS, SCHEMA),
        "routine_writers": routine_writers(conn, tables),
        "lifecycle": lifecycle,
        "model_tables": {
            name: _one(conn, f"SELECT count(*) AS n FROM {SCHEMA}.{name}")["n"]
            for name in MODEL_TABLES
            if _existing(conn, name)
        },
    }


def _catalogue_counts(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(COUNTS, {"s": SCHEMA})
        return dict(cursor.fetchone() or {})


def _finding(fid: str, severity: str, claim: str, **evidence: object) -> dict[str, Any]:
    return {"id": fid, "severity": severity, "claim": claim, "evidence": evidence}


def derive_findings(db: Mapping[str, Any], repo: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Classify measured facts into findings. A finding is a measurement, not a defect claim."""
    findings: list[dict[str, Any]] = []
    roles = db["login_roles"]
    privileged = [r["name"] for r in roles if r["superuser"] or r["bypass_rls"]]
    if roles and len(privileged) == len(roles):
        findings.append(
            _finding(
                "R00-F01",
                "P0",
                "Every login role is privileged; grants cannot enforce write ownership.",
                login_roles=[r["name"] for r in roles],
            )
        )
    owners = sorted({r["owner"] for r in db["relations"]})
    if set(owners) & set(privileged):
        findings.append(
            _finding(
                "R00-F02",
                "P0",
                "Football relations are owned by a privileged login role.",
                owners=owners,
            )
        )
    unnamed = sum(s["sessions"] for s in db["sessions"] if not s["named"])
    if unnamed:
        total = sum(s["sessions"] for s in db["sessions"])
        findings.append(
            _finding(
                "R00-F03",
                "P1",
                "Client sessions without application_name cannot be attributed to a writer.",
                unnamed=unnamed,
                total=total,
            )
        )
    if db["counts"].get("unvalidated_constraints"):
        findings.append(
            _finding(
                "R00-F04",
                "P2",
                "Unvalidated constraints remain.",
                count=db["counts"]["unvalidated_constraints"],
            )
        )
    shared = {
        t: sorted(langs)
        for t, langs in repo["writers"].items()
        if len(langs) > 1 or (langs and t in db["routine_writers"])
    }
    if shared:
        findings.append(
            _finding(
                "R00-F05",
                "P1",
                "Tables written from more than one runtime or from both code and routines.",
                tables=len(shared),
                examples=dict(list(shared.items())[:20]),
            )
        )
    cold = [
        s["name"]
        for s in db["write_stats"]
        if s["updated"] >= 1_000_000 and s["hot_updated"] * 100 < s["updated"]
    ]
    if cold:
        findings.append(
            _finding(
                "R00-F06",
                "P2",
                "Heavily updated tables with under 1% HOT updates since statistics reset.",
                tables=cold,
            )
        )
    life = db.get("lifecycle")
    if life and (life["live_over_4h_after_kickoff"] or life["live_over_2h_before_kickoff"]):
        findings.append(
            _finding(
                "R00-F07",
                "P1",
                "Served LIVE rows outside a plausible match window (reconciliation candidates).",
                **{
                    k: life[k]
                    for k in (
                        "live",
                        "live_over_4h_after_kickoff",
                        "live_over_2h_before_kickoff",
                        "served_fixtures",
                    )
                },
            )
        )
    models = db.get("model_tables", {})
    if models.get("model_artifacts") and not models.get("product_model_artifacts"):
        findings.append(
            _finding(
                "M00-F01",
                "P1",
                "Research registry artifacts exist but no product model artifact is routed.",
                **models,
            )
        )
    findings.extend(_model_findings(db.get("model_lineage")))
    return findings


def _model_findings(lineage: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not lineage:
        return []
    findings = []
    untracked = [r for r in lineage["routes"] if not r["tracked_artifact"]]
    if untracked:
        findings.append(
            _finding(
                "M00-F02",
                "P1",
                "As-issued forecasts cite an artifact that is not a tracked evaluation file.",
                routes=[
                    {k: r[k] for k in ("model_algorithm_version", "forecasts")} for r in untracked
                ],
            )
        )
    cut = lineage["cutoffs"]
    late = cut["knowledge_after_current_kickoff"] or cut["issued_after_current_kickoff"]
    unserved = cut["forecasts"] - cut["with_served_fixture"]
    if late or unserved:
        findings.append(
            _finding(
                "M00-F03",
                "P1",
                "Forecasts whose cutoffs follow the current kickoff or whose fixture is not served "
                "(replay candidates; a later reschedule can explain either).",
                unserved_fixture=unserved,
                **cut,
            )
        )
    return findings


def _git_sha(root: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def census(url: str | None, root: Path = ROOT) -> dict[str, Any]:
    tables = migration_tables(root)
    db: dict[str, Any] | None = None
    if url:
        with open_read_only(url) as conn:
            db = database_census(conn) | {"model_lineage": model_lineage(conn, root)}
        tables |= {r["name"] for r in db["relations"] if r["kind"] in ("r", "p")}
    repo = {
        "writers": repository_writers(root, tables),
        "known_tables": len(tables),
        "scientific_dispositions": scientific_dispositions(root),
    }
    receipt: dict[str, Any] = {
        "contract": CONTRACT,
        "captured_at": datetime.now(UTC).isoformat(),
        "git_sha": _git_sha(root),
        "repository": repo,
        "database": db,
        "findings": derive_findings(db, repo) if db else [],
    }
    body = json.dumps(receipt, sort_keys=True, default=str).encode()
    receipt["receipt_sha256"] = hashlib.sha256(body).hexdigest()
    return receipt


def summary(receipt: Mapping[str, Any]) -> dict[str, Any]:
    db = receipt["database"] or {}
    kinds: dict[str, int] = defaultdict(int)
    for r in db.get("relations", []):
        kinds[r["kind"]] += 1
    return {
        "git_sha": receipt["git_sha"],
        "receipt_sha256": receipt["receipt_sha256"],
        "migration_head": (db.get("migrations") or {}).get("head"),
        "relations_by_kind": dict(sorted(kinds.items())),
        "counts": db.get("counts"),
        "tables_with_repository_writers": len(receipt["repository"]["writers"]),
        "findings": [f"{f['id']} {f['severity']} {f['claim']}" for f in receipt["findings"]],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="receipt JSON path")
    parser.add_argument("--repo-only", action="store_true", help="skip the database census")
    args = parser.parse_args(argv)
    url = None if args.repo_only else os.environ.get("DATABASE_URL")
    if not args.repo_only and not url:
        parser.error("DATABASE_URL is required unless --repo-only is given")
    receipt = census(url)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(receipt, indent=2, sort_keys=True, default=str) + "\n")
    json.dump(summary(receipt), sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
