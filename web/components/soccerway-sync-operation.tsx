"use client";

import { useId, useState } from "react";
import type { useSyncAdminState } from "@/hooks/use-sync-admin";
import type { SyncRun } from "@/lib/contracts";
import { countLabel, formatTime, STATUS_LABELS } from "@/lib/sync-labels";

type Props = {
  sync: ReturnType<typeof useSyncAdminState>;
  type: "SOCCERWAY_LIVE" | "SOCCERWAY_BACKFILL";
  /** False where the page's operation log already stops and retries runs. */
  runControls?: boolean;
};

export function SoccerwaySyncOperation({ sync, type, runControls = true }: Props) {
  const live = type === "SOCCERWAY_LIVE";
  const title = live ? "Soccerway live scores" : "Soccerway fixtures and historical backfill";
  const button = live ? "Sync Soccerway Now" : "Acquire Soccerway Fixtures and Backfill";
  const description = useId();
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [full, setFull] = useState(false);
  const runs = sync.runs.filter((run) => run.sync_type === type);
  const lastSuccess = runs.find((run) => run.status === "SUCCEEDED");
  const latestManual = runs.find((run) => run.parameters.soccerway_manual === true);
  const active = sync.active.filter((run) => run.sync_type === type);
  const latestEnrichment = live ? undefined : runs.find((run) =>
    run.finished_at !== null && run.parameters.soccerway_manual !== true && run.soccerway_rich_details !== undefined);
  const showing = [...new Map(
    [...active, latestManual ?? lastSuccess, latestEnrichment].flatMap((run) => run ? [[run.run_id, run] as const] : []),
  ).values()];
  const invalid = !full && (Boolean(first && !last) || Boolean(first && first > last) || (!live && !last));
  const reason = sync.operation(type)?.reason;
  const blocked = sync.loading || sync.accessDenied || sync.laneBusy(type);
  return <article className="sync-action">
    <div>
      <h3 className="font-semibold">{title}</h3>
      <p id={description}>{live
        ? "Optional UTC dates filter the current live window. Leave dates blank to poll all live targets. Use historical backfill for older dates."
        : "Acquire every fixture Soccerway lists for the selected days (up to 7 days ahead), then recover results and post-match details. Select UTC dates or use Full History. A through date alone covers one day."}</p>
    </div>
    <form aria-label={title} aria-describedby={description} className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
      event.preventDefault();
      if (!blocked && !invalid) void sync.startSoccerway(type, full ? { full_history: true } :
        { ...(first ? { from_date: first } : {}), ...(last ? { date: last } : {}) });
    }}>
      {!live && <label className="flex items-center gap-2">
        <input type="checkbox" checked={full} onChange={(event) => setFull(event.target.checked)} />Full History
      </label>}
      <label>Soccerway from date (UTC)
        <input type="date" value={first} max={last || undefined} onChange={(event) => setFirst(event.target.value)} disabled={full} />
      </label>
      <label>Soccerway through date (UTC)
        <input type="date" value={last} min={first || undefined} required={!full && (!live || Boolean(first))} onChange={(event) => setLast(event.target.value)} disabled={full} />
      </label>
      <button type="submit" disabled={blocked || invalid} aria-busy={sync.submitting[type] !== undefined}>
        {sync.submitting[type] ? "Submitting…" : button}
      </button>
    </form>
    {reason && <p role="status">{reason}</p>}
    {sync.actionErrors[type] && <p role="alert">{sync.actionErrors[type]}</p>}
    <dl>
      {!live && <>
        <div><dt>Automatic Soccerway backfill</dt><dd>{sync.providerConfiguration.soccerway_automatic_backfill_enabled ? "Enabled" : "Disabled"}</dd></div>
        <div><dt>Manual Soccerway backfill</dt><dd>{sync.providerConfiguration.soccerway_manual_backfill_enabled === false ? "Disabled" : "Enabled"}</dd></div>
        <div><dt>Live score synchronization</dt><dd>{sync.providerConfiguration.soccerway_live_enabled === false ? "Disabled" : "Enabled"}</dd></div>
      </>}
      <div><dt>Last success</dt><dd>{formatTime(lastSuccess?.finished_at)}</dd></div>
    </dl>
    {showing.map((run) => {
      const queueNote = run.status === "QUEUED" ? (run.blocking_reason ?? reason ?? "Waiting for worker dispatch.") : undefined;
      const recoveryLabel = recoveryStatusLabel(run);
      const canRetry = ["FAILED", "CANCELLED"].includes(run.status) && !(run.sync_type === "SOCCERWAY_BACKFILL" && run.parameters.soccerway_manual !== true);
      return <div key={run.run_id}>
        <p role="status">{STATUS_LABELS[run.status]} · {scopeLabel(run)}
          {run.queue_position !== undefined && ` · Position ${run.queue_position}`}
          {typeof run.summary.current_phase === "string" && ` · ${run.summary.current_phase}`}
        </p>
        {queueNote && <p role="status">Blocking reason: {queueNote}</p>}
        {recoveryLabel && <p role="status">Recovery: {recoveryLabel}</p>}
        {run.error_message && <p role="alert">{run.error_message}</p>}
        <RunErrors run={run} />
        <RunTiming run={run} clock={sync.clock} />
        <RunCounts run={run} />
        {!live && <RichDetails run={run} />}
        {runControls && ["RUNNING", "QUEUED"].includes(run.status) && run.parameters.soccerway_manual === true &&
          <button type="button" disabled={sync.submitting[run.run_id] !== undefined} onClick={() => void sync.stop(run)}
            aria-label={`Stop ${title} (${scopeLabel(run)})`}>{sync.submitting[run.run_id] === "STOP" ? "Stopping…" : "Stop"}</button>}
        {runControls && canRetry && <button type="button"
          disabled={sync.loading || sync.retryBlocked(run)} onClick={() => void sync.retry(run)}
          aria-label={`Retry ${title} (${scopeLabel(run)})`}>{sync.submitting[run.run_id] === "RETRY" ? "Retrying…" : "Retry"}</button>}
        {runControls && sync.actionErrors[run.run_id] && <p role="alert">{sync.actionErrors[run.run_id]}</p>}
      </div>;
    })}
  </article>;
}

function scopeLabel(run: SyncRun): string {
  const last = run.requested_date;
  if (!last) return run.sync_type === "SOCCERWAY_LIVE" ? "Current live window" : "Full History";
  const first = run.parameters.from_date;
  return typeof first === "string" && first !== last ? `${first} to ${last} (UTC)` : `${last} (UTC)`;
}

function formatDuration(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds));
  if (whole < 60) return `${whole}s`;
  const mins = Math.floor(whole / 60);
  const secs = whole % 60;
  if (mins < 60) return secs === 0 ? `${mins}m` : `${mins}m ${secs}s`;
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  return remMins === 0 ? `${hours}h` : `${hours}h ${remMins}m`;
}

function recoveryStatusLabel(run: SyncRun): string | undefined {
  if (run.recovery_state === "AUTO_RESUMED" || run.parameters.resumed_after_shutdown === true) {
    return "Auto-resumed after interruption";
  }
  if (run.recovery_state === "MANUAL_RETRY" || typeof run.parameters.retry_of_run_id === "string") {
    return "Manual retry of previous run";
  }
  return undefined;
}

function RunTiming({ run, clock }: { run: SyncRun; clock: number }) {
  const nowMs = clock > 0 ? clock : null;
  const requestedMs = Date.parse(run.requested_at);
  const startedMs = run.started_at ? Date.parse(run.started_at) : null;
  const finishedMs = run.finished_at ? Date.parse(run.finished_at) : null;
  const queueSec = run.queue_duration_seconds ?? (
    startedMs !== null ? Math.max(0, (startedMs - requestedMs) / 1000)
      : finishedMs !== null ? Math.max(0, (finishedMs - requestedMs) / 1000)
        : nowMs !== null ? Math.max(0, (nowMs - requestedMs) / 1000) : undefined
  );
  const execSec = run.execution_duration_seconds ?? (
    startedMs === null ? undefined
      : finishedMs !== null ? Math.max(0, (finishedMs - startedMs) / 1000)
        : nowMs !== null ? Math.max(0, (nowMs - startedMs) / 1000) : undefined
  );
  if (queueSec === undefined && execSec === undefined) return null;
  return <dl>
    {queueSec !== undefined && <div><dt>Queue duration</dt><dd>{formatDuration(queueSec)}</dd></div>}
    {execSec !== undefined && <div><dt>Execution duration</dt><dd>{formatDuration(execSec)}</dd></div>}
  </dl>;
}

function RunCounts({ run }: { run: SyncRun }) {
  const { acquisition, corroboration, remaining_fixtures, targets, completed_targets, remaining_targets, ended, covered_fixtures, mapped_competitions, fixture_acquisition } = run.summary;
  const daily = typeof fixture_acquisition === "object" && fixture_acquisition !== null && "summary" in fixture_acquisition
    && typeof fixture_acquisition.summary === "object" && fixture_acquisition.summary !== null
    ? fixture_acquisition.summary as Record<string, unknown> : {};
  const fetched = typeof acquisition === "object" && acquisition !== null && "fetched" in acquisition ? acquisition.fetched : covered_fixtures;
  const mapped = typeof corroboration === "object" && corroboration !== null
    ? Object.values(corroboration).filter((row) => row && row.reason === "ALIGNED").length : mapped_competitions;
  const metrics = [
    ["Acquired fixtures", fetched], ["Mapped competitions", mapped],
    [run.sync_type === "SOCCERWAY_LIVE" ? "Live targets" : "Target competitions", targets],
    ["Completed competitions", completed_targets], ["Remaining competitions", remaining_targets],
    ["Results outstanding", remaining_fixtures],
    ["Fixtures admitted", daily.admitted], ["Fixtures mapped", daily.mapped], ["Fixtures held", daily.held],
  ] as const;
  if (!metrics.some(([, value]) => typeof value === "number") && typeof ended !== "string") return null;
  return <dl>
    {metrics.map(([label, value]) => typeof value === "number" && <div key={label}><dt>{label}</dt><dd>{countLabel(value)}</dd></div>)}
    {typeof ended === "string" && <div><dt>Outcome</dt><dd>{ended.replaceAll("_", " ").toLowerCase()}</dd></div>}
  </dl>;
}

function RunErrors({ run }: { run: SyncRun }) {
  const { errors } = run.summary;
  if (typeof errors !== "object" || errors === null) return null;
  const messages = [...new Set(Object.values(errors).filter((message): message is string => typeof message === "string"))];
  return messages.length > 0 && <details>
    <summary>Source errors ({messages.length})</summary>
    <ul>{messages.map((message) => <li key={message}>{message}</li>)}</ul>
  </details>;
}

const RESOURCE_LABELS = new Map([
  ["statistics", "Match statistics"], ["events", "Events"], ["lineups", "Lineups and formations"],
  ["summary", "Match summaries"], ["player_statistics", "Player statistics"],
]);

function RichDetails({ run }: { run: SyncRun }) {
  const rich = run.soccerway_rich_details;
  if (rich === undefined) return null;
  if (rich === null) return <p role="status">Enrichment summary unavailable.</p>;
  return <div className="grid gap-2">
    <dl>
      <div><dt>Enrichment requests</dt><dd>{countLabel(rich.requests)}</dd></div>
      <div><dt>Completed fixture checks</dt><dd>{countLabel(rich.fixtures_checked)}</dd></div>
      {Object.entries(rich.resources).map(([family, count]) => <div key={family}>
        <dt>{RESOURCE_LABELS.get(family) ?? family.replaceAll("_", " ")} published</dt><dd>{countLabel(count)}</dd>
      </div>)}
    </dl>
    <RichIssueList title="Enrichment failures" counts={rich.errors} />
    <RichIssueList title="Normalization findings" counts={rich.findings} />
  </div>;
}

function RichIssueList({ title, counts }: { title: string; counts: Record<string, number> }) {
  const issues = Object.entries(counts).filter(([, count]) => count > 0);
  if (!issues.length) return null;
  return <details>
    <summary className="cursor-pointer">{title} ({countLabel(issues.reduce((sum, [, count]) => sum + count, 0))})</summary>
    <ul className="wrap-anywhere">{issues.map(([reason, count]) => <li key={reason}>{reason} ({countLabel(count)})</li>)}</ul>
  </details>;
}
