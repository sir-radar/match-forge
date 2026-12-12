// Fixtures score refresh: refreshes the scores of existing fixtures of one local
// matchday, optionally one competition. It never acquires fixtures or competitions.
// Scores arrive through the fixture-day live events; this contract reports the job,
// its safe progress and how it ended. Provider diagnostics are never part of it.

export type ScoreRefreshState = "VERIFIED" | "UNRESOLVED" | "CONFLICTING" | "TEMPORARILY_UNAVAILABLE" | "IN_PROGRESS" | "UPCOMING" | "NOT_PLAYED";

export type ScoreRefreshProgress = {
  phase?: "EVIDENCE" | "PROVIDERS" | "SUMMARY";
  fixtures_in_scope?: number;
  providers_total?: number;
  providers_completed?: number;
};

export type ScoreRefreshResult = {
  outcome?: "COMPLETE" | "PARTIAL" | "FAILED";
  refreshed?: number;
  no_new_score?: number;
  unresolved?: number;
  unresolved_associations?: number;
  skipped?: number;
  temporarily_unavailable?: number;
  providers_total?: number;
  providers_failed?: number;
};

export type ScoreRefresh = {
  run_id: string;
  status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
  date: string;
  timezone: string;
  competition_id?: string;
  reused: boolean;
  recovered?: number;
  states?: Partial<Record<ScoreRefreshState, number>>;
  progress?: ScoreRefreshProgress;
  result?: ScoreRefreshResult;
};

export const SCORE_REFRESH_DESCRIPTION = "Refreshes scores for existing fixtures using available score providers. Does not acquire new fixtures or competitions.";

const STATUSES = new Set(["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]);
const PHASES = new Set(["EVIDENCE", "PROVIDERS", "SUMMARY"]);
const OUTCOMES = new Set(["COMPLETE", "PARTIAL", "FAILED"]);

function counts<T extends Record<string, unknown>>(value: unknown, enumKey: string, allowed: Set<string>): T | undefined {
  if (typeof value !== "object" || value === null) return undefined;
  const parsed: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    if (key === enumKey) { if (typeof item === "string" && allowed.has(item)) parsed[key] = item; }
    else if (typeof item === "number" && Number.isInteger(item) && item >= 0) parsed[key] = item;
  }
  return Object.keys(parsed).length ? (parsed as T) : undefined;
}

export function parseScoreRefresh(value: unknown): ScoreRefresh {
  if (typeof value !== "object" || value === null) throw new Error("invalid score refresh");
  const record = value as Record<string, unknown>;
  const { run_id: runId, status, date, timezone, competition_id: competitionId, reused, recovered, states, progress, result } = record;
  if (typeof runId !== "string" || typeof status !== "string" || !STATUSES.has(status) || typeof date !== "string" || typeof timezone !== "string") throw new Error("invalid score refresh");
  const stateCounts: Partial<Record<ScoreRefreshState, number>> = {};
  if (typeof states === "object" && states !== null) {
    for (const [key, count] of Object.entries(states)) if (typeof count === "number") stateCounts[key as ScoreRefreshState] = count;
  }
  const parsedProgress = counts<ScoreRefreshProgress>(progress, "phase", PHASES);
  const parsedResult = counts<ScoreRefreshResult>(result, "outcome", OUTCOMES);
  return {
    run_id: runId, status: status as ScoreRefresh["status"], date, timezone,
    ...(typeof competitionId === "string" && competitionId ? { competition_id: competitionId } : {}),
    reused: reused === true, recovered: typeof recovered === "number" ? recovered : undefined, states: stateCounts,
    ...(parsedProgress ? { progress: parsedProgress } : {}),
    ...(parsedResult ? { result: parsedResult } : {}),
  };
}

export function scoreRefreshFinished(refresh: ScoreRefresh): boolean {
  return refresh.status === "SUCCEEDED" || refresh.status === "FAILED" || refresh.status === "CANCELLED";
}

export type ScoreRefreshScope = { date: string; competitionName?: string };

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

function scopeLabel(scope: ScoreRefreshScope | undefined, dateLabel: (date: string) => string): string {
  if (!scope) return "";
  const where = scope.competitionName ? scope.competitionName : "all competitions";
  return `${where}, ${dateLabel(scope.date)}`;
}

const PHASE_LABEL: Record<NonNullable<ScoreRefreshProgress["phase"]>, string> = {
  EVIDENCE: "applying stored scores",
  PROVIDERS: "checking score providers",
  SUMMARY: "finishing",
};

/** Running message: scope, current step, fixtures checked, providers completed. */
export function scoreRefreshProgressMessage(refresh: ScoreRefresh | null, scope?: ScoreRefreshScope, dateLabel: (date: string) => string = (d) => d): string {
  const where = scopeLabel(scope, dateLabel);
  const head = `Refreshing scores${where ? ` · ${where}` : ""}`;
  const progress = refresh?.progress;
  if (!refresh || !progress?.phase) {
    return refresh?.reused ? `${head} · joined the refresh already running` : `${head} · queued`;
  }
  const parts = [head, PHASE_LABEL[progress.phase]];
  if (progress.fixtures_in_scope !== undefined) parts.push(plural(progress.fixtures_in_scope, "fixture") + " in scope");
  if (progress.providers_total) parts.push(`${progress.providers_completed ?? 0} of ${plural(progress.providers_total, "provider")} done`);
  return parts.join(" · ");
}

export function scoreRefreshMessage(refresh: ScoreRefresh): string {
  if (!scoreRefreshFinished(refresh)) return refresh.reused ? "Score refresh already running for this day…" : "Refreshing scores…";
  if (refresh.status !== "SUCCEEDED") return "Score refresh could not finish. Scores will keep updating automatically.";
  const result = refresh.result;
  if (result?.outcome === "FAILED") return "No score provider could be reached. Scores will keep updating automatically.";
  const states = refresh.states ?? {};
  const parts = [`${refresh.recovered ?? 0} ${refresh.recovered === 1 ? "score" : "scores"} recovered`];
  const add = (count: number | undefined, label: string) => { if (count) parts.push(`${count} ${label}`); };
  if (result) {
    add(result.no_new_score, "with no new score");
    add(result.unresolved, "still missing");
    add(result.unresolved_associations, result.unresolved_associations === 1 ? "provider result not matched to a fixture" : "provider results not matched to a fixture");
    add(result.temporarily_unavailable, "temporarily unavailable");
    add(result.skipped, "skipped (not started, in play or not played)");
    if (result.outcome === "PARTIAL" && result.providers_failed) parts.push(`${plural(result.providers_failed, "provider")} unavailable — partial refresh`);
    return parts.join(" · ");
  }
  add(states.UNRESOLVED, "still missing");
  add(states.CONFLICTING, "conflicting");
  add(states.TEMPORARILY_UNAVAILABLE, "temporarily unavailable");
  add(states.IN_PROGRESS, "still in play");
  return parts.join(" · ");
}

/** Whether a finished refresh should be shown as a warning rather than a clean success. */
export function scoreRefreshHasWarnings(refresh: ScoreRefresh): boolean {
  const result = refresh.result;
  if (result) return result.outcome !== "COMPLETE" || Boolean(result.unresolved || result.unresolved_associations || result.temporarily_unavailable);
  return Boolean(refresh.states?.UNRESOLVED || refresh.states?.CONFLICTING || refresh.states?.TEMPORARILY_UNAVAILABLE);
}

// Polling backs off: quick feedback first, then little load while providers run.
export const SCORE_REFRESH_POLL_SCHEDULE_MS = [2000, 3000, 5000, 8000];
export function scoreRefreshPollDelay(attempt: number): number {
  return SCORE_REFRESH_POLL_SCHEDULE_MS[Math.min(attempt, SCORE_REFRESH_POLL_SCHEDULE_MS.length - 1)];
}

// The running job of each scope survives navigation and reload in this browser.
const STORAGE_KEY = "mf-score-refresh-v2";

export function scoreRefreshScopeKey(date: string, competitionId?: string): string {
  return `${date}|${competitionId ?? "*"}`;
}

export function readStoredScoreRefresh(key: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    const stored: unknown = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "{}");
    const value = typeof stored === "object" && stored !== null ? (stored as Record<string, unknown>)[key] : undefined;
    return typeof value === "string" ? value : null;
  } catch {
    return null;
  }
}

export function writeStoredScoreRefresh(key: string, runId: string | null): void {
  if (typeof window === "undefined") return;
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "{}");
    const stored = typeof parsed === "object" && parsed !== null ? (parsed as Record<string, string>) : {};
    if (runId === null) delete stored[key];
    else stored[key] = runId;
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(stored));
  } catch {
    /* Storage is optional: the server lookup still finds the running job. */
  }
}

/** Season shown by its starting year: "2026/2027", "2026-27" and "2026" all show "2026". */
export function formatSeasonStartYear(label: string | null | undefined): string {
  const text = (label ?? "").trim();
  const match = /^((?:19|20)\d{2})(?:\s*[/-]\s*(?:\d{2}|\d{4}))?$/.exec(text);
  return match ? match[1] : text;
}
