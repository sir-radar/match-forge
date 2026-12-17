import { AdminRequestError, ContractError, failureFromException, failureFromResponse } from "@/lib/admin-errors";
import { parseSyncRun } from "@/lib/contracts";

// Resolution Center contract. Server pages parse with these functions; browser
// islands call the same-origin Admin bridge, never the private API directly.

type RecordValue = Record<string, unknown>;
export type Decision = { case_key: string; action: string; reason: string; candidate?: Record<string, string>; evidence_version?: string; request_id?: string; approved?: boolean };
export type Preview = { case_key: string; action: string; detail: RecordValue; candidate: Record<string, string>; reason: string; allowed: boolean; evidence_version: string; qualification: RecordValue };
export type CaseItem = RecordValue & { case_key: string; status: string; problem: string; next_step: string };
export type BulkCategory = "CONTEXTUAL_MATCH" | "NEEDS_REVIEW";
export type BulkOutcome = "READY" | "APPROVED" | "ALREADY_RESOLVED" | "NEEDS_INDIVIDUAL_REVIEW" | "FAILED";
type BulkCandidate = { home_team: string; away_team: string; competition: string; kickoff_at: string; identity_status: string; date_relation: string | null; competition_relation: string | null; orientation: string | null };
// The one association a bulk approval may confirm for an external case, from the backend.
export type BulkProposal = { category: BulkCategory | null; eligible: boolean; outcome: BulkOutcome; blocker: string | null; explanation: string | null; fixture_id: string | null; review_reason: string | null; candidate: BulkCandidate | null; candidate_count: number };
export type BatchOutcome = { case_key: string; status: "SUCCEEDED" | "BLOCKED"; outcome: BulkOutcome; error?: string };
// total_capped: History stops counting after 10,000 rows; total is then 10,001.
export type ResolutionPage = { items: CaseItem[]; page: number; page_size: number; total: number; total_capped?: boolean; counts: Record<string, number>; groups: RecordValue[]; scope?: string; blockers?: string[] };
type ActionOption = { value: Record<string, string>; label: string; basis: string };
export type GuidedAction = { action: string; label: string; effect: string; eligible: boolean; blocked_reason: string | null; approval_required: boolean; options?: ActionOption[]; fields?: string[] };
type Guidance = { problem: string; owner: string; recommended: GuidedAction | null; actions: GuidedAction[]; missing_evidence: string[]; auto_recoverable: boolean; approval_required: boolean; expected_impact: string; downstream: string; blockers: string[] };
export type CaseDetail = RecordValue & { case_key: string; status: string; evidence_version: string; guidance: Guidance };
type OverviewCategory = { key: string; label: string; count: number | null; description: string };
// OWNER: waits for the owner's decision. AUTOMATIC: a scheduled reconciler or recovery resolves it.
type PriorityDecision = "OWNER" | "AUTOMATIC";
export type OverviewPriority = { priority: number; tab: ResolutionView; filters: Record<string, string>; count: number; title: string; action: string; why: string; decision: PriorityDecision };
export type RecurrenceRateBucket = { recurrence_count: number; resolved_count: number; recurrence_rate: number | null; insufficient_history: boolean; target_rate?: number };
export type RecurrenceEvent = { entity_type: string; canonical_entity_key: string; recreating_event_id: string; provider_code: string | null; original_resolution_ref: string; recreating_operation: string; root_cause: string; detected_at: string };
export type RecurrenceSummary = { window_days: number; overall: RecurrenceRateBucket; by_entity_type: Record<string, RecurrenceRateBucket>; recent_recurrences: RecurrenceEvent[] };
export type WorkerHealth = { last_run_at?: string; last_success_at?: string; last_skipped_at?: string; last_status: string; last_duration_ms: number; runs_total: number; failures_total: number; skipped_locked_total?: number; remediated_total: number; remaining_unresolved: number; last_error?: string; running: boolean };
type Overview = { generated_at: string; scope: string; categories: OverviewCategory[]; priorities: OverviewPriority[]; errors: Record<string, { code: string; error: string; retryable: boolean }>; stale: Record<string, { checked_at: string; code: string }>; recurrence?: RecurrenceSummary | null; worker_health?: WorkerHealth | null };

export const resolutionViews = ["identity", "fixtures", "external", "missing", "results", "parity", "cutover", "history"] as const;
export type ResolutionView = (typeof resolutionViews)[number];

function fail(message: string): never { throw new ContractError(message); }
function record(value: unknown): RecordValue {
  if (value === null || typeof value !== "object" || Array.isArray(value)) fail("expected an object");
  return value as RecordValue;
}
function records(value: unknown): RecordValue[] {
  if (!Array.isArray(value)) fail("expected a list");
  return value.map(record);
}
function string(value: unknown, name: string): string {
  if (typeof value !== "string") fail(`${name} is missing`);
  return value;
}
function text(value: unknown): string { return typeof value === "string" && value.length ? value : "—"; }
function integer(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) fail("invalid count");
  return value;
}
function digest(value: unknown): string {
  if (typeof value !== "string" || !/^[a-f0-9]{64}$/.test(value)) fail("invalid evidence version");
  return value;
}

const OUTCOMES: readonly BulkOutcome[] = ["READY", "APPROVED", "ALREADY_RESOLVED", "NEEDS_INDIVIDUAL_REVIEW", "FAILED"];
function nullableText(value: unknown, name: string): string | null {
  if (value === null || value === undefined) return null;
  return string(value, name);
}

/** The listed case's bulk proposal, or null when the case has none. */
export function bulkProposal(item: CaseItem): BulkProposal | null {
  if (item.bulk === undefined) return null;
  const data = record(item.bulk);
  const category = data.category === null ? null : string(data.category, "bulk category");
  if (category !== null && category !== "CONTEXTUAL_MATCH" && category !== "NEEDS_REVIEW") fail("invalid bulk category");
  if (typeof data.eligible !== "boolean" || !OUTCOMES.includes(data.outcome as BulkOutcome)) fail("invalid bulk proposal");
  const candidate = data.candidate === null ? null : record(data.candidate);
  const fixture = nullableText(data.fixture_id, "proposed fixture");
  if (data.eligible && (!fixture || !candidate || category === null)) fail("eligible proposal without a fixture");
  return {
    category: category as BulkCategory | null, eligible: data.eligible, outcome: data.outcome as BulkOutcome,
    blocker: nullableText(data.blocker, "blocker"), explanation: nullableText(data.explanation, "explanation"),
    fixture_id: fixture, review_reason: nullableText(data.review_reason, "review reason"), candidate_count: integer(data.candidate_count),
    candidate: candidate && {
      home_team: text(candidate.home_team), away_team: text(candidate.away_team), competition: text(candidate.competition),
      kickoff_at: string(candidate.kickoff_at, "candidate kickoff"), identity_status: text(candidate.identity_status),
      date_relation: nullableText(candidate.date_relation, "date relation"), competition_relation: nullableText(candidate.competition_relation, "competition relation"),
      orientation: nullableText(candidate.orientation, "orientation"),
    },
  };
}
function outcome(value: unknown, fallback: BulkOutcome): BulkOutcome {
  if (value === undefined) return fallback;
  if (!OUTCOMES.includes(value as BulkOutcome)) fail("invalid batch outcome");
  return value as BulkOutcome;
}

export function parseResolutionPage(value: unknown): ResolutionPage {
  const data = record(value);
  const items = records(data.items).map((item) => {
    string(item.case_key, "case identity"); string(item.status, "case status");
    return { ...item, problem: typeof item.problem === "string" ? item.problem : "", next_step: typeof item.next_step === "string" ? item.next_step : "Review case" } as CaseItem;
  });
  const counts = Object.fromEntries(Object.entries(record(data.counts)).map(([key, count]) => [key, integer(count)]));
  const page = integer(data.page), size = integer(data.page_size), total = integer(data.total);
  if (Object.values(counts).reduce((sum, count) => sum + count, 0) !== total) fail("counts do not add up to the total");
  if (!page || ![20, 50, 100].includes(size) || items.length > size) fail("invalid pagination");
  if (data.scope !== undefined && typeof data.scope !== "string") fail("invalid scope");
  const groups = records(data.groups);
  if (groups.length > 100 || groups.some((group) => integer(group.count) < 1 || integer(group.count) > total)) fail("invalid groups");
  if (data.blockers !== undefined && (!Array.isArray(data.blockers) || data.blockers.some((item) => typeof item !== "string"))) fail("invalid blockers");
  return { items, page, page_size: size, total, total_capped: data.total_capped === true, counts, groups, scope: data.scope as string | undefined, blockers: data.blockers as string[] | undefined };
}

function parseAction(value: unknown): GuidedAction {
  const item = record(value);
  if (typeof item.eligible !== "boolean" || typeof item.approval_required !== "boolean") fail("invalid action");
  const options = item.options === undefined ? undefined : records(item.options).map((option) => ({
    value: Object.fromEntries(Object.entries(record(option.value)).map(([key, entry]) => [key, string(entry, "option value")])),
    label: string(option.label, "option label"), basis: string(option.basis, "option basis"),
  }));
  return { action: string(item.action, "action"), label: string(item.label, "action label"), effect: string(item.effect, "action effect"), eligible: item.eligible, blocked_reason: typeof item.blocked_reason === "string" ? item.blocked_reason : null, approval_required: item.approval_required, options, fields: Array.isArray(item.fields) ? item.fields.map((field) => string(field, "field")) : undefined };
}

function parseGuidance(value: unknown): Guidance {
  const data = record(value);
  const list = (entry: unknown) => (Array.isArray(entry) ? entry : fail("invalid list")).map((item) => string(item, "list entry"));
  return {
    problem: string(data.problem, "problem"), owner: string(data.owner, "owner"),
    recommended: data.recommended === null ? null : parseAction(data.recommended),
    actions: records(data.actions).map(parseAction),
    missing_evidence: list(data.missing_evidence), blockers: list(data.blockers),
    auto_recoverable: Boolean(data.auto_recoverable), approval_required: Boolean(data.approval_required),
    expected_impact: string(data.expected_impact, "impact"), downstream: string(data.downstream, "downstream"),
  };
}

export function parseCaseDetail(value: unknown, key: string): CaseDetail {
  const data = record(value);
  if (data.case_key !== key) fail("case identity mismatch");
  return { ...data, case_key: key, status: string(data.status, "status"), evidence_version: digest(data.evidence_version), guidance: parseGuidance(data.guidance) };
}

export function parseOverview(value: unknown): Overview {
  const data = record(value);
  const categories = records(data.categories).map((item) => ({ key: string(item.key, "key"), label: string(item.label, "label"), count: item.count === null ? null : integer(item.count), description: string(item.description, "description") }));
  const priorities = records(data.priorities).map((item) => {
    const tab = string(item.tab, "tab") as ResolutionView;
    if (!resolutionViews.includes(tab)) fail("unknown tab");
    return { priority: integer(item.priority), tab, filters: Object.fromEntries(Object.entries(record(item.filters)).map(([key, entry]) => [key, string(entry, "filter")])), count: integer(item.count), title: string(item.title, "title"), action: string(item.action, "action"), why: string(item.why, "why"), decision: (item.decision === "AUTOMATIC" ? "AUTOMATIC" : "OWNER") as PriorityDecision };
  });
  const errors = Object.fromEntries(Object.entries(record(data.errors)).map(([key, entry]) => { const error = record(entry); return [key, { code: string(error.code, "code"), error: string(error.error, "error"), retryable: Boolean(error.retryable) }]; }));
  const generated_at = string(data.generated_at, "generated_at");
  if (!Number.isFinite(Date.parse(generated_at))) fail("invalid overview timestamp");
  // Sections whose latest read failed show their last good counts, labelled stale.
  const stale = Object.fromEntries(Object.entries(data.stale === undefined ? {} : record(data.stale)).map(([key, entry]) => {
    const item = record(entry), checked_at = string(item.checked_at, "checked_at");
    if (!Number.isFinite(Date.parse(checked_at))) fail("invalid stale section timestamp");
    return [key, { checked_at, code: string(item.code, "code") }];
  }));
  const recurrence = parseRecurrence(data.recurrence);
  const worker_health = parseWorkerHealth(data.worker_health);
  return { generated_at, scope: string(data.scope, "scope"), categories, priorities, errors, stale, recurrence, worker_health };
}

function parseRecurrenceBucket(value: unknown): RecurrenceRateBucket {
  const item = record(value);
  const rate = item.recurrence_rate === null || item.recurrence_rate === undefined ? null : Number(item.recurrence_rate);
  if (rate !== null && !Number.isFinite(rate)) fail("invalid recurrence rate");
  return {
    recurrence_count: integer(item.recurrence_count),
    resolved_count: integer(item.resolved_count),
    recurrence_rate: rate,
    insufficient_history: Boolean(item.insufficient_history),
    target_rate: typeof item.target_rate === "number" ? item.target_rate : undefined,
  };
}

function parseRecurrence(value: unknown): RecurrenceSummary | null {
  if (value === undefined || value === null) return null;
  const data = record(value);
  const byEntity = Object.fromEntries(
    Object.entries(record(data.by_entity_type)).map(([key, entry]) => [key, parseRecurrenceBucket(entry)]),
  );
  const recent = records(data.recent_recurrences).map((item) => ({
    entity_type: string(item.entity_type, "entity_type"),
    canonical_entity_key: string(item.canonical_entity_key, "canonical_entity_key"),
    recreating_event_id: string(item.recreating_event_id, "recreating_event_id"),
    provider_code: nullableText(item.provider_code, "provider_code"),
    original_resolution_ref: string(item.original_resolution_ref, "original_resolution_ref"),
    recreating_operation: string(item.recreating_operation, "recreating_operation"),
    root_cause: string(item.root_cause, "root_cause"),
    detected_at: string(item.detected_at, "detected_at"),
  }));
  return { window_days: integer(data.window_days), overall: parseRecurrenceBucket(data.overall), by_entity_type: byEntity, recent_recurrences: recent };
}

function parseWorkerHealth(value: unknown): WorkerHealth | null {
  if (value === undefined || value === null) return null;
  const data = record(value);
  return {
    last_run_at: typeof data.last_run_at === "string" ? data.last_run_at : undefined,
    last_success_at: typeof data.last_success_at === "string" ? data.last_success_at : undefined,
    last_skipped_at: typeof data.last_skipped_at === "string" ? data.last_skipped_at : undefined,
    last_status: string(data.last_status, "last_status"),
    last_duration_ms: integer(data.last_duration_ms),
    runs_total: integer(data.runs_total),
    failures_total: integer(data.failures_total),
    skipped_locked_total: typeof data.skipped_locked_total === "number" ? integer(data.skipped_locked_total) : undefined,
    remediated_total: integer(data.remediated_total),
    remaining_unresolved: integer(data.remaining_unresolved),
    last_error: typeof data.last_error === "string" ? data.last_error : undefined,
    running: Boolean(data.running),
  };
}

function parsePreview(value: unknown): Preview {
  const data = record(value);
  if (typeof data.allowed !== "boolean") fail("invalid preview");
  const candidate = record(data.candidate);
  if (Object.values(candidate).some((entry) => typeof entry !== "string")) fail("invalid candidate");
  if (data.allowed !== (record(data.qualification).status === "QUALIFIED") || record(data.detail).case_key !== data.case_key) fail("preview proof mismatch");
  return { case_key: string(data.case_key, "case"), action: string(data.action, "action"), reason: string(data.reason, "reason"), candidate: candidate as Record<string, string>, detail: record(data.detail), allowed: data.allowed, qualification: record(data.qualification), evidence_version: digest(data.evidence_version) };
}
function bindPreview(value: unknown, decision: Decision): Preview {
  const data = parsePreview(value), expected = decision.candidate ?? {};
  if (data.case_key !== decision.case_key || data.action !== decision.action || data.reason !== decision.reason || Object.keys(data.candidate).length !== Object.keys(expected).length || Object.entries(data.candidate).some(([key, entry]) => expected[key] !== entry)) fail("preview inputs mismatch");
  return data;
}
function batchItems(value: unknown, decisions: Decision[]): RecordValue[] {
  const items = records(record(value).items);
  if (items.length !== decisions.length || new Set(items.map((item) => item.case_key)).size !== items.length || items.some((item) => !decisions.some((decision) => decision.case_key === item.case_key))) fail("batch case identities mismatch");
  return items;
}
function parseBatchPreview(value: unknown, decisions: Decision[]) {
  const previews: Preview[] = [], errors: { case_key: string; error: string; outcome: BulkOutcome }[] = [];
  for (const item of batchItems(value, decisions)) {
    if (item.status === "PREVIEWED") previews.push(bindPreview(item.preview, decisions.find((decision) => decision.case_key === item.case_key)!));
    else if (item.status === "BLOCKED" && typeof item.error === "string") errors.push({ case_key: String(item.case_key), error: item.error, outcome: outcome(item.outcome, "FAILED") });
    else fail("invalid batch preview result");
  }
  return { previews, errors };
}
function parseDecisionEvent(value: unknown, decision: Decision) {
  const data = record(value);
  if (data.request_id !== decision.request_id || data.case_key !== decision.case_key || data.action !== decision.action) fail("decision result mismatch; recheck history");
  return { ...data, detail: record(data.detail) };
}
function parseBatchResult(value: unknown, decisions: Decision[]) {
  const data = record(value), items = batchItems(value, decisions);
  const succeeded = items.filter((item) => item.status === "SUCCEEDED").length, blocked = items.filter((item) => item.status === "BLOCKED").length;
  if (integer(data.succeeded) !== succeeded || integer(data.blocked) !== blocked || succeeded + blocked !== items.length) fail("invalid batch totals");
  for (const item of items) {
    if (item.status === "SUCCEEDED") parseDecisionEvent(item.event, decisions.find((decision) => decision.case_key === item.case_key)!);
    else if (typeof item.error !== "string") fail("invalid blocked result");
  }
  const outcomes: BatchOutcome[] = items.map((item) => {
    const succeeded = item.status === "SUCCEEDED";
    const result = outcome(item.outcome, succeeded ? "APPROVED" : "FAILED");
    // An already-associated record is reported, not failed, whether or not it was rechecked.
    const valid = succeeded ? result === "APPROVED" || result === "ALREADY_RESOLVED" : result !== "APPROVED" && result !== "READY";
    if (!valid) fail("batch outcome contradicts its status");
    return { case_key: String(item.case_key), status: succeeded ? "SUCCEEDED" : "BLOCKED", outcome: result, error: typeof item.error === "string" ? item.error : undefined };
  });
  return { items, outcomes };
}
const BRIDGE = "/admin/api";

async function request<T>(path: string, parse: (value: unknown) => T, init: { signal?: AbortSignal; body?: unknown; token?: string } = {}): Promise<T> {
  if (path.startsWith("/") || path.includes("://") || /(^|\/)\.\.(\/|$)/.test(path)) {
    throw new AdminRequestError(failureFromResponse(400, { error: "Invalid resolution API path" }));
  }
  let response: Response;
  try {
    response = await fetch(`${BRIDGE}/${path}`, {
      cache: "no-store", signal: init.signal, method: init.body === undefined ? "GET" : "POST", credentials: "same-origin",
      headers: { Accept: "application/json", ...(init.body === undefined ? {} : { "Content-Type": "application/json" }), ...(init.token ? { Authorization: `Bearer ${init.token}` } : {}) },
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
    });
  } catch (error) {
    throw new AdminRequestError(failureFromException(error));
  }
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) throw new AdminRequestError(failureFromResponse(response.status, body));
  try {
    return parse(body);
  } catch (error) {
    // Any shape violation is a release mismatch, never an empty result.
    throw new AdminRequestError(failureFromException(error instanceof ContractError ? error : new ContractError(error instanceof Error ? error.message : "invalid response")));
  }
}

export const resolutionApi = {
  detail: (key: string, signal?: AbortSignal) => request(`resolution/detail?case_key=${encodeURIComponent(key)}`, (value) => parseCaseDetail(value, key), { signal }),
  preview: (decision: Decision, signal?: AbortSignal) => request("resolution/preview", (value) => bindPreview(value, decision), { signal, body: decision }),
  apply: (decision: Decision, token: string) => request("resolution/apply", (value) => parseDecisionEvent(value, decision), { body: decision, token }),
  batchPreview: (decisions: Decision[], signal?: AbortSignal) => request("resolution/batch-preview", (value) => parseBatchPreview(value, decisions), { signal, body: { requests: decisions } }),
  batchApply: (decisions: Decision[], token: string) => request("resolution/batch-apply", (value) => parseBatchResult(value, decisions), { body: { requests: decisions }, token }),
  recoverResult: (fixtureId: string) => request("sync/result-recovery", parseSyncRun, { body: { fixture_id: fixtureId } }),
  run: (runId: string, signal?: AbortSignal) => request(`sync-runs/${encodeURIComponent(runId)}`, parseSyncRun, { signal }),
};
