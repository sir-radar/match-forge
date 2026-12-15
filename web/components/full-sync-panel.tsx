"use client";

import { FullSyncStages } from "@/components/full-sync-stages";
import { Metric } from "@/components/sync-metric";
import type { FullSyncSchedule, FullSyncStep, SyncRun } from "@/lib/contracts";
import { durationLabel, formatTime, FULL_SYNC_STATUS_LABELS, STATUS_LABELS } from "@/lib/sync-labels";

// One Full Sync reads every enabled provider. The same run starts daily on its
// schedule and from the button here; single providers are retried from their step.

type Props = {
  latest?: SyncRun; schedule?: FullSyncSchedule; now: number | null; blockedReason?: string; busy: boolean; loading: boolean;
  error?: string; stopping: boolean; retryBlocked: boolean;
  stepState: (step: FullSyncStep) => { busy: boolean; blocked: boolean; error?: string };
  onStart: () => void; onStop: (run: SyncRun) => void; onRetry: (run: SyncRun) => void; onRetryStep: (run: SyncRun, step: FullSyncStep) => void;
};

const button = "min-h-9 border px-4 font-semibold disabled:opacity-40";

export function FullSyncPanel({ latest, schedule, now, blockedReason, busy, loading, error, stopping, retryBlocked, stepState, onStart, onStop, onRetry, onRetryStep }: Props) {
  const active = latest !== undefined && ["QUEUED", "RUNNING"].includes(latest.status);
  const complete = latest?.full_sync?.outcome === "SUCCEEDED";
  return <section className="coverage-panel" aria-labelledby="full-sync-title">
    <header><h2 id="full-sync-title">Full Sync</h2><span>Next scheduled run: {nextRun(schedule)}</span></header>
    {error && <div className="sync-error" role="alert"><strong>Full Sync request failed</strong><span>{error}</span></div>}
    <dl className="lg:grid-cols-4!">
      <Metric term="Latest run" value={latest ? outcome(latest) : "Never run"} />
      <Metric term="Started by" value={latest ? origin(latest) : "—"} />
      <Metric term="Started" value={formatTime(latest?.started_at)} detail={latest?.finished_at ? `Finished ${formatTime(latest.finished_at)}` : undefined} />
      <Metric term="Duration" value={!latest || (active && now === null) ? "—" : durationLabel(latest, now ?? 0)} />
    </dl>
    <div className="sync-controls flex-wrap">
      <button type="button" className="min-h-9 bg-mf-primary px-4 font-extrabold text-mf-on-primary disabled:opacity-40" disabled={loading || busy || blockedReason !== undefined} aria-busy={busy} onClick={onStart}>{busy ? "Starting…" : "Run Full Sync"}</button>
      {latest && active && <button type="button" className={button} disabled={stopping} onClick={() => onStop(latest)}>{stopping ? "Stopping…" : "Stop Full Sync"}</button>}
      {latest && !active && !complete && <button type="button" className={button} disabled={loading || retryBlocked} onClick={() => onRetry(latest)}>Retry what did not succeed</button>}
      <p className="text-sm">{!active && blockedReason ? blockedReason : "Reads every enabled provider, then refreshes predictions. Dates come from Advanced operations."}</p>
    </div>
    {latest?.full_sync ? <details className="px-3 pb-3" open><summary className="cursor-pointer font-semibold">Providers</summary>
      <FullSyncStages run={latest} pipeline={latest.full_sync} retry={{ state: stepState, start: (step) => onRetryStep(latest, step) }} />
    </details> : latest?.error_message && <p className="px-3 pb-3">{latest.error_message}</p>}
  </section>;
}

function outcome(run: SyncRun): string {
  const recorded = run.full_sync?.outcome;
  if (["QUEUED", "RUNNING", "CANCELLED"].includes(run.status) || !recorded || recorded === "RUNNING") return STATUS_LABELS[run.status];
  return FULL_SYNC_STATUS_LABELS[recorded] ?? STATUS_LABELS[run.status];
}

function origin(run: SyncRun): string {
  const started = run.parameters.initiator === "FULL_SYNC_SCHEDULE" ? "Daily schedule" : "Manual";
  if (run.parameters.resumed_after_shutdown === true) return `${started} (resumed after a restart)`;
  return run.parameters.retry_of_run_id ? `${started} (retry)` : started;
}

function nextRun(schedule: FullSyncSchedule | undefined): string {
  if (!schedule) return "unknown";
  if (!schedule.enabled || !schedule.next_run_at) return "off";
  // Always the schedule's own zone, whatever zone the rest of the page uses.
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: schedule.timezone, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
    .formatToParts(new Date(schedule.next_run_at));
  const part = (type: string) => parts.find((item) => item.type === type)?.value ?? "";
  return `${part("day")} ${part("month")}, ${part("hour")}:${part("minute")} ${schedule.timezone.split("/").at(-1)} time`;
}
