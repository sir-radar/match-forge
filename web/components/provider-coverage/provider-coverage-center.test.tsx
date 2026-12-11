import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProviderCoverageCenter } from "@/components/provider-coverage/provider-coverage-center";
import { parseProviderCoverage } from "@/lib/contracts";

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
  ],
  overview: {
    all_providers: {
      reference_canonical_count: 100,
      any_provider_mapped_count: 88,
      unmapped_canonical_count: 12,
      reference_coverage_pct: 88.0,
      providers_count: 2,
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
        blocked_count: 0,
        unknown_count: 1,
        unsupported_count: 0,
        competition_total: 10,
        competition_mapped: 9,
        incorrect_mapping_count: 1,
        recovered_count: 4,
        acquisition_pct: null,
        mapping_pct: 90.0,
        reference_coverage_pct: 72.0,
        last_audit_at: "2026-12-10T11:55:00Z",
        last_duration_seconds: 1.8,
      },
      {
        provider: "openfootball",
        name: "OpenFootball",
        permitted: false,
        fetch_permission: "NONE",
        canonical_permission: "NONE",
        source_count: null,
        acquired_count: 0,
        mapped_count: 0,
        reference_canonical_count: 100,
        canonical_mapped_count: 0,
        canonical_missing_count: 100,
        recoverable_gaps: 0,
        blocked_count: 5,
        unknown_count: 0,
        unsupported_count: 0,
        competition_total: 10,
        competition_mapped: 0,
        incorrect_mapping_count: 0,
        recovered_count: 0,
        acquisition_pct: null,
        mapping_pct: null,
        reference_coverage_pct: 0,
        last_audit_at: null,
        last_duration_seconds: null,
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
        provider_code: "soccerway",
        gap_key: "soccerway:FIXTURE:CANONICAL_MISSING_PROVIDER:1",
        entity_kind: "FIXTURE",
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

function stubFetch() {
  const calls: { url: string; method: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input);
      const method = init?.method ?? "GET";
      calls.push({ url, method });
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

describe("ProviderCoverageCenter", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("renders Unknown source, explicit denominators, disables suspended actions, and preserves date range on reset", async () => {
    const calls = stubFetch();
    const initial = parseProviderCoverage(samplePayload);
    render(<ProviderCoverageCenter initialDate="2026-12-10" initialData={initial} />);

    expect(calls).toHaveLength(0);
    expect(screen.getAllByText("Unknown")).toHaveLength(2);
    expect(screen.getByText(/72 \(90\.0% of 80\)/)).toBeTruthy();

    // Selecting suspended provider disables Repair and Retry with reason
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "openfootball" } });
    await waitFor(() => expect(calls.some((c) => c.url.includes("provider=openfootball"))).toBe(true));
    expect((screen.getByRole("button", { name: "Repair Coverage Gaps" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Retry Recoverable Mappings" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/OpenFootball is restricted/)).toBeTruthy();

    // Reset filters preserves selected from/to dates
    fireEvent.change(screen.getByLabelText("From date"), { target: { value: "2026-12-01" } });
    fireEvent.change(screen.getByLabelText("Competition"), { target: { value: "Premier" } });
    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    expect((screen.getByLabelText("Competition") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("From date") as HTMLInputElement).value).toBe("2026-12-01");

    // Refresh never starts a POST job
    const refreshBtn = await screen.findByRole("button", { name: "Refresh" });
    const postBefore = calls.filter((c) => c.method === "POST").length;
    const getBefore = calls.filter((c) => c.method === "GET").length;
    fireEvent.click(refreshBtn);
    await waitFor(() => expect(calls.filter((c) => c.method === "GET").length).toBeGreaterThan(getBefore));
    expect(calls.filter((c) => c.method === "POST").length).toBe(postBefore);

    // Run Coverage Audit triggers POST
    const auditBtn = await screen.findByRole("button", { name: "Run Coverage Audit" });
    fireEvent.click(auditBtn);
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.includes("coverage-audit"))).toBe(true));
  });
});
