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
    classes:
      "border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:border-[#4edea3]/40 dark:bg-emerald-950/40 dark:text-[#4edea3]",
  },
  LOST: {
    label: "LOST",
    icon: "✕",
    classes:
      "border-rose-500/40 bg-rose-500/15 text-rose-700 dark:border-[#ffb4ab]/40 dark:bg-rose-950/40 dark:text-[#ffb4ab]",
  },
  PENDING: {
    label: "PENDING",
    icon: "◷",
    classes:
      "border-amber-500/40 bg-amber-500/15 text-amber-800 dark:border-amber-400/40 dark:bg-amber-950/30 dark:text-amber-300",
  },
  VOID: {
    label: "VOID",
    icon: "—",
    classes:
      "border-slate-400/40 bg-slate-500/15 text-slate-700 dark:border-[#86948a]/40 dark:bg-[#262a34] dark:text-[#bbcabf]",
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
