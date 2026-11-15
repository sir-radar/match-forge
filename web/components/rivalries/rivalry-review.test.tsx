import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RivalryReview } from "@/components/rivalries/rivalry-review";
import { parseAdminRivalryDetail } from "@/lib/contracts";

const refresh = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh }) }));

const detail = parseAdminRivalryDetail({
  id: "oriental-derby", name: "Oriental derby", kind: "DERBY", types: ["REGIONAL"], geographic_scope: "REGION",
  competition_scope: ["LEAGUE", "CUP"], valid_from: "1976-01-01", valid_to: null, status: "CANDIDATE", origin: "DISCOVERY",
  summary: "Candidate rivalry.", reviewed_by: null, reviewed_at: null, updated_at: "2026-11-15T10:00:00Z", revision: 1,
  clubs: [{ key: "wikidata:Q1", name: "Enyimba", country: "Nigeria", bound_teams: 1 }, { key: "wikidata:Q2", name: "Enugu Rangers", country: "Nigeria", bound_teams: 0 }],
  notes: null, source_references: [{ kind: "METADATA", detail: "Both clubs play league home matches at x", retrieved_at: "2026-11-15" }],
  bindings: [{ club_key: "wikidata:Q1", team_id: "00000000-0000-4000-8000-000000000001", team_name: "Enyimba", country: "Nigeria", status: "ACTIVE", method: "NAME_COUNTRY", evidence: {}, decided_by: "system", decided_at: "2026-11-15T10:00:00Z" }],
  events: [],
});

describe("RivalryReview", () => {
  beforeEach(() => vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }))));
  afterEach(() => { vi.unstubAllGlobals(); refresh.mockReset(); });

  it("needs the owner credential, a reason and confirmation before sending", async () => {
    render(<RivalryReview rivalry={detail} />);
    const apply = screen.getByRole("button", { name: "Apply decision" });
    expect(apply).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Owner credential"), { target: { value: "secret" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Cited by two NPFL match reports" } });
    expect(apply).toBeDisabled();
    fireEvent.click(screen.getByLabelText("I confirm this change"));
    fireEvent.change(screen.getByLabelText("Supporting link (optional)"), { target: { value: "https://example.org/oriental" } });
    fireEvent.click(apply);
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    const [url, init] = vi.mocked(fetch).mock.calls[0];
    expect(url).toBe("/admin/api/rivalries/oriental-derby/actions");
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer secret");
    expect(JSON.parse(String(init?.body))).toEqual({ action: "approve", source_url: "https://example.org/oriental", reason: "Cited by two NPFL match reports", confirmed: true });
    expect(screen.getByLabelText("Owner credential")).toHaveValue("");
  });

  it("shows the API's refusal instead of guessing eligibility", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ error: "a verified rivalry needs a linked reference" }), { status: 409 }));
    render(<RivalryReview rivalry={detail} />);
    fireEvent.change(screen.getByLabelText("Owner credential"), { target: { value: "secret" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "checked" } });
    fireEvent.click(screen.getByLabelText("I confirm this change"));
    fireEvent.click(screen.getByRole("button", { name: "Apply decision" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("linked reference");
    expect(refresh).not.toHaveBeenCalled();
  });
});
