import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { RecentForm } from "@/components/recent-form";
import { IconActionButton } from "@/components/icon-action-button";
import type { FormMatch } from "@/lib/contracts";

afterEach(cleanup);

const fullStatsMatch: FormMatch = {
  kickoff_at: "2026-12-01T19:45:00Z",
  opponent: "Chelsea",
  venue: "HOME",
  goals_for: 2,
  goals_against: 1,
  result: "W",
  fixture_id: "00000000-0000-0000-0000-000000000011",
  ht_home_goals: 1,
  ht_away_goals: 0,
  ht_home_corners: 4,
  ht_away_corners: 2,
  ft_home_corners: 7,
  ft_away_corners: 5,
  home_yellow_cards: 2,
  away_yellow_cards: 3,
  home_red_cards: 0,
  away_red_cards: 1,
};

const sparseAwayMatch: FormMatch = {
  kickoff_at: "2026-11-24T15:00:00Z",
  opponent: "Liverpool",
  venue: "AWAY",
  goals_for: 1,
  goals_against: 3,
  result: "L",
  fixture_id: "00000000-0000-0000-0000-000000000012",
};

describe("RecentForm", () => {
  it("renders scorelines with H/A badges and W/D/L result classes", () => {
    render(<RecentForm name="Arsenal" values={[fullStatsMatch, sparseAwayMatch]} />);
    const homeTile = screen.getByRole("button", { name: /W 2–1 \(H\) vs Chelsea/ });
    expect(homeTile).toHaveAttribute("data-result", "W");
    expect(homeTile).toHaveAttribute("data-venue", "H");
    expect(homeTile).toHaveTextContent("H");
    expect(homeTile).toHaveTextContent("2–1");

    const awayTile = screen.getByRole("button", { name: /L 3–1 \(A\) at Liverpool/ });
    expect(awayTile).toHaveAttribute("data-result", "L");
    expect(awayTile).toHaveAttribute("data-venue", "A");
    expect(awayTile).toHaveTextContent("A");
    expect(awayTile).toHaveTextContent("3–1");
  });

  it("shows full HT, corner, and card details on hover and hides on mouseleave", () => {
    render(<RecentForm name="Arsenal" values={[fullStatsMatch]} />);
    const tile = screen.getByRole("button", { name: /W 2–1 \(H\) vs Chelsea/ });
    fireEvent.mouseEnter(tile.parentElement!);
    const dialog = screen.getByRole("dialog", { name: "Match details: Arsenal vs Chelsea" });
    expect(dialog).toHaveTextContent("01 Dec 2026");
    expect(dialog).toHaveTextContent("FT Score2–1");
    expect(dialog).toHaveTextContent("HT Score1–0");
    expect(dialog).toHaveTextContent("HT Corners4–2");
    expect(dialog).toHaveTextContent("FT Corners7–5");
    expect(dialog).toHaveTextContent("Total Corners12");
    expect(dialog).toHaveTextContent("Yellow Cards2–3");
    expect(dialog).toHaveTextContent("Red Cards0–1");

    fireEvent.mouseLeave(tile.parentElement!);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("gracefully displays '—' for missing stats and supports focus, touch click, and Escape", () => {
    render(<RecentForm name="Arsenal" values={[sparseAwayMatch]} />);
    const tile = screen.getByRole("button", { name: /L 3–1 \(A\) at Liverpool/ });

    // Keyboard focus opens popover
    fireEvent.focus(tile);
    const dialog = screen.getByRole("dialog", { name: "Match details: Liverpool vs Arsenal" });
    expect(dialog).toHaveTextContent("HT Score—");
    expect(dialog).toHaveTextContent("HT Corners—");
    expect(dialog).toHaveTextContent("FT Corners—");
    expect(dialog).toHaveTextContent("Total Corners—");
    expect(dialog).toHaveTextContent("Yellow Cards—");
    expect(dialog).toHaveTextContent("Red Cards—");

    // Escape closes popover
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    // Touch click toggles popover open and closed
    fireEvent.click(tile);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    fireEvent.click(tile);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("IconActionButton", () => {
  it("renders icon-only button with tooltip, aria-label, and prevents clicks while busy", () => {
    const onClick = vi.fn();
    const { rerender } = render(
      <IconActionButton
        icon="verified"
        label="Settle High-Probability Predictions"
        tooltip="Settle High-Probability Predictions"
        onClick={onClick}
      />,
    );
    const button = screen.getByRole("button", { name: "Settle High-Probability Predictions" });
    expect(button.textContent).toBe("");
    expect(button).toHaveAttribute("data-tooltip", "Settle High-Probability Predictions");
    expect(button).toHaveAttribute("title", "Settle High-Probability Predictions");
    fireEvent.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);

    rerender(
      <IconActionButton
        icon="refresh"
        label="Settle High-Probability Predictions"
        spinning
        busy
        onClick={onClick}
      />,
    );
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("aria-busy", "true");
    fireEvent.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);
  });
});
