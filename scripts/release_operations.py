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
ACTIVE_OPERATION_FILE = "operation-worker-active.json"
RESUME_REVIEW_PATH = "scripts/release_operation_resume.py"
PAUSED = "PAUSED"

LEDGER_HANDLER = "verify-migration-ledger@1"
FIXTURE_KICKOFF_HANDLER = "reviewed-fixture-kickoffs@1"
RESULT_REVIEW_HANDLER = "register-result-review-seeds@1"
TEAM_IDENTITY_HANDLER = "team-identity-reconciliation@1"
EXTERNAL_FIXTURE_HANDLER = "external-fixture-reconciliation@1"
PROVIDER_HOLD_HANDLER = "provider-integrity-holds@1"
PROVIDER_ASSESSMENT_HANDLER = "provider-integrity-assessment@1"
PROVIDER_POLICY_HANDLER = "provider-integrity-policy@1"
PROVIDER_IMPACT_HANDLER = "provider-integrity-impact@1"
PROVIDER_REMEDIATION_HANDLER = "provider-integrity-remediation@1"
# Same holds; the reviewed manifest is config/provider-integrity/<operation id>.json.
DECLARED_PROVIDER_HOLD_HANDLER = "provider-integrity-holds@2"
GLOBAL_RECONCILIATION_HANDLER = "global-fixture-reconciliation@1"
DUPLICATE_SWEEP_HANDLER = "duplicate-history-sweep@1"
# Reviewed wrong provider kickoffs, in config/provider-integrity/<operation id>.json.
PROVIDER_KICKOFF_HANDLER = "provider-kickoff-corrections@1"
# The owner's decision on a new provider, in config/provider-integrity/<operation id>.json.
PROVIDER_ADMISSION_HANDLER = "provider-assessed-admission@1"
API_FOOTBALL_VERIFY_HANDLER = "verify-api-football-deployment@1"
RETRY_RECOVERABLE_MAPPINGS_HANDLER = "retry-recoverable-mappings@1"
SETTLE_EXTERNAL_PREDICTIONS_HANDLER = "settle-external-predictions@1"
REQUALIFY_PROVISIONAL_FIXTURES_HANDLER = "requalify-provisional-fixtures@1"
GOVERNED_DUPLICATE_DELETION_HANDLER = "governed-duplicate-deletion@1"
REMEDIATE_RESOLUTION_BACKLOG_HANDLER = "remediate-resolution-backlog@1"
REMEDIATE_EXTERNAL_PREDICTIONS_BACKLOG_HANDLER = "remediate-external-predictions-backlog@1"
IDENTITY_STANDINGS_REMEDIATION_HANDLER = "remediate-identity-standings@1"
IDENTITY_STANDINGS_REMEDIATION_V2_HANDLER = "remediate-identity-standings@2"
STANDINGS_RECOVERY_HANDLER = "recover-standings@1"
CANONICAL_CONSOLIDATION_HANDLER = "canonical-identity-consolidation@1"
REPAIR_SOCCERVITAL_EVENTS_HANDLER = "repair-soccervital-events@1"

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


LIFECYCLE_TYPES = frozenset({"PERMANENT", "TEMPORARY"})
CONSERVATIVE_WRITE_RESOURCE = "database_conservative_all"
OPERATION_RESOURCES = frozenset(
    {
        "migration_ledger",
        "team_identities",
        "team_provider_mappings",
        "competition_identities",
        "competition_provider_mappings",
        "seasons",
        "fixtures",
        "fixture_provider_mappings",
        "fixture_observations",
        "provider_admission",
        "standings_snapshots",
        "external_predictions",
        "opta_rankings",
        "historical_recovery_ledger",
        "host_performance",
        CONSERVATIVE_WRITE_RESOURCE,
    }
)


def resources_conflict(
    req_read: Collection[str],
    req_write: Collection[str],
    held_read: Collection[str],
    held_write: Collection[str],
) -> list[str]:
    """Return sorted resource names that conflict between requested and held claims.

    Reads are shared; writes are exclusive against both reads and writes.
    CONSERVATIVE_WRITE_RESOURCE conflicts with any non-empty read or write claim.
    """
    rr = set(req_read)
    rw = set(req_write)
    hr = set(held_read)
    hw = set(held_write)
    conflicts_found: set[str] = (rw & (hr | hw)) | (rr & hw)
    if CONSERVATIVE_WRITE_RESOURCE in rw and (hr or hw):
        conflicts_found.add(CONSERVATIVE_WRITE_RESOURCE)
    if CONSERVATIVE_WRITE_RESOURCE in hw and (rr or rw):
        conflicts_found.add(CONSERVATIVE_WRITE_RESOURCE)
    return sorted(conflicts_found)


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
    # Mandatory lifecycle classification: PERMANENT or TEMPORARY.
    lifecycle: str = ""
    # Declared database/operational resources read and written by this handler.
    read_resources: frozenset[str] = frozenset()
    write_resources: frozenset[str] = frozenset()
    # Ordered progress stages emitted by this handler.
    progress_stages: tuple[str, ...] = ()
    # Explicit condition under which an execution or temporary operation is complete.
    completion_condition: str = ""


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
        lifecycle="TEMPORARY",
        read_resources=frozenset({"migration_ledger"}),
        progress_stages=("verify_migrations",),
        completion_condition="All declared Goose migration versions are present in goose_db_version.",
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
        lifecycle="TEMPORARY",
        read_resources=frozenset({"team_identities", "competition_identities"}),
        write_resources=frozenset({"fixtures"}),
        progress_stages=("apply_reviewed_kickoffs", "verify_refresh_work"),
        completion_condition="All reviewed kickoffs are applied and both dates are verified.",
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
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures"}),
        write_resources=frozenset({"fixture_observations"}),
        progress_stages=("register_seed_documents", "verify_result_reviews"),
        completion_condition="All reviewed seed documents are registered in the result review ledger.",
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
        lifecycle="PERMANENT",
        read_resources=frozenset({"competition_identities", "seasons"}),
        write_resources=frozenset(
            {
                "team_identities",
                "team_provider_mappings",
                "fixtures",
                "standings_snapshots",
                "external_predictions",
            }
        ),
        progress_stages=("prepare", "backup", "batch", "settle"),
        completion_condition="Standing cycle completes when all eligible team merge pairs are applied or held.",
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
        lifecycle="TEMPORARY",
        read_resources=frozenset({"team_identities", "competition_identities", "fixtures"}),
        write_resources=frozenset({"external_predictions", "fixture_provider_mappings"}),
        progress_stages=("plan_cohort", "reconcile_external_fixtures", "verify_retained_picks"),
        completion_condition="Frozen external fixture cohort has 0 remaining eligible items and retained picks are verified.",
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
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures"}),
        write_resources=frozenset({"fixture_observations"}),
        progress_stages=("verify_backup", "apply_provider_holds", "verify_quarantine"),
        completion_condition="All manifest fixtures with history have an open OPERATOR_HOLD.",
    ),
    PROVIDER_POLICY_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261218163001",),
        "football",
        ("config/provider-integrity/policy-v1.json",),
        25,
        "Completed assessment findings are evaluated into incidents and automatic restrictions.",
        "Evaluation is idempotent via open incident deduplication; retry safely.",
        execution="COOPERATIVE",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"provider_admission"}),
        write_resources=frozenset({"provider_admission"}),
        progress_stages=("evaluate_findings", "escalate_incidents"),
        completion_condition="Completed assessment findings evaluated under policy v1.",
    ),
    PROVIDER_IMPACT_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261218163003",),
        "football",
        ("python/football/src/football/product/provider_integrity/impact.py",),
        100,
        "Downstream IMPACT assessment completed for open incidents.",
        "IMPACT assessments are append-only; retry safely.",
        execution="COOPERATIVE",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "fixture_observations"}),
        write_resources=frozenset({"provider_admission"}),
        progress_stages=("assess_impact",),
        completion_condition="Downstream IMPACT assessment completed.",
    ),
    PROVIDER_REMEDIATION_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261218163001",),
        "football",
        ("python/football/src/football/product/provider_integrity/remediation.py",),
        50,
        "Incident-linked remediation receipts recorded.",
        "Remediation metrics read receipts only; retry safely.",
        execution="COOPERATIVE",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "provider_admission"}),
        write_resources=frozenset({"provider_admission"}),
        progress_stages=("assess_candidates", "record_receipts"),
        completion_condition="Incident remediation receipts recorded.",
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
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "fixture_observations", "fixture_provider_mappings"}),
        write_resources=frozenset({"provider_admission"}),
        progress_stages=("register_policy", "full_assessment", "verify_findings"),
        completion_condition="Both FULL and VERIFICATION provider integrity assessments are COMPLETED.",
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
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures"}),
        write_resources=frozenset({"fixture_observations"}),
        progress_stages=("verify_backup", "apply_provider_holds", "verify_quarantine"),
        completion_condition="All manifest fixtures with history have an open OPERATOR_HOLD.",
    ),
    PROVIDER_POLICY_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261218163001",),
        "football",
        ("config/provider-integrity/policy-v1.json",),
        25,
        "Completed assessment findings are evaluated into incidents and automatic restrictions.",
        "Evaluation is idempotent via open incident deduplication; retry safely.",
        execution="COOPERATIVE",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"provider_admission"}),
        write_resources=frozenset({"provider_admission"}),
        progress_stages=("evaluate_findings", "escalate_incidents"),
        completion_condition="Completed assessment findings evaluated under policy v1.",
    ),
    PROVIDER_IMPACT_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261218163003",),
        "football",
        ("python/football/src/football/product/provider_integrity/impact.py",),
        100,
        "Downstream IMPACT assessment completed for open incidents.",
        "IMPACT assessments are append-only; retry safely.",
        execution="COOPERATIVE",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "fixture_observations"}),
        write_resources=frozenset({"provider_admission"}),
        progress_stages=("assess_impact",),
        completion_condition="Downstream IMPACT assessment completed.",
    ),
    PROVIDER_REMEDIATION_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261218163001",),
        "football",
        ("python/football/src/football/product/provider_integrity/remediation.py",),
        50,
        "Incident-linked remediation receipts recorded.",
        "Remediation metrics read receipts only; retry safely.",
        execution="COOPERATIVE",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "provider_admission"}),
        write_resources=frozenset({"provider_admission"}),
        progress_stages=("assess_candidates", "record_receipts"),
        completion_condition="Incident remediation receipts recorded.",
    ),
    # Runs the provider's FULL assessment, then records the owner's reviewed decision that
    # cites it. The decision ledger refuses anything but a clean, sufficient assessment.
    PROVIDER_ADMISSION_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261213114007",),
        "football",
        (
            "config/provider-integrity/",
            "python/football/src/football/product/provider_assessed_admission.py",
            "python/football/src/football/product/provider_integrity/",
        ),
        1,
        "The provider's current decision is the manifest's, recorded by this operation and"
        " citing a COMPLETED FULL assessment without open findings.",
        "Nothing is admitted while a finding is open: the operation waits and assesses again."
        " To undo an admission record a new provider decision; history is kept.",
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "fixture_observations"}),
        write_resources=frozenset({"provider_admission"}),
        progress_stages=("run_full_assessment", "record_admission_decision"),
        completion_condition="Provider admission decision is recorded citing a clean COMPLETED FULL assessment.",
    ),
    PROVIDER_KICKOFF_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("20261206120004",),
        "football",
        (
            "config/provider-integrity/",
            "python/football/src/football/product/fixture_kickoff_authority.py",
            "python/football/src/football/product/provider_kickoff_corrections.py",
        ),
        1,
        "No manifest fixture still shows the wrong exact kickoff; each change is in"
        " football.fixture_kickoff_corrections.",
        "Committed corrections stay. Investigate the reported fixtures, then retry;"
        " a retry touches only rows that still show the wrong kickoff.",
        execution="COOPERATIVE",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"competition_identities", "team_identities"}),
        write_resources=frozenset({"fixtures"}),
        progress_stages=("verify_backup", "correct_kickoffs", "verify_kickoff_ledger"),
        completion_condition="No manifest fixture still shows the wrong kickoff.",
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
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "team_identities", "competition_identities"}),
        write_resources=frozenset({"external_predictions"}),
        progress_stages=("require_approval", "backfill_contextual_cohort", "verify_cohort"),
        completion_condition="Deployment-time cohort has 0 remaining eligible predictions.",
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
        lifecycle="TEMPORARY",
        write_resources=frozenset({"host_performance"}),
        progress_stages=("check_host_idle", "run_performance_benchmark", "record_evidence"),
        completion_condition="Idle-host release performance benchmark evidence is recorded.",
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
        lifecycle="TEMPORARY",
        write_resources=frozenset(
            {
                "historical_recovery_ledger",
                "fixtures",
                "fixture_observations",
                "external_predictions",
            }
        ),
        progress_stages=("launch_job", "monitor_ledger_stages", "verify_after_inventory"),
        completion_condition="Run ledger COMPREHENSIVE_HISTORY_471 is COMPLETED with after-inventory.",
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
        lifecycle="TEMPORARY",
        write_resources=frozenset(
            {
                "historical_recovery_ledger",
                "fixtures",
                "fixture_observations",
                "external_predictions",
            }
        ),
        progress_stages=("launch_job", "drain_result_recovery", "settle_and_verify"),
        completion_condition="Result recovery drain run ledger is COMPLETED with settlement verified.",
    ),
    GLOBAL_RECONCILIATION_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/global_reconciliation.py",
            "python/football/src/football/product/fixture_date_correction.py",
            "python/football/src/football/product/fixture_matchday_duplicates.py",
        ),
        10,
        "All candidate matchdays in the global reconciliation checkpoint are COMPLETED"
        " with date corrections and duplicate consolidations applied.",
        "Keep committed day checkpoints. Investigate any recorded failed day and retry"
        " the operation from Admin.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"team_identities", "competition_identities"}),
        write_resources=frozenset({"fixtures", "fixture_provider_mappings"}),
        progress_stages=("discover_candidate_days", "reconcile_matchdays", "verify_reconciliation"),
        completion_condition="All candidate matchdays in the global reconciliation checkpoint are COMPLETED.",
    ),
    # AUTONOMOUS_DUPLICATE_PREREQUISITES_V1 history sweep: Resolve Duplicates on every
    # candidate day every 24 hours and on the days R08 merges settle, independent of
    # R08's own state. Standing: it never completes, it waits for the next sweep.
    DUPLICATE_SWEEP_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/fixture_matchday_duplicates.py",
            "python/football/src/football/product/pair_failures.py",
        ),
        1,
        "Every candidate day was reassessed this sweep; each held or failed pair is in"
        " duplicate-unresolved.json with its reason until it settles.",
        "Committed days stay resolved. A failed day or pair is retried by the next sweep;"
        " investigate a recurring one from the register.",
        needs_migrations=False,
        follows_release=True,
        execution="COOPERATIVE",
        lifecycle="PERMANENT",
        read_resources=frozenset({"team_identities", "competition_identities"}),
        write_resources=frozenset({"fixtures", "fixture_provider_mappings"}),
        progress_stages=("discover_days", "sweep_duplicate_days", "publish_sweep_summary"),
        completion_condition="Standing cycle completes when all candidate days for the current sweep are assessed.",
    ),
    API_FOOTBALL_VERIFY_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/api_football.py",
            "python/football/src/football/product/sync.py",
        ),
        1,
        "Post-deployment MVP_SYNC completed with 100/90/10 quota limits, 10/min cap,"
        " VPN telemetry, stage timings, lock-wait timings, and baseline comparison.",
        "Inspect the recorded verification report; fix any quota, telemetry, or sync"
        " failure without mutating production quotas, then retry from Admin.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "fixture_provider_mappings"}),
        progress_stages=("wait_for_mvp_sync", "verify_quota_and_telemetry"),
        completion_condition="Post-deployment MVP_SYNC verification report has PASS status.",
    ),
    RETRY_RECOVERABLE_MAPPINGS_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/competition_identity_aliases.py",
            "python/football/src/football/product/team_identity_aliases.py",
            "python/football/src/football/product/external_prediction_matching.py",
            "python/football/src/football/product/external_match_recovery.py",
            "python/football/src/football/product/provider_coverage_recovery.py",
        ),
        1,
        "Curated aliases refreshed, eligible recoverable provider mappings retried,"
        " and external prediction associations re-evaluated; evidence report saved.",
        "Inspect the recorded recovery report and database state; fix any blocking"
        " error, then retry the operation from Admin without touching dependent settlement.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"team_identities", "competition_identities", "fixtures"}),
        write_resources=frozenset(
            {"team_provider_mappings", "competition_provider_mappings", "external_predictions"}
        ),
        progress_stages=(
            "refresh_aliases",
            "repair_coverage_gaps",
            "converge_providers",
            "recover_external_matches",
        ),
        completion_condition="Aliases refreshed, recoverable mappings retried, and external match recovery saved.",
    ),
    SETTLE_EXTERNAL_PREDICTIONS_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/external_prediction_recovery.py",
            "python/football/src/football/product/external_prediction_matching.py",
        ),
        1,
        "External predictions reconciled and settled after mapping recovery, with"
        " zero FAILED settlement items and evidence report saved.",
        "Inspect the recorded settlement report and failed prediction IDs, resolve"
        " the underlying cause, then retry the operation from Admin.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "fixture_observations"}),
        write_resources=frozenset({"external_predictions"}),
        progress_stages=("reconcile_external_predictions", "verify_zero_failures"),
        completion_condition="External predictions reconciled with 0 FAILED settlement items.",
    ),
    REQUALIFY_PROVISIONAL_FIXTURES_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        ("python/football/src/football/product/fixture_requalification.py",),
        1,
        "All eligible provisional fixtures promoted to VERIFIED in bounded batches"
        " and evidence report saved.",
        "Inspect the recorded requalification report and database state, then retry"
        " the operation from Admin.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"team_identities", "competition_identities"}),
        write_resources=frozenset({"fixtures"}),
        progress_stages=("requalify_provisional_batches", "verify_promotions"),
        completion_condition="No eligible provisional fixtures remain to promote.",
    ),
    GOVERNED_DUPLICATE_DELETION_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        ("python/football/src/football/product/fixture_deletion.py",),
        1,
        "Eligible DUPLICATE_RESOLVED copies physically deleted with backups,"
        " tombstones, and PROVIDER_INTEGRITY_DELETION_V1 receipts; report saved.",
        "Inspect the recorded deletion manifest and retention reasons, then retry"
        " the operation from Admin.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"team_identities", "competition_identities"}),
        write_resources=frozenset(
            {"fixtures", "fixture_provider_mappings", "fixture_observations", "external_predictions"}
        ),
        progress_stages=("backup_and_plan", "delete_duplicate_batches", "verify_tombstones"),
        completion_condition="All eligible DUPLICATE_RESOLVED copies are deleted and tombstoned.",
    ),
    CANONICAL_CONSOLIDATION_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/canonical_consolidation.py",
            "python/football/src/football/product/opta_power_rankings_sync.py",
        ),
        1,
        "Confirmed duplicate canonical teams and competitions consolidated with full"
        " dependency transfer, audit records, physical deletion, and Opta reconciliation.",
        "Inspect the recorded consolidation report and resume from the saved checkpoint.",
        needs_migrations=True,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        write_resources=frozenset(
            {
                "team_identities",
                "team_provider_mappings",
                "competition_identities",
                "competition_provider_mappings",
                "fixtures",
                "standings_snapshots",
                "opta_rankings",
                "external_predictions",
            }
        ),
        progress_stages=(
            "discover_duplicates",
            "consolidate_teams",
            "consolidate_competitions",
            "reconcile_opta",
            "verify_consolidation",
        ),
        completion_condition="Confirmed duplicate teams and competitions consolidated with 0 failures.",
    ),
    REMEDIATE_RESOLUTION_BACKLOG_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        ("python/football/src/football/product/resolution_backlog_remediation.py",),
        1,
        "All non-exempt Resolution Center backlog stages drained in bounded batches"
        " with suspended-provider quarantines preserved and report saved.",
        "Inspect the recorded remediation report and resume from the saved checkpoint.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"team_identities", "competition_identities"}),
        write_resources=frozenset(
            {"fixtures", "fixture_provider_mappings", "fixture_observations", "external_predictions"}
        ),
        progress_stages=(
            "baseline_dry_run",
            "promote_provisional",
            "reconcile_settled_natives",
            "dispose_unbound_natives",
            "verify_backlog_drained",
        ),
        completion_condition="All non-exempt Resolution Center backlog stages are drained and verified.",
    ),
    REMEDIATE_EXTERNAL_PREDICTIONS_BACKLOG_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        ("python/football/src/football/product/external_prediction_backlog_remediation.py",),
        1,
        "External Predictions backlog remediated in bounded batches (aliases, merges,"
        " duplicates, historical dates, rematch, and irreconcilable deletions) with report saved.",
        "Inspect the recorded remediation report and resume from the saved checkpoint.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        write_resources=frozenset(
            {"team_identities", "team_provider_mappings", "fixtures", "external_predictions"}
        ),
        progress_stages=(
            "baseline_dry_run",
            "seed_aliases_and_merges",
            "reconcile_dates_and_duplicates",
            "rematch_and_cleanup",
            "verify_backlog_remediation",
        ),
        completion_condition="External Predictions backlog remediation stages completed and verified.",
    ),
    IDENTITY_STANDINGS_REMEDIATION_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/identity_standings_remediation.py",
            "python/football/src/football/product/team_identity_aliases.py",
        ),
        1,
        "Curated aliases seeded, Trinidad competition redirected, Shabab Al Ghar mapped,"
        " Bolivia playoff round_name repaired, East Bengal ISL conflation repaired,"
        " eligible duplicate merges applied, and standings re-synced with report saved.",
        "Inspect the recorded remediation report and database state, then retry from Admin.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        write_resources=frozenset(
            {
                "team_identities",
                "team_provider_mappings",
                "competition_identities",
                "competition_provider_mappings",
                "standings_snapshots",
            }
        ),
        progress_stages=("apply_identity_repairs", "resync_standings", "verify_remediation"),
        completion_condition="All targeted identity repairs and standings re-syncs completed.",
    ),
    IDENTITY_STANDINGS_REMEDIATION_V2_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/identity_standings_remediation.py",
            "python/football/src/football/product/team_identity_aliases.py",
            "python/football/src/football/product/soccerway_standings.py",
            "python/football/src/football/product/standings_snapshots.py",
            "python/football/src/football/identity/names.py",
        ),
        1,
        "Remaining Soccerway team mappings, new teams, NO_STANDINGS_EXPECTED"
        " classifications, parser fixes, and standings re-sync completed with report saved.",
        "Inspect the recorded remediation report and database state, then retry from Admin.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        write_resources=frozenset(
            {
                "team_identities",
                "team_provider_mappings",
                "competition_identities",
                "standings_snapshots",
            }
        ),
        progress_stages=("apply_soccerway_identity_repairs", "resync_standings", "verify_remediation"),
        completion_condition="Remaining Soccerway identity, classification, and standings remediation completed.",
    ),
    STANDINGS_RECOVERY_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        (),
        "football",
        (
            "python/football/src/football/product/soccerway_standings.py",
            "python/football/src/football/product/standings_snapshots.py",
        ),
        25,
        "Bounded cross-provider standings recovery completed across Soccerway,"
        " API-Football, and football-data.org with report saved.",
        "Inspect the recorded recovery report and resume from the saved checkpoint.",
        needs_migrations=False,
        follows_release=True,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset(
            {
                "competition_identities",
                "competition_provider_mappings",
                "team_identities",
                "team_provider_mappings",
            }
        ),
        write_resources=frozenset({"standings_snapshots"}),
        progress_stages=(
            "discover_eligible_competitions",
            "recover_cross_provider_standings",
            "verify_standings_snapshots",
        ),
        completion_condition="All eligible competitions have recovered standings snapshots or zero recoverable items remain.",
    ),
    REPAIR_SOCCERVITAL_EVENTS_HANDLER: Handler(
        frozenset({"AUTOMATIC"}),
        ("202610090300",),
        "football",
        (
            "python/football/src/football/product/soccervital_event_repair.py",
            "python/football/src/football/product/operational_store.py",
            "python/football/src/football/providers/soccervital.py",
        ),
        25,
        "Zero eligible AUTO_ACCEPTED SoccerVital event observations remain unlinked, zero"
        " historical NORMALIZED_EVENTS penalty goals remain misclassified, REVIEW_REQUIRED and"
        " NO_DECISION records are preserved, no multi-fixture links exist, post-deployment"
        " event_telemetry is populated, and Live Sync Admin counts reconcile with the database.",
        "Committed batches are idempotent and preserved. Transient database errors retry"
        " automatically; inspect operation-evidence report.json on verification failure.",
        needs_migrations=True,
        follows_release=False,
        execution="BOUNDED_STEP",
        lifecycle="TEMPORARY",
        read_resources=frozenset({"fixtures", "fixture_provider_mappings"}),
        write_resources=frozenset({"fixture_observations"}),
        progress_stages=(
            "dry_run_inventory",
            "repair_associations",
            "repair_penalties",
            "verify_post_repair",
        ),
        completion_condition="Zero eligible AUTO_ACCEPTED unlinked SoccerVital event matches, zero misclassified historical penalty rows, preserved REVIEW_REQUIRED/NO_DECISION records, valid telemetry, and reconciled Admin counts.",
    ),
}


def check_handler_contract(handlers: dict[str, Handler]) -> None:
    """Every handler states how it yields to releases, its lifecycle, resources and stages."""
    for name, handler in handlers.items():
        if handler.execution not in EXECUTION_KINDS:
            raise ValueError(f"Handler {name} must declare execution in {sorted(EXECUTION_KINDS)}.")
        if (handler.execution == "DETACHED") != bool(handler.command):
            raise ValueError(f"Handler {name}: DETACHED is exactly the command handlers.")
        if handler.execution == "BOUNDED_STEP" and handler.batch_limit > MAX_BOUNDED_BATCH:
            raise ValueError(f"Handler {name}: BOUNDED_STEP batches are <= {MAX_BOUNDED_BATCH}.")
        if handler.lifecycle not in LIFECYCLE_TYPES:
            raise ValueError(f"Handler {name} must declare lifecycle in {sorted(LIFECYCLE_TYPES)}.")
        if not handler.read_resources <= OPERATION_RESOURCES:
            raise ValueError(f"Handler {name} has unknown read_resources.")
        if not handler.write_resources <= OPERATION_RESOURCES:
            raise ValueError(f"Handler {name} has unknown write_resources.")
        if handler.execution != "NO_DATABASE" and not (
            handler.read_resources or handler.write_resources
        ):
            raise ValueError(f"Handler {name} must declare read_resources or write_resources.")
        if not handler.progress_stages:
            raise ValueError(f"Handler {name} must declare progress_stages.")
        if not handler.completion_condition.strip():
            raise ValueError(f"Handler {name} must declare completion_condition.")


check_handler_contract(HANDLERS)


def provider_hold_manifest(operation: dict[str, Any]) -> str:
    """The reviewed manifest a provider hold, kickoff or admission names by its ID."""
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


OPTIONAL_OPERATION_FIELDS = frozenset(
    {"issues", "lifecycle", "resources", "completion_condition"}
)


def validate_resources(value: Any, handler: Handler) -> None:
    if not isinstance(value, dict) or value.keys() != {"read", "write"}:
        raise ValueError("Operation resources must be an object with 'read' and 'write' lists.")
    for mode in ("read", "write"):
        items = value[mode]
        if (
            not isinstance(items, list)
            or not all(isinstance(item, str) and item in OPERATION_RESOURCES for item in items)
            or len(items) != len(set(items))
        ):
            raise ValueError(f"Operation resources.{mode} must list unique valid resource names.")
    declared_read = set(value["read"])
    declared_write = set(value["write"])
    if CONSERVATIVE_WRITE_RESOURCE in declared_write:
        return
    if not handler.write_resources <= declared_write:
        raise ValueError(
            "Operation resources.write must include all handler write resources: "
            f"{sorted(handler.write_resources)}."
        )
    if not handler.read_resources <= (declared_read | declared_write):
        raise ValueError(
            "Operation resources.read must include all handler read resources: "
            f"{sorted(handler.read_resources)}."
        )


def validate_operation(value: Any, migrations: set[str]) -> dict[str, Any]:
    # ``issues``, ``lifecycle``, ``resources``, ``completion_condition`` are optional on
    # historical merged declarations, and required on new declarations via validate_new_declaration.
    if (
        not isinstance(value, dict)
        or value.keys() - OPTIONAL_OPERATION_FIELDS != V4_DECLARATION.keys()
    ):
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
    if "lifecycle" in value:
        if value["lifecycle"] not in LIFECYCLE_TYPES:
            raise ValueError(f"Operation lifecycle must be in {sorted(LIFECYCLE_TYPES)}.")
        if value["lifecycle"] != handler.lifecycle:
            raise ValueError(
                f"Operation lifecycle {value['lifecycle']} does not match handler {value['handler']} "
                f"lifecycle {handler.lifecycle}."
            )
    if "resources" in value:
        validate_resources(value["resources"], handler)
    if "completion_condition" in value:
        cond = value["completion_condition"]
        if not isinstance(cond, str) or not cond.strip() or len(cond) > 250:
            raise ValueError("Operation completion_condition must be a nonempty string <= 250 chars.")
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


def validate_new_declaration(
    operation: dict[str, Any], *, require_contract: bool = True
) -> None:
    if operation["handler"] == LEDGER_HANDLER and operation["classification"] == "MANUAL":
        raise ValueError(
            "verify-migration-ledger@1 cannot verify manual work; select a handler "
            "that verifies the declared work."
        )
    if operation["id"] in {origin[0] for origin in REVIEWED_LEGACY_OPERATIONS} or operation[
        "handler"
    ] in {FIXTURE_KICKOFF_HANDLER, RESULT_REVIEW_HANDLER}:
        raise ValueError("This handler or operation ID is reserved for the reviewed merge.")
    if require_contract:
        if operation.get("lifecycle") not in LIFECYCLE_TYPES:
            raise ValueError(
                f"New operation {operation['id']} must explicitly declare lifecycle "
                f"({', '.join(sorted(LIFECYCLE_TYPES))})."
            )
        if "resources" not in operation:
            raise ValueError(
                f"New operation {operation['id']} must explicitly declare resources "
                "({'read': [...], 'write': [...]})."
            )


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
        validate_new_declaration(operation, require_contract=False)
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


def effective_operation_contract(operation: dict[str, Any]) -> dict[str, Any]:
    """Return authoritative lifecycle, resource claims, progress stages and completion condition.

    Unknown/unverified handlers default conservatively to a broad write claim
    (database_conservative_all) so no operation can bypass conflict protection.
    """
    handler = HANDLERS.get(str(operation.get("handler") or ""))
    lifecycle = operation.get("lifecycle")
    if lifecycle not in LIFECYCLE_TYPES:
        lifecycle = handler.lifecycle if handler is not None else "TEMPORARY"
    resources = operation.get("resources")
    if isinstance(resources, dict) and "read" in resources and "write" in resources:
        effective_resources = {
            "read": sorted(set(resources["read"])),
            "write": sorted(set(resources["write"])),
        }
    elif handler is not None:
        effective_resources = {
            "read": sorted(handler.read_resources),
            "write": sorted(handler.write_resources),
        }
    else:
        effective_resources = {"read": [], "write": [CONSERVATIVE_WRITE_RESOURCE]}
    completion_condition = (
        operation.get("completion_condition")
        or (handler.completion_condition if handler is not None else "")
        or operation.get("verification_requirement")
        or "All declared work verified and completed."
    )
    progress_stages = list(
        operation.get("progress_stages")
        or (handler.progress_stages if handler is not None else ("execute",))
    )
    return {
        "lifecycle": lifecycle,
        "resources": effective_resources,
        "completion_condition": completion_condition,
        "progress_stages": progress_stages,
    }


def bind_origin(operation: dict[str, Any], sha: str, pull: int) -> dict[str, Any]:
    handler = HANDLERS[operation["handler"]]
    contract = effective_operation_contract(operation)
    return operation | {
        "merge_sha": sha,
        "source_pr": pull,
        "verification_requirement": handler.verification,
        "recovery_instructions": handler.recovery,
        "lifecycle": contract["lifecycle"],
        "resources": contract["resources"],
        "completion_condition": contract["completion_condition"],
        "progress_stages": contract["progress_stages"],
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


INTEGRATION_BODY_RE = re.compile(r"Integration branch for task #(\d+)")
MOTHER_PR_LABELS = frozenset({"mother-pr", "integration-authorized"})


def detect_mother_pr(
    pull_request: dict[str, Any] | None,
    registrations: list[dict[str, Any]] | None = None,
    *,
    child_merge_count: int = 0,
    manifest_count: int = 0,
) -> dict[str, Any]:
    """Identify a mother PR from programme registration, integration metadata and PR records."""
    pr = pull_request or {}
    pr_number = pr.get("number") if isinstance(pr.get("number"), int) else None
    head_ref = str(pr.get("head_ref") or "")
    labels = {str(label) for label in (pr.get("labels") or ()) if label}
    body = str(pr.get("body") or "")
    signals: list[str] = []
    task_issue: int | None = None

    for reg in registrations or ():
        if reg.get("mode") != "INTEGRATION":
            continue
        matches_pr = pr_number is not None and str(reg.get("mother_pr") or "") == str(pr_number)
        matches_branch = bool(head_ref) and reg.get("integration_branch") == head_ref
        if matches_pr or matches_branch:
            signals.append("programme_registration")
            if isinstance(reg.get("issue_number"), int):
                task_issue = reg["issue_number"]
            break

    if labels & MOTHER_PR_LABELS:
        signals.append("mother_pr_label")

    if match := INTEGRATION_BODY_RE.search(body):
        signals.append("integration_body")
        if task_issue is None:
            task_issue = int(match.group(1))

    if head_ref.startswith("integration/") and child_merge_count > 0:
        signals.append("integration_branch_child_merges")

    is_mother = bool(signals)
    reason = (
        f"Detected mother PR via {', '.join(signals)}."
        if is_mother
        else "Ordinary single-PR merge (no mother PR signals)."
    )
    return {
        "is_mother_pr": is_mother,
        "pr_number": pr_number,
        "head_ref": head_ref or None,
        "task_issue": task_issue,
        "signals": signals,
        "manifest_count": manifest_count,
        "reason": reason,
    }


def mother_pr_manifest_changes(
    run: Callable[..., str], base: str, head: str
) -> tuple[list[str], list[dict[str, str]]]:
    """List added manifests for a mother PR and record any mutated/invalid manifest as a blocker."""
    changes = run("diff", "--no-renames", "--name-status", base, head, "--", DECLARATIONS)
    paths: list[str] = []
    blockers: list[dict[str, str]] = []
    for line in changes.splitlines():
        if not line.strip():
            continue
        kind, _, path = line.partition("\t")
        stem = path.removeprefix(f"{DECLARATIONS}/").removesuffix(".json")
        if kind != "A" or path != f"{DECLARATIONS}/{stem}.json" or not IDENTIFIER.fullmatch(stem):
            blockers.append(
                {
                    "code": "MUTATED_OR_INVALID_MANIFEST",
                    "detail": "Merged declarations are immutable and must be valid JSON names.",
                    "manifest": path,
                }
            )
            continue
        paths.append(path)
    return paths, blockers


def operation_spec(operation: dict[str, Any]) -> dict[str, Any]:
    """Functional specification of an operation, independent of origin metadata."""
    return {
        "handler": operation["handler"],
        "classification": operation["classification"],
        "environment": operation["environment"],
        "database": operation["database"],
        "migrations": sorted(operation["migrations"]),
        "depends_on": sorted(operation["depends_on"]),
    }


def dedupe_signature(operation: dict[str, Any]) -> tuple[Any, ...]:
    """Canonical signature for deduplicating overlapping operations."""
    spec = operation_spec(operation)
    return (
        spec["handler"],
        spec["classification"],
        spec["environment"],
        spec["database"],
        tuple(spec["migrations"]),
        tuple(spec["depends_on"]),
    )


def _completed_ledger_migrations(
    existing_definitions: dict[str, dict[str, Any]],
    existing_progress: dict[str, dict[str, Any]],
) -> set[str]:
    covered: set[str] = set()
    for key, op in existing_definitions.items():
        if (
            op.get("handler") == LEDGER_HANDLER
            and existing_progress.get(key, {}).get("status") in SUCCESS
        ):
            covered.update(op.get("migrations") or ())
    return covered


def _skip_entry(op: dict[str, Any], path: str, reason: str, detail: str) -> dict[str, str]:
    return {
        "id": str(op["id"]),
        "handler": str(op["handler"]),
        "reason": reason,
        "detail": detail,
        "manifest": path,
    }


def _check_existing_or_obsolete(
    op: dict[str, Any],
    path: str,
    existing_definitions: dict[str, dict[str, Any]],
    existing_progress: dict[str, dict[str, Any]],
    completed_ledger: set[str],
) -> tuple[str, dict[str, str] | None]:
    key = op["id"]
    if existing := existing_definitions.get(key):
        status = existing_progress.get(key, {}).get("status", "PENDING")
        if status in SETTLED:
            reason = "ALREADY_COMPLETED" if status in SUCCESS else "ALREADY_SETTLED"
            return "SKIP", _skip_entry(op, path, reason, f"Preserved {status} operation {key}.")
        if operation_spec(existing) == operation_spec(op):
            return "SKIP", _skip_entry(
                op, path, "ALREADY_REGISTERED", f"Preserved existing {status} operation {key}."
            )
        return "BLOCK", {
            "code": "CONFLICTING_OPERATION",
            "detail": f"Operation {key} conflicts with an existing registered definition.",
            "manifest": path,
        }
    if op["handler"] == LEDGER_HANDLER and set(op["migrations"]) <= completed_ledger:
        return "SKIP", _skip_entry(
            op,
            path,
            "OBSOLETE_VERIFIED_MIGRATIONS",
            "Migrations already verified by a completed ledger operation.",
        )
    return "KEEP", None


def _merge_issues(target: dict[str, Any], extra: dict[str, Any]) -> None:
    if not extra.get("issues"):
        return
    merged = list(dict.fromkeys([*(target.get("issues") or ()), *extra["issues"]]))
    target["issues"] = merged[:5]


def _parse_mother_manifest(
    path: str,
    raw: str,
    migrations: set[str],
    sha: str,
    pr_number: int,
) -> tuple[list[dict[str, Any]] | None, dict[str, str] | None]:
    try:
        entries = parse_manifest(raw, migrations)
        for entry in entries:
            if (entry["id"], sha, pr_number) not in REVIEWED_LEGACY_OPERATIONS:
                validate_new_declaration(entry)
        return entries, None
    except ValueError as error:
        return None, {
            "code": "MALFORMED_DECLARATION",
            "detail": f"{path}: {error}",
            "manifest": path,
        }


def _dedupe_or_accept_mother_op(
    op: dict[str, Any],
    path: str,
    sha: str,
    pr_number: int,
    seen_by_id: dict[str, dict[str, Any]],
    seen_by_sig: dict[tuple[Any, ...], dict[str, Any]],
    remapped_ids: dict[str, str],
    skipped: list[dict[str, str]],
    blockers: list[dict[str, str]],
    accepted: list[dict[str, Any]],
    deferred: list[dict[str, str]],
) -> None:
    key, sig = op["id"], dedupe_signature(op)
    if prev := seen_by_id.get(key):
        if operation_spec(prev) == operation_spec(op):
            _merge_issues(prev, op)
            skipped.append(_skip_entry(op, path, "DUPLICATE_OPERATION", f"Duplicate of {key}."))
        else:
            blockers.append(
                {
                    "code": "CONFLICTING_OPERATION",
                    "detail": f"Conflicting declarations for operation {key}.",
                    "manifest": path,
                }
            )
        return
    if canonical := seen_by_sig.get(sig):
        remapped_ids[key] = canonical["id"]
        _merge_issues(canonical, op)
        skipped.append(
            _skip_entry(
                op, path, "OVERLAPPING_OPERATION", f"Overlaps with {canonical['id']}; deduplicated."
            )
        )
        return
    bound = bind_origin(op, sha, pr_number)
    seen_by_id[key] = bound
    seen_by_sig[sig] = bound
    accepted.append(bound)
    deferred.append(
        {
            "id": key,
            "handler": bound["handler"],
            "classification": bound["classification"],
            "purpose": bound["purpose"],
            "manifest": path,
        }
    )


def resolve_mother_pr_operations(
    sha: str,
    pr_number: int,
    manifests: list[tuple[str, str]],
    migrations: set[str],
    existing_definitions: dict[str, dict[str, Any]],
    existing_progress: dict[str, dict[str, Any]],
    manifest_blockers: list[dict[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Filter NONE/completed/obsolete/duplicate mother PR ops and surface genuine blockers."""
    completed_ledger = _completed_ledger_migrations(existing_definitions, existing_progress)
    skipped: list[dict[str, str]] = []
    deferred: list[dict[str, str]] = []
    blockers: list[dict[str, str]] = list(manifest_blockers or ())
    accepted: list[dict[str, Any]] = []
    seen_by_id: dict[str, dict[str, Any]] = {}
    seen_by_sig: dict[tuple[Any, ...], dict[str, Any]] = {}
    remapped_ids: dict[str, str] = {}
    ignored_none = 0

    for path, raw in manifests:
        entries, parse_blocker = _parse_mother_manifest(path, raw, migrations, sha, pr_number)
        if parse_blocker is not None:
            blockers.append(parse_blocker)
            continue
        if not entries:
            ignored_none += 1
            continue
        for op in entries:
            disposition, info = _check_existing_or_obsolete(
                op, path, existing_definitions, existing_progress, completed_ledger
            )
            if disposition == "BLOCK" and info is not None:
                blockers.append(info)
            elif disposition == "SKIP" and info is not None:
                skipped.append(info)
            else:
                _dedupe_or_accept_mother_op(
                    op,
                    path,
                    sha,
                    pr_number,
                    seen_by_id,
                    seen_by_sig,
                    remapped_ids,
                    skipped,
                    blockers,
                    accepted,
                    deferred,
                )

    for op in accepted if remapped_ids else ():
        op["depends_on"] = list(
            dict.fromkeys(remapped_ids.get(dep, dep) for dep in op["depends_on"])
        )
    if accepted:
        try:
            merged_defs = {**existing_definitions, **{o["id"]: o for o in accepted}}
            validate_graph(list(merged_defs.values()))
        except ValueError as error:
            blockers.append(
                {"code": "INVALID_DEPENDENCY_GRAPH", "detail": str(error), "manifest": ""}
            )

    return accepted, {
        "manifests_inspected": len(manifests),
        "ignored_none_manifests": ignored_none,
        "skipped_operations": skipped,
        "deferred_operations": deferred,
        "blockers": blockers,
    }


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
                    if entry["handler"] in {
                        DECLARED_PROVIDER_HOLD_HANDLER,
                        PROVIDER_KICKOFF_HANDLER,
                        PROVIDER_ADMISSION_HANDLER,
                    }:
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
            if not any(
                plain == {key: value for key, value in existing.items() if key in V4_DECLARATION}
                and ("issues" not in existing or existing["issues"] == adopted.get("issues"))
                for existing in operations
            ):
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
