import type { FullSyncPipeline, FullSyncStep, SyncRun } from "@/lib/contracts";
import { formatTime, fullSyncProgress, FULL_SYNC_STATUS_LABELS } from "@/lib/sync-labels";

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

function Step({ step, run }: { step: FullSyncStep; run: SyncRun }) {
  return <li className="break-words">
    {step.label} · {statusLabel(step.status, run)}
    {step.duration_seconds !== null && <> · {seconds(step.duration_seconds)}</>}
    {step.attempts > 1 && <> · {step.attempts} attempts</>}
    {step.reused && <> · kept from the run this one retried</>}
    {step.detail && <> · {step.detail}</>}
    {step.next_retry_at && <> · next try {formatTime(step.next_retry_at)}</>}
    {step.status !== "SUCCEEDED" && step.last_succeeded_at && <> · last succeeded {formatTime(step.last_succeeded_at)}</>}
  </li>;
}

/** The stages of a Full Sync, with each step's outcome, timing and reason for a delay.
    Stages overlap: a step starts as soon as what it needs has ended. */
export function FullSyncStages({ run, pipeline }: { run: SyncRun; pipeline: FullSyncPipeline }) {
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
          {stage.steps.map((step) => <Step key={step.name} step={step} run={run} />)}
        </ul>}
      </li>)}
    </ol>
  </div>;
}
