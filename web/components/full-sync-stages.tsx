import type { FullSyncPipeline, SyncRun } from "@/lib/contracts";
import { formatTime, FULL_SYNC_STATUS_LABELS } from "@/lib/sync-labels";

function seconds(value: number): string {
  return value < 120 ? `${Math.round(value)}s` : `${Math.round(value / 60)} min`;
}

/** A stage or step still marked running after its run ended was cut off with it. */
function statusLabel(status: string, run: SyncRun): string {
  if (status === "RUNNING" && run.status !== "RUNNING") return "Interrupted";
  return FULL_SYNC_STATUS_LABELS[status] ?? status.replaceAll("_", " ").toLowerCase();
}

/** The ordered stages of a Full Sync, with each provider's outcome and timing. */
export function FullSyncStages({ run, pipeline }: { run: SyncRun; pipeline: FullSyncPipeline }) {
  return <ol aria-label="Full sync stages" className="w-full list-decimal space-y-2 py-2 pl-6 pr-2 text-xs">
    {pipeline.stages.map((stage) => <li key={stage.name} aria-current={stage.status === "RUNNING" && run.status === "RUNNING" ? "step" : undefined}>
      <p><strong>{stage.label}</strong> · {statusLabel(stage.status, run)}
        {stage.started_at && <> · started {formatTime(stage.started_at)}</>}
        {stage.finished_at && <> · finished {formatTime(stage.finished_at)}</>}
      </p>
      {stage.steps.length > 0 && <ul className="list-disc pl-4">
        {stage.steps.map((step) => <li key={step.name} className="break-words">
          {step.label} · {statusLabel(step.status, run)}
          {step.duration_seconds !== null && <> · {seconds(step.duration_seconds)}</>}
          {step.reused && <> · kept from the run this one retried</>}
          {step.detail && <> · {step.detail}</>}
        </li>)}
      </ul>}
    </li>)}
  </ol>;
}
