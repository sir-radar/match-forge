"use client";

import { useId, useState } from "react";
import type { useSyncAdminState } from "@/hooks/use-sync-admin";
import type { SyncRun } from "@/lib/contracts";
import { formatTime, STATUS_LABELS } from "@/lib/sync-labels";

type Props = {
  sync: ReturnType<typeof useSyncAdminState>;
  type: "SOCCERVITAL_SYNC" | "SOCCERVITAL_LIVE";
  /** False where the page's operation log already stops and retries runs. */
  runControls?: boolean;
};

const MODES = [
  { value: "all", label: "All capabilities (fixtures, results, events)" },
  { value: "fixtures", label: "Fixtures and schedules" },
  { value: "results", label: "Match results" },
  { value: "events", label: "Timed match events" },
] as const;

export function SoccerVitalSyncOperation({ sync, type, runControls = true }: Props) {
  const live = type === "SOCCERVITAL_LIVE";
  const title = live ? "SoccerVital live scores" : "SoccerVital fixtures, results, and events";
  const button = live ? "Sync SoccerVital Live Now" : "Sync SoccerVital Now";
  const description = useId();
  const [mode, setMode] = useState<"all" | "fixtures" | "results" | "events">("all");
  const [fromDate, setFromDate] = useState("");
  const [throughDate, setThroughDate] = useState("");
  const [detailsLimit, setDetailsLimit] = useState(10);

  const runs = sync.runs.filter((run) => run.sync_type === type);
  const lastSuccess = runs.find((run) => run.status === "SUCCEEDED");
  const latestRun = runs[0];
  const active = sync.active.filter((run) => run.sync_type === type);
  const showing = [...new Map(
    [...active, latestRun, lastSuccess].flatMap((run) => (run ? [[run.run_id, run] as const] : [])),
  ).values()];

  const invalid = !live && Boolean(fromDate && (!throughDate || fromDate > throughDate));
  const reason = sync.operation(type)?.reason;
  const disabledByConfig = sync.providerConfiguration.soccervital_enabled === false;
  const blocked = sync.loading || sync.accessDenied || sync.laneBusy(type) || disabledByConfig;

  return <article className="sync-action">
    <div>
      <h3 className="font-semibold">{title}</h3>
      <p id={description}>{live
        ? "Poll SoccerVital live scores (/livescores/live + /scoresgo) and live timed events."
        : "Acquire SoccerVital fixtures, match results, and timed events (-30 to +2 days UTC). Leave dates blank for yesterday through tomorrow."}</p>
    </div>
    <form aria-label={title} aria-describedby={description} className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
      event.preventDefault();
      if (blocked || invalid) return;
      const body: Record<string, string | number | boolean> = live
        ? { details_limit: detailsLimit }
        : {
            mode,
            details_limit: detailsLimit,
            ...(fromDate ? { from_date: fromDate } : {}),
            ...(throughDate ? { date: throughDate } : {}),
          };
      void sync.startSoccerVital(type, body);
    }}>
      {!live && <>
        <label>Sync mode
          <select value={mode} onChange={(event) => setMode(event.target.value as typeof mode)}>
            {MODES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
          </select>
        </label>
        <label>SoccerVital from date (UTC)
          <input type="date" value={fromDate} max={throughDate || undefined} onChange={(event) => setFromDate(event.target.value)} />
        </label>
        <label>SoccerVital through date (UTC)
          <input type="date" value={throughDate} min={fromDate || undefined} required={Boolean(fromDate)} onChange={(event) => setThroughDate(event.target.value)} />
        </label>
      </>}
      <label>Details limit
        <input type="number" min={0} max={100} value={detailsLimit} onChange={(event) => setDetailsLimit(Math.max(0, Math.min(100, Number(event.target.value) || 0)))} />
      </label>
      <button type="submit" disabled={blocked || invalid} aria-busy={sync.submitting[type] !== undefined}>
        {sync.submitting[type] ? "Submitting…" : button}
      </button>
    </form>
    {reason && <p role="status">{reason}</p>}
    {sync.actionErrors[type] && <p role="alert">{sync.actionErrors[type]}</p>}
    <dl>
      <div><dt>SoccerVital provider</dt><dd>{sync.providerConfiguration.soccervital_enabled === false ? "Disabled" : "Enabled"}</dd></div>
      <div><dt>Scheduled live polling</dt><dd>{sync.providerConfiguration.soccervital_live_enabled ? "Enabled" : "Disabled"}</dd></div>
      <div><dt>Last success</dt><dd>{formatTime(lastSuccess?.finished_at)}</dd></div>
    </dl>
    {showing.map((run) => {
      const canRetry = ["FAILED", "CANCELLED"].includes(run.status);
      return <div key={run.run_id}>
        <p role="status">{STATUS_LABELS[run.status]} · {scopeLabel(run)}
          {run.queue_position !== undefined && ` · Position ${run.queue_position}`}
        </p>
        {run.error_message && <p role="alert">{run.error_message}</p>}
        {runControls && ["RUNNING", "QUEUED"].includes(run.status) &&
          <button type="button" disabled={sync.submitting[run.run_id] !== undefined} onClick={() => void sync.stop(run)}
            aria-label={`Stop ${title}`}>{sync.submitting[run.run_id] === "STOP" ? "Stopping…" : "Stop"}</button>}
        {runControls && canRetry && <button type="button"
          disabled={sync.loading || sync.retryBlocked(run)} onClick={() => void sync.retry(run)}
          aria-label={`Retry ${title}`}>{sync.submitting[run.run_id] === "RETRY" ? "Retrying…" : "Retry"}</button>}
        {runControls && sync.actionErrors[run.run_id] && <p role="alert">{sync.actionErrors[run.run_id]}</p>}
      </div>;
    })}
  </article>;
}

function scopeLabel(run: SyncRun): string {
  const last = run.requested_date;
  if (!last) return run.sync_type === "SOCCERVITAL_LIVE" ? "Current live window" : "Default window";
  const first = run.parameters.from_date;
  return typeof first === "string" && first !== last ? `${first} to ${last} (UTC)` : `${last} (UTC)`;
}
