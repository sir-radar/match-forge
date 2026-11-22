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
};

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
  total: number; page: number; page_size: number;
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
export type OfficialDetail = {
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
  };
}

export function parseOfficialDetail(value: unknown): OfficialDetail {
  const body = object(value, "official source");
  const history = object(body.history, "history");
  return {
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
