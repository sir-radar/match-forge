import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AdminNavigation } from "@/components/admin-navigation";
import { ProviderCoverageCenter } from "@/components/providers/provider-coverage-center";
import { ProviderCoveragePanel } from "@/components/providers/provider-coverage-panel";
import { ProviderHistoryPanel } from "@/components/providers/provider-history-panel";
import { ProviderOverviewPanel } from "@/components/providers/provider-overview-panel";
import { ProviderSubnav } from "@/components/providers/provider-subnav";
import { parseProviderCoverage, parseSyncRunHistory, parseSyncRuns } from "@/lib/contracts";
import LegacyProviderCoveragePage from "@/app/admin/provider-coverage/page";

const navigation = vi.hoisted(() => ({ pathname: "/admin/providers" }));
const redirectMock = vi.hoisted(() => vi.fn((url: string) => { throw new Error(`REDIRECT:${url}`); }));

vi.mock("next/navigation", () => ({
  usePathname: () => navigation.pathname,
  useRouter: () => ({ refresh: vi.fn() }),
  redirect: redirectMock,
}));

const samplePayload = {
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
    {
      code: "openfootball",
      name: "OpenFootball",
      source_type: "git_repository",
      fetch_permission: "NONE",
      canonical_permission: "NONE",
      permitted: false,
      capabilities: { coverage_audit: true, gap_repair: false, retry_mappings: false },
    },
    {
      code: "readonly_feed",
      name: "Readonly Feed",
      source_type: "api",
      fetch_permission: "FULL",
      canonical_permission: "FULL",
      permitted: true,
      capabilities: { coverage_audit: false, gap_repair: false, retry_mappings: true },
    },
  ],
  overview: {
    all_providers: {
      reference_canonical_count: 100,
      any_provider_mapped_count: 88,
      unmapped_canonical_count: 12,
      reference_coverage_pct: 88.0,
      providers_count: 3,
      open_gaps_count: 15,
      recovered_count: 4,
    },
    providers: [
      {
        provider: "soccerway",
        name: "Soccerway",
        permitted: true,
        fetch_permission: "FULL",
        canonical_permission: "FULL",
        source_count: null,
        acquired_count: 80,
        mapped_count: 72,
        reference_canonical_count: 100,
        canonical_mapped_count: 72,
        canonical_missing_count: 28,
        recoverable_gaps: 10,
        blocked_count: 2,
        unknown_count: 1,
        unsupported_count: 0,
        competition_total: 10,
        competition_mapped: 9,
        incorrect_mapping_count: 0,
        recovered_count: 4,
        acquisition_pct: null,
        mapping_pct: 90.0,
        reference_coverage_pct: 72.0,
        last_audit_at: "2026-12-10T11:55:00Z",
        last_duration_seconds: 12.3,
      },
    ],
  },
  gaps: {
    total: 1,
    page: 1,
    page_size: 25,
    items: [
      {
        gap_id: "00000000-0000-4000-8000-000000000001",
        gap_key: "soccerway:canonical_missing:2026-12-10:00000000-0000-4000-8000-000000000002",
        entity_kind: "FIXTURE",
        provider_code: "soccerway",
        gap_type: "CANONICAL_MISSING_PROVIDER",
        matchday: "2026-12-10",
        country: "England",
        competition_name: "Premier League",
        fixture_status: "SCHEDULED",
        canonical_fixture_id: "00000000-0000-4000-8000-000000000002",
        provider_match_id: null,
        provider_competition_id: null,
        status: "QUEUED",
        failure_reason: "NO_VERIFIED_CANDIDATE",
        next_action: "ALTERNATE_ROUTE_DISCOVERY",
        evidence: { discovery_reason: "NO_VERIFIED_CANDIDATE" },
        attempted_methods: ["DATE_LISTING"],
        attempt_count: 1,
        retry_eligible: true,
        next_attempt_at: null,
        first_seen_at: "2026-12-10T10:00:00Z",
        last_seen_at: "2026-12-10T11:55:00Z",
        resolved_at: null,
      },
    ],
  },
  activity: {
    status_counts: { QUEUED: 1, RECOVERED: 4 },
    recent_runs: [],
  },
  improvements: [
    {
      knowledge_id: "00000000-0000-4000-8000-000000000003",
      provider_code: "soccerway",
      kind: "STRATEGY",
      scope_key: "strategy:soccerway:bidirectional:2026-12-03:2026-12-10",
      scope_kind: "COMPETITION",
      payload: { strategy: "RETAINED_AND_ALTERNATE_ROUTE" },
      evidence: {},
      status: "ACTIVE",
      requalified_count: 2,
      recovered_count: 4,
      updated_at: "2026-12-10T11:56:00Z",
    },
  ],
};

const sampleStatus = parseSyncRuns({
  runs: [
    {
      run_id: "20000000-0000-4000-8000-000000000001",
      sync_type: "PROVIDER_COVERAGE_AUDIT",
      status: "RUNNING",
      requested_at: "2026-12-10T11:58:00Z",
      started_at: "2026-12-10T11:58:05Z",
      finished_at: null,
      requested_date: "2026-12-10",
      parameters: {},
      summary: {},
      error_message: null,
      log_path: null,
    },
  ],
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
      latest_timing_seconds: { source_fetch: 2.5 },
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

function stubFetch(override?: (url: string, method: string) => Response | Promise<Response>) {
  const calls: { url: string; method: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input);
      const method = init?.method ?? "GET";
      calls.push({ url, method });
      if (override) return override(url, method);
      if (method === "POST") {
        return new Response(
          JSON.stringify({
            run_id: "10000000-0000-4000-8000-000000000099",
            sync_type: "PROVIDER_COVERAGE_AUDIT",
            status: "QUEUED",
            requested_at: "2026-12-10T12:01:00Z",
            started_at: null,
            finished_at: null,
            requested_date: "2026-12-10",
            parameters: {},
            summary: {},
            error_message: null,
            log_path: null,
          }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify(samplePayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  return calls;
}

describe("Consolidated Providers navigation and coverage", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    redirectMock.mockClear();
  });

  it("removes Provider Coverage & Integrity from AdminNavigation and highlights Providers on nested routes", () => {
    const routes = [
      "/admin/providers",
      "/admin/providers/coverage",
      "/admin/providers/conflicts",
      "/admin/providers/incidents",
      "/admin/providers/remediation",
      "/admin/providers/history",
      "/admin/providers/soccerway",
    ];
    for (const route of routes) {
      navigation.pathname = route;
      const { unmount } = render(<AdminNavigation />);
      expect(screen.queryByRole("link", { name: "Provider Coverage & Integrity" })).not.toBeInTheDocument();
      const providersLink = screen.getByRole("link", { name: "Providers" });
      expect(providersLink).toHaveAttribute("href", "/admin/providers");
      expect(providersLink).toHaveAttribute("aria-current", "page");
      unmount();
    }
  });

  it("renders Coverage in ProviderSubnav with active state", () => {
    navigation.pathname = "/admin/providers/coverage";
    render(<ProviderSubnav />);
    const coverageLink = screen.getByRole("link", { name: "Coverage" });
    expect(coverageLink).toHaveAttribute("href", "/admin/providers/coverage");
    expect(coverageLink).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Overview" })).not.toHaveAttribute("aria-current");
  });

  it("renders concise coverage summary on Providers Overview without embedding full Coverage Center", () => {
    navigation.pathname = "/admin/providers";
    const initial = parseProviderCoverage(samplePayload);
    render(<ProviderOverviewPanel providers={[]} alerts={[]} initialCoverage={initial} />);

    expect(screen.getByRole("heading", { name: "Coverage Summary" })).toBeInTheDocument();
    expect(screen.getByText("88 (88.0%)")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "View detailed coverage & operations" })).toHaveAttribute(
      "href",
      "/admin/providers/coverage",
    );
    expect(screen.queryByRole("heading", { name: "Coverage Integrity Center" })).not.toBeInTheDocument();
    expect(screen.getByText("No providers registered")).toBeInTheDocument();
  });

  it("renders ProviderCoveragePanel with active operations and matchday coverage, without Soccerway-only panel or duplicate audit log", () => {
    navigation.pathname = "/admin/providers/coverage";
    stubFetch();
    const initial = parseProviderCoverage(samplePayload);

    render(
      <ProviderCoveragePanel
        initialDate="2026-12-10"
        initialData={initial}
        initialStatus={sampleStatus}
      />,
    );

    expect(screen.getByRole("heading", { level: 1, name: "Provider Coverage" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Coverage Integrity Center" })).toBeInTheDocument();
    expect(screen.getByText("Active operations")).toBeInTheDocument();
    expect(screen.getByText(/Provider coverage audit/)).toBeInTheDocument();

    const matchdays = screen.getByRole("heading", { name: "Provider matchday coverage" }).closest("section")!;
    expect(within(matchdays).getByText("2026-12-09")).toBeInTheDocument();
    expect(within(matchdays).getByText("104 (45%)")).toBeInTheDocument();
    expect(within(matchdays).getByText("UNKNOWN_SOURCE_TOTAL · REPLAY_ELIGIBLE")).toBeInTheDocument();

    expect(screen.queryByRole("heading", { name: "Soccerway integrity" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Coverage & integrity operations" })).not.toBeInTheDocument();
    const historyLinks = screen.getAllByRole("link", { name: "History" });
    expect(historyLinks.length).toBeGreaterThanOrEqual(1);
    for (const link of historyLinks) {
      expect(link).toHaveAttribute("href", "/admin/providers/history");
    }
  });

  it("handles capability checks, restricted providers, country/competition filter reset, refresh, and audit POST", async () => {
    const calls = stubFetch();
    const initial = parseProviderCoverage(samplePayload);
    render(<ProviderCoverageCenter initialDate="2026-12-10" initialData={initial} />);

    expect(calls).toHaveLength(0);
    expect(screen.getByText("Unknown")).toBeInTheDocument();
    expect(screen.getByText(/72 \(90\.0% of 80\)/)).toBeInTheDocument();

    // Suspended provider disables Repair and Retry with reason
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "openfootball" } });
    await waitFor(() => expect(calls.some((c) => c.url.includes("provider=openfootball"))).toBe(true));
    expect((screen.getByRole("button", { name: "Repair Coverage Gaps" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Retry Recoverable Mappings" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/OpenFootball is restricted/)).toBeInTheDocument();

    // Provider without coverage_audit or gap_repair disables those actions
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "readonly_feed" } });
    await waitFor(() => expect(calls.some((c) => c.url.includes("provider=readonly_feed"))).toBe(true));
    expect((screen.getByRole("button", { name: "Run Coverage Audit" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Repair Coverage Gaps" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Retry Recoverable Mappings" }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByText(/Coverage audit is unsupported for Readonly Feed/)).toBeInTheDocument();

    // Reset filters preserves selected dates and clears competition/country
    fireEvent.change(screen.getByLabelText("From date"), { target: { value: "2026-12-01" } });
    fireEvent.change(screen.getByLabelText("Competition"), { target: { value: "Premier" } });
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "England" } });
    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    expect((screen.getByLabelText("Competition") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Country") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("From date") as HTMLInputElement).value).toBe("2026-12-01");

    // Full-permission provider allows audit POST
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "soccerway" } });
    await waitFor(() => expect(calls.some((c) => c.url.includes("provider=soccerway"))).toBe(true));
    const postBefore = calls.filter((c) => c.method === "POST").length;
    const getBefore = calls.filter((c) => c.method === "GET").length;
    fireEvent.click(await screen.findByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(calls.filter((c) => c.method === "GET").length).toBeGreaterThan(getBefore));
    expect(calls.filter((c) => c.method === "POST").length).toBe(postBefore);

    fireEvent.click(await screen.findByRole("button", { name: "Run Coverage Audit" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.includes("coverage-audit"))).toBe(true));
  });

  it("displays empty state and error alert on failed coverage API requests", async () => {
    const emptyPayload = {
      ...samplePayload,
      providers: [],
      overview: {
        all_providers: {
          reference_canonical_count: 0,
          any_provider_mapped_count: 0,
          unmapped_canonical_count: 0,
          reference_coverage_pct: null,
          providers_count: 0,
          open_gaps_count: 0,
          recovered_count: 0,
        },
        providers: [],
      },
      gaps: { total: 0, page: 1, page_size: 25, items: [] },
      improvements: [],
    };
    stubFetch(() => new Response("boom", { status: 500, statusText: "Server Error" }));

    render(<ProviderCoverageCenter initialDate="2026-12-10" initialData={parseProviderCoverage(emptyPayload)} />);
    expect(screen.getByText("No coverage records are available for the selected scope.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("renders ProviderHistoryPanel with active coverage operations and audit log", () => {
    navigation.pathname = "/admin/providers/history";
    stubFetch(() => new Response(JSON.stringify(sampleHistory), { status: 200, headers: { "Content-Type": "application/json" } }));

    render(
      <ProviderHistoryPanel
        initialDate="2026-12-10"
        initialStatus={sampleStatus}
        initialHistory={sampleHistory}
      />,
    );

    expect(screen.getByRole("heading", { level: 1, name: "Provider Integrity History" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Coverage & integrity operations" })).toBeInTheDocument();
    expect(screen.getByText("Active operations")).toBeInTheDocument();
  });

  it("redirects legacy /admin/provider-coverage route to /admin/providers/coverage preserving query parameters", async () => {
    await expect(
      LegacyProviderCoveragePage({
        searchParams: Promise.resolve({ provider: "soccerway", tab: "gaps" }),
      }),
    ).rejects.toThrow("REDIRECT:/admin/providers/coverage?provider=soccerway&tab=gaps");

    await expect(
      LegacyProviderCoveragePage({
        searchParams: Promise.resolve({}),
      }),
    ).rejects.toThrow("REDIRECT:/admin/providers/coverage");
  });
});
