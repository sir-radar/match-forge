"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ActionButton, SourceActionError } from "@/components/external-sources/owner-actions";
import { Icon } from "@/components/icon";
import { TableScroll } from "@/components/table-scroll";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { safeHttpUrl } from "@/lib/url";
import { BUILD_CACHE_LABELS, RELEASE_GATES, RELEASE_STEPS, backupMethodLabel, backupRequirementLabel, backupScopeLabel, effectLabel, gateLabel, operationNextStep, operationProgress, operationStateLabel, operationWorkerLabel, rehearsalStatusLabel, releaseStateLabel, requestBuildCachePrune, requestOperationRetry, requestReleaseExemption, requestReleaseRetry, restoreModeLabel, seconds, setDeploymentPause, setOperationPause, shortSha, stepLabel, watchReleases, type BuildCacheName, type BuildCacheRequest, type DuplicateSweepSummary, type OperationLifecycle, type ReleaseBackupCopyStatus, type ReleaseBackupDestination, type ReleaseBackupLocation, type ReleaseBackupPhysical, type ReleaseBackupPoint, type ReleaseBackups, type ReleaseManualExemption, type ReleaseMotherPRExemption, type ReleaseOperation, type ReleaseRecord, type ReleaseView } from "@/lib/releases";

const panel = "rounded-sm border border-mf-highest bg-mf-lowest p-5";
const count = (value: number) => value.toLocaleString("en-GB");
const date = (value: unknown) => typeof value === "string" && Number.isFinite(Date.parse(value)) ? new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: DISPLAY_TIME_ZONE }).format(new Date(value)) : "Not recorded";
const gb = (value: number) => `${(value / 1_000_000_000).toLocaleString("en-GB", { maximumFractionDigits: 2 })} GB`;
const BUILD_STAGES = [
  ["checkout", "Source checkout"],
  ["python_environment", "Python environment"],
  ["go_build", "Go build"],
  ["web_dependencies", "Web dependencies"],
  ["web_runtime_dependencies", "Web runtime dependencies"],
  ["next_build", "Next.js build"],
  ["background_wait", "Waiting for parallel stages"],
  ["artifact_checks", "Artifact checks"],
] as const;
const BACKUP_PHASES: Record<string, string> = {
  CLEANUP: "Stale resource cleanup", DUMP_AND_UPLOAD: "Dump and encrypted upload", CHECKSUM_READ: "Checksum read-back",
  STAGE_AND_CHECKSUM: "Checksum read-back and staging", ARCHIVE_LIST: "Archive listing", RESTORE_REHEARSAL: "Restore rehearsal",
  RETENTION: "Retention",
};
const backupPhaseLabel = (phase: string) => BACKUP_PHASES[phase] ?? phase;
const ACTIVE = new Set(["PENDING", "WAITING_CI", "CI_PENDING", "RETRYING", "PREPARING", "ASSESSING", "BACKING_UP", "MIGRATING", "DEPLOYING", "VERIFYING", "BLOCKED", "BLOCKED_ENVIRONMENT"]);

export function ReleaseAdmin({ page = 1, initial, initialError = null, createSource, requestPrune = requestBuildCachePrune }: { page?: number; initial: ReleaseView | null; initialError?: string | null; createSource?: Parameters<typeof watchReleases>[3]; requestPrune?: typeof requestBuildCachePrune }) {
  const [view, setView] = useState(initial), [error, setError] = useState(initialError);
  const streamRevision = useRef(0);
  useEffect(() => watchReleases(page, (next) => {
    streamRevision.current++;
    setView(next);
    setError(null);
  }, () => setError("Live release updates returned an incompatible record."), createSource), [page, createSource]);

  async function updateDeploymentPause(paused: boolean) {
    const revision = streamRevision.current;
    const result = await setDeploymentPause(paused);
    if ("error" in result) return result.error;
    if (streamRevision.current === revision) {
      setView((current) => current && { ...current, deployment_pause: result.pause });
    }
    return null;
  }

  const candidate = view?.queue ? view.queue.target : view?.latest_merged;
  return <div className="page sync-admin space-y-6">
    <header className="page-heading"><div><small>Local operations</small><h1>Releases</h1><p>Merged changes deploy automatically when deployments are enabled and release checks pass.</p></div></header>
    {error && <p role="alert">{error}</p>}
    {view && !view.installed && <section className={panel}><h2>Automated releases not installed</h2><p>{view.message ?? "Complete the one-time release agent setup."}</p></section>}
    {view?.installed && <>
      <RunningVersion view={view} updateDeploymentPause={updateDeploymentPause} />
      {view.queue && <DeploymentQueue view={view} updateDeploymentPause={updateDeploymentPause} />}
      <ActiveOperations operations={view.active_operations} worker={view.operation_worker} />
      {candidate && ACTIVE.has(candidate.state) && (!view.deployment_pause?.paused || view.agent.activity === "WORKING") && <ActiveRelease record={candidate} />}
      {view.latest_merged && <ReleaseDetail record={view.latest_merged} />}
      {view.performance_comparison && <DeploymentPerformanceSummary comparison={view.performance_comparison} />}
      <RecoveryReadiness view={view} />
      <BackupStorage view={view} />
      {view.build_cache && <BuildCaches view={view} requestPrune={requestPrune} />}
      <ReleaseHistory releases={view.releases} pagination={view.pagination} latestId={view.latest_merged?.release_id} />
    </>}
  </div>;
}

const LIFECYCLE_FILTERS = ["ALL", "PERMANENT", "TEMPORARY"] as const;

function ActiveOperations({ operations, worker }: { operations?: ReleaseOperation[]; worker?: ReleaseView["operation_worker"] }) {
  const [filter, setFilter] = useState<(typeof LIFECYCLE_FILTERS)[number]>("ALL");
  if (!operations?.length) return null;
  const listed = (name: typeof filter) => name === "ALL" ? operations : operations.filter(({ lifecycle }) => lifecycle === name);
  return <section className={panel} aria-labelledby="active-release-operations">
    <h2 id="active-release-operations">Post-deployment operations</h2>
    <p className="text-sm text-mf-muted">Permanent operations stay listed between cycles. Temporary operations leave this list once their work is verified, and stay in release history.</p>
    <div role="group" aria-label="Filter operations by lifecycle" className="my-2 flex flex-wrap gap-2">
      {LIFECYCLE_FILTERS.map((name) => <button key={name} type="button" className="mf-button" aria-pressed={filter === name} onClick={() => setFilter(name)}>
        {name === "ALL" ? "All" : name === "PERMANENT" ? "Permanent" : "Temporary"} ({listed(name).length})
      </button>)}
    </div>
    <p role="status">{worker
      ? `Operation worker: ${worker.stale ? "no report since" : operationWorkerLabel(worker.worker) + ", checked"} ${date(worker.checked_at)}. ${worker.reason}` +
        (worker.last_exit_at ? ` Last run ended ${date(worker.last_exit_at)} with status ${worker.last_exit_status}.` : "") +
        (worker.next_start_at && worker.worker !== "RUNNING" ? ` Next run ${date(worker.next_start_at)}.` : "")
      : "Operation worker: no report yet."}</p>
    <ul className="space-y-3">{listed(filter).map((operation) =>
      <li key={operation.id}><OperationDetails operation={operation} controls /></li>)}</ul>
  </section>;
}

// A command handler's detached job, run-ledger stages, measurements and issue evidence.
function CommandEvidence({ operation }: { operation: ReleaseOperation }) {
  const { job, last_job: last, executor, stages, measurements, issue_reports: posted } = operation;
  return <>
    {operation.ledger_kind && <><dt>Run ledger</dt><dd><code>{operation.ledger_kind}</code>{operation.launches !== undefined && ` · ${operation.launches} launch(es)`}</dd></>}
    {job && <><dt>Job</dt><dd>PID {job.pid} since {date(job.started_at)} on <code>{shortSha(job.release_sha)}</code></dd></>}
    {job && operation.observation_error && <><dt>Last progress read</dt><dd>Failed ({operation.observation_error}); the job keeps running</dd></>}
    {!job && last && <><dt>Last job</dt><dd>Ended {date(last.finished_at)} {last.stopped_for_pause ? "after it was stopped for a pause"
      : `with ${last.exit_code === null || last.exit_code === undefined ? "no exit record" : `exit ${last.exit_code}`}`}</dd></>}
    {executor && <><dt>Other executor</dt><dd>Database backend {executor.backend_pid} since {date(executor.since)}</dd></>}
    {stages && Object.keys(stages).length > 0 && <><dt>Stages</dt><dd><ol>{Object.entries(stages).map(([name, stage]) =>
      <li key={name}><code>{name}</code> · {STAGE_LABELS[stage.status] ?? stage.status}
        {stage.finished_at ? ` ${date(stage.finished_at)}` : stage.started_at ? ` since ${date(stage.started_at)}` : ""}
        {stage.error && <> · <span className="text-mf-error">{stage.error}</span></>}</li>)}</ol></dd></>}
    {measurements && <><dt>Before → after</dt><dd><ul>{Object.entries(measurements).map(([name, value]) =>
      <li key={name}><code>{name}</code>: {value.before ?? "–"} → {value.after ?? "–"}</li>)}</ul></dd></>}
    {operation.issues && <><dt>Evidence</dt><dd>{operation.issues.map((issue) => {
      const rawUrl = posted?.[String(issue)]?.url;
      const url = safeHttpUrl(rawUrl);
      return <span key={issue}>{url ? <a href={url}>#{issue}</a> : rawUrl ? `#${issue}` : `#${issue} (not posted yet)`} </span>;
    })}{operation.issue_report_error && ` · last post failed: ${operation.issue_report_error}`}</dd></>}
  </>;
}

// The duplicate history sweep's own numbers (#1197): this sweep, never a running total.
function DuplicateSweep({ summary }: { summary: DuplicateSweepSummary }) {
  const { days, pairs } = summary;
  const listed = (record: Record<string, number>) => Object.entries(record).map(([name, value]) =>
    <li key={name}><code>{name}</code>: {count(value)}</li>);
  return <>
    <dt>Duplicate sweep</dt>
    <dd>{summary.completed_at ? `Completed ${date(summary.completed_at)}` : summary.started_at ? `Running since ${date(summary.started_at)}` : "Not started"}
      {summary.next_sweep_at && ` · next ${date(summary.next_sweep_at)}`}</dd>
    <dt>Days this sweep</dt>
    <dd>{count(days.done)} of {count(days.scheduled)} swept ({count(days.discovered)} discovered, {count(days.left)} left) · {count(days.failed)} failed</dd>
    <dt>Pairs this sweep</dt><dd>{count(pairs.resolved)} resolved · {count(pairs.dismissed)} dismissed as two matches</dd>
    <dt>Pairs held now</dt>
    <dd>{count(pairs.awaiting_evidence)} awaiting evidence · {count(pairs.owner_decision)} need your decision · {count(pairs.failed)} failed
      ({count(pairs.permission_refused)} refused by provider permission{pairs.unconfirmed ? `, ${count(pairs.unconfirmed)} unconfirmed` : ""})</dd>
    <dt>Recurring</dt>
    <dd>{count(pairs.recurring)} held since an earlier sweep · {pairs.recreated === null ? "recreated not measured" : `${count(pairs.recreated)} recreated after a reversed decision`}</dd>
    {Object.keys(summary.reasons).length > 0 && <><dt>Held reasons</dt><dd><ul>{listed(summary.reasons)}</ul></dd></>}
    {Object.keys(summary.permission_refusals).length > 0 && <><dt>Permission refusals</dt><dd><ul>{listed(summary.permission_refusals)}</ul></dd></>}
    {Object.keys(summary.failure_classes).length > 0 && <><dt>Failures by class</dt><dd><ul>{listed(summary.failure_classes)}</ul></dd></>}
  </>;
}

const STAGE_LABELS: Record<string, string> = { COMPLETED: "done", RUNNING: "running", FAILED: "failed", PENDING: "not started" };
const SETTLED_OPERATIONS = new Set(["CANCELLED", "SUPERSEDED"]);
const ATTENTION_OPERATIONS = new Set(["BLOCKED", "FAILED", "WAITING_FOR_APPROVAL", "RETRY_SCHEDULED"]);
const REQUEST_LABELS = { PAUSE_REQUESTED: "pausing", RESUME_REQUESTED: "resuming" } as const;

// The site is always dark, so a dark: variant would follow the system setting instead.
const LIFECYCLE_COLOURS: Record<OperationLifecycle, string> = {
  PERMANENT: "border-red-600/50 bg-red-600/15 text-red-300",
  TEMPORARY: "border-emerald-600/50 bg-emerald-600/15 text-emerald-300",
  UNCLASSIFIED: "border-amber-600/50 bg-amber-600/15 text-amber-300",
};

export function LifecycleBadge({ lifecycle = "UNCLASSIFIED" }: { lifecycle?: OperationLifecycle }) {
  return <span
    data-lifecycle={lifecycle}
    className={`inline-block rounded border px-1.5 py-0.5 text-xs font-semibold ${LIFECYCLE_COLOURS[lifecycle]}`}
  >
    {lifecycle}
  </span>;
}

function OperationProgressBar({ operation }: { operation: ReleaseOperation }) {
  const prog = operation.progress;
  if (!prog) return null;
  const pct = prog.progress_percent;
  if (typeof pct === "number") {
    return <div className="my-1 flex items-center gap-2">
      <div className="h-2 flex-1 overflow-hidden rounded bg-mf-high" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={`${operation.id} progress`}>
        <div className="h-full bg-mf-accent" style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} />
      </div>
      <span className="text-xs font-medium tabular-nums">{pct}%</span>
    </div>;
  }
  return prog.indeterminate_reason ? <p className="text-xs text-mf-muted">Progress: indeterminate — {prog.indeterminate_reason}</p> : null;
}

// What an owner reads first, without opening the details: progress, the last problem and what happens next.
function OperationOverview({ operation }: { operation: ReleaseOperation }) {
  const progress = operationProgress(operation, date);
  const next = operationNextStep(operation, date);
  const failure = operation.failure;
  const univ = operation.progress;
  const stall = operation.stall_assessment;
  return <div className="mt-1 space-y-1 text-sm">
    {univ?.current_activity && <p>{univ.current_activity}</p>}
    <OperationProgressBar operation={operation} />
    {progress && <p>{progress}</p>}
    {univ?.next_stage && <p className="text-xs text-mf-muted">Next stage: <code>{univ.next_stage}</code></p>}
    {stall && stall.state !== "HEALTHY" && stall.reason && <p className="text-xs font-medium text-mf-error">
      Attention ({stall.state}): {stall.reason}
    </p>}
    {failure && <div className="border-l-2 border-mf-error pl-2">
      <p><strong>{ATTENTION_OPERATIONS.has(operation.status) ? "Problem" : "Last problem"}</strong> · {date(failure.at)}{failure.stage && ` · stage ${failure.stage}`}</p>
      <p>{failure.summary}</p>
      {failure.error && failure.error !== failure.summary && <p className="break-words"><code>{failure.error}</code></p>}
    </div>}
    {next && <p><strong>Next</strong> · {next}</p>}
    {operation.updated_at && <p className="text-mf-muted">Last worker update {date(operation.updated_at)}</p>}
  </div>;
}

function OperationDetails({ operation, controls = false }: { operation: ReleaseOperation; controls?: boolean }) {
  const { backup_evidence: backup, retry_token: token } = operation;
  const reasonLabel = SETTLED_OPERATIONS.has(operation.status) ? "Decision"
    : ATTENTION_OPERATIONS.has(operation.status) || operation.status.startsWith("WAITING") ? "Blocker" : "Detail";
  const stageDetails = operation.progress?.stage_details;
  const recentEvents = operation.progress?.recent_events;
  const resources = operation.resources;
  const sched = operation.scheduling;
  return <div>
    <details>
    <summary className="cursor-pointer font-semibold">
      <span className="inline-flex flex-wrap items-center gap-2">
        <LifecycleBadge lifecycle={operation.lifecycle} />
        <span>{operation.purpose} · {operationStateLabel(operation)}{operation.pause_request && ` (${REQUEST_LABELS[operation.pause_request]})`}</span>
      </span>
    </summary>
    <dl className="mt-2 break-words">
      <dt>Operation</dt><dd><code>{operation.id}</code> ({operation.handler})</dd>
      <dt>Lifecycle</dt><dd><LifecycleBadge lifecycle={operation.lifecycle} /></dd>
      <dt>Execution state</dt><dd>{operationStateLabel(operation)}</dd>
      {operation.completion_condition && <><dt>Completion condition</dt><dd>{operation.completion_condition}</dd></>}
      {resources && <><dt>Resource claims</dt><dd>
        read: {resources.read.length ? resources.read.join(", ") : "none"} · write: {resources.write.length ? resources.write.join(", ") : "none"}
      </dd></>}
      {sched?.blocking_operations && sched.blocking_operations.length > 0 && <>
        <dt>Blocked by</dt><dd>{sched.blocking_operations.join(", ")} ({(sched.conflicting_resources ?? []).join(", ")})</dd>
      </>}
      {sched?.waiting_since && <><dt>Waiting since</dt><dd>{date(sched.waiting_since)}</dd></>}
      <dt>Origin</dt><dd>PR #{operation.source_pr} · <code>{shortSha(operation.merge_sha)}</code></dd>
      <dt>Target</dt><dd>{operation.environment} · {operation.database}</dd>
      <dt>Started</dt><dd>{date(operation.started_at)}</dd>
      {operation.completed_at && <><dt>Completed</dt><dd>{date(operation.completed_at)}</dd></>}
      {operation.reason && <><dt>{reasonLabel}</dt><dd>{operation.reason}</dd></>}
      {operation.superseded_by && <><dt>Successor</dt><dd>{operation.superseded_by}</dd></>}
      {operation.recovery_instructions && operation.reason && <><dt>Recovery</dt><dd>{operation.recovery_instructions}</dd></>}
      {operation.depends_on.length > 0 && <><dt>Dependencies</dt><dd>{operation.depends_on.join(", ")}</dd></>}
      {operation.classification === "APPROVAL_REQUIRED" && <><dt>Owner approval</dt><dd>{operation.approval_reference ?? "Required before mutation"}</dd></>}
      {operation.declaration_sha256 && <><dt>Declaration checksum</dt><dd><code>{operation.declaration_sha256}</code></dd></>}
      {operation.resume_review_id && <><dt>Accepted resume review</dt><dd><code>{operation.resume_review_id}</code></dd></>}
      {operation.cutoff && <><dt>Cohort cutoff</dt><dd>{date(operation.cutoff)}</dd></>}
      {operation.processed !== undefined && <><dt>Processed</dt><dd>{operation.processed}</dd></>}
      {operation.changed !== undefined && <><dt>Decisions appended</dt><dd>{operation.changed}</dd></>}
      {operation.remaining !== undefined && <><dt>Remaining eligible</dt><dd>{operation.remaining}</dd></>}
      {operation.checkpoint && <><dt>Audit checkpoint</dt><dd><code>{operation.checkpoint}</code></dd></>}
      {operation.retry_attempts !== undefined && <><dt>Retry attempts</dt><dd>{operation.retry_attempts}{operation.max_attempts !== undefined && ` of ${operation.max_attempts}`}</dd></>}
      {operation.resumed_at && <><dt>Last resumed</dt><dd>{date(operation.resumed_at)}</dd></>}
      {operation.next_attempt_at && <><dt>Next retry</dt><dd>{date(operation.next_attempt_at)}</dd></>}
      {backup && <><dt>Recovery point</dt><dd><code>{shortSha(backup.snapshot_id)}</code> · isolated restore {backup.restore} · {date(backup.verified_at)}</dd></>}
      {operation.verified_decisions !== undefined && <><dt>Current decisions verified</dt><dd>{operation.verified_decisions}</dd></>}
      {!operation.verification && operation.verification_requirement && <><dt>Required verification</dt><dd>{operation.verification_requirement}</dd></>}
      {operation.verification && <><dt>Verification</dt><dd>{operation.verification} {operation.verified_sha && <code>{shortSha(operation.verified_sha)}</code>}</dd></>}
      <CommandEvidence operation={operation} />
      {stageDetails && Object.keys(stageDetails).length > 0 && <><dt>Stage breakdown</dt><dd><ol>{Object.entries(stageDetails).map(([name, st]) =>
        <li key={name}><code>{name}</code> · {STAGE_LABELS[st.status] ?? st.status} · {count(st.completed_units)} done{st.total_units !== undefined && st.total_units !== null ? ` / ${count(st.total_units)}` : ""}{st.failed_units > 0 ? ` · ${count(st.failed_units)} failed` : ""}{st.skipped_units > 0 ? ` · ${count(st.skipped_units)} skipped` : ""}{st.verified ? " · verified" : ""}{st.error ? ` · ${st.error}` : ""}</li>)}</ol></dd></>}
      {recentEvents && recentEvents.length > 0 && <><dt>Recent events</dt><dd><ul>{recentEvents.slice(-5).map((ev, i) =>
        <li key={`${ev.at}-${i}`}>{date(ev.at)} · {ev.kind}: {ev.message}</li>)}</ul></dd></>}
      {operation.duplicate_sweep?.summary && <DuplicateSweep summary={operation.duplicate_sweep.summary} />}
    </dl>
    </details>
    <OperationOverview operation={operation} />
    {operation.resume_review && <ResumeReview key={operation.resume_review.review_id ?? operation.resume_review.serving_sha} operation={operation} controls={controls} />}
    {controls && <div className="mt-2 flex flex-wrap items-start gap-2">
      {operation.pause_action && <OperationPauseControl key={`${operation.pause_action}-${operation.pause_request ?? ""}`} operation={operation} action={operation.pause_action} />}
      {token && operation.status === "FAILED" && <RetryAction key={token} target={`operation ${operation.id}`}
        request={(signal) => requestOperationRetry(operation.id, token, signal)} />}
    </div>}
  </div>;
}

function ResumeReview({ operation, controls }: { operation: ReleaseOperation; controls: boolean }) {
  const [reason, setReason] = useState("");
  const [requested, setRequested] = useState(false);
  const review = operation.resume_review;
  if (!review) return null;
  const { review_id: reviewID, state } = review;
  const canApprove = controls && operation.status === "BLOCKED" && state === "REVIEW_REQUIRED" && !!reviewID;
  async function approve() {
    const response = await fetch("/admin/api/releases/operations/resume-review", {
      method: "POST", cache: "no-store", signal: AbortSignal.timeout(10_000),
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ operation_id: operation.id, review_id: reviewID, reason }),
    });
    if (response.status !== 202) {
      const body = await response.json().catch(() => ({}));
      throw new SourceActionError(body.error ?? "The resume approval could not be recorded.", body.code);
    }
    return { status: "approved" };
  }

  return <details className="mt-2 break-words">
    <summary className="cursor-pointer font-semibold">
      {state === "READY_TO_RESUME" ? "Ready to resume" : state === "REVIEW_REQUIRED" ? "Review required" : "Blocked — stale resume record"}
    </summary>
    <p>Serving commit <code>{review.serving_sha}</code></p>
    {review.changes.length > 0 && <ul className="list-disc ps-5">
      {review.changes.map(({ path, before, after }) => <li key={path}>
        <code>{path}</code> <span>{before ?? "No previous pin"} → {after ?? "Removed"}</span>
      </li>)}
    </ul>}
    {review.missing_migrations.length > 0 && <p>Missing Goose versions {review.missing_migrations.join(", ")}</p>}
    {review.unexpected_migrations.length > 0 && <p>Unexpected Goose versions {review.unexpected_migrations.join(", ")}</p>}
    {canApprove && <div className="mt-2 grid justify-items-start gap-2">
      <p>The worker checked readiness, database identity, the migration ledger and the saved checkpoint. Review the dependency changes and record why they are safe for this checkpoint.</p>
      <label className="grid gap-1">Compatibility evidence
        <textarea className="rounded border border-mf-highest bg-mf-lowest p-2" maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} />
      </label>
      <ActionButton label="Review & Refresh Resume" owner perform={approve} disabled={requested || !reason.trim()}
        confirm="Approve these dependency changes for this saved operation checkpoint?" onResult={() => setRequested(true)} />
      {requested && <p role="status">Approval recorded. The worker will recheck it before resuming.</p>}
    </div>}
  </details>;
}

// Pause lets another operation run first; it is offered in every open status, PENDING included.
function OperationPauseControl({ operation, action }: { operation: ReleaseOperation; action: "PAUSE" | "RESUME" }) {
  const pending = useRef<AbortController | null>(null);
  const [state, setState] = useState<{ sending: boolean; error: string | null; sent: boolean }>({ sending: false, error: null, sent: false });
  useEffect(() => () => pending.current?.abort(), []);
  const pause = action === "PAUSE";
  async function submit() {
    if (pending.current !== null) return;
    const controller = new AbortController();
    pending.current = controller;
    setState({ sending: true, error: null, sent: false });
    const outcome = await setOperationPause(operation.id, pause, controller.signal);
    if (controller.signal.aborted) return;
    pending.current = null;
    setState("error" in outcome ? { sending: false, error: outcome.error, sent: false } : { sending: false, error: null, sent: true });
  }
  const verb = pause ? "Pause" : "Resume";
  const label = state.sending ? `${pause ? "Pausing" : "Resuming"}…` : state.sent ? `${verb} requested` : verb;
  return <div>
    <button type="button" className="mf-button" aria-label={`${label} operation ${operation.id}`} disabled={state.sending || state.sent} onClick={() => void submit()}>
      {label}
    </button>
    {state.error ? <p role="alert">{state.error}</p>
      : state.sent && <p role="status">{pause ? "The worker pauses it after its current step." : "The worker continues it on its next cycle."}</p>}
  </div>;
}

function ReleaseMilestones({ record, details = false }: { record: ReleaseRecord; details?: boolean }) {
  if (!record.service_deployed_at) return null;
  const operations = record.operations ?? [];
  const complete = operations.filter((operation) => operation.status === "COMPLETED").length;
  const running = operations.filter((operation) => operation.status === "RUNNING").length;
  const paused = operations.filter((operation) => operation.status === "PAUSED").length;
  const attention = operations.filter((operation) => ["BLOCKED", "FAILED", "WAITING_FOR_APPROVAL", "CANCELLED", "SUPERSEDED"].includes(operation.status)).length;
  return <div>
    <p><strong>Service deployment</strong> · Healthy at {date(record.service_deployed_at)}{record.deployment_duration_seconds !== undefined && ` · ${seconds(record.deployment_duration_seconds)}`}</p>
    <p><strong>Operational completion</strong> · {record.operations_completed_at
      ? operations.length ? `Completed at ${date(record.operations_completed_at)}` : "No operations required"
      : `${complete} of ${operations.length} completed · ${running} running · ${paused} paused · ${attention} need attention · ${operations.length - complete - running - paused - attention} pending`}</p>
    <p>{record.rollout_state === "ROLLOUT_COMPLETE" ? "Rollout complete" : "Rollout in progress"}</p>
    {details && operations.length > 0 && <ul className="space-y-2">{operations.map((operation) =>
      <li key={operation.id}><OperationDetails operation={operation} /></li>)}</ul>}
  </div>;
}

function RunningVersion({ view, updateDeploymentPause }: {
  view: ReleaseView;
  updateDeploymentPause: (paused: boolean) => Promise<string | null>;
}) {
  const { running, latest_merged: latest, agent } = view;
  const [feedback, setFeedback] = useState<{ error: string | null; message: string | null }>({ error: null, message: null });
  return <section className={panel} aria-labelledby="release-running">
    <div className="flex items-start justify-between gap-3">
      <h2 id="release-running">Running version</h2>
      <UnblockAgentButton view={view} updateDeploymentPause={updateDeploymentPause} onFeedback={setFeedback} />
    </div>
    {feedback.error && <p role="alert">{feedback.error}</p>}
    {feedback.message && <p role="status">{feedback.message}</p>}
    <dl className="grid gap-3 sm:grid-cols-2">
      <div><dt>Serving API commit</dt><dd><code>{shortSha(view.serving_commit)}</code> {view.serving_matches ? "· matches the deployed release" : <strong>· differs from the deployed release</strong>}</dd></div>
      <div><dt>Deployed release</dt><dd><code>{shortSha(running?.sha)}</code>{running && !running.verified && " · not yet verified"}</dd></div>
      <div><dt>Migration version</dt><dd>{running?.migration_version ?? "Not recorded"}</dd></div>
      <div><dt>Last successful deployment</dt><dd>{date(running?.deployed_at)}</dd></div>
      <div><dt>Latest merged commit</dt><dd><code>{shortSha(latest?.sha)}</code>{latest && ` · ${statusLabel(latest)}`}</dd></div>
      <div><dt>Release agent</dt><dd>{agentLabel(view)}{agent.remote === "UNAVAILABLE" && " · GitHub unreachable, retrying"}</dd></div>
    </dl>
    {agent.message && <p role="status">{agent.message}</p>}
  </section>;
}

function UnblockAgentButton({ view, updateDeploymentPause, onFeedback }: {
  view: ReleaseView;
  updateDeploymentPause: (paused: boolean) => Promise<string | null>;
  onFeedback: (feedback: { error: string | null; message: string | null }) => void;
}) {
  const pending = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => () => pending.current?.abort(), []);

  const paused = Boolean(view.deployment_pause?.paused);
  const retryTarget = [view.queue?.target, view.latest_merged].find((record): record is ReleaseRecord =>
    Boolean(record?.retry_action?.token && !record.retry));
  const pausedOps = (view.active_operations ?? []).filter((op) => op.pause_action === "RESUME");
  const retryOps = (view.active_operations ?? []).filter((op) => Boolean(op.retry_token && op.status === "FAILED"));

  const actionKind = paused ? "RESUME_DEPLOYMENTS"
    : retryTarget ? "RETRY_RELEASE"
    : (pausedOps.length > 0 || retryOps.length > 0) ? "UNBLOCK_OPERATIONS"
    : null;

  const blocked = view.queue?.target?.state.startsWith("BLOCKED") || view.queue?.blocked_on?.state === "CI_FAILED";
  const label = actionKind === "RESUME_DEPLOYMENTS" ? "Unblock release agent: resume deployments"
    : actionKind === "RETRY_RELEASE" ? `Unblock release agent: retry release ${shortSha(retryTarget?.sha)}`
    : actionKind === "UNBLOCK_OPERATIONS" ? "Unblock release agent: resume or retry operations"
    : view.agent.activity === "WORKING" ? "Release agent is working"
    : blocked ? "Blocked: merge a fix PR or wait for a retry token"
    : "No blocked release agent actions";

  async function handleClick() {
    if (!actionKind || busy) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    onFeedback({ error: null, message: null });
    try {
      if (actionKind === "RESUME_DEPLOYMENTS") {
        const error = await updateDeploymentPause(false);
        if (!controller.signal.aborted) {
          onFeedback(error ? { error, message: null } : { error: null, message: "Deployments resumed." });
        }
        return;
      }
      if (actionKind === "RETRY_RELEASE" && retryTarget?.retry_action?.token) {
        const error = await requestReleaseRetry(retryTarget, retryTarget.retry_action.token, controller.signal);
        if (!controller.signal.aborted) {
          onFeedback(error ? { error, message: null } : { error: null, message: `Retry queued for ${shortSha(retryTarget.sha)}.` });
        }
        return;
      }
      for (const op of pausedOps) {
        const outcome = await setOperationPause(op.id, false, controller.signal);
        if (controller.signal.aborted) return;
        if ("error" in outcome) {
          onFeedback({ error: outcome.error, message: null });
          return;
        }
      }
      for (const op of retryOps) {
        if (!op.retry_token) continue;
        const error = await requestOperationRetry(op.id, op.retry_token, controller.signal);
        if (controller.signal.aborted) return;
        if (error) {
          onFeedback({ error, message: null });
          return;
        }
      }
      onFeedback({ error: null, message: "Requested operation resume and retry." });
    } finally {
      if (pending.current === controller) pending.current = null;
      setBusy(false);
    }
  }

  return (
    <button
      type="button"
      className="mf-button inline-flex h-9 w-9 shrink-0 items-center justify-center p-0"
      aria-label={label}
      title={label}
      disabled={!actionKind || busy}
      onClick={() => void handleClick()}
    >
      <Icon name="refresh" className={busy ? "animate-spin" : ""} />
    </button>
  );
}

function agentLabel({ agent, queue }: ReleaseView) {
  if (agent.health === "STALE") return <strong>Unhealthy · last cycle {date(agent.last_cycle_at)}</strong>;
  if (agent.activity === "WORKING") return "Working";
  if (agent.activity === "CHECKING") return "Checking for releases";
  const blocked = queue?.target?.state.startsWith("BLOCKED") || queue?.blocked_on?.state === "CI_FAILED";
  return blocked ? "Blocked" : `Waiting · last cycle ${date(agent.last_cycle_at)}`;
}

function releaseLabel(record: ReleaseRecord) {
  const pull = record.pull_request;
  if (!pull) return <code>{shortSha(record.sha)}</code>;
  const href = safeHttpUrl(pull.url);
  return href ? <a href={href}>PR #{pull.number}</a> : <>PR #{pull.number}</>;
}

function ageSince(start: string | undefined, end: string | undefined) {
  const elapsed = start && end ? (Date.parse(end) - Date.parse(start)) / 1000 : NaN;
  return Number.isFinite(elapsed) ? seconds(Math.max(0, elapsed)) : null;
}

function DeploymentQueue({ view, updateDeploymentPause }: {
  view: ReleaseView;
  updateDeploymentPause: (paused: boolean) => Promise<string | null>;
}) {
  const queue = view.queue!;
  const { target, blocked_on: blocked, last_failure: failed } = queue;
  const age = ageSince(queue.oldest_detected_at, view.updated_at);
  return <section className={panel} aria-labelledby="release-queue">
    <h2 id="release-queue">Deployment queue</h2>
    <DeploymentPauseControl pause={view.deployment_pause} update={updateDeploymentPause} />
    <dl className="grid gap-3 sm:grid-cols-2">
      <div><dt>Pending target</dt><dd>{target ? <>{releaseLabel(target)} · {statusLabel(target)}</> : "No verified target"}</dd></div>
      <div><dt>Detected undeployed merges</dt><dd>{queue.pending}{age && ` · oldest detected ${age} ago`}</dd></div>
      {blocked && <div><dt>Next required CI or merge evidence</dt><dd>{releaseLabel(blocked)} · {blocked.blocked_reason ?? blocked.ci_detail ?? statusLabel(blocked)}</dd></div>}
      <div><dt>Last failed attempt</dt><dd>{failed ? <>{releaseLabel(failed)} · {failed.outcome ?? failed.ci_detail ?? statusLabel(failed)}</> : "None in retained history"}</dd></div>
    </dl>
  </section>;
}

function DeploymentPauseControl({ pause, update }: {
  pause: ReleaseView["deployment_pause"];
  update: (paused: boolean) => Promise<string | null>;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function change(paused: boolean) {
    setSaving(true);
    setError(null);
    setError(await update(paused));
    setSaving(false);
  }

  return <div className="my-4 space-y-2 border-b border-mf-highest pb-4">
    <p role="status"><strong>{pause?.paused ? "Deployments paused" : pause ? "Automatic deployments enabled" : "Deployment pause control unavailable"}</strong>
      {pause?.paused_at && <> · since {date(pause.paused_at)}</>}
    </p>
    {pause && <>
      <p id="deployment-pause-help">Merged PRs continue to queue while paused. A deployment already starting or in progress can finish or recover.</p>
      <button type="button" className="mf-button" aria-describedby="deployment-pause-help" disabled={saving} onClick={() => void change(!pause.paused)}>
        {saving ? "Saving…" : pause.paused ? "Resume deployments" : "Pause deployments"}
      </button>
    </>}
    {error && <p role="alert">{error}</p>}
  </div>;
}

function GateList({ record }: { record: ReleaseRecord }) {
  return <ul className="flex flex-wrap gap-2" aria-label={`Gates for ${shortSha(record.sha)}`}>
    {RELEASE_GATES.map(([key, label]) => <li key={key} className="rounded-sm border border-mf-outline px-2 py-1 text-sm">{label}: {gateLabel(record.gates[key])}</li>)}
  </ul>;
}

function statusLabel(record: ReleaseRecord) {
  return record.state === "FAILED" && record.retry_action?.reason ? "Intervention required" : releaseStateLabel(record.state);
}

function ActiveRelease({ record }: { record: ReleaseRecord }) {
  return <section className={panel} aria-labelledby="release-active">
    <h2 id="release-active">Release in progress: {shortSha(record.sha)}</h2>
    <p role="status">{statusLabel(record)} · {stepLabel(record.state === "CI_PENDING" ? "CI" : record.step)}{record.blocked_reason ? ` — ${record.blocked_reason}` : ""}</p>
    {record.step_started_at && <p>Stage started {date(record.step_started_at)}.</p>}
    {record.lock_contention && <p>Lock contention: waiting on <code>{record.lock_contention.lock_name}</code> (PID {record.lock_contention.holder_pid}{record.lock_contention.holder_alive ? ", active" : ", stale"}){record.lock_contention.waited_seconds !== undefined && record.lock_contention.waited_seconds !== null && ` · waited ${seconds(record.lock_contention.waited_seconds)}`}.</p>}
    {record.backup_progress && !record.backup_progress.finished_at && <BackupProgress progress={record.backup_progress} />}
    {record.state === "BLOCKED_ENVIRONMENT" && <p>Deployment is paused while the previous release keeps serving.</p>}
    {record.next_attempt_at && <p>Automatic retry {record.attempts} scheduled for {date(record.next_attempt_at)}.</p>}
    <GateList record={record} />
    <ExemptDeploymentControl record={record} />
    {record.mother_pr_exemption && <MotherPRExemptionSummary exemption={record.mother_pr_exemption} />}
  </section>;
}

function hasReleaseFacts(record: ReleaseRecord) {
  if (record.service_deployed_at || record.mother_pr_exemption || record.undeclared_exemptions?.length) return true;
  return [
    record.environment, record.added_migrations?.length, record.backup_point, record.backup_decision, record.deployment_impact, record.performance_summary, record.build_preparation,
    record.included_merges?.length, record.superseded_by, record.timings, record.duration_seconds !== undefined,
    record.gates.recovery === "FORWARD_RECOVERY_REQUIRED",
  ].some(Boolean);
}

function ReleaseDetail({ record }: { record: ReleaseRecord }) {
  if (!hasReleaseFacts(record) && !record.outcome && !record.ci_detail && !record.ci_workflow && !record.retry && !record.retry_action?.token) return null;
  return <section className={panel} aria-labelledby="release-detail">
    <h2 id="release-detail">Latest release: <code>{shortSha(record.sha)}</code> · {statusLabel(record)}</h2>
    <p role="status">{record.outcome ?? record.blocked_reason ?? record.ci_detail}</p>
    <ReleaseAttempt record={record} />
    <ReleaseFacts record={record} />
    {record.backup_point && <RestoreComparison comparison={record.restore_comparison} />}
  </section>;
}

function ReleaseAttempt({ record }: { record: ReleaseRecord }) {
  const { retry, retry_action: action, ci_workflow: ci } = record;
  return <>
    {ci?.run_id && <p>CI workflow {ci.run_id} · attempt {ci.attempt} · checked {date(ci.checked_at)}</p>}
    {retry && <p>Retry requested by {retry.trigger === "ADMIN" ? "Admin" : "CI rerun"} · {date(retry.requested_at)}</p>}
    {["FAILED", "ROLLED_BACK"].includes(record.state) && <p>Last stage: {stepLabel(record.step)}</p>}
    {action?.token ? <RetryRelease key={action.token} record={record} token={action.token} />
      : action?.reason && ["CI_FAILED", "CI_PENDING", "BLOCKED", "BLOCKED_ENVIRONMENT", "FAILED", "ROLLED_BACK"].includes(record.state) &&
        <p>Retry unavailable. {action.reason !== record.blocked_reason && action.reason}</p>}
    <ExemptDeploymentControl record={record} />
  </>;
}

const EXEMPTION_LABELS = {
  MISSING_OPERATION_DECLARATION: "Missing operation declaration",
  INVALID_OPERATION_DECLARATION: "Invalid operation declaration",
} as const;

function ExemptDeploymentControl({ record }: { record: ReleaseRecord }) {
  const action = record.state === "BLOCKED" ? record.exemption_action : undefined;
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState(() =>
    action ? `Reviewed PR #${action.pull_request} (${shortSha(action.merge_sha)}): no post-deployment operation required.` : "",
  );
  const [submitted, setSubmitted] = useState(false);
  if (!action) return null;

  async function submit() {
    if (!action) return;
    const outcome = await requestReleaseExemption({
      release_id: record.release_id,
      sha: record.sha,
      merge_sha: action.merge_sha,
      pull_request: action.pull_request,
      code: action.code,
      token: action.token,
      reason,
    });
    if (!outcome.ok) throw new SourceActionError(outcome.error, outcome.code);
    return { status: "exempted" };
  }

  return <div className="mt-2 space-y-2">
    <div className="flex flex-wrap items-center gap-2">
      <button
        type="button"
        className="mf-button inline-flex items-center gap-1.5"
        aria-label={`Exempt blocked PR #${action.pull_request}`}
        title={`Exempt PR #${action.pull_request} (${shortSha(action.merge_sha)})`}
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
      >
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
          <path d="m9 12 2 2 4-4" />
        </svg>
        <span className="sr-only">Exempt deployment</span>
      </button>
      {submitted && <p role="status">Exemption recorded for PR #{action.pull_request}. The release agent will unblock this deployment on its next cycle.</p>}
    </div>
    {open && <div className="rounded-sm border border-mf-highest p-3 text-sm space-y-2">
      <p><strong>{EXEMPTION_LABELS[action.code]}</strong> · PR #{action.pull_request} · <code>{shortSha(action.merge_sha)}</code></p>
      <p>Exempts only this operation declaration check. Migration, backup, configuration, and health checks still run.</p>
      <label className="grid gap-1">Exemption reason
        <textarea className="rounded border border-mf-highest bg-mf-lowest p-2" maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} />
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <ActionButton label="Exempt deployment" owner perform={submit} disabled={submitted || !reason.trim()}
          confirm={`Exempt PR #${action.pull_request} (${shortSha(action.merge_sha)}) from the operation declaration check?`}
          onResult={() => setSubmitted(true)} />
        <button type="button" className="mf-button" onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </div>}
  </div>;
}

function RetryRelease({ record, token }: { record: ReleaseRecord; token: string }) {
  return <RetryAction target={`release ${shortSha(record.sha)}`}
    request={(signal) => requestReleaseRetry(record, token, signal)} />;
}

function RetryAction({ target, request }: { target: string; request: (signal: AbortSignal) => Promise<string | null> }) {
  const pending = useRef<AbortController | null>(null);
  const [message, setMessage] = useState<{ error: string | null } | null>(null);
  const [sending, setSending] = useState(false);
  useEffect(() => () => pending.current?.abort(), []);
  async function submit() {
    if (pending.current !== null) return;
    const controller = new AbortController();
    pending.current = controller;
    setSending(true);
    setMessage(null);
    const error = await request(controller.signal);
    if (controller.signal.aborted) return;
    if (error) pending.current = null;
    setMessage({ error });
    setSending(false);
  }
  const label = sending ? "Requesting retry…" : message?.error === null ? "Retry queued" : "Retry";
  const accessibleLabel = label === "Retry" ? `Retry ${target}` : `${label} for ${target}`;
  return <div>
    <button type="button" className="mf-button" aria-label={accessibleLabel} disabled={sending || message?.error === null} onClick={submit}>
      {label}
    </button>
    {message?.error ? <p role="alert">{message.error}</p>
      : message && <p role="status">Retry queued for the release agent.</p>}
  </div>;
}

function MotherPRExemptionSummary({ exemption }: { exemption: ReleaseMotherPRExemption }) {
  const skipped = exemption.skipped_operations ?? [];
  const deferred = exemption.deferred_operations ?? [];
  const blockers = exemption.blockers ?? [];
  return <div className="mt-3 rounded-sm border border-mf-highest p-3 text-sm space-y-2">
    <p><strong>{exemption.applied ? "Mother PR deployment exemption applied" : "Mother PR deployment blocked by safeguard"}</strong>
      {exemption.pr_number !== undefined && ` · PR #${exemption.pr_number}`}
      {exemption.task_issue !== undefined && ` · Task #${exemption.task_issue}`}
    </p>
    <p>{exemption.manifests_inspected} declaration(s) inspected · {exemption.ignored_none_manifests} NONE ignored · {skipped.length} skipped · {deferred.length} deferred</p>
    {exemption.detection_signals && exemption.detection_signals.length > 0 && <p>Detection signals: {exemption.detection_signals.join(", ")}</p>}
    {blockers.length > 0 && <ul className="list-disc ps-5 text-mf-error" role="alert">
      {blockers.map((blocker, index) => <li key={`${blocker.code}-${index}`}>
        <strong>{blocker.code}</strong>{blocker.manifest && <> (<code>{blocker.manifest}</code>)</>}: {blocker.detail}
      </li>)}
    </ul>}
    {deferred.length > 0 && <details>
      <summary className="cursor-pointer">Deferred post-deployment operations ({deferred.length})</summary>
      <ul className="mt-1 list-disc ps-5">
        {deferred.map((op) => <li key={op.id}><code>{op.id}</code> ({op.handler}) — {op.purpose}</li>)}
      </ul>
    </details>}
    {skipped.length > 0 && <details>
      <summary className="cursor-pointer">Skipped or deduplicated operations ({skipped.length})</summary>
      <ul className="mt-1 list-disc ps-5">
        {skipped.map((op, index) => <li key={`${op.id}-${index}`}><code>{op.id}</code> ({op.reason}): {op.detail}</li>)}
      </ul>
    </details>}
  </div>;
}

function ManualExemptionsSummary({ exemptions }: { exemptions: ReleaseManualExemption[] }) {
  return <div className="mt-3 rounded-sm border border-mf-highest p-3 text-sm space-y-1">
    <p><strong>Owner operation-declaration exemptions applied ({exemptions.length})</strong></p>
    <ul className="list-disc ps-5">
      {exemptions.map((item) => <li key={item.sha}>
        PR #{item.pull_request} (<code>{shortSha(item.sha)}</code>) · {item.reason} · {date(item.exempted_at)}
      </li>)}
    </ul>
  </div>;
}

function ReleaseFacts({ record }: { record: ReleaseRecord }) {
  return <>
    <ReleaseMembership record={record} />
    {record.mother_pr_exemption && <MotherPRExemptionSummary exemption={record.mother_pr_exemption} />}
    {record.undeclared_exemptions && record.undeclared_exemptions.length > 0 && <ManualExemptionsSummary exemptions={record.undeclared_exemptions} />}
    <ReleaseMilestones record={record} details />
    {record.deployment_impact && <DeploymentImpactSection record={record} />}
    {record.backup_decision && <BackupDecisionSection decision={record.backup_decision} />}
    {record.environment && <EnvironmentReadiness record={record} />}
    {Boolean(record.added_migrations?.length) && <MigrationSafety record={record} />}
    {record.backup_point && <BackupTimeline point={record.backup_point} />}
    {record.build_preparation && <BuildPreparation preparation={record.build_preparation} />}
    {record.performance_summary && <ReleasePerformanceSection summary={record.performance_summary} lock={record.lock_contention} />}
    {record.timings && <StepTimings record={record} />}
    {record.duration_seconds !== undefined && <p>Discovery to finish: {seconds(record.duration_seconds)} (includes waiting for CI and blocked time).</p>}
    {record.gates.recovery === "FORWARD_RECOVERY_REQUIRED" && <p role="alert">Application rollback is unsafe on this schema; the next merged fix is released automatically.</p>}
  </>;
}

function ReleaseMembership({ record }: { record: ReleaseRecord }) {
  return <>
    {record.superseded_by && <p>Superseded by <code>{shortSha(record.superseded_by)}</code>.</p>}
    {record.included_merges && <div>
      <h3>Included pull requests</h3>
      <ul>{record.included_merges.map(({ sha, pull_request: pull }) => {
        const href = safeHttpUrl(pull.url);
        return <li key={sha}>{href ? <a href={href}>PR #{pull.number}</a> : <>PR #{pull.number}</>} · <code>{shortSha(sha)}</code></li>;
      })}</ul>
    </div>}
  </>;
}

function EnvironmentReadiness({ record }: { record: ReleaseRecord }) {
  const environment = record.environment!;
  const problems = environment.problems ?? [];
  return <div>
    <h3>Configuration</h3>
    <p>{environment.status === "READY" ? "All required variables are set and well formed." : environment.status === "NOT_DECLARED" ? "This commit declares no environment contract." : "Required configuration is missing or invalid."} Checked {date(environment.checked_at)}.{environment.retry && ` ${environment.retry}`}</p>
    {problems.length > 0 && <>
      <ul>{problems.map((problem) => <li key={`${problem.scope}-${problem.name}`}><code>{problem.name}</code> · {problem.problem.toLowerCase()} · {problem.scope} · affects {problem.services.join(", ") || "the release"} — {problem.instruction}</li>)}</ul>
      <p>Edit the protected runtime.env or the workspace .env; values are never shown here. The same merged release resumes automatically.</p>
    </>}
  </div>;
}

function MigrationSafety({ record }: { record: ReleaseRecord }) {
  return <div>
    <h3>Migrations</h3>
    <p>Backup policy: {backupRequirementLabel(record.backup_requirement)} · {record.rollback === "FORWARD_RECOVERY_ONLY" ? "forward recovery only; the API is stopped before migrating" : "application rollback available"}</p>
    <ul>{(record.added_migrations ?? []).map((version) => {
      const declared = record.migration_effects?.[String(version)];
      const analysis = record.migration_analysis?.[String(version)];
      return <li key={version}><code>{version}</code> · declared {effectLabel(declared?.effect)}{analysis && ` · detected ${effectLabel(analysis.detected_effect)}`}
        {analysis && <> · {analysis.immediate_data_change ? "changes rows while migrating" : "no rows change while migrating"}{analysis.runtime_behavior_change && " · future write behaviour changes"}</>}
        {declared && <> · {declared.previous_build_compatible ? "previous build compatible" : "not compatible with the previous build"}<p>{declared.reason}</p></>}
      </li>;
    })}</ul>
  </div>;
}

function RestoreComparison({ comparison }: { comparison: ReleaseRecord["restore_comparison"] }) {
  if (comparison?.status === "CURRENT_UNAVAILABLE") return <p>This point lacks the verified restore details required for comparison.</p>;
  if (comparison?.status === "NO_COMPARABLE_BASELINE") return <p>No earlier verified rehearsal with the same backup scope.</p>;
  if (comparison?.status !== "COMPARABLE") return <p>Restore comparison unavailable.</p>;
  const { current, previous, improvement_percent: improvement } = comparison;
  const change = Math.abs(improvement).toLocaleString("en-GB", { maximumFractionDigits: 1 });
  return <p>Restore comparison: {seconds(previous.seconds)} previously (<code>{shortSha(previous.sha)}</code>, {gb(previous.bytes)}, {restoreModeLabel(previous.mode)}) → {seconds(current.seconds)} now ({gb(current.bytes)}). {change === "0" ? "No measurable change." : `${change}% ${improvement > 0 ? "faster" : "slower"}.`}</p>;
}

function RehearsalTiming({ rehearsal }: { rehearsal: NonNullable<ReleaseBackupPoint["restore_rehearsal"]> }) {
  return <>{rehearsal.status === "PASS" ? "Passed" : rehearsal.status} · {seconds(rehearsal.duration_seconds)} · {restoreModeLabel(rehearsal.mode)}{(rehearsal.jobs ?? 0) > 1 && ` · ${rehearsal.jobs} workers`}</>;
}

function BackupTimeline({ point }: { point: ReleaseBackupPoint }) {
  const timings = point.timings ?? {}, rehearsal = point.restore_rehearsal, plan = timings.restore_plan;
  const targeted = point.scope === "TARGETED_TABLES";
  return <div>
    <h3>Release point</h3>
    <p>{backupScopeLabel(point)} · {rehearsalStatusLabel(point)}{targeted && point.target_tables && point.target_tables.length > 0 && <> · <code>{point.target_tables.join(", ")}</code></>}</p>
    {targeted && <p>Restores only these tables into the existing schema. A complete point is still needed to recover the whole database.</p>}
    {targeted && rehearsal?.status === "PASS" && <p>Checked after restore: row counts and the migration ledger, {rehearsal.sequences_checked ?? 0} owned sequence(s), {rehearsal.foreign_keys_checked ?? 0} foreign key(s), {rehearsal.views_checked ?? 0} dependent view(s).</p>}
    <dl className="grid gap-3 sm:grid-cols-3">
      <div><dt>Dump and encrypted upload</dt><dd>{seconds(timings.dump_and_upload_seconds)}{point.bytes !== undefined && ` · ${gb(point.bytes)}`}</dd></div>
      <div><dt>{timings.checksum_read_seconds !== undefined && timings.archive_list_seconds === undefined ? "Checksum and archive listing" : "Checksum verification"}</dt><dd>{timings.stage_and_checksum_seconds !== undefined ? `${seconds(timings.stage_and_checksum_seconds)} · one read, staged for restore` : seconds(timings.checksum_read_seconds)}</dd></div>
      {timings.archive_list_seconds !== undefined && <div><dt>Archive listing</dt><dd>{seconds(timings.archive_list_seconds)}</dd></div>}
      {rehearsal && <div><dt>Restore rehearsal</dt><dd><RehearsalTiming rehearsal={rehearsal} /></dd></div>}
      {timings.cleanup_seconds !== undefined && <div><dt>Staging and stale resource cleanup</dt><dd>{seconds(timings.cleanup_seconds)}</dd></div>}
      {timings.retention_seconds !== undefined && <div><dt>Retention</dt><dd>{seconds(timings.retention_seconds)}</dd></div>}
      {timings.retention_and_copy_seconds !== undefined && <div><dt>Retention and backup copies</dt><dd>{seconds(timings.retention_and_copy_seconds)}</dd></div>}
    </dl>
    {plan?.reason && <p>Serial restore used: {plan.reason}</p>}
    {rehearsal?.fallback && <p>{rehearsal.fallback}</p>}
  </div>;
}

function BackupProgress({ progress }: { progress: NonNullable<ReleaseRecord["backup_progress"]> }) {
  return <div>
    {progress.phase && <p>Backup phase: {backupPhaseLabel(progress.phase)} since {date(progress.phase_started_at)}.</p>}
    {progress.completed.length > 0 && <p>Finished: {progress.completed.map((done) => `${backupPhaseLabel(done.phase)} ${seconds(done.seconds)}`).join(" · ")}</p>}
  </div>;
}

function BuildPreparation({ preparation }: { preparation: NonNullable<ReleaseRecord["build_preparation"]> }) {
  const stages = BUILD_STAGES.filter(([key]) => preparation.stages_seconds[key] !== undefined);
  return <div>
    <h3>Build preparation</h3>
    <p>{preparation.reused ? "Reused a verified build for this commit." : "Built for this commit."}
      {preparation.web_build_cache && ` Next.js cache: ${{ WARM: "warm", COLD: "cold", RESET: "warm build failed, rebuilt cold", REUSED: "reused unchanged build" }[preparation.web_build_cache]}.`}
      {preparation.stage_mode === "SERIAL" && ` Stages ran one at a time: ${preparation.available_memory_mb ?? "?"} MB of memory was available.`}</p>
    {preparation.reused_artifacts && Object.keys(preparation.reused_artifacts).length > 0 && (
      <p>Artifacts: {Object.entries(preparation.reused_artifacts).map(([k, v]) => `${k} (${v.toLowerCase()})`).join(" · ")}.</p>
    )}
    {stages.length > 0 && <>
      {preparation.reused && <p>Timings from the original build.</p>}
      <dl className="grid gap-2 sm:grid-cols-2">
        {stages.map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{seconds(preparation.stages_seconds[key])}</dd></div>)}
      </dl>
    </>}
  </div>;
}

function DeploymentImpactSection({ record }: { record: ReleaseRecord }) {
  const impact = record.deployment_impact!;
  return <div>
    <h3>Change-aware scope</h3>
    <p>{impact.docs_only ? "Documentation or non-runtime change only." : impact.fallback_full_build ? `Full build fallback: ${impact.fallback_reason ?? "unspecified"}.` : "Incremental component deployment."}</p>
    <dl className="grid gap-2 sm:grid-cols-2">
      <div><dt>Affected</dt><dd>{impact.affected_components.length ? impact.affected_components.join(", ") : "None"}</dd></div>
      <div><dt>Unaffected</dt><dd>{impact.unaffected_components.length ? impact.unaffected_components.join(", ") : "None"}</dd></div>
      <div><dt>Reused artifacts</dt><dd>{impact.reusable_artifacts.length ? impact.reusable_artifacts.join(", ") : "None"}</dd></div>
      <div><dt>Services</dt><dd>Restarted: {(record.restarted_services ?? impact.services_to_restart).join(", ") || "None"}{record.kept_services?.length ? ` · Kept: ${record.kept_services.join(", ")}` : ""}</dd></div>
    </dl>
  </div>;
}

function BackupDecisionSection({ decision }: { decision: NonNullable<ReleaseRecord["backup_decision"]> }) {
  return <div>
    <h3>Database backup decision</h3>
    <p><strong>Risk {decision.risk_level}</strong> · {backupMethodLabel(decision.method)}</p>
    <p>{decision.reason}</p>
    {decision.reused_snapshot_id && <p>Reused verified point <code>{shortSha(decision.reused_snapshot_id)}</code>{decision.reused_captured_at && ` captured ${date(decision.reused_captured_at)}`}.</p>}
    {decision.target_tables && decision.target_tables.length > 0 && <p>Target tables: <code>{decision.target_tables.join(", ")}</code>.</p>}
    {decision.escalated && <p role="alert">Escalated: {decision.escalation_reason ?? "Routine recovery protection was unavailable."}</p>}
  </div>;
}

function ReleasePerformanceSection({ summary, lock }: { summary: NonNullable<ReleaseRecord["performance_summary"]>; lock?: ReleaseRecord["lock_contention"] }) {
  return <div>
    <h3>Deployment performance breakdown</h3>
    <dl className="grid gap-2 sm:grid-cols-3">
      <div><dt>Active execution</dt><dd>{seconds(summary.active_execution_seconds)}</dd></div>
      <div><dt>Queue / waiting</dt><dd>{seconds(summary.queue_wait_seconds)}</dd></div>
      <div><dt>Backup wait</dt><dd>{seconds(summary.backup_wait_seconds)}</dd></div>
      {summary.slowest_stage && <div><dt>Slowest stage</dt><dd>{stepLabel(summary.slowest_stage)} ({seconds(summary.slowest_stage_seconds ?? undefined)})</dd></div>}
      {summary.recovered_stages && summary.recovered_stages.length > 0 && <div><dt>Recovered stages</dt><dd>{summary.recovered_stages.map(stepLabel).join(", ")}</dd></div>}
      {lock && <div><dt>Lock contention</dt><dd><code>{lock.lock_name}</code> (PID {lock.holder_pid}){lock.waited_seconds !== undefined && lock.waited_seconds !== null && ` · ${seconds(lock.waited_seconds)}`}</dd></div>}
    </dl>
    {summary.bottlenecks && summary.bottlenecks.length > 0 && <p>Bottlenecks: {summary.bottlenecks.join(" · ")}.</p>}
  </div>;
}

function DeploymentPerformanceSummary({ comparison }: { comparison: NonNullable<ReleaseView["performance_comparison"]> }) {
  return <section className={panel} aria-labelledby="release-performance-comparison">
    <h2 id="release-performance-comparison">Deployment performance</h2>
    <dl className="grid gap-3 sm:grid-cols-3">
      <div><dt>Baseline average</dt><dd>{comparison.baseline_average_seconds !== undefined ? `${seconds(comparison.baseline_average_seconds)} (${comparison.baseline_sample_count} releases)` : "Not enough history"}</dd></div>
      <div><dt>Accelerated average</dt><dd>{comparison.recent_average_seconds !== undefined ? `${seconds(comparison.recent_average_seconds)} (${comparison.recent_sample_count} releases)` : "Awaiting first accelerated release"}{comparison.duration_improvement_percent !== undefined && ` · ${Math.round(comparison.duration_improvement_percent)}% faster`}</dd></div>
      <div><dt>Backup wait average</dt><dd>{comparison.baseline_backup_wait_avg_seconds !== undefined ? seconds(comparison.baseline_backup_wait_avg_seconds) : "–"} → {comparison.recent_backup_wait_avg_seconds !== undefined ? seconds(comparison.recent_backup_wait_avg_seconds) : "–"}{comparison.backup_wait_reduction_percent !== undefined && ` (${Math.round(comparison.backup_wait_reduction_percent)}% reduction)`}</dd></div>
    </dl>
  </section>;
}

function StepTimings({ record }: { record: ReleaseRecord }) {
  const timings = record.timings ?? {};
  return <div>
    <h3>Step timings</h3>
    <ul className="flex flex-wrap gap-2">{RELEASE_STEPS.filter((step) => timings[step] !== undefined).map((step) => <li key={step} className="rounded-sm border border-mf-outline px-2 py-1 text-sm">{stepLabel(step)}: {seconds(timings[step])}</li>)}</ul>
  </div>;
}

function RecoveryReadiness({ view }: { view: ReleaseView }) {
  const { governed_point: point, archive, wal_rate_bytes_per_day: rate, pitr } = view.recovery;
  return <section className={panel} aria-labelledby="release-recovery">
    <h2 id="release-recovery">Recovery readiness</h2>
    <dl className="grid gap-3 sm:grid-cols-2">
      <div><dt>Governed recovery point</dt><dd>{point ? `Captured ${date(point.captured_at)} · ${point.excluded_dependencies.toLocaleString("en-GB")} documented exclusions` : "None recorded"}</dd></div>
      <div><dt>Point-in-time recovery</dt><dd>{pitr === "DISABLED" ? "Disabled — archive mode is off" : pitr || "Not observed"}{archive && archive.failed_count > 0 && ` · ${archive.failed_count} archive failures`}</dd></div>
      <div><dt>Measured WAL generation</dt><dd>{rate === null ? "Measuring" : `${gb(rate)} per day`}</dd></div>
    </dl>
    <p>Releases with migrations take their own encrypted, checksum-verified database point first, and are blocked — not marked successful — while no destination is available.</p>
  </section>;
}

const PROTECTION: Record<string, string> = { DATABASE_CORRUPTION: "database corruption", OPERATIONAL_MISTAKE: "operational mistakes", DISK_FAILURE: "disk failure", DEVICE_LOSS: "device loss" };
const protection = (values: string[] | undefined) => (values ?? []).map((value) => PROTECTION[value] ?? value).join(" and ");

function copyStatus(copy: string | undefined, available: boolean, status?: ReleaseBackupCopyStatus) {
  if (copy === "RUNNING") return "Running · copying and verifying";
  if (status) {
    const pending = `${status.pending_points.toLocaleString("en-GB")} point${status.pending_points === 1 ? "" : "s"} not yet copied${status.pending_since ? ` (oldest ${date(status.pending_since)})` : ""}`;
    switch (status.state) {
      case "COMPLETED": return "Completed · every retained verified point has a verified copy";
      case "WAITING_FOR_DESTINATION": return `Waiting for the drive · ${pending}`;
      case "RETRY_SCHEDULED": return `Failed · ${pending}; retry ${status.next_attempt_at ? date(status.next_attempt_at) : "scheduled"}`;
      case "DUE": return `Due · ${pending}; copying in the next agent cycle`;
      case "WAITING_FOR_IDLE": return `Waiting for a quiet moment · ${pending}`;
    }
  }
  if (copy === "PENDING" || copy === "WAITING_FOR_DESTINATION") {
    return available ? "Pending · queued for backup maintenance" : "Pending · waiting for the drive";
  }
  if (copy === "COMPLETED") return "Completed · copies are current";
  if (copy === "CURRENT") return "Current · checksums not recorded by this agent version";
  if (copy === "FAILED" || copy?.startsWith("COPY_FAILED:")) return "Failed · will retry automatically";
  return "Not yet observed";
}

const STORAGE: Record<ReleaseBackupLocation["storage"], string> = { INTERNAL: "internal storage of this Mac", EXTERNAL: "external drive", UNKNOWN: "storage not identified" };

function Location({ location: l }: { location?: ReleaseBackupLocation }) {
  if (!l) return null;
  if (!l.mounted) return <p><strong>Not mounted</strong>{l.path && <> · expected at <code>{l.path}</code></>}{l.expected_volume_uuid && <> · enrolled volume <code>{l.expected_volume_uuid}</code></>}</p>;
  return <p>
    Writes to <code>{l.path}</code> on {l.volume_name ? <>volume <strong>{l.volume_name}</strong> </> : null}({STORAGE[l.storage]}{l.bus ? `, ${l.bus}` : ""}{l.filesystem ? `, ${l.filesystem}` : ""})
    {l.volume_uuid && <> · UUID <code>{l.volume_uuid}</code></>}
    {l.identity_verified !== undefined && (l.identity_verified ? " · identity verified" : <strong> · identity NOT verified</strong>)}
    {l.free_bytes !== undefined && l.capacity_bytes !== undefined && ` · ${gb(l.free_bytes)} free of ${gb(l.capacity_bytes)}`}
  </p>;
}

function BackupDestination({ destination: d, copy, status }: { destination: ReleaseBackupDestination; copy?: string; status?: ReleaseBackupCopyStatus }) {
  const point = d.latest_point;
  return <div>
    <dt>{d.name} · {d.role === "COPY" ? "copy destination" : "primary"}</dt>
    <dd>
      {d.available ? "Available" : <strong>Unavailable{d.role === "COPY" ? " — releases continue; copies catch up when it is attached" : ""}</strong>}{!d.available && d.reason && <> · {d.reason}</>}
      <Location location={d.location} />
      {point && <p>Latest point <code>{shortSha(point.snapshot_id)}</code> · {point.kind.toLowerCase()} · verified {date(point.verified_at)}{point.restore_rehearsal && ` · restore rehearsal ${point.restore_rehearsal.toLowerCase()}`}</p>}
      {d.available && <p>{d.points.toLocaleString("en-GB")} retained points{d.last_integrity_check_at && ` · integrity checked ${date(d.last_integrity_check_at)}`}</p>}
      {d.max_repository_bytes !== undefined && d.repository_bytes !== undefined && <p>{gb(d.repository_bytes)} of {gb(d.max_repository_bytes)} allocation · {gb(d.free_bytes ?? 0)} free on disk, floor {gb(d.min_free_bytes ?? 0)} · keeps last {d.keep_last}, {d.keep_daily} daily, {d.keep_weekly} weekly and always the newest verified point</p>}
      {d.protects_against && <p>Protects against {protection(d.protects_against)}; not against {protection(d.does_not_protect_against)}.</p>}
      {d.role === "COPY" && <p role="status">Copy status: {copyStatus(copy, d.available, status)}</p>}
      {d.role === "COPY" && status && status.state !== "COMPLETED" && <p>{status.detail}{status.error && status.state !== "RETRY_SCHEDULED" && <> Last failure: {status.error}</>}</p>}
    </dd>
  </div>;
}

function OffMachine({ backups }: { backups: ReleaseBackups }) {
  const copies = Object.entries(backups.copy_status ?? {});
  if (!copies.length) return null;
  const protectedNow = copies.some(([, s]) => s.newest_point_copied);
  return <p role="status">{protectedNow
    ? <>The newest verified point has a verified copy off this Mac&apos;s internal disk ({copies.filter(([, s]) => s.newest_point_copied).map(([n]) => n).join(", ")}).</>
    : <strong>The newest verified point exists only on this Mac&apos;s internal disk. It is not protected against disk failure or loss of the Mac until a copy is verified.</strong>}</p>;
}

const STANDBY_LABELS: Record<string, string> = {
  HEALTHY: "streaming", LAGGING: "behind", DISCONNECTED: "disconnected", STANDBY_DOWN: "stopped",
  UNREACHABLE: "unreachable", PRIMARY_UNAVAILABLE: "primary unavailable", SLOT_LOST: "slot lost, rebuilding",
  NOT_REPLAYING: "not replaying", NOT_A_STANDBY: "not a standby", IDENTITY_MISMATCH: "a different cluster",
};

function PhysicalPoints({ physical: p }: { physical: ReleaseBackupPhysical }) {
  if (p.mode === "OFF") return null;
  const newest = p.newest_verified, last = p.last_attempt;
  return <div role="group" aria-label="Standby snapshot points">
    <h3>Standby snapshot points</h3>
    <p role="status">{p.gate.open
      ? <>Releases use a verified standby snapshot, with the logical backup as fallback.</>
      : <>Releases use the logical backup. {p.gate.reason}</>}</p>
    <dl className="grid gap-1 sm:grid-cols-2">
      <dt>Standby</dt><dd>{STANDBY_LABELS[p.standby.state] ?? p.standby.state}{p.standby.lag_bytes !== undefined && p.standby.lag_bytes > 0 ? ` · ${p.standby.lag_bytes.toLocaleString("en-GB")} bytes behind` : ""}</dd>
      <dt>Destination</dt><dd>internal repository, then copied to the enrolled drive</dd>
      <dt>Newest restorable point</dt><dd>{newest ? <>{newest.finished_at ?? newest.point_id} · restored in isolation{newest.amcheck === "PASS" ? ", pg_amcheck passed" : ""}</> : "none yet"}</dd>
      {last && last.state !== "VERIFIED" && <><dt>Last attempt</dt><dd>{last.state}{last.reason ? `: ${last.reason}` : ""}</dd></>}
    </dl>
    {p.error && <p role="alert">Standby maintenance failed: {p.error}</p>}
  </div>;
}

function BackupStorage({ view }: { view: ReleaseView }) {
  const backups = view.backups;
  return <section className={panel} aria-labelledby="release-backups">
    <h2 id="release-backups">Backup storage</h2>
    {!backups ? <p>Not yet observed by the release agent.</p> : <>
      <OffMachine backups={backups} />
      <dl className="grid gap-3 sm:grid-cols-2">{backups.destinations.map((d) => <BackupDestination key={d.name} destination={d} copy={backups.copies?.[d.name]} status={backups.copy_status?.[d.name]} />)}</dl>
      {backups.physical && <PhysicalPoints physical={backups.physical} />}
      {backups.activity === "MAINTAINING" && <p role="status">Backup maintenance in progress.</p>}
      {backups.message && <p role="status">{backups.message}</p>}
    </>}
  </section>;
}

function BuildCaches({ view, requestPrune }: { view: ReleaseView; requestPrune: typeof requestBuildCachePrune }) {
  const cache = view.build_cache!;
  const [selected, setSelected] = useState<BuildCacheName[]>([]);
  const [confirming, setConfirming] = useState(false), [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null), [requested, setRequested] = useState<BuildCacheRequest | null>(null);
  const pending = cache.pending ?? (requested && cache.last_prune?.request_id !== requested.request_id ? requested : null);
  const last = cache.last_prune;
  const toggle = (name: BuildCacheName) => { setConfirming(false); setSelected((current) => current.includes(name) ? current.filter((item) => item !== name) : [...current, name]); };
  const submit = async () => {
    setBusy(true); setMessage(null);
    const result = await requestPrune(selected);
    setBusy(false); setConfirming(false);
    if (result.ok) { setRequested(result.request); setSelected([]); } else setMessage(result.error);
  };
  const total = cache.entries.reduce((sum, entry) => sum + entry.bytes, 0);
  return <section className={panel} aria-labelledby="release-build-caches">
    <h2 id="release-build-caches">Build caches</h2>
    <p>Release builds reuse these caches so they download and compile only what changed. Clearing one frees disk space; the next release build downloads and compiles it again and takes several minutes longer. Data and running services are not affected.</p>
    <fieldset disabled={busy || pending !== null}>
      <legend className="sr-only">Caches to clear</legend>
      <ul className="space-y-2">{cache.entries.map((entry) => <li key={entry.name}><label className="flex gap-2">
        <input type="checkbox" checked={selected.includes(entry.name)} onChange={() => toggle(entry.name)} />
        <span>{BUILD_CACHE_LABELS[entry.name] ?? entry.name} · {gb(entry.bytes)}</span>
      </label></li>)}</ul>
      <p>{gb(total)} in total · measured {date(cache.observed_at)}</p>
      {!confirming
        ? <button type="button" className="mt-3" disabled={selected.length === 0} onClick={() => setConfirming(true)}>Clear selected caches</button>
        : <div className="mt-3 flex flex-wrap gap-2" role="group" aria-label="Confirm clearing caches">
            <p>Clear {selected.map((name) => BUILD_CACHE_LABELS[name]).join(", ")}? The next release build will be slower.</p>
            <button type="button" onClick={submit}>Confirm clear</button>
            <button type="button" onClick={() => setConfirming(false)}>Cancel</button>
          </div>}
    </fieldset>
    {pending && <p role="status">Clearing {pending.caches.map((name) => BUILD_CACHE_LABELS[name]).join(", ")} is queued{pending.waiting_for ? ` and waits for ${pending.waiting_for}` : " for the release agent's next cycle"}.</p>}
    {message && <p role="alert">{message}</p>}
    {last && !pending && <p role="status">{last.status === "SUCCEEDED" ? `Last cleared ${date(last.finished_at)}: ${last.cleared.map((name) => BUILD_CACHE_LABELS[name]).join(", ")}, ${gb(last.freed_bytes)} freed.` : `Last clear failed ${date(last.finished_at)}: ${last.detail}`}</p>}
  </section>;
}

function ReleaseHistory({ releases, pagination, latestId }: Pick<ReleaseView, "releases" | "pagination"> & { latestId?: string }) {
  const { page, total_pages: totalPages } = pagination;
  const href = (number: number) => `/admin/releases?page=${number}#release-history`;
  return <section aria-labelledby="release-history"><h2 id="release-history">Release history</h2>
    {releases.length === 0 ? <p>No releases recorded yet.</p> : <TableScroll label="Release history table"><table>
      <caption className="sr-only">Merged commits, newest first, with gate results and the reason for each outcome</caption>
      <thead><tr><th scope="col">Commit</th><th scope="col">State</th><th scope="col">Gates</th><th scope="col">Backup</th><th scope="col">Outcome</th></tr></thead>
      <tbody>{releases.map((record) => {
        const pullHref = record.pull_request ? safeHttpUrl(record.pull_request.url) : null;
        return <tr key={record.release_id}>
        <th scope="row"><code>{shortSha(record.sha)}</code>{record.pull_request && <p>{pullHref ? <a href={pullHref}>PR #{record.pull_request.number}</a> : <>PR #{record.pull_request.number}</>}</p>}<p>{date(record.discovered_at)}</p></th>
        <td>{statusLabel(record)}<ReleaseMilestones record={record} />{record.risk && <p>Risk {record.risk.toLowerCase()}</p>}</td>
        <td><GateList record={record} /></td>
        <td>{record.backup_requirement && <p>{backupRequirementLabel(record.backup_requirement)}</p>}
          {record.backup_point ? <>{record.backup_point.destination} · <code>{shortSha(record.backup_point.snapshot_id)}</code>
            <p>{backupScopeLabel(record.backup_point)} · {rehearsalStatusLabel(record.backup_point)}</p>
            {record.backup_point.restore_rehearsal && <p><RehearsalTiming rehearsal={record.backup_point.restore_rehearsal} /></p>}
            <RestoreComparison comparison={record.restore_comparison} /></> : gateLabel(record.gates.backup)}</td>
        <td><HistoryOutcome record={record} showDetails={record.release_id !== latestId} /></td>
      </tr>;
      })}</tbody>
    </table></TableScroll>}
    {totalPages > 1 && <nav className="resolution-pagination flex-wrap" aria-label="Release history pages">
      {page > 1 && <Link href={href(page - 1)} prefetch={false} className="mf-button">Previous</Link>}
      <span>Page {page} of {totalPages}</span>
      {page < totalPages && <Link href={href(page + 1)} prefetch={false} className="mf-button">Next</Link>}
    </nav>}
  </section>;
}

function HistoryOutcome({ record, showDetails }: { record: ReleaseRecord; showDetails: boolean }) {
  return <>
    {record.blocked_reason ?? record.outcome ?? record.ci_detail ?? ""}
    {showDetails ? <ReleaseAttempt record={record} /> : <ExemptDeploymentControl record={record} />}
    {record.duration_seconds !== undefined && <p>Release duration: {seconds(record.duration_seconds)}</p>}
    {showDetails && hasReleaseFacts(record) && <details className="mt-2">
      <summary className="cursor-pointer font-semibold">Release details<span className="sr-only"> for {shortSha(record.sha)}</span></summary>
      <div className="mt-2 space-y-3"><ReleaseFacts record={record} /></div>
    </details>}
  </>;
}
