import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parseFixtureGroups, parseFixtureRivalry, type FixtureRivalry } from "@/lib/contracts";
import { DEFAULT_FIXTURE_FILTERS, filterFixtureGroups } from "@/lib/fixture-filters";
import { readRivalryFilter, storeRivalryFilter } from "@/lib/rivalry-filter";

const derby: FixtureRivalry = { id: "north-london-derby", name: "North London derby", kind: "DERBY", types: ["SAME_CITY"], summary: "Same-city derby between Arsenal F.C. and Tottenham Hotspur F.C." };
const competition = { id: "league", name: "League", country: "England", continent: "Europe", division: 1, type: "LEAGUE", season: "2026", availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: false }, availability_status: "FORECAST_AVAILABLE", sources: {} };
const raw = { kickoff_at: "2026-09-29T15:00:00Z", status: "SCHEDULED", home: { id: "h", name: "Arsenal", crest_url: null }, away: { id: "a", name: "Tottenham", crest_url: null }, home_score: null, away_score: null, venue: null, round: null, forecast_availability: "NOT_ENOUGH_HISTORY", forecast: null };

function memoryStorage() {
  const items = new Map<string, string>();
  return { getItem: (key: string) => items.get(key) ?? null, setItem: (key: string, value: string) => { items.set(key, value); }, removeItem: (key: string) => { items.delete(key); }, clear: () => items.clear() };
}

describe("rivalry contract and filters", () => {
  beforeEach(() => vi.stubGlobal("localStorage", memoryStorage()));
  afterEach(() => vi.unstubAllGlobals());

  it("parses the registry field and treats a missing field as no rivalry", () => {
    const [group] = parseFixtureGroups({ groups: [{ competition, fixtures: [{ ...raw, id: "a", rivalry: derby }, { ...raw, id: "b", rivalry: null }, { ...raw, id: "c" }] }] });
    expect(group.fixtures.map((item) => item.rivalry)).toEqual([derby, null, null]);
  });

  it("rejects labels that are not in the contract", () => {
    expect(() => parseFixtureRivalry({ ...derby, kind: "UNPREDICTABLE" })).toThrow();
    expect(() => parseFixtureRivalry({ ...derby, types: ["PROXIMITY"] })).toThrow();
  });

  it("hides or keeps only rivalries, including fixtures without a forecast", () => {
    const [group] = parseFixtureGroups({ groups: [{ competition, fixtures: [{ ...raw, id: "derby", rivalry: derby }, { ...raw, id: "plain", rivalry: null }] }] });
    const ids = (rivalry: "" | "exclude" | "only") => filterFixtureGroups([group], { ...DEFAULT_FIXTURE_FILTERS, rivalry }).flatMap((item) => item.fixtures.map((fixture) => fixture.id));
    expect(ids("")).toEqual(["derby", "plain"]);
    expect(ids("exclude")).toEqual(["plain"]);
    expect(ids("only")).toEqual(["derby"]);
  });

  it("remembers the choice and survives blocked storage for the page view", () => {
    storeRivalryFilter("exclude");
    expect(readRivalryFilter()).toBe("exclude");
    window.localStorage.setItem("matchforge.rivalry-filter", "derbies");
    expect(readRivalryFilter()).toBe("");
    const blocked = () => { throw new Error("blocked"); };
    vi.stubGlobal("localStorage", { getItem: blocked, setItem: blocked, removeItem: blocked });
    storeRivalryFilter("only");
    expect(readRivalryFilter()).toBe("only");
  });
});
