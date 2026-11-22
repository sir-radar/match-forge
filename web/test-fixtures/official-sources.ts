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
