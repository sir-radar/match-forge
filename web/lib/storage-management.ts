import { ApiError } from "@/lib/api";

const base = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080";

type Classification = "PROTECTED" | "REVIEW_REQUIRED" | "ELIGIBLE";
export type StorageActionName = "DELETE" | "QUARANTINE" | "RESTORE" | "PURGE";
export type ManagedResource = {
  resource_id: string; backend: "postgres" | "filesystem" | "git"; kind: string; name: string; location: string;
  identity_key: string; purpose: string; logical_bytes: number | null; allocated_bytes: number | null;
  measurement_complete: boolean; observed_at: string; classification: Classification; role: string;
  reasons: string[]; remediation: string[]; actions: StorageActionName[]; active_consumers: number; recovery: string;
  evidence: { finding: string; unique_identity_rows: number | null; observed_at: string; current: boolean; stale_reason?: string; tables: Record<string, { present: boolean; rows?: number; absent_from_authoritative?: number; absent_samples?: string[]; schema?: string }> } | null;
  disposition: { disposition: string; rationale: string; recorded_at: string } | null;
  quarantine: { operation_id: string; original_location: string; quarantine_location: string; quarantined_at: string; retain_until: string } | null;
  details: Record<string, unknown>; evidence_sha256: string;
};
type StorageSummary = {
  host_total_bytes: number | null; host_free_bytes: number | null; postgres_bytes: number; authoritative_bytes: number;
  other_database_bytes: number; database_count: number; worktree_bytes: number; managed_file_bytes: number;
  quarantined_bytes: number; bytes_by_classification: Record<string, number>; count_by_classification: Record<string, number>;
  estimated_reclaimable_bytes: number; verified_reclaimed_bytes: number; note: string;
};
export type StorageInventory = {
  observed_at: string; authority: { system_identifier: string; oid: number; database: string; verified: boolean; problem?: string };
  resources: ManagedResource[]; summary: StorageSummary; warnings: string[];
  policy: { configured: boolean; managed_roots: { path: string; class: string; description: string }[]; protected_paths: string[]; automatic_cleanup: { action: string; root: string; min_age_seconds: number; max_per_run: number }[]; quarantine_days: number };
};
export type CompareStatus = { resource_id: string; name: string; state: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED"; error?: string };
type PlanItem = { resource_id: string; name: string; backend: string; location: string; classification: Classification; expected_bytes: number | null; reasons: string[]; remediation: string[]; overlaps?: string };
export type StoragePlan = {
  action: StorageActionName; items: PlanItem[]; blocked: PlanItem[]; plan_sha256: string; expected_unique_bytes: number;
  typed_confirmation: string; irreversible: boolean; consequences: string[]; authoritative_verified: boolean;
};
export type StorageOperation = {
  operation_id: string; batch_id: string; action: StorageActionName; resource_id: string; backend: string; location: string;
  state: "PENDING" | "RUNNING" | "SUCCEEDED" | "FAILED" | "BLOCKED" | "CANCELLED"; approved_by: string;
  expected_bytes: number | null; reclaimed_bytes: number | null; measurement: Record<string, unknown>;
  error: string | null; created_at: string; finished_at: string | null;
};

const hex64 = /^[0-9a-f]{64}$/;
const classes: Classification[] = ["PROTECTED", "REVIEW_REQUIRED", "ELIGIBLE"];
const actionNames: StorageActionName[] = ["DELETE", "QUARANTINE", "RESTORE", "PURGE"];

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid storage management response");
  return value as Record<string, unknown>;
}
function list(value: unknown): unknown[] { if (!Array.isArray(value)) throw new Error("Invalid storage list"); return value; }
function text(value: unknown): string { if (typeof value !== "string") throw new Error("Invalid storage text"); return value; }
function bytes(value: unknown): number | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) throw new Error("Invalid storage bytes");
  return value;
}

export function parseResource(value: unknown): ManagedResource {
  const r = object(value);
  if (!hex64.test(text(r.resource_id))) throw new Error("Invalid resource identity");
  if (!classes.includes(r.classification as Classification)) throw new Error("Invalid classification");
  const actions = list(r.actions).map(text) as StorageActionName[];
  if (actions.some((a) => !actionNames.includes(a))) throw new Error("Invalid storage action");
  // Safety invariant mirrored from the server: only eligible or quarantined resources expose actions,
  // and a protected resource never exposes a destructive one.
  if (r.classification === "PROTECTED" && actions.some((a) => a !== "RESTORE")) throw new Error("Protected resource exposed a destructive action");
  if (r.classification === "REVIEW_REQUIRED" && actions.length && r.quarantine == null) throw new Error("Unreviewed resource exposed an action");
  return {
    ...(r as unknown as ManagedResource), actions,
    logical_bytes: bytes(r.logical_bytes), allocated_bytes: bytes(r.allocated_bytes),
    reasons: list(r.reasons).map(text), remediation: list(r.remediation).map(text),
  };
}

export function parseInventory(value: unknown): { inventory: StorageInventory; comparisons: CompareStatus[] } {
  const r = object(value), inventory = object(r.inventory);
  return {
    inventory: { ...(inventory as unknown as StorageInventory), resources: list(inventory.resources).map(parseResource), warnings: list(inventory.warnings).map(text) },
    comparisons: list(r.comparisons ?? []) as CompareStatus[],
  };
}

async function request<T>(path: string, parse: (value: unknown) => T, init: { method?: string; body?: unknown; token?: string; signal?: AbortSignal } = {}): Promise<T> {
  if (path.startsWith("/") || path.includes("://") || /(^|\/)\.\.(\/|$)/.test(path)) {
    throw new ApiError("Invalid storage API path", 400);
  }
  const headers: Record<string, string> = { Accept: "application/json" };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  if (init.token) headers.Authorization = `Bearer ${init.token}`;
  const response = await fetch(`${base}/v1/admin/storage/${path}`, {
    cache: "no-store", method: init.method ?? (init.body === undefined ? "GET" : "POST"), headers,
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    signal: init.signal ? AbortSignal.any([init.signal, AbortSignal.timeout(120_000)]) : AbortSignal.timeout(120_000),
  });
  const payload: unknown = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = typeof (payload as { error?: unknown }).error === "string" ? (payload as { error: string }).error : `Storage request failed (HTTP ${response.status}).`;
    throw new ApiError(message, response.status);
  }
  return parse(payload);
}

export type LifecycleState = "ACTIVE" | "WAITING" | "ELIGIBLE" | "BLOCKED" | "DELETING" | "DELETED" | "ABSENT";
export type LifecycleRecord = {
  identity_key: string; resource_class: "TEST_DATABASE" | "WORKTREE" | "DISPOSABLE_PATH"; backend: string; location: string; owner_kind: string;
  identity: Record<string, unknown>; owner_ref: Record<string, unknown>; created_at: string; last_activity_at: string;
  completed_at: string | null; completion: string | null; state: LifecycleState; eligible_at: string | null; blockers: string[];
  checked_at: string | null; operation_id: string | null; reclaimed_bytes: number | null;
};
export type LifecyclePlanItem = {
  identity_key: string; resource_class: LifecycleRecord["resource_class"]; location: string; state: string;
  estimated_bytes: number | null; eligible_at: string | null; reasons: string[];
  outcome?: "WOULD_DELETE" | "DELETED" | "FAILED" | "REJECTED" | "PENDING"; reclaimed_bytes?: number | null;
};
export type LifecyclePlan = {
  run_id?: number; trigger: "SCHEDULED" | "MANUAL_DRY_RUN"; dry_run: boolean; planned_at: string; finished_at?: string;
  host_free_bytes: number | null; pressure: boolean; pressure_free_bytes_below: number | null; order: "IDENTITY" | "LARGEST_FIRST";
  limit: number; tracked: number; selected: LifecyclePlanItem[]; deferred: LifecyclePlanItem[]; excluded: LifecyclePlanItem[];
  excluded_count: number; estimated_bytes: number; unestimated_count: number; deleted: number; failed: number; reclaimed_bytes: number;
};
type LifecycleRun = {
  checked_at: string; tracked: number; eligible: number; deleted: number; failed: number; reclaimed_bytes: number;
  dry_run: boolean; error?: string;
};
export type LifecycleStatus = {
  observed_at: string; deployed: boolean; reclaimed_bytes: number; runs: LifecyclePlan[]; dry_run_running: boolean;
  released_pulls: number | null; last_run: LifecycleRun | null;
  protected: { name: string; reason: string }[] | null;
  policy: { inactivity_seconds: number; released_inactivity_seconds?: number; check_interval_seconds: number; max_per_run: number; test_databases: boolean;
    dry_run?: boolean; pressure?: { free_bytes_below: number; max_per_run: number };
    worktrees?: { target_ref: string; roots: string[] };
    paths?: { path: string; kind: "BUILD_OUTPUT" | "DEPENDENCY_CACHE" | "TEMPORARY"; consumers: string[]; min_idle_seconds?: number }[]; approved_by: string; approval_record: string } | null;
  resources: LifecycleRecord[]; events: { identity_key: string; event: string; detail: Record<string, unknown>; recorded_at: string }[];
  unregistered_test_databases: { name: string; oid: number; bytes: number }[];
};
type MaintenanceFinding = { task: string; severity: "INFO" | "WARNING" | "CRITICAL"; message: string; count?: number; bytes?: number; items?: string[] };
export type MaintenanceReport = {
  run_id: string; cadence: "DAILY" | "WEEKLY" | "MONTHLY"; slot: string; state: "RUNNING" | "SUCCEEDED" | "FAILED";
  findings: MaintenanceFinding[]; alerts: number; error: string | null; started_at: string; finished_at: string | null;
};
export type MaintenanceStatus = {
  policy: { growth_warning_bytes_per_day: number; max_non_operating_databases: number; stale_after_days: number } | null;
  reports: MaintenanceReport[];
};

const lifecycleStates: LifecycleState[] = ["ACTIVE", "WAITING", "ELIGIBLE", "BLOCKED", "DELETING", "DELETED", "ABSENT"];

function count(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) throw new Error("Invalid cleanup count");
  return value;
}

function parseLifecycleRun(value: unknown): LifecycleRun {
  const run = object(value);
  const checkedAt = text(run.checked_at);
  if (!Number.isFinite(Date.parse(checkedAt)) || typeof run.dry_run !== "boolean") throw new Error("Invalid cleanup check");
  return {
    checked_at: checkedAt, tracked: count(run.tracked), eligible: count(run.eligible), deleted: count(run.deleted),
    failed: count(run.failed), reclaimed_bytes: count(run.reclaimed_bytes), dry_run: run.dry_run,
    error: run.error === undefined ? undefined : text(run.error),
  };
}

export function parseLifecycle(value: unknown): LifecycleStatus {
  const r = object(value);
  const resources = list(r.resources).map((item) => {
    const record = object(item);
    if (!lifecycleStates.includes(record.state as LifecycleState)) throw new Error("Invalid lifecycle state");
    if (!["TEST_DATABASE", "WORKTREE", "DISPOSABLE_PATH"].includes(record.resource_class as string)) throw new Error("Invalid lifecycle class");
    return { ...(record as unknown as LifecycleRecord), blockers: list(record.blockers ?? []).map(text), reclaimed_bytes: bytes(record.reclaimed_bytes) };
  });
  const protectedResources = r.protected == null ? null : list(r.protected).map((item) => {
    const resource = object(item);
    return { name: text(resource.name), reason: text(resource.reason) };
  });
  const policy = r.policy === null ? null : object(r.policy);
  const releasedInactivity = policy?.released_inactivity_seconds;
  return { ...(r as unknown as LifecycleStatus), resources, events: list(r.events) as LifecycleStatus["events"],
    unregistered_test_databases: list(r.unregistered_test_databases) as LifecycleStatus["unregistered_test_databases"],
    runs: list(r.runs ?? []).map(parsePlan), dry_run_running: r.dry_run_running === true,
    policy: policy === null ? null : {
      ...(policy as unknown as NonNullable<LifecycleStatus["policy"]>),
      released_inactivity_seconds: releasedInactivity === undefined ? undefined : count(releasedInactivity),
    },
    protected: protectedResources, released_pulls: r.released_pulls == null ? null : count(r.released_pulls),
    last_run: r.last_run == null ? null : parseLifecycleRun(r.last_run) };
}

function planItems(value: unknown): LifecyclePlanItem[] {
  return list(value ?? []).map((item) => {
    const i = object(item);
    return { ...(i as unknown as LifecyclePlanItem), estimated_bytes: bytes(i.estimated_bytes), reasons: list(i.reasons ?? []).map(text) };
  });
}

function parsePlan(value: unknown): LifecyclePlan {
  const p = object(value);
  if (!["SCHEDULED", "MANUAL_DRY_RUN"].includes(p.trigger as string)) throw new Error("Invalid lifecycle run trigger");
  return { ...(p as unknown as LifecyclePlan), selected: planItems(p.selected), deferred: planItems(p.deferred), excluded: planItems(p.excluded),
    host_free_bytes: bytes(p.host_free_bytes), pressure: p.pressure === true, dry_run: p.dry_run === true };
}

type DryRunResult = { state: "COMPLETE"; plan: LifecyclePlan } | { state: "RUNNING" };

function parseDryRun(value: unknown): DryRunResult {
  const r = object(value);
  if (r.state === "RUNNING") return { state: "RUNNING" };
  if (r.state !== "COMPLETE") throw new Error("Invalid dry-run response");
  return { state: "COMPLETE", plan: parsePlan(r.plan) };
}

function parseMaintenance(value: unknown): MaintenanceStatus {
  const r = object(value);
  const reports = list(r.reports).map((item) => {
    const report = object(item);
    const findings = list(report.findings).map((f) => {
      const finding = object(f);
      if (!["INFO", "WARNING", "CRITICAL"].includes(finding.severity as string)) throw new Error("Invalid maintenance severity");
      return finding as unknown as MaintenanceFinding;
    });
    return { ...(report as unknown as MaintenanceReport), findings };
  });
  return { policy: (r.policy ?? null) as MaintenanceStatus["policy"], reports };
}

export const storageManagement = {
  lifecycle: () => request("lifecycle", parseLifecycle),
  dryRun: () => request("lifecycle/dry-run", parseDryRun, { body: {} }),
  maintenance: () => request("maintenance", parseMaintenance),
  inventory: (refresh = false, signal?: AbortSignal) => request(`resources${refresh ? "?refresh=1" : ""}`, parseInventory, { signal }),
  preview: (action: StorageActionName, ids: string[]) => request("actions/preview", (v) => object(v) as unknown as StoragePlan, { body: { action, resource_ids: ids } }),
  execute: (plan: StoragePlan, confirmation: string, token: string) => request("actions", (v) => object(v) as { batch_id: string; operations: number }, {
    body: { action: plan.action, resource_ids: plan.items.map((i) => i.resource_id), plan_sha256: plan.plan_sha256, confirmation, confirmed: true }, token,
  }),
  operations: (signal?: AbortSignal) => request("operations", parseOperations, { signal }),
  cancel: (batch: string) => request(`operations/${encodeURIComponent(batch)}/cancel`, object, { body: {} }),
  compare: (ids: string[]) => request("compare", object, { body: { resource_ids: ids } }),
  dispose: (resource: ManagedResource, rationale: string, token: string) =>
    request("dispositions", object, { body: { resource_id: resource.resource_id, evidence_sha256: resource.evidence_sha256, disposition: "UNIQUE_DATA_NOT_REQUIRED", rationale }, token }),
};

export function parseOperations(value: unknown): StorageOperation[] {
  return list(object(value).operations) as StorageOperation[];
}

// The inventory, comparisons and operations the page starts with.
export type StorageManagementSnapshot = { inventory: StorageInventory; comparisons: CompareStatus[]; operations: StorageOperation[] };

type MeasurementState = "PENDING" | "INCOMPLETE" | "COMPLETE" | "NOT_MEASURED";
export const measurementLabel: Record<MeasurementState, string> = {
  PENDING: "Measuring…", INCOMPLETE: "Incomplete (lower bound)", COMPLETE: "Measured", NOT_MEASURED: "Not measured",
};

/**
 * The server's measurement state. Databases report none and are measured by PostgreSQL;
 * a primary checkout or a missing worktree is never measured.
 */
export function measurementState(r: ManagedResource): MeasurementState {
  const state = r.details.measurement_state;
  if (state === "PENDING" || state === "INCOMPLETE" || state === "COMPLETE") return state;
  if (r.measurement_complete) return "COMPLETE";
  return r.allocated_bytes === null ? "NOT_MEASURED" : "INCOMPLETE";
}

type MeasurementSource = Pick<EventSource, "addEventListener" | "close">;

/**
 * Follows background size measurement over Server-Sent Events, so the page reloads
 * its inventory once when sizes are ready instead of polling. Returns a closer.
 */
export function watchMeasurements(onProgress: (pending: number) => void, onComplete: () => void,
  createSource?: (url: string) => MeasurementSource): () => void {
  const url = `${base}/v1/admin/storage/measurements/events`;
  // Without EventSource the page keeps its explicit reload control.
  if (!createSource && typeof EventSource === "undefined") return () => undefined;
  const source = createSource ? createSource(url) : new EventSource(url);
  const pending = (event: Event) => {
    try { return Number((JSON.parse((event as MessageEvent<string>).data) as { pending?: unknown }).pending) || 0; } catch { return 0; }
  };
  source.addEventListener("progress", (event) => onProgress(pending(event)));
  source.addEventListener("complete", () => { source.close(); onComplete(); });
  return () => source.close();
}

export const classificationLabel: Record<Classification, string> = {
  PROTECTED: "Protected", REVIEW_REQUIRED: "Review required", ELIGIBLE: "Eligible",
};
export const recoveryLabel: Record<string, string> = {
  FULLY_RECOVERABLE: "Fully recoverable", RECOVERABLE_WITH_DECLARED_GAPS: "Recoverable with declared gaps",
  INDEPENDENTLY_DISPOSABLE: "Independently disposable", RECOVERY_VERIFICATION_PENDING: "Recovery verification pending",
  PROTECTED_OR_UNRECOVERABLE: "Protected or unrecoverable",
};
