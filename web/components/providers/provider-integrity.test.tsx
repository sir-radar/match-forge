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
            source_type: "DATASET",
            control_seq: 3,
            fetch_level: "DENIED",
            canonical_level: "DENIED",
            model_input_level: "DENIED",
            open_incidents: 1,
            latest_assessment_at: "2026-12-18T10:00:00Z",
          },
        ]}
        alerts={{ open_incidents: 1, open_findings: 4, open_remediation_cases: 1 }}
      />,
    );

    expect(screen.getByText("Provider Integrity Center")).toBeInTheDocument();
    expect(screen.getByText("OpenFootball")).toBeInTheDocument();
    expect(screen.getAllByText("Open Incidents").length).toBeGreaterThan(0);
  });

  it("previews and applies a provider action from the detail panel", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ provider: "openfootball", before: {}, after: {} }),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ProviderDetailPanel
        detail={{
          provider: { code: "openfootball", name: "OpenFootball", source_type: "DATASET", control_seq: 3 },
          permissions: {
            FETCH: { level: "DENIED", reason: "Quarantined" },
            CANONICAL: { level: "DENIED" },
            MODEL_INPUT: { level: "DENIED" },
          },
          controls: [],
          assessments: [],
        }}
        findings={[]}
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

    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Restrict pending audit" } });
    fireEvent.click(screen.getByRole("button", { name: "Preview Impact" }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/admin/api/providers/openfootball/actions/preview",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });

  it("renders conflicts, incidents, and remediation panels", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: "ok" }) });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <>
        <ProviderConflictsPanel
          conflicts={[
            {
              finding_id: "f-1",
              provider_code: "openfootball",
              assessment_id: "a-1",
              category: "TIMEZONE_SHIFT",
              severity: "HIGH",
              status: "OPEN",
              subject_kind: "FIXTURE",
              subject_id: "fix-1",
              summary: "Kickoff shifted by 1h",
              created_at: "2026-12-18T10:00:00Z",
            },
          ]}
        />
        <ProviderIncidentsPanel
          incidents={[
            {
              incident_id: "inc-1",
              provider_code: "openfootball",
              category: "DUPLICATE_CORRUPTION",
              severity: "CRITICAL",
              current_state: "CONTAINED",
              summary: "Duplicate fixtures detected",
              detected_at: "2026-12-18T09:00:00Z",
            },
          ]}
          initialOwnerExpiry="2099-01-01T00:00:00Z"
        />
        <ProviderRemediationPanel
          cases={[
            {
              case_id: "case-1",
              provider_code: "openfootball",
              action_kind: "GOVERNED_DELETE",
              status: "OPEN",
              reason: "Remove unreferenced duplicate",
              created_at: "2026-12-18T09:30:00Z",
            },
          ]}
        />
      </>,
    );

    expect(screen.getByText("Kickoff shifted by 1h")).toBeInTheDocument();
    expect(screen.getByText("Duplicate fixtures detected")).toBeInTheDocument();
    expect(screen.getByText("Remove unreferenced duplicate")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Resolve" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/admin/api/provider-incidents/inc-1/actions",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });
});
