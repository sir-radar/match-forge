import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import type { ExternalCollectionSummary, FullSyncPipeline, SyncRun, SyncType } from "@/lib/contracts";

// Readable names shared by Data Sync and Live Sync. Raw identifiers stay in the
// expandable technical details.

const SYNC_TYPE_LABELS: Record<SyncType, string> = {
  MVP_SYNC: "API-Football fixtures", OPENFOOTBALL: "OpenFootball history", FOOTBALL_DATA_UK: "Football-Data.co.uk history",
  HISTORY_BACKFILL: "Historical backfill", FORECAST_REFRESH: "Forecast refresh", CONTEXT_REPORTS: "Context reports",
  PUBLIC_REPORTS: "Reports and automatic settlement", EXTERNAL_PREDICTIONS: "External prediction collection",
  EXTERNAL_PREDICTION_SETTLEMENT: "Prediction settlement", EXTERNAL_MATCH_RECOVERY: "Resolve awaiting fixture reviews", HIGH_PROBABILITY_SETTLEMENT: "High-probability prediction settlement", ALL_DATA: "Full data sync", FOTMOB_SYNC: "FotMob fixtures and scores",
  PITCHAPI_SYNC: "PitchAPI fixtures and scores", MANUAL_BACKUP: "Manual backup", STORAGE_LIFECYCLE: "Storage lifecycle",
  RESULT_RECOVERY: "Result recovery", RIVALRY_MAINTENANCE: "Rivalry maintenance", OFFICIAL_SOURCES: "Official sources",
  SOCCERWAY_LIVE: "Soccerway live scores (primary)", SOCCERWAY_BACKFILL: "Soccerway historical backfill",
  SOCCERWAY_FIXTURES: "Soccerway fixture sync", SOCCERWAY_STANDINGS: "Soccerway standings sync",
  PROVIDER_COVERAGE_AUDIT: "Provider coverage audit",
  COVERAGE_GAP_REPAIR: "Coverage gap repair",
  RETRY_RECOVERABLE_MAPPINGS: "Retry recoverable mappings",
  STATISTICS_RECOVERY: "Statistics recovery", PROVIDER_INTEGRITY: "Provider integrity assessment",
  SOCCERVITAL_SYNC: "SoccerVital fixtures, results and events", SOCCERVITAL_LIVE: "SoccerVital live scores",
  BTFSCORES_SYNC: "BTFScores fixtures, results and events", BTFSCORES_LIVE: "BTFScores live scores",
};

const OFFICIAL_OPERATIONS: Record<string, string> = {
  reconcile: "Official catalog update", discover: "Official source discovery", inspect: "Official source inspection", sync: "Official source acquisition",
};

export function syncTypeLabel(type: SyncType): string { return SYNC_TYPE_LABELS[type]; }

export function runLabel(run: SyncRun): string {
  if (run.sync_type === "HISTORY_BACKFILL") {
    if (run.parameters.scheduled_history === true) return "Scheduled provider history";
    if (run.parameters.provider === "fotmob") return "FotMob history";
    if (run.parameters.provider === "pitchapi") return "PitchAPI history";
  }
  const source = run.parameters.source;
  if (run.sync_type === "EXTERNAL_PREDICTIONS" && typeof source === "string" && source) return `External source · ${source}`;
  if (run.sync_type === "OFFICIAL_SOURCES") {
    const operation = OFFICIAL_OPERATIONS[String(run.parameters.source_operation)] ?? "Official sources";
    const scope = run.parameters.official_scope;
    return typeof scope === "string" && scope ? `${operation} · ${String(source)}/${scope}` : operation;
  }
  return syncTypeLabel(run.sync_type);
}

export const STATUS_LABELS: Record<SyncRun["status"], string> = { QUEUED: "Queued", RUNNING: "Running", SUCCEEDED: "Succeeded", FAILED: "Failed", CANCELLED: "Stopped" };

export const PROVIDER_LABELS: Record<string, string> = { fotmob: "FotMob", pitchapi: "PitchAPI", soccerway: "Soccerway", soccervital: "SoccerVital", btfscores: "BTFScores", api_football: "API-Football" };

/** Provider acquisition and recovery operations shown on Live Sync. */
export const LIVE_HISTORY_TYPES: SyncType[] = ["FOTMOB_SYNC", "PITCHAPI_SYNC", "SOCCERWAY_LIVE", "SOCCERVITAL_LIVE", "BTFSCORES_LIVE", "MVP_SYNC", "RESULT_RECOVERY", "SOCCERWAY_BACKFILL", "SOCCERWAY_FIXTURES", "SOCCERVITAL_SYNC", "BTFSCORES_SYNC"];

/** Coverage audit, gap repair, mapping retry and integrity operations shown on Provider Coverage & Integrity. */
export const COVERAGE_HISTORY_TYPES: SyncType[] = ["PROVIDER_COVERAGE_AUDIT", "COVERAGE_GAP_REPAIR", "RETRY_RECOVERABLE_MAPPINGS", "PROVIDER_INTEGRITY"];

// Recovery outcomes recorded by product_result_recovery_state, in operator words.
export const RECOVERY_OUTCOME_LABELS: Record<string, string> = {
  RECOVERED: "Result recovered", CORRECTED: "Result corrected", VERIFIED_UNCHANGED: "Result confirmed",
  NOT_RETURNED: "Waiting for provider", NOT_YET_PUBLISHED: "Waiting for provider", SCORE_BASIS_UNAVAILABLE: "Result not verified",
  IDENTITY_UNRESOLVED: "Identity needs review", RESULT_CONFLICT: "Conflicting results require review",
  QUALIFICATION_FAILED: "Result not verified", PROVIDER_UNAVAILABLE: "No supported result source available",
  PROVIDER_RATE_LIMITED: "Waiting for request budget",
};

// Settlement blockers recorded on the latest revision, in operator words.
export const SETTLEMENT_BLOCKER_LABELS: Record<string, string> = {
  MATCH_NOT_FINISHED: "Match not finished", FIXTURE_IDENTITY: "Fixture not identified",
  CONTEXTUAL_FIXTURE_PROVISIONAL: "Fixture identity is provisional", AMBIGUOUS_IDENTITY: "Ambiguous fixture identity",
  IDENTITY_CONFLICT: "Conflicting fixture identity", PROVIDER_FIXTURE_UNVERIFIED: "Provider fixture needs verification",
  SOURCE_DATE: "Source date could not be verified", RESULT_CONFLICT: "Conflicting result evidence",
  QUALIFIED_SCORE_UNAVAILABLE: "No qualified regulation score", UNSUPPORTED_MARKET: "Unsupported market",
  NOT_EVALUATED: "Not evaluated yet",
};

// Node and browser ICU versions can choose different punctuation for a combined
// date and time. Join the parts explicitly to keep server-rendered Admin labels stable.
const displayDate = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeZone: DISPLAY_TIME_ZONE });
const displayTime = new Intl.DateTimeFormat("en-GB", { timeStyle: "short", timeZone: DISPLAY_TIME_ZONE });

export function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const time = new Date(value);
  return `${displayDate.format(time)}, ${displayTime.format(time)}`;
}

export function durationLabel(run: SyncRun, now: number): string {
  if (!run.started_at) return "—";
  const end = run.finished_at ? Date.parse(run.finished_at) : now;
  const seconds = Math.max(0, Math.round((end - Date.parse(run.started_at)) / 1000));
  return seconds < 120 ? `${seconds}s` : `${Math.round(seconds / 60)} min`;
}

/** "1 operation", "2 operations". */
export function plural(count: number, word: string): string {
  return `${count.toLocaleString("en-GB")} ${word}${count === 1 ? "" : "s"}`;
}

export function countLabel(value: number | null | undefined): string {
  return typeof value === "number" ? value.toLocaleString("en-GB") : "Unknown";
}

export function externalCollectionLabel(collection: ExternalCollectionSummary): string {
  const added = collection.collected === 0 ? "No new predictions"
    : collection.collected === null ? null : plural(collection.collected, "new prediction");
  switch (collection.status) {
    case "COMPLETED_WITH_ERRORS": {
      const outcome = collection.failed_sources === 0 ? "Completed with warnings"
        : collection.failed_sources === null ? "Completed with issues" : "Some source collections failed";
      return added ? `${outcome} · ${added}` : outcome;
    }
    case "COMPLETED":
    case "IMPORTED": return added ?? "Collection completed";
    case "FAILED": return "Collection failed";
    case "OUTSIDE_WINDOW": return "No source page for the requested dates";
    case "DISABLED":
    case "SKIPPED":
    case "USAGE_MODE_DISABLED": return "Collection skipped";
    default: return collection.status.replaceAll("_", " ").toLowerCase();
  }
}

/** Full Sync stage, provider and overall outcomes, in operator words. */
export const FULL_SYNC_STATUS_LABELS: Record<string, string> = {
  PENDING: "Queued", WAITING: "Waiting", RETRYING: "Retrying", RUNNING: "Running", SUCCEEDED: "Completed", PARTIAL: "Partially completed", FAILED: "Failed",
  TIMED_OUT: "Timed out", SKIPPED: "Skipped", DEFERRED: "Deferred",
};

/** Why a step did not run, when that is a setting or the provider and not a fault. */
export const FULL_SYNC_REASON_LABELS: Record<string, string> = {
  DISABLED: "Disabled", SUSPENDED: "Suspended", UNAVAILABLE: "Provider unavailable",
};

const FULL_SYNC_UNFINISHED = new Set(["PENDING", "RUNNING", "WAITING", "RETRYING"]);

/** How many of a Full Sync's steps have ended, whatever their outcome. */
export function fullSyncProgress(pipeline: FullSyncPipeline): { ended: number; total: number } {
  const steps = pipeline.stages.flatMap((stage) => stage.steps);
  return { ended: steps.filter((step) => !FULL_SYNC_UNFINISHED.has(step.status)).length, total: steps.length };
}

export function syncRunScopeLabel(run: SyncRun, emptyLabel: string): string {
  const last = run.requested_date;
  if (!last) return emptyLabel;
  const first = run.parameters.from_date;
  return typeof first === "string" && first !== last ? `${first} to ${last} (UTC)` : `${last} (UTC)`;
}

/** The run's own one-line outcome, from its summary or error. */
export function runSummary(run: SyncRun): string {
  if (run.sync_type === "EXTERNAL_PREDICTIONS" && run.external_collection) return externalCollectionLabel(run.external_collection);
  if (run.full_sync) {
    const { ended, total } = fullSyncProgress(run.full_sync);
    if (run.status === "RUNNING") return `${ended} of ${total} steps done`;
    if (run.full_sync.outcome !== "RUNNING") return FULL_SYNC_STATUS_LABELS[run.full_sync.outcome] ?? run.full_sync.outcome;
  }
  if (run.error_message) return run.error_message;
  const summary = run.summary;
  if ((run.status === "RUNNING" || run.status === "QUEUED") && typeof summary.current_phase === "string") return summary.current_phase;
  const pick = (key: string) => typeof summary[key] === "number" ? summary[key] as number : null;
  const settlement = summary.settlement && typeof summary.settlement === "object" ? summary.settlement as Record<string, unknown> : null;
  if (settlement && typeof settlement.examined === "number") return `${settlement.examined.toLocaleString("en-GB")} predictions checked`;
  const recovered = pick("recovered");
  if (recovered !== null) return `${recovered.toLocaleString("en-GB")} results recovered`;
  const updated = pick("updated");
  if (updated !== null) return `${updated.toLocaleString("en-GB")} fixtures updated`;
  if (run.status === "RUNNING" || run.status === "QUEUED") return run.status === "QUEUED" ? "Waiting to start" : "In progress";
  return run.status === "SUCCEEDED" ? "Completed" : "—";
}
