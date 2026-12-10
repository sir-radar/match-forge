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
    classes: "border-[#4edea3]/40 bg-emerald-950/40 text-[#4edea3]",
  },
  LOST: {
    label: "LOST",
    icon: "✕",
    classes: "border-[#ffb4ab]/40 bg-rose-950/40 text-[#ffb4ab]",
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
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wide tabular-nums ${meta.classes}`}
    >
      <span aria-hidden="true">{meta.icon}</span>
      <span>{meta.label}</span>
    </span>
  );
}
