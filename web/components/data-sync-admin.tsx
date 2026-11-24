"use client";

import Link from "next/link";
import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { api } from "@/lib/api";
import type { HistoricalCoverage, ProviderConfiguration, SettlementPreview, SyncOperationCounts, SyncRun, SyncRunHistory, SyncRunsResponse, SyncType } from "@/lib/contracts";
import { SoccerwaySyncOperation } from "@/components/soccerway-sync-operation";
import { LiveUpdateStatus } from "@/components/live-update-status";
import { ResultRecoveryPanel } from "@/components/result-recovery-panel";
import { SettlementPanel } from "@/components/settlement-panel";
import { SyncAuditLog, type AuditFilters } from "@/components/sync-audit-log";
import { useSyncAdminState, type CoverageState, type HistoryProvider, type SyncFilters as Filters } from "@/hooks/use-sync-admin";
import { countLabel, formatTime, plural, runLabel, syncTypeLabel } from "@/lib/sync-labels";

// Data Sync is the everyday operations page: are automatic updates working, are
// results arriving, what needs attention and what to do next. Provider
// diagnostics and manual provider fetches live on Live Sync.

type Action = {
  type: SyncType; title: string; description: string; button: string;
  start: (body: Record<string, string>) => Promise<SyncRun>; historyProvider?: HistoryProvider;
};

// Bulk and maintenance operations stay available but collapsed.
const ADVANCED_ACTIONS: Action[] = [
  { type: "ALL_DATA", title: "Full data sync", description: "Fixtures and scores, configured providers, historical sources, forecast refresh and external predictions.", button: "Run full sync", start: api.startAllDataSync },
  { type: "MVP_SYNC", title: "API-Football fixtures", description: "Backfill the selected fixture range, update scores, then refresh history and standings.", button: "Sync API-Football", start: api.startMvpSync },
  { type: "FORECAST_REFRESH", title: "Forecast refresh", description: "Generate missing forecasts from stored history.", button: "Refresh forecasts", start: api.startForecastRefresh },
  { type: "EXTERNAL_PREDICTIONS", title: "External prediction collection", description: "Collect predictions from enabled public sources.", button: "Collect predictions", start: api.startExternalPredictionsSync },
  { type: "OPENFOOTBALL", title: "OpenFootball history", description: "Import completed seasons from football.json.", button: "Sync OpenFootball", start: api.startOpenFootballSync },
  { type: "FOOTBALL_DATA_UK", title: "Football-Data.co.uk history", description: "Import completed results from published archives.", button: "Sync Football-Data.co.uk", start: api.startFootballDataUKSync },
  { type: "HISTORY_BACKFILL", title: "All historical sources", description: "Import bulk archives and resume provider league and season jobs.", button: "Run historical backfill", start: api.startHistoryBackfill },
  { type: "HISTORY_BACKFILL", historyProvider: "fotmob", title: "FotMob history", description: "Resume importing completed matches for mapped competitions.", button: "Acquire FotMob history", start: api.startHistoryBackfill },
  { type: "HISTORY_BACKFILL", historyProvider: "pitchapi", title: "PitchAPI history", description: "Resume importing completed matches by season.", button: "Acquire PitchAPI history", start: api.startHistoryBackfill },
];

const AUDIT_TYPES: SyncType[] = ["FOTMOB_SYNC", "PITCHAPI_SYNC", "SOCCERWAY_LIVE", "SOCCERWAY_BACKFILL", "MVP_SYNC", "RESULT_RECOVERY", "EXTERNAL_PREDICTION_SETTLEMENT", "PUBLIC_REPORTS", "FORECAST_REFRESH", "EXTERNAL_PREDICTIONS", "HISTORY_BACKFILL", "ALL_DATA", "OPENFOOTBALL", "FOOTBALL_DATA_UK", "RIVALRY_MAINTENANCE", "OFFICIAL_SOURCES", "STORAGE_LIFECYCLE"];
const LIVE_TYPES: SyncType[] = ["FOTMOB_SYNC", "PITCHAPI_SYNC", "SOCCERWAY_LIVE"];

type Props = { initialDate: string; initial?: SyncRunsResponse; initialHistory?: SyncRunHistory; initialAudit?: AuditFilters; initialSettlement?: SettlementPreview };

export function DataSyncAdmin({ initialDate, initial, initialHistory, initialAudit, initialSettlement }: Props) {
  const state = useSyncAdminState(initialDate, initial);
  const { accessDenied, active, clock, coverage, coverageState, error, filters, actionErrors, blockedReason, laneBusy, loading, operations, providerConfiguration, recover, retry, runs, setFilters, settle, start, stop, submitting, reload } = state;
  const [waiting, setWaiting] = useState<SettlementPreview | null>(null);
  const now = useMinuteClock(clock);
  const settlement = runs.find((run) => run.sync_type === "EXTERNAL_PREDICTION_SETTLEMENT");
  const recovery = runs.find((run) => run.sync_type === "RESULT_RECOVERY" && !["QUEUED", "RUNNING"].includes(run.status));
  const revision = runs.filter((run) => run.status === "QUEUED" || run.status === "RUNNING").length + runs.length;
  const settlementBlocked = loading ? "Checking sync status…"
    : error !== null ? "Sync status is unavailable. Use Retry status before settling."
    : blockedReason("EXTERNAL_PREDICTION_SETTLEMENT");

  return <div className="page sync-admin">
    <header className="page-heading"><div>
      <h1>Data Sync</h1>
      <p>{headline(runs, providerConfiguration, now)}</p>
      {!loading && <LiveUpdateStatus available={state.checkpoint !== null} onRefresh={() => void reload()} />}
    </div></header>
    {error && <div className="sync-error" role="alert"><strong>Sync status unavailable</strong><span>{error}</span><button type="button" onClick={() => void reload()}>Retry status</button></div>}
    {Object.entries(actionErrors).filter(([key, message]) => message && key !== "SOCCERWAY_BACKFILL" && !runs.some((run) => run.run_id === key && run.sync_type === "SOCCERWAY_BACKFILL")).map(([key, message]) => <div key={key} className="sync-error" role="alert">
      <strong>{syncTypeLabel(key as SyncType) ?? "Sync"} request failed</strong><span>{message}</span></div>)}
    <Overview runs={runs} coverage={coverage} operations={operations} configuration={providerConfiguration} recovery={recovery} />
    <Attention runs={runs} coverage={coverage} operations={operations} recovery={recovery} waiting={waiting} now={now} />
    {active.filter((run) => run.sync_type !== "SOCCERWAY_BACKFILL").map((run) => <div key={run.run_id} className="sync-status" role="status" aria-live="polite">
      <strong>{run.status === "QUEUED" ? "Queued" : "Running"}</strong><span>{runLabel(run)}</span>
      {typeof run.summary.current_phase === "string" && <span>{run.summary.current_phase}</span>}
      <button type="button" onClick={() => void stop(run)} disabled={submitting[run.run_id] !== undefined} aria-label={`Stop ${runLabel(run)}`}>
        {submitting[run.run_id] === "STOP" ? "Stopping…" : "Stop"}
      </button>
    </div>)}
    <div className="grid gap-[14px] lg:grid-cols-2">
      <ResultRecoveryPanel date={filters.date} latest={recovery} disabled={loading || laneBusy("RESULT_RECOVERY")} onStart={(selection) => void recover(selection)} />
      {!accessDenied && <SettlementPanel run={settlement} disabledReason={settlementBlocked} onSettle={settle} revision={settlement ? Date.parse(settlement.finished_at ?? settlement.requested_at) : 0} onPreview={setWaiting} initialPreview={initialSettlement} />}
    </div>
    <nav className="coverage-panel flex flex-wrap items-center justify-between gap-3 p-3" aria-label="Official sources">
      <span>Official publishers: add or discover sources, admit them and schedule acquisition.</span>
      <Link className="font-semibold underline" prefetch={false} href="/admin/data-sync/official-sources">Official Sources</Link>
    </nav>
    <nav className="coverage-panel flex flex-wrap items-center justify-between gap-3 p-3" aria-label="Detailed diagnostics">
      <span>Provider activity, request budgets and fetch history are on Live Sync.</span>
      <Link className="font-semibold underline" href="/admin/live-sync">View Live Sync</Link>
    </nav>
    <SyncAuditLog title="Recent operations" initial={initialHistory} initialFilters={initialAudit} typeOptions={AUDIT_TYPES} revision={revision}
      onRetry={async (run) => { await retry(run); }} retryBlocked={(run) => loading || state.retryBlocked(run)} />
    <AdvancedOperations filters={filters} setFilters={setFilters} configuration={providerConfiguration} coverage={coverage} coverageState={coverageState} loading={loading}
      busy={(action) => submitting[action.type] === (action.historyProvider ?? action.type)}
      blocked={(action) => loading || laneBusy(action.type) || (action.historyProvider !== undefined && !providerConfiguration[`${action.historyProvider}_enabled`])}
      onStart={(action) => void start(action.type, action.start, action.historyProvider)} runs={runs}
      blockedReason={(action) => blockedReason(action.type)} soccerway={<SoccerwaySyncOperation sync={state} type="SOCCERWAY_BACKFILL" />} />
  </div>;
}

// A render-only clock for "minutes ago" text; it never requests data. It is null
// during server rendering and hydration so both render the same markup.
function useMinuteClock(tick: number): number | null {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    queueMicrotask(() => setNow(Date.now()));
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, [tick]);
  return now;
}

function lastSuccess(runs: SyncRun[], types: SyncType[]): SyncRun | undefined {
  return runs.find((run) => types.includes(run.sync_type) && run.status === "SUCCEEDED");
}

function headline(runs: SyncRun[], configuration: ProviderConfiguration, now: number | null): string {
  if (configuration.operational_sync_interval === "0s") return "Automatic updates are off. Use Live Sync or the advanced operations to fetch data manually.";
  const last = lastSuccess(runs, LIVE_TYPES);
  if (!last?.finished_at) return "Automatic updates are on, but no recent successful update is recorded.";
  if (now === null) return `Automatic updates are running. Last successful update ${formatTime(last.finished_at)}.`;
  const minutes = Math.max(0, Math.round((now - Date.parse(last.finished_at)) / 60_000));
  return `Automatic updates are running. Last successful update ${minutes <= 1 ? "a minute ago" : `${minutes} minutes ago`}.`;
}

type OverviewProps = { runs: SyncRun[]; coverage: HistoricalCoverage | null; operations: SyncOperationCounts | null; configuration: ProviderConfiguration; recovery?: SyncRun };

function Overview({ runs, coverage, operations, configuration, recovery }: OverviewProps) {
  const overdue = typeof recovery?.summary.overdue === "number" ? recovery.summary.overdue : null;
  return <section className="coverage-panel" aria-label="Operational overview"><dl className="lg:grid-cols-4!">
    <Metric term="Automatic updates" value={configuration.operational_sync_interval === "0s" ? "Off" : `Every ${configuration.operational_sync_interval}`} detail={`Last success ${formatTime(lastSuccess(runs, LIVE_TYPES)?.finished_at)}`} />
    <Metric term="Live matches without a score" value={coverage ? countLabel(coverage.missing_live_scores) : "Unknown"} detail="In-play fixtures with no verified score" />
    <Metric term="Results awaiting recovery" value={countLabel(overdue)} detail={recovery ? `Checked ${formatTime(recovery.finished_at)}` : "No recovery run loaded"} />
    <Metric term="Operations in the last 24 hours" value={operations ? `${countLabel(operations.succeeded)} succeeded · ${countLabel(operations.failed)} failed` : "Unknown"}
      detail={operations ? `${countLabel(operations.cancelled)} cancelled · ${countLabel(operations.queued + operations.running)} queued or running` : "Counts are unavailable"} />
  </dl></section>;
}

type AttentionItem = { key: string; text: string; href: string; action: string };

type AttentionProps = { runs: SyncRun[]; coverage: HistoricalCoverage | null; operations: SyncOperationCounts | null; recovery?: SyncRun; waiting: SettlementPreview | null; now: number | null };

function Attention({ runs, coverage, operations, recovery, waiting, now }: AttentionProps) {
  const items: AttentionItem[] = [];
  const overdue = typeof recovery?.summary.overdue === "number" ? recovery.summary.overdue : 0;
  if (overdue > 0) items.push({ key: "results", text: `Check results for ${plural(overdue, "overdue fixture")}.`, href: "#result-recovery-title", action: "Retry unresolved results" });
  const live = lastSuccess(runs, LIVE_TYPES);
  if (live?.finished_at && now !== null && now - Date.parse(live.finished_at) > 15 * 60_000) items.push({ key: "delayed", text: "Live updates have not succeeded in the last 15 minutes.", href: "/admin/live-sync", action: "Check Live Sync" });
  const review = (coverage?.identity_conflicts ?? 0) + (coverage?.source_conflicts ?? 0);
  if (review > 0) items.push({ key: "identity", text: `${review.toLocaleString("en-GB")} identity or result conflicts need review.`, href: "/admin/resolution", action: "Open Resolution Center" });
  const failed = operations?.failed ?? 0;
  if (failed > 0) items.push({ key: "failed", text: `${plural(failed, "operation")} failed in the last 24 hours.`, href: "#audit-log-title", action: "Review and retry" });
  if (waiting && waiting.eligible > 0) items.push({ key: "settlement", text: `${plural(waiting.eligible, "prediction")} ${waiting.eligible === 1 ? "is" : "are"} ready to settle.`, href: "#settlement-title", action: "Settle predictions" });
  return <section className="coverage-panel" aria-labelledby="attention-title">
    <header><h2 id="attention-title">Needs attention</h2></header>
    {items.length === 0 ? <p className="p-3">Nothing needs attention right now.</p>
      : <ul className="grid gap-px">{items.map((item) => <li key={item.key} className="flex flex-wrap items-center justify-between gap-3 bg-[var(--lowest)] p-3">
        <span>{item.text}</span><a className="font-semibold underline" href={item.href}>{item.action}</a>
      </li>)}</ul>}
  </section>;
}

type AdvancedProps = {
  filters: Filters; setFilters: Dispatch<SetStateAction<Filters>>; configuration: ProviderConfiguration; coverage: HistoricalCoverage | null; coverageState: CoverageState; loading: boolean; runs: SyncRun[];
  soccerway: React.ReactNode; blockedReason: (action: Action) => string | undefined;
  busy: (action: Action) => boolean; blocked: (action: Action) => boolean; onStart: (action: Action) => void;
};

function AdvancedOperations({ filters, setFilters, configuration, coverage, coverageState, loading, runs, busy, blocked, blockedReason, onStart, soccerway }: AdvancedProps) {
  return <details className="coverage-panel">
    <summary className="cursor-pointer p-3 font-semibold">Advanced operations</summary>
    <p className="px-3 pb-2 text-sm">Bulk synchronization, history acquisition and forecast maintenance. Routine updates run automatically.</p>
    <div className="sync-controls flex-wrap">
      <label>Through date<input type="date" value={filters.date} onChange={(event) => setFilters({ ...filters, date: event.target.value })} /></label>
      <label>From date<input type="date" max={filters.date} value={filters.from_date} onChange={(event) => setFilters({ ...filters, from_date: event.target.value })} /></label>
      <label>Season<input value={filters.season} onChange={(event) => setFilters({ ...filters, season: event.target.value })} placeholder="All seasons" /></label>
      <label>Competition<input value={filters.competition} onChange={(event) => setFilters({ ...filters, competition: event.target.value })} placeholder="All competitions" /></label>
      <label>Country<input value={filters.country} onChange={(event) => setFilters({ ...filters, country: event.target.value })} placeholder="All countries" /></label>
    </div>
    <div className="sync-actions">{ADVANCED_ACTIONS.map((action) => {
      const latest = runs.find((run) => run.status === "SUCCEEDED" && run.sync_type === action.type && run.parameters.provider === action.historyProvider && run.parameters.scheduled_history !== true);
      return <article key={action.historyProvider ?? action.type} className="sync-action">
        <div><h3 className="font-semibold">{action.title}</h3><p>{action.description}</p></div>
        <dl><Metric term="Last success" value={formatTime(latest?.finished_at)} /></dl>
        {blockedReason(action) && <p>{blockedReason(action)}</p>}
        <button type="button" disabled={blocked(action)} aria-busy={busy(action)} onClick={() => onStart(action)}>{busy(action) ? "Starting…" : action.button}</button>
      </article>;
    })}{soccerway}</div>
    <TechnicalCoverage coverage={coverage} state={coverageState} configuration={configuration} loading={loading} />
  </details>;
}

type CoverageProps = { coverage: HistoricalCoverage | null; state: CoverageState; configuration: ProviderConfiguration; loading: boolean };

function TechnicalCoverage({ coverage, state, configuration, loading }: CoverageProps) {
  if (loading) return <p className="p-3">Loading coverage…</p>;
  if (!coverage) return <p className="p-3" role="status">{state.status === "COMPUTING" ? "Coverage is being calculated. It appears with the next status update." : "Coverage is unavailable."}</p>;
  const schedule = configuration.history_sync_enabled === undefined ? "Unknown" : configuration.history_sync_enabled ? `Every ${configuration.history_sync_interval ?? "unknown interval"}` : "Off";
  const metrics: [string, number | string | undefined][] = [
    ["Historical matches", coverage.historical_matches], ["Competitions with history", coverage.competitions_with_history],
    ["Teams with at least 10 matches", coverage.teams_with_10_matches], ["Teams below 10", coverage.teams_below_10_matches],
    ["Scheduled fixtures", coverage.scheduled_fixtures], ["Forecasts available", coverage.forecast_available],
    ["Not enough history", coverage.not_enough_history], ["Forecast refresh pending", coverage.forecast_refresh_pending],
    ["Forecast refresh complete", coverage.forecast_refresh_complete], ["Mapping failures", coverage.mapping_failures],
    ["Source conflicts", coverage.source_conflicts], ["Eligible / excluded history", `${countLabel(coverage.eligible_history)} / ${countLabel(coverage.excluded_history)}`],
    ["Verified provider matches", coverage.verified_provider_matches], ["Provisional fixtures", coverage.provisional_fixtures],
    ["Quarantined identity rows", coverage.identity_conflicts], ["FotMob / PitchAPI history", `${countLabel(coverage.fotmob_history)} / ${countLabel(coverage.pitchapi_history)}`],
    ["Automatic history schedule", schedule],
  ];
  return <details className="p-3"><summary className="cursor-pointer font-semibold">Historical coverage</summary>
    <p className="py-2 text-sm">Provisional, duplicate, quarantined and not-yet-known history does not count towards the ten-match forecast requirement.
      {state.computedAt && ` Calculated ${formatTime(state.computedAt)}${state.status === "REFRESHING" ? "; a newer calculation is running" : ""}.`}</p>
    <dl>{metrics.filter(([, value]) => value !== undefined).map(([term, value]) => <Metric key={term} term={term} value={typeof value === "number" ? countLabel(value) : String(value)} />)}</dl>
  </details>;
}

function Metric({ term, value, detail }: { term: string; value: string; detail?: string }) {
  return <div><dt>{term}</dt><dd>{value}</dd>{detail && <dd className="text-xs text-[var(--muted)]">{detail}</dd>}</div>;
}
