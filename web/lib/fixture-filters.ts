import type { Competition, Fixture, FixtureGroup, FixtureLifecycle } from "@/lib/contracts";
import { matchesRivalryFilter, type RivalryFilter } from "@/lib/rivalry-filter";

export type PredictedOutcome = "either" | "home" | "draw" | "away";
export type MatchResult = "ALL" | "HOME_WON" | "AWAY_WON" | "DRAW";
export type FixtureFilters = {
  continent: string; country: string; competition: string; forecast: string;
  team: string; status: string; outcome: PredictedOutcome;
  minimumProbability: number | null; result: MatchResult; rivalry: RivalryFilter;
};
export const DEFAULT_FIXTURE_FILTERS: FixtureFilters = {
  continent: "", country: "", competition: "", forecast: "", team: "", status: "ALL",
  outcome: "either", minimumProbability: null, result: "ALL", rivalry: "",
};

export function filterFixtureGroups(groups: FixtureGroup[], filters: FixtureFilters): FixtureGroup[] {
  return groups.filter((group) => matchesCompetition(group.competition, filters))
    .map((group) => ({ ...group, fixtures: group.fixtures.filter((fixture) => matchesFixture(fixture, filters)) }))
    .filter((group) => group.fixtures.length > 0);
}

function matchesCompetition(competition: Competition, filters: FixtureFilters) {
  return (!filters.continent || competition.continent === filters.continent)
    && (!filters.country || competition.country === filters.country)
    && (!filters.competition || competition.id === filters.competition);
}

function matchesFixture(fixture: Fixture, filters: FixtureFilters) {
  const query = filters.team.trim().toLocaleLowerCase();
  const matchesTeam = [fixture.home.name, fixture.away.name].some((name) => name.toLocaleLowerCase().includes(query));
  return matchesTeam && matchesStatus(fixture, filters.status)
    && (!filters.forecast || fixture.forecast_availability === filters.forecast)
    && matchesProbability(fixture, filters) && matchesResult(fixture, filters.result)
    && matchesRivalryFilter(fixture.rivalry, filters.rivalry);
}

// Status filters use the server-derived lifecycle, never the stored status: a past
// fixture still stored as SCHEDULED is awaiting a result, not upcoming.
export const STATUS_FILTERS = [
  ["ALL", "All", []],
  ["UPCOMING", "Upcoming", ["UPCOMING"]],
  ["LIVE", "Live", ["LIVE"]],
  ["AWAITING_RESULT", "Awaiting result", ["AWAITING_RESULT", "RECOVERY_IN_PROGRESS", "RECOVERY_BLOCKED"]],
  ["FINISHED", "Finished", ["FINISHED"]],
  ["NOT_PLAYED", "Not played", ["NOT_PLAYED"]],
] as const satisfies readonly (readonly [string, string, readonly FixtureLifecycle[]])[];

export function matchesStatus(fixture: Fixture, status: string) {
  const filter = STATUS_FILTERS.find(([key]) => key === status);
  if (!filter || filter[0] === "ALL") return true;
  return (filter[2] as readonly FixtureLifecycle[]).includes(fixture.lifecycle_state);
}

/** Collect all deduplicated fixture IDs currently under Awaiting Results for the day (or one competition). */
export function selectAwaitingResultFixtureIds(groups: FixtureGroup[], competitionId?: string): string[] {
  const seen = new Set<string>();
  const ids: string[] = [];
  for (const group of groups) {
    if (competitionId && group.competition.id !== competitionId) continue;
    for (const fixture of group.fixtures) {
      if (!matchesStatus(fixture, "AWAITING_RESULT") || seen.has(fixture.id)) continue;
      seen.add(fixture.id);
      ids.push(fixture.id);
    }
  }
  return ids;
}

export function buildFixtureNameMap(groups: FixtureGroup[]): Record<string, string> {
  const names: Record<string, string> = {};
  for (const group of groups) {
    for (const fixture of group.fixtures) {
      names[fixture.id] = `${fixture.home.name} vs ${fixture.away.name}`;
    }
  }
  return names;
}

const pendingResultLabels: Partial<Record<FixtureLifecycle, string>> = {
  AWAITING_RESULT: "Awaiting result",
  RECOVERY_IN_PROGRESS: "Checking final",
  RECOVERY_BLOCKED: "Result unavailable",
};

export function pendingResultLabel(fixture: Fixture): string | undefined {
  if (["SUSPENDED", "INTERRUPTED", "POSTPONED", "CANCELLED", "ABANDONED", "AWARDED"].includes(fixture.status)) return;
  if (fixture.status === "FINISHED" && fixture.home_score !== null && fixture.away_score !== null) return;
  return pendingResultLabels[fixture.lifecycle_state];
}

function validProbability(value: number) {
  return Number.isFinite(value) && value >= 0 && value <= 1;
}

function matchesProbability(fixture: Fixture, { minimumProbability, outcome }: FixtureFilters) {
  if (minimumProbability === null) return true;
  if (!fixture.forecast || fixture.forecast_availability !== "FORECAST_AVAILABLE") return false;
  const probabilities = fixture.forecast.probabilities;
  const values = outcome === "either" ? [probabilities.home, probabilities.away] : [probabilities[outcome]];
  // Compare published values directly; display rounding must not change inclusion.
  return values.every(validProbability) && Math.max(...values) >= minimumProbability / 100;
}

function validScore(score: number | null): score is number {
  return score !== null && Number.isSafeInteger(score) && score >= 0;
}

function matchesResult(fixture: Fixture, result: MatchResult) {
  if (result === "ALL") return true;
  if (fixture.status !== "FINISHED" || fixture.result_score_basis !== "REGULATION_90") return false;
  const { home_score: home, away_score: away } = fixture;
  if (!validScore(home) || !validScore(away)) return false;
  if (result === "HOME_WON") return home > away;
  if (result === "AWAY_WON") return away > home;
  return home === away;
}
