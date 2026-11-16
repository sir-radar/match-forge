import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import fixture from "@/test-fixtures/market-capability-summary.json";
import { MarketReadinessAdmin, readiness, seasonLabel } from "@/components/market-readiness-admin";
import type { MarketScopeCompetition } from "@/lib/contracts";

const laterSeason = "00000000-0000-4000-8000-000000000103";
const competitions: MarketScopeCompetition[] = [{
  competition_id: fixture.competition_id, name: "Premier League", country: "England",
  seasons: [
    { season_id: fixture.season_id, start_date: "2026-08-15", end_date: "2027-05-23" },
    { season_id: laterSeason, start_date: null, end_date: null },
  ],
}];

// datetime-local takes local wall time; convert the fixture's UTC cutoff to it.
function localCutoff(value: string) {
  const at = new Date(value);
  return new Date(at.getTime() - at.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function inspect(season = fixture.season_id) {
  fireEvent.change(screen.getByLabelText("Competition"), { target: { value: fixture.competition_id } });
  fireEvent.change(screen.getByLabelText("Season"), { target: { value: season } });
  fireEvent.change(screen.getByLabelText("Knowledge cutoff"), { target: { value: localCutoff(fixture.knowledge_cutoff) } });
  fireEvent.click(screen.getByRole("button", { name: "Check readiness" }));
}

describe("MarketReadinessAdmin", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("offers readable competitions and seasons instead of UUID inputs", () => {
    vi.stubGlobal("fetch", vi.fn());
    render(<MarketReadinessAdmin initialCompetitions={competitions} />);
    expect(screen.getByRole("option", { name: "Premier League · England" })).toBeInTheDocument();
    expect(screen.queryByText(/UUID/)).not.toBeInTheDocument();
    expect(seasonLabel(competitions[0].seasons[0])).toBe("2026/27");
    expect(seasonLabel(competitions[0].seasons[1])).toBe("Season with unknown dates");
  });

  it("classifies readiness without implying approval and keeps technical status in details", async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify(fixture)));
    vi.stubGlobal("fetch", fetcher);
    render(<MarketReadinessAdmin initialCompetitions={competitions} />);
    expect(fetcher).not.toHaveBeenCalled();
    inspect();
    expect(await screen.findByText(/Data readiness only/)).toBeInTheDocument();
    expect(screen.getAllByText("More data required").length).toBeGreaterThan(0);
    expect(readiness("SUPPORTED")).toBe("Data ready for evaluation");
    expect(readiness("SEMANTIC_MISMATCH")).toBe("Not supported");
    expect(readiness("SOMETHING_NEW")).toBe("Readiness unknown");
  });

  it("shows local errors and retries without a sync mutation", async () => {
    let fail = true;
    const fetcher = vi.fn(async () => fail ? new Response(JSON.stringify({ error: "Qualification unavailable" }), { status: 503 }) : new Response(JSON.stringify(fixture)));
    vi.stubGlobal("fetch", fetcher);
    render(<MarketReadinessAdmin initialCompetitions={competitions} />); inspect();
    expect(await screen.findByRole("alert")).toHaveTextContent("Qualification unavailable");
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText(/Data readiness only/)).toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("ignores an obsolete scope response even when transport cancellation is ignored", async () => {
    let finishFirst!: (value: Response) => void;
    let first = true;
    vi.stubGlobal("fetch", vi.fn(async () => {
      if (first) { first = false; return new Promise<Response>((resolve) => { finishFirst = resolve; }); }
      return new Response(JSON.stringify({ ...fixture, season_id: laterSeason, markets: [] }));
    }));
    render(<MarketReadinessAdmin initialCompetitions={competitions} />); inspect();
    await waitFor(() => expect(finishFirst).toBeDefined());
    inspect(laterSeason);
    expect(await screen.findByText("No markets returned")).toBeInTheDocument();
    await act(async () => finishFirst(new Response(JSON.stringify(fixture))));
    expect(screen.getByText("No markets returned")).toBeInTheDocument();
    expect(screen.queryByText("More data required", { selector: "b" })).not.toBeInTheDocument();
  });
});
