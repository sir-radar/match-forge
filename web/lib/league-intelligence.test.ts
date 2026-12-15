import { describe, expect, it } from "vitest";
import {
  computeBrierSkill,
  deriveIntelligenceFromPerformance,
  filterIntelligenceLeagues,
  formatBrier,
  formatPercent,
  formatPercentWithSample,
  formatSkill,
  sortIntelligenceLeagues,
} from "@/lib/league-intelligence";
import type { Competition, Performance } from "@/lib/contracts";

const comp: Competition = {
  id: "comp-1",
  name: "Premier League",
  country: "England",
  continent: "Europe",
  division: 1,
  type: "LEAGUE",
  season: "2026/27",
  availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: true },
  availability_status: "FORECAST_AVAILABLE",
  sources: {},
};

const strongPerf: Performance = {
  analytics_policy_version: "pre-match-revisions-v2",
  analytics_horizon: "LATEST",
  competition_id: "comp-1",
  league: "Premier League",
  country: "England",
  continent: "Europe",
  rating: "STRONG",
  forecasts: 120,
  outcome_hit_rate: 0.55,
  brier: 0.54,
  log_loss: 0.90,
  baseline_brier: 0.62,
  baseline_log_loss: 1.01,
  exact_score_rate: 0.12,
  top_three_score_rate: 0.32,
  top_five_score_rate: 0.46,
  total_goals_hit_rate: 0.58,
  btts_hit_rate: 0.56,
  latest_fifty_brier: 0.51,
  latest_fifty_log_loss: 0.87,
  latest_fifty_baseline_brier: 0.61,
  latest_fifty_baseline_log_loss: 1.00,
};

describe("league-intelligence helpers", () => {
  it("handles null and zero-denominator values safely without substituting zeros", () => {
    expect(formatPercent(null)).toBe("—");
    expect(formatPercentWithSample(0.5, 0)).toBe("—");
    expect(formatPercentWithSample(0.55, 120)).toBe("55.0% (n=120)");
    expect(formatBrier(null)).toBe("—");
    expect(formatSkill(null)).toBe("—");
    expect(computeBrierSkill(0.5, 0)).toBeNull();
    expect(computeBrierSkill(0.5, null)).toBeNull();
    expect(computeBrierSkill(0.54, 0.60)).toBeCloseTo(0.1, 6);
  });

  it("excludes small-sample leagues (<50) from fallback prediction rankings", () => {
    const smallSample: Performance = {
      ...strongPerf,
      competition_id: "comp-small",
      league: "Small Sample League",
      rating: "UNRATED",
      forecasts: 18,
      brier: 0.30,
    };
    const intel = deriveIntelligenceFromPerformance([strongPerf, smallSample], [comp]);
    expect(intel.rankings.prediction_performance).toHaveLength(1);
    expect(intel.rankings.prediction_performance[0].competition_id).toBe("comp-1");
    expect(intel.summary.total_settled_predictions).toBe(138);
    expect(intel.unavailable_metrics.length).toBeGreaterThanOrEqual(2);
  });

  it("filters and sorts leagues accurately", () => {
    const intel = deriveIntelligenceFromPerformance(
      [
        strongPerf,
        {
          ...strongPerf,
          competition_id: "comp-2",
          league: "Segunda Division",
          country: "Spain",
          rating: "WATCH",
          forecasts: 60,
          brier: 0.64,
          baseline_brier: 0.62,
          latest_fifty_brier: 0.67,
        },
      ],
      [comp],
    );

    const spain = filterIntelligenceLeagues(intel.leagues, {
      search: "spain",
      quickFilter: "all",
      continent: "",
      country: "",
      rating: "",
      minForecasts: 0,
    });
    expect(spain).toHaveLength(1);
    expect(spain[0].competition_id).toBe("comp-2");

    const improving = filterIntelligenceLeagues(intel.leagues, {
      search: "",
      quickFilter: "improving",
      continent: "",
      country: "",
      rating: "",
      minForecasts: 0,
    });
    expect(improving).toHaveLength(1);
    expect(improving[0].competition_id).toBe("comp-1");

    const sorted = sortIntelligenceLeagues(intel.leagues, "forecasts");
    expect(sorted[0].forecasts).toBe(120);
  });
});
