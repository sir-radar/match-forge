"""Validate immutable per-PR operation declarations and track rollout milestones."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DECLARATIONS = "infrastructure/release/operations"
V4_MERGE = "289669b35c1718178f82e5bdadd7e115aebd929c"
V4_OPERATION = "external-contextual-v4"
# Merges that shipped without a declaration while CI was optional (#448). Each
# was reviewed as needing no post-deployment operation; add none without review.
# The list is reviewed data, not code: the release agent reads it from the
# candidate it deploys, so a correction ships with the next merge instead of
# needing new agent code (#441). infrastructure/ changes need owner approval.
UNDECLARED_PATH = "infrastructure/release/undeclared-merges.json"
IDENTIFIER = re.compile(r"[a-z][a-z0-9-]{0,79}")
MIGRATION = re.compile(r"infrastructure/migrations/(\d{12,14})_[^/]+\.sql")
SUCCESS = {"COMPLETED"}
TERMINAL = SUCCESS | {"FAILED", "CANCELLED", "SUPERSEDED"}


@dataclass(frozen=True)
class Handler:
    classifications: frozenset[str]
    migrations: tuple[str, ...]
    database: str
    conflict_paths: tuple[str, ...]
    batch_limit: int
    verification: str
    recovery: str
    # Handlers that verify or change the database are bound to declared migrations.
    needs_migrations: bool = True


HANDLERS = {
    "verify-migration-ledger@1": Handler(
        frozenset({"AUTOMATIC", "MANUAL"}),
        (),
        "football",
        (),
        1,
        "Verify that every declared Goose migration is applied to the operating database.",
        "Investigate the applied migration ledger before requesting a retry.",
    ),
    "external-contextual-backfill@1": Handler(
        frozenset({"APPROVAL_REQUIRED", "MANUAL"}),
        ("20261118231118",),
        "football",
        (
            "python/football/",
            "scripts/release_operation_worker.py",
            "scripts/release_operations.py",
            "go/api/internal/app/external",
        ),
        25,
        "Verify that the deployment-time cohort has no remaining eligible predictions.",
        "Keep committed predictions. Resolve authorization, source compatibility or database"
        " integrity before resuming from the saved cohort.",
    ),
    # Benchmarks the release path when the host is idle (#465). It never
    # connects to the operating database and never delays a deployment.
    "release-performance-validation@1": Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "none",
        (),
        1,
        "Measure release preparation and the restore rehearsal on an idle host.",
        "Results are evidence only. A run that a release interrupts waits for the next"
        " idle window; retry a failed run from Admin.",
        needs_migrations=False,
    ),
}

V4_DECLARATION = {
    "id": V4_OPERATION,
    "handler": "external-contextual-backfill@1",
    "classification": "APPROVAL_REQUIRED",
    "purpose": "Re-evaluate historical external picks with contextual fixture matching V4.",
    "environment": "operating",
    "database": "football",
    "migrations": ["20261118231118"],
    "depends_on": [],
}


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON field {key!r}.")
        result[key] = value
    return result


def parse_undeclared(raw: str) -> dict[str, int]:
    """Reviewed exemptions: {"version": 1, "merges": [{"sha", "pull_request", "reason"}]}."""
    value = json.loads(raw, object_pairs_hook=unique_object)
    if (
        not isinstance(value, dict)
        or value.keys() != {"version", "merges"}
        or value["version"] != 1
    ):
        raise ValueError("Expected version 1 and a merges list.")
    merges = value["merges"]
    if not isinstance(merges, list) or len(merges) > 50:
        raise ValueError("Expected at most 50 reviewed merges.")
    exempt: dict[str, int] = {}
    for entry in merges:
        if not isinstance(entry, dict) or entry.keys() != {"sha", "pull_request", "reason"}:
            raise ValueError("Each merge needs exactly sha, pull_request and reason.")
        sha, pull, reason = entry["sha"], entry["pull_request"], entry["reason"]
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha) or sha in exempt:
            raise ValueError("Each merge needs a unique full commit SHA.")
        if type(pull) is not int or pull <= 0:
            raise ValueError(f"Merge {sha[:12]} needs its pull request number.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Merge {sha[:12]} needs the reviewed reason.")
        exempt[sha] = pull
    return exempt


UNDECLARED_MERGES = parse_undeclared(
    (Path(__file__).resolve().parents[1] / UNDECLARED_PATH).read_text()
)


def valid_ids(values: Any, pattern: re.Pattern[str]) -> bool:
    return (
        isinstance(values, list)
        and all(isinstance(value, str) and pattern.fullmatch(value) for value in values)
        and len(values) == len(set(values))
    )


def check_migrations(handler: Handler, versions: set[str], migrations: set[str]) -> None:
    if not handler.needs_migrations:
        if versions:
            raise ValueError("This handler takes no migrations.")
    elif not versions or not set(handler.migrations) <= versions <= migrations:
        raise ValueError("Operation requires migrations present in the release.")


def validate_operation(value: Any, migrations: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != V4_DECLARATION.keys():
        raise ValueError("Operation fields must match the version 1 contract.")
    for field in ("id", "handler", "classification", "purpose", "environment", "database"):
        if not isinstance(value[field], str) or not value[field].strip():
            raise ValueError(f"Operation {field} must be a nonempty string.")
    if not IDENTIFIER.fullmatch(value["id"]) or len(value["purpose"]) > 250:
        raise ValueError("Invalid operation ID or purpose.")
    handler = HANDLERS.get(value["handler"])
    if (
        handler is None
        or value["classification"] not in handler.classifications
        or (value["handler"] == V4_DECLARATION["handler"] and value["id"] != V4_OPERATION)
    ):
        raise ValueError("Unsupported handler, classification or reserved operation ID.")
    if value["environment"] != "operating" or value["database"] != handler.database:
        raise ValueError("Operation target differs from the registered handler scope.")
    if not valid_ids(value["migrations"], re.compile(r"\d{12,14}")):
        raise ValueError("Expected unique migration versions.")
    check_migrations(handler, set(value["migrations"]), migrations)
    if not valid_ids(value["depends_on"], IDENTIFIER):
        raise ValueError("Expected unique operation dependency IDs.")
    return value


def parse_manifest(raw: str, migrations: set[str]) -> list[dict[str, Any]]:
    if len(raw.encode()) > 32_768:
        raise ValueError("Operation declaration exceeds 32 KiB.")
    value = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(value, dict) or value.keys() != {"version", "classification", "operations"}:
        raise ValueError("Expected version, classification and operations.")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("Unsupported operation declaration version.")
    operations = value["operations"]
    if not isinstance(operations, list) or len(operations) > 20:
        raise ValueError("Expected at most 20 operations per declaration.")
    if value["classification"] != ("REQUIRED" if operations else "NONE"):
        raise ValueError("Declare NONE or REQUIRED with its operation list.")
    return [validate_operation(operation, migrations) for operation in operations]


def bind_origin(operation: dict[str, Any], sha: str, pull: int) -> dict[str, Any]:
    handler = HANDLERS[operation["handler"]]
    return operation | {
        "merge_sha": sha,
        "source_pr": pull,
        "verification_requirement": handler.verification,
        "recovery_instructions": handler.recovery,
    }


def git_migrations(run: Callable[..., str], sha: str) -> set[str]:
    paths = run("ls-tree", "-r", "--name-only", sha, "--", "infrastructure/migrations")
    return {match[1] for path in paths.splitlines() if (match := MIGRATION.fullmatch(path))}


def changed_manifest(run: Callable[..., str], base: str, head: str) -> str:
    changes = run("diff", "--no-renames", "--name-status", base, head, "--", DECLARATIONS)
    kind, _, path = changes.partition("\t")
    stem = path.removeprefix(f"{DECLARATIONS}/").removesuffix(".json")
    if kind != "A" or path != f"{DECLARATIONS}/{stem}.json" or not IDENTIFIER.fullmatch(stem):
        raise ValueError("Each PR must add one uniquely named operation declaration JSON file.")
    return path


def validate_graph(operations: list[dict[str, Any]]) -> None:
    from graphlib import CycleError, TopologicalSorter

    graph = {op["id"]: op["depends_on"] for op in operations}
    if len(graph) != len(operations):
        raise ValueError("Duplicate operation ID.")
    if missing := {dep for deps in graph.values() for dep in deps} - graph.keys():
        raise ValueError(f"Unknown operation dependencies {', '.join(sorted(missing))}.")
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise ValueError("Cyclic operation dependencies.") from error


def merge_definitions(known: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    merged = dict(known)
    for entry in entries:
        key = entry["id"]
        if key in merged and merged[key] != entry:
            raise ValueError(f"Operation ID {key} has a conflicting declaration.")
        merged[key] = entry
    validate_graph(list(merged.values()))
    return merged


def conflicts(paths: list[str], added_migrations: list[int]) -> bool:
    return bool(added_migrations) or any(
        path.startswith(handler.conflict_paths) for handler in HANDLERS.values() for path in paths
    )


def check_pr(run: Callable[..., str], base: str, head: str) -> None:
    changed_manifest(run, base, head)
    migrations = git_migrations(run, head)
    paths = run("ls-tree", "-r", "--name-only", head, "--", DECLARATIONS).splitlines()
    operations = [V4_DECLARATION]
    for path in paths:
        if path.endswith(".json"):
            operations.extend(parse_manifest(run("show", f"{head}:{path}"), migrations))
    validate_graph(operations)


def read_status(directory: Path, operation_id: str) -> dict[str, Any]:
    try:
        return dict(
            json.loads((directory / "operation-status" / f"{operation_id}.json").read_text())
        )
    except FileNotFoundError:
        return {"status": "PENDING"}
    except (OSError, ValueError, TypeError):
        return {
            "status": "BLOCKED",
            "reason": "Operation checkpoint is unreadable and needs owner review.",
            "invalid_checkpoint": True,
        }


def update_milestones(state: dict[str, Any], directory: Path) -> None:
    releases = state["releases"]
    operations = state.get("operations", {})
    previous = state.get("operation_progress", {})
    active = {
        key: previous[key]
        if previous.get(key, {}).get("status") == "COMPLETED"
        else read_status(directory, key)
        for key in operations
    }
    for release in releases:
        if not release.get("service_deployed_at") or "operation_ids" not in release:
            continue
        statuses = [active[key] for key in release["operation_ids"]]
        if all(status["status"] in SUCCESS for status in statuses):
            release.setdefault(
                "operations_completed_at",
                max(
                    [
                        release["service_deployed_at"],
                        *(status["completed_at"] for status in statuses),
                    ]
                ),
            )
            release["operations_state"] = "OPERATIONS_COMPLETED" if statuses else "NOT_REQUIRED"
            release["rollout_state"] = "ROLLOUT_COMPLETE"
        else:
            release["operations_state"] = "PENDING"
            release["rollout_state"] = "SERVICE_DEPLOYED"
    state["operation_progress"] = active


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    args = parser.parse_args()

    def run(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True).strip()

    try:
        check_pr(run, args.base, args.head)
    except (ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Post-deployment declaration: {error}\n")


if __name__ == "__main__":
    main()
