"use client";

import type { ExecutiveSummary } from "@/lib/contracts";
import { formatPercent, formatSkill, type QuickFilter, type RankingPerspective } from "@/lib/league-intelligence";

type ExecutiveKpisProps = {
  summary: ExecutiveSummary;
  onSelectLeague: (competitionId: string) => void;
  onApplyQuickFilter: (filter: QuickFilter) => void;
  onSelectPerspective: (perspective: RankingPerspective) => void;
};

export function ExecutiveKpis({
  summary,
  onSelectLeague,
  onApplyQuickFilter,
  onSelectPerspective,
}: ExecutiveKpisProps) {
  const best = summary.best_performing_league;
  const strongest = summary.strongest_market;

  return (
    <section aria-label="Executive performance summary" className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
      <button
        type="button"
        onClick={() => onApplyQuickFilter("all")}
        className="group flex flex-col justify-between rounded-xs border border-[var(--high)] bg-[var(--low)] p-3 text-left transition-colors hover:border-[var(--secondary)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
      >
        <span className="font-mono text-[10px] tracking-wider text-[var(--outline)] uppercase">Leagues analysed</span>
        <strong className="mt-1.5 font-mono text-2xl font-bold text-[var(--ink)] tabular-nums">{summary.total_leagues}</strong>
        <span className="mt-1 font-mono text-[10px] text-[var(--muted)] tabular-nums">
          {summary.qualified_composite_leagues !== undefined
            ? `${summary.qualified_composite_leagues} qualified · ${summary.provisional_composite_leagues ?? 0} provisional`
            : `${summary.rated_leagues} rated · ${summary.unrated_leagues} unrated`}
        </span>
      </button>

      <button
        type="button"
        onClick={() => onSelectPerspective("coverage")}
        className="group flex flex-col justify-between rounded-xs border border-[var(--high)] bg-[var(--low)] p-3 text-left transition-colors hover:border-[var(--secondary)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
      >
        <span className="font-mono text-[10px] tracking-wider text-[var(--outline)] uppercase">Settled fixtures</span>
        <strong className="mt-1.5 font-mono text-2xl font-bold text-[var(--secondary)] tabular-nums">
          {summary.total_settled_predictions.toLocaleString()}
        </strong>
        <span className="mt-1 font-mono text-[10px] text-[var(--muted)] tabular-nums">
          {summary.total_settled_hp_fixtures !== undefined
            ? `1X2 · ${summary.total_settled_hp_fixtures.toLocaleString()} HP`
            : "Verified pre-kickoff"}
        </span>
      </button>

      <button
        type="button"
        onClick={() => onSelectPerspective("prediction")}
        className="group flex flex-col justify-between rounded-xs border border-[var(--high)] bg-[var(--low)] p-3 text-left transition-colors hover:border-[var(--secondary)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
      >
        <span className="font-mono text-[10px] tracking-wider text-[var(--outline)] uppercase">
          {summary.overall_composite_score !== undefined && summary.overall_composite_score !== null
            ? "Overall Composite LPS"
            : "Overall 1X2 accuracy"}
        </span>
        <strong className="mt-1.5 font-mono text-2xl font-bold text-[var(--primary)] tabular-nums">
          {formatPercent(summary.overall_composite_score ?? summary.overall_hit_rate)}
        </strong>
        <span className="mt-1 font-mono text-[10px] text-[var(--muted)] tabular-nums">
          {summary.overall_composite_score !== undefined && summary.overall_composite_score !== null
            ? `1X2 ${formatPercent(summary.overall_team_result_prior ?? summary.overall_hit_rate)} · HP ${formatPercent(summary.overall_hp_performance ?? null)}`
            : `Brier skill ${formatSkill(summary.overall_brier_skill)}`}
        </span>
      </button>

      <button
        type="button"
        disabled={!best}
        onClick={() => best && onSelectLeague(best.competition_id)}
        className="group flex flex-col justify-between rounded-xs border border-[var(--high)] bg-[var(--low)] p-3 text-left transition-colors hover:border-[var(--primary)] disabled:cursor-default disabled:opacity-70 focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
      >
        <span className="font-mono text-[10px] tracking-wider text-[var(--outline)] uppercase">Best-performing league</span>
        <strong className="mt-1.5 truncate font-sans text-sm font-semibold text-[var(--ink)] group-hover:text-[var(--primary)]">
          {best ? best.league : "Insufficient sample"}
        </strong>
        <span className="mt-1 font-mono text-[10px] text-[var(--primary)] tabular-nums">
          {best
            ? best.metric_label === "Composite score"
              ? `${formatPercent(best.metric_value)} LPS · n≥${best.sample_size}`
              : `${formatSkill(best.metric_value)} skill · n=${best.sample_size}`
            : "Requires 20+ settled (1X2 & HP)"}
        </span>
      </button>

      <div className="flex flex-col justify-between rounded-xs border border-[var(--high)] bg-[var(--low)] p-3 text-left">
        <span className="font-mono text-[10px] tracking-wider text-[var(--outline)] uppercase">Strongest market</span>
        <strong className="mt-1.5 truncate font-sans text-sm font-semibold text-[var(--ink)]">
          {strongest ? strongest.label : "Unavailable"}
        </strong>
        <span className="mt-1 font-mono text-[10px] text-[var(--secondary)] tabular-nums">
          {strongest ? `${formatPercent(strongest.hit_rate)} · n=${strongest.sample_size}` : "No settled market sample"}
        </span>
      </div>

      <button
        type="button"
        onClick={() => onApplyQuickFilter(summary.attention_leagues > 0 ? "attention" : "improving")}
        className="group flex flex-col justify-between rounded-xs border border-[var(--high)] bg-[var(--low)] p-3 text-left transition-colors hover:border-[var(--warning)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
      >
        <span className="font-mono text-[10px] tracking-wider text-[var(--outline)] uppercase">Momentum &amp; attention</span>
        <strong className="mt-1.5 font-mono text-xl font-bold text-[var(--ink)] tabular-nums">
          <span className="text-[var(--primary)]">{summary.improving_leagues}↑</span>
          {" / "}
          <span className={summary.attention_leagues > 0 ? "text-[var(--warning)]" : "text-[var(--muted)]"}>
            {summary.attention_leagues} flag
          </span>
        </strong>
        <span className="mt-1 font-mono text-[10px] text-[var(--muted)] tabular-nums">
          {summary.declining_leagues} declining · {summary.stale_leagues} stale
        </span>
      </button>
    </section>
  );
}
