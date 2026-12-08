"""Validate immutable per-PR operation declarations and track rollout milestones."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

DECLARATIONS = "infrastructure/release/operations"
V4_MERGE = "289669b35c1718178f82e5bdadd7e115aebd929c"
V4_OPERATION = "external-contextual-v4"
# Merges that shipped without a declaration while CI was optional (#448). Each
# was reviewed as needing no post-deployment operation; add none without review.
# The list is reviewed data, not code: the release agent reads it from the
# candidate it deploys, so a correction ships with the next merge instead of
# needing new agent code (#441). infrastructure/ changes need owner approval.
UNDECLARED_PATH = "infrastructure/release/undeclared-merges.json"
# Operations that earlier merges needed but could not declare, because their
# handler did not exist yet. Reviewed data like the list above; the agent
# reads it from the serving release and binds each entry to its own merge.
ADOPTED_PATH = "infrastructure/release/adopted-operations.json"
IDENTIFIER = re.compile(r"[a-z][a-z0-9-]{0,79}")
MIGRATION = re.compile(r"infrastructure/migrations/(\d{12,14})_[^/]+\.sql")
SUCCESS = {"COMPLETED"}
TERMINAL = SUCCESS | {"FAILED", "CANCELLED", "SUPERSEDED"}
# Finished for good: a FAILED operation can still be retried, so it stays open.
SETTLED = SUCCESS | {"CANCELLED", "SUPERSEDED"}
# Admin pause requests: one owner-only ``<operation id>.json`` per paused
# operation under the agent state directory. The file's presence is the desired
# state, so the last pause or resume the owner chose wins.
PAUSE_DIRECTORY = "operation-pauses"
RESUME_REVIEW_PATH = "scripts/release_operation_resume.py"
PAUSED = "PAUSED"

LEDGER_HANDLER = "verify-migration-ledger@1"
FIXTURE_KICKOFF_HANDLER = "reviewed-fixture-kickoffs@1"
RESULT_REVIEW_HANDLER = "register-result-review-seeds@1"
TEAM_IDENTITY_HANDLER = "team-identity-reconciliation@1"
EXTERNAL_FIXTURE_HANDLER = "external-fixture-reconciliation@1"
PROVIDER_HOLD_HANDLER = "provider-integrity-holds@1"
PROVIDER_ASSESSMENT_HANDLER = "provider-integrity-assessment@1"
# Same holds; the reviewed manifest is config/provider-integrity/<operation id>.json.
DECLARED_PROVIDER_HOLD_HANDLER = "provider-integrity-holds@2"

# Exact origins of the two merged declarations that used a read-only handler
# for reviewed writes. Keep their registration and checkpoint IDs intact.
REVIEWED_LEGACY_OPERATIONS = {
    (
        "fixture-date-integrity",
        "67655c3a82cf27cd2cbec292e831c1b7fe8b1d4c",
        534,
    ): FIXTURE_KICKOFF_HANDLER,
    ("result-review-cases", "28fc5430fe87b83af0ded70a3c89296500fc2641", 395): RESULT_REVIEW_HANDLER,
}


def execution_handler(operation: dict[str, Any]) -> str:
    handler = cast(str, operation["handler"])
    if handler != LEDGER_HANDLER or operation["classification"] != "MANUAL":
        return handler
    merge, pull = operation.get("merge_sha"), operation.get("source_pr")
    if not isinstance(merge, str) or not isinstance(pull, int):
        return handler
    return REVIEWED_LEGACY_OPERATIONS.get((operation["id"], merge, pull), handler)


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
    # A command handler runs this fixed ``football.product.cli`` argument list
    # from the serving release as a detached job, so it may outlive one worker
    # run, a cutover or the worker itself. ``{kind}`` is the operation's ledger
    # kind. Completion is read from the run ledger, never from an exit code.
    command: tuple[str, ...] = ()
    ledger_kind: str | None = None
    # Seconds a detached job may run before it is stopped and retried.
    job_timeout_seconds: int = 0
    # A standing handler (it re-plans from the current schema every cycle and
    # guards each batch with its own backup, identity fence and after-merge
    # checks) follows the serving release instead of blocking when a later
    # release changes its code or adds migrations; the worker records the switch.
    follows_release: bool = False
    # How a step gives the operation lock back to a release (EXECUTION_KINDS). A
    # handler without one does not import: every current and future handler states it.
    execution: str = ""


# The largest batch a BOUNDED_STEP handler may take in one worker step.
MAX_BOUNDED_BATCH = 25
# A step that yields later than this after a release started waiting breaches the
# contract; the breach is recorded on its checkpoint (cutover_yields.breaches).
YIELD_LIMIT_SECONDS = 120

# The release-precedence contract (#929): a release that waits for the operation lock
# gets it at the step's next safe point, never after an unbounded step.
EXECUTION_KINDS = {
    "BOUNDED_STEP": "Each worker step does one small bounded batch, then returns.",
    "COOPERATIVE": "Steps check the waiting release every CUTOVER_CHECK_SECONDS and stop"
    " at the next committed unit; read-only work is cancelled.",
    "DETACHED": "A detached command job does the work; the worker never holds the lock for it.",
    "NO_DATABASE": "The step never connects to the operating database.",
}


# pg_advisory_lock key of the historical recovery ledger (historical_recovery.LOCK_KEY).
LEDGER_LOCK = 471_000_471


HANDLERS = {
    LEDGER_HANDLER: Handler(
        frozenset({"AUTOMATIC", "MANUAL"}),
        (),
        "football",
        (),
        1,
        "Verify that every declared Goose migration is applied to the operating database.",
        "Investigate the applied migration ledger before requesting a retry.",
        execution="BOUNDED_STEP",
    ),
    FIXTURE_KICKOFF_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("202611170200", "202611180100"),
        "football",
        (),
        14,
        "Verify each reviewed kickoff and the completed refresh work for both dates.",
        "Resolve any changed identity through Resolution Center and retry the same review.",
        execution="BOUNDED_STEP",
    ),
    RESULT_REVIEW_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261121200007",),
        "football",
        (),
        3,
        "Verify each reviewed evidence document is registered in the result review ledger.",
        "Check the exact seed documents and their fixture IDs before retrying.",
        execution="BOUNDED_STEP",
    ),
    # V3 R08_ID: merges duplicate canonical teams under the owner-approved
    # ProductTeamMergeAutomationPolicyV1.1, ProductTeamContinuityMergeV1 and
    # ProductTeamNativeContinuityMergeV1
    # (AUTHORIZE_EVIDENCE_VERIFIED_TEAM_IDENTITY_RECONCILIATION_V1), in
    # batches of at most 3 and then every eligible unit within a time budget, each
    # after a verified release backup with a restore rehearsal. A failed after-merge
    # check reverses that merge and blocks. It is standing reconciliation, so it
    # follows each serving release (RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1).
    TEAM_IDENTITY_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261128212808", "20261129131559"),
        "football",
        (
            "python/football/src/football/product/team_identity_reconciliation.py",
            "python/football/src/football/product/team_merge.py",
            "python/football/src/football/product/team_native_continuity.py",
        ),
        10,
        "Each applied merge passed the policy's after-merge checks and closed the"
        " contradictions it explains; held pairs are recorded with their reasons.",
        "A failed check reversed that merge and reopened its contradictions; review the"
        " recorded failure, then retry the operation from Admin.",
        follows_release=True,
        execution="COOPERATIVE",
    ),
    EXTERNAL_FIXTURE_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261201015741",),
        "football",
        (
            "python/football/src/football/product/competition_structure.py",
            "python/football/src/football/product/external_",
            "python/football/src/football/product/fixture_same_event.py",
            "python/football/src/football/product/resolution_dispositions.py",
            "python/football/src/football/product/resolution_external.py",
            "scripts/release_operation_worker.py",
            "scripts/release_operations.py",
        ),
        25,
        "Recheck the frozen Resolution Center cohort and verify retained picks and settlements.",
        "Keep committed evidence. Resume the same checkpoint after identity or backup checks pass.",
        execution="BOUNDED_STEP",
    ),
    # Opens OPERATOR_HOLD result quarantines for a reviewed provider-integrity
    # manifest, after a verified backup; the quarantine trigger appends the
    # ineligible history decisions. Rerunning opens only missing holds.
    PROVIDER_HOLD_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261202122241",),
        "football",
        (
            "config/provider-integrity/",
            "python/football/src/football/product/provider_integrity_holds.py",
        ),
        1,
        "Every manifest fixture with history has an open OPERATOR_HOLD and is absent"
        " from product_eligible_match_history.",
        "Holds already opened stay open. Investigate the reported fixtures, then retry;"
        " a retry opens only the missing holds.",
        execution="COOPERATIVE",
    ),
    # Registers the reviewed provider integrity policy, then runs a FULL assessment of
    # OpenFootball and a VERIFICATION of its findings from retained raw bytes. Both
    # read product data and write only assessment rows; a retry reuses completed runs.
    PROVIDER_ASSESSMENT_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261205053409",),
        "football",
        (
            "config/provider-integrity/policy-v1.json",
            "python/football/src/football/product/provider_integrity/",
        ),
        1,
        "Policy v1 is registered with the reviewed digest, and a COMPLETED FULL and a"
        " COMPLETED VERIFICATION assessment of OpenFootball exist for this operation.",
        "Assessments are read-only; a FAILED run keeps its error. Investigate it, then retry;"
        " a retry reuses the completed runs and starts only the missing one.",
        execution="COOPERATIVE",
    ),
    DECLARED_PROVIDER_HOLD_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261202122241",),
        "football",
        (
            "config/provider-integrity/",
            "python/football/src/football/product/provider_integrity_holds.py",
        ),
        1,
        "Every fixture with history in the manifest named by the operation ID has an open"
        " OPERATOR_HOLD and is absent from product_eligible_match_history.",
        "Holds already opened stay open. Investigate the reported fixtures, then retry;"
        " a retry opens only the missing holds.",
        execution="COOPERATIVE",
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
        execution="BOUNDED_STEP",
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
        execution="NO_DATABASE",
    ),
    # Drives the one comprehensive historical recovery (#471, #486) to
    # completion. An executor already running it is adopted, not duplicated.
    "historical-recovery@1": Handler(
        frozenset({"AUTOMATIC"}),
        ("20261122160000",),
        "football",
        (),
        1,
        "The comprehensive recovery run is COMPLETED in football.historical_recovery_runs"
        " with its after-inventory; the before/after gaps are retained as evidence.",
        "The run resumes at its first unfinished stage. A failed stage is retried with"
        " backoff; after the last attempt investigate its recorded error, then retry from Admin.",
        command=("historical-recovery", "--execute"),
        ledger_kind="COMPREHENSIVE_HISTORY_471",
        job_timeout_seconds=48 * 3600,
        execution="DETACHED",
    ),
    # Result recovery with the deployed providers until none selects a date,
    # then external settlement, measured before and after (#492). Once per operation.
    "result-recovery-drain@1": Handler(
        frozenset({"AUTOMATIC"}),
        ("20261122160000",),
        "football",
        (),
        1,
        "The operation's drain run is COMPLETED: no provider selected a date in its last"
        " recovery pass, settlement ran, and the before/after gaps are retained as evidence.",
        "The run resumes at its first unfinished stage; a drain that reaches its pass limit"
        " resumes recovery on the next attempt.",
        command=(
            "historical-recovery",
            "--execute",
            "--programme",
            "result-recovery-drain",
            "--kind",
            "{kind}",
        ),
        job_timeout_seconds=24 * 3600,
        execution="DETACHED",
    ),
}


def check_handler_contract(handlers: dict[str, Handler]) -> None:
    """Every handler states how it yields to releases; a command handler is DETACHED."""
    for name, handler in handlers.items():
        if handler.execution not in EXECUTION_KINDS:
            raise ValueError(f"Handler {name} must declare execution in {sorted(EXECUTION_KINDS)}.")
        if (handler.execution == "DETACHED") != bool(handler.command):
            raise ValueError(f"Handler {name}: DETACHED is exactly the command handlers.")
        if handler.execution == "BOUNDED_STEP" and handler.batch_limit > MAX_BOUNDED_BATCH:
            raise ValueError(f"Handler {name}: BOUNDED_STEP batches are <= {MAX_BOUNDED_BATCH}.")


check_handler_contract(HANDLERS)


def provider_hold_manifest(operation: dict[str, Any]) -> str:
    """The reviewed hold manifest a provider-integrity-holds@2 declaration names by its ID."""
    return f"config/provider-integrity/{operation['id']}.json"


def ledger_kind(operation: dict[str, Any]) -> str:
    """The run-ledger kind a command operation completes."""
    handler = HANDLERS[operation["handler"]]
    return handler.ledger_kind or "OPERATION_" + operation["id"].upper().replace("-", "_")


def command(operation: dict[str, Any]) -> list[str]:
    kind = ledger_kind(operation)
    return [part.replace("{kind}", kind) for part in HANDLERS[operation["handler"]].command]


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


def validate_issues(value: Any) -> None:
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= 5
        or any(type(number) is not int or number <= 0 for number in value)
        or len(value) != len(set(value))
    ):
        raise ValueError("Expected one to five unique GitHub issue numbers.")


def validate_operation(value: Any, migrations: set[str]) -> dict[str, Any]:
    # ``issues`` (optional) names the GitHub issues that receive the evidence.
    if not isinstance(value, dict) or value.keys() - {"issues"} != V4_DECLARATION.keys():
        raise ValueError("Operation fields must match the version 1 contract.")
    if "issues" in value:
        validate_issues(value["issues"])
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


def validate_new_declaration(operation: dict[str, Any]) -> None:
    if operation["handler"] == LEDGER_HANDLER and operation["classification"] == "MANUAL":
        raise ValueError(
            "verify-migration-ledger@1 cannot verify manual work; select a handler "
            "that verifies the declared work."
        )
    if operation["id"] in {origin[0] for origin in REVIEWED_LEGACY_OPERATIONS} or operation[
        "handler"
    ] in {FIXTURE_KICKOFF_HANDLER, RESULT_REVIEW_HANDLER}:
        raise ValueError("This handler or operation ID is reserved for the reviewed merge.")


def parse_adopted(raw: str, migrations: set[str]) -> list[dict[str, Any]]:
    """Reviewed adoptions: {"version": 1, "operations": [{"merge_sha", "pull_request",
    "reason", "operation": <declaration>}]}. Each operation needs an issue."""
    value = json.loads(raw, object_pairs_hook=unique_object)
    if (
        not isinstance(value, dict)
        or value.keys() != {"version", "operations"}
        or value["version"] != 1
        or not isinstance(value["operations"], list)
        or len(value["operations"]) > 50
    ):
        raise ValueError("Expected version 1 and at most 50 adopted operations.")
    adopted = []
    for entry in value["operations"]:
        if not isinstance(entry, dict) or entry.keys() != {
            "merge_sha",
            "pull_request",
            "reason",
            "operation",
        }:
            raise ValueError("Each adoption needs merge_sha, pull_request, reason and operation.")
        sha, pull, reason = entry["merge_sha"], entry["pull_request"], entry["reason"]
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("Each adoption needs the full merge SHA.")
        if type(pull) is not int or pull <= 0:
            raise ValueError(f"Adoption for {sha[:12]} needs its pull request number.")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise ValueError(f"Adoption for {sha[:12]} needs the reviewed reason.")
        operation = validate_operation(entry["operation"], migrations)
        validate_new_declaration(operation)
        if "issues" not in operation:
            raise ValueError(f"Adopted operation {operation['id']} needs its GitHub issues.")
        adopted.append(bind_origin(operation, sha, pull) | {"adopted_reason": reason.strip()})
    validate_graph(adopted, partial=True)
    return adopted


def unregistered(operations: list[dict[str, Any]], source: str) -> list[str]:
    """Open operations whose handler a candidate's registry source no longer names.

    A release that drops a handler would strand that work; the agent blocks it
    until the operation completes or the owner records a disposition.
    """
    return sorted(op["id"] for op in operations if f'"{op["handler"]}"' not in source)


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


def changed_manifests(run: Callable[..., str], base: str, head: str) -> list[str]:
    """The declarations a PR or merge adds: at least one, each new and uniquely named.

    An ordinary PR adds one. A mother PR (or a sync of several ``main`` merges)
    carries one per merged child; every one is validated like a single PR's.
    Merged declarations stay immutable: changing or removing one is refused.
    """
    changes = run("diff", "--no-renames", "--name-status", base, head, "--", DECLARATIONS)
    paths = []
    for line in changes.splitlines():
        kind, _, path = line.partition("\t")
        stem = path.removeprefix(f"{DECLARATIONS}/").removesuffix(".json")
        if kind != "A" or path != f"{DECLARATIONS}/{stem}.json" or not IDENTIFIER.fullmatch(stem):
            raise ValueError(
                "Each PR must add one uniquely named operation declaration JSON file "
                "per change it merges; merged declarations are immutable."
            )
        paths.append(path)
    if not paths:
        raise ValueError("Each PR must add one uniquely named operation declaration JSON file.")
    return paths


def validate_graph(operations: list[dict[str, Any]], *, partial: bool = False) -> None:
    """``partial`` allows dependencies on operations registered elsewhere."""
    from graphlib import CycleError, TopologicalSorter

    graph = {op["id"]: op["depends_on"] for op in operations}
    if len(graph) != len(operations):
        raise ValueError("Duplicate operation ID.")
    if partial:
        graph = {key: [dep for dep in deps if dep in graph] for key, deps in graph.items()}
    elif missing := {dep for deps in graph.values() for dep in deps} - graph.keys():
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


def conflicts(
    paths: list[str], added_migrations: list[int], open_handlers: Collection[str] | None = None
) -> bool:
    """Whether a release must fence the operation worker during cutover. Only handlers
    with unsettled work count: a settled operation never runs again, so its paths
    (``python/football/`` for the contextual backfill) no longer hold releases back."""
    handlers = [
        handler
        for name, handler in HANDLERS.items()
        if open_handlers is None or name in open_handlers
    ]
    return bool(added_migrations) or any(
        path.startswith((RESUME_REVIEW_PATH, *handler.conflict_paths))
        for handler in handlers
        for path in paths
    )


def check_pr(run: Callable[..., str], base: str, head: str) -> None:
    changed = set(changed_manifests(run, base, head))
    migrations = git_migrations(run, head)
    paths = run("ls-tree", "-r", "--name-only", head, "--", DECLARATIONS).splitlines()
    operations = [V4_DECLARATION]
    for path in paths:
        if path.endswith(".json"):
            entries = parse_manifest(run("show", f"{head}:{path}"), migrations)
            if path in changed:
                for entry in entries:
                    validate_new_declaration(entry)
                    if entry["handler"] == DECLARED_PROVIDER_HOLD_HANDLER:
                        manifest = provider_hold_manifest(entry)
                        listed = run("ls-tree", "--name-only", head, "--", manifest)
                        if manifest not in listed.splitlines():
                            raise ValueError(f"Operation {entry['id']} needs {manifest}.")
            operations.extend(entries)
    if ADOPTED_PATH in run("ls-tree", "--name-only", head, "--", ADOPTED_PATH).splitlines():
        for op in parse_adopted(run("show", f"{head}:{ADOPTED_PATH}"), migrations):
            adopted = {
                key: value for key, value in op.items() if key in V4_DECLARATION or key == "issues"
            }
            # An exempted merge's declaration is adopted unchanged from a later
            # release; it is one operation. Adoptions must name issues, so a
            # declaration without them matches when everything else is equal.
            plain = {key: value for key, value in adopted.items() if key != "issues"}
            if adopted not in operations and plain not in operations:
                operations.append(adopted)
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
