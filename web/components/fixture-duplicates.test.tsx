import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FixtureExplorer } from "@/components/fixture-explorer";
import { FakeEventSource } from "@/test-utils/fake-event-source";

// Mark as Duplicate must stay reachable from the Fixtures page: a selection that
// survives date changes, search, comparison, owner-gated merge and its outcome.

const competition = {
  id: "league-1", name: "La Liga", country: "Spain", continent: "Europe", division: 1, type: "LEAGUE", season: "2026",
  availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: false },
  availability_status: "FORECAST_AVAILABLE", sources: { fixtures: ["fotmob"] },
};
const fixture = {
  id: "11111111-1111-4111-8111-111111111111", kickoff_at: "2026-12-05T20:00:00Z", status: "SCHEDULED",
  home: { id: "barca", name: "Barcelona", crest_url: null }, away: { id: "celta", name: "Celta Vigo", crest_url: null },
  home_score: null, away_score: null, venue: null, round: "Round 15", forecast_availability: "NOT_ENOUGH_HISTORY", forecast: null,
};
const copyId = "22222222-2222-4222-8222-222222222222";
const member = (id: string, kickoff: string, served: boolean) => ({
  fixture_id: id, competition: "La Liga", kickoff_at: kickoff, home: "Barcelona", away: "Celta Vigo", home_team_id: "barca", away_team_id: "celta",
  status: "SCHEDULED", score: null, identity_status: "VERIFIED", providers: ["fotmob"], mappings: [{ provider: "fotmob", provider_match_id: "1" }],
  forecasts: 1, external_prediction_ids: [], has_history: false, served, resolution_status: null, representative_fixture_id: null, round: null,
});
const assessment = {
  case_key: "fixture_duplicate:x", fixture_ids: [fixture.id, copyId], status: "QUALIFIED", recommended_survivor_id: fixture.id,
  survivor_id: fixture.id, preferred_survivor_id: null, blockers: [], warnings: ["DIFFERENT_KICKOFFS"], evidence_version: "a".repeat(64),
  members: [member(fixture.id, fixture.kickoff_at, true), member(copyId, "2026-12-06T20:00:00Z", true)],
  added_fixtures: [{ fixture_id: "33333333-3333-4333-8333-333333333333", reason: "SAME_TEAMS_AND_KICKOFF" }],
  kickoff_proof: ["CROSS_KICKOFF_OCCURRENCE"], aliases: [], alias_candidates: [],
  kickoff: {
    status: "ACCEPTED", authority: "SOCCERWAY", survivor_kickoff_at: fixture.kickoff_at, recommended_kickoff_at: "2026-12-05T21:00:00Z",
    supported_by: ["fotmob"], differs: true, evidence: [
      { fixture_id: fixture.id, provider: "api_football", native: "7", kickoff_at: fixture.kickoff_at, status: "SCHEDULED", observed_at: null, source: "FIXTURE_ROW", assessment: "TIMEZONE_DISCREPANCY" },
      { fixture_id: copyId, provider: "soccerway", native: "sw", kickoff_at: "2026-12-05T21:00:00Z", status: "SCHEDULED", observed_at: "2026-12-05T08:00:00Z", source: "OBSERVATION", assessment: "SUPPORTS" },
    ],
  },
};

describe("Mark as Duplicate on the Fixtures page", () => {
  let owner = false;
  beforeEach(() => {
    owner = false;
    window.sessionStorage.clear();
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
      if (url.includes("/v1/competitions?")) return json({ competitions: [competition] });
      if (url.includes("/v1/fixtures?")) return json({ date: "2026-12-05", groups: [{ competition, fixtures: [fixture] }] });
      if (url.includes("fixture-duplicates/search")) return json({ truncated: false, items: [{
        fixture_id: copyId, kickoff_at: "2026-12-06T20:00:00Z", status: "SCHEDULED", score: null, identity_status: "PROVISIONAL", round: null,
        competition: { id: "league-1", name: "La Liga", country: "Spain" }, home: { id: "barca-2", name: "FC Barcelona" }, away: { id: "celta", name: "Celta Vigo" },
        served: true, resolution_status: null, representative_fixture_id: null, providers: ["soccerway"], has_forecasts: false,
      }] });
      if (url.includes("fixture-duplicates/preview")) return json(assessment);
      if (url.includes("fixture-duplicates/submissions")) return json({ items: [] });
      if (url.includes("owner-session")) { owner = true; return json({ expires_at: "2026-12-06T12:00:00Z" }, 201); }
      if (url.includes("fixture-duplicates/submit")) {
        expect(JSON.parse(String(init?.body))).toMatchObject({ confirm_same_occurrence: true, evidence_version: "a".repeat(64), reason: "Listed twice" });
        return owner ? json({ status: "CONSOLIDATED", survivor_id: fixture.id, hidden_fixture_ids: [copyId], preserved: { forecasts: 2, external_predictions: 0, provider_mappings: 2 }, verification: { status: "VERIFIED", failures: [] }, kickoff_correction: { status: "APPLIED", prior_kickoff_at: fixture.kickoff_at, kickoff_at: "2026-12-05T21:00:00Z", authority: "SOCCERWAY" }, cleanup: [{ fixture_id: copyId, status: "TERMINAL_REJECTED", rule: "CONSOLIDATED_DUPLICATE_V1", retention: "RETAINED_EVIDENCE" }] })
          : json({ error: "Only the owner can mark fixtures as duplicates.", code: "owner_approval_required" }, 403);
      }
      return json({});
    }));
  });
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("selects across dates, compares, asks for the owner and reports the merge", async () => {
    await act(async () => { render(<FixtureExplorer initialDate="2026-12-05" />); });
    expect(screen.getByRole("region", { name: "Mark as duplicate" })).toBeInTheDocument();
    await act(async () => { fireEvent.click(await screen.findByRole("button", { name: /Barcelona.*Celta Vigo/s })); });
    fireEvent.click(screen.getByTestId("mark-duplicate"));
    expect(JSON.parse(window.sessionStorage.getItem("mf-duplicate-selection") ?? "[]")).toHaveLength(1);
    // The selection survives a date change.
    fireEvent.click(screen.getByRole("button", { name: "Next day" }));
    const workbench = screen.getByRole("region", { name: "Mark as duplicate" });
    fireEvent.change(within(workbench).getByLabelText("Team, alias or fixture ID"), { target: { value: "barcelona" } });
    await act(async () => { fireEvent.click(within(workbench).getByRole("button", { name: "Search fixtures" })); });
    await act(async () => { fireEvent.click(await within(workbench).findByRole("button", { name: "Add" })); });
    expect(await within(workbench).findByTestId("duplicate-verdict")).toHaveTextContent("Ready to merge");
    expect(within(workbench).getByText(/Kickoffs differ/)).toBeInTheDocument();
    expect(within(workbench).getByTestId("duplicate-added")).toHaveTextContent("Same teams and kickoff");
    // The recommended kickoff, its authority and every provider's evidence are shown.
    const kickoff = within(workbench).getByTestId("duplicate-kickoff");
    expect(kickoff).toHaveTextContent(/corrected from .* to .* by Soccerway, the primary schedule authority, corroborated by fotmob/);
    expect(kickoff).toHaveTextContent("time-zone offset");
    fireEvent.change(within(workbench).getByLabelText("Reason"), { target: { value: "Listed twice" } });
    fireEvent.click(within(workbench).getByLabelText("These fixtures are the same real match"));
    await act(async () => { fireEvent.click(within(workbench).getByRole("button", { name: "Merge duplicates" })); });
    fireEvent.change(await within(workbench).findByLabelText("Owner credential"), { target: { value: "secret" } });
    await act(async () => { fireEvent.click(within(workbench).getByRole("button", { name: "Unlock and merge" })); });
    await waitFor(() => expect(within(workbench).getByTestId("duplicate-outcome")).toHaveTextContent("Merged"));
    expect(within(workbench).getByTestId("duplicate-outcome")).toHaveTextContent("2 forecasts");
    expect(within(workbench).getByTestId("duplicate-outcome")).toHaveTextContent("Closed in governed cleanup: 1 of 1 merged records; 1 kept");
    expect(within(workbench).getByTestId("duplicate-kickoff-correction")).toHaveTextContent("Kickoff corrected from");
  });
});
