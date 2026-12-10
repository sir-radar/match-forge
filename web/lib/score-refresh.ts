// Fixtures score refresh: recovery of missing scores for one local matchday.
// Scores themselves arrive through the fixture-day live events; this contract
// only reports the refresh job and where each fixture stands afterwards.

export type ScoreRefreshState = "VERIFIED" | "UNRESOLVED" | "CONFLICTING" | "TEMPORARILY_UNAVAILABLE" | "IN_PROGRESS" | "UPCOMING" | "NOT_PLAYED";

export type ScoreRefresh = {
  run_id: string;
  status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
  date: string;
  timezone: string;
  competition_id?: string;
  reused: boolean;
  recovered?: number;
  states?: Partial<Record<ScoreRefreshState, number>>;
};

const STATUSES = new Set(["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]);

export function parseScoreRefresh(value: unknown): ScoreRefresh {
  if (typeof value !== "object" || value === null) throw new Error("invalid score refresh");
  const record = value as Record<string, unknown>;
  const { run_id: runId, status, date, timezone, competition_id: competitionId, reused, recovered, states } = record;
  if (typeof runId !== "string" || typeof status !== "string" || !STATUSES.has(status) || typeof date !== "string" || typeof timezone !== "string") throw new Error("invalid score refresh");
  const counts: Partial<Record<ScoreRefreshState, number>> = {};
  if (typeof states === "object" && states !== null) {
    for (const [key, count] of Object.entries(states)) if (typeof count === "number") counts[key as ScoreRefreshState] = count;
  }
  return { run_id: runId, status: status as ScoreRefresh["status"], date, timezone, ...(typeof competitionId === "string" && competitionId ? { competition_id: competitionId } : {}), reused: reused === true, recovered: typeof recovered === "number" ? recovered : undefined, states: counts };
}

export function scoreRefreshFinished(refresh: ScoreRefresh): boolean {
  return refresh.status === "SUCCEEDED" || refresh.status === "FAILED" || refresh.status === "CANCELLED";
}

export function scoreRefreshMessage(refresh: ScoreRefresh): string {
  if (!scoreRefreshFinished(refresh)) return refresh.reused ? "Score refresh already running for this day…" : "Refreshing scores…";
  if (refresh.status !== "SUCCEEDED") return "Score refresh could not finish. Scores will keep updating automatically.";
  const states = refresh.states ?? {};
  const parts = [`${refresh.recovered ?? 0} ${refresh.recovered === 1 ? "score" : "scores"} recovered`];
  const add = (count: number | undefined, label: string) => { if (count) parts.push(`${count} ${label}`); };
  add(states.UNRESOLVED, "still missing");
  add(states.CONFLICTING, "conflicting");
  add(states.TEMPORARILY_UNAVAILABLE, "temporarily unavailable");
  add(states.IN_PROGRESS, "still in play");
  return parts.join(" · ");
}
