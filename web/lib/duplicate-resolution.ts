// Fixtures Resolve Duplicates: one matchday's governed duplicate resolution.
// Corrected fixtures reach the page through the fixture-day live events; this
// contract only reports the run and what it changed or left for the owner.

import { DISPLAY_TIME_ZONE } from "@/lib/display-date";

// AWAITING_EVIDENCE is revisited automatically; only OWNER_DECISION needs the owner.
export type ConflictDisposition = "AWAITING_EVIDENCE" | "OWNER_DECISION";

export type RemainingConflict = {
  fixture_ids: string[];
  disposition?: ConflictDisposition;
  refusal?: string | null;
  blockers: string[];
  warnings?: string[];
  fixtures: { fixture_id: string; kickoff_at: string; competition: string; home: string; away: string; status: string }[];
};

export type DuplicateResolutionResult = {
  status: string;
  resolved: number;
  outcomes: Record<string, number>;
  kickoff_corrections: { fixture_id?: string; status?: string; prior_kickoff_at?: string; kickoff_at?: string | null }[];
  aliases: { name: string; side: string }[];
  remaining: RemainingConflict[];
  dismissed: RemainingConflict[];
  dispositions: Record<string, number>;
  team_identity: { seeds?: number; evaluated?: number; eligible?: number; merged?: number };
  unexamined_clusters: number;
  cluster_errors: string[];
  duration_ms: number;
  affected_dates: string[];
};

export type DuplicateResolution = {
  run_id: string;
  status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
  date: string;
  timezone: string;
  competition_id?: string;
  reused: boolean;
  result?: DuplicateResolutionResult;
};

export class DuplicateResolutionError extends Error {
  constructor(message: string, readonly code?: string) { super(message); }
}

const STATUSES = new Set(["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]);
const list = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);
const count = (value: unknown) => (typeof value === "number" ? value : 0);

export function parseDuplicateResolution(value: unknown): DuplicateResolution {
  if (typeof value !== "object" || value === null) throw new Error("invalid duplicate resolution");
  const record = value as Record<string, unknown>;
  const { run_id: runId, status, date, timezone, competition_id: competitionId } = record;
  if (typeof runId !== "string" || typeof status !== "string" || !STATUSES.has(status) || typeof date !== "string" || typeof timezone !== "string") throw new Error("invalid duplicate resolution");
  const raw = record.result as Record<string, unknown> | undefined;
  const result: DuplicateResolutionResult | undefined = raw && typeof raw === "object" ? {
    status: String(raw.status ?? ""), resolved: count(raw.resolved),
    outcomes: (typeof raw.outcomes === "object" && raw.outcomes !== null ? raw.outcomes : {}) as Record<string, number>,
    kickoff_corrections: list(raw.kickoff_corrections), aliases: list(raw.aliases),
    remaining: list<RemainingConflict>(raw.remaining).map((item) => ({ ...item, blockers: list(item.blockers), fixtures: list(item.fixtures) })),
    dismissed: list<RemainingConflict>(raw.dismissed).map((item) => ({ ...item, blockers: list(item.blockers), fixtures: list(item.fixtures) })),
    dispositions: (typeof raw.dispositions === "object" && raw.dispositions !== null ? raw.dispositions : {}) as Record<string, number>,
    team_identity: (typeof raw.team_identity === "object" && raw.team_identity !== null ? raw.team_identity : {}) as DuplicateResolutionResult["team_identity"],
    unexamined_clusters: count(raw.unexamined_clusters), cluster_errors: list(raw.cluster_errors),
    duration_ms: count(raw.duration_ms), affected_dates: list(raw.affected_dates),
  } : undefined;
  return { run_id: runId, status: status as DuplicateResolution["status"], date, timezone, ...(typeof competitionId === "string" && competitionId ? { competition_id: competitionId } : {}), reused: record.reused === true, result };
}

export const duplicateResolutionFinished = (run: DuplicateResolution) => run.status === "SUCCEEDED" || run.status === "FAILED" || run.status === "CANCELLED";

async function call(path: string, init?: RequestInit): Promise<DuplicateResolution> {
  let response: Response;
  try {
    response = await fetch(`/admin/api/${path}`, { cache: "no-store", ...init, headers: { "Content-Type": "application/json", ...init?.headers } });
  } catch {
    throw new DuplicateResolutionError("The local API could not be reached. Check that it is running.", "network");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new DuplicateResolutionError(typeof body.error === "string" ? body.error : "Duplicate resolution failed. Try again.", body.code);
  return parseDuplicateResolution(body);
}

export const startDuplicateResolution = (date: string, signal?: AbortSignal, competitionId?: string) =>
  call("duplicate-resolution", { method: "POST", body: JSON.stringify({ date, timezone: DISPLAY_TIME_ZONE, ...(competitionId ? { competition_id: competitionId } : {}) }), signal });
export const duplicateResolution = (runId: string, signal?: AbortSignal) =>
  call(`duplicate-resolution/${encodeURIComponent(runId)}`, { signal });

export function duplicateResolutionMessage(run: DuplicateResolution): string {
  if (!duplicateResolutionFinished(run)) return run.reused ? "Duplicates for this day are already being resolved…" : "Resolving duplicates…";
  if (run.status !== "SUCCEEDED" || !run.result) return "Duplicate resolution could not finish. Nothing partial is shown as resolved; try again.";
  const result = run.result;
  const corrected = result.kickoff_corrections.filter((item) => item.status === "APPLIED" && item.kickoff_at !== item.prior_kickoff_at).length;
  const unresolved = result.kickoff_corrections.filter((item) => item.status === "UNRESOLVED").length;
  const parts = [`${result.resolved} ${result.resolved === 1 ? "conflict" : "conflicts"} resolved`];
  if (corrected) parts.push(`${corrected} ${corrected === 1 ? "kickoff" : "kickoffs"} corrected`);
  if (unresolved) parts.push(`${unresolved} ${unresolved === 1 ? "kickoff" : "kickoffs"} without enough evidence`);
  if (result.aliases.length) parts.push(`${result.aliases.length} ${result.aliases.length === 1 ? "alias" : "aliases"} reconciled`);
  const merged = count(result.team_identity.merged);
  if (merged) parts.push(`${merged} split ${merged === 1 ? "team" : "teams"} merged`);
  if (result.dismissed.length) parts.push(`${result.dismissed.length} proven separate ${result.dismissed.length === 1 ? "match" : "matches"} dismissed`);
  const owner = result.remaining.filter((item) => item.disposition === "OWNER_DECISION").length;
  const awaiting = result.remaining.length - owner;
  if (awaiting) parts.push(`${awaiting} awaiting evidence, rechecked automatically`);
  parts.push(owner ? `${owner} need your decision` : awaiting ? "none need you" : "none left");
  if (result.cluster_errors.length) parts.push(`${result.cluster_errors.length} failed and can be retried`);
  parts.push(`${(result.duration_ms / 1000).toFixed(1)} s`);
  return parts.join(" · ");
}
