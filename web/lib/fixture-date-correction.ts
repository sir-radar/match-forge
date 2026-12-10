// Fixtures Correct Fixture Dates: one matchday's governed fixture date correction.
// Relocated fixtures arrive on both source and destination days via live product
// events; this contract tracks the run and its structured execution summary.

import { DISPLAY_TIME_ZONE } from "@/lib/display-date";

export type DateCorrectionDisposition = "AWAITING_EVIDENCE" | "OWNER_DECISION";

export type FixtureRelocation = {
  fixture_id: string;
  representative_fixture_id?: string;
  home: string;
  away: string;
  competition: string;
  old_kickoff_at: string;
  new_kickoff_at: string;
  old_matchday: string;
  new_matchday: string;
  authority: string;
  action: "RELOCATED" | "CONSOLIDATED";
};

export type UnresolvedDateCase = {
  fixture_id: string;
  home: string;
  away: string;
  competition: string;
  kickoff_at: string;
  disposition: DateCorrectionDisposition;
  reason: string;
};

export type FixtureDateCorrectionResult = {
  status: string;
  fixtures_examined: number;
  awaiting_results_examined: number;
  awaiting_results_resolved: number;
  incorrectly_dated_identified: number;
  relocated: number;
  duplicates_consolidated: number;
  missing_results_recovered: number;
  statuses_corrected: number;
  confirmed_correct: number;
  inconclusive_unverified: number;
  awaiting_evidence: number;
  owner_intervention_required: number;
  unique_fixtures_remediated: number;
  duration_ms: number;
  relocations: FixtureRelocation[];
  unresolved_cases: UnresolvedDateCase[];
  affected_dates: string[];
  provider_errors: Record<string, string>;
  errors: string[];
};

export type FixtureDateCorrection = {
  run_id: string;
  status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
  date: string;
  timezone: string;
  competition_id?: string;
  reused: boolean;
  result?: FixtureDateCorrectionResult;
};

class FixtureDateCorrectionError extends Error {
  constructor(message: string, readonly code?: string) { super(message); }
}

const STATUSES = new Set(["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]);
const list = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);
const count = (value: unknown) => (typeof value === "number" ? value : 0);
const stringMap = (value: unknown): Record<string, string> => {
  if (typeof value !== "object" || value === null) return {};
  const entries = Object.entries(value as Record<string, unknown>).map(([k, v]) => [k, String(v)]);
  return Object.fromEntries(entries);
};

export function parseFixtureDateCorrection(value: unknown): FixtureDateCorrection {
  if (typeof value !== "object" || value === null) throw new Error("invalid fixture date correction");
  const record = value as Record<string, unknown>;
  const { run_id: runId, status, date, timezone, competition_id: competitionId } = record;
  if (typeof runId !== "string" || typeof status !== "string" || !STATUSES.has(status) || typeof date !== "string" || typeof timezone !== "string") {
    throw new Error("invalid fixture date correction");
  }
  const raw = record.result as Record<string, unknown> | undefined;
  const result: FixtureDateCorrectionResult | undefined = raw && typeof raw === "object" ? {
    status: String(raw.status ?? ""),
    fixtures_examined: count(raw.fixtures_examined),
    awaiting_results_examined: count(raw.awaiting_results_examined),
    awaiting_results_resolved: count(raw.awaiting_results_resolved),
    incorrectly_dated_identified: count(raw.incorrectly_dated_identified),
    relocated: count(raw.relocated),
    duplicates_consolidated: count(raw.duplicates_consolidated),
    missing_results_recovered: count(raw.missing_results_recovered),
    statuses_corrected: count(raw.statuses_corrected),
    confirmed_correct: count(raw.confirmed_correct),
    inconclusive_unverified: count(raw.inconclusive_unverified),
    awaiting_evidence: count(raw.awaiting_evidence),
    owner_intervention_required: count(raw.owner_intervention_required),
    unique_fixtures_remediated: count(raw.unique_fixtures_remediated),
    duration_ms: count(raw.duration_ms),
    relocations: list<FixtureRelocation>(raw.relocations),
    unresolved_cases: list<UnresolvedDateCase>(raw.unresolved_cases),
    affected_dates: list<string>(raw.affected_dates),
    provider_errors: stringMap(raw.provider_errors),
    errors: list<string>(raw.errors),
  } : undefined;
  return { run_id: runId, status: status as FixtureDateCorrection["status"], date, timezone, ...(typeof competitionId === "string" && competitionId ? { competition_id: competitionId } : {}), reused: record.reused === true, result };
}

export const fixtureDateCorrectionFinished = (run: FixtureDateCorrection) =>
  run.status === "SUCCEEDED" || run.status === "FAILED" || run.status === "CANCELLED";

async function call(path: string, init?: RequestInit): Promise<FixtureDateCorrection> {
  let response: Response;
  try {
    response = await fetch(`/admin/api/${path}`, { cache: "no-store", ...init, headers: { "Content-Type": "application/json", ...init?.headers } });
  } catch {
    throw new FixtureDateCorrectionError("The local API could not be reached. Check that it is running.", "network");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new FixtureDateCorrectionError(typeof body.error === "string" ? body.error : "Fixture date correction failed. Try again.", body.code);
  return parseFixtureDateCorrection(body);
}

export const startFixtureDateCorrection = (date: string, signal?: AbortSignal, competitionId?: string) =>
  call("fixture-date-correction", { method: "POST", body: JSON.stringify({ date, timezone: DISPLAY_TIME_ZONE, ...(competitionId ? { competition_id: competitionId } : {}) }), signal });

export const fixtureDateCorrection = (runId: string, signal?: AbortSignal) =>
  call(`fixture-date-correction/${encodeURIComponent(runId)}`, { signal });

export function fixtureDateCorrectionMessage(run: FixtureDateCorrection): string {
  if (!fixtureDateCorrectionFinished(run)) {
    return run.reused ? "Fixture dates for this day are already being checked…" : "Correcting fixture dates…";
  }
  if (run.status !== "SUCCEEDED" || !run.result) {
    return "Fixture date correction could not finish. No unresolved fixture is shown as corrected; try again.";
  }
  const r = run.result;
  const parts = [`${r.fixtures_examined} examined`];
  if (r.awaiting_results_examined) {
    parts.push(`${r.awaiting_results_resolved}/${r.awaiting_results_examined} awaiting results resolved`);
  }
  parts.push(`${r.incorrectly_dated_identified} wrong-day identified`, `${r.relocated} relocated`);
  if (r.duplicates_consolidated) parts.push(`${r.duplicates_consolidated} consolidated`);
  if (r.missing_results_recovered) parts.push(`${r.missing_results_recovered} ${r.missing_results_recovered === 1 ? "result" : "results"} recovered`);
  if (r.statuses_corrected) parts.push(`${r.statuses_corrected} ${r.statuses_corrected === 1 ? "status" : "statuses"} corrected`);
  parts.push(`${r.confirmed_correct} confirmed correct`);
  if (r.inconclusive_unverified) parts.push(`${r.inconclusive_unverified} unverified`);
  if (r.awaiting_evidence) parts.push(`${r.awaiting_evidence} awaiting evidence`);
  if (r.owner_intervention_required) parts.push(`${r.owner_intervention_required} need owner review`);
  if (Object.keys(r.provider_errors).length) parts.push("partial provider errors");
  parts.push(`${(r.duration_ms / 1000).toFixed(1)} s`);
  return parts.join(" · ");
}

const REASON_TEXT: Record<string, string> = {
  CONFLICTING_EVIDENCE: "Authoritative providers disagree; awaiting stronger corroboration",
  CONFLICTING_GOVERNED_KICKOFFS: "Two governed schedule records disagree",
  WITNESS_FINAL_SCORE_DISAGREES: "Final score at alternate kickoff disagrees with stored score",
  MISSING_RESULT_NO_ALTERNATE_DATE: "Result not yet available; no evidence places fixture on another date",
  POSTPONED_NO_REPLACEMENT_DATE: "Postponed without a confirmed replacement date",
  NO_QUALIFIED_EVIDENCE: "No qualified exact kickoff evidence yet",
  BACKSTOP_REFUSED: "Dependent forecast or prediction safety check refused relocation",
  KICKOFF_CHANGED_CONCURRENTLY: "Fixture changed concurrently; retry to re-evaluate",
  DATE_ONLY_PLACEHOLDER: "Date-only kickoff awaiting exact time confirmation",
  OUTSIDE_SEASON_BOUNDS: "Kickoff sits outside recorded season bounds; awaiting evidence",
  IMPOSSIBLE_SCHEDULE_UNCORROBORATED_PLACEHOLDER: "Uncorroborated placeholder schedule conflicts with Soccerway-verified matchdays; awaiting replacement date",
};

export function explainDateReason(code: string): string {
  const key = code.split(":")[0];
  return REASON_TEXT[key] ?? code;
}
