import {
  parseMarketCapabilitySummary,
  parseCompetitions,
  parseContext,
  parseFixtureDay,
  parseLiveMatch,
  parseForecast,
  parseForecastHistory,
  parsePerformance,
  parsePerformanceList,
  parsePredictionChunk,
  parsePredictionPage,
  parseSources,
  parseLiveSyncProviders,
  parseProviderCoverage,
  parseMarketScopes,
  parseSettlementPreview,
  parseSyncRun,
  parseSyncRunHistory,
  parseSyncRuns,
} from "@/lib/contracts";
import type { MarketScope, SettlementScope, SyncRun } from "@/lib/contracts";
import { parseBackupView, type BackupScope, type BackupView } from "@/lib/backup";
import { parseInterpretationResponse, parseMarketReliability } from "@/lib/interpretation";
import { parseInternationalBreak } from "@/lib/international-break";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { parseScoreRefresh } from "@/lib/score-refresh";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080";

type RequestOptions = { method?: "GET" | "POST"; body?: Record<string, string | number | boolean>; signal?: AbortSignal; origin?: string; timeoutMs?: number };

export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

function fetchResponse(path: string, options: RequestOptions, signal?: AbortSignal) {
  return fetch(`${API_BASE}${path}`, {
    method: options.method ?? "GET", signal,
    headers: { Accept: "application/json", ...(options.origin ? { Origin: options.origin } : {}), ...(options.method === "POST" ? { "Content-Type": "application/json" } : {}) },
    cache: path.startsWith("/v1/admin/backup") || path.startsWith("/v1/international-break") ? "no-store" : undefined,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
}

async function request<T>(path: string, parse: (value: unknown) => T, options: RequestOptions = {}): Promise<T> {
  const deadline = options.timeoutMs ? AbortSignal.timeout(options.timeoutMs) : undefined;
  const signal = deadline && options.signal
    ? AbortSignal.any([options.signal, deadline])
    : (options.signal ?? deadline);
  try {
    const response = await fetchResponse(path, options, signal);
    if (!response.ok) throw await responseError(response);
    return parse(await response.json());
  } catch (error) {
    if (deadline?.aborted && !options.signal?.aborted) {
      throw new ApiError("Request timed out. The server took too long to respond.", 504);
    }
    throw error;
  }
}

async function responseError(response: Response): Promise<ApiError> {
  let message = `Request failed (${response.status})`;
  try {
    const payload: unknown = await response.json();
    if (typeof payload === "object" && payload !== null && "error" in payload && typeof payload.error === "string") message = payload.error;
  } catch {
    // Keep status-based message when the server did not return JSON.
  }
  return new ApiError(message, response.status);
}

type BackupStatusResult = { view: BackupView; error: null } | { view: null; error: string };

const backupTimeoutMessage = "The backup status check timed out. Check the local API and external drive, then retry.";

function backupStatusHTTPError(status: number): string {
  switch (status) {
    case 404:
      return "The running API does not support Backup & Recovery (HTTP 404). Check the API address and start a compatible MatchForge release.";
    case 401:
    case 403:
      return "The API denied access to backup status. Open MatchForge at the configured Admin origin.";
    case 408:
    case 504:
      return backupTimeoutMessage;
    default:
      return `The API could not check backup status (HTTP ${status}). Check the local API and retry.`;
  }
}

async function requestBackupStatus(path: string, options: RequestOptions): Promise<BackupStatusResult> {
  const deadline = AbortSignal.timeout(15_000);
  const signal = options.signal ? AbortSignal.any([options.signal, deadline]) : deadline;
  let response: Response;
  try {
    response = await fetchResponse(path, { ...options, signal }, signal);
  } catch {
    const error = options.origin
      ? "The web server could not reach the backup API. Check the local API address and retry."
      : "The browser could not reach the backup API. Check the local API and its cross-origin settings for this Admin page, then retry.";
    return { view: null, error: deadline.aborted ? backupTimeoutMessage : error };
  }
  if (!response.ok) return { view: null, error: backupStatusHTTPError(response.status) };
  try {
    return { view: parseBackupView(await response.json()), error: null };
  } catch {
    return {
      view: null,
      error: deadline.aborted ? backupTimeoutMessage : "The API returned incompatible backup status. Run matching MatchForge web and API releases, then retry.",
    };
  }
}

export const api = {
  backup: (signal?: AbortSignal, origin?: string) => requestBackupStatus("/v1/admin/backup", { signal, origin }),
  previewBackup: (signal?: AbortSignal) => requestBackupStatus("/v1/admin/backup/preview", { method: "POST", body: {}, signal }),
  startBackup: (requestId: string, scope: BackupScope, digest: string | null, signal?: AbortSignal, governed: string | null = null) => request("/v1/admin/backup", (value) => {
    const run = parseSyncRun(value);
    if (run.sync_type !== "MANUAL_BACKUP" || run.run_id !== requestId || run.parameters.scope !== scope ||
        (run.parameters.unavailable_sha256 ?? null) !== digest || (run.parameters.governed_sha256 ?? null) !== governed) throw new Error("Backup request identity or scope mismatch");
    return run;
  }, { method: "POST", body: { request_id: requestId, confirmed: true, scope, ...(digest ? { unavailable_sha256: digest } : {}), ...(governed ? { governed_sha256: governed } : {}) }, signal }),
  marketCapabilities: (scope: MarketScope, signal?: AbortSignal) => request(`/v1/admin/market-capabilities?${new URLSearchParams(scope)}`, (value) => {
    const report = parseMarketCapabilitySummary(value);
    if (report.competition_id !== scope.competition_id || report.season_id !== scope.season_id || Date.parse(report.knowledge_cutoff) !== Date.parse(scope.knowledge_cutoff)) throw new Error("market report scope mismatch");
    return report;
  }, { signal }),
  internationalBreak: (signal?: AbortSignal) => request(`/v1/international-break?${new URLSearchParams({ timezone: DISPLAY_TIME_ZONE })}`, parseInternationalBreak, { signal }),
  competitions: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/competitions?${query}`, parseCompetitions, { signal }),
  fixtureDay: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/fixtures?${query}`, parseFixtureDay, { signal }),
  live: (fixtureId: string, signal?: AbortSignal) => request(`/v1/fixtures/${encodeURIComponent(fixtureId)}/live`, (value) => {
    const live = parseLiveMatch(value);
    if (live.fixture_id !== fixtureId) throw new Error("live fixture mismatch");
    return live;
  }, { signal }),
  context: (fixtureId: string, signal?: AbortSignal) => request(`/v1/fixtures/${encodeURIComponent(fixtureId)}/context`, (value) => {
    const context = parseContext(value);
    if (context.fixture_id !== fixtureId) throw new Error("context fixture mismatch");
    return context;
  }, { signal }),
  forecast: (fixtureId: string, forecastId: string, signal?: AbortSignal) => request(`/v1/fixtures/${encodeURIComponent(fixtureId)}/forecasts/${encodeURIComponent(forecastId)}`, (value) => {
    const forecast = parseForecast(value);
    if (forecast.fixture_id !== fixtureId || forecast.id !== forecastId) throw new Error("forecast identity mismatch");
    return forecast;
  }, { signal }),
  interpretation: (fixtureId: string, forecastId: string, signal?: AbortSignal) => request(`/v1/fixtures/${encodeURIComponent(fixtureId)}/forecasts/${encodeURIComponent(forecastId)}/interpretation`, (value) => {
    const response = parseInterpretationResponse(value);
    if (response.fixture_id !== fixtureId || response.forecast_id !== forecastId) throw new Error("interpretation identity mismatch");
    return response;
  }, { signal }),
  marketReliability: (competitionId: string, signal?: AbortSignal) => request(`/v1/competitions/${encodeURIComponent(competitionId)}/market-reliability`, (value) => {
    const response = parseMarketReliability(value);
    if (response.competition_id !== competitionId) throw new Error("reliability competition mismatch");
    return response;
  }, { signal }),
  forecastHistory: (fixtureId: string, signal?: AbortSignal) => request(`/v1/fixtures/${encodeURIComponent(fixtureId)}/forecasts`, (value) => { const rows = parseForecastHistory(value); if (rows.some((row) => row.fixture_id !== fixtureId)) throw new Error("forecast history fixture mismatch"); return rows; }, { signal }),
  performance: (competitionId: string, signal?: AbortSignal) => request(`/v1/competitions/${encodeURIComponent(competitionId)}/performance`, (value) => {
    const performance = parsePerformance(value);
    if (performance.competition_id !== competitionId) throw new Error("performance competition mismatch");
    return performance;
  }, { signal }),
  performanceList: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/performance?${query}`, parsePerformanceList, { signal }),
  predictions: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/external-predictions?${query}`, parsePredictionPage, { signal }),
  predictionChunk: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/external-predictions/archive?${query}`, parsePredictionChunk, { signal, timeoutMs: 15_000 }),
  overviewPredictions: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/external-predictions/overview?${query}`, parsePredictionChunk, { signal, timeoutMs: 15_000 }),
  soccervitalPredictions: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/external-predictions/soccervital?${query}`, parsePredictionChunk, { signal, timeoutMs: 15_000 }),
  predictzPredictions: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/external-predictions/predictz?${query}`, parsePredictionChunk, { signal, timeoutMs: 15_000 }),
  sources: (query = new URLSearchParams(), signal?: AbortSignal) => request(`/v1/external-prediction-sources?${query}`, parseSources, { signal }),
  startScoreRefresh: (date: string, signal?: AbortSignal, competitionId?: string) => request("/v1/score-refresh", parseScoreRefresh, { method: "POST", body: { date, timezone: DISPLAY_TIME_ZONE, ...(competitionId ? { competition_id: competitionId } : {}) }, signal }),
  scoreRefresh: (runId: string, signal?: AbortSignal) => request(`/v1/score-refresh/${encodeURIComponent(runId)}`, parseScoreRefresh, { signal }),
  startMvpSync: (body: Record<string, string>) => startSync("mvp", body),
  startOpenFootballSync: (body: Record<string, string>) => startSync("openfootball", body),
  startFootballDataUKSync: (body: Record<string, string>) => startSync("football-data-uk", body),
  startResultRecovery: (body: Record<string, string>) => startSync("result-recovery", body),
  startHistoryBackfill: (body: Record<string, string | boolean>) => startSync("history", body),
  startForecastRefresh: (body: Record<string, string>) => startSync("forecast-refresh", body),
  startExternalPredictionSettlement: (scope: SettlementScope = {}) => startSync("settle-external-predictions", scopeFields(scope)),
  settlementPreview: (scope: SettlementScope, signal?: AbortSignal) => request(`/v1/admin/external-settlement/preview?${new URLSearchParams(scopeFields(scope))}`, parseSettlementPreview, { signal }),
  syncRunHistory: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/admin/sync-runs/history?${query}`, parseSyncRunHistory, { signal }),
  liveSyncProviders: (window: string, signal?: AbortSignal) => request(`/v1/admin/live-sync/providers?${new URLSearchParams({ window })}`, parseLiveSyncProviders, { signal }),
  marketScopes: (search: string, signal?: AbortSignal) => request(`/v1/admin/market-readiness/scopes?${new URLSearchParams({ q: search })}`, parseMarketScopes, { signal }),
  startExternalPredictionsSync: (body: Record<string, string>) => startSync("external-predictions", body),
  startFotMobSync: (body: Record<string, string>) => startSync("fotmob", body),
  startSoccerwayLive: (body: Record<string, string | boolean>) => startSync("soccerway-live", body),
  startSoccerwayBackfill: (body: Record<string, string | boolean>) => startSync("soccerway-backfill", body),
  startSoccerVital: (body: Record<string, string | number | boolean>) => startSync("soccervital", body),
  startSoccerVitalLive: (body: Record<string, string | number | boolean>) => startSync("soccervital-live", body),
  startPitchAPISync: (body: Record<string, string>) => startSync("pitchapi", body),
  startAllDataSync: (body: Record<string, string>) => startSync("all", body),
  providerCoverage: (query: URLSearchParams, signal?: AbortSignal) => request(`/v1/admin/provider-coverage?${query}`, parseProviderCoverage, { signal }),
  runCoverageAudit: (body: Record<string, string>) => startSync("coverage-audit", body),
  repairCoverageGaps: (body: Record<string, string>) => startSync("repair-coverage-gaps", body),
  retryRecoverableMappings: (body: Record<string, string>) => startSync("retry-recoverable-mappings", body),
  syncRuns: (signal?: AbortSignal, includeCoverage = true) => request(includeCoverage ? "/v1/admin/sync-runs" : "/v1/admin/sync-runs?include_coverage=false", parseSyncRuns, { signal }),
  syncRun: (id: string, signal?: AbortSignal) => request(`/v1/admin/sync-runs/${encodeURIComponent(id)}`, parseSyncRun, { signal }),
  stopSyncRun: (id: string, signal?: AbortSignal) => request(`/v1/admin/sync-runs/${encodeURIComponent(id)}/stop`, parseSyncRun, { method: "POST", signal }),
  retrySyncRun: (id: string) => request(`/v1/admin/sync-runs/${encodeURIComponent(id)}/retry`, parseSyncRun, { method: "POST" }),
};

function scopeFields(scope: SettlementScope): Record<string, string> {
  return Object.fromEntries(Object.entries(scope).filter((entry): entry is [string, string] => typeof entry[1] === "string" && entry[1] !== ""));
}

function startSync(action: string, body: Record<string, string | number | boolean>): Promise<SyncRun> {
  return request(`/v1/admin/sync/${action}`, parseSyncRun, { method: "POST", body });
}
