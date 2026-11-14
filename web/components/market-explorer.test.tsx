import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ForecastReading, MarketExplorer } from "@/components/market-explorer";
import { formatBounds, parseInterpretationResponse, withTeams } from "@/lib/interpretation";
import record from "@/lib/fixtures/forecast-interpretation-v1.json";

const teams = { home: "Arsenal", away: "Chelsea" };
const response = parseInterpretationResponse({ fixture_id: record.fixture_id, forecast_id: record.forecast_id, status: "AVAILABLE", interpretation: record });
const interpretation = response.interpretation!;

describe("interpretation contract", () => {
  it("parses the record produced by the Python generator", () => {
    expect(interpretation.markets.length).toBeGreaterThan(50);
    expect(interpretation.claims.every((claim) => claim.text.length > 0)).toBe(true);
  });

  it("rejects an available status without a record and a mismatched identity", () => {
    expect(() => parseInterpretationResponse({ fixture_id: "a", forecast_id: "b", status: "AVAILABLE", interpretation: null })).toThrow();
    expect(() => parseInterpretationResponse({ fixture_id: "other", forecast_id: record.forecast_id, status: "AVAILABLE", interpretation: record })).toThrow();
    expect(parseInterpretationResponse({ fixture_id: "a", forecast_id: "b", status: "PENDING", interpretation: null }).status).toBe("PENDING");
  });

  it("rejects probabilities outside [0, 1] and inverted bounds", () => {
    const broken = structuredClone(record);
    broken.markets[0].selections[0].bounds = { lower: 0.6, upper: 0.4 };
    expect(() => parseInterpretationResponse({ fixture_id: record.fixture_id, forecast_id: record.forecast_id, status: "AVAILABLE", interpretation: broken })).toThrow();
  });

  it("only substitutes team names and shows ranges when a selection is not exact", () => {
    expect(withTeams("{home} or {away}", "A", "B")).toBe("A or B");
    expect(formatBounds({ lower: 0.123, upper: 0.123 })).toBe("12.3%");
    expect(formatBounds({ lower: 0.12, upper: 0.125 })).toBe("12.0%–12.5%");
  });
});

describe("ForecastReading", () => {
  it("renders backend statements with team names and their evidence basis", () => {
    render(<ForecastReading interpretation={interpretation} teams={teams} />);
    expect(screen.getByText("The most likely single result is a win for Arsenal at 62.0%. That is more than half of the forecast's probability.")).toBeInTheDocument();
    expect(screen.getAllByText("Model input").length).toBeGreaterThan(0);
    expect(screen.getByText(/does not use head-to-head results/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\{home\}|\{away\}/);
  });
});

describe("MarketExplorer", () => {
  it("separates probability ranking from betting value and reliability", () => {
    render(<MarketExplorer interpretation={interpretation} teams={teams} />);
    expect(screen.getByText(/not a ranking by betting value, return or historical reliability/)).toBeInTheDocument();
    const ranked = within(screen.getByRole("region", { name: "Most probable supported outcomes" })).getAllByRole("listitem");
    expect(ranked.length).toBeGreaterThan(0);
    expect(ranked.length).toBeLessThanOrEqual(12);
  });

  it("filters by family and finds markets by bookmaker aliases", () => {
    render(<MarketExplorer interpretation={interpretation} teams={teams} />);
    fireEvent.click(screen.getByRole("button", { name: "Combined" }));
    expect(screen.getByRole("button", { name: "Combined" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("region", { name: "Double chance" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "All markets" }));
    fireEvent.change(screen.getByRole("searchbox", { name: "Search markets" }), { target: { value: "GG/NG" } });
    expect(screen.getByRole("region", { name: "Both teams to score" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Correct score" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search markets" }), { target: { value: "no such market" } });
    expect(screen.getByText(/No supported market matches these filters/)).toBeInTheDocument();
  });

  it("switches goal lines and teams without recomputing anything", () => {
    render(<MarketExplorer interpretation={interpretation} teams={teams} />);
    expect(screen.getByRole("region", { name: "Total goals 2.5" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Total goals 3.5" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Goal line" }), { target: { value: "3.5" } });
    expect(screen.getByRole("region", { name: "Total goals 3.5" })).toBeInTheDocument();
    const stored = interpretation.markets.find((market) => market.label === "Total goals 3.5")!.selections[0];
    expect(within(screen.getByRole("region", { name: "Total goals 3.5" })).getByText(formatBounds(stored.bounds))).toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Team" }), { target: { value: "AWAY" } });
    expect(screen.queryByRole("region", { name: "Arsenal clean sheet" })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Chelsea clean sheet" })).toBeInTheDocument();
  });

  it("shows stake-return and split outcomes for handicap selections", () => {
    render(<MarketExplorer interpretation={interpretation} teams={teams} />);
    fireEvent.change(screen.getByRole("combobox", { name: "Asian handicap (Arsenal)" }), { target: { value: "-0.25" } });
    const card = screen.getByRole("region", { name: "Asian handicap -0.25 / +0.25" });
    expect(within(card).getAllByText(/Half loses|Half wins/).length).toBeGreaterThan(0);
    const dnb = screen.getByRole("region", { name: "Draw no bet" });
    expect(within(dnb).getAllByText(/Stake returned/).length).toBe(2);
  });

  it("applies the probability threshold to the ranking", () => {
    render(<MarketExplorer interpretation={interpretation} teams={teams} />);
    const slider = screen.getByRole("slider", { name: "Minimum market probability" });
    slider.focus();
    fireEvent.keyDown(slider, { key: "End" });
    expect(screen.getByText("Minimum probability: 95%")).toBeInTheDocument();
    const region = screen.getByRole("region", { name: "Most probable supported outcomes" });
    for (const item of within(region).queryAllByRole("listitem")) expect(parseFloat(item.textContent!.split(/\s/).pop()!)).toBeGreaterThanOrEqual(95);
  });

  it("compares selected outcomes side by side", () => {
    render(<MarketExplorer interpretation={interpretation} teams={teams} />);
    const card = screen.getByRole("region", { name: "Double chance" });
    within(card).getAllByRole("checkbox", { name: "Compare" }).slice(0, 2).forEach((box) => fireEvent.click(box));
    const table = screen.getByRole("region", { name: "Side-by-side comparison" });
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    fireEvent.click(within(table).getByRole("button", { name: "Clear" }));
    expect(screen.queryByRole("region", { name: "Side-by-side comparison" })).not.toBeInTheDocument();
  });

  it("explains unavailable families without showing a probability", () => {
    render(<MarketExplorer interpretation={interpretation} teams={teams} />);
    fireEvent.click(screen.getByRole("button", { name: "Not available" }));
    const region = screen.getByRole("region", { name: "Markets MatchForge cannot estimate yet" });
    expect(within(region).getByText(/Corner predictions are not yet available/)).toBeInTheDocument();
    expect(within(region).queryByText(/%/)).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Most probable supported outcomes" })).not.toBeInTheDocument();
  });
});
