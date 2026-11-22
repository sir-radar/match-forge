"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import type { CoverageStatus, HistoricalCoverage, ProductEvent, ProviderConfiguration, SettlementScope, SyncOperationCounts, SyncRun, SyncRunsResponse, SyncType } from "@/lib/contracts";

export type HistoryProvider = "fotmob" | "pitchapi";
export type SyncFilters = { date: string; from_date: string; season: string; competition: string; country: string };
// Mirrors football.sync_run_lanes (the database enforces it). Syncs conflict only
// when their lanes overlap; the first lane keys a sync's errors and submissions.
const LANES: Partial<Record<SyncType, string[]>> = {
  FOTMOB_SYNC: ["LIVE_FOTMOB"], PITCHAPI_SYNC: ["LIVE_PITCHAPI"],
  CONTEXT_REPORTS: ["PUBLIC_REPORTS"], PUBLIC_REPORTS: ["PUBLIC_REPORTS"],
  RESULT_RECOVERY: ["RESULT_RECOVERY"], FORECAST_REFRESH: ["FORECASTS"], RIVALRY_MAINTENANCE: ["RIVALRIES"],
  EXTERNAL_PREDICTIONS: ["EXTERNAL_PREDICTIONS"], EXTERNAL_PREDICTION_SETTLEMENT: ["EXTERNAL_PREDICTIONS"],
  HISTORY_BACKFILL: ["BULK"], MVP_SYNC: ["BULK", "FORECASTS"], OPENFOOTBALL: ["BULK", "FORECASTS"],
  FOOTBALL_DATA_UK: ["BULK", "FORECASTS"], ALL_DATA: ["BULK", "EXTERNAL_PREDICTIONS", "FORECASTS"],
};
export function syncLanes(type: SyncType, source?: unknown, parameters?: Record<string, unknown>): string[] {
  if (type === "EXTERNAL_PREDICTIONS" && typeof source === "string" && source) return [`EXTERNAL_SOURCE:${source}`];
  if (type === "OFFICIAL_SOURCES") {
    const scope = parameters?.official_scope, operation = parameters?.source_operation;
    return [typeof scope === "string" && scope ? `OFFICIAL_SOURCE:${String(source)}/${scope}` : `OFFICIAL_SOURCES:${typeof operation === "string" && operation ? operation : "catalog"}`];
  }
  return LANES[type] ?? ["BULK", "EXTERNAL_PREDICTIONS", "FORECASTS", "RESULT_RECOVERY"];
}
export function syncLane(type: SyncType, source?: unknown, parameters?: Record<string, unknown>): string { return syncLanes(type, source, parameters)[0]; }
function lanesOverlap(run: SyncRun, lanes: string[]): boolean {
  return syncLanes(run.sync_type, run.parameters.source, run.parameters).some((lane) => lanes.includes(lane));
}
const LANE_LABELS: Record<string, string> = { LIVE_FOTMOB: "FotMob", LIVE_PITCHAPI: "PitchAPI", PUBLIC_REPORTS: "Report", RESULT_RECOVERY: "Result recovery", RIVALRIES: "Rivalry", FORECASTS: "Forecast", EXTERNAL_PREDICTIONS: "External prediction" };
export function laneLabel(lane: string): string {
  if (lane.startsWith("OFFICIAL_SOURCE")) return `Official source ${lane.slice(lane.indexOf(":") + 1)}`;
  return LANE_LABELS[lane] ?? (lane.startsWith("EXTERNAL_SOURCE:") ? lane.slice("EXTERNAL_SOURCE:".length) : "Bulk");
}
function runActive(run: SyncRun): boolean { return run.status === "QUEUED" || run.status === "RUNNING"; }

export function mergeSyncRuns(current: SyncRun[], incoming: SyncRun[]): SyncRun[] {
  const known = new Map(current.map((run) => [run.run_id, run]));
  const merged = incoming.map((run) => {
    const prior = known.get(run.run_id);
    return prior && !runActive(prior) ? prior : run;
  });
  const received = new Set(incoming.map((run) => run.run_id));
  return [...current.filter((run) => !received.has(run.run_id) && runActive(run)), ...merged];
}

// Committed admin:sync changes replace polling. A change to a known active run
// reloads that run; a new or finished run reloads the list once, which also
// refreshes coverage. Bursts are coalesced; nothing runs on a timer.
function useSyncRunEvents(
  checkpoint: string | null,
  latestRuns: { current: SyncRun[] },
  publish: (runs: SyncRun[]) => void,
  reload: (background?: boolean) => Promise<void>,
  mounted: { current: boolean },
) {
  const changed = useRef(new Set<string>());
  const reloadList = useCoalesced(() => { void reload(true); }, 500);
  const reloadRuns = useCoalesced(() => {
    const ids = [...changed.current];
    changed.current = new Set();
    void Promise.all(ids.map((id) => api.syncRun(id).catch(() => null))).then((loaded) => {
      const found = loaded.filter((run): run is SyncRun => run !== null);
      if (mounted.current && found.length) publish(found);
    });
  }, 1000);
  useLiveScope("admin:sync", checkpoint, {
    onChange: (event: ProductEvent) => {
      if (event.entity_type !== "sync_run") return;
      const known = latestRuns.current.find((run) => run.run_id === event.entity_id);
      const status = typeof event.payload.status === "string" ? event.payload.status : "";
      if (!known || !["QUEUED", "RUNNING"].includes(status)) { reloadList(); return; }
      changed.current.add(event.entity_id);
      reloadRuns();
    },
    onReset: reloadList,
  });
}

// initial is the server-rendered status; without it the island loads on mount.
function useSyncStatus(initial: SyncRunsResponse | undefined, includeCoverage: boolean) {
  const [runs, setRuns] = useState<SyncRun[]>(initial?.runs ?? []);
  const [coverage, setCoverage] = useState<HistoricalCoverage | null>(initial?.coverage ?? null);
  const [coverageState, setCoverageState] = useState<CoverageState>(coverageStateOf(initial));
  const [operations, setOperations] = useState<SyncOperationCounts | null>(initial?.operations_24h ?? null);
  const [providerConfiguration, setProviderConfiguration] = useState<ProviderConfiguration>(initial?.provider_configuration ?? { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" });
  const [loading, setLoading] = useState(!initial);
  const [error, setError] = useState<string | null>(null);
  const [accessDenied, setAccessDenied] = useState(false);
  const [clock, setClock] = useState(0);
  const mounted = useRef(false);
  const latestRuns = useRef<SyncRun[]>(initial?.runs ?? []);
  const request = useRef<{ generation: number; controller: AbortController | null }>({ generation: 0, controller: null });
  const invalidate = useCallback(() => { request.current.generation++; request.current.controller?.abort(); }, []);
  const currentRequest = useCallback((generation: number, signal: AbortSignal) => mounted.current && !signal.aborted && generation === request.current.generation, []);
  const [checkpoint, setCheckpoint] = useState<string | null>(initial?.checkpoint ?? null);
  const publish = useCallback((incoming: SyncRun[]) => {
    latestRuns.current = mergeSyncRuns(latestRuns.current, incoming);
    setRuns(latestRuns.current);
  }, []);
  // One failed background reload (an API restart or a slow status query) keeps the
  // last good status; the error shows when the next reload also fails.
  const pollFailures = useRef(0);
  const reload = useCallback(async (background = false) => {
    invalidate();
    const generation = request.current.generation;
    const controller = new AbortController(); request.current.controller = controller;
    try {
      const response = await api.syncRuns(controller.signal, includeCoverage);
      // A long bulk run can leave the recent-list page while live jobs complete.
      const incoming = [...response.runs];
      const ids = new Set(response.runs.map((run) => run.run_id));
      const missing = latestRuns.current.filter((run) => runActive(run) && !ids.has(run.run_id));
      incoming.push(...await Promise.all(missing.map((run) => api.syncRun(run.run_id, controller.signal))));
      if (!currentRequest(generation, controller.signal)) return;
      // A coverage still being computed keeps the last one shown.
      publish(incoming); setCoverage((previous) => response.coverage ?? previous); setOperations(response.operations_24h ?? null);
      setCoverageState((previous) => response.coverage === null ? { ...previous, status: response.coverage_status ?? null } : coverageStateOf(response));
      setProviderConfiguration(response.provider_configuration); setError(null); setAccessDenied(false);
      if (response.checkpoint) setCheckpoint((current) => current ?? response.checkpoint!);
      pollFailures.current = 0;
    } catch (cause) {
      if (!currentRequest(generation, controller.signal)) return;
      pollFailures.current++;
      if (background && pollFailures.current < 2 && !(cause instanceof ApiError && cause.status === 403)) return;
      setError(errorMessage(cause)); setAccessDenied(cause instanceof ApiError && cause.status === 403);
    } finally {
      if (currentRequest(generation, controller.signal)) setLoading(false);
    }
  }, [currentRequest, includeCoverage, invalidate, publish]);
  const serverRendered = useRef(Boolean(initial));
  useEffect(() => {
    mounted.current = true;
    // Server-rendered status needs no duplicate request on hydration.
    if (!serverRendered.current) queueMicrotask(() => { if (mounted.current) void reload(); });
    serverRendered.current = false;
    return () => { mounted.current = false; invalidate(); };
  }, [invalidate, reload]);
  const active = runs.filter(runActive);
  const hasActive = active.length > 0;
  useSyncRunEvents(checkpoint, latestRuns, publish, reload, mounted);
  // A local elapsed-time clock for active runs; it never requests data.
  useEffect(() => {
    if (!hasActive) return;
    const clockTimer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(clockTimer);
  }, [hasActive]);

  return { accessDenied, active, checkpoint, clock, coverage, coverageState, error, loading, operations, providerConfiguration, runs, latestRuns, mounted, publish, reload, invalidate, setClock };
}

// When the shown coverage was computed, and whether a newer one is on its way.
export type CoverageState = { status: CoverageStatus | null; computedAt: string | null };
function coverageStateOf(response?: SyncRunsResponse): CoverageState {
  return { status: response?.coverage_status ?? null, computedAt: response?.coverage_computed_at ?? null };
}

export function useSyncAdminState(initialDate: string, initial?: SyncRunsResponse, includeCoverage = true) {
  const { accessDenied, active, checkpoint, clock, coverage, coverageState, error, loading, operations, providerConfiguration, runs, latestRuns, mounted, publish, reload, invalidate, setClock } = useSyncStatus(initial, includeCoverage);
  const [filters, setFilters] = useState<SyncFilters>({ date: initialDate, from_date: "", season: "", competition: "", country: "" });
  const [submitting, setSubmitting] = useState<Record<string, string | undefined>>({});
  const [laneErrors, setLaneErrors] = useState<Record<string, string | undefined>>({});
  const pending = useRef(new Map<string, string>());
  const laneBusy = (type: SyncType, source?: unknown) => {
    const lanes = syncLanes(type, source);
    return active.some((run) => lanesOverlap(run, lanes)) || lanes.some((lane) => submitting[lane] !== undefined);
  };
  const mutate = async (type: SyncType, action: string, operation: () => Promise<SyncRun>, allowActive = false, source?: unknown) => {
    const lanes = syncLanes(type, source);
    const lane = lanes[0];
    // A stop needs only its own lane free of another pending request.
    const blocked = allowActive ? pending.current.has(lane)
      : lanes.some((key) => pending.current.has(key)) || latestRuns.current.some((run) => runActive(run) && lanesOverlap(run, lanes));
    if (blocked) return;
    pending.current.set(lane, action); setSubmitting(Object.fromEntries(pending.current)); setLaneErrors((old) => ({ ...old, [lane]: undefined })); invalidate();
    try {
      const run = await operation();
      if (!mounted.current) return;
      publish([run, ...latestRuns.current.filter((item) => item.run_id !== run.run_id)]);
      setClock(Date.now());
      await reload();
    } catch (cause) {
      if (!mounted.current) return;
      setLaneErrors((old) => ({ ...old, [lane]: errorMessage(cause) }));
      if (cause instanceof ApiError && cause.status === 409) await reload();
    } finally {
      pending.current.delete(lane); if (mounted.current) setSubmitting(Object.fromEntries(pending.current));
    }
  };
  const start = (type: SyncType, operation: (body: Record<string, string>) => Promise<SyncRun>, provider?: HistoryProvider) => {
    const { season, competition, country } = filters;
    const fields: Partial<SyncFilters> & { provider?: HistoryProvider } = type === "EXTERNAL_PREDICTION_SETTLEMENT" ? {} : type === "HISTORY_BACKFILL"
      ? { season, competition, ...(provider ? { provider } : { country }) } : filters;
    const body = Object.fromEntries(Object.entries(fields).filter((entry): entry is [string, string] => typeof entry[1] === "string" && entry[1] !== ""));
    return mutate(type, provider ?? type, () => operation(body));
  };
  const recover = (body: Record<string, string>) =>
    mutate("RESULT_RECOVERY", "RESULT_RECOVERY", () => api.startResultRecovery(body));
  const settle = (scope: SettlementScope) =>
    mutate("EXTERNAL_PREDICTION_SETTLEMENT", "EXTERNAL_PREDICTION_SETTLEMENT", () => api.startExternalPredictionSettlement(scope));
  const refreshHistory = (provider: HistoryProvider) =>
    mutate("HISTORY_BACKFILL", provider, () => api.startHistoryBackfill({
      provider, season: filters.season, competition: filters.competition, refresh: true,
    }));
  const stop = (run: SyncRun) => mutate(run.sync_type, `STOP:${run.run_id}`, () => api.stopSyncRun(run.run_id), true, run.parameters.source);
  const retry = (run: SyncRun) => mutate(run.sync_type, `RETRY:${run.run_id}`, () => api.retrySyncRun(run.run_id), false, run.parameters.source);
  return { accessDenied, active, checkpoint, clock, coverage, coverageState, error, laneErrors, filters, loading, operations, providerConfiguration, recover, refreshHistory, retry, runs, setFilters, settle, start, stop, submitting, reload, laneBusy };
}

function errorMessage(cause: unknown): string {
  // Go's router answers an unknown route with a 404 that carries no JSON error.
  if (cause instanceof ApiError && cause.status === 404 && cause.message === "Request failed (404)") {
    return "The running API does not support this action. Restart the API from the current release.";
  }
  if (cause instanceof ApiError) return cause.status >= 500 ? `The API could not start or read the sync. ${cause.message}` : cause.message;
  if (cause instanceof TypeError) return "Could not reach the MatchForge API. It may be restarting; retry in a moment.";
  return cause instanceof Error ? `Network or response error: ${cause.message}` : "Unknown synchronization error.";
}
