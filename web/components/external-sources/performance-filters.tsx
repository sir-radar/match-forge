"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useTransition, type ChangeEvent, type FormEvent } from "react";
import { Input } from "@/components/ui/input";

const select = "h-9 rounded-sm border border-mf-highest bg-mf-lowest px-2";

// Market and competition apply as soon as they change; the URL stays the
// source of truth so the server renders the filtered result.
export function PerformanceRefinements({ market, competition, custom, from, to }: {
  market: string; competition: string; custom: boolean; from: string; to: string;
}) {
  const router = useRouter();
  const params = useSearchParams();
  const [pending, start] = useTransition();
  function apply(changes: Record<string, string>) {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value); else next.delete(key);
    }
    start(() => router.push(`?${next}`, { scroll: false }));
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    apply(Object.fromEntries(["competition", "from", "to"].map((key) => [key, String(fields.get(key) ?? "")])));
  }
  return <form className="flex flex-wrap items-end gap-3" onSubmit={submit} aria-busy={pending || undefined}>
    {custom && <>
      <label className="grid gap-1 text-sm">From<Input type="date" name="from" defaultValue={from} onChange={(event) => event.target.value && apply({ from: event.target.value })} /></label>
      <label className="grid gap-1 text-sm">To<Input type="date" name="to" defaultValue={to} onChange={(event) => event.target.value && apply({ to: event.target.value })} /></label>
    </>}
    <label className="grid gap-1 text-sm">Market<select className={select} name="market" defaultValue={market} onChange={(event: ChangeEvent<HTMLSelectElement>) => apply({ market: event.target.value })}>
      <option value="">All markets</option><option value="RESULT_1X2">1X2</option><option value="DOUBLE_CHANCE">Double chance</option>
      <option value="DRAW_NO_BET">Draw no bet</option><option value="TOTAL_GOALS">Total goals</option><option value="BTTS">Both teams to score</option>
      <option value="CORRECT_SCORE">Correct score</option><option value="WIN_EITHER_HALF">Win either half</option>
      <option value="HT_FT">HT/FT</option><option value="ASIAN_GOAL_HANDICAP">Asian handicap</option>
      <option value="CORNERS_TOTAL">Total corners</option><option value="CARDS_TOTAL">Total cards</option>
      <option value="UNMAPPED">Unsupported markets</option>
    </select></label>
    <label className="grid gap-1 text-sm">Competition<Input type="search" name="competition" defaultValue={competition} maxLength={120} placeholder="Any competition"
      onBlur={(event) => event.target.value !== competition && apply({ competition: event.target.value })} /></label>
    <button type="submit" className="sr-only">Apply</button>
    {pending && <span role="status" className="mf-muted text-sm">Updating…</span>}
  </form>;
}
