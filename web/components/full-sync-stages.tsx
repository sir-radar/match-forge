import type { FullSyncPipeline, FullSyncStep, SyncRun } from "@/lib/contracts";
import { countLabel, formatTime, fullSyncProgress, FULL_SYNC_REASON_LABELS, FULL_SYNC_STATUS_LABELS } from "@/lib/sync-labels";

function seconds(value: number): string {
  return value < 120 ? `${Math.round(value)}s` : `${Math.round(value / 60)} min`;
}

/** A stage or step still under way after its run ended was cut off with it. */
function statusLabel(status: string, run: SyncRun): string {
  if (run.status !== "RUNNING") {
    if (["RUNNING", "WAITING", "RETRYING"].includes(status)) return "Interrupted";
    if (status === "PENDING") return "Not started";
  }
  return FULL_SYNC_STATUS_LABELS[status] ?? status.replaceAll("_", " ").toLowerCase();
}

/** Retries one step as its provider's own sync. */
export type StepRetry = {
  state: (step: FullSyncStep) => { busy: boolean; blocked: boolean; error?: string };
  start: (step: FullSyncStep) => void;
};

// As the API decides it: a step that ended without success, or was cut off with its run.
function retryable(step: FullSyncStep, run: SyncRun): boolean {
  if (!step.sync_type) return false;
  if (["FAILED", "TIMED_OUT", "DEFERRED", "PARTIAL"].includes(step.status)) return true;
  return !["QUEUED", "RUNNING"].includes(run.status) && ["PENDING", "RUNNING", "WAITING", "RETRYING"].includes(step.status);
}

function recordsLabel(records: FullSyncStep["records"]): string | null {
  if (!records) return null;
  const parts = [
    ...(records.acquired === null ? [] : [`${countLabel(records.acquired)} acquired`]),
    ...(records.processed === null ? [] : [`${countLabel(records.processed)} processed`]),
  ];
  return parts.length ? parts.join(", ") : null;
}

function StepRetryButton({ step, retry }: { step: FullSyncStep; retry: StepRetry }) {
  const { busy, blocked, error } = retry.state(step);
  return <>
    {" "}<button type="button" className="min-h-6 border px-2 font-semibold disabled:opacity-40" disabled={busy || blocked} aria-busy={busy} aria-label={`Retry ${step.label}`} onClick={() => retry.start(step)}>
      {busy ? "Starting…" : "Retry"}</button>
    {error && <span role="alert"> {error}</span>}
  </>;
}

function Step({ step, run, retry }: { step: FullSyncStep; run: SyncRun; retry?: StepRetry }) {
  const records = recordsLabel(step.records);
  return <li className="break-words">
    {step.label} · {(step.reason && FULL_SYNC_REASON_LABELS[step.reason]) || statusLabel(step.status, run)}
    {retry && step.started_at && <> · {formatTime(step.started_at)}{step.finished_at && <> to {formatTime(step.finished_at)}</>}</>}
    {step.duration_seconds !== null && <> · {seconds(step.duration_seconds)}</>}
    {step.attempts > 1 && <> · {step.attempts} attempts</>}
    {step.reused && <> · kept from the run this one retried</>}
    {records && <> · {records}</>}
    {step.detail && <> · {step.detail}</>}
    {step.next_retry_at && <> · next try {formatTime(step.next_retry_at)}</>}
    {step.status !== "SUCCEEDED" && step.last_succeeded_at && <> · last succeeded {formatTime(step.last_succeeded_at)}</>}
    {retry && retryable(step, run) && <StepRetryButton step={step} retry={retry} />}
  </li>;
}

/** The stages of a Full Sync, with each step's outcome, timing and reason for a delay.
    Stages overlap: a step starts as soon as what it needs has ended. */
export function FullSyncStages({ run, pipeline, retry }: { run: SyncRun; pipeline: FullSyncPipeline; retry?: StepRetry }) {
  const { ended, total } = fullSyncProgress(pipeline);
  return <div className="w-full py-2 text-xs">
    <p>{ended} of {total} steps done</p>
    <ol aria-label="Full sync stages" className="list-decimal space-y-2 py-2 pl-6 pr-2">
      {pipeline.stages.map((stage) => <li key={stage.name} aria-current={stage.status === "RUNNING" && run.status === "RUNNING" ? "step" : undefined}>
        <p><strong>{stage.label}</strong> · {statusLabel(stage.status, run)}
          {stage.started_at && <> · started {formatTime(stage.started_at)}</>}
          {stage.finished_at && <> · finished {formatTime(stage.finished_at)}</>}
        </p>
        {stage.steps.length > 0 && <ul className="list-disc pl-4">
          {stage.steps.map((step) => <Step key={step.name} step={step} run={run} retry={retry} />)}
        </ul>}
      </li>)}
    </ol>
  </div>;
}
