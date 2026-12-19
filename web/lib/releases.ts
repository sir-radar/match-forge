import { ContractError } from "@/lib/admin-errors";
import { parsePagination, type Pagination } from "@/lib/contracts";

const base = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080";

type ReleaseGates = { ci: string; backup: string; migration: string; service: string; recovery: string };
type ReleaseEvent = { at: string; event: string; detail: string };
type ReleaseEnvironmentProblem = { name: string; scope: string; problem: string; services: string[]; instruction: string };
type ReleaseEnvironment = { status: string; checked_at: string; scopes?: string[]; problems?: ReleaseEnvironmentProblem[]; build_variables?: string[]; retry?: string | null };
type ReleaseMigrationEffect = { effect: string; previous_build_compatible: boolean; reason: string; irreversible?: boolean };
type ReleaseMigrationFinding = { line: number; effect: string; timing: string; statement: string; reason: string };
type ReleaseMigrationAnalysis = { detected_effect: string; immediate_data_change: boolean; runtime_behavior_change: boolean; findings: ReleaseMigrationFinding[] };
type ReleaseRestorePlan = { mode: string; jobs: number; reason: string | null; archive_bytes: number; free_bytes: number; required_bytes: number };
type ReleaseBackupTimings = {
  dump_and_upload_seconds?: number; checksum_read_seconds?: number; stage_and_checksum_seconds?: number;
  archive_list_seconds?: number; restore_seconds?: number; restore_plan?: ReleaseRestorePlan;
  cleanup_seconds?: number; retention_seconds?: number; retention_and_copy_seconds?: number;
  rehearsal_schema_seconds?: number; rehearsal_restore_seconds?: number; rehearsal_verify_seconds?: number;
};
export type ReleaseBackupPoint = {
  destination: string; snapshot_id: string; scope: string; scope_note: string; captured_at: string; verified_at: string; bytes?: number; toc_entries?: number;
  target_tables?: string[];
  restore_rehearsal: {
    status: string; duration_seconds: number; mode?: string; jobs?: number; fallback?: string | null; server_settings?: string;
    sequences_checked?: number; foreign_keys_checked?: number; views_checked?: number;
  } | null;
  timings?: ReleaseBackupTimings;
};
type RestoreSample = { sha: string; bytes: number; seconds: number; mode?: string };
type RestoreComparison =
  | { status: "CURRENT_UNAVAILABLE" }
  | { status: "NO_COMPARABLE_BASELINE"; current: RestoreSample }
  | { status: "COMPARABLE"; current: RestoreSample; previous: RestoreSample; improvement_percent: number };

type ReleasePull = { number: number; url: string };
type ReleaseCI = { run_id: number | null; attempt: number | null; checked_at: string };
type IncludedMerge = { sha: string; pull_request: ReleasePull; ci_workflow: ReleaseCI };

const OPERATION_LABELS = {
  NOT_REQUIRED: "Not required", PENDING: "Pending", WAITING_FOR_PREREQUISITES: "Waiting for prerequisites",
  AWAITING_WORKER: "Awaiting the operation worker", WAITING_FOR_CUTOVER: "Waiting for release cutover",
  WAITING_FOR_RESOURCES: "Waiting for resources", WAITING_FOR_EXECUTOR: "Following another executor",
  WAITING_FOR_APPROVAL: "Waiting for owner approval", RUNNING: "Running", PAUSED: "Paused", RETRY_SCHEDULED: "Retry scheduled",
  COMPLETED: "Completed", FAILED: "Failed", BLOCKED: "Blocked", CANCELLED: "Cancelled", SUPERSEDED: "Superseded",
} as const;
export type OperationResources = { read: string[]; write: string[] };
export type OperationStageDetail = {
  status: string; description?: string; completed_units: number; total_units?: number | null;
  remaining_units?: number | null; failed_units: number; skipped_units: number; verified: boolean;
  started_at?: string; completed_at?: string; error?: string;
};
export type OperationProgressEvent = { at: string; kind: string; stage?: string; message: string; count?: number };
export type OperationUniversalProgress = {
  current_stage?: string; current_activity?: string; completed_units: number; total_units?: number | null;
  remaining_units?: number | null; progress_percent?: number | null; indeterminate_reason?: string;
  scope_expanded?: boolean; successful_units: number; failed_units: number; skipped_units: number;
  skipped_reasons?: Record<string, number>; started_at?: string; last_progress_at?: string;
  estimated_completion?: string; next_stage?: string; last_error?: string; blocker?: string;
  cycle_number?: number; last_completed_cycle_at?: string; next_scheduled_at?: string;
  stage_details?: Record<string, OperationStageDetail>; recent_events?: OperationProgressEvent[];
};
export type OperationScheduling = {
  execution_token?: string; held_resources?: OperationResources; blocking_operations?: string[];
  conflicting_resources?: string[]; waiting_since?: string; queue_position?: number;
  last_scheduler_evaluation_at?: string; lease_expires_at?: string;
};
export type OperationStallAssessment = {
  state: string; reason?: string; evidence?: Record<string, unknown>;
};
export type OperationLifecycle = "PERMANENT" | "TEMPORARY" | "UNCLASSIFIED";
export type ReleaseOperation = {
  id: string; handler: string; classification: "AUTOMATIC" | "APPROVAL_REQUIRED" | "MANUAL";
  lifecycle?: OperationLifecycle; completion_condition?: string; resources?: OperationResources;
  progress?: OperationUniversalProgress; scheduling?: OperationScheduling; stall_assessment?: OperationStallAssessment;
  purpose: string; environment: string; database: string; source_pr: number; merge_sha: string;
  verification_requirement?: string; recovery_instructions?: string; superseded_by?: string;
  verified_decisions?: number; depends_on: string[]; status: keyof typeof OPERATION_LABELS;
  started_at?: string; completed_at?: string; executing_sha?: string; verified_sha?: string;
  cutoff?: string; checkpoint?: string; processed?: number; changed?: number; remaining?: number;
  reason?: string; retry_attempts?: number; max_attempts?: number; retry_token?: string; next_attempt_at?: string;
  updated_at?: string; paused_at?: string; paused_status?: string; resumed_at?: string; job_stopping?: boolean;
  invalid_checkpoint?: boolean; failure?: OperationFailure;
  resume_review?: OperationResumeReview; resume_review_id?: string;
  pause_action?: "PAUSE" | "RESUME"; pause_request?: "PAUSE_REQUESTED" | "RESUME_REQUESTED";
  approval_reference?: string; declaration_sha256?: string; verification?: string;
  backup_evidence?: { snapshot_id: string; sha256: string; verified_at: string; restore: string };
  issues?: number[]; ledger_kind?: string; launches?: number; issue_report_error?: string; observation_error?: string;
  job?: OperationJob; last_job?: OperationJob;
  executor?: { backend_pid: number; application: string; since: string };
  stages?: Record<string, { status: string; started_at?: string; finished_at?: string; error?: string }>;
  measurements?: Record<string, { before: number | null; after: number | null }>;
  issue_reports?: Record<string, { report: string; url?: string }>;
  /** The duplicate history sweep's latest report (#1197); other operations have none. */
  duplicate_sweep?: { summary?: DuplicateSweepSummary };
  /** Times the step gave its lock to a waiting release, and how long that took (#929). */
  cutover_yields?: { count: number; last_at?: string; last_seconds?: number; max_seconds?: number; breaches?: number };
};
type OperationResumeReview = {
  state: "STALE_RESUME_RECORD" | "REVIEW_REQUIRED" | "READY_TO_RESUME";
  serving_sha: string; review_id?: string;
  changes: { path: string; before: string | null; after: string | null }[];
  missing_migrations: number[]; unexpected_migrations: number[];
};
type OperationJob = {
  job_id: string; pid: number; started_at: string; release_sha: string; log?: string;
  exit_code?: number | null; finished_at?: string; stopped_for_pause?: boolean; stopped_for_cutover?: boolean;
};
/** One duplicate history sweep's own numbers: this sweep's days and resolutions, and the
 * register of held and failed pairs as it stands. Never added up across sweeps. */
export type DuplicateSweepSummary = {
  started_at: string | null; completed_at: string | null; next_sweep_at: string | null;
  days: Record<"discovered" | "scheduled" | "done" | "left" | "failed", number>;
  pairs: Record<"resolved" | "dismissed" | "awaiting_evidence" | "owner_decision" | "failed" |
    "permission_refused" | "unconfirmed" | "recurring", number> & { recreated: number | null };
  reasons: Record<string, number>; permission_refusals: Record<string, number>;
  failure_classes: Record<string, number>;
};
/** The worker's last recorded problem: a plain summary, the raw reason and the failed stage. */
type OperationFailure = { at: string; summary: string; error?: string; stage?: string };
export const operationLabel = (status: ReleaseOperation["status"]) => OPERATION_LABELS[status];

/** A permanent operation between cycles: its last cycle finished and the worker set the next one. */
export const isHealthyIdle = (operation: ReleaseOperation) =>
  operation.lifecycle === "PERMANENT" && operation.status === "WAITING_FOR_PREREQUISITES" && !operation.failure &&
  Boolean(operation.progress?.last_completed_cycle_at && operation.progress.next_scheduled_at);

/** The execution state in words. It never restates the lifecycle, which has its own badge. */
export const operationStateLabel = (operation: ReleaseOperation) =>
  isHealthyIdle(operation) ? "Healthy, next cycle scheduled" : operationLabel(operation.status);
const statusText = (status: string | undefined) =>
  status !== undefined && Object.hasOwn(OPERATION_LABELS, status) ? OPERATION_LABELS[status as ReleaseOperation["status"]] : "Pending";
const count = (value: number) => value.toLocaleString("en-GB");
const stageName = (name: string) => name.toLowerCase().replaceAll("_", " ");

/** One short line of progress an owner can read at a glance, or null when nothing is measured yet. */
export function operationProgress(operation: ReleaseOperation, date: (value: string | undefined) => string): string | null {
  const parts: string[] = [];
  if (operation.status === "PAUSED") {
    parts.push(`Paused ${date(operation.paused_at)}; resumes as ${statusText(operation.paused_status).toLowerCase()}`);
    if (operation.job_stopping) parts.push("the stopped job is still exiting");
  }
  const univ = operation.progress;
  if (univ) {
    if (univ.cycle_number !== undefined) {
      parts.push(`Cycle ${count(univ.cycle_number)}`);
    }
    if (univ.current_stage) {
      parts.push(`Stage: ${stageName(univ.current_stage)}`);
    }
    const { completed_units: done, total_units: total, remaining_units: rem, progress_percent: pct } = univ;
    if (total !== undefined && total !== null && total > 0) {
      const pctText = pct !== undefined && pct !== null ? ` (${pct}%)` : "";
      parts.push(`${count(done)} / ${count(total)} units${pctText}` + (rem !== undefined && rem !== null ? ` · ${count(rem)} remaining` : ""));
    } else if (done > 0 || (rem !== undefined && rem !== null)) {
      parts.push(`${count(done)} completed` + (rem !== undefined && rem !== null ? ` · ${count(rem)} remaining` : "") + " · indeterminate total");
    }
    if (univ.failed_units > 0) parts.push(`${count(univ.failed_units)} failed`);
    if (univ.skipped_units > 0) parts.push(`${count(univ.skipped_units)} skipped`);
  } else {
    const stages = Object.entries(operation.stages ?? {});
    if (stages.length > 0) {
      const done = stages.filter(([, stage]) => stage.status === "COMPLETED").length;
      const current = stages.find(([, stage]) => stage.status === "FAILED") ?? stages.find(([, stage]) => stage.status === "RUNNING");
      parts.push(`${done} of ${stages.length} stages done` + (current ? ` · ${stageName(current[0])} ${current[1].status === "FAILED" ? "failed" : "running"}` : ""));
    }
    const { processed, remaining } = operation;
    if (processed !== undefined && remaining !== undefined && processed + remaining > 0) {
      parts.push(`${count(processed)} processed · ${count(remaining)} remaining (${Math.floor(processed * 100 / (processed + remaining))}%)`);
    } else if (processed !== undefined) {
      parts.push(`${count(processed)} processed`);
    } else if (remaining !== undefined) {
      parts.push(`${count(remaining)} remaining`);
    }
  }
  if (operation.retry_attempts !== undefined && operation.retry_attempts > 0) {
    parts.push(`attempt ${operation.retry_attempts}${operation.max_attempts ? ` of ${operation.max_attempts}` : ""} failed`);
  }
  const yields = operation.cutover_yields;
  if (yields && yields.count > 0) {
    parts.push(`gave way to releases ${count(yields.count)}× (longest ${Math.round(yields.max_seconds ?? 0)} s)` +
      (yields.breaches ? ` · ${count(yields.breaches)} late` : ""));
  }
  return parts.length ? parts.join(" · ") : null;
}

/** What happens next, or what the owner should do, in one sentence. */
export function operationNextStep(operation: ReleaseOperation, date: (value: string | undefined) => string): string | null {
  if (operation.pause_request === "PAUSE_REQUESTED") return "Pause requested; the operation worker applies it after its current step.";
  if (operation.pause_request === "RESUME_REQUESTED") return "Resume requested; the operation worker continues it on its next cycle.";
  if (isHealthyIdle(operation)) {
    return `Last cycle completed ${date(operation.progress?.last_completed_cycle_at)}; next cycle ${date(operation.progress?.next_scheduled_at)}.`;
  }
  switch (operation.status) {
    case "PAUSED": return "Other operations run first. Resume it to continue from the saved checkpoint.";
    case "FAILED": return operation.retry_token ? "Review the problem, then select Retry." : "Review the problem; a retry becomes available on the next worker cycle.";
    case "RETRY_SCHEDULED": return `Retries automatically ${date(operation.next_attempt_at)}.`;
    case "BLOCKED": return operation.recovery_instructions ?? "Resolve the blocker; the worker checks again every cycle.";
    case "WAITING_FOR_APPROVAL": return "Record the exact owner approval to continue.";
    case "WAITING_FOR_EXECUTOR": return `Another executor holds the run ledger; checking again ${date(operation.next_attempt_at)}.`;
    case "WAITING_FOR_RESOURCES": {
      const blockers = operation.scheduling?.blocking_operations;
      const resources = operation.scheduling?.conflicting_resources;
      if (blockers?.length) {
        return `Waiting for ${blockers.join(", ")}${resources?.length ? ` (${resources.join(", ")})` : ""}; starts automatically when resources clear.`;
      }
      return `Waiting for conflicting resources; checking again ${date(operation.next_attempt_at)}.`;
    }
    case "AWAITING_WORKER": return "Check that the operation worker service is running.";
    default: return null;
  }
}

export type ReleaseMotherPRExemption = {
  applied: boolean;
  pr_number?: number;
  head_ref?: string;
  task_issue?: number;
  detection_signals?: string[];
  reason?: string;
  manifests_inspected: number;
  ignored_none_manifests: number;
  skipped_operations?: { id: string; handler: string; reason: string; detail: string; manifest: string }[];
  deferred_operations?: { id: string; handler: string; classification: string; purpose: string; manifest: string }[];
  blockers?: { code: string; detail: string; manifest: string }[];
  evaluated_at?: string;
};

type ReleaseDeploymentImpact = {
  docs_only: boolean;
  affected_components: string[];
  unaffected_components: string[];
  reusable_artifacts: string[];
  services_to_restart: string[];
  fallback_full_build: boolean;
  fallback_reason?: string | null;
};

type ReleaseBackupDecision = {
  risk_level: string;
  backup_requirement: string;
  method: string;
  reason: string;
  target_tables?: string[];
  reused_snapshot_id?: string;
  reused_captured_at?: string;
  escalated: boolean;
  escalation_reason?: string;
};

type ReleaseBudgetBreach = { stage: string; seconds: number; budget_seconds: number };

type ReleasePerformanceSummary = {
  queue_wait_seconds: number;
  active_execution_seconds: number;
  backup_wait_seconds: number;
  slowest_stage?: string | null;
  slowest_stage_seconds?: number | null;
  budget_breaches?: ReleaseBudgetBreach[];
  bottlenecks?: string[];
  recovered_stages?: string[];
};

type ReleaseLockContention = {
  lock_name: string;
  holder_pid: number;
  holder_alive: boolean;
  acquired_at?: string;
  waited_seconds?: number | null;
};

type ReleasePerformanceComparison = {
  baseline_average_seconds?: number;
  recent_average_seconds?: number;
  duration_improvement_percent?: number;
  baseline_backup_wait_avg_seconds?: number;
  recent_backup_wait_avg_seconds?: number;
  backup_wait_reduction_percent?: number;
  baseline_sample_count: number;
  recent_sample_count: number;
};

type ReleaseExemptionAction = {
  token: string;
  code: "MISSING_OPERATION_DECLARATION" | "INVALID_OPERATION_DECLARATION";
  merge_sha: string;
  pull_request: number;
  detail: string;
};

export type ReleaseManualExemption = {
  sha: string;
  pull_request: number;
  code: string;
  reason: string;
  exempted_by: string;
  exempted_at: string;
};

export type ReleaseRecord = {
  release_id: string; sha: string; kind: string; state: string; step: string; attempts: number;
  service_deployed_at?: string; operations_completed_at?: string; deployment_duration_seconds?: number;
  operations_state?: "PENDING" | "OPERATIONS_COMPLETED" | "NOT_REQUIRED";
  rollout_state?: "SERVICE_DEPLOYED" | "ROLLOUT_COMPLETE"; operations?: ReleaseOperation[];
  mother_pr_exemption?: ReleaseMotherPRExemption;
  exemption_action?: ReleaseExemptionAction;
  undeclared_exemptions?: ReleaseManualExemption[];
  discovered_at: string; finished_at?: string; step_started_at?: string;
  superseded_by?: string; included_merges?: IncludedMerge[]; next_attempt_at?: string | null; gates: ReleaseGates;
  risk?: string; added_migrations?: number[]; backup_requirement?: string; rollback?: string; writers_fenced?: boolean;
  migration_effects?: Record<string, ReleaseMigrationEffect | null>; migration_analysis?: Record<string, ReleaseMigrationAnalysis | null>;
  outcome?: string; blocked_reason?: string | null; ci_detail?: string;
  environment?: ReleaseEnvironment | null; timings?: Record<string, number>; duration_seconds?: number;
  build_preparation?: { reused: boolean; stages_seconds: Record<string, number>; web_build_cache?: "WARM" | "COLD" | "RESET" | "REUSED" | null;
    stage_mode?: "PARALLEL" | "SERIAL"; available_memory_mb?: number; reused_artifacts?: Record<string, string> };
  deployment_impact?: ReleaseDeploymentImpact | null;
  backup_decision?: ReleaseBackupDecision | null;
  performance_summary?: ReleasePerformanceSummary | null;
  lock_contention?: ReleaseLockContention | null;
  restarted_services?: string[];
  kept_services?: string[];
  fence_waited_seconds?: number;
  backup_progress?: ReleaseBackupProgress; backup_progress_interrupted?: ReleaseBackupProgress;
  pull_request?: ReleasePull | null; migration_version?: number | null;
  backup_point?: ReleaseBackupPoint | null; restore_comparison?: RestoreComparison;
  ci_workflow?: ReleaseCI;
  retry_action?: { token?: string; reason?: string };
  retry?: { trigger: "ADMIN" | "CI_RERUN"; requested_at: string; request_id?: string };
  events?: ReleaseEvent[];
};
type ReleaseRunning = { sha: string; release_id: string; verified: boolean; migration_version: number | null; deployed_at: string | null };
export type ReleaseBackupDestination = {
  name: string; kind: string; role: string; available: boolean; reason: string | null; points: number;
  latest_point?: { snapshot_id: string; kind: string; captured_at: string; verified_at: string; bytes: number; restore_rehearsal: string | null };
  last_integrity_check_at?: string | null; repository_bytes?: number; free_bytes?: number; max_repository_bytes?: number; min_free_bytes?: number;
  keep_last?: number; keep_daily?: number; keep_weekly?: number; protects_against?: string[]; does_not_protect_against?: string[];
  location?: ReleaseBackupLocation;
};
// Where a destination physically writes; storage is INTERNAL or EXTERNAL only when macOS reports it.
export type ReleaseBackupLocation = {
  path: string | null; mounted: boolean; storage: "INTERNAL" | "EXTERNAL" | "UNKNOWN";
  mount_point?: string; volume_name?: string; volume_uuid?: string; filesystem?: string; bus?: string;
  free_bytes?: number; capacity_bytes?: number; expected_volume_uuid?: string; identity_verified?: boolean;
};
export type ReleaseBackupCopyStatus = {
  state: "COMPLETED" | "WAITING_FOR_DESTINATION" | "WAITING_FOR_IDLE" | "DUE" | "RETRY_SCHEDULED";
  detail: string; pending_points: number; pending_logical_bytes: number; pending_since: string | null;
  newest_copied_point: string | null; newest_point_copied: boolean;
  failures?: number; error?: string; failed_at?: string; next_attempt_at?: string; last_attempt_at?: string; last_success_at?: string;
};
// Issue #465: the supervisor's record of the operation worker, current even during a long build.
type ReleaseOperationWorker = {
  checked_at: string; worker: "NOT_STARTED" | "RUNNING" | "WAITING" | "BACKING_OFF" | "STOPPED";
  worker_pid: number | null; started_at: string | null; last_exit_at: string | null; last_exit_status: number | null;
  consecutive_failures: number; next_start_at: string | null; reason: string; stale: boolean;
};
const WORKER_LABELS: Record<ReleaseOperationWorker["worker"], string> = { NOT_STARTED: "not started", RUNNING: "running", WAITING: "waiting", BACKING_OFF: "backing off after a failure", STOPPED: "stopped" };
export const operationWorkerLabel = (worker: ReleaseOperationWorker["worker"]) => WORKER_LABELS[worker];
// Issue #465: the backup gate's running phase and measured phase times; no estimate of what remains.
type ReleaseBackupProgress = {
  started_at: string; phase: string | null; phase_started_at: string | null;
  completed: { phase: string; seconds: number }[]; finished_at?: string;
};
// Standby physical release points: mode, standby health, verified points and whether a release may use one.
type ReleaseBackupPhysicalPoint = { point_id: string; state: string; reason?: string; started_at?: string; finished_at?: string; stop_lsn?: string; amcheck?: string };
export type ReleaseBackupPhysical = {
  mode: "OFF" | "STANDBY" | "GATE";
  standby: { state: string; lag_bytes?: number; replay_age_seconds?: number; observed_at?: string };
  newest_verified: ReleaseBackupPhysicalPoint | null; last_attempt: ReleaseBackupPhysicalPoint | null; real_data_evidence: ReleaseBackupPhysicalPoint | null;
  gate: { open: boolean; reason: string }; error?: string;
};
export type ReleaseBackups = { observed_at: string; activity: string; message: string; destinations: ReleaseBackupDestination[]; copies?: Record<string, string>; copy_status?: Record<string, ReleaseBackupCopyStatus>; physical?: ReleaseBackupPhysical };
export type BuildCacheName = "uv" | "go-build" | "go-modules" | "cargo-target" | "next-build";
export type BuildCacheRequest = { request_id: string; requested_at: string; caches: BuildCacheName[]; waiting_for?: string };
type ReleaseBuildCache = {
  root: string; observed_at: string; entries: { name: BuildCacheName; bytes: number }[];
  pending: BuildCacheRequest | null;
  last_prune?: BuildCacheRequest & { status: string; detail: string; cleared: BuildCacheName[]; freed_bytes: number; started_at: string; finished_at: string };
};
export const BUILD_CACHE_LABELS: Record<BuildCacheName, string> = {
  uv: "Python packages (uv)", "go-build": "Go build cache", "go-modules": "Go modules", "cargo-target": "Rust build output (Cargo)", "next-build": "Next.js build cache",
};
type DeploymentPause = { paused: boolean; paused_at?: string };
export type ReleaseView = {
  deployment_pause?: DeploymentPause;
  installed: boolean; message?: string; updated_at?: string; serving_commit: string; serving_matches: boolean;
  running: ReleaseRunning | null; previous: ReleaseRunning | null; latest_merged: ReleaseRecord | null;
  releases: ReleaseRecord[];
  active_operations?: ReleaseOperation[];
  operation_worker?: ReleaseOperationWorker;
  pagination: Pagination;
  agent: { last_cycle_at: string; remote: string; message: string; health: string; activity?: string };
  queue?: {
    target: ReleaseRecord | null; blocked_on: ReleaseRecord | null; pending: number;
    oldest_detected_at?: string; last_failure: ReleaseRecord | null;
  };
  recovery: {
    pitr: string; wal_rate_bytes_per_day: number | null;
    archive?: { archive_mode: string; archived_count: number; failed_count: number; last_failed_at: string | null };
    governed_point?: { snapshot_id: string; scope: string; captured_at: string; verified_at: string; excluded_dependencies: number };
  };
  backups?: ReleaseBackups | null;
  build_cache?: ReleaseBuildCache | null;
  performance_comparison?: ReleasePerformanceComparison | null;
};

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);

function positiveNumber(value: unknown): boolean {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function isRestoreSample(value: unknown): boolean {
  return isObject(value) && typeof value.sha === "string" && value.sha.length > 0 &&
    positiveNumber(value.bytes) && positiveNumber(value.seconds) &&
    (value.mode === undefined || typeof value.mode === "string");
}

function isRestoreComparison(value: unknown): boolean {
  if (!isObject(value)) return false;
  switch (value.status) {
    case "CURRENT_UNAVAILABLE": return true;
    case "NO_COMPARABLE_BASELINE": return isRestoreSample(value.current);
    case "COMPARABLE": return isRestoreSample(value.current) && isRestoreSample(value.previous) &&
      typeof value.improvement_percent === "number" && Number.isFinite(value.improvement_percent);
    default: return false;
  }
}

function isRetryAction(value: unknown): boolean {
  if (!isObject(value)) return false;
  if (typeof value.token === "string") return /^[0-9a-f]{32}$/.test(value.token) && value.reason === undefined;
  return value.token === undefined && typeof value.reason === "string";
}

function isRetry(value: unknown): boolean {
  if (!isObject(value) || typeof value.requested_at !== "string") return false;
  if (value.trigger === "CI_RERUN") return value.request_id === undefined;
  return value.trigger === "ADMIN" && typeof value.request_id === "string" && /^[0-9a-f]{32}$/.test(value.request_id);
}

function isCIWorkflow(value: unknown): boolean {
  if (!isObject(value) || typeof value.checked_at !== "string") return false;
  if (value.run_id === null) return value.attempt === null;
  return positiveNumber(value.run_id) && positiveNumber(value.attempt);
}

function isBuildPreparation(value: unknown): boolean {
  return isObject(value) && typeof value.reused === "boolean" && isObject(value.stages_seconds) &&
    Object.values(value.stages_seconds).every((seconds) => typeof seconds === "number" && Number.isFinite(seconds) && seconds >= 0) &&
    (value.web_build_cache === undefined || value.web_build_cache === null ||
      ["WARM", "COLD", "RESET", "REUSED"].includes(value.web_build_cache as string)) &&
    (value.stage_mode === undefined || value.stage_mode === "PARALLEL" || value.stage_mode === "SERIAL") &&
    (value.available_memory_mb === undefined || typeof value.available_memory_mb === "number" && Number.isFinite(value.available_memory_mb)) &&
    (value.reused_artifacts === undefined || isObject(value.reused_artifacts) &&
      Object.values(value.reused_artifacts).every((entry) => typeof entry === "string"));
}

function isOperationWorker(value: unknown): boolean {
  const nullableString = (item: unknown) => item === null || typeof item === "string";
  const nullableNumber = (item: unknown) => item === null || typeof item === "number" && Number.isInteger(item);
  return isObject(value) && typeof value.checked_at === "string" && typeof value.reason === "string" &&
    typeof value.stale === "boolean" &&
    ["NOT_STARTED", "RUNNING", "WAITING", "BACKING_OFF", "STOPPED"].includes(value.worker as string) &&
    nullableNumber(value.worker_pid) && nullableNumber(value.last_exit_status) &&
    typeof value.consecutive_failures === "number" && Number.isInteger(value.consecutive_failures) && value.consecutive_failures >= 0 &&
    [value.started_at, value.last_exit_at, value.next_start_at].every(nullableString);
}

function isBackupProgress(value: unknown): boolean {
  return isObject(value) && typeof value.started_at === "string" &&
    (value.phase === null || typeof value.phase === "string") &&
    (value.phase_started_at === null || typeof value.phase_started_at === "string") &&
    isOptionalString(value.finished_at) && Array.isArray(value.completed) &&
    value.completed.every((done) => isObject(done) && typeof done.phase === "string" &&
      typeof done.seconds === "number" && Number.isFinite(done.seconds) && done.seconds >= 0);
}

function isIncludedMerge(value: unknown): boolean {
  return isObject(value) && typeof value.sha === "string" && /^[a-f0-9]{40}$/.test(value.sha) &&
    isObject(value.pull_request) && positiveNumber(value.pull_request.number) &&
    typeof value.pull_request.url === "string" && /^https:\/\//.test(value.pull_request.url) &&
    isCIWorkflow(value.ci_workflow);
}

function isOptionalString(value: unknown): value is string | undefined {
  return value === undefined || typeof value === "string";
}

function hasValidQueueEvidence(record: Record<string, unknown>): boolean {
  const { included_merges: included, step_started_at: started, superseded_by: successor } = record;
  return isOptionalString(started) && isOptionalString(successor) &&
    (included === undefined || Array.isArray(included) && included.every(isIncludedMerge));
}

const OPERATION_DEF_FIELDS = ["id", "handler", "purpose", "environment", "database", "merge_sha"];
const OPERATION_PROGRESS_FIELDS = [
  "started_at", "completed_at", "executing_sha", "verified_sha", "cutoff", "checkpoint",
  "reason", "retry_token", "next_attempt_at", "approval_reference", "declaration_sha256", "verification",
  "verification_requirement", "recovery_instructions", "resume_review_id", "superseded_by", "updated_at", "paused_at", "paused_status", "resumed_at",
];
const OPERATION_COUNT_FIELDS = ["processed", "changed", "remaining", "retry_attempts", "max_attempts", "verified_decisions"];

function validOperationPause(value: Record<string, unknown>): boolean {
  const actionOk = value.pause_action === undefined || value.pause_action === "PAUSE" || value.pause_action === "RESUME";
  const requestOk = value.pause_request === undefined || value.pause_request === "PAUSE_REQUESTED" || value.pause_request === "RESUME_REQUESTED";
  return actionOk && requestOk;
}

function validOperationFailure(failure: unknown): boolean {
  return failure === undefined || (
    isObject(failure) && typeof failure.at === "string" &&
    typeof failure.summary === "string" && isOptionalString(failure.error) && isOptionalString(failure.stage)
  );
}

function isReleaseOperation(value: unknown): boolean {
  if (!isObject(value)) return false;
  const baseOk =
    OPERATION_DEF_FIELDS.every((field) => typeof value[field] === "string" && value[field] !== "") &&
    OPERATION_PROGRESS_FIELDS.every((field) => isOptionalString(value[field])) &&
    ["AUTOMATIC", "APPROVAL_REQUIRED", "MANUAL"].includes(String(value.classification)) &&
    typeof value.status === "string" && Object.hasOwn(OPERATION_LABELS, value.status) &&
    positiveNumber(value.source_pr) && Array.isArray(value.depends_on) &&
    value.depends_on.every((dependency) => typeof dependency === "string");
  if (!baseOk) return false;
  const flagsOk = ["job_stopping", "invalid_checkpoint"].every((field) => value[field] === undefined || typeof value[field] === "boolean");
  const countsOk = OPERATION_COUNT_FIELDS.every((field) => value[field] === undefined || nonNegative(value[field]));
  const nestedOk =
    (value.resume_review === undefined || validResumeReview(value.resume_review)) &&
    validOperationPause(value) &&
    validOperationFailure(value.failure) &&
    (value.backup_evidence === undefined || validOperationBackup(value.backup_evidence)) &&
    (value.duplicate_sweep === undefined || (isObject(value.duplicate_sweep) &&
      (value.duplicate_sweep.summary === undefined || validDuplicateSweep(value.duplicate_sweep.summary)))) &&
    validCommandEvidence(value);
  return flagsOk && countsOk && nestedOk;
}

const DUPLICATE_DAYS = ["discovered", "scheduled", "done", "left", "failed"];
const DUPLICATE_PAIRS = ["resolved", "dismissed", "awaiting_evidence", "owner_decision", "failed",
  "permission_refused", "unconfirmed", "recurring"];
const nonNegative = (value: unknown) => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
const counts = (value: unknown) => isObject(value) && Object.values(value).every(nonNegative);

function validDuplicateSweep(value: unknown): value is DuplicateSweepSummary {
  return isObject(value) && isObject(value.days) && isObject(value.pairs) &&
    ["started_at", "completed_at", "next_sweep_at"].every((field) => value[field] === null || typeof value[field] === "string") &&
    DUPLICATE_DAYS.every((field) => nonNegative((value.days as Record<string, unknown>)[field])) &&
    DUPLICATE_PAIRS.every((field) => nonNegative((value.pairs as Record<string, unknown>)[field])) &&
    (value.pairs.recreated === null || nonNegative(value.pairs.recreated)) &&
    counts(value.reasons) && counts(value.permission_refusals) && counts(value.failure_classes);
}

function validResumeReview(value: unknown): boolean {
  return isObject(value) && typeof value.serving_sha === "string" && isOptionalString(value.review_id) &&
    ["STALE_RESUME_RECORD", "REVIEW_REQUIRED", "READY_TO_RESUME"].some((state) => value.state === state) &&
    Array.isArray(value.changes) && value.changes.every((change) => isObject(change) &&
      typeof change.path === "string" && (change.before === null || typeof change.before === "string") &&
      (change.after === null || typeof change.after === "string")) &&
    [value.missing_migrations, value.unexpected_migrations].every((versions) =>
      Array.isArray(versions) && versions.every((version) => Number.isSafeInteger(version)));
}

const nullableCount = (value: unknown) => value === null || typeof value === "number" && Number.isSafeInteger(value);

function validJob(job: unknown): boolean {
  return job === undefined || isObject(job) && ["job_id", "started_at", "release_sha"].every((field) =>
    typeof job[field] === "string") && typeof job.pid === "number" && isOptionalString(job.log) &&
    isOptionalString(job.finished_at) && (job.exit_code === undefined || nullableCount(job.exit_code)) &&
    ["stopped_for_pause", "stopped_for_cutover"].every((field) => job[field] === undefined || typeof job[field] === "boolean");
}

function validRecord(value: unknown, entry: (item: Record<string, unknown>) => boolean): boolean {
  return value === undefined || isObject(value) && Object.values(value).every((item) => isObject(item) && entry(item));
}

// Command handlers' job, ledger stages, before/after measurements and issue evidence.
function validCommandEvidence(value: Record<string, unknown>): boolean {
  const { executor, issues } = value;
  return (issues === undefined || Array.isArray(issues) && issues.every(positiveNumber)) &&
    isOptionalString(value.ledger_kind) && isOptionalString(value.issue_report_error) &&
    isOptionalString(value.observation_error) &&
    (value.launches === undefined || nullableCount(value.launches)) &&
    validJob(value.job) && validJob(value.last_job) &&
    (executor === undefined || isObject(executor) && typeof executor.backend_pid === "number" &&
      typeof executor.application === "string" && typeof executor.since === "string") &&
    validRecord(value.stages, (stage) => typeof stage.status === "string" &&
      ["started_at", "finished_at", "error"].every((field) => isOptionalString(stage[field]))) &&
    validRecord(value.measurements, (item) => nullableCount(item.before) && nullableCount(item.after)) &&
    validRecord(value.issue_reports, (item) => typeof item.report === "string" && isOptionalString(item.url));
}

function validOperationBackup(backup: unknown): boolean {
  return isObject(backup) && ["snapshot_id", "sha256", "verified_at", "restore"].every((field) => typeof backup[field] === "string");
}

function validOperations(value: unknown): boolean {
  return value === undefined || Array.isArray(value) && value.every(isReleaseOperation);
}

function isNonNegativeInt(value: unknown): boolean {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isStringRecord(value: unknown, keys: string[]): boolean {
  return isObject(value) && keys.every((key) => typeof value[key] === "string");
}

function isMotherPRExemption(value: unknown): boolean {
  if (!isObject(value) || typeof value.applied !== "boolean" ||
      !isNonNegativeInt(value.manifests_inspected) || !isNonNegativeInt(value.ignored_none_manifests)) {
    return false;
  }
  const optionalInts = [value.pr_number, value.task_issue].every((item) => item === undefined || positiveNumber(item));
  const optionalStrings = [value.head_ref, value.reason, value.evaluated_at].every(isOptionalString);
  const signals = value.detection_signals === undefined ||
    Array.isArray(value.detection_signals) && value.detection_signals.every((item) => typeof item === "string");
  const skipped = value.skipped_operations === undefined ||
    Array.isArray(value.skipped_operations) && value.skipped_operations.every((item) => isStringRecord(item, ["id", "handler", "reason", "detail", "manifest"]));
  const deferred = value.deferred_operations === undefined ||
    Array.isArray(value.deferred_operations) && value.deferred_operations.every((item) => isStringRecord(item, ["id", "handler", "classification", "purpose", "manifest"]));
  const blockers = value.blockers === undefined ||
    Array.isArray(value.blockers) && value.blockers.every((item) => isStringRecord(item, ["code", "detail", "manifest"]));
  return optionalInts && optionalStrings && signals && skipped && deferred && blockers;
}

function validateReleaseMilestones(value: Record<string, unknown>) {
  if (!validOperations(value.operations) ||
      !isOptionalString(value.service_deployed_at) || !isOptionalString(value.operations_completed_at) ||
      (value.rollout_state !== undefined &&
      value.rollout_state !== "SERVICE_DEPLOYED" && value.rollout_state !== "ROLLOUT_COMPLETE")) {
    throw new ContractError("Invalid release operation milestones");
  }
}

function validateReleaseExemptions(value: Record<string, unknown>) {
  if (value.mother_pr_exemption !== undefined && !isMotherPRExemption(value.mother_pr_exemption)) {
    throw new ContractError("Invalid mother PR exemption");
  }
  if (value.exemption_action !== undefined && !isExemptionAction(value.exemption_action)) {
    throw new ContractError("Invalid release exemption action");
  }
  if (value.undeclared_exemptions !== undefined &&
      (!Array.isArray(value.undeclared_exemptions) || !value.undeclared_exemptions.every(isManualExemption))) {
    throw new ContractError("Invalid release undeclared exemptions");
  }
}

function record(value: unknown): ReleaseRecord {
  if (!isObject(value) || typeof value.release_id !== "string" || typeof value.sha !== "string" || typeof value.state !== "string" || !isObject(value.gates)) {
    throw new ContractError("Invalid release record");
  }
  if (value.restore_comparison !== undefined && !isRestoreComparison(value.restore_comparison)) {
    throw new ContractError("Invalid restore comparison");
  }
  if ((value.retry_action !== undefined && !isRetryAction(value.retry_action)) ||
      (value.retry !== undefined && !isRetry(value.retry)) ||
      (value.ci_workflow !== undefined && !isCIWorkflow(value.ci_workflow))) {
    throw new ContractError("Invalid release retry or CI evidence");
  }
  if (value.build_preparation !== undefined && !isBuildPreparation(value.build_preparation)) {
    throw new ContractError("Invalid build preparation");
  }
  if ((value.backup_progress !== undefined && !isBackupProgress(value.backup_progress)) ||
      (value.backup_progress_interrupted !== undefined && !isBackupProgress(value.backup_progress_interrupted))) {
    throw new ContractError("Invalid backup progress");
  }
  if (!hasValidQueueEvidence(value)) {
    throw new ContractError("Invalid release queue evidence");
  }
  validateReleaseMilestones(value);
  validateReleaseExemptions(value);
  if (value.deployment_duration_seconds !== undefined &&
      (typeof value.deployment_duration_seconds !== "number" ||
        !Number.isFinite(value.deployment_duration_seconds) || value.deployment_duration_seconds < 0)) {
    throw new ContractError("Invalid deployment duration");
  }
  return value as unknown as ReleaseRecord;
}

function isExemptionAction(value: unknown): value is ReleaseExemptionAction {
  return isObject(value) &&
    typeof value.token === "string" && /^[0-9a-f]{32}$/.test(value.token) &&
    (value.code === "MISSING_OPERATION_DECLARATION" || value.code === "INVALID_OPERATION_DECLARATION") &&
    typeof value.merge_sha === "string" && /^[a-f0-9]{40}$/.test(value.merge_sha) &&
    positiveNumber(value.pull_request) &&
    typeof value.detail === "string";
}

function isManualExemption(value: unknown): value is ReleaseManualExemption {
  return isObject(value) &&
    typeof value.sha === "string" && /^[a-f0-9]{40}$/.test(value.sha) &&
    positiveNumber(value.pull_request) &&
    typeof value.code === "string" &&
    typeof value.reason === "string" &&
    typeof value.exempted_by === "string" &&
    typeof value.exempted_at === "string";
}

function nullableRecord(value: unknown): ReleaseRecord | null {
  return value == null ? null : record(value);
}

function releaseQueue(value: unknown): ReleaseView["queue"] {
  if (value === undefined) return undefined;
  if (!isObject(value) || typeof value.pending !== "number" || !Number.isSafeInteger(value.pending) || value.pending < 0 ||
      !isOptionalString(value.oldest_detected_at)) {
    throw new ContractError("Invalid release queue");
  }
  return {
    pending: value.pending,
    oldest_detected_at: value.oldest_detected_at,
    target: nullableRecord(value.target),
    blocked_on: nullableRecord(value.blocked_on),
    last_failure: nullableRecord(value.last_failure),
  };
}

function isDeploymentPause(value: unknown): value is DeploymentPause {
  if (!isObject(value)) return false;
  if (value.paused === false) return value.paused_at === undefined;
  return value.paused === true && typeof value.paused_at === "string" && Number.isFinite(Date.parse(value.paused_at));
}

/** Validates the API projection; an unexpected shape is reported, not rendered. */
function isPhysical(value: unknown): value is ReleaseBackupPhysical {
  const point = (p: unknown) => p === null || (isObject(p) && typeof p.point_id === "string" && typeof p.state === "string");
  return isObject(value) && ["OFF", "STANDBY", "GATE"].includes(value.mode as string) &&
    isObject(value.standby) && typeof value.standby.state === "string" &&
    isObject(value.gate) && typeof value.gate.open === "boolean" && typeof value.gate.reason === "string" &&
    point(value.newest_verified) && point(value.last_attempt) && point(value.real_data_evidence);
}
export function parseReleaseView(value: unknown): ReleaseView {
  if (!isObject(value) || typeof value.installed !== "boolean" || !Array.isArray(value.releases) || !isObject(value.agent) || !isObject(value.recovery)) {
    throw new ContractError("Invalid release view");
  }
  if (isObject(value.backups) && value.backups.copies !== undefined &&
      (!isObject(value.backups.copies) || Object.values(value.backups.copies).some((copy) => typeof copy !== "string"))) {
    throw new ContractError("Invalid backup copy status");
  }
  if (isObject(value.backups) && value.backups.copy_status !== undefined &&
      (!isObject(value.backups.copy_status) || Object.values(value.backups.copy_status).some((status) =>
        !isObject(status) || typeof status.state !== "string" || typeof status.detail !== "string" ||
        typeof status.pending_points !== "number" || typeof status.newest_point_copied !== "boolean"))) {
    throw new ContractError("Invalid backup copy status");
  }
  if (isObject(value.backups) && value.backups.physical !== undefined && !isPhysical(value.backups.physical)) {
    throw new ContractError("Invalid physical backup status");
  }
  if (value.deployment_pause !== undefined && !isDeploymentPause(value.deployment_pause)) {
    throw new ContractError("Invalid deployment pause status");
  }
  if (!validOperations(value.active_operations)) throw new ContractError("Invalid release operations");
  if (value.operation_worker !== undefined && !isOperationWorker(value.operation_worker)) {
    throw new ContractError("Invalid operation worker status");
  }
  const releases = value.releases.map(record);
  const pagination = parsePagination(value.pagination);
  const first = (pagination.page - 1) * pagination.page_size;
  if (pagination.page_size !== 20 || releases.length !== Math.min(20, pagination.total_items - first)) {
    throw new ContractError("Invalid release history page");
  }
  return {
    ...(value as unknown as ReleaseView), releases, pagination, queue: releaseQueue(value.queue),
    latest_merged: nullableRecord(value.latest_merged),
  };
}

const STATE_LABELS: Record<string, string> = {
  PENDING: "Pending", WAITING_CI: "Waiting for CI", CI_PENDING: "Waiting for CI", CI_FAILED: "CI failed", RETRYING: "Retrying", PREPARING: "Building", ASSESSING: "Assessing",
  BACKING_UP: "Backing up", MIGRATING: "Migrating", DEPLOYING: "Deploying", VERIFYING: "Verifying health",
  BLOCKED: "Blocked", BLOCKED_ENVIRONMENT: "Waiting for configuration", SUCCEEDED: "Deployed", FAILED: "Failed", ROLLED_BACK: "Rolled back", SUPERSEDED: "Superseded",
};
export const releaseStateLabel = (state: string) => STATE_LABELS[state] ?? state;
export const RELEASE_GATES: [keyof ReleaseGates, string][] = [
  ["ci", "CI"], ["backup", "Backup"], ["migration", "Migration"], ["service", "Service"], ["recovery", "Recovery"],
];
const GATE_LABELS: Record<string, string> = {
  PENDING: "Pending", PASS: "Passed", FAIL: "Failed", BLOCKED: "Blocked", NOT_REQUIRED: "Not required",
  ROLLED_BACK: "Rolled back", ROLLBACK_FAILED: "Rollback failed", FORWARD_RECOVERY_REQUIRED: "Forward fix required",
  PREVIOUS_RELEASE_SERVING: "Previous release serving",
};
export const gateLabel = (value: string | undefined) => (value && GATE_LABELS[value]) ?? "Not recorded";
export const backupRequirementLabel = (requirement: string | undefined) => {
  if (requirement === "VERIFIED_RESTORE") return "verified checksum and isolated restore rehearsal";
  if (requirement === "VERIFIED_CHECKSUM") return "verified checksum";
  return gateLabel(requirement);
};
export const RELEASE_STEPS = ["PREPARE", "ASSESS", "BACKUP", "MIGRATE", "DEPLOY", "VERIFY"] as const;
const STEP_LABELS: Record<string, string> = { CI: "CI", PREPARE: "Build", ASSESS: "Assess", BACKUP: "Backup", MIGRATE: "Migrate", DEPLOY: "Deploy and restart", VERIFY: "Verify health" };
export const stepLabel = (step: string) => STEP_LABELS[step] ?? step;
const EFFECT_LABELS: Record<string, string> = {
  ADDITIVE_MIGRATION: "Additive schema", BEHAVIOR_CHANGE: "Changes future writes", DATA_MUTATION: "Changes data", DESTRUCTIVE: "Removes data",
};
export const effectLabel = (effect: string | undefined) => (effect && EFFECT_LABELS[effect]) ?? effect ?? "Not recorded";
const RESTORE_MODES: Record<string, string> = {
  STAGED_PARALLEL: "Staged archive, parallel restore", STAGED_SERIAL: "Staged archive, serial restore", SERIAL_STREAM: "Serial streamed restore",
  TARGETED_DATA_INTO_SCHEMA: "Targeted rows restored into the operating schema",
};
/** Whether a point can bring back the whole database or only some of its tables. */
export const backupScopeLabel = (point: Pick<ReleaseBackupPoint, "scope" | "target_tables">) => {
  if (point.scope === "TARGETED_TABLES") {
    const count = point.target_tables?.length ?? 0;
    return `Targeted · ${count} table${count === 1 ? "" : "s"}`;
  }
  return point.scope === "CLUSTER" ? "Complete · whole cluster" : "Complete · whole database";
};
/** A point is restore-verified only when its rehearsal passed; older targeted points never had one. */
export const rehearsalStatusLabel = (point: Pick<ReleaseBackupPoint, "restore_rehearsal">) => {
  const status = point.restore_rehearsal?.status;
  if (!status) return "Restore not rehearsed";
  return status === "PASS" ? "Restore rehearsal passed" : `Restore rehearsal ${status.toLowerCase()}`;
};
export const restoreModeLabel = (mode: string | undefined) => mode ? RESTORE_MODES[mode] ?? mode : "Serial streamed restore";
const BACKUP_METHODS: Record<string, string> = {
  NONE: "No backup required",
  ROUTINE_PROTECTION_VERIFIED: "Reused verified routine 24h recovery point",
  REUSED_RECENT_POINT: "Reused recent verified recovery point",
  TARGETED_TABLE_BACKUP: "Targeted table backup",
  FULL_VERIFIED_CHECKSUM: "Full logical backup (checksum verified)",
  FULL_VERIFIED_RESTORE: "Full logical backup + isolated restore rehearsal",
};
export const backupMethodLabel = (method: string | undefined) => (method && BACKUP_METHODS[method]) ?? method ?? "Not recorded";
export const seconds = (value: number | undefined) => value === undefined ? "Not recorded" : value >= 120 ? `${Math.floor(value / 60)} min ${Math.round(value % 60)} s` : `${value.toLocaleString("en-GB", { maximumFractionDigits: 1 })} s`;

export const shortSha = (sha: string | undefined | null) => (sha ? sha.slice(0, 12) : "Unknown");

type ReleaseSource = Pick<EventSource, "addEventListener" | "close">;

/** Follows release state over Server-Sent Events instead of polling. Returns a closer. */
export function watchReleases(page: number, onView: (view: ReleaseView) => void, onError: () => void, createSource?: (url: string) => ReleaseSource): () => void {
  const url = `${base}/v1/admin/releases/events?page=${page}`;
  if (!createSource && typeof EventSource === "undefined") return () => undefined;
  const source = createSource ? createSource(url) : new EventSource(url);
  source.addEventListener("release", (event) => {
    try { onView(parseReleaseView(JSON.parse((event as MessageEvent<string>).data))); } catch { onError(); }
  });
  return () => source.close();
}

/** Asks the release agent to clear shared build caches between releases. */
export async function requestBuildCachePrune(caches: BuildCacheName[]): Promise<{ ok: true; request: BuildCacheRequest } | { ok: false; error: string }> {
  try {
    const response = await fetch(`${base}/v1/admin/releases/build-cache/prune`, {
      method: "POST", cache: "no-store", signal: AbortSignal.timeout(10_000),
      headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ caches }),
    });
    const body: unknown = await response.json().catch(() => null);
    if (response.status === 202 && isObject(body) && typeof body.request_id === "string") return { ok: true, request: body as unknown as BuildCacheRequest };
    return { ok: false, error: isObject(body) && typeof body.error === "string" ? body.error : `The request was refused (HTTP ${response.status}).` };
  } catch {
    return { ok: false, error: "The request could not be sent. Check the local API and retry." };
  }
}

export async function setDeploymentPause(paused: boolean): Promise<{ pause: DeploymentPause } | { error: string }> {
  try {
    const response = await fetch("/admin/api/releases/deployment-pause", {
      method: "POST", cache: "no-store", signal: AbortSignal.timeout(10_000),
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ paused }),
    });
    const body: unknown = await response.json().catch(() => null);
    if (response.ok && isDeploymentPause(body)) return { pause: body };
    if (!response.ok && isObject(body) && typeof body.error === "string") return { error: body.error };
  } catch {
    // The update can have reached the API even when the response was lost.
  }
  return { error: "The change could not be confirmed. Refresh Releases to check the current state." };
}

/** Queues the agent-issued retry token, then the release stream reports progress. */
export async function requestReleaseRetry(record: Pick<ReleaseRecord, "release_id" | "sha">, token: string, signal?: AbortSignal): Promise<string | null> {
  return sendRetry("retry", { release_id: record.release_id, sha: record.sha, request_id: token }, signal);
}

export async function requestOperationRetry(operation: string, token: string, signal: AbortSignal): Promise<string | null> {
  return sendRetry("operations/retry", { operation_id: operation, request_id: token }, signal);
}

type OperationPauseResult = { operation_id: string; paused: boolean; status: string; pause_request?: "PAUSE_REQUESTED" | "RESUME_REQUESTED" };

/** Records the owner's pause or resume choice; the operation worker applies it on its next cycle. */
export async function setOperationPause(operation: string, paused: boolean, signal?: AbortSignal): Promise<{ result: OperationPauseResult } | { error: string }> {
  try {
    const deadline = AbortSignal.timeout(10_000);
    const response = await fetch("/admin/api/releases/operations/pause", {
      method: "POST", cache: "no-store", signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ operation_id: operation, paused }),
    });
    const body: unknown = await response.json().catch(() => null);
    if (response.ok && isObject(body) && body.operation_id === operation && typeof body.paused === "boolean" && typeof body.status === "string") {
      return { result: body as OperationPauseResult };
    }
    if (isObject(body) && typeof body.error === "string") return { error: body.error };
    return { error: `The request was refused (HTTP ${response.status}).` };
  } catch {
    // The choice can have reached the API even when the response was lost; it is idempotent.
    return { error: "The change could not be confirmed. You can submit the same choice again." };
  }
}

export async function requestReleaseExemption(payload: {
  release_id: string; sha: string; merge_sha: string; pull_request: number;
  code: ReleaseExemptionAction["code"]; token: string; reason: string;
}, signal?: AbortSignal): Promise<{ ok: true } | { ok: false; error: string; code?: string }> {
  try {
    const deadline = AbortSignal.timeout(10_000);
    const response = await fetch("/admin/api/releases/exemptions", {
      method: "POST", cache: "no-store", signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload),
    });
    if (response.status === 202) return { ok: true };
    const body: unknown = await response.json().catch(() => null);
    return {
      ok: false,
      error: isObject(body) && typeof body.error === "string" ? body.error : `Exemption was refused (HTTP ${response.status}).`,
      code: response.status === 403 ? "owner_locked" : isObject(body) && typeof body.code === "string" ? body.code : undefined,
    };
  } catch {
    return { ok: false, error: "Exemption could not be confirmed. Refresh Releases and try again." };
  }
}

async function sendRetry(path: string, payload: Record<string, string>, signal?: AbortSignal): Promise<string | null> {
  if (path.startsWith("/") || path.includes("://") || /(^|\/)\.\.(\/|$)/.test(path)) {
    return "Invalid retry path.";
  }
  try {
    const deadline = AbortSignal.timeout(10_000);
    const response = await fetch(`/admin/api/releases/${path}`, {
      method: "POST", cache: "no-store", signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload),
    });
    if (response.status === 202) return null;
    const body: unknown = await response.json().catch(() => null);
    return isObject(body) && typeof body.error === "string" ? body.error : `Retry was refused (HTTP ${response.status}).`;
  } catch {
    return "Retry could not be confirmed. You can submit the same request again.";
  }
}
