// Contract for GET /v1/admin/official-sources and its detail route. An invalid
// shape throws, so the page reports a release mismatch instead of an empty list.

export const OFFICIAL_STATUSES = [
  "DISCOVERED", "INSPECTION_REQUIRED", "ACCESS_RESTRICTED", "EXTRACTABLE", "MAPPING_REQUIRED",
  "ADAPTER_REQUIRED", "ADMITTED", "ENABLED", "PAUSED", "BLOCKED", "REJECTED", "RETIRED",
] as const;
export type OfficialStatus = (typeof OFFICIAL_STATUSES)[number];

export type OfficialAction = {
  action: string; label: string; enabled: boolean; reason?: string;
  requires_owner_approval: boolean; requires_confirmation: boolean;
};

export type OfficialRun = { run_id: string; status: string; requested_at: string; finished_at: string | null; error_message: string | null };

export type OfficialScope = {
  publisher_code: string; publisher_name: string; publisher_origin: string; canonical_domain: string;
  region: string; country_code: string | null; website: string; terms_url: string | null;
  scope_code: string; name: string; url: string; status: OfficialStatus; reason_code: string; reason: string;
  origin: string; evidence_urls: string[]; adapter: string | null; competition_id: string | null;
  competition_name: string | null; source_competition_code: string | null; season_label: string | null;
  score_basis: string | null; schedule_interval_hours: number | null; inspected_at: string | null;
  updated_at: string; revision: number; discovery: Record<string, unknown> | null;
  last_run: OfficialRun | null; last_success_at: string | null; consecutive_failures: number;
  next_due_at: string | null; active: boolean; snapshots: number; actions: OfficialAction[];
  kickoff_timezone: string | null; kickoff_timezone_evidence: OfficialTimezoneEvidence | null;
  extraction: Record<string, unknown> | null;
  /** Automation outcome and the inspection's diagnosis; absent from an older API. */
  outcome: OfficialOutcome | null; diagnosis: OfficialDiagnosis | null;
  next_attempt_at: string | null; repair_failures: number; candidate_resource: string | null;
  latest_acquisition: { fixtures: number; results: number; acquired_at: string } | null;
};

export const OFFICIAL_OUTCOMES = ["WORKING", "REPAIRING", "EXCEPTION", "CLOSED"] as const;
export type OfficialOutcome = typeof OFFICIAL_OUTCOMES[number];
export const OUTCOME_TEXT: Record<OfficialOutcome, string> = {
  WORKING: "Working and scheduled", REPAIRING: "Awaiting automated repair",
  EXCEPTION: "Technical exceptions", CLOSED: "Rejected or retired",
};
export type OfficialDiagnosis = { code: string; detail: string };
export type OfficialAutomation = {
  engine: string; outcomes: Partial<Record<OfficialOutcome, number>>;
  exceptions: Array<{ diagnosis: string; scopes: number }>; inspected_by_engine: number; unresolved: number;
  next_attempt_at: string | null; repaired: number; scopes_with_snapshots: number; fixtures: number; results: number;
  last_acquired_at: string | null;
  working: { verified: number; awaiting_acquisition: number; with_results: number; fixtures_only: number } | null;
  scheduled_retries: number; daily_cycle: OfficialDailyCycle | null;
};

// Today's reconciliation over the enabled sources; it opens at 07:00 Africa/Lagos.
export type OfficialDailyCycle = {
  opened_at: string; completed_at: string | null; last_success_at: string | null;
  scopes: number; succeeded: number; failed: number; pending: number; competitions: number;
  records_checked: number; corrections_found: number; corrections_applied: number; conflicts: number;
};

// Automatic runs share one daily slot, so an interval counts whole days.
export function scheduleText(hours: number): string {
  const days = Math.max(1, Math.ceil(hours / 24));
  return days === 1 ? "Daily from 07:00 Lagos" : `Every ${days} days from 07:00 Lagos`;
}

// Plain-language diagnoses; anything else falls back to the code.
const DIAGNOSIS_TEXT: Record<string, string> = {
  ACTIVATED: "Admitted and scheduled automatically",
  EXTRACTABLE: "Parses fixtures; waiting for score basis or evidence",
  FIXTURE_ROUTE_CLIENT_RENDERED: "Fixture page found, but neither its APIs nor its rendered page gave parsable matches",
  COMPETITION_MIXED_COMPETITIONS: "The feed mixes several MatchForge competitions",
  BROWSER_BUSY: "Waiting for the page renderer; retried automatically",
  BROWSER_UNAVAILABLE: "The page renderer could not start",
  BROWSER_RESOURCE_MISSING: "The rendered page no longer requests its match API",
  NO_FIXTURE_ROUTE_FOUND: "No fixture or result page found on the publisher's site",
  NO_PARSABLE_RESOURCE: "Readable pages, none with parsable matches",
  COMPETITION_TOO_FEW_FIXTURES: "Too few parsed fixtures to identify the competition",
  COMPETITION_NO_MATCHING_COMPETITION: "Parsed fixtures match no MatchForge competition of this gender, age and division",
  COMPETITION_WEAK_MATCH: "Parsed fixtures match a competition only weakly",
  COMPETITION_AMBIGUOUS: "Parsed fixtures match two competitions equally",
  COMPETITION_MISMATCH: "The resource belongs to another competition",
  SCORE_BASIS_REQUIRED: "Cup results need score-basis evidence",
  EVIDENCE_REQUIRED: "Needs official provenance evidence",
  ACCESS_DENIED: "Publisher refuses access (HTTP 403)", AUTH_REQUIRED: "Publisher requires sign-in",
  ROBOTS_DENIED: "robots.txt disallows the resource", REDIRECT_REVIEW: "Redirects to another site (sign-in)",
  TRANSPORT_FAILED: "No valid HTTPS response", RESPONSE_LIMIT: "Resource exceeds the 2 MB limit",
  NO_RELEVANT_RESOURCE: "Every readable page belongs to another competition",
};
export function diagnosisText(code: string) {
  return DIAGNOSIS_TEXT[code] ?? code.replaceAll("_", " ").toLowerCase();
}

export type OfficialTimezoneEvidence = { authority: string; evidence_url: string; recorded_by: string; recorded_at: string | null; note: string };

export type OfficialGate = { programme: string; gate_g1: string; gate_g2: string; canonical_writes: "GATED" | "ALLOWED"; reason: string };

export type OfficialSettings = {
  discovery_enabled: boolean; discovery_interval_hours: number; discovery_max_candidates: number;
  catalog_sha256: string | null; catalog_reconciled_at: string | null;
  discovery_last_run: (OfficialRun & { summary: Record<string, unknown> }) | null; discovery_next_due_at: string | null;
};

export type OfficialOverview = {
  gate: OfficialGate; catalog_file_sha256: string; counts: Partial<Record<OfficialStatus, number>>;
  publishers: number; publisher_options: Array<{ code: string; name: string }>; settings: OfficialSettings; scopes: OfficialScope[];
  total: number; page: number; page_size: number; automation: OfficialAutomation | null;
};

export type OfficialEvent = { event_id: number; action: string; from_status: string | null; to_status: string | null; actor: string; reason: string; details: Record<string, unknown>; recorded_at: string };
export type OfficialSnapshot = { snapshot_id: string; run_id: string | null; url: string; sha256: string; size_bytes: number; content_type: string; raw_path: string; adapter: string; records_seen: number; fixtures: number; results: number; findings: unknown[]; acquired_at: string };
export type OfficialExtraction = {
  extraction_id: string; snapshot_id: string; adapter: string; extraction_version: string; kickoff_timezone: string | null;
  run_id: string | null; fixtures: number; results: number; exact_kickoffs: number; date_only_kickoffs: number;
  finding_counts: Record<string, number>; extracted_at: string;
};
export type OfficialResultDecision = {
  decision_id: string; fixture_id: string | null; outcome: string; official_home: number | null; official_away: number | null;
  canonical_status: string | null; canonical_home: number | null; canonical_away: number | null; reason: string;
  home_team: string | null; away_team: string | null; decided_at: string; applied_at: string | null;
};
export type OfficialResourceLink = { url: string; role: string; primary: boolean; note?: string };
// The editable configuration of one scope, as the edit API reads and writes it.
export type OfficialSourceState = {
  publisher_name: string; website: string; region: string; country_code: string; terms_url: string;
  ownership_evidence_urls: string[]; name: string; competition_type: string; gender: string; age_category: string;
  season_label: string; score_basis: string; acquisition_method: string; source_competition_code: string;
  competition_id: string; resources: OfficialResourceLink[]; evidence_urls: string[]; kickoff_timezone: string;
  timezone_authority: string; timezone_evidence_url: string; extraction: Record<string, unknown> | null;
};
export type OfficialChange = { field: string; label: string; before: unknown; after: unknown };
export type OfficialRevision = {
  event_id: number; kind: string; revision_from: number; revision_to: number; rolled_back_to?: number;
  actor: string; reason: string; recorded_at: string; changes: OfficialChange[];
};
export type OfficialReadiness = { key: string; label: string; done: boolean; detail: string };
export type OfficialNextStep = { code: string; title: string; detail: string; action: string; tab: string };
export type OfficialSuggestion = { url: string; label: string; role: string; reason: string; source: string };
export type OfficialWorkspace = {
  state: OfficialSourceState; readiness: OfficialReadiness[]; next_action: OfficialNextStep;
  suggestions: OfficialSuggestion[]; revisions: OfficialRevision[]; resource_roles: Record<string, string>;
  immutable_fields: string[]; active_run_id: string | null; revision: number; canonical_domain: string;
};

export type OfficialDetail = {
  // Null when the API predates source editing.
  workspace: OfficialWorkspace | null;
  scope: OfficialScope;
  history: { inspection: Record<string, unknown> | null; events: OfficialEvent[]; snapshots: OfficialSnapshot[]; extractions: OfficialExtraction[];
    results: OfficialResultDecision[]; result_counts: Record<string, number>; runs: Array<OfficialRun & { parameters: Record<string, unknown>; summary: Record<string, unknown> }> };
};

function object(value: unknown, field: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw new Error(`${field} must be an object`);
  return value as Record<string, unknown>;
}
function text(value: unknown, field: string): string {
  if (typeof value !== "string" || value.length === 0) throw new Error(`${field} must be text`);
  return value;
}
function nullableText(value: unknown, field: string): string | null {
  return value === null || value === undefined ? null : text(value, field);
}
function integer(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) throw new Error(`${field} must be a whole number`);
  return value;
}
function nullableInteger(value: unknown, field: string): number | null {
  return value === null || value === undefined ? null : integer(value, field);
}
function boolean(value: unknown, field: string): boolean {
  if (typeof value !== "boolean") throw new Error(`${field} must be boolean`);
  return value;
}
function texts(value: unknown, field: string): string[] {
  if (!Array.isArray(value)) throw new Error(`${field} must be a list`);
  return value.map((item, index) => text(item, `${field}[${index}]`));
}
function list<T>(value: unknown, field: string, parse: (item: unknown) => T): T[] {
  if (!Array.isArray(value)) throw new Error(`${field} must be a list`);
  return value.map(parse);
}
function status(value: unknown): OfficialStatus {
  if (!OFFICIAL_STATUSES.includes(value as OfficialStatus)) throw new Error("invalid official source status");
  return value as OfficialStatus;
}

function parseRun(value: unknown): OfficialRun {
  const run = object(value, "run");
  return {
    run_id: text(run.run_id, "run_id"), status: text(run.status, "run status"), requested_at: text(run.requested_at, "requested_at"),
    finished_at: nullableText(run.finished_at, "finished_at"), error_message: nullableText(run.error_message, "error_message"),
  };
}

function parseAction(value: unknown): OfficialAction {
  const item = object(value, "action");
  return {
    action: text(item.action, "action"), label: text(item.label, "label"), enabled: boolean(item.enabled, "enabled"),
    reason: typeof item.reason === "string" ? item.reason : undefined,
    requires_owner_approval: boolean(item.requires_owner_approval, "requires_owner_approval"),
    requires_confirmation: boolean(item.requires_confirmation, "requires_confirmation"),
  };
}

export function parseOfficialScope(value: unknown): OfficialScope {
  const item = object(value, "scope");
  return {
    publisher_code: text(item.publisher_code, "publisher_code"), publisher_name: text(item.publisher_name, "publisher_name"),
    publisher_origin: text(item.publisher_origin, "publisher_origin"), canonical_domain: text(item.canonical_domain, "canonical_domain"),
    region: text(item.region, "region"), country_code: nullableText(item.country_code, "country_code"), website: text(item.website, "website"),
    terms_url: nullableText(item.terms_url, "terms_url"), scope_code: text(item.scope_code, "scope_code"), name: text(item.name, "name"),
    url: text(item.url, "url"), status: status(item.status), reason_code: text(item.reason_code, "reason_code"), reason: text(item.reason, "reason"),
    origin: text(item.origin, "origin"), evidence_urls: texts(item.evidence_urls, "evidence_urls"), adapter: nullableText(item.adapter, "adapter"),
    competition_id: nullableText(item.competition_id, "competition_id"), competition_name: nullableText(item.competition_name, "competition_name"),
    source_competition_code: nullableText(item.source_competition_code, "source_competition_code"),
    season_label: nullableText(item.season_label, "season_label"), score_basis: nullableText(item.score_basis, "score_basis"),
    schedule_interval_hours: nullableInteger(item.schedule_interval_hours, "schedule_interval_hours"),
    inspected_at: nullableText(item.inspected_at, "inspected_at"), updated_at: text(item.updated_at, "updated_at"),
    revision: integer(item.revision, "revision"),
    discovery: item.discovery === null || item.discovery === undefined ? null : object(item.discovery, "discovery"),
    last_run: item.last_run === null ? null : parseRun(item.last_run), last_success_at: nullableText(item.last_success_at, "last_success_at"),
    consecutive_failures: integer(item.consecutive_failures, "consecutive_failures"), next_due_at: nullableText(item.next_due_at, "next_due_at"),
    active: boolean(item.active, "active"), snapshots: integer(item.snapshots, "snapshots"), actions: list(item.actions, "actions", parseAction),
    kickoff_timezone: nullableText(item.kickoff_timezone, "kickoff_timezone"),
    kickoff_timezone_evidence: parseTimezoneEvidence(item.kickoff_timezone_evidence),
    extraction: item.extraction === null || item.extraction === undefined ? null : object(item.extraction, "extraction"),
    outcome: (OFFICIAL_OUTCOMES as readonly unknown[]).includes(item.outcome) ? item.outcome as OfficialOutcome : null,
    diagnosis: parseDiagnosis(item.diagnosis),
    next_attempt_at: nullableText(item.next_attempt_at ?? null, "next_attempt_at"),
    repair_failures: item.repair_failures === undefined ? 0 : integer(item.repair_failures, "repair_failures"),
    candidate_resource: nullableText(item.candidate_resource ?? null, "candidate_resource"),
    latest_acquisition: parseAcquisition(item.latest_acquisition),
  };
}

function parseAcquisition(value: unknown): OfficialScope["latest_acquisition"] {
  if (value === null || value === undefined) return null;
  const item = object(value, "latest_acquisition");
  return { fixtures: integer(item.fixtures, "fixtures"), results: integer(item.results, "results"), acquired_at: text(item.acquired_at, "acquired_at") };
}

function parseWorking(value: unknown): OfficialAutomation["working"] {
  if (value === null || value === undefined) return null;
  const item = object(value, "working");
  return {
    verified: integer(item.verified, "verified"), awaiting_acquisition: integer(item.awaiting_acquisition, "awaiting_acquisition"),
    with_results: integer(item.with_results, "with_results"), fixtures_only: integer(item.fixtures_only, "fixtures_only"),
  };
}

function parseDiagnosis(value: unknown): OfficialDiagnosis | null {
  if (value === null || value === undefined) return null;
  const item = object(value, "diagnosis");
  return { code: text(item.code, "diagnosis code"), detail: typeof item.detail === "string" ? item.detail : "" };
}

function parseDailyCycle(value: unknown): OfficialDailyCycle | null {
  if (value === null || value === undefined) return null;
  const item = object(value, "daily_cycle");
  const count = (key: string) => integer(item[key], `daily_cycle.${key}`);
  return {
    opened_at: text(item.opened_at, "daily_cycle.opened_at"), completed_at: nullableText(item.completed_at, "daily_cycle.completed_at"),
    last_success_at: nullableText(item.last_success_at, "daily_cycle.last_success_at"),
    scopes: count("scopes"), succeeded: count("succeeded"), failed: count("failed"), pending: count("pending"), competitions: count("competitions"),
    records_checked: count("records_checked"), corrections_found: count("corrections_found"),
    corrections_applied: count("corrections_applied"), conflicts: count("conflicts"),
  };
}

function parseAutomation(value: unknown): OfficialAutomation | null {
  if (value === null || value === undefined) return null;
  const item = object(value, "automation");
  const outcomes = object(item.outcomes, "automation outcomes");
  return {
    engine: text(item.engine, "engine"),
    outcomes: Object.fromEntries(Object.entries(outcomes)
      .filter(([key]) => (OFFICIAL_OUTCOMES as readonly string[]).includes(key))
      .map(([key, count]) => [key, integer(count, `outcomes.${key}`)])),
    exceptions: list(item.exceptions, "exceptions", (entry) => {
      const row = object(entry, "exception");
      return { diagnosis: text(row.diagnosis, "diagnosis"), scopes: integer(row.scopes, "scopes") };
    }),
    inspected_by_engine: integer(item.inspected_by_engine, "inspected_by_engine"), unresolved: integer(item.unresolved, "unresolved"),
    next_attempt_at: nullableText(item.next_attempt_at, "next_attempt_at"), repaired: integer(item.repaired, "repaired"),
    scopes_with_snapshots: integer(item.scopes_with_snapshots, "scopes_with_snapshots"),
    fixtures: integer(item.fixtures, "fixtures"), results: integer(item.results, "results"),
    last_acquired_at: nullableText(item.last_acquired_at, "last_acquired_at"),
    working: parseWorking(item.working),
    daily_cycle: parseDailyCycle(item.daily_cycle),
    scheduled_retries: item.scheduled_retries === undefined ? 0 : integer(item.scheduled_retries, "scheduled_retries"),
  };
}

function parseTimezoneEvidence(value: unknown): OfficialTimezoneEvidence | null {
  if (value === null || value === undefined) return null;
  const item = object(value, "kickoff_timezone_evidence");
  return {
    authority: text(item.authority, "timezone authority"), evidence_url: text(item.evidence_url, "timezone evidence_url"),
    recorded_by: typeof item.recorded_by === "string" ? item.recorded_by : "", recorded_at: nullableText(item.recorded_at, "recorded_at"),
    note: typeof item.note === "string" ? item.note : "",
  };
}

function nullableScore(value: unknown, field: string): number | null {
  return value === null || value === undefined ? null : integer(value, field);
}

function parseResultDecision(value: unknown): OfficialResultDecision {
  const item = object(value, "result decision");
  return {
    decision_id: text(item.decision_id, "decision_id"), fixture_id: nullableText(item.fixture_id, "fixture_id"),
    outcome: text(item.outcome, "outcome"), official_home: nullableScore(item.official_home, "official_home"),
    official_away: nullableScore(item.official_away, "official_away"), canonical_status: nullableText(item.canonical_status, "canonical_status"),
    canonical_home: nullableScore(item.canonical_home, "canonical_home"), canonical_away: nullableScore(item.canonical_away, "canonical_away"),
    reason: text(item.reason, "reason"), home_team: nullableText(item.home_team, "home_team"), away_team: nullableText(item.away_team, "away_team"),
    decided_at: text(item.decided_at, "decided_at"), applied_at: nullableText(item.applied_at, "applied_at"),
  };
}

function parseExtraction(value: unknown): OfficialExtraction {
  const item = object(value, "extraction");
  const counts = object(item.finding_counts ?? {}, "finding_counts");
  return {
    extraction_id: text(item.extraction_id, "extraction_id"), snapshot_id: text(item.snapshot_id, "snapshot_id"),
    adapter: text(item.adapter, "adapter"), extraction_version: text(item.extraction_version, "extraction_version"),
    kickoff_timezone: nullableText(item.kickoff_timezone, "kickoff_timezone"), run_id: nullableText(item.run_id, "run_id"),
    fixtures: integer(item.fixtures, "fixtures"), results: integer(item.results, "results"),
    exact_kickoffs: integer(item.exact_kickoffs, "exact_kickoffs"), date_only_kickoffs: integer(item.date_only_kickoffs, "date_only_kickoffs"),
    finding_counts: Object.fromEntries(Object.entries(counts).map(([key, count]) => [key, integer(count, `finding_counts.${key}`)])),
    extracted_at: text(item.extracted_at, "extracted_at"),
  };
}

export function parseOfficialOverview(value: unknown): OfficialOverview {
  const body = object(value, "official sources");
  const gate = object(body.gate, "gate");
  const settings = object(body.settings, "settings");
  const counts = object(body.counts, "counts");
  return {
    gate: {
      programme: typeof gate.programme === "string" ? gate.programme : "", gate_g1: text(gate.gate_g1, "gate_g1"), gate_g2: text(gate.gate_g2, "gate_g2"),
      canonical_writes: gate.canonical_writes === "ALLOWED" ? "ALLOWED" : "GATED", reason: text(gate.reason, "gate reason"),
    },
    catalog_file_sha256: typeof body.catalog_file_sha256 === "string" ? body.catalog_file_sha256 : "",
    counts: Object.fromEntries(Object.entries(counts).map(([key, count]) => [status(key), integer(count, `counts.${key}`)])),
    publishers: integer(body.publishers, "publishers"),
    publisher_options: list(body.publisher_options, "publisher_options", (item) => {
      const option = object(item, "publisher option");
      return { code: text(option.code, "code"), name: text(option.name, "name") };
    }),
    settings: {
      discovery_enabled: boolean(settings.discovery_enabled, "discovery_enabled"),
      discovery_interval_hours: integer(settings.discovery_interval_hours, "discovery_interval_hours"),
      discovery_max_candidates: integer(settings.discovery_max_candidates, "discovery_max_candidates"),
      catalog_sha256: nullableText(settings.catalog_sha256, "catalog_sha256"),
      catalog_reconciled_at: nullableText(settings.catalog_reconciled_at, "catalog_reconciled_at"),
      discovery_last_run: settings.discovery_last_run === null || settings.discovery_last_run === undefined ? null
        : { ...parseRun(settings.discovery_last_run), summary: object(object(settings.discovery_last_run, "discovery_last_run").summary ?? {}, "summary") },
      discovery_next_due_at: nullableText(settings.discovery_next_due_at, "discovery_next_due_at"),
    },
    scopes: list(body.scopes, "scopes", parseOfficialScope),
    total: integer(body.total, "total"), page: integer(body.page, "page"), page_size: integer(body.page_size, "page_size"),
    automation: parseAutomation(body.automation),
  };
}

function optionalText(value: unknown, field: string): string {
  if (value === null || value === undefined) return "";
  if (typeof value !== "string") throw new Error(`${field} must be text`);
  return value;
}
function urls(value: unknown, field: string): string[] {
  return value === null || value === undefined ? [] : texts(value, field);
}

function parseSourceState(value: unknown): OfficialSourceState {
  const item = object(value, "state");
  const field = (key: string) => optionalText(item[key], key);
  return {
    publisher_name: text(item.publisher_name, "publisher_name"), website: text(item.website, "website"),
    region: text(item.region, "region"), country_code: field("country_code"), terms_url: field("terms_url"),
    ownership_evidence_urls: urls(item.ownership_evidence_urls, "ownership_evidence_urls"), name: text(item.name, "name"),
    competition_type: field("competition_type"), gender: field("gender"), age_category: field("age_category"),
    season_label: field("season_label"), score_basis: field("score_basis"), acquisition_method: field("acquisition_method"),
    source_competition_code: field("source_competition_code"), competition_id: field("competition_id"),
    resources: list(item.resources, "resources", (entry) => {
      const link = object(entry, "resource");
      return { url: text(link.url, "resource url"), role: text(link.role, "resource role"), primary: boolean(link.primary, "primary"),
        note: typeof link.note === "string" ? link.note : undefined };
    }),
    evidence_urls: urls(item.evidence_urls, "evidence_urls"), kickoff_timezone: field("kickoff_timezone"),
    timezone_authority: field("timezone_authority"), timezone_evidence_url: field("timezone_evidence_url"),
    extraction: item.extraction === null || item.extraction === undefined ? null : object(item.extraction, "extraction"),
  };
}

function parseChange(value: unknown): OfficialChange {
  const item = object(value, "change");
  return { field: text(item.field, "field"), label: text(item.label, "label"), before: item.before ?? null, after: item.after ?? null };
}

export function parseWorkspace(value: unknown): OfficialWorkspace | null {
  if (value === undefined || value === null) return null;
  const item = object(value, "workspace");
  const next = object(item.next_action, "next_action");
  return {
    state: parseSourceState(item.state),
    readiness: list(item.readiness, "readiness", (entry) => {
      const row = object(entry, "readiness");
      return { key: text(row.key, "key"), label: text(row.label, "label"), done: boolean(row.done, "done"), detail: optionalText(row.detail, "detail") };
    }),
    next_action: { code: text(next.code, "code"), title: text(next.title, "title"), detail: optionalText(next.detail, "detail"),
      action: text(next.action, "action"), tab: text(next.tab, "tab") },
    suggestions: list(item.suggestions, "suggestions", (entry) => {
      const row = object(entry, "suggestion");
      return { url: text(row.url, "url"), label: optionalText(row.label, "label"), role: text(row.role, "role"),
        reason: optionalText(row.reason, "reason"), source: optionalText(row.source, "source") };
    }),
    revisions: list(item.revisions, "revisions", (entry) => {
      const row = object(entry, "revision");
      return { event_id: integer(row.event_id, "event_id"), kind: text(row.kind, "kind"),
        revision_from: integer(row.revision_from, "revision_from"), revision_to: integer(row.revision_to, "revision_to"),
        rolled_back_to: typeof row.rolled_back_to === "number" ? row.rolled_back_to : undefined,
        actor: text(row.actor, "actor"), reason: text(row.reason, "reason"), recorded_at: text(row.recorded_at, "recorded_at"),
        changes: row.changes === null || row.changes === undefined ? [] : list(row.changes, "changes", parseChange) };
    }),
    resource_roles: Object.fromEntries(Object.entries(object(item.resource_roles, "resource_roles")).map(([key, label]) => [key, text(label, key)])),
    immutable_fields: texts(item.immutable_fields, "immutable_fields"),
    active_run_id: nullableText(item.active_run_id, "active_run_id"),
    revision: integer(item.revision, "revision"), canonical_domain: text(item.canonical_domain, "canonical_domain"),
  };
}

export function parseOfficialDetail(value: unknown): OfficialDetail {
  const body = object(value, "official source");
  const history = object(body.history, "history");
  return {
    workspace: parseWorkspace(body.workspace),
    scope: parseOfficialScope(body.scope),
    history: {
      inspection: history.inspection === null || history.inspection === undefined ? null : object(history.inspection, "inspection"),
      events: list(history.events, "events", (item) => {
        const event = object(item, "event");
        return {
          event_id: integer(event.event_id, "event_id"), action: text(event.action, "event action"),
          from_status: nullableText(event.from_status, "from_status"), to_status: nullableText(event.to_status, "to_status"),
          actor: text(event.actor, "actor"), reason: text(event.reason, "reason"), details: object(event.details, "details"),
          recorded_at: text(event.recorded_at, "recorded_at"),
        };
      }),
      snapshots: list(history.snapshots, "snapshots", (item) => {
        const snapshot = object(item, "snapshot");
        return {
          snapshot_id: text(snapshot.snapshot_id, "snapshot_id"), run_id: nullableText(snapshot.run_id, "run_id"), url: text(snapshot.url, "url"),
          sha256: text(snapshot.sha256, "sha256"), size_bytes: integer(snapshot.size_bytes, "size_bytes"),
          content_type: text(snapshot.content_type, "content_type"), raw_path: text(snapshot.raw_path, "raw_path"),
          adapter: text(snapshot.adapter, "adapter"), records_seen: integer(snapshot.records_seen, "records_seen"),
          fixtures: integer(snapshot.fixtures, "fixtures"), results: integer(snapshot.results, "results"),
          findings: Array.isArray(snapshot.findings) ? snapshot.findings : [], acquired_at: text(snapshot.acquired_at, "acquired_at"),
        };
      }),
      // Older API builds have no extractions; treat a missing list as empty.
      extractions: history.extractions === undefined ? [] : list(history.extractions, "extractions", parseExtraction),
      // Older API builds have no official result decisions.
      results: history.results === undefined ? [] : list(history.results, "results", parseResultDecision),
      result_counts: history.result_counts === undefined ? {} : Object.fromEntries(
        Object.entries(object(history.result_counts, "result_counts")).map(([key, count]) => [key, integer(count, `result_counts.${key}`)])),
      runs: list(history.runs, "runs", (item) => {
        const run = object(item, "run");
        return { ...parseRun(run), parameters: object(run.parameters, "parameters"), summary: object(run.summary ?? {}, "summary") };
      }),
    },
  };
}

export const STATUS_TEXT: Record<OfficialStatus, string> = {
  DISCOVERED: "Discovered", INSPECTION_REQUIRED: "Inspection required", ACCESS_RESTRICTED: "Access restricted",
  EXTRACTABLE: "Extractable", MAPPING_REQUIRED: "Mapping required", ADAPTER_REQUIRED: "Adapter required",
  ADMITTED: "Admitted", ENABLED: "Scheduled", PAUSED: "Paused", BLOCKED: "Blocked", REJECTED: "Rejected", RETIRED: "Retired",
};
