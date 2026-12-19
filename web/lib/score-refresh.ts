// Fixtures score refresh: refreshes the scores of existing fixtures of one local
// matchday, optionally one competition. It never acquires fixtures or competitions.
// Scores arrive through the fixture-day live events; this contract reports the job,
// its safe progress and how it ended. Provider diagnostics are never part of it.

type ScoreRefreshState = "VERIFIED" | "UNRESOLVED" | "CONFLICTING" | "TEMPORARILY_UNAVAILABLE" | "IN_PROGRESS" | "UPCOMING" | "NOT_PLAYED";

type ScoreRefreshExecutionStatus = "SUCCEEDED" | "PARTIAL" | "FAILED";
type ScoreRefreshCoverageStatus = "COMPLETE" | "INCOMPLETE" | "BLOCKED";

type ScoreRefreshAffectedFixture = {
  fixture_id: string;
  fixture_name: string;
  competition_name?: string;
  issue_type: string;
  issue_label?: string;
};

export type ScoreRefreshRepair = {
  worker: string;
  status: string;
  run_id?: string;
  issue_types?: string[];
  fixture_count?: number;
  failure_reason?: string;
  affected_fixtures?: ScoreRefreshAffectedFixture[];
};

type ScoreRefreshFixtureOutcome = {
  disposition: string;
  fixture_name?: string;
  reason?: string;
  consensus_applied?: boolean;
  repair_worker?: string;
  repair_status?: string;
};

type ScoreRefreshProblemFixture = {
  fixture_id: string;
  fixture_name: string;
  disposition: string;
  reason?: string;
};

type ScoreRefreshProgress = {
  phase?: "EVIDENCE" | "PROVIDERS" | "SUMMARY";
  fixtures_in_scope?: number;
  providers_total?: number;
  providers_completed?: number;
};

type ScoreRefreshResult = {
  outcome?: "COMPLETE" | "PARTIAL" | "FAILED";
  execution_status?: ScoreRefreshExecutionStatus;
  coverage_status?: ScoreRefreshCoverageStatus;
  selected?: number;
  resolved?: number;
  refreshed?: number;
  no_new_score?: number;
  unresolved?: number;
  failed?: number;
  unresolved_associations?: number;
  consensus_applied?: number;
  waiting_for_verification?: number;
  waiting_for_repair?: number;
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
  execution_status?: ScoreRefreshExecutionStatus;
  coverage_status?: ScoreRefreshCoverageStatus;
  states?: Partial<Record<ScoreRefreshState, number>>;
  progress?: ScoreRefreshProgress;
  result?: ScoreRefreshResult;
  repairs?: ScoreRefreshRepair[];
  fixture_outcomes?: Record<string, ScoreRefreshFixtureOutcome>;
  problem_fixtures?: ScoreRefreshProblemFixture[];
};

export const SCORE_REFRESH_DESCRIPTION = "Refreshes scores for Awaiting Results fixtures using available score providers. Does not acquire new fixtures or competitions.";
export const NO_AWAITING_RESULTS_MESSAGE = "No fixtures are currently awaiting results for this day.";
export function noAwaitingResultsMessage(competitionName?: string): string {
  return competitionName ? `No fixtures are currently awaiting results for ${competitionName}.` : NO_AWAITING_RESULTS_MESSAGE;
}

const STATUSES = new Set(["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]);
const PHASES = new Set(["EVIDENCE", "PROVIDERS", "SUMMARY"]);
const OUTCOMES = new Set(["COMPLETE", "PARTIAL", "FAILED"]);
const EXECUTION_STATUSES = new Set<ScoreRefreshExecutionStatus>(["SUCCEEDED", "PARTIAL", "FAILED"]);
const COVERAGE_STATUSES = new Set<ScoreRefreshCoverageStatus>(["COMPLETE", "INCOMPLETE", "BLOCKED"]);

function counts<T extends Record<string, unknown>>(value: unknown, enumKey: string, allowed: Set<string>): T | undefined {
  if (typeof value !== "object" || value === null) return undefined;
  const parsed: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    if (key === enumKey) { if (typeof item === "string" && allowed.has(item)) parsed[key] = item; }
    else if (key === "execution_status") { if (typeof item === "string" && EXECUTION_STATUSES.has(item as ScoreRefreshExecutionStatus)) parsed[key] = item; }
    else if (key === "coverage_status") { if (typeof item === "string" && COVERAGE_STATUSES.has(item as ScoreRefreshCoverageStatus)) parsed[key] = item; }
    else if (typeof item === "number" && Number.isInteger(item) && item >= 0) parsed[key] = item;
  }
  return Object.keys(parsed).length ? (parsed as T) : undefined;
}

function parseStateCounts(states: unknown): Partial<Record<ScoreRefreshState, number>> {
  const stateCounts: Partial<Record<ScoreRefreshState, number>> = {};
  if (typeof states === "object" && states !== null) {
    for (const [key, count] of Object.entries(states)) {
      if (typeof count === "number") stateCounts[key as ScoreRefreshState] = count;
    }
  }
  return stateCounts;
}

function parseRepairs(repairs: unknown): ScoreRefreshRepair[] | undefined {
  if (!Array.isArray(repairs)) return undefined;
  const valid = repairs.filter((r): r is ScoreRefreshRepair =>
    typeof r === "object" && r !== null && typeof (r as ScoreRefreshRepair).worker === "string" && typeof (r as ScoreRefreshRepair).status === "string");
  return valid.length > 0 ? valid : undefined;
}

function parseFixtureOutcomes(fixtureOutcomes: unknown): Record<string, ScoreRefreshFixtureOutcome> | undefined {
  if (typeof fixtureOutcomes !== "object" || fixtureOutcomes === null) return undefined;
  const entries = Object.entries(fixtureOutcomes).filter(
    ([, v]) => typeof v === "object" && v !== null && typeof (v as ScoreRefreshFixtureOutcome).disposition === "string",
  ) as [string, ScoreRefreshFixtureOutcome][];
  return entries.length > 0 ? Object.fromEntries(entries) : undefined;
}

function parseProblemFixtures(problemFixtures: unknown): ScoreRefreshProblemFixture[] | undefined {
  if (!Array.isArray(problemFixtures)) return undefined;
  const valid = problemFixtures.filter(
    (p): p is ScoreRefreshProblemFixture =>
      typeof p === "object" && p !== null && typeof (p as ScoreRefreshProblemFixture).fixture_name === "string",
  );
  return valid.length > 0 ? valid : undefined;
}

export function parseScoreRefresh(value: unknown): ScoreRefresh {
  if (typeof value !== "object" || value === null) throw new Error("invalid score refresh");
  const record = value as Record<string, unknown>;
  const {
    run_id: runId, status, date, timezone, competition_id: competitionId,
    reused, recovered, states, progress, result, execution_status: execStatus,
    coverage_status: covStatus, repairs, fixture_outcomes: fixtureOutcomes, problem_fixtures: problemFixtures,
  } = record;
  if (typeof runId !== "string" || typeof status !== "string" || !STATUSES.has(status) || typeof date !== "string" || typeof timezone !== "string") throw new Error("invalid score refresh");
  const parsedProgress = counts<ScoreRefreshProgress>(progress, "phase", PHASES);
  const parsedResult = counts<ScoreRefreshResult>(result, "outcome", OUTCOMES);
  const parsedExec = typeof execStatus === "string" && EXECUTION_STATUSES.has(execStatus as ScoreRefreshExecutionStatus)
    ? (execStatus as ScoreRefreshExecutionStatus) : parsedResult?.execution_status;
  const parsedCov = typeof covStatus === "string" && COVERAGE_STATUSES.has(covStatus as ScoreRefreshCoverageStatus)
    ? (covStatus as ScoreRefreshCoverageStatus) : parsedResult?.coverage_status;
  const parsedRepairs = parseRepairs(repairs);
  const parsedOutcomes = parseFixtureOutcomes(fixtureOutcomes);
  const parsedProblems = parseProblemFixtures(problemFixtures);
  return {
    run_id: runId, status: status as ScoreRefresh["status"], date, timezone,
    ...(typeof competitionId === "string" && competitionId ? { competition_id: competitionId } : {}),
    reused: reused === true, recovered: typeof recovered === "number" ? recovered : undefined, states: parseStateCounts(states),
    ...(parsedExec ? { execution_status: parsedExec } : {}),
    ...(parsedCov ? { coverage_status: parsedCov } : {}),
    ...(parsedProgress ? { progress: parsedProgress } : {}),
    ...(parsedResult ? { result: parsedResult } : {}),
    ...(parsedRepairs ? { repairs: parsedRepairs } : {}),
    ...(parsedOutcomes ? { fixture_outcomes: parsedOutcomes } : {}),
    ...(parsedProblems ? { problem_fixtures: parsedProblems } : {}),
  };
}

export function scoreRefreshFinished(refresh: ScoreRefresh): boolean {
  return refresh.status === "SUCCEEDED" || refresh.status === "FAILED" || refresh.status === "CANCELLED";
}

type ScoreRefreshScope = { date: string; competitionName?: string };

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

/** Running message: scope, current step, awaiting-result fixtures checked, providers completed. */
export function scoreRefreshProgressMessage(refresh: ScoreRefresh | null, scope?: ScoreRefreshScope, dateLabel: (date: string) => string = (d) => d): string {
  const where = scopeLabel(scope, dateLabel);
  const head = `Refreshing awaiting-result scores${where ? ` · ${where}` : ""}`;
  const progress = refresh?.progress;
  if (!refresh || !progress?.phase) {
    return refresh?.reused ? `${head} · joined the refresh already running` : `${head} · queued`;
  }
  const parts = [head, PHASE_LABEL[progress.phase]];
  if (progress.fixtures_in_scope !== undefined) parts.push(plural(progress.fixtures_in_scope, "awaiting-result fixture"));
  if (progress.providers_total) parts.push(`${progress.providers_completed ?? 0} of ${plural(progress.providers_total, "provider")} done`);
  return parts.join(" · ");
}

const RESOLVED_DISPOSITIONS = new Set(["SCORE_UPDATED", "ALREADY_CORRECT", "CONSENSUS_APPLIED", "NOT_YET_PLAYED", "NOT_APPLICABLE"]);

function representativeProblemNames(refresh: ScoreRefresh, fixtureNames?: Record<string, string>): string[] {
  if (refresh.problem_fixtures && refresh.problem_fixtures.length > 0) {
    return refresh.problem_fixtures.map((p) => p.fixture_name || fixtureNames?.[p.fixture_id] || p.fixture_id);
  }
  if (!refresh.fixture_outcomes) return [];
  const names: string[] = [];
  for (const [fid, outcome] of Object.entries(refresh.fixture_outcomes)) {
    if (RESOLVED_DISPOSITIONS.has(outcome.disposition)) continue;
    names.push(outcome.fixture_name || fixtureNames?.[fid] || fid);
  }
  return names;
}

const DISPOSITION_REASON_LABEL: Record<string, string> = {
  IDENTITY_UNRESOLVED: "identity unverified",
  AMBIGUOUS_MATCH: "ambiguous provider match",
  PROVIDER_HAS_NO_SCORE: "no score published yet",
  PROVIDER_UNAVAILABLE: "provider unavailable",
  PROVIDER_RATE_LIMITED: "provider rate-limited",
  PROVIDER_DISABLED: "providers disabled",
  WAITING_FOR_VERIFICATION: "awaiting conflict verification",
  WAITING_FOR_REPAIR: "queued for repair",
  NO_PROVIDER_RECORD: "no provider record",
};

function unresolvedReasonBreakdown(refresh: ScoreRefresh): string[] {
  const counts = new Map<string, number>();
  const addReason = (disposition: string, reason?: string) => {
    let label = DISPOSITION_REASON_LABEL[disposition];
    if (!label) return;
    if (reason && reason.toLowerCase().includes("verified mapping")) {
      label = "no provider mapping";
    } else if (reason && reason.toLowerCase().includes("outside active providers")) {
      label = "outside provider window";
    }
    counts.set(label, (counts.get(label) ?? 0) + 1);
  };
  if (refresh.problem_fixtures && refresh.problem_fixtures.length > 0) {
    for (const p of refresh.problem_fixtures) {
      addReason(p.disposition, p.reason);
    }
  } else if (refresh.fixture_outcomes) {
    for (const outcome of Object.values(refresh.fixture_outcomes)) {
      if (RESOLVED_DISPOSITIONS.has(outcome.disposition)) continue;
      addReason(outcome.disposition, outcome.reason);
    }
  }
  return [...counts.entries()].map(([label, count]) => `${count} ${label}`);
}

export function scoreRefreshMessage(refresh: ScoreRefresh, fixtureNames?: Record<string, string>): string {
  if (!scoreRefreshFinished(refresh)) return refresh.reused ? "Score refresh already running for this day…" : "Refreshing awaiting-result scores…";
  if (refresh.status !== "SUCCEEDED") return "Score refresh could not finish. Scores will keep updating automatically.";
  const result = refresh.result;
  if (result?.outcome === "FAILED") return "No score provider could be reached. Scores will keep updating automatically.";
  const states = refresh.states ?? {};
  const parts: string[] = [];
  if (result?.selected !== undefined) parts.push(`${plural(result.selected, "awaiting-result fixture")} checked`);
  parts.push(`${refresh.recovered ?? 0} ${refresh.recovered === 1 ? "score" : "scores"} updated`);
  const add = (count: number | undefined, label: string) => { if (count) parts.push(`${count} ${label}`); };
  if (result) {
    add(result.no_new_score, "with no new score");
    add(result.consensus_applied, result.consensus_applied === 1 ? "consensus score awaiting verification" : "consensus scores awaiting verification");
    add(result.failed, "failed");
    add(result.unresolved, "still unresolved");
    add(result.unresolved_associations, result.unresolved_associations === 1 ? "provider result not matched to a fixture" : "provider results not matched to a fixture");
    add(result.temporarily_unavailable, "temporarily unavailable");
    add(result.skipped, "skipped (already settled or ineligible)");
    if (result.outcome === "PARTIAL" && result.providers_failed) parts.push(`${plural(result.providers_failed, "provider")} unavailable — partial refresh`);
    const repairs = refresh.repairs ?? [];
    const queued = repairs.filter((r) => r.status === "DISPATCHED").length;
    const active = repairs.filter((r) => r.status === "ALREADY_ACTIVE").length;
    const failed = repairs.filter((r) => r.status === "DISPATCH_FAILED").length;
    add(queued, queued === 1 ? "background repair queued" : "background repairs queued");
    add(active, active === 1 ? "background repair active" : "background repairs active");
    add(failed, failed === 1 ? "repair dispatch failed" : "repair dispatches failed");
    const reasons = unresolvedReasonBreakdown(refresh);
    if (reasons.length > 0) parts.push(`Reasons: ${reasons.join(", ")}`);
    const problemNames = representativeProblemNames(refresh, fixtureNames);
    if (problemNames.length > 0) {
      const shown = problemNames.slice(0, 3).join(", ");
      const extra = problemNames.length > 3 ? ` (+${problemNames.length - 3} more)` : "";
      parts.push(`Affected: ${shown}${extra}`);
    }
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
  const cov = refresh.coverage_status ?? result?.coverage_status;
  if (cov && cov !== "COMPLETE") return true;
  if (result) {
    return (
      result.outcome !== "COMPLETE"
      || Boolean(
        result.unresolved
        || result.unresolved_associations
        || result.temporarily_unavailable
        || result.consensus_applied
        || result.waiting_for_verification
        || result.waiting_for_repair
      )
    );
  }
  return Boolean(refresh.states?.UNRESOLVED || refresh.states?.CONFLICTING || refresh.states?.TEMPORARILY_UNAVAILABLE);
}

// Polling backs off: quick feedback first, then little load while providers run.
const SCORE_REFRESH_POLL_SCHEDULE_MS = [2000, 3000, 5000, 8000];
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
