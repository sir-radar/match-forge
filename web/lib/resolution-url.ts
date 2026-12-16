import type { ResolutionView } from "@/lib/resolution";

// URL state is the source of truth for tab, filters, page and the open case, so
// reloads, history navigation and shared links show the same view.

export type ResolutionTab = "identity" | "fixtures" | "external" | "missing" | "parity" | "cutover" | "history";
export type ResolutionQuery = { tab: ResolutionTab; section: "results" | "files"; q: string; status: string; provider: string; kind: string; page: number; open: string; key: string };

export const PRIMARY_TABS: { key: ResolutionTab; label: string }[] = [
  { key: "identity", label: "Identity Review" },
  { key: "fixtures", label: "Fixture Review" },
  { key: "external", label: "External Predictions" },
  { key: "missing", label: "Missing Data" },
  { key: "history", label: "Resolution History" },
];

export const SECONDARY_TABS: { key: ResolutionTab; label: string }[] = [
  { key: "parity", label: "Migration Parity" },
  { key: "cutover", label: "Cutover Controls" },
];

export const TABS: { key: ResolutionTab; label: string }[] = [...PRIMARY_TABS, ...SECONDARY_TABS];

export const STATUS_OPTIONS: Record<ResolutionView, string[]> = {
  identity: ["NEEDS_REVIEW", "CONTRADICTORY", "UNRESOLVED", "BLOCKED", "VERIFIED", "QUARANTINED"],
  fixtures: ["CONTRADICTORY", "REVIEW_REQUIRED", "NEEDS_REVIEW", "BLOCKED", "RESOLVED", "AUTO_ACCEPTED", "MANUAL_ACCEPTED", "QUARANTINED"],
  // Contextual matches are policy suggestions awaiting confirmation; confirmed ones are REVIEWED_MATCH.
  external: ["NEEDS_REVIEW", "UNMATCHED", "CONTEXTUAL_MATCH", "REVIEWED_MATCH"],
  missing: ["BLOCKED"],
  results: ["NEEDS_ADMIN_REVIEW", "EVIDENCE_REQUESTED", "DEFERRED", "HELD", "RESOLVED_VERIFIED", "EVIDENCE_REJECTED", "NO_LONGER_CONFLICTING", "NOT_YET_CHECKED", "RECHECK_DUE", "IN_PROGRESS", "AWAITING_RESCHEDULE", "NO_RECORDS_RETURNED", "RESULT_NOT_PUBLISHED", "REQUEST_FAILED_RETRYING", "RATE_LIMITED", "IDENTITY_NOT_VERIFIED", "RESULT_CONFLICT", "EVIDENCE_UNQUALIFIED", "GENUINELY_UNAVAILABLE", "PROVIDER_WINDOW_EXPIRED", "CAPABILITY_UNSUPPORTED"],
  parity: ["PASS", "FAIL", "BLOCKED", "NOT_RUN"],
  cutover: ["BLOCKED", "NOT_RUN"],
  history: ["APPROVE", "REJECT", "CORRECT", "QUARANTINE", "REQUEST_EVIDENCE", "BLOCK", "REVALIDATE", "RESOLVE_DUPLICATE", "DEFER", "VERIFY", "RECOVER", "EXCLUDE", "RECHECK_PARITY", "REHEARSE_STAGE", "ROLLBACK_STAGE", "CONTRADICTORY", "REVIEW_REQUIRED", "AUTO_ACCEPTED", "MANUAL_ACCEPTED", "ORIGIN_ANCHOR", "CROSSWALK", "REVOKED", "UNIQUE", "DUPLICATE_RESOLVED", "AMBIGUOUS_QUARANTINED", "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED", "EVIDENCE_DETECTED", "EVIDENCE_REGISTERED"],
};
// Closed records leave the active tabs; a status filter can still show them. History
// keeps every decision.
export const CLOSED_STATUSES: ReadonlySet<string> = new Set(["VERIFIED", "RESOLVED", "AUTO_ACCEPTED", "MANUAL_ACCEPTED", "REVIEWED_MATCH"]);
export const QUARANTINED_STATUSES: ReadonlySet<string> = new Set(["QUARANTINED"]);

export const KNOWN_PROVIDERS: readonly { value: string; label: string }[] = [
  { value: "api_football", label: "API-Football" },
  { value: "btfscores", label: "BTFScores" },
  { value: "espn", label: "ESPN" },
  { value: "flashscore", label: "Flashscore" },
  { value: "football_data_org", label: "football-data.org" },
  { value: "football_data_uk", label: "Football-Data.co.uk" },
  { value: "fotmob", label: "FotMob" },
  { value: "official_a_leagues", label: "Australian Professional Leagues" },
  { value: "openfootball", label: "OpenFootball (Quarantined)" },
  { value: "pitchapi", label: "PitchAPI" },
  { value: "soccervital", label: "SoccerVital" },
  { value: "soccerway", label: "Soccerway" },
  { value: "statsbomb_open_data", label: "StatsBomb Open Data" },
  { value: "statsultra", label: "StatsUltra" },
  { value: "understat", label: "Understat" },
  { value: "whoscored", label: "WhoScored" },
];

export const KIND_OPTIONS: Partial<Record<ResolutionView, { value: string; label: string }[]>> = {
  identity: [{ value: "team", label: "Teams" }, { value: "competition", label: "Competitions" }, { value: "provider_competition", label: "Unmapped provider competitions" }],
  fixtures: [{ value: "fixture_discovery", label: "Soccerway discovery" }],
  missing: [{ value: "resource", label: "Source files" }, { value: "dataset", label: "Datasets" }],
  history: [{ value: "team", label: "Teams" }, { value: "competition", label: "Competitions" }, { value: "fixture", label: "Fixtures" }, { value: "result_review", label: "Disputed results" }],
};
export const PROVIDER_FILTER: Record<ResolutionView, boolean> = { identity: true, fixtures: true, external: true, missing: true, results: true, parity: false, cutover: false, history: true };

const TAB_KEYS = new Set<string>(TABS.map((tab) => tab.key));

export function plainLabel(code: string): string {
  const words = code.replaceAll("_", " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function viewFor(query: Pick<ResolutionQuery, "tab" | "section">): ResolutionView {
  return query.tab === "missing" ? (query.section === "files" ? "missing" : "results") : query.tab;
}

function first(value: string | string[] | undefined): string {
  const item = Array.isArray(value) ? value[0] : value;
  return typeof item === "string" ? item.slice(0, 256) : "";
}

export function readQuery(params: Record<string, string | string[] | undefined>): ResolutionQuery {
  const tab = first(params.tab), page = Number.parseInt(first(params.page), 10);
  return {
    tab: TAB_KEYS.has(tab) ? tab as ResolutionTab : "identity",
    section: first(params.section) === "files" ? "files" : "results",
    q: first(params.q), status: first(params.status), provider: first(params.provider), kind: first(params.kind),
    page: Number.isSafeInteger(page) && page > 0 && page < 1_000_000 ? page : 1,
    open: first(params.open), key: first(params.key),
  };
}

export function hrefFor(query: Partial<ResolutionQuery>): string {
  const params = new URLSearchParams();
  if (query.tab && query.tab !== "identity") params.set("tab", query.tab);
  if (query.tab === "missing" && query.section === "files") params.set("section", "files");
  for (const name of ["q", "status", "provider", "kind", "open", "key"] as const) if (query[name]) params.set(name, query[name]!);
  if (query.page && query.page > 1) params.set("page", String(query.page));
  const text = params.toString();
  return text ? `/admin/resolution?${text}` : "/admin/resolution";
}

export function hasFilters(query: ResolutionQuery): boolean {
  return Boolean(query.q || query.status || query.provider || query.kind || query.key);
}

export function apiQuery(query: ResolutionQuery): string {
  const params = new URLSearchParams({ page: String(query.page), page_size: "20" });
  for (const name of ["q", "status", "provider", "kind"] as const) if (query[name]) params.set(name, query[name]);
  if (query.key) params.set("case_key", query.key);
  return params.toString();
}

export function tabForView(view: ResolutionView): Pick<ResolutionQuery, "tab" | "section"> {
  if (view === "results") return { tab: "missing", section: "results" };
  if (view === "missing") return { tab: "missing", section: "files" };
  return { tab: view, section: "results" };
}
