// Pure decisions behind the External Sources Admin actions. Components render
// what these return, so every state maps to one tested primary action and one
// plain-language explanation.

export type SourceState = {
  engine: string;
  lifecycle: string;
  approved_version: number | null;
  candidate_version: number | null;
  activation_ready: boolean;
  removable: boolean;
  last_collection_status?: string | null;
};

export type SourceActionKind =
  | "pause" | "resume" | "complete_setup" | "fix_mapping" | "retry" | "approve"
  | "review_access" | "custom_adapter" | "edit" | "history" | "remove_draft";

export type SourceAction = { kind: SourceActionKind; label: string; owner: boolean };

const ACTIONS: Record<SourceActionKind, SourceAction> = {
  pause: { kind: "pause", label: "Pause", owner: true },
  resume: { kind: "resume", label: "Resume", owner: true },
  complete_setup: { kind: "complete_setup", label: "Complete Setup", owner: false },
  fix_mapping: { kind: "fix_mapping", label: "Fix Mapping", owner: false },
  retry: { kind: "retry", label: "Retry Collection", owner: true },
  approve: { kind: "approve", label: "Approve & Activate", owner: true },
  review_access: { kind: "review_access", label: "Review Access", owner: true },
  custom_adapter: { kind: "custom_adapter", label: "Custom Adapter Required", owner: false },
  edit: { kind: "edit", label: "Edit Configuration", owner: false },
  history: { kind: "history", label: "View History", owner: false },
  remove_draft: { kind: "remove_draft", label: "Remove Draft", owner: true },
};

export type IssueCategory = "mapping" | "transient" | "rate_limited" | "access" | "paused" | "configuration" | "unpublished" | "unknown";

const MAPPING = new Set(["PARSER_BROKEN", "UNSUPPORTED_CONTENT", "SOURCE_TEST_FAILED", "PARTIAL"]);
const TRANSIENT = new Set(["TRANSPORT_FAILED", "HTTP_TRANSIENT", "HTTP_ERROR", "TECHNICALLY_UNAVAILABLE", "PERSISTENCE_FAILED", "REQUEST_LIMIT", "RESPONSE_LIMIT", "SOURCE_BUSY", "ROBOTS_UNAVAILABLE"]);
const RATE_LIMITED = new Set(["RATE_LIMITED", "SOURCE_COOLDOWN"]);
const ACCESS = new Set(["ACCESS_DENIED", "ROBOTS_DENIED", "AUTH_REQUIRED", "PAID_ONLY", "RESTRICTED_DESTINATION", "REDIRECT_REVIEW", "REDIRECT_LIMIT", "REVIEW_REQUIRED", "SOURCE_ACCESS_REVIEW"]);
const HEALTHY = new Set(["ENABLED", "NO_PREDICTIONS"]);

export function issueCategory(status: string | null | undefined): IssueCategory | null {
  if (!status || HEALTHY.has(status)) return null;
  if (MAPPING.has(status)) return "mapping";
  if (RATE_LIMITED.has(status)) return "rate_limited";
  if (TRANSIENT.has(status)) return "transient";
  if (ACCESS.has(status)) return "access";
  if (status === "SOURCE_DISABLED") return "paused";
  if (status === "NO_DATE_PAGE" || status === "OUTSIDE_WINDOW") return "configuration";
  if (status === "NOT_YET_PUBLISHED") return "unpublished";
  return "unknown";
}

const ISSUES: Record<IssueCategory, { title: string; explanation: string }> = {
  mapping: { title: "Website layout changed", explanation: "The source's prediction page no longer matches the saved mapping." },
  transient: { title: "Collection failed", explanation: "MatchForge couldn't retrieve predictions from this source. This is usually temporary." },
  rate_limited: { title: "Rate limited", explanation: "The website temporarily rejected requests. Retry becomes available after its cooldown." },
  access: { title: "Access review required", explanation: "The website refused automated access or needs an owner access decision." },
  paused: { title: "Source paused", explanation: "Collection is paused, so this source was skipped." },
  configuration: { title: "No page for this day", explanation: "The published pages exclude this date." },
  unpublished: { title: "Awaiting publication", explanation: "MatchForge will check this date again." },
  unknown: { title: "Needs attention", explanation: "The last collection did not complete." },
};

export function describeIssue(status: string | null | undefined) {
  const category = issueCategory(status);
  return category ? { category, ...ISSUES[category] } : null;
}

// One primary action for the registry row, chosen from the source's state.
export function primaryAction(source: SourceState): SourceAction | null {
  if (source.engine === "MANUAL" || source.engine === "UNKNOWN") return null;
  if (source.lifecycle === "RETIRED") return ACTIONS.history;
  if (source.activation_ready) return ACTIONS.approve;
  if (source.lifecycle === "CUSTOM_ADAPTER_REQUIRED") return ACTIONS.custom_adapter;
  if (source.lifecycle === "CONFIGURING" && source.engine === "CUSTOM") return ACTIONS.approve;
  // A repaired mapping waits for approval while the approved revision keeps collecting.
  if (source.lifecycle === "ACTIVE" && source.engine === "DECLARATIVE" && source.candidate_version !== source.approved_version) return ACTIONS.approve;
  if (source.lifecycle === "ACTIVE") return activeAction(source);
  if (source.lifecycle === "PAUSED") {
    return source.approved_version !== null || source.engine === "CUSTOM" ? ACTIONS.resume : ACTIONS.complete_setup;
  }
  if (source.engine === "UNAVAILABLE") return null;
  return ACTIONS.complete_setup;
}

function activeAction(source: SourceState): SourceAction {
  switch (issueCategory(source.last_collection_status)) {
    case "mapping": return source.engine === "DECLARATIVE" ? ACTIONS.fix_mapping : ACTIONS.retry;
    case "transient": return ACTIONS.retry;
    case "access": return ACTIONS.review_access;
    default: return ACTIONS.pause;
  }
}

// Further actions valid for the state, shown beside the primary one.
export function secondaryActions(source: SourceState): SourceAction[] {
  const primary = primaryAction(source)?.kind;
  const actions: SourceAction[] = [];
  if (source.lifecycle === "ACTIVE" && primary !== "pause") actions.push(ACTIONS.pause);
  if (source.removable && source.lifecycle === "DRAFT") actions.push(ACTIONS.remove_draft);
  return actions;
}

export function attemptAction(attempt: { status: string; attempted: boolean; lifecycle: string }): SourceAction | null {
  if (attempt.lifecycle === "PAUSED") return ACTIONS.resume;
  if (attempt.lifecycle !== "ACTIVE") return null;
  if (!attempt.attempted) return null;
  switch (issueCategory(attempt.status)) {
    case "mapping": return ACTIONS.fix_mapping;
    case "transient": case "rate_limited": case "unknown": return ACTIONS.retry;
    case "access": return ACTIONS.review_access;
    default: return null;
  }
}

export type PerformanceRow = {
  tracked: number; associated: number; won: number; lost: number; pending: number; retrospective: number;
};

export const MIN_RELIABLE_SAMPLE = 30;

// Plain-language reading of one cohort. A high hit rate on a small sample is
// never called reliable.
export function interpretPerformance(row: PerformanceRow): string {
  const settled = row.won + row.lost;
  const coverage = row.tracked ? row.associated / row.tracked : 0;
  if (!row.tracked) return "No predictions collected in this period.";
  if (row.tracked >= 10 && coverage < 0.5) {
    return "Many predictions collected, but fixture matching remains low, so few can be settled.";
  }
  if (!settled) {
    return row.pending ? "Results are still pending for these predictions." : "Not enough verified results to assess this source.";
  }
  const rate = row.won / settled;
  if (settled < MIN_RELIABLE_SAMPLE) {
    const tone = rate >= 0.6 ? "Strong recent results" : rate >= 0.4 ? "Mixed recent results" : "Weak recent results";
    return `${tone}, but only ${settled} eligible settled prediction${settled === 1 ? "" : "s"}; too few to judge.`;
  }
  if (rate >= 0.6) return `Consistently strong over ${settled} settled predictions.`;
  if (rate >= 0.45) return `Moderate accuracy over ${settled} settled predictions.`;
  return `Below-average accuracy over ${settled} settled predictions.`;
}
