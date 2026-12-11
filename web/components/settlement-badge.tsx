"use client";

import type { ExternalPrediction } from "@/lib/contracts";

export type SettlementState = ExternalPrediction["settlement_state"];

const SETTLEMENT_META: Record<
  SettlementState,
  { label: string; icon: string; classes: string }
> = {
  WON: {
    label: "WON",
    icon: "✓",
    classes: "border-mf-primary/40 bg-emerald-950/40 text-mf-primary",
  },
  LOST: {
    label: "LOST",
    icon: "✕",
    classes: "border-mf-error/40 bg-rose-950/40 text-mf-error",
  },
  PENDING: {
    label: "PENDING",
    icon: "◷",
    classes: "border-amber-400/40 bg-amber-950/30 text-amber-300",
  },
  VOID: {
    label: "VOID",
    icon: "—",
    classes: "border-slate-500/40 bg-slate-900/70 text-slate-200",
  },
};

export function SettlementBadge({
  state,
  title,
}: {
  state: SettlementState;
  title?: string;
}) {
  const meta = SETTLEMENT_META[state] ?? SETTLEMENT_META.PENDING;
  return (
    <span
      data-settlement={state}
      title={title}
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2.5 py-0.5 font-mono text-mf-9 font-semibold uppercase tracking-wide tabular-nums ${meta.classes}`}
    >
      <span aria-hidden="true">{meta.icon}</span>
      <span>{meta.label}</span>
    </span>
  );
}
