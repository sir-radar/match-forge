import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { GoalScoringOutlookIndicator } from "@/components/goal-scoring-outlook-indicator";
import { FixtureExplorer } from "@/components/fixture-explorer";
import { parseFixtureGroups, type FixtureGoalScoringOutlook } from "@/lib/contracts";

function okJson(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  }));
}

const overOutlook: FixtureGoalScoringOutlook = {
  direction: "OVER_2_5",
  threshold_goals: 2.5,
  confidence_threshold: 0.6,
  over_2_5_probability: 0.72,
  under_2_5_probability: 0.28,
  over_3_5_probability: 0.49,
  under_3_5_probability: 0.51,
  expected_total_goals: 3.1,
  forecast_id: "fc-over-1",
};

const underOutlook: FixtureGoalScoringOutlook = {
  direction: "UNDER_2_5",
  threshold_goals: 2.5,
  confidence_threshold: 0.6,
  over_2_5_probability: 0.31,
  under_2_5_probability: 0.69,
  over_3_5_probability: 0.14,
  under_3_5_probability: 0.86,
  expected_total_goals: 2.0,
  forecast_id: "fc-under-1",
};

const neutralOutlook: FixtureGoalScoringOutlook = {
  direction: "NEUTRAL",
  threshold_goals: 2.5,
  confidence_threshold: 0.6,
  over_2_5_probability: 0.54,
  under_2_5_probability: 0.46,
  over_3_5_probability: 0.31,
  under_3_5_probability: 0.69,
  expected_total_goals: 2.6,
  forecast_id: "fc-neutral-1",
  unavailable_reason: "INSUFFICIENT_EDGE",
};

const unavailableOutlook: FixtureGoalScoringOutlook = {
  direction: "NEUTRAL",
  threshold_goals: 2.5,
  confidence_threshold: 0.6,
  unavailable_reason: "NO_FORECAST",
};

const competition = {
  id: "comp-1",
  name: "Premier League",
  country: "England",
  continent: "Europe",
  division: 1,
  type: "LEAGUE",
  season: "2026-27",
  availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: true, team_stats: true },
  availability_status: "AVAILABLE",
  sources: {},
};

const fixtureWithBothIndicators = {
  id: "fixture-both-1",
  kickoff_at: "2026-12-19T15:00:00Z",
  status: "SCHEDULED",
  home: { id: "team-h", name: "Arsenal", crest_url: null },
  away: { id: "team-a", name: "Liverpool", crest_url: null },
  home_score: null,
  away_score: null,
  result_score_basis: "NONE",
  venue: null,
  round: "17",
  forecast_availability: "FORECAST_AVAILABLE",
  forecast: {
    id: "fc-over-1",
    expected_home_goals: 1.8,
    expected_away_goals: 1.3,
    probabilities: {
      home: 0.48,
      draw: 0.24,
      away: 0.28,
      total_over_2_5: 0.72,
      total_under_2_5: 0.28,
      total_under_3_5: 0.51,
    },
  },
  goal_scorers: [],
  rivalry: null,
  high_probability_markets: { qualifying_count: 2, policy_version: 1 },
  goal_scoring_outlook: overOutlook,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("GoalScoringOutlookIndicator", () => {
  it("renders green upward arrow and rolling football for OVER_2_5", () => {
    render(<GoalScoringOutlookIndicator outlook={overOutlook} />);
    const indicator = screen.getByTestId("goal-scoring-outlook-indicator");
    const arrow = screen.getByTestId("goal-scoring-outlook-arrow");
    const ball = screen.getByTestId("goal-scoring-outlook-ball");

    expect(indicator.getAttribute("data-outlook-direction")).toBe("OVER_2_5");
    expect(indicator.className).toContain("is-over");
    expect(arrow.getAttribute("data-direction")).toBe("up");
    expect(ball.getAttribute("data-rolling")).toBe("true");
    expect(ball.getAttribute("class")).toContain("is-rolling");
    expect(screen.queryByTestId("goal-scoring-outlook-tooltip")).toBeNull();
  });

  it("renders red downward arrow and rolling football for UNDER_2_5", () => {
    render(<GoalScoringOutlookIndicator outlook={underOutlook} />);
    const indicator = screen.getByTestId("goal-scoring-outlook-indicator");
    const arrow = screen.getByTestId("goal-scoring-outlook-arrow");
    const ball = screen.getByTestId("goal-scoring-outlook-ball");

    expect(indicator.getAttribute("data-outlook-direction")).toBe("UNDER_2_5");
    expect(indicator.className).toContain("is-under");
    expect(arrow.getAttribute("data-direction")).toBe("down");
    expect(ball.getAttribute("data-rolling")).toBe("true");
    expect(ball.getAttribute("class")).toContain("is-rolling");
  });

  it("renders neutral grey static football with no directional arrow for NEUTRAL", () => {
    render(<GoalScoringOutlookIndicator outlook={neutralOutlook} />);
    const indicator = screen.getByTestId("goal-scoring-outlook-indicator");
    const ball = screen.getByTestId("goal-scoring-outlook-ball");

    expect(indicator.getAttribute("data-outlook-direction")).toBe("NEUTRAL");
    expect(indicator.className).toContain("is-neutral");
    expect(screen.queryByTestId("goal-scoring-outlook-arrow")).toBeNull();
    expect(ball.getAttribute("data-rolling")).toBe("false");
    expect(ball.getAttribute("class")).not.toContain("is-rolling");
  });

  it("shows exact tooltip metrics on hover, focus, and click and closes on Escape", () => {
    render(<GoalScoringOutlookIndicator outlook={overOutlook} />);
    const indicator = screen.getByTestId("goal-scoring-outlook-indicator");

    fireEvent.mouseEnter(indicator);
    const tooltip = screen.getByTestId("goal-scoring-outlook-tooltip");
    expect(tooltip.textContent).toContain("Goal-scoring outlook: High");
    expect(tooltip.textContent).toContain("Over 2.5 probability");
    expect(tooltip.textContent).toContain("72%");
    expect(tooltip.textContent).toContain("Under 2.5 probability");
    expect(tooltip.textContent).toContain("28%");
    expect(tooltip.textContent).toContain("Over 3.5 probability");
    expect(tooltip.textContent).toContain("49%");
    expect(tooltip.textContent).toContain("Expected total goals");
    expect(tooltip.textContent).toContain("3.1");
    expect(tooltip.textContent).toContain("2.5-goal threshold");
    expect(tooltip.textContent).toContain("Over 3.5");

    fireEvent.keyDown(indicator, { key: "Escape" });
    expect(screen.queryByTestId("goal-scoring-outlook-tooltip")).toBeNull();

    fireEvent.focus(indicator);
    expect(screen.getByTestId("goal-scoring-outlook-tooltip")).toBeTruthy();

    fireEvent.blur(indicator);
    expect(screen.queryByTestId("goal-scoring-outlook-tooltip")).toBeNull();

    fireEvent.click(indicator);
    expect(screen.getByTestId("goal-scoring-outlook-tooltip")).toBeTruthy();
  });

  it("shows unavailable state message safely when probabilities are missing", () => {
    render(<GoalScoringOutlookIndicator outlook={unavailableOutlook} />);
    const indicator = screen.getByTestId("goal-scoring-outlook-indicator");
    fireEvent.click(indicator);
    const tooltip = screen.getByTestId("goal-scoring-outlook-tooltip");
    expect(tooltip.textContent).toContain("Goal-scoring outlook: Unavailable");
    expect(tooltip.textContent).toContain("Sufficient pre-match goal distribution data is unavailable");
    expect(screen.queryByTestId("goal-scoring-outlook-arrow")).toBeNull();
  });

  it("renders immediately after High-Probability Markets inside .away-team without toggling row expansion", async () => {
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/v1/competitions")) return okJson([]);
      if (url.includes("/v1/fixtures?")) {
        return okJson({ groups: [{ competition, fixtures: [fixtureWithBothIndicators] }], checkpoint: "v1;fixtures:2026-12-19=1" });
      }
      return okJson({});
    }));

    render(<FixtureExplorer initialDate="2026-12-19" />);
    const hp = await screen.findByTestId("high-probability-indicator");
    const outlook = screen.getByTestId("goal-scoring-outlook-indicator");
    const awayContainer = hp.closest(".away-team");
    expect(awayContainer).not.toBeNull();
    expect(outlook.closest(".away-team")).toBe(awayContainer);

    const children = Array.from(awayContainer!.children);
    const hpIdx = children.indexOf(hp);
    const outlookWrapIdx = children.indexOf(outlook.closest(".goal-outlook-wrap")!);
    expect(hpIdx).toBeGreaterThanOrEqual(0);
    expect(outlookWrapIdx).toBe(hpIdx + 1);

    // Clicking the outlook indicator opens its tooltip without expanding the fixture row.
    const summaryButton = hp.closest("button.fixture-summary")!;
    expect(summaryButton.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(outlook);
    expect(screen.getByTestId("goal-scoring-outlook-tooltip").textContent).toContain("72%");
    expect(summaryButton.getAttribute("aria-expanded")).toBe("false");
  });

  it("defines prefers-reduced-motion fallback disabling football rolling animation", () => {
    const css = readFileSync(resolve(process.cwd(), "app/globals.css"), "utf8");
    expect(css).toContain("@media(prefers-reduced-motion:reduce){.goal-outlook-ball.is-rolling{animation:none}}");
  });

  it("parses fixtures with and without goal_scoring_outlook for backward compatibility", () => {
    const legacyFixture: Record<string, unknown> = { ...fixtureWithBothIndicators };
    delete legacyFixture.goal_scoring_outlook;
    const [group] = parseFixtureGroups({
      groups: [{ competition, fixtures: [fixtureWithBothIndicators, legacyFixture] }],
    });
    expect(group.fixtures[0].goal_scoring_outlook?.direction).toBe("OVER_2_5");
    expect(group.fixtures[0].goal_scoring_outlook?.over_2_5_probability).toBe(0.72);
    expect(group.fixtures[1].goal_scoring_outlook).toBeUndefined();
  });
});
