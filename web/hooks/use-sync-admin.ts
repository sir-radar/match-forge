"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { EXTERNAL_SETTLEMENT_CHANGED } from "@/lib/external-settlement";
import type { HistoricalCoverage, ProviderConfiguration, SyncRun, SyncRunsResponse, SyncType } from "@/lib/contracts";

export type HistoryProvider = "fotmob" | "pitchapi";
export type SyncFilters = { date: string; from_date: string; season: string; competition: string; country: string };
export function syncLane(type: SyncType): string { return type === "FOTMOB_SYNC" ? "LIVE_FOTMOB" : type === "PITCHAPI_SYNC" ? "LIVE_PITCHAPI" : type === "PUBLIC_REPORTS" || type === "CONTEXT_REPORTS" ? "PUBLIC_REPORTS" : "BULK"; }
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

// initial is the server-rendered status; without it the island loads on mount.
function useSyncStatus(initial?: SyncRunsResponse) {
  const [runs, setRuns] = useState<SyncRun[]>(initial?.runs ?? []);
  const [coverage, setCoverage] = useState<HistoricalCoverage | null>(initial?.coverage ?? null);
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
  const publish = useCallback((incoming: SyncRun[]) => {
    const previous = latestRuns.current;
    const completed = incoming.find((run) =>
      run.sync_type === "EXTERNAL_PREDICTION_SETTLEMENT" && !runActive(run)
      && !previous.some((prior) => prior.run_id === run.run_id && !runActive(prior)),
    );
    if (completed) {
      try {
        window.localStorage.setItem(EXTERNAL_SETTLEMENT_CHANGED, completed.run_id);
      } catch {
        // The archive also revalidates when the tab becomes visible.
      }
    }
    latestRuns.current = mergeSyncRuns(previous, incoming);
    setRuns(latestRuns.current);
  }, []);
  const reload = useCallback(async () => {
    invalidate();
    const generation = request.current.generation;
    const controller = new AbortController(); request.current.controller = controller;
    try {
      const response = await api.syncRuns(controller.signal);
      // A long bulk run can leave the recent-list page while live jobs complete.
      const incoming = [...response.runs];
      const ids = new Set(response.runs.map((run) => run.run_id));
      for (const run of latestRuns.current.filter((run) => runActive(run) && !ids.has(run.run_id))) {
        incoming.push(await api.syncRun(run.run_id, controller.signal));
      }
      if (!currentRequest(generation, controller.signal)) return;
      publish(incoming); setCoverage(response.coverage); setProviderConfiguration(response.provider_configuration); setError(null); setAccessDenied(false);
    } catch (cause) {
      if (!currentRequest(generation, controller.signal)) return;
      setError(errorMessage(cause)); setAccessDenied(cause instanceof ApiError && cause.status === 403);
    } finally {
      if (currentRequest(generation, controller.signal)) setLoading(false);
    }
  }, [currentRequest, invalidate, publish]);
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
  useEffect(() => {
    if (loading) return;
    let stopped = false;
    let polling = false;
    const delay = () => document.hidden ? 120_000 : hasActive ? 2500 : 60_000;
    let timer = window.setTimeout(poll, delay());
    async function poll() {
      if (stopped || polling) return;
      polling = true;
      await reload();
      polling = false;
      if (!stopped) timer = window.setTimeout(poll, delay());
    }
    const visible = () => { if (!document.hidden) { window.clearTimeout(timer); void poll(); } };
    document.addEventListener("visibilitychange", visible);
    const clockTimer = hasActive ? window.setInterval(() => setClock(Date.now()), 1000) : undefined;
    return () => { stopped = true; window.clearTimeout(timer); window.clearInterval(clockTimer); document.removeEventListener("visibilitychange", visible); invalidate(); };
  }, [hasActive, loading, invalidate, reload]);

  return { accessDenied, active, clock, coverage, error, loading, providerConfiguration, runs, latestRuns, mounted, publish, reload, invalidate, setClock };
}

export function useSyncAdminState(initialDate: string, initial?: SyncRunsResponse) {
  const { accessDenied, active, clock, coverage, error, loading, providerConfiguration, runs, latestRuns, mounted, publish, reload, invalidate, setClock } = useSyncStatus(initial);
  const [filters, setFilters] = useState<SyncFilters>({ date: initialDate, from_date: "", season: "", competition: "", country: "" });
  const [submitting, setSubmitting] = useState<Record<string, string | undefined>>({});
  const [laneErrors, setLaneErrors] = useState<Record<string, string | undefined>>({});
  const pending = useRef(new Map<string, string>());
  const laneBusy = (type: SyncType) => active.some((run) => syncLane(run.sync_type) === syncLane(type)) || submitting[syncLane(type)] !== undefined;
  const mutate = async (type: SyncType, action: string, operation: () => Promise<SyncRun>, allowActive = false) => {
    const lane = syncLane(type);
    if (pending.current.has(lane) || (!allowActive && latestRuns.current.some((run) => runActive(run) && syncLane(run.sync_type) === lane))) return;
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
  const refreshHistory = (provider: HistoryProvider) =>
    mutate("HISTORY_BACKFILL", provider, () => api.startHistoryBackfill({
      provider, season: filters.season, competition: filters.competition, refresh: true,
    }));
  const stop = (run: SyncRun) => mutate(run.sync_type, `STOP:${run.run_id}`, () => api.stopSyncRun(run.run_id), true);
  const retry = (run: SyncRun) => mutate(run.sync_type, `RETRY:${run.run_id}`, () => api.retrySyncRun(run.run_id));
  return { accessDenied, active, clock, coverage, error, laneErrors, filters, loading, providerConfiguration, recover, refreshHistory, retry, runs, setFilters, start, stop, submitting, reload, laneBusy };
}

function errorMessage(cause: unknown): string {
  // Go's router answers an unknown route with a 404 that carries no JSON error.
  if (cause instanceof ApiError && cause.status === 404 && cause.message === "Request failed (404)") {
    return "The running API does not support this action. Restart the API from the current release.";
  }
  if (cause instanceof ApiError) return cause.status >= 500 ? `The API could not start or read the sync. ${cause.message}` : cause.message;
  return cause instanceof Error ? `Network or response error: ${cause.message}` : "Unknown synchronization error.";
}
