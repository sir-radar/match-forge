// Shared Official Sources API fixtures for component and contract tests.

export const officialScope = {
  publisher_code: "example_fa", publisher_name: "Example FA", publisher_origin: "ADMIN", canonical_domain: "example-fa.org",
  region: "EUROPE", country_code: "GB", website: "https://example-fa.org/", terms_url: null, scope_code: "premier",
  name: "Premier Division", url: "https://example-fa.org/results.csv", status: "EXTRACTABLE", reason_code: "ADAPTER_VERIFIED",
  reason: "FOOTBALL_DATA_CSV parses 2 fixtures.", origin: "ADMIN", evidence_urls: ["https://example-fa.org/about"],
  adapter: "FOOTBALL_DATA_CSV", competition_id: null, competition_name: null, source_competition_code: "X1",
  season_label: null, score_basis: null, schedule_interval_hours: null, inspected_at: "2026-11-21T10:00:00Z",
  updated_at: "2026-11-21T10:00:00Z", revision: 2, discovery: null, last_run: null, last_success_at: null,
  consecutive_failures: 0, next_due_at: null, active: false, snapshots: 0,
  actions: [
    { action: "inspect", label: "Inspect", enabled: true, requires_owner_approval: false, requires_confirmation: false },
    { action: "admit", label: "Admit", enabled: false, reason: "Map the scope to a MatchForge competition first", requires_owner_approval: true, requires_confirmation: true },
    { action: "map", label: "Map competition", enabled: true, requires_owner_approval: true, requires_confirmation: false },
    { action: "timezone", label: "Set kickoff timezone", enabled: true, requires_owner_approval: true, requires_confirmation: false },
    { action: "run", label: "Run now", enabled: false, reason: "Only admitted scopes can be acquired; this one is EXTRACTABLE", requires_owner_approval: true, requires_confirmation: false },
  ],
};

export const officialOverview = {
  gate: { programme: "MATCHFORGE_OFFICIAL_SOURCE_FEDERATION_V1", gate_g1: "IN_PROGRESS", gate_g2: "NOT_STARTED", canonical_writes: "GATED", reason: "Gated until G1 and G2 pass." },
  catalog_file_sha256: "a".repeat(64), counts: { EXTRACTABLE: 1, INSPECTION_REQUIRED: 111 }, publishers: 80,
  publisher_options: [{ code: "example_fa", name: "Example FA" }],
  settings: { discovery_enabled: false, discovery_interval_hours: 168, discovery_max_candidates: 25, catalog_sha256: "a".repeat(64),
    catalog_reconciled_at: "2026-11-21T09:00:00Z", discovery_last_run: null, discovery_next_due_at: null },
  scopes: [officialScope], total: 1, page: 1, page_size: 25,
};

export const officialWorkspace = {
  state: {
    publisher_name: "Bhutan Football Federation", website: "https://bhutanfootball.org/", region: "ASIA", country_code: "BT", terms_url: "",
    ownership_evidence_urls: ["https://bhutanfootball.org/"], name: "Bhutan Women's National League", competition_type: "LEAGUE",
    gender: "WOMEN", age_category: "SENIOR", season_label: "", score_basis: "", acquisition_method: "", source_competition_code: "",
    competition_id: "", resources: [{ url: "https://bhutanfootball.org/category/bpl/", role: "UNSPECIFIED", primary: true }],
    evidence_urls: [], kickoff_timezone: "", timezone_authority: "", timezone_evidence_url: "", extraction: null,
  },
  readiness: [{ key: "resource", label: "Primary resource is readable", done: true, detail: "text/html" }],
  next_action: { code: "TRY_CANDIDATE", title: "Try a suggested resource", detail: "Unverified until inspected.", action: "edit", tab: "configuration" },
  suggestions: [{ url: "https://bhutanfootball.org/bob-bhutan-womens-national-league/", label: "WNL", role: "UNSPECIFIED",
    reason: "Names bhutan, national, womens", source: "Linked from https://bhutanfootball.org/category/bpl/" }],
  revisions: [],
  resource_roles: { FIXTURES_AND_RESULTS: "Fixtures and results", ANNOUNCEMENT: "Announcement or news page", STANDINGS: "Standings", UNSPECIFIED: "Not yet classified" },
  immutable_fields: ["publisher_code", "scope_code"], active_run_id: null, revision: 1, canonical_domain: "bhutanfootball.org",
};

export const officialEditPlan = {
  accepted: true, revision: 1, next_revision: 2,
  changes: [{ field: "resources", label: "Resource URLs",
    before: [{ url: "https://bhutanfootball.org/category/bpl/", role: "UNSPECIFIED", primary: true }],
    after: [{ url: "https://bhutanfootball.org/bob-bhutan-womens-national-league/", role: "STANDINGS", primary: true }] }],
  issues: [{ kind: "RESOURCE_ROLE", severity: "WARNING", field: "resources", message: "The primary resource is marked Standings." }],
  impact: { status_before: "ADAPTER_REQUIRED", status_after: "INSPECTION_REQUIRED", operation: "inspect", adapter_reset: false,
    schedule: "Not scheduled.", snapshots_retained: 0, result_decisions_retained: 0, publisher_scopes_affected: 0, summary: "Re-inspection starts after saving." },
  state: { ...officialWorkspace.state, resources: [{ url: "https://bhutanfootball.org/bob-bhutan-womens-national-league/", role: "STANDINGS", primary: true }] },
};
