import { parsePagination, type Pagination } from "@/lib/contracts";

const base = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080";

export type ReleaseGates = { ci: string; backup: string; migration: string; service: string; recovery: string };
export type ReleaseEvent = { at: string; event: string; detail: string };
export type ReleaseRecord = {
  release_id: string; sha: string; kind: string; state: string; step: string; attempts: number;
  discovered_at: string; finished_at?: string; next_attempt_at?: string | null; gates: ReleaseGates;
  risk?: string; added_migrations?: number[]; backup_requirement?: string; rollback?: string;
  outcome?: string; blocked_reason?: string | null; ci_detail?: string;
  pull_request?: { number: number; url: string } | null; migration_version?: number | null;
  backup_point?: { destination: string; snapshot_id: string; scope: string; scope_note: string; captured_at: string; verified_at: string; restore_rehearsal: { status: string; duration_seconds: number } | null } | null;
  events?: ReleaseEvent[];
};
export type ReleaseRunning = { sha: string; release_id: string; verified: boolean; migration_version: number | null; deployed_at: string | null };
export type ReleaseBackupDestination = {
  name: string; kind: string; role: string; available: boolean; reason: string | null; points: number;
  latest_point?: { snapshot_id: string; kind: string; captured_at: string; verified_at: string; bytes: number; restore_rehearsal: string | null };
  last_integrity_check_at?: string | null; repository_bytes?: number; free_bytes?: number; max_repository_bytes?: number; min_free_bytes?: number;
  keep_last?: number; keep_daily?: number; keep_weekly?: number; protects_against?: string[]; does_not_protect_against?: string[];
};
export type ReleaseBackups = { observed_at: string; activity: string; message: string; destinations: ReleaseBackupDestination[]; copies?: Record<string, string> };
export type BuildCacheName = "uv" | "go-build" | "go-modules" | "cargo-target";
export type BuildCacheRequest = { request_id: string; requested_at: string; caches: BuildCacheName[]; waiting_for?: string };
export type ReleaseBuildCache = {
  root: string; observed_at: string; entries: { name: BuildCacheName; bytes: number }[];
  pending: BuildCacheRequest | null;
  last_prune?: BuildCacheRequest & { status: string; detail: string; cleared: BuildCacheName[]; freed_bytes: number; started_at: string; finished_at: string };
};
export const BUILD_CACHE_LABELS: Record<BuildCacheName, string> = {
  uv: "Python packages (uv)", "go-build": "Go build cache", "go-modules": "Go modules", "cargo-target": "Rust build output (Cargo)",
};
export type ReleaseView = {
  installed: boolean; message?: string; updated_at?: string; serving_commit: string; serving_matches: boolean;
  running: ReleaseRunning | null; previous: ReleaseRunning | null; latest_merged: ReleaseRecord | null;
  releases: ReleaseRecord[];
  pagination: Pagination;
  agent: { last_cycle_at: string; remote: string; message: string; health: string };
  recovery: {
    pitr: string; wal_rate_bytes_per_day: number | null;
    archive?: { archive_mode: string; archived_count: number; failed_count: number; last_failed_at: string | null };
    governed_point?: { snapshot_id: string; scope: string; captured_at: string; verified_at: string; excluded_dependencies: number };
  };
  backups?: ReleaseBackups | null;
  build_cache?: ReleaseBuildCache | null;
};

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);

function record(value: unknown): ReleaseRecord {
  if (!isObject(value) || typeof value.release_id !== "string" || typeof value.sha !== "string" || typeof value.state !== "string" || !isObject(value.gates)) {
    throw new Error("Invalid release record");
  }
  return value as unknown as ReleaseRecord;
}

/** Validates the API projection; an unexpected shape is reported, not rendered. */
export function parseReleaseView(value: unknown): ReleaseView {
  if (!isObject(value) || typeof value.installed !== "boolean" || !Array.isArray(value.releases) || !isObject(value.agent) || !isObject(value.recovery)) {
    throw new Error("Invalid release view");
  }
  const releases = value.releases.map(record);
  const pagination = parsePagination(value.pagination);
  const first = (pagination.page - 1) * pagination.page_size;
  if (pagination.page_size !== 20 || releases.length !== Math.min(20, pagination.total_items - first)) {
    throw new Error("Invalid release history page");
  }
  return { ...(value as unknown as ReleaseView), releases, pagination, latest_merged: value.latest_merged == null ? null : record(value.latest_merged) };
}

const STATE_LABELS: Record<string, string> = {
  PENDING: "Pending", WAITING_CI: "Waiting for CI", PREPARING: "Building", ASSESSING: "Assessing",
  BACKING_UP: "Backing up", MIGRATING: "Migrating", DEPLOYING: "Deploying", VERIFYING: "Verifying health",
  BLOCKED: "Blocked", SUCCEEDED: "Succeeded", FAILED: "Failed", ROLLED_BACK: "Rolled back", SUPERSEDED: "Superseded",
};
export const releaseStateLabel = (state: string) => STATE_LABELS[state] ?? state;
export const RELEASE_GATES: [keyof ReleaseGates, string][] = [
  ["ci", "CI"], ["backup", "Backup"], ["migration", "Migration"], ["service", "Service"], ["recovery", "Recovery"],
];
const GATE_LABELS: Record<string, string> = {
  PENDING: "Pending", PASS: "Passed", FAIL: "Failed", BLOCKED: "Blocked", NOT_REQUIRED: "Not required",
  ROLLED_BACK: "Rolled back", ROLLBACK_FAILED: "Rollback failed", FORWARD_RECOVERY_REQUIRED: "Forward fix required",
  PREVIOUS_RELEASE_SERVING: "Previous release serving",
};
export const gateLabel = (value: string | undefined) => (value && GATE_LABELS[value]) ?? "Not recorded";
export const shortSha = (sha: string | undefined | null) => (sha ? sha.slice(0, 12) : "Unknown");

type ReleaseSource = Pick<EventSource, "addEventListener" | "close">;

/** Follows release state over Server-Sent Events instead of polling. Returns a closer. */
export function watchReleases(page: number, onView: (view: ReleaseView) => void, onError: () => void, createSource?: (url: string) => ReleaseSource): () => void {
  const url = `${base}/v1/admin/releases/events?page=${page}`;
  if (!createSource && typeof EventSource === "undefined") return () => undefined;
  const source = createSource ? createSource(url) : new EventSource(url);
  source.addEventListener("release", (event) => {
    try { onView(parseReleaseView(JSON.parse((event as MessageEvent<string>).data))); } catch { onError(); }
  });
  return () => source.close();
}

export async function fetchReleases(page: number, origin?: string): Promise<{ view: ReleaseView | null; error: string | null }> {
  try {
    const response = await fetch(`${base}/v1/admin/releases?page=${page}`, {
      cache: "no-store", signal: AbortSignal.timeout(10_000),
      headers: { Accept: "application/json", ...(origin ? { Origin: origin } : {}) },
    });
    if (!response.ok) return { view: null, error: `The API could not report release status (HTTP ${response.status}).` };
    return { view: parseReleaseView(await response.json()), error: null };
  } catch {
    return { view: null, error: "The release status could not be loaded. Check the local API and retry." };
  }
}

/** Asks the release agent to clear shared build caches between releases. */
export async function requestBuildCachePrune(caches: BuildCacheName[]): Promise<{ ok: true; request: BuildCacheRequest } | { ok: false; error: string }> {
  try {
    const response = await fetch(`${base}/v1/admin/releases/build-cache/prune`, {
      method: "POST", cache: "no-store", signal: AbortSignal.timeout(10_000),
      headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ caches }),
    });
    const body: unknown = await response.json().catch(() => null);
    if (response.status === 202 && isObject(body) && typeof body.request_id === "string") return { ok: true, request: body as unknown as BuildCacheRequest };
    return { ok: false, error: isObject(body) && typeof body.error === "string" ? body.error : `The request was refused (HTTP ${response.status}).` };
  } catch {
    return { ok: false, error: "The request could not be sent. Check the local API and retry." };
  }
}
