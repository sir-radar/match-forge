"use client";

import { useId, useState } from "react";
import type { useSyncAdminState } from "@/hooks/use-sync-admin";
import type { SyncRun } from "@/lib/contracts";
import { countLabel, formatTime, STATUS_LABELS } from "@/lib/sync-labels";

type Props = {
  sync: ReturnType<typeof useSyncAdminState>;
  type: "SOCCERWAY_LIVE" | "SOCCERWAY_BACKFILL";
};

export function SoccerwaySyncOperation({ sync, type }: Props) {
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
    <dl><div><dt>Last success</dt><dd>{formatTime(lastSuccess?.finished_at)}</dd></div></dl>
    {showing.map((run) => <div key={run.run_id}>
      <p role="status">{STATUS_LABELS[run.status]} · {scopeLabel(run)}
        {run.queue_position !== undefined && ` · Position ${run.queue_position}`}
        {typeof run.summary.current_phase === "string" && ` · ${run.summary.current_phase}`}
      </p>
      {run.error_message && <p role="alert">{run.error_message}</p>}
      <RunErrors run={run} />
      <RunCounts run={run} />
      {!live && <RichDetails run={run} />}
      {["RUNNING", "QUEUED"].includes(run.status) && run.parameters.soccerway_manual === true &&
        <button type="button" disabled={sync.submitting[run.run_id] !== undefined} onClick={() => void sync.stop(run)}
          aria-label={`Stop ${title} (${scopeLabel(run)})`}>{sync.submitting[run.run_id] === "STOP" ? "Stopping…" : "Stop"}</button>}
      {["FAILED", "CANCELLED"].includes(run.status) && <button type="button"
        disabled={sync.loading || sync.retryBlocked(run)} onClick={() => void sync.retry(run)}
        aria-label={`Retry ${title} (${scopeLabel(run)})`}>{sync.submitting[run.run_id] === "RETRY" ? "Retrying…" : "Retry"}</button>}
      {sync.actionErrors[run.run_id] && <p role="alert">{sync.actionErrors[run.run_id]}</p>}
    </div>)}
  </article>;
}

function scopeLabel(run: SyncRun): string {
  const last = run.requested_date;
  if (!last) return run.sync_type === "SOCCERWAY_LIVE" ? "Current live window" : "Full History";
  const first = run.parameters.from_date;
  return typeof first === "string" && first !== last ? `${first} to ${last} (UTC)` : `${last} (UTC)`;
}

function RunCounts({ run }: { run: SyncRun }) {
  const { acquisition, corroboration, remaining_fixtures, targets, ended, covered_fixtures, mapped_competitions, fixture_acquisition } = run.summary;
  const daily = typeof fixture_acquisition === "object" && fixture_acquisition !== null && "summary" in fixture_acquisition
    && typeof fixture_acquisition.summary === "object" && fixture_acquisition.summary !== null
    ? fixture_acquisition.summary as Record<string, unknown> : {};
  const fetched = typeof acquisition === "object" && acquisition !== null && "fetched" in acquisition ? acquisition.fetched : covered_fixtures;
  const mapped = typeof corroboration === "object" && corroboration !== null
    ? Object.values(corroboration).filter((row) => row && row.reason === "ALIGNED").length : mapped_competitions;
  const metrics = [
    ["Acquired fixtures", fetched], ["Mapped competitions", mapped],
     [run.sync_type === "SOCCERWAY_LIVE" ? "Live targets" : "Target competitions", targets], ["Results outstanding", remaining_fixtures],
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
