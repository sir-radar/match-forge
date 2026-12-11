import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AdminNavigation } from "@/components/admin-navigation";
import { ProviderCoverageAdmin } from "@/components/provider-coverage/provider-coverage-admin";
import { parseProviderCoverage, parseSyncRunHistory, parseSyncRuns } from "@/lib/contracts";

const navigation = vi.hoisted(() => ({ pathname: "/admin/provider-coverage" }));
vi.mock("next/navigation", () => ({ usePathname: () => navigation.pathname }));

const sampleCoverage = parseProviderCoverage({
  checkpoint: "v1;admin:sync=100",
  scope: {
    provider: "all",
    from_date: "2026-12-03",
    to_date: "2026-12-10",
    timezone: "UTC",
    snapshot_at: "2026-12-10T12:00:00Z",
  },
  providers: [
    {
      code: "soccerway",
      name: "Soccerway",
      source_type: "file_download",
      fetch_permission: "FULL",
      canonical_permission: "FULL",
      permitted: true,
      capabilities: { coverage_audit: true, gap_repair: true, retry_mappings: true },
    },
  ],
  overview: {
    all_providers: {
      reference_canonical_count: 100,
      any_provider_mapped_count: 88,
      unmapped_canonical_count: 12,
      reference_coverage_pct: 88.0,
      providers_count: 1,
      open_gaps_count: 15,
      recovered_count: 4,
    },
    providers: [],
  },
  gaps: { total: 0, page: 1, page_size: 25, items: [] },
  activity: { status_counts: {}, recent_runs: [] },
  improvements: [],
});

const sampleStatus = parseSyncRuns({
  runs: [],
  coverage: {
    eligible_history: 1,
    excluded_history: 0,
    provisional_fixtures: 0,
    verified_provider_matches: 0,
    identity_conflicts: 0,
    historical_matches: 1,
    competitions_with_history: 1,
    teams_with_10_matches: 1,
    teams_below_10_matches: 0,
    scheduled_fixtures: 0,
    forecast_available: 0,
    not_enough_history: 0,
    mapping_failures: 0,
    source_conflicts: 0,
    missing_live_scores: 0,
    fotmob_mapped: 0,
    fotmob_unmapped: 0,
    pitchapi_mapped: 0,
    pitchapi_unmapped: 0,
    fotmob_history: 0,
    pitchapi_history: 0,
    api_football_requests_used: 0,
    api_football_remaining: -1,
    api_football_exhausted: false,
    provider_matchdays: [
      {
        provider: "soccerway",
        matchday: "2026-12-09",
        source_count: null,
        acquired_count: 231,
        mapped_count: 104,
        unique_contribution: 12,
        missing_count: 127,
        canonical_missing_count: 32,
        recoverable_gaps: 159,
        coverage_pct: 45.02,
        acquisition_pct: null,
        mapping_pct: 45.02,
        admission_blockers: ["provider season label unavailable"],
        enumeration_status: "UNKNOWN_SOURCE_TOTAL",
        last_successful_at: "2026-12-09T12:41:08Z",
        last_duration_seconds: 2513.3,
        request_failures: 0,
        recovery_progress: "REPLAY_ELIGIBLE",
      },
    ],
    soccerway_integrity: {
      active_holds_by_reason: { "no exact canonical candidate": 42 },
      discovery_by_reason: { NO_VERIFIED_CANDIDATE: 120 },
      latest_timing_seconds: { source_fetch: 2.5, ingest_resolution: 1.1 },
    },
  },
  provider_configuration: { fotmob_enabled: true, pitchapi_enabled: false, operational_sync_interval: "1m0s" },
});

const sampleHistory = parseSyncRunHistory({
  items: [],
  page_size: 25,
  total: 0,
  next_cursor: null,
  observed_at: "2026-12-10T12:00:00Z",
});

describe("ProviderCoverageAdmin and AdminNavigation", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("renders the dedicated page with matchday coverage, Soccerway integrity and coverage audit log", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(sampleHistory), { status: 200, headers: { "Content-Type": "application/json" } })));

    render(
      <ProviderCoverageAdmin
        initialDate="2026-12-10"
        initialData={sampleCoverage}
        initialStatus={sampleStatus}
        initialHistory={sampleHistory}
      />,
    );

    expect(screen.getByRole("heading", { level: 1, name: "Provider Coverage & Integrity" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Provider Coverage Integrity Center" })).toBeInTheDocument();

    const matchdays = screen.getByRole("heading", { name: "Provider matchday coverage" }).closest("section")!;
    expect(within(matchdays).getByText("2026-12-09")).toBeInTheDocument();
    expect(within(matchdays).getByText("Unknown")).toBeInTheDocument();
    expect(within(matchdays).getByText("104 (45%)")).toBeInTheDocument();
    expect(within(matchdays).getByText("UNKNOWN_SOURCE_TOTAL · REPLAY_ELIGIBLE")).toBeInTheDocument();

    const integrity = screen.getByRole("heading", { name: "Soccerway integrity" }).closest("section")!;
    expect(within(integrity).getByText("no exact canonical candidate: 42")).toBeInTheDocument();
    expect(within(integrity).getByText("NO_VERIFIED_CANDIDATE: 120")).toBeInTheDocument();
    expect(within(integrity).getByText("source_fetch: 2.50s")).toBeInTheDocument();

    expect(screen.getByRole("heading", { name: "Coverage & integrity operations" })).toBeInTheDocument();
  });

  it("exposes Provider Coverage & Integrity in AdminNavigation with active state", () => {
    navigation.pathname = "/admin/provider-coverage";
    render(<AdminNavigation />);
    const link = screen.getByRole("link", { name: "Provider Coverage & Integrity" });
    expect(link).toHaveAttribute("href", "/admin/provider-coverage");
    expect(link).toHaveAttribute("aria-current", "page");
  });
});
