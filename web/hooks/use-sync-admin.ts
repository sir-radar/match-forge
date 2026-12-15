"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import type { CoverageStatus, FullSyncSchedule, FullSyncStep, HistoricalCoverage, ProductEvent, ProviderConfiguration, SettlementScope, SyncEligibility, SyncOperationCounts, SyncRun, SyncRunsResponse, SyncType } from "@/lib/contracts";

export type HistoryProvider = "fotmob" | "pitchapi";
export type SyncFilters = { date: string; from_date: string; season: string; competition: string; country: string };
function runActive(run: SyncRun): boolean { return run.status === "QUEUED" || run.status === "RUNNING"; }

export function mergeSyncRuns(current: SyncRun[], incoming: SyncRun[]): SyncRun[] {
  const known = new Map(current.map((run) => [run.run_id, run]));
  const merged = incoming.map((run) => {
    const prior = known.get(run.run_id);
    return prior && (!runActive(prior) || (prior.status === "RUNNING" && run.status === "QUEUED")) ? prior : run;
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
      if (!known || known.status !== status || !["QUEUED", "RUNNING"].includes(status)) { reloadList(); return; }
      changed.current.add(event.entity_id);
      reloadRuns();
    },
    onReset: reloadList,
  });
}

// initial is the server-rendered status; without it the island loads on mount.
function useSyncStatus(initial: SyncRunsResponse | undefined, includeCoverage: boolean) {
  const [runs, setRuns] = useState<SyncRun[]>(initial?.runs ?? []);
  const [eligibility, setEligibility] = useState<SyncEligibility | undefined>(initial?.eligibility);
  const [coverage, setCoverage] = useState<HistoricalCoverage | null>(initial?.coverage ?? null);
  const [coverageState, setCoverageState] = useState<CoverageState>(coverageStateOf(initial));
  const [operations, setOperations] = useState<SyncOperationCounts | null>(initial?.operations_24h ?? null);
  const [providerConfiguration, setProviderConfiguration] = useState<ProviderConfiguration>(initial?.provider_configuration ?? { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" });
  const [fullSyncSchedule, setFullSyncSchedule] = useState<FullSyncSchedule | undefined>(initial?.full_sync_schedule);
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
      const settled = await Promise.allSettled(missing.map((run) => api.syncRun(run.run_id, controller.signal)));
      for (const result of settled) {
        if (result.status === "fulfilled") incoming.push(result.value);
      }
      if (!currentRequest(generation, controller.signal)) return;
      // A coverage still being computed keeps the last one shown.
      publish(incoming); setCoverage((previous) => response.coverage ?? previous); setOperations(response.operations_24h ?? null);
      setCoverageState((previous) => response.coverage === null ? { ...previous, status: response.coverage_status ?? null } : coverageStateOf(response));
      setEligibility(response.eligibility); setFullSyncSchedule(response.full_sync_schedule);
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

  return { accessDenied, active, checkpoint, clock, coverage, coverageState, eligibility, error, fullSyncSchedule, loading, operations, providerConfiguration, runs, latestRuns, mounted, publish, reload, invalidate, setClock };
}

// When the shown coverage was computed, and whether a newer one is on its way.
export type CoverageState = { status: CoverageStatus | null; computedAt: string | null };
function coverageStateOf(response?: SyncRunsResponse): CoverageState {
  return { status: response?.coverage_status ?? null, computedAt: response?.coverage_computed_at ?? null };
}

type Submission = { action: string; lanes: string[] };

function inFlight(submissions: ReadonlyMap<string, Submission>, key: string, lanes: string[]): boolean {
  return submissions.has(key) || [...submissions.values()].some((item) => item.lanes.some((lane) => lanes.includes(lane)));
}

export function useSyncAdminState(initialDate: string, initial?: SyncRunsResponse, includeCoverage = true) {
  const { accessDenied, active, checkpoint, clock, coverage, coverageState, eligibility, error, fullSyncSchedule, loading, operations, providerConfiguration, runs, latestRuns, mounted, publish, reload, invalidate, setClock } = useSyncStatus(initial, includeCoverage);
  const [filters, setFilters] = useState<SyncFilters>({ date: initialDate, from_date: "", season: "", competition: "", country: "" });
  const [submissions, setSubmissions] = useState<ReadonlyMap<string, Submission>>(() => new Map());
  const [actionErrors, setActionErrors] = useState<Record<string, string | undefined>>({});
  const pending = useRef(new Map<string, Submission>());
  const operation = (type: SyncType) => eligibility?.operations[type];
  const blockedReason = (type: SyncType): string | undefined => {
    const status = operation(type);
    if (status?.eligible === false) return status.reason ?? "Operation is unavailable.";
    if (inFlight(submissions, type, status?.lanes ?? [])) return "A request for this operation is being submitted.";
  };
  const laneBusy = (type: SyncType) => blockedReason(type) !== undefined;
  const retryBlocked = (run: SyncRun) => {
    if (run.sync_type === "SOCCERWAY_BACKFILL" && run.parameters.soccerway_manual !== true) return true;
    if (inFlight(submissions, run.run_id, run.lanes ?? [])) return true;
    if (operation(run.sync_type)?.queues) return false;
    if (run.lanes === undefined) return laneBusy(run.sync_type);
    return eligibility?.claims.some((claim) => run.lanes?.includes(claim.lane)) === true;
  };
  const mutate = async (key: string, action: string, send: () => Promise<SyncRun>, lanes: string[] = []) => {
    if (inFlight(pending.current, key, lanes)) return;
    const publishPending = () => setSubmissions(new Map(pending.current));
    pending.current.set(key, { action, lanes }); publishPending();
    setActionErrors((old) => ({ ...old, [key]: undefined })); invalidate();
    try {
      const run = await send();
      if (!mounted.current) return;
      publish([run, ...latestRuns.current.filter((item) => item.run_id !== run.run_id)]);
      setClock(Date.now());
      await reload();
    } catch (cause) {
      if (!mounted.current) return;
      setActionErrors((old) => ({ ...old, [key]: errorMessage(cause) }));
      if (cause instanceof ApiError && cause.status === 409) await reload();
    } finally {
      pending.current.delete(key); if (mounted.current) publishPending();
    }
  };
  const submit = (type: SyncType, action: string, send: () => Promise<SyncRun>) => {
    if (laneBusy(type)) return Promise.resolve();
    return mutate(type, action, send, operation(type)?.lanes);
  };
  const startSoccerway = (type: "SOCCERWAY_LIVE" | "SOCCERWAY_BACKFILL", body: Record<string, string | boolean>) =>
    submit(type, type, () => (type === "SOCCERWAY_LIVE" ? api.startSoccerwayLive(body) : api.startSoccerwayBackfill(body)));
  const startSoccerVital = (type: "SOCCERVITAL_SYNC" | "SOCCERVITAL_LIVE", body: Record<string, string | number | boolean>) =>
    submit(type, type, () => (type === "SOCCERVITAL_LIVE" ? api.startSoccerVitalLive(body) : api.startSoccerVital(body)));
  const start = (type: SyncType, operation: (body: Record<string, string>) => Promise<SyncRun>, provider?: HistoryProvider) => {
    const { season, competition, country } = filters;
    const fields: Partial<SyncFilters> & { provider?: HistoryProvider } = type === "EXTERNAL_PREDICTION_SETTLEMENT" ? {} : type === "HISTORY_BACKFILL"
      ? { season, competition, ...(provider ? { provider } : { country }) } : filters;
    const body = Object.fromEntries(Object.entries(fields).filter((entry): entry is [string, string] => typeof entry[1] === "string" && entry[1] !== ""));
    return submit(type, provider ?? type, () => operation(body));
  };
  const recover = (body: Record<string, string>) =>
    submit("RESULT_RECOVERY", "RESULT_RECOVERY", () => api.startResultRecovery(body));
  const settle = (scope: SettlementScope) =>
    submit("EXTERNAL_PREDICTION_SETTLEMENT", "EXTERNAL_PREDICTION_SETTLEMENT", () => api.startExternalPredictionSettlement(scope));
  const refreshHistory = (provider: HistoryProvider) =>
    submit("HISTORY_BACKFILL", provider, () => api.startHistoryBackfill({
      provider, season: filters.season, competition: filters.competition, refresh: true,
    }));
  const stop = (run: SyncRun) => mutate(run.run_id, "STOP", () => api.stopSyncRun(run.run_id));
  const retry = (run: SyncRun) => {
    if (retryBlocked(run)) return Promise.resolve();
    return mutate(run.run_id, "RETRY", () => api.retrySyncRun(run.run_id), run.lanes);
  };
  // One provider of a Full Sync again, as that provider's own manual sync.
  const stepKey = (run: SyncRun, step: FullSyncStep) => `${run.run_id}/${step.name}`;
  const retryStep = (run: SyncRun, step: FullSyncStep) => {
    const type = step.sync_type as SyncType;
    if (laneBusy(type)) return Promise.resolve();
    return mutate(stepKey(run, step), "RETRY", () => api.retryFullSyncStep(run.run_id, step.name), operation(type)?.lanes);
  };
  const submitting: Record<string, string | undefined> = Object.fromEntries([...submissions].map(([key, value]) => [key, value.action]));
  return { accessDenied, actionErrors, active, blockedReason, checkpoint, clock, coverage, coverageState, error, filters, fullSyncSchedule, loading, operation, operations, providerConfiguration, recover, refreshHistory, retry, retryBlocked, retryStep, runs, stepKey, setFilters, settle, start, startSoccerway, startSoccerVital, stop, submitting, reload, laneBusy };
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
