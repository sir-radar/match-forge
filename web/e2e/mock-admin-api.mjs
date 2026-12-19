// Deterministic stand-in for the private Admin API, used by synthetic browser
// tests. The Next server (not the browser) calls it, exactly as it calls the Go
// API. Special search terms trigger classified failures. Real-backend journeys
// set MATCHFORGE_REMEDIATION_BACKEND and never use this server.
import { readFileSync } from "node:fs";
import { createServer } from "node:http";

const port = Number(process.env.MOCK_ADMIN_PORT ?? 58097);
const origin = process.env.MOCK_ADMIN_ORIGIN ?? "http://127.0.0.1:3009";
const digest = "a".repeat(64);
const log = [];

// The page's first render has no backup running. Browser tests drive the rest themselves.
const backupOverview = { ...JSON.parse(readFileSync(new URL("../test-fixtures/backup-status.json", import.meta.url), "utf8")), active: null };

const releaseDate = "2026-11-18T02:16:31Z";
const releaseGates = { ci: "PASS", backup: "PASS", migration: "PASS", service: "PASS", recovery: "NOT_REQUIRED" };
const releaseHistory = Array.from({ length: 21 }, (_, index) => ({
  release_id: `release-${index}`, sha: String(index).padStart(2, "0").repeat(20), kind: "MERGE",
  state: "SUCCEEDED", step: "VERIFY", attempts: 0, discovered_at: releaseDate, gates: releaseGates,
}));
const firstRestore = { sha: releaseHistory[20].sha, bytes: 30_000_000_000, seconds: 1200 };
const latestRestore = { sha: releaseHistory[0].sha, bytes: 31_000_000_000, seconds: 600, mode: "STAGED_PARALLEL", jobs: 4 };
const latestRelease = {
  ...releaseHistory[0],
  backup_requirement: "VERIFIED_RESTORE",
  backup_point: {
    destination: "internal-ssd", snapshot_id: digest, bytes: latestRestore.bytes,
    restore_rehearsal: { status: "PASS", duration_seconds: latestRestore.seconds, mode: latestRestore.mode, jobs: latestRestore.jobs },
    timings: { dump_and_upload_seconds: 300, stage_and_checksum_seconds: 145, archive_list_seconds: 0.5 },
  },
  restore_comparison: { status: "COMPARABLE", current: latestRestore, previous: firstRestore, improvement_percent: 50 },
};
releaseHistory[0] = latestRelease;
const retryToken = "f".repeat(32);
const failedRelease = {
  ...releaseHistory[1], state: "FAILED", step: "PREPARE", outcome: "Build failed.",
  retry_action: { token: retryToken },
};
releaseHistory[1] = failedRelease;

function releasePage(number) {
  const page = Math.min(number, 2);
  return {
    installed: true, updated_at: releaseDate, serving_commit: latestRelease.sha, serving_matches: true,
    deployment_pause: { paused: false },
    queue: { target: null, blocked_on: null, pending: 0, last_failure: null },
    running: { sha: latestRelease.sha, release_id: latestRelease.release_id, verified: true, migration_version: 202611200600, deployed_at: releaseDate },
    active_operations: [{
      id: "fixture-integrity-check", handler: "fixture-integrity@1", classification: "APPROVAL_REQUIRED",
      purpose: "Verify fixture integrity", environment: "operating", database: "football",
      source_pr: 400, merge_sha: latestRelease.sha, depends_on: [], status: "WAITING_FOR_APPROVAL",
      reason: "Waiting for confirmation of the reviewed scope.", processed: 8, remaining: 12,
    }],
    previous: null, latest_merged: latestRelease, releases: releaseHistory.slice((page - 1) * 20, page * 20),
    pagination: { page, page_size: 20, total_items: 21, total_pages: 2 },
    agent: { last_cycle_at: releaseDate, remote: "AVAILABLE", message: "", health: "CURRENT" },
    recovery: { pitr: "DISABLED", wal_rate_bytes_per_day: null },
  };
}

const teamKey = (n) => `team:00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const identity = Array.from({ length: 25 }, (_, index) => ({
  case_key: teamKey(index + 1), kind: "team", name: `Club ${index + 1}`, provider: index % 2 ? "fotmob" : "api_football", country: "England",
  status: index === 0 ? "NEEDS_REVIEW" : index % 3 ? "BLOCKED" : "UNRESOLVED", reason: index === 0 ? "EXISTING_EXPLICIT_CROSSWALK" : "RETAINED_SOURCE_EVIDENCE_REQUIRED",
  problem: index === 0 ? "Existing explicit crosswalk." : "The provider's retained source does not prove this mapping yet.",
  next_step: index === 0 ? "Review proposed match" : index % 3 ? "Find missing provider evidence" : "Verify team mapping",
}));
const views = {
  identity,
  fixtures: [{ case_key: "fixture_record:00000000-0000-4000-8000-0000000000f1", kind: "fixture", name: "Northside vs Southside", provider: "", status: "BLOCKED", reason: "AMBIGUOUS_QUARANTINED", problem: "Several records may describe this fixture, so it is quarantined until one is chosen with evidence.", next_step: "Inspect history qualification" }],
  external: [{ case_key: "external_prediction:00000000-0000-4000-8000-0000000000e1", kind: "external_prediction", name: "Everton vs Chelsea · 2026-10-17", provider: "matchoutlook", status: "NEEDS_REVIEW", reason: "MULTIPLE_CANDIDATES", candidates: 2, problem: "Multiple candidates.", next_step: "Confirm prediction fixture" }],
  missing: [{ case_key: "resource:00000000-0000-4000-8000-0000000000d1", kind: "resource", name: "season-2019.csv", provider: "football_data_uk", status: "BLOCKED", reason: "REGISTERED_FILE_MISSING", problem: "A registered source file is missing from retained storage.", next_step: "Review unavailable file" }],
  results: [
    { case_key: "result:00000000-0000-4000-8000-0000000000c1", kind: "result", fixture_id: "00000000-0000-4000-8000-0000000000c1", name: "Leeds vs Hull", competition: "Championship", kickoff_at: "2026-11-01T15:00:00Z", fixture_status: "FINISHED", identity_status: "VERIFIED", routed: true, providers: ["fotmob"], status: "NOT_YET_CHECKED", reason: "MISSING_SCORE", due: true, in_progress: false, detail: null, problem: "The fixture finished but has no final score.", next_step: "Recover missing result" },
    { case_key: "result:00000000-0000-4000-8000-0000000000c2", kind: "result", fixture_id: "00000000-0000-4000-8000-0000000000c2", name: "Bath vs Bristol", competition: "National League", kickoff_at: "2026-11-02T15:00:00Z", fixture_status: "SCHEDULED", identity_status: "PROVISIONAL", routed: false, providers: [], status: "IDENTITY_NOT_VERIFIED", reason: "OVERDUE_UNFINISHED", due: false, in_progress: false, detail: null, problem: "Kick-off was over four hours ago but the fixture is not finished.", next_step: "Verify fixture identity first" },
  ],
  parity: [{ case_key: "parity:identity_and_canonical_state", name: "identity and canonical state", status: "BLOCKED", reason: "COMPLETE_SCOPE_REQUIRED", problem: "Complete scope required.", next_step: "Inspect parity check" }],
  cutover: [{ case_key: "stage:8", name: "Read models", status: "BLOCKED", reason: "MANDATORY_PARITY_UNMET", problem: "Mandatory parity unmet.", next_step: "Inspect migration blocker" }],
  history: [{ case_key: teamKey(1), event_id: "e1", kind: "team", provider: "api_football", status: "REQUEST_EVIDENCE", action: "REQUEST_EVIDENCE", reason: "Waiting for provider proof", recorded_at: "2026-11-10T10:00:00Z", source: "resolution_review_events", detail: { actor: "owner:0123456789abcdef" }, problem: "Waiting for provider proof.", next_step: "Show decision details" }],
};

const action = (name, label, effect, eligible = true, extra = {}) => ({ action: name, label, effect, eligible, blocked_reason: eligible ? null : extra.blocked_reason, approval_required: true, ...extra });
const guidance = (overrides) => ({ problem: "Problem.", owner: "Owner", recommended: null, actions: [], missing_evidence: [], blockers: [], auto_recoverable: false, approval_required: true, expected_impact: "Impact.", downstream: "Downstream stays pending until verified.", ...overrides });
function detail(key) {
  if (key === teamKey(1)) {
    const approve = action("APPROVE", "Verify mapping", "Admits this mapping for future decisions. Earlier forecasts stay unchanged.");
    return { case_key: key, status: "NEEDS_REVIEW", evidence_version: digest, candidates: [{ mapping_id: "m1", name: "Club One", provider: "fotmob", reason: "EXISTING_EXPLICIT_CROSSWALK" }],
      guidance: guidance({ problem: "Existing explicit crosswalk.", owner: "Identity admissions and corrections", recommended: approve, expected_impact: "2 fixtures use this team.",
        actions: [approve, action("REJECT", "Reject candidate", "Records that the chosen candidate is not this entity.", true, { options: [{ value: { target_mapping_id: "m1" }, label: "Club One (fotmob)", basis: "Existing explicit crosswalk." }] }), action("QUARANTINE", "Quarantine mapping", "Withdraws trust.", false, { blocked_reason: "Only a verified mapping can be quarantined" }), action("REQUEST_EVIDENCE", "Request more evidence", "Records that more source evidence is needed.")] }) };
  }
  if (key.startsWith("team:")) {
    const request = action("REQUEST_EVIDENCE", "Request more evidence", "Records that more source evidence is needed. Nothing else changes.");
    return { case_key: key, status: "BLOCKED", evidence_version: digest, guidance: guidance({ problem: "The provider's retained source does not prove this mapping yet.", recommended: request, missing_evidence: ["Retained provider evidence linking this provider entity to the canonical one"], actions: [request, action("APPROVE", "Verify mapping", "Admits.", false, { blocked_reason: "No retained admission evidence proposes this mapping" })] }) };
  }
  if (key === "stage:8") {
    const rehearse = action("REHEARSE_STAGE", "Run isolated rehearsal", "Runs the stage on an isolated database and restores the prior route.");
    return { case_key: key, status: "BLOCKED", evidence_version: digest, order: 8, current_route: "LEGACY", rehearsal_status: "NOT_RUN", environment: "ISOLATED",
      guidance: guidance({ problem: "Mandatory parity unmet.", owner: "Migration stage controls", recommended: rehearse, blockers: ["Blocked; complete parity and separate acceptance required."],
        actions: [rehearse, action("SWITCH_STAGE", "Switch production stage", "Would move production traffic.", false, { blocked_reason: "Production switching is prohibited until complete parity, upstream cutover and separate owner acceptance" })] }) };
  }
  if (key.startsWith("parity:")) {
    const recheck = action("RECHECK_PARITY", "Recheck parity evidence", "Rechecks retained comparison evidence and current diagnostics. This is never a full production-scope parity run.");
    return { case_key: key, status: "BLOCKED", evidence_version: digest, guidance: guidance({ problem: "Complete scope required.", owner: "Migration parity", recommended: recheck, actions: [recheck] }) };
  }
  return null;
}

// Bulk external approval journeys use their own provider namespace (bulk-…), so the
// parallel desktop and mobile projects never see each other's approvals.
const bulkApproved = new Set();
const bulkCandidate = (n) => ({ home_team: `Home ${n}`, away_team: `Away ${n}`, competition: "Test League", kickoff_at: "2026-11-20T15:00:00Z", identity_status: "VERIFIED", date_relation: "SAME_DAY", competition_relation: "MATCH", orientation: "HOME_AWAY" });
function bulkRows(provider) {
  const row = (n, status, reason, eligible) => ({
    case_key: `external_prediction:${provider}-${status === "CONTEXTUAL_MATCH" ? "cm" : "nr"}-${String(n).padStart(2, "0")}${eligible ? "" : "-blocked"}`, kind: "external_prediction",
    name: `Pick ${status === "CONTEXTUAL_MATCH" ? "CM" : "NR"} ${n} · 2026-11-20`, provider, status, reason, candidates: eligible ? 1 : 2, problem: reason, next_step: "Review prediction fixture",
    bulk: { category: status, eligible, outcome: eligible ? "READY" : "NEEDS_INDIVIDUAL_REVIEW", blocker: eligible ? null : "MULTIPLE_CANDIDATES", explanation: eligible ? null : "The review reason needs a decision beyond confirming a candidate.",
      fixture_id: eligible ? `00000000-0000-4000-8000-${String(n).padStart(12, "0")}` : null, review_reason: reason, candidate: eligible ? bulkCandidate(n) : null, candidate_count: eligible ? 1 : 2 },
  });
  const rows = [
    ...Array.from({ length: 45 }, (_, index) => row(index + 1, "CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY", true)),
    row(1, "NEEDS_REVIEW", "MULTIPLE_CANDIDATES", false), row(2, "NEEDS_REVIEW", "MULTIPLE_CANDIDATES", false),
    ...Array.from({ length: 25 }, (_, index) => row(index + 3, "NEEDS_REVIEW", "COMPETITION_UNCONFIRMED", true)),
  ];
  return rows.map((item) => bulkApproved.has(item.case_key) ? { ...item, status: "REVIEWED_MATCH", bulk: { ...item.bulk, category: null, eligible: false, outcome: "ALREADY_RESOLVED" } } : item);
}

function page(view, url) {
  const bulkProvider = view === "external" && (url.searchParams.get("provider") ?? "").startsWith("bulk-") ? url.searchParams.get("provider") : null;
  let items = bulkProvider ? bulkRows(bulkProvider).filter((item) => url.searchParams.get("status") || ["NEEDS_REVIEW", "UNMATCHED"].includes(item.status)) : views[view] ?? [];
  const q = (url.searchParams.get("q") ?? "").toLowerCase(), status = url.searchParams.get("status"), provider = url.searchParams.get("provider");
  items = items.filter((item) => (!q || JSON.stringify(item).toLowerCase().includes(q)) && (!status || item.status === status) && (!provider || item.provider === provider));
  const number = Number(url.searchParams.get("page") ?? 1), size = 20;
  const counts = {};
  for (const item of items) counts[item.status] = (counts[item.status] ?? 0) + 1;
  return { items: items.slice((number - 1) * size, number * size), page: number, page_size: size, total: items.length, counts, groups: [], scope: "SYNTHETIC; deterministic browser fixture" };
}

const overview = {
  generated_at: "2026-11-14T10:00:00Z", scope: "SYNTHETIC", sections: {}, errors: {},
  categories: [{ key: "needs_attention", label: "Needs attention", count: 25, description: "Open cases." }, { key: "recoverable", label: "Recoverable missing data", count: 2, description: "Missing results." }, { key: "in_progress", label: "Recovery running or queued", count: null, description: "Unavailable section." }],
  priorities: [{ priority: 1, tab: "fixtures", filters: { status: "BLOCKED" }, count: 1, title: "Quarantined fixtures", action: "Inspect history qualification", why: "Quarantined fixtures are kept out of team history.", decision: "AUTOMATIC" }, { priority: 2, tab: "identity", filters: { status: "NEEDS_REVIEW" }, count: 1, title: "Proposed matches", action: "Review proposed match", why: "Retained admission evidence proposes these mappings.", decision: "OWNER" }, { priority: 2, tab: "results", filters: { status: "NOT_YET_CHECKED" }, count: 1, title: "Missing results never checked", action: "Recover missing result", why: "A verified fixture was never checked.", decision: "AUTOMATIC" }],
};

function send(response, status, body) {
  response.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" });
  response.end(typeof body === "string" ? body : JSON.stringify(body));
  return true; // A route function reports null only when the request is not its own.
}
const fail = (response, status, code, error, extra = {}) => send(response, status, { error, code, retryable: [503, 504, 500].includes(status), ...extra });

async function body(request) {
  let text = "";
  for await (const chunk of request) text += chunk;
  return text ? JSON.parse(text) : {};
}

const onboardingRun = "00000000-0000-4000-8000-000000000071";
const qualifyRun = "00000000-0000-4000-8000-000000000072";
const retryRun = "00000000-0000-4000-8000-000000000073";
const ownerToken = `${Math.floor(Date.now() / 1000) + 900}.bW9jaw.${"b".repeat(64)}`;
const freshOnboarding = () => ({
  code: "fixture_source", name: "Fixture Source", url: "https://fixture-source.example.com/",
  engine: "DECLARATIVE", lifecycle: "CONFIGURING", rights_review: null, reviewed_at: null,
  candidate_version: 1, approved_version: null, activation_ready: false, schedule_hour: null,
  configuration: { engine: "html", version: 1, timezone: "Africa/Lagos", rows: "tr", fields: { home: ".home", away: ".away", date: ".day", selection: ".pick" }, date_format: "iso", fixture_separator: " - ", selection_format: "plain", max_pages: 1, aliases: {} },
  versions: [{ version: 1, origin: "DETECTED", created_at: "2026-11-14T08:00:00Z" }],
  reviews: [{ review_id: "fixture-inspect", operation: "INSPECT", prediction_date: null, status: "CANDIDATE", configuration_version: 1, evidence: {
    explanation: "HTML table fields match", preview_date: "2026-11-14", detected: 1, accepted: 1,
    rows: [{ prediction_date: "2026-11-14", home_team: "Sample Home", away_team: "Sample Away", market: "RESULT_1X2", selection: "HOME_WIN" }],
  } }],
  events: [],
});
let onboarding = freshOnboarding();
const example = { lifecycle: "ACTIVE", status: "PARSER_BROKEN" };
const pausable = { lifecycle: "ACTIVE" };
const ownerActions = [];
const owner = (request) => request.headers["x-matchforge-owner-session"] === ownerToken || request.headers.authorization === "Bearer mock-owner";
const conflict = (response) => fail(response, 409, "conflict", "The source changed since this page loaded, so the action was not applied.");
// Committed-event stream: ready at once, then held open like the real API.
function liveEvents(request, response) {
  response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "private, no-store" });
  response.write(`event: ready\ndata: ${JSON.stringify({ checkpoint: "v1", scopes: [] })}\n\n`);
  request.on("close", () => response.end());
}
const sourceRun = (id, status) => ({ run_id: id, sync_type: "EXTERNAL_PREDICTIONS", status, requested_at: "2026-11-14T10:00:00Z", started_at: "2026-11-14T10:00:01Z",
  finished_at: status === "SUCCEEDED" ? "2026-11-14T10:01:00Z" : null, requested_date: null, parameters: {}, summary: {}, error_message: null, log_path: null });

function exampleAction(response, input) {
  if (input.action === "collect") {
    // A second retry while the first is running joins it instead of starting duplicate work.
    if (ownerActions.filter((item) => item === "example:collect").length > 1) return send(response, 409, { error: "A source job is already running", active_run: { run_id: retryRun, status: "RUNNING" } });
    return send(response, 202, { run_id: retryRun, status: "QUEUED" });
  } else return conflict(response);
  return send(response, 200, { source: "example" });
}

function onboardingAction(response, input) {
  if (input.action === "approve") {
    if (!input.confirmed) return fail(response, 400, "invalid_request", "Confirm this decision before continuing");
    if (input.version !== onboarding.candidate_version) return conflict(response);
    onboarding.rights_review = "Owner declared access";
    onboarding.schedule_hour = input.schedule_hour;
    return send(response, 202, { run_id: qualifyRun, status: "QUEUED" });
  }
  if (input.action === "retire" && input.confirmed) onboarding.lifecycle = "RETIRED";
  else if (input.action === "pause" && onboarding.lifecycle === "ACTIVE") onboarding.lifecycle = "PAUSED";
  else return conflict(response);
  return send(response, 200, { source: onboarding.code });
}

async function sourceAction(request, response, code) {
  const input = await body(request);
  if (["inspect", "test", "preview", "repair"].includes(input.action)) return send(response, 202, { run_id: onboardingRun, status: "QUEUED" });
  if (!owner(request)) return fail(response, 403, "owner_approval_required", "Unlock owner actions to continue");
  ownerActions.push(`${code}:${input.action}`);
  if (code === "pausable" && ["pause", "resume"].includes(input.action)) {
    pausable.lifecycle = input.action === "pause" ? "PAUSED" : "ACTIVE";
    return send(response, 200, { source: code });
  }
  return code === "example" ? exampleAction(response, input) : onboardingAction(response, input);
}

function sourceRoutes(request, response, url) {
  if (request.method === "POST" && url.pathname === "/v1/admin/owner-session") {
    return request.headers.authorization === "Bearer mock-owner"
      ? send(response, 201, { token: ownerToken, expires_at: new Date(Number(ownerToken.split(".")[0]) * 1000).toISOString() })
      : fail(response, 403, "owner_approval_required", "The owner credential was not accepted");
  }
  if (request.method === "POST" && url.pathname === "/v1/admin/external-sources/retry-failed") {
    return body(request).then((input) => {
      if (!owner(request)) return fail(response, 403, "owner_approval_required", "Unlock owner actions to continue");
      if (input.date !== "2026-11-14") return conflict(response);
      return send(response, 202, { runs: [{ run_id: retryRun, status: "QUEUED" }] });
    });
  }
  if (request.method === "POST" && url.pathname === "/v1/admin/external-sources/actions") {
    return body(request).then((draft) => {
      if (draft.action !== "onboard" || draft.url !== "https://fixture-source.example.com/") return fail(response, 400, "invalid_request", "Invalid fixture draft");
      onboarding = freshOnboarding();
      return send(response, 202, { source: onboarding.code, run_id: onboardingRun, status: "QUEUED" });
    });
  }
  if (request.method === "GET" && url.pathname === `/v1/admin/external-sources/${onboarding.code}/management`) return send(response, 200, onboarding);
  if (request.method === "GET" && (url.pathname === "/v1/events" || url.pathname === "/v1/admin/events")) return liveEvents(request, response);
  if (request.method === "GET" && [onboardingRun, retryRun].some((id) => url.pathname === `/v1/admin/sync-runs/${id}`)) return send(response, 200, sourceRun(url.pathname.split("/").at(-1), "SUCCEEDED"));
  if (request.method === "GET" && url.pathname === `/v1/admin/sync-runs/${qualifyRun}`) {
    onboarding.lifecycle = "ACTIVE";
    onboarding.approved_version = 1;
    onboarding.events = [{ event_id: "fixture-activate", action: "activate", reason: "Owner approved with Approve & Activate", recorded_at: "2026-11-14T09:00:00Z", configuration_version: 1 }];
    return send(response, 200, sourceRun(qualifyRun, "SUCCEEDED"));
  }
  if (request.method === "GET" && url.pathname === "/v1/admin/external-sources/performance") {
    const cohort = (bucket, won, lost) => ({ name: "Example Predictions", source_code: "example", market: "RESULT_1X2", bucket,
      tracked: 12, prospective: 10, retrospective: 2, associated: 11, eligible: 9, settled: won + lost, won, lost, void: 0, unsupported: 0, pending: 1, agrees: 3, comparable: 5 });
    return send(response, 200, { read_at: "2026-11-14T10:00:00Z", bucket: "week", cohorts: [cohort(null, 7, 1), cohort("2026-11-09", 4, 1), cohort("2026-11-02", 3, 0)] });
  }
  const action = url.pathname.match(/^\/v1\/admin\/external-sources\/([a-z_]+)\/actions$/);
  if (request.method === "POST" && action) return sourceAction(request, response, action[1]);
  return null;
}

// P05 Admin reads: Market Readiness selectors and the Live Sync provider monitor.
const marketScopes = [{
  competition_id: "00000000-0000-4000-8000-000000000101", name: "Premier League", country: "England",
  seasons: [{ season_id: "00000000-0000-4000-8000-000000000102", start_date: "2026-08-15", end_date: "2027-05-23" }],
}];
function liveProviders(window) {
  const runs = (sync_type, succeeded, failed, active) => ({ sync_type, succeeded, failed, cancelled: 0, active, last_finished_at: "2026-11-16T07:13:56Z", last_succeeded_at: "2026-11-16T07:13:56Z" });
  const refresh = (failing) => ({ tracked_resources: 8243, last_attempt_at: "2026-11-16T07:20:06Z", last_success_at: "2026-11-16T07:20:06Z", next_attempt_at: "2026-11-16T07:21:49Z", failing_resources: failing, cooling_down: failing });
  return {
    window, observed_at: "2026-11-16T07:20:30Z",
    configuration: { fotmob_enabled: true, pitchapi_enabled: true, operational_sync_interval: "1m0s" },
    providers: [
      { provider: "api_football", refresh: refresh(0), observations: null, associations: null, runs: runs("MVP_SYNC", 1, 0, 0),
        quota: { window_date: "2026-11-16", requests_used: 80, remaining_requests: 20, exhausted: false, deferred_until: null },
        recovery: { PROVIDER_UNAVAILABLE: 726, PROVIDER_RATE_LIMITED: 78 } },
      { provider: "fotmob", refresh: refresh(19), associations: { AUTO_ACCEPTED: 1656, CONTRADICTORY: 2755, REVIEW_REQUIRED: 56212 },
        observations: { last_new_observation_at: "2026-11-16T07:15:34Z", last_fetched_at: "2026-11-16T07:19:53Z", new_observations: 2963, fixtures_seen: 3201, unmatched_fixtures: 694, match_state_changes: 598 },
        runs: runs("FOTMOB_SYNC", 192, 15, 1), quota: { window_date: "2026-11-16", requests_used: 1515, remaining_requests: null, exhausted: false, deferred_until: null },
        recovery: { NOT_RETURNED: 29, IDENTITY_UNRESOLVED: 14 } },
      { provider: "pitchapi", refresh: refresh(8), associations: { AUTO_ACCEPTED: 12, REVIEW_REQUIRED: 320 },
        observations: { last_new_observation_at: "2026-11-16T07:16:22Z", last_fetched_at: "2026-11-16T07:20:03Z", new_observations: 39, fixtures_seen: 866, unmatched_fixtures: 77, match_state_changes: 28 },
        runs: runs("PITCHAPI_SYNC", 343, 6, 0), quota: null, recovery: { NOT_RETURNED: 1 } },
    ],
  };
}

function handleExternalSourceRoutes(request, response, url) {
  if (request.method === "GET" && /^\/v1\/admin\/external-sources(?:\/registry)?$/.test(url.pathname)) {
    const source = {
      code: "example", name: "Example Predictions", url: "https://example.com/predictions",
      public_predictions: true, prediction_date_available: true, login_required: false,
      paid_content: false, automated_access_status: "ALLOWED", adapter_status: "ENABLED",
      known_issues: "", checked_at: "2026-11-14T08:00:00Z", tracked_selections: 4,
      last_collection_status: example.status, last_collection_at: "2026-11-14T08:00:00Z", collection_error: "The prediction table disappeared.",
      prospectively_captured_selections: 3, retrospectively_captured_selections: 1,
      settled_selections: 2, correct_selections: 1, settled_hit_rate: 0.5,
      matchforge_agreement_rate: null,
    };
    if (url.pathname.endsWith("/registry")) {
      const q = url.searchParams.get("q") ?? "";
      // Owner journeys change the "Pausable" source, so read-only tests of "Example" never race them.
      const pausableSource = { ...source, code: "pausable", name: "Pausable Source", last_collection_status: "ENABLED", collection_error: null };
      const sources = q === "pausable" ? [pausableSource] : source.name.toLowerCase().includes(q.toLowerCase()) ? [source] : [];
      const runtime = (lifecycle) => ({ engine: "DECLARATIVE", lifecycle, version: 2, candidate_version: 2, activation_ready: false, removable: false, last_success: "2026-11-13T08:00:00Z", associated: 3, settlement_eligible: 2 });
      return send(response, 200, {
        sources, registered: 1, enabled: 1,
        runtime: Object.fromEntries(sources.map((item) => [item.code, runtime(item.code === "pausable" ? pausable.lifecycle : "ACTIVE")])),
        pagination: { page: 1, page_size: 20, total_items: sources.length, total_pages: sources.length },
      });
    }
    return send(response, 200, { sources: [source] });
  }
  if (request.method === "GET" && url.pathname === "/v1/admin/external-sources/activity") {
    return send(response, 200, {
      attempts: [{
        id: "00000000-0000-4000-8000-000000000001", source: "Example Predictions", source_code: "example", lifecycle: example.lifecycle, prediction_date: "2026-11-14",
        recorded_at: "2026-11-14T08:00:00Z", status: "PARSER_BROKEN", attempted: true, parsed: 0,
        error: "The prediction table disappeared.",
      }, {
        id: "00000000-0000-4000-8000-000000000002", source: "Example Predictions", source_code: "example", lifecycle: example.lifecycle, prediction_date: "2026-11-13",
        recorded_at: "2026-11-13T08:00:00Z", status: "HTTP_ERROR", attempted: true, parsed: 0, error: "HTTP 503",
      }, {
        id: "00000000-0000-4000-8000-000000000003", source: "Example Predictions", source_code: "example", lifecycle: example.lifecycle, prediction_date: "2026-11-12",
        recorded_at: "2026-11-12T08:00:00Z", status: "NO_PREDICTIONS", attempted: true, parsed: 0, error: null,
      }],
      active_runs: [],
      recovery: [
        { source_code: "example", prediction_date: "2026-11-14", status: "TRANSPORT_FAILED", retry_count: 2, retry_at: "2026-11-14T09:00:00Z" },
        { source_code: "tips1960", prediction_date: "2026-11-14", status: "NOT_YET_PUBLISHED", retry_count: 0, retry_at: "2026-11-14T10:30:00Z" },
      ],
      pagination: { page: 1, page_size: 20, total_items: 3, total_pages: 1 },
      read_at: "2026-11-14T10:00:00Z", since: "2026-11-07T10:00:00Z",
      daily: [{ day: "2026-11-14", attempted: 4, succeeded: 2, partial: 1, failed: 1, skipped: 3 }],
      successful: 2, partial: 1, failed: 1, skipped: 3, last_success: "2026-11-13T08:00:00Z",
    });
  }
  return null;
}

const isExternalBatch = (requests) => requests.every((decision) => decision.case_key.startsWith("external_prediction:bulk-") && decision.action === "APPROVE");

async function handleResolutionRoutes(request, response, url) {
  const match = url.pathname.match(/^\/v1\/admin\/resolution\/([a-z-]+)$/);
  if (request.method === "GET" && match) {
    const view = match[1], q = url.searchParams.get("q") ?? "";
    if (q === "__busy") return fail(response, 503, "service_busy", "Another operation is using this data. Retry in a moment.");
    if (q === "__timeout") return fail(response, 504, "timeout", "The database did not answer in time. Narrow the filters or retry.");
    if (q === "__crash") return fail(response, 500, "server_error", "The Resolution Center failed unexpectedly. Reference abc123def456.", { reference: "abc123def456" });
    if (q === "__shape") return send(response, 200, { items: "not a list" });
    if (view === "overview") return send(response, 200, overview);
    if (view === "deletions") return send(response, 200, { items: [] });
    if (view === "detail") { const value = detail(url.searchParams.get("case_key") ?? ""); return value ? send(response, 200, value) : fail(response, 404, "case_not_found", "current mapping not found"); }
    if (view in views) return send(response, 200, page(view, url));
    return fail(response, 400, "invalid_request", "unsupported resolution view");
  }
  if (request.method !== "POST") return null;
  if (url.pathname === "/v1/admin/resolution/preview") {
    const decision = await body(request);
    return send(response, 200, { case_key: decision.case_key, action: decision.action, reason: decision.reason, candidate: decision.candidate ?? {}, detail: { case_key: decision.case_key }, allowed: true, qualification: { status: "QUALIFIED", reason: "EXISTING_EXPLICIT_CROSSWALK" }, evidence_version: digest, approval_required: true });
  }
  if (url.pathname === "/v1/admin/resolution/apply") {
    if (request.headers.authorization !== "Bearer mock-owner") return fail(response, 403, "owner_approval_required", "authenticated owner approval required");
    const decision = await body(request);
    return send(response, 200, { request_id: decision.request_id, case_key: decision.case_key, action: decision.action, detail: { result: { status: "APPLIED", downstream_status: "QUEUED; EXISTING_REFRESH_QUEUES_OWN_PUBLICATION" } } });
  }
  if (url.pathname === "/v1/admin/resolution/batch-preview") {
    const { requests } = await body(request);
    if (isExternalBatch(requests)) return send(response, 200, { items: requests.map((decision) => bulkApproved.has(decision.case_key)
      ? { case_key: decision.case_key, status: "BLOCKED", outcome: "ALREADY_RESOLVED", error: "This pick already has a verified or reviewed association." }
      : decision.case_key.endsWith("-blocked")
        ? { case_key: decision.case_key, status: "BLOCKED", outcome: "NEEDS_INDIVIDUAL_REVIEW", error: "More than one candidate fixture is retained; choose one individually." }
        : { case_key: decision.case_key, status: "PREVIEWED", outcome: "READY", preview: { ...decision, detail: { case_key: decision.case_key }, allowed: true, qualification: { status: "QUALIFIED", reason: "EXTERNAL_ONLY_REVIEWED_ASSOCIATION" }, evidence_version: digest } }) });
    return send(response, 200, { items: requests.map((decision, index) => index === requests.length - 1 && requests.length > 1
      ? { case_key: decision.case_key, status: "BLOCKED", error: "overlapping identity or fixture effects require separate review" }
      : { case_key: decision.case_key, status: "PREVIEWED", preview: { ...decision, candidate: decision.candidate ?? {}, detail: { case_key: decision.case_key }, allowed: true, qualification: { status: "QUALIFIED", reason: "REVIEW_WORKFLOW_ONLY" }, evidence_version: digest } }) });
  }
  if (url.pathname === "/v1/admin/resolution/batch-apply") {
    if (request.headers.authorization !== "Bearer mock-owner") return fail(response, 403, "owner_approval_required", "authenticated owner approval required");
    const { requests } = await body(request);
    if (isExternalBatch(requests)) {
      const items = requests.map((decision) => {
        const already = bulkApproved.has(decision.case_key);
        bulkApproved.add(decision.case_key);
        return { case_key: decision.case_key, status: "SUCCEEDED", outcome: already ? "ALREADY_RESOLVED" : "APPROVED", event: { request_id: decision.request_id, case_key: decision.case_key, action: decision.action, detail: { result: { status: already ? "UNCHANGED" : "APPLIED" } } } };
      });
      return send(response, 200, { items, succeeded: items.length, blocked: 0 });
    }
    const items = requests.map((decision, index) => index === 0
      ? { case_key: decision.case_key, status: "SUCCEEDED", event: { request_id: decision.request_id, case_key: decision.case_key, action: decision.action, detail: {} } }
      : { case_key: decision.case_key, status: "BLOCKED", error: "evidence or review changed; preview again before approval" });
    return send(response, 200, { items, succeeded: 1, blocked: items.length - 1 });
  }
  return null;
}

async function handleReleaseRoutes(request, response, url) {
  if (request.method === "POST" && url.pathname === "/v1/admin/releases/deployment-pause") {
    const { paused } = await body(request);
    if (typeof paused !== "boolean") return fail(response, 400, "invalid_request", "Invalid pause state.");
    return send(response, 200, paused ? { paused, paused_at: releaseDate } : { paused });
  }
  if (request.method === "POST" && url.pathname === "/v1/admin/releases/operations/pause") {
    const { operation_id: operation, paused } = await body(request);
    if (typeof paused !== "boolean" || typeof operation !== "string") return fail(response, 400, "invalid_request", "Supply the operation and the desired pause state.");
    return send(response, 200, { operation_id: operation, paused, status: "WAITING_FOR_APPROVAL", pause_request: paused ? "PAUSE_REQUESTED" : undefined });
  }
  if (request.method === "POST" && url.pathname === "/v1/admin/releases/retry") {
    const retry = await body(request);
    if (retry.request_id !== retryToken || retry.sha !== failedRelease.sha || retry.release_id !== failedRelease.release_id) {
      return fail(response, 409, "conflict", "Release retry eligibility has changed.");
    }
    response.writeHead(202).end();
    return true;
  }
  if (request.method === "GET" && url.pathname === "/v1/admin/releases") return send(response, 200, releasePage(Number(url.searchParams.get("page") ?? 1)));
  return null;
}

createServer(async (request, response) => {
  const url = new URL(request.url, `http://127.0.0.1:${port}`);
  if (url.pathname === "/__log") { const entries = [...log]; if (url.searchParams.has("reset")) log.length = 0; return send(response, 200, entries); }
  if (url.pathname === "/healthz") return send(response, 200, { status: "ok" });
  log.push(`${request.method} ${url.pathname}${url.search}`);
  if (request.headers.origin !== origin) return send(response, 403, { error: "administrative access denied" });
  if (request.method === "GET" && url.pathname === "/v1/admin/backup") return send(response, 200, backupOverview);
  const handled = sourceRoutes(request, response, url) ?? handleExternalSourceRoutes(request, response, url) ?? await handleResolutionRoutes(request, response, url) ?? await handleReleaseRoutes(request, response, url);
  if (handled !== null) return handled;
  const run = (status, summary) => ({ run_id: "00000000-0000-4000-8000-0000000000aa", sync_type: "RESULT_RECOVERY", status, requested_at: "2026-11-14T10:00:00Z", started_at: null, finished_at: null, requested_date: null, parameters: { fixture_id: "00000000-0000-4000-8000-0000000000c1" }, summary, error_message: null, log_path: null });
  if (request.method === "POST" && url.pathname === "/v1/admin/sync/result-recovery") return send(response, 202, run("QUEUED", {}));
  if (request.method === "GET" && url.pathname === "/v1/admin/sync-runs/00000000-0000-4000-8000-0000000000aa") return send(response, 200, run("SUCCEEDED", { status: "COMPLETED_UNRESOLVED", request_outcome: "NOT_RETURNED" }));
  if (request.method === "GET" && url.pathname === "/v1/admin/market-readiness/scopes") return send(response, 200, { competitions: marketScopes });
  if (request.method === "GET" && url.pathname === "/v1/admin/live-sync/providers") return send(response, 200, liveProviders(url.searchParams.get("window") ?? "24h"));
  return fail(response, 404, "not_found", "unknown mock route");
}).listen(port, "127.0.0.1");
