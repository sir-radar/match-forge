import { AdminRequestError, ContractError, failureFromException, failureFromResponse } from "@/lib/admin-errors";
import { parseSyncRun } from "@/lib/contracts";

// Resolution Center contract. Server pages parse with these functions; browser
// islands call the same-origin Admin bridge, never the private API directly.

export type RecordValue = Record<string, unknown>;
export type Decision = { case_key: string; action: string; reason: string; candidate?: Record<string, string>; evidence_version?: string; request_id?: string; approved?: boolean };
export type Preview = { case_key: string; action: string; detail: RecordValue; candidate: Record<string, string>; reason: string; allowed: boolean; evidence_version: string; qualification: RecordValue };
export type CaseItem = RecordValue & { case_key: string; status: string; problem: string; next_step: string };
export type ResolutionPage = { items: CaseItem[]; page: number; page_size: number; total: number; counts: Record<string, number>; groups: RecordValue[]; scope?: string; blockers?: string[] };
export type ActionOption = { value: Record<string, string>; label: string; basis: string };
export type GuidedAction = { action: string; label: string; effect: string; eligible: boolean; blocked_reason: string | null; approval_required: boolean; options?: ActionOption[]; fields?: string[] };
export type Guidance = { problem: string; owner: string; recommended: GuidedAction | null; actions: GuidedAction[]; missing_evidence: string[]; auto_recoverable: boolean; approval_required: boolean; expected_impact: string; downstream: string; blockers: string[] };
export type CaseDetail = RecordValue & { case_key: string; status: string; evidence_version: string; guidance: Guidance };
export type OverviewCategory = { key: string; label: string; count: number | null; description: string };
export type OverviewPriority = { priority: number; tab: ResolutionView; filters: Record<string, string>; count: number; title: string; action: string; why: string };
export type Overview = { generated_at: string; scope: string; categories: OverviewCategory[]; priorities: OverviewPriority[]; errors: Record<string, { code: string; error: string; retryable: boolean }> };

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
export function text(value: unknown): string { return typeof value === "string" && value.length ? value : "—"; }
function integer(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) fail("invalid count");
  return value;
}
function digest(value: unknown): string {
  if (typeof value !== "string" || !/^[a-f0-9]{64}$/.test(value)) fail("invalid evidence version");
  return value;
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
  return { items, page, page_size: size, total, counts, groups, scope: data.scope as string | undefined, blockers: data.blockers as string[] | undefined };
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

export function parseGuidance(value: unknown): Guidance {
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
    return { priority: integer(item.priority), tab, filters: Object.fromEntries(Object.entries(record(item.filters)).map(([key, entry]) => [key, string(entry, "filter")])), count: integer(item.count), title: string(item.title, "title"), action: string(item.action, "action"), why: string(item.why, "why") };
  });
  const errors = Object.fromEntries(Object.entries(record(data.errors)).map(([key, entry]) => { const error = record(entry); return [key, { code: string(error.code, "code"), error: string(error.error, "error"), retryable: Boolean(error.retryable) }]; }));
  const generated_at = string(data.generated_at, "generated_at");
  if (!Number.isFinite(Date.parse(generated_at))) fail("invalid overview timestamp");
  return { generated_at, scope: string(data.scope, "scope"), categories, priorities, errors };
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
  const previews: Preview[] = [], errors: { case_key: string; error: string }[] = [];
  for (const item of batchItems(value, decisions)) {
    if (item.status === "PREVIEWED") previews.push(bindPreview(item.preview, decisions.find((decision) => decision.case_key === item.case_key)!));
    else if (item.status === "BLOCKED" && typeof item.error === "string") errors.push({ case_key: String(item.case_key), error: item.error });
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
  return { items };
}
const BRIDGE = "/admin/api";

async function request<T>(path: string, parse: (value: unknown) => T, init: { signal?: AbortSignal; body?: unknown; token?: string } = {}): Promise<T> {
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
  run: (runId: string, signal?: AbortSignal) => request(`sync-runs/${runId}`, parseSyncRun, { signal }),
};
