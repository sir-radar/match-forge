import { adminJsonRequest } from "@/lib/admin-client";
import { ContractError } from "@/lib/admin-errors";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";

// The Backup & Recovery contract (schemas/contracts/backup-status.schema.json), its labels
// and the calls the page makes. Progress always comes from the API: nothing here estimates it.

type BackupScope = "FULL_RECOVERY" | "GOVERNED_SCOPE" | "RECOVERABLE_ONLY";
type BackupState = "QUEUED" | "RUNNING" | "PAUSING" | "PAUSED" | "CANCELLING" | "CANCELLED" | "FAILED" | "COMPLETED";
type BackupStage = "PREPARING" | "CAPTURING" | "UPLOADING" | "VERIFYING" | "RESTORING" | "FINALISING";

export type BackupJob = {
  id: string; state: BackupState; stage: BackupStage; trigger: "MANUAL" | "SCHEDULED"; scope: BackupScope;
  sequence: number; overall_progress: number; stage_progress: number | null; progress_is_estimated: boolean;
  detail: string | null; bytes_processed: number | null; bytes_total: number | null; bytes_uploaded: number | null;
  bytes_per_second: number | null; remaining_seconds: number | null; waiting_reason: string | null;
  next_attempt_at: string | null; attempts: number; error_code: string | null; error_stage: string | null;
  error_message: string | null; requested_at: string; started_at: string | null; updated_at: string;
  heartbeat_at: string | null; paused_at: string | null; finished_at: string | null; stale: boolean;
  can_pause: boolean; can_resume: boolean; can_cancel: boolean; can_retry: boolean; pause_effect?: string;
  destination?: BackupLocation | null;
};
export type BackupRecord = {
  id: string; source: "JOB" | "LEGACY"; trigger: "MANUAL" | "SCHEDULED"; state: BackupState; scope: BackupScope | null;
  requested_at: string; started_at: string | null; finished_at: string | null; snapshot_id: string | null;
  protected: boolean; expired_at: string | null; error_code: string | null; error_message: string | null;
  captured_at: string | null; verified_at: string | null; original_bytes: number | null; added_bytes: number | null;
  can_retry: boolean; destination?: BackupLocation | null;
};
type BackupEvent = { id: number; recorded_at: string; kind: string; stage: BackupStage | null; actor: string; detail: Record<string, unknown> };
export type BackupSchedule = {
  enabled: boolean; frequency: "DAILY" | "WEEKLY" | "CUSTOM"; time: string; weekdays?: number[];
  interval_days?: number; anchor?: string; timezone: string;
};
export type BackupRetention = { enabled: boolean; keep_last: number; keep_daily: number; keep_weekly: number; keep_monthly: number };
type BackupLocation = {
  kind?: string; bucket?: string; prefix?: string; region?: string; endpoint?: string; volume_uuid?: string;
  volume_name?: string; mount_path?: string; repository_path?: string; storage?: string;
  filesystem?: string; free_bytes?: number; capacity_bytes?: number;
};
type BackupDrive = {
  volume_name?: string; mount_point?: string; repository_path?: string; volume_uuid: string;
  filesystem: string; filesystem_encrypted: boolean; writable?: boolean;
  free_bytes: number; capacity_bytes: number; bus?: string; storage?: string; enrolled?: boolean;
};
type DestinationCheck = {
  state?: string; message?: string; checked_at?: string; encryption?: string; destination?: BackupLocation;
  drive?: BackupDrive | null; detected_drives?: BackupDrive[];
};
type ReleaseDecision = keyof typeof RELEASE_DECISIONS;
export type BackupView = {
  ready: boolean; generated_at: string; health: "HEALTHY" | "ATTENTION" | "FAILED"; reasons: string[];
  active: BackupJob | null; latest: BackupRecord | null; last_finished: BackupRecord | null;
  stored: { backups: number; repository_bytes: number | null };
  schedule: {
    source: "SETTINGS" | "POLICY" | "NONE"; settings: BackupSchedule | null; interval_days: number | null;
    next_run_at: string | null; last_run: BackupRecord | null; skipped: BackupEvent[];
  };
  retention: BackupRetention | null; last_cleanup: { at?: string; removed?: number } | null;
  destination: { configured: BackupLocation | null; check: DestinationCheck | null; last_upload_at: string | null };
  reminder_due: boolean; drive_in_use: boolean;
  release_copies: { destinations: { name: string; available: boolean; points: number; latest_point?: { captured_at: string } | null }[]; copy_status?: Record<string, { state: string; detail: string; pending_points: number }> } | null;
  wal?: { observed_at: string; active_bytes: number; archive_status: string };
  release_readiness?: { decision: ReleaseDecision; risk: string; observed_at: string; reason: string; pitr: string };
};
export type BackupAttempt = {
  run_id: string; attempt: number; kind: "START" | "RESUME" | "RECOVER" | "RETRY"; from_stage: BackupStage; started_at: string;
  finished_at: string | null; outcome: "COMPLETED" | "PAUSED" | "CANCELLED" | "INTERRUPTED" | "FAILED" | null;
  error_code: string | null; error_stage: string | null; error_message: string | null;
};
export type BackupDetail = BackupRecord & {
  job: BackupJob | null; attempts: BackupAttempt[]; events: BackupEvent[]; destination: BackupLocation | null;
  verification: Record<string, unknown> | null; retention_reason: string | null;
};
export type BackupPreflight = {
  state: string; message: string; scope?: BackupScope; known_unavailable_dependencies: number | null;
  unavailable_sha256: string | null; governed_sha256: string | null; excluded_dependencies: number | null;
  destination?: BackupLocation | null; drive?: BackupDrive | null; detected_drives?: BackupDrive[];
  referenced_files: number; referenced_bytes: number; capture_bytes: number; working_bytes: number;
};
export type BackupHistoryPage = { backups: BackupRecord[]; total: number; page: number; page_size: number };
export type BackupFilter = "" | "successful" | "failed" | "in_progress";
export type RetentionItem = { id: string; captured_at: string | null; keep: boolean; reason: string };

// Labels --------------------------------------------------------------------------------

const RELEASE_DECISIONS = {
  READY_NO_NEW_BACKUP: "Existing recovery point eligible",
  READY_WITH_WARNINGS: "Eligible with warnings",
  VERIFIED_PRECHANGE_BACKUP_REQUIRED: "Verified pre-change backup required",
  OWNER_APPROVAL_REQUIRED: "Owner approval required",
  BLOCKED: "Blocked",
} as const;
export const releaseDecisionLabel = (decision: ReleaseDecision) => RELEASE_DECISIONS[decision] ?? decision;
const SCOPE_LABELS: Record<BackupScope, string> = {
  FULL_RECOVERY: "Everything",
  GOVERNED_SCOPE: "Everything except approved exclusions",
  RECOVERABLE_ONLY: "Everything that can be recovered",
};
export const backupScopeLabel = (scope: BackupScope | null | undefined) => scope ? SCOPE_LABELS[scope] : "Not recorded";
export const STATE_LABELS: Record<BackupState, string> = {
  QUEUED: "Queued", RUNNING: "Running", PAUSING: "Pausing", PAUSED: "Paused", CANCELLING: "Cancelling",
  CANCELLED: "Cancelled", FAILED: "Failed", COMPLETED: "Completed",
};
const STAGE_LABELS: Record<BackupStage, string> = {
  PREPARING: "Checking files and space", CAPTURING: "Copying the database", UPLOADING: "Encrypting and storing",
  VERIFYING: "Reading the backup back", RESTORING: "Test restore", FINALISING: "Recording the result",
};
export const STAGES = Object.keys(STAGE_LABELS) as BackupStage[];
export const stageLabel = (stage: string | null | undefined) => stage && stage in STAGE_LABELS ? STAGE_LABELS[stage as BackupStage] : "Not recorded";

/** The status an operator reads: a running job is named after what it is doing. */
export function jobStatusLabel(job: BackupJob): string {
  if (job.state !== "RUNNING") return STATE_LABELS[job.state];
  if (job.stage === "UPLOADING") return "Uploading";
  return job.stage === "VERIFYING" || job.stage === "RESTORING" ? "Verifying" : job.stage === "PREPARING" ? "Preparing" : "Running";
}

const EVENT_LABELS: Record<string, string> = {
  REQUESTED: "Backup requested", STAGE_STARTED: "Started", STAGE_FINISHED: "Finished",
  PAUSE_REQUESTED: "Pause requested", PAUSED: "Paused", RESUME_REQUESTED: "Resumed", CANCEL_REQUESTED: "Cancellation requested",
  CANCELLED: "Cancelled", RETRY_REQUESTED: "Retry requested", RETRY_SCHEDULED: "Failed; trying again automatically",
  INTERRUPTED: "Interrupted by a restart; continuing", FAILED: "Failed", COMPLETED: "Verified and recorded",
  CHECKPOINT_REUSED: "Continued from saved progress", CHECKPOINT_REJECTED: "Saved progress was not usable; started again",
  CLEANED_UP: "Temporary files removed", CLEANUP_INCOMPLETE: "Some temporary files remain; the next backup removes them",
  PROTECTED: "Protected from deletion", PROTECTION_REMOVED: "Protection removed",
  RETENTION_EXPIRED: "Deleted by the retention policy", RETENTION_FAILED: "Retention cleanup failed; the next backup tries again",
};
export function eventLabel(event: BackupEvent): string {
  const label = EVENT_LABELS[event.kind] ?? event.kind.toLowerCase().replaceAll("_", " ");
  const stage = typeof event.detail.stage === "string" ? event.detail.stage : event.stage;
  return event.kind.startsWith("STAGE_") ? `${label}: ${stageLabel(stage).toLowerCase()}` : label;
}

const RETENTION_REASONS: Record<string, string> = {
  PROTECTED: "Kept: protected", LAST_VERIFIED: "Kept: newest verified backup", LATEST: "Kept: one of the latest",
  DAILY: "Kept: daily backup", WEEKLY: "Kept: weekly backup", MONTHLY: "Kept: monthly backup", EXPIRED: "Deleted at the next cleanup",
};
export const retentionReasonLabel = (reason: string) => RETENTION_REASONS[reason] ?? reason;

// What the operator can do about a failure. Codes without an entry need the log.
const NEXT_ACTIONS: Record<string, string> = {
  DISCONNECTED: "Connect the backup drive, then retry.", WRONG_DRIVE: "Connect the enrolled backup drive, then retry.",
  READ_ONLY: "Make the drive writable, then retry.", PERMISSION_DENIED: "Check backup drive permissions, then retry.",
  LOW_SPACE: "Free some space, then retry.",
  CREDENTIALS: "Check the stored recovery password or storage access key, then retry.",
  STORAGE_ACCESS_DENIED: "Allow the access key to list, read, write and delete in the bucket, then retry.",
  BUCKET_MISSING: "Check the bucket name and region, then retry.",
  STORAGE_UNREACHABLE: "Check the connection, then retry.", DATABASE_UNAVAILABLE: "Check that PostgreSQL is running, then retry.",
  REPOSITORY_LOCKED: "Wait for other backup work to finish, then retry.",
  SCOPE_CHANGED: "Start a new backup and confirm what it covers.", CHECKPOINT_EXPIRED: "Retry to start this backup from the beginning.",
  VERIFICATION_FAILED: "Retry. If it fails again, check the drive for errors.", MISSING_FILES: "Restore or review the missing files first.",
};
export const nextAction = (code: string | null) => (code && NEXT_ACTIONS[code]) ?? "Open the log for the cause, then retry.";

// Formatting ----------------------------------------------------------------------------

export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "Not measured";
  const units = ["B", "kB", "MB", "GB", "TB"];
  const power = value < 1000 ? 0 : Math.min(units.length - 1, Math.floor(Math.log10(value) / 3));
  return `${(value / 1000 ** power).toLocaleString("en-GB", { maximumFractionDigits: power > 2 ? 1 : 0 })} ${units[power]}`;
}

export function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total} s`;
  const minutes = Math.floor(total / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

const dateTime = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: DISPLAY_TIME_ZONE });
export const formatDate = (value: string | null | undefined) =>
  value && Number.isFinite(Date.parse(value)) ? dateTime.format(new Date(value)) : "Not recorded";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
export const WEEKDAYS = DAYS.map((name, index) => ({ value: index + 1, name }));

export function scheduleLabel({ source, settings, interval_days }: BackupView["schedule"]): string {
  if (source === "POLICY") return `Every ${Math.round(interval_days ?? 0)} days`;
  if (!settings?.enabled) return "Off";
  if (settings.frequency === "DAILY") return `Daily at ${settings.time}`;
  if (settings.frequency === "CUSTOM") return `Every ${settings.interval_days} days at ${settings.time}`;
  return `${(settings.weekdays ?? []).toSorted((a, b) => a - b).map((day) => DAYS[day - 1]?.slice(0, 3)).join(", ")} at ${settings.time}`;
}

export function destinationLabel(location: BackupLocation | null | undefined): string {
  if (!location?.kind) return "Not checked yet";
  if (location.kind === "S3") return `S3 · ${location.bucket ?? "bucket"}`;
  if (location.volume_name) return `External drive · ${location.volume_name}`;
  if (location.mount_path) return `External drive · ${location.mount_path}`;
  return "External drive";
}

export function destinationPath(location: BackupLocation | null | undefined): string | null {
  if (!location) return null;
  if (location.kind === "S3") return location.endpoint ? `${location.endpoint}/${location.bucket ?? ""}${location.prefix ? `/${location.prefix}` : ""}` : null;
  return location.repository_path ?? location.mount_path ?? null;
}

// Reading -------------------------------------------------------------------------------

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);

function requireObject(value: unknown): Record<string, unknown> {
  if (!isObject(value)) throw new ContractError("Invalid backup response");
  return value;
}

/** Checks what the page computes with: identity, state, progress bounds and the 100% rule. */
export function parseBackupJob(value: unknown): BackupJob {
  const job = requireObject(value);
  const progress = job.overall_progress;
  if (typeof job.id !== "string" || typeof job.state !== "string" || !(job.state in STATE_LABELS) ||
      typeof job.stage !== "string" || !(job.stage in STAGE_LABELS) || typeof job.sequence !== "number" ||
      typeof progress !== "number" || progress < 0 || progress > 1) throw new ContractError("Invalid backup progress");
  if ((progress === 1) !== (job.state === "COMPLETED")) throw new ContractError("A backup is complete only after verification");
  return job as unknown as BackupJob;
}

function parseBackupRecord(value: unknown): BackupRecord {
  const record = requireObject(value);
  if (typeof record.id !== "string" || typeof record.state !== "string" || !(record.state in STATE_LABELS) ||
      typeof record.requested_at !== "string") throw new ContractError("Invalid backup record");
  return record as unknown as BackupRecord;
}

const optional = <T,>(value: unknown, parse: (value: unknown) => T) => value === null ? null : parse(value);

export function parseBackupView(value: unknown): BackupView {
  const view = requireObject(value), schedule = requireObject(view.schedule);
  requireObject(view.stored);
  requireObject(view.destination);
  if (typeof view.ready !== "boolean" || !["HEALTHY", "ATTENTION", "FAILED"].includes(view.health as string) ||
      !Array.isArray(view.reasons) || typeof view.generated_at !== "string" || !Array.isArray(schedule.skipped)) throw new ContractError("Invalid backup overview");
  // A problem is never shown as healthy.
  if (view.health === "HEALTHY" && view.reasons.length > 0) throw new ContractError("Inconsistent backup health");
  return {
    ...view as unknown as BackupView,
    active: optional(view.active, parseBackupJob), latest: optional(view.latest, parseBackupRecord),
    last_finished: optional(view.last_finished, parseBackupRecord),
  };
}

function parseBackupDetail(value: unknown): BackupDetail {
  const detail = requireObject(value);
  if (!Array.isArray(detail.attempts) || !Array.isArray(detail.events)) throw new ContractError("Invalid backup detail");
  return { ...detail as unknown as BackupDetail, ...parseBackupRecord(detail), job: optional(detail.job, parseBackupJob) };
}

function parseHistory(value: unknown): BackupHistoryPage {
  const page = requireObject(value);
  if (!Array.isArray(page.backups) || typeof page.total !== "number") throw new ContractError("Invalid backup history");
  return { ...page as unknown as BackupHistoryPage, backups: page.backups.map(parseBackupRecord) };
}

// Calls ---------------------------------------------------------------------------------

/** A refusal in the API's own words. `ownerLocked` asks for the owner credential. */
export class BackupRequestError extends Error {
  constructor(message: string, readonly ownerLocked = false) { super(message); }
}

function backupOperation(path: string): string {
  const endpoint = path.split("?")[0]!;
  const labels: Record<string, string> = {
    "backup": "queue the backup",
    "backup/preview": "check the destination, recovery files and available space",
    "backup/destination/check": "test the external-drive connection",
    "backup/schedule": "save the backup schedule",
    "backup/retention": "save the retention policy",
    "backup/retention/preview": "preview retention changes",
    "backup/jobs": "load backup history",
  };
  if (labels[endpoint]) return labels[endpoint];
  const jobAction = endpoint.match(/^backup\/jobs\/[0-9a-f-]+\/(pause|resume|cancel|retry|protection)$/i);
  if (jobAction) {
    return jobAction[1] === "protection" ? "update backup protection" : `${jobAction[1]} this backup`;
  }
  if (/^backup\/jobs\/[0-9a-f-]+\/log$/i.test(endpoint)) return "load the backup log";
  if (/^backup\/jobs\/[0-9a-f-]+$/i.test(endpoint)) return "load backup details";
  return "complete this backup request";
}

async function call<T>(path: string, parse: (value: unknown) => T, body?: object): Promise<T> {
  const endpoint = `backup${path}`;
  const operation = backupOperation(endpoint);
  const queued = endpoint === "backup";
  return adminJsonRequest(endpoint, {
    init: {
      method: body ? "POST" : "GET",
      ...(body ? { body: JSON.stringify(body) } : {}),
      ...(["backup", "backup/preview", "backup/destination/check"].includes(endpoint)
        ? {}
        : { signal: AbortSignal.timeout(32_000) }),
    },
    parse,
    fallbackError: (status) => queued
      ? `The API returned HTTP ${status} while confirming that the backup was queued. Refresh Backup & Recovery before submitting again; the request may already have been queued.`
      : `The request to ${operation} failed (HTTP ${status}). Check the current backup status before retrying.`,
    networkError: queued
      ? `The connection to Backup & Recovery was interrupted while trying to ${operation}. Refresh the backup status before submitting again; the request may already have been queued.`
      : `The connection to Backup & Recovery was interrupted while trying to ${operation}. Check the current backup status before retrying.`,
    createError: (message, _code, status) =>
      new BackupRequestError(
        message.charAt(0).toUpperCase() + message.slice(1),
        status === 403,
      ),
  });
}

const asIs = <T,>(value: unknown) => requireObject(value) as T;

export const backupApi = {
  preview: () => call("/preview", asIs<BackupPreflight>, {}),
  /** `id` identifies the request, so sending it twice cannot start two backups. */
  start: (id: string, reviewed: BackupPreflight) => call("", asIs<{ id: string }>, {
    request_id: id, confirmed: true, scope: reviewed.scope,
    ...(reviewed.scope !== "FULL_RECOVERY" && reviewed.unavailable_sha256 ? { unavailable_sha256: reviewed.unavailable_sha256 } : {}),
    ...(reviewed.scope === "GOVERNED_SCOPE" && reviewed.governed_sha256 ? { governed_sha256: reviewed.governed_sha256 } : {}),
  }),
  control: (id: string, action: "pause" | "resume" | "cancel" | "retry") => call(`/jobs/${id}/${action}`, parseBackupDetail, {}),
  protect: (id: string, protect: boolean) => call(`/jobs/${id}/protection`, parseBackupDetail, { protected: protect }),
  history: (filter: BackupFilter, search: string, page: number) =>
    call(`/jobs?${new URLSearchParams({ filter, search, page: String(page) })}`, parseHistory),
  detail: (id: string) => call(`/jobs/${id}`, parseBackupDetail),
  log: (id: string) => call(`/jobs/${id}/log`, asIs<{ lines: { attempt: number; text: string }[] }>),
  checkDestination: () => call("/destination/check", asIs<DestinationCheck>, {}),
  saveSchedule: (schedule: BackupSchedule) => call("/schedule", parseBackupView, schedule),
  previewRetention: (retention: BackupRetention) => call("/retention/preview", asIs<{ backups: RetentionItem[] | null }>, retention),
  saveRetention: (retention: BackupRetention) => call("/retention", parseBackupView, retention),
};

// Landing-page reminder -----------------------------------------------------------------

export type BackupReminder = { message: string; dismissKey: string };
const REMINDER_LEAD_MS = 24 * 60 * 60 * 1000;

/** Reminds daily while a backup is overdue, and a day ahead when the drive is still missing. */
export function backupReminder(view: BackupView, now: Date): BackupReminder | null {
  if (!view.ready || view.active) return null;
  const next = view.schedule.next_run_at, disconnected = view.destination.check?.state === "DISCONNECTED";
  const dismissKey = `${view.latest?.finished_at ?? "first-backup"}|${now.toISOString().slice(0, 10)}`;
  if (view.reminder_due) {
    const last = view.latest ? `The last verified backup is from ${formatDate(view.latest.finished_at)}.` : "No verified backup exists yet.";
    return { message: disconnected ? `${last} Connect the backup drive.` : last, dismissKey };
  }
  if (!next || !disconnected || Date.parse(next) - now.getTime() > REMINDER_LEAD_MS) return null;
  return { message: `A backup is scheduled for ${formatDate(next)}. Connect the backup drive.`, dismissKey };
}
