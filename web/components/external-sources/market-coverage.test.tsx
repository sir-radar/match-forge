import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MarketCoverageView, type MarketCoverageReport } from "./market-coverage";

describe("MarketCoverageView", () => {
  it("renders coverage rates, provider rows, unknown alias drilldowns, and blockers", () => {
    const report: MarketCoverageReport = {
      total_predictions: 100,
      recognized_count: 95,
      resolved_count: 80,
      unsupported_count: 5,
      unknown_alias_count: 1,
      recognition_rate: 0.95,
      resolution_rate: 0.8,
      providers: [
        {
          source_code: "r2bet",
          total: 100,
          recognized: 95,
          resolved: 80,
          unsupported: 5,
          awaiting_data: 10,
          recognition_rate: 0.95,
          resolution_rate: 0.8,
          distinct_market_count: 6,
        },
      ],
      unknown_aliases: [
        {
          source_code: "r2bet",
          raw_label: "Exotic Pick",
          occurrences: 5,
          sample_prediction_ids: ["pred-1"],
        },
      ],
      blockers: { HALF_TIME_SCORE_UNAVAILABLE: 10 },
      recovery_progress: [{ basis: "AUTO_TAXONOMY", count: 12 }],
    };

    render(<MarketCoverageView report={report} />);
    expect(screen.getAllByText("95.0%").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("80.0%")).toBeTruthy();
    expect(screen.getByText("Exotic Pick")).toBeTruthy();
    expect(screen.getByText("HALF_TIME_SCORE_UNAVAILABLE")).toBeTruthy();
    expect(screen.getByText("AUTO_TAXONOMY")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Inspect predictions" }).getAttribute("href")).toContain(
      "market=UNMAPPED",
    );
  });
});
