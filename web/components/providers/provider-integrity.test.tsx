import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProviderOverviewPanel } from "@/components/providers/provider-overview-panel";
import { ProviderDetailPanel } from "@/components/providers/provider-detail-panel";
import {
  ProviderConflictsPanel,
  ProviderIncidentsPanel,
  ProviderRemediationPanel,
} from "@/components/providers/provider-worklists";

vi.mock("next/navigation", () => ({
  usePathname: () => "/admin/providers",
  useRouter: () => ({ refresh: vi.fn() }),
}));

describe("Provider Integrity Admin UI", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders provider overview inventory and alerts", () => {
    render(
      <ProviderOverviewPanel
        providers={[
          {
            code: "openfootball",
            name: "OpenFootball",
            source_type: "git_repository",
            control_seq: 3,
            fetch_level: "NONE",
            canonical_level: "NONE",
            model_input_level: "NONE",
            open_incidents: 1,
            latest_assessment_at: "2026-12-18T10:00:00Z",
          },
        ]}
        alerts={[
          {
            incident_id: "inc-1",
            provider_code: "openfootball",
            root_cause_key: "TZ_SHIFT",
            scope_kind: "PROVIDER",
            scope_value: "*",
            severity: "CRITICAL",
            current_state: "DETECTED",
            opened_at: "2026-12-18T09:00:00Z",
          },
        ]}
      />,
    );

    expect(screen.getByText("Provider Integrity Center")).toBeInTheDocument();
    expect(screen.getByText("OpenFootball")).toBeInTheDocument();
    expect(screen.getByText("Open Alerts")).toBeInTheDocument();
    expect(screen.getByText("CRITICAL")).toBeInTheDocument();
  });

  it("previews a TRUST provider action matching the Go contract from the detail panel", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ provider: "openfootball", before: {}, after: {} }),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ProviderDetailPanel
        detail={{
          code: "openfootball",
          name: "OpenFootball",
          source_type: "git_repository",
          control_seq: 3,
          approved_revision: "",
          effective: { fetch: "NONE", canonical: "NONE", model_input: "NONE" },
          decisions: [],
        }}
        assessments={[
          {
            assessment_id: "a-1",
            kind: "FULL",
            policy_version: 1,
            population_count: 120,
            finished_at: "2026-12-18T10:00:00Z",
          },
        ]}
        findings={[
          {
            finding_id: "f-1",
            assessment_id: "a-1",
            subject_kind: "PROVIDER_RECORD",
            subject_id: "m-1",
            check_code: "SCORE_CONTRADICTION",
            outcome: "SUSPECTED_INVALID",
            status: "SUSPECTED",
            status_reason: "Score disagrees with independent source",
            created_at: "2026-12-18T10:00:00Z",
          },
        ]}
        reinstatement={{
          provider: "openfootball",
          control_seq: 3,
          requirements: [
            { key: "all_incidents_resolved", met: false, open: 1 },
            { key: "clean_trial_assessment", met: true, count: 1 },
          ],
        }}
        initialOwnerExpiry="2099-01-01T00:00:00Z"
      />,
    );

    expect(screen.getByText("Reinstatement Readiness")).toBeInTheDocument();
    expect(screen.getByText("all_incidents_resolved")).toBeInTheDocument();
    expect(screen.getByText("SCORE_CONTRADICTION")).toBeInTheDocument();
    expect(screen.getByText("Score disagrees with independent source")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Restrict pending audit" } });
    fireEvent.click(screen.getByRole("button", { name: "Preview Impact" }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/admin/api/providers/openfootball/actions/preview",
        expect.objectContaining({
          method: "POST",
          body: expect.stringContaining('"kind":"TRUST"'),
        }),
      );
    });
  });

  it("renders conflicts, incidents with valid transitions, and remediation manifests", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: "ok" }) });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <>
        <ProviderConflictsPanel
          conflicts={[
            {
              fixture_id: "fix-1",
              home_score: 2,
              away_score: 1,
              disagreeing_finals: [{ provider: "openfootball", score: "1-1" }],
            },
          ]}
        />
        <ProviderIncidentsPanel
          incidents={[
            {
              incident_id: "inc-1",
              provider_code: "openfootball",
              root_cause_key: "DUPLICATE_CORRUPTION",
              scope_kind: "PROVIDER",
              scope_value: "*",
              severity: "CRITICAL",
              current_state: "DETECTED",
              opened_at: "2026-12-18T09:00:00Z",
            },
          ]}
          initialOwnerExpiry="2099-01-01T00:00:00Z"
        />
        <ProviderRemediationPanel
          events={[
            {
              event_id: "ev-1",
              incident_id: "inc-1",
              provider_code: "openfootball",
              kind: "REMEDIATION_PLANNED",
              actor: "owner",
              reason: "Remove unreferenced duplicate",
              created_at: "2026-12-18T09:30:00Z",
            },
          ]}
          manifests={[
            {
              manifest_sha256: "abcdef0123456789abcdef0123456789",
              status: "PENDING",
              fixture_count: 3,
              created_at: "2026-12-18T09:45:00Z",
            },
          ]}
        />
      </>,
    );

    expect(screen.getByText("fix-1")).toBeInTheDocument();
    expect(screen.getByText("DUPLICATE_CORRUPTION")).toBeInTheDocument();
    expect(screen.getByText("Remove unreferenced duplicate")).toBeInTheDocument();
    expect(screen.getByText("abcdef0123456789…")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Contain" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/admin/api/provider-incidents/inc-1/actions",
        expect.objectContaining({
          method: "POST",
          body: expect.stringContaining('"kind":"CONTAINED"'),
        }),
      );
    });
  });
});
