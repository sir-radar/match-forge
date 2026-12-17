"use client";

import type { Fixture, HighProbabilityMarketOutcome } from "@/lib/contracts";

export function isFinalSettlementStatus(status: Fixture["status"] | undefined): boolean {
  return (
    status === "FINISHED" ||
    status === "CANCELLED" ||
    status === "ABANDONED" ||
    status === "AWARDED"
  );
}

export function marketOutcomeCardClasses(
  outcome: HighProbabilityMarketOutcome | null | undefined,
  fixtureStatus: Fixture["status"] | undefined,
  neutralClasses: string,
): string {
  if (!isFinalSettlementStatus(fixtureStatus) || !outcome || outcome === "VOID" || outcome === "PENDING") {
    return neutralClasses;
  }
  if (outcome === "WON") {
    return "border-mf-primary/40 bg-emerald-950/35";
  }
  return "border-mf-error/40 bg-rose-950/35";
}

export function MarketOutcomeBadge({
  outcome,
  fixtureStatus,
}: {
  outcome: HighProbabilityMarketOutcome | null | undefined;
  fixtureStatus: Fixture["status"] | undefined;
}) {
  if (!isFinalSettlementStatus(fixtureStatus)) return null;
  if (outcome === "WON") {
    return (
      <span
        data-testid="market-outcome-badge"
        data-outcome="WON"
        className="rounded border border-mf-primary/40 bg-emerald-950/60 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-emerald-300"
      >
        PASS
      </span>
    );
  }
  if (outcome === "LOST") {
    return (
      <span
        data-testid="market-outcome-badge"
        data-outcome="LOST"
        className="rounded border border-mf-error/40 bg-rose-950/60 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-rose-300"
      >
        FAIL
      </span>
    );
  }
  if (outcome === "VOID") {
    return (
      <span
        data-testid="market-outcome-badge"
        data-outcome="VOID"
        className="rounded bg-mf-high px-1.5 py-0.5 font-mono text-[11px] text-mf-muted"
      >
        Void
      </span>
    );
  }
  return (
    <span
      data-testid="market-outcome-badge"
      data-outcome="PENDING"
      className="rounded bg-mf-high px-1.5 py-0.5 font-mono text-[11px] text-mf-muted"
    >
      Pending
    </span>
  );
}
