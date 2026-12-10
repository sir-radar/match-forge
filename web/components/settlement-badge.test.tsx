import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SettlementBadge, type SettlementState } from "@/components/settlement-badge";

describe("SettlementBadge", () => {
  it.each<[SettlementState, string, string]>([
    ["WON", "WON", "emerald"],
    ["LOST", "LOST", "rose"],
    ["PENDING", "PENDING", "amber"],
    ["VOID", "VOID", "slate"],
  ])("renders %s with %s label and %s semantic styling", (state, label, colorToken) => {
    const { container } = render(<SettlementBadge state={state} />);
    const badge = container.querySelector(`[data-settlement="${state}"]`);
    expect(badge).not.toBeNull();
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(badge?.className).toContain(colorToken);
  });
});
