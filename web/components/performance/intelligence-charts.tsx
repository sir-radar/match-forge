"use client";

import { useState } from "react";
import type {
  LeagueIntelligence,
  LeagueIntelligenceRow,
  MarketSummaryRow,
  PerformanceDistribution,
  PerformancePeriod,
} from "@/lib/contracts";
import { formatBrier, formatPercent, formatSkill } from "@/lib/league-intelligence";
import { formatCompetitionDisplayName } from "@/lib/competition-display";

type IntelligenceChartsProps = {
  intelligence: LeagueIntelligence;
  comparedIds: string[];
  onSelectLeague: (competitionId: string) => void;
};

export function IntelligenceCharts({ intelligence, comparedIds, onSelectLeague }: IntelligenceChartsProps) {
  const [barMetric, setBarMetric] = useState<"composite_score" | "hp_adjusted_rate" | "brier_skill" | "outcome_hit_rate">("composite_score");
  const [hoveredLeague, setHoveredLeague] = useState<string | null>(null);

  const hasComposite = intelligence.leagues.some((l) => l.composite?.status === "QUALIFIED" && l.composite.composite_score != null);
  const activeBarMetric = barMetric === "composite_score" && !hasComposite ? "brier_skill" : barMetric;

  const ratedLeagues = intelligence.leagues
    .filter((l) =>
      activeBarMetric === "composite_score"
        ? l.composite?.status === "QUALIFIED" && l.composite.composite_score != null
        : activeBarMetric === "hp_adjusted_rate"
          ? l.composite?.hp_adjusted_rate != null && l.composite.hp_fixtures >= 20
          : l.forecasts >= 50 && l.report_status === "READY",
    )
    .sort((a, b) => {
      switch (activeBarMetric) {
        case "composite_score":
          return (b.composite?.composite_score ?? -Infinity) - (a.composite?.composite_score ?? -Infinity);
        case "hp_adjusted_rate":
          return (b.composite?.hp_adjusted_rate ?? -Infinity) - (a.composite?.hp_adjusted_rate ?? -Infinity);
        case "brier_skill":
          return (b.brier_skill ?? -Infinity) - (a.brier_skill ?? -Infinity);
        default:
          return (b.outcome_hit_rate ?? -Infinity) - (a.outcome_hit_rate ?? -Infinity);
      }
    })
    .slice(0, 10);

  const comparedLeagues = intelligence.leagues.filter((l) => comparedIds.includes(l.competition_id)).slice(0, 4);
  const entertainmentLeagues = intelligence.rankings.entertainment.slice(0, 8).map((e) => e.league);
  const coverageLeagues = intelligence.rankings.data_coverage.slice(0, 8).map((e) => e.league);

  return (
    <section aria-labelledby="charts-heading" className="grid grid-cols-1 gap-3 xl:grid-cols-2">
      <h2 id="charts-heading" className="sr-only">Interactive league analytics visualisations</h2>

      {/* 1. League Performance Bar Chart */}
      <article className="rounded-xs border border-[var(--high)] bg-[var(--low)] p-4">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--high)] pb-2.5">
          <div>
            <span className="font-mono text-[10px] text-[var(--primary)] uppercase">Model Benchmark</span>
            <h3 className="text-sm font-semibold text-[var(--ink)]">League Prediction Performance</h3>
          </div>
          <div className="flex flex-wrap gap-1" role="group" aria-label="Bar chart metric">
            <button
              type="button"
              aria-pressed={activeBarMetric === "composite_score"}
              onClick={() => setBarMetric("composite_score")}
              className={`rounded-xs border px-2 py-1 font-mono text-[10px] ${
                activeBarMetric === "composite_score"
                  ? "border-[var(--primary)] bg-[var(--primary)] font-bold text-[#003824]"
                  : "border-[var(--highest)] bg-[var(--container)] text-[var(--muted)]"
              }`}
            >
              Composite LPS %
            </button>
            <button
              type="button"
              aria-pressed={activeBarMetric === "hp_adjusted_rate"}
              onClick={() => setBarMetric("hp_adjusted_rate")}
              className={`rounded-xs border px-2 py-1 font-mono text-[10px] ${
                activeBarMetric === "hp_adjusted_rate"
                  ? "border-[var(--primary)] bg-[var(--primary)] font-bold text-[#003824]"
                  : "border-[var(--highest)] bg-[var(--container)] text-[var(--muted)]"
              }`}
            >
              HP Markets %
            </button>
            <button
              type="button"
              aria-pressed={activeBarMetric === "brier_skill"}
              onClick={() => setBarMetric("brier_skill")}
              className={`rounded-xs border px-2 py-1 font-mono text-[10px] ${
                activeBarMetric === "brier_skill"
                  ? "border-[var(--primary)] bg-[var(--primary)] font-bold text-[#003824]"
                  : "border-[var(--highest)] bg-[var(--container)] text-[var(--muted)]"
              }`}
            >
              Brier Skill %
            </button>
            <button
              type="button"
              aria-pressed={activeBarMetric === "outcome_hit_rate"}
              onClick={() => setBarMetric("outcome_hit_rate")}
              className={`rounded-xs border px-2 py-1 font-mono text-[10px] ${
                activeBarMetric === "outcome_hit_rate"
                  ? "border-[var(--primary)] bg-[var(--primary)] font-bold text-[#003824]"
                  : "border-[var(--highest)] bg-[var(--container)] text-[var(--muted)]"
              }`}
            >
              1X2 Hit Rate %
            </button>
          </div>
        </header>

        {ratedLeagues.length === 0 ? (
          <ChartEmptyState message="No leagues have reached the minimum sample threshold for this metric yet." />
        ) : (
          <>
            <div className="mt-3 space-y-2">
              {ratedLeagues.map((league) => {
                const rawVal =
                  activeBarMetric === "composite_score"
                    ? (league.composite?.composite_score ?? null)
                    : activeBarMetric === "hp_adjusted_rate"
                      ? (league.composite?.hp_adjusted_rate ?? null)
                      : activeBarMetric === "brier_skill"
                        ? league.brier_skill
                        : league.outcome_hit_rate;
                const pct = rawVal !== null ? rawVal * 100 : 0;
                const width =
                  activeBarMetric === "brier_skill"
                    ? Math.max(4, Math.min(100, (pct + 10) * 2.5))
                    : Math.max(4, Math.min(100, pct));
                const positive = rawVal !== null && rawVal >= 0;
                const sampleCount =
                  activeBarMetric === "hp_adjusted_rate"
                    ? (league.composite?.hp_fixtures ?? 0)
                    : league.forecasts;
                return (
                  <button
                    key={league.competition_id}
                    type="button"
                    onMouseEnter={() => setHoveredLeague(league.competition_id)}
                    onFocus={() => setHoveredLeague(league.competition_id)}
                    onMouseLeave={() => setHoveredLeague(null)}
                    onClick={() => onSelectLeague(league.competition_id)}
                    className="block w-full rounded-xs p-1 text-left transition-colors hover:bg-[var(--container)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
                  >
                    <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                      <span className="truncate text-[var(--ink)]">
                        {formatCompetitionDisplayName(league.country, league.league)}
                      </span>
                      <span className="shrink-0 tabular-nums text-[var(--muted)]">
                        <strong className={positive ? "text-[var(--primary)]" : "text-[var(--error)]"}>
                          {activeBarMetric === "brier_skill" ? formatSkill(rawVal) : formatPercent(rawVal)}
                        </strong>{" "}
                        <span className="text-[10px] text-[var(--outline)]">(n={sampleCount})</span>
                      </span>
                    </div>
                    <div className="mt-1 h-2 w-full rounded-xs bg-[var(--lowest)]">
                      <div
                        className={`h-full rounded-xs ${positive ? "bg-[var(--primary)]" : "bg-[var(--error)]"}`}
                        style={{ width: `${width}%` }}
                      />
                    </div>
                    {hoveredLeague === league.competition_id && (
                      <p className="mt-0.5 font-mono text-[10px] text-[var(--secondary)]">
                        {league.composite?.composite_score != null
                          ? `LPS ${formatPercent(league.composite.composite_score)} · 1X2 ${formatPercent(league.composite.team_result_adjusted_rate)} · HP ${formatPercent(league.composite.hp_adjusted_rate)} · Click to inspect`
                          : `Brier ${formatBrier(league.brier)} vs baseline ${formatBrier(league.baseline_brier)} · Click to inspect`}
                      </p>
                    )}
                  </button>
                );
              })}
            </div>
            <ChartDataTable
              label="View league performance data table"
              headers={["League", "Forecasts", "Composite LPS", "HP Adj", "1X2 Hit Rate", "Brier Skill"]}
              rows={ratedLeagues.map((l) => [
                formatCompetitionDisplayName(l.country, l.league),
                String(l.forecasts),
                formatPercent(l.composite?.composite_score ?? null),
                formatPercent(l.composite?.hp_adjusted_rate ?? null),
                formatPercent(l.outcome_hit_rate),
                formatSkill(l.brier_skill),
              ])}
            />
          </>
        )}
      </article>

      {/* 2. Market Performance Chart */}
      <article className="rounded-xs border border-[var(--high)] bg-[var(--low)] p-4">
        <header className="border-b border-[var(--high)] pb-2.5">
          <span className="font-mono text-[10px] text-[var(--secondary)] uppercase">Market Breakdown</span>
          <h3 className="text-sm font-semibold text-[var(--ink)]">Accuracy Across Supported Markets</h3>
        </header>

        {intelligence.market_summary.length === 0 ? (
          <ChartEmptyState message="No settled market observations are available yet." />
        ) : (
          <>
            <div className="mt-3 space-y-2.5">
              {intelligence.market_summary.map((market: MarketSummaryRow) => {
                const width = market.hit_rate !== null ? Math.max(3, Math.min(100, market.hit_rate * 100)) : 0;
                return (
                  <div key={market.market_key}>
                    <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                      <span className="text-[var(--ink)]">
                        {market.label}{" "}
                        <span className="text-[9px] text-[var(--outline)] uppercase">[{market.category}]</span>
                      </span>
                      <span className="tabular-nums text-[var(--secondary)]">
                        {formatPercent(market.hit_rate)}{" "}
                        <span className="text-[10px] text-[var(--outline)]">(n={market.sample_size})</span>
                      </span>
                    </div>
                    <div className="mt-1 h-2 w-full rounded-xs bg-[var(--lowest)]">
                      <div className="h-full rounded-xs bg-[var(--secondary)]" style={{ width: `${width}%` }} />
                    </div>
                  </div>
                );
              })}
            </div>
            <p className="mt-3 rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-2 font-mono text-[10px] text-[var(--outline)]">
              ROI / Yield: Unavailable — MatchForge stores no bookmaker odds or stake records.
            </p>
            <ChartDataTable
              label="View market accuracy data table"
              headers={["Market", "Category", "Hit / Observed Rate", "Sample"]}
              rows={intelligence.market_summary.map((m) => [
                m.label,
                m.category,
                formatPercent(m.hit_rate),
                String(m.sample_size),
              ])}
            />
          </>
        )}
      </article>

      {/* 3. Entertainment Profile Chart */}
      <article className="rounded-xs border border-[var(--high)] bg-[var(--low)] p-4">
        <header className="border-b border-[var(--high)] pb-2.5">
          <span className="font-mono text-[10px] text-[var(--tertiary)] uppercase">Football Profile</span>
          <h3 className="text-sm font-semibold text-[var(--ink)]">Entertainment Profile (Goals, Over 2.5 &amp; BTTS)</h3>
        </header>

        {entertainmentLeagues.length === 0 ? (
          <ChartEmptyState message="Entertainment metrics require ≥20 verified regulation-time matches per league." />
        ) : (
          <>
            <div className="mt-3 space-y-2.5">
              {entertainmentLeagues.map((league) => {
                const avgGoals = league.entertainment.avg_goals ?? 0;
                const width = Math.min(100, (avgGoals / 4.5) * 100);
                return (
                  <button
                    key={league.competition_id}
                    type="button"
                    onClick={() => onSelectLeague(league.competition_id)}
                    className="block w-full rounded-xs p-1 text-left transition-colors hover:bg-[var(--container)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
                  >
                    <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                      <span className="truncate text-[var(--ink)]">
                        {formatCompetitionDisplayName(league.country, league.league)}
                      </span>
                      <span className="shrink-0 tabular-nums text-[var(--muted)]">
                        <strong className="text-[var(--tertiary)]">{avgGoals.toFixed(2)}</strong> g/m · O2.5{" "}
                        {formatPercent(league.entertainment.over_2_5_rate, 0)} · BTTS{" "}
                        {formatPercent(league.entertainment.btts_rate, 0)} (n={league.entertainment.verified_matches})
                      </span>
                    </div>
                    <div className="mt-1 h-2 w-full rounded-xs bg-[var(--lowest)]">
                      <div className="h-full rounded-xs bg-[var(--tertiary)]" style={{ width: `${width}%` }} />
                    </div>
                  </button>
                );
              })}
            </div>
            <ChartDataTable
              label="View entertainment profile data table"
              headers={["League", "Matches", "Avg Goals", "Over 2.5", "BTTS", "Draw Rate"]}
              rows={entertainmentLeagues.map((l) => [
                formatCompetitionDisplayName(l.country, l.league),
                String(l.entertainment.verified_matches),
                l.entertainment.avg_goals !== null ? l.entertainment.avg_goals.toFixed(2) : "—",
                formatPercent(l.entertainment.over_2_5_rate),
                formatPercent(l.entertainment.btts_rate),
                formatPercent(l.entertainment.draw_rate),
              ])}
            />
          </>
        )}
      </article>

      {/* 4. League Comparison & Data Coverage */}
      <article className="rounded-xs border border-[var(--high)] bg-[var(--low)] p-4">
        <header className="border-b border-[var(--high)] pb-2.5">
          <span className="font-mono text-[10px] text-[var(--primary)] uppercase">
            {comparedLeagues.length >= 2 ? "Side-by-Side Comparison" : "Data & Settlement Coverage"}
          </span>
          <h3 className="text-sm font-semibold text-[var(--ink)]">
            {comparedLeagues.length >= 2
              ? `Comparing ${comparedLeagues.length} Selected Leagues`
              : "Coverage, Completeness & Freshness"}
          </h3>
        </header>

        {comparedLeagues.length >= 2 ? (
          <LeagueComparisonMatrix leagues={comparedLeagues} onSelectLeague={onSelectLeague} />
        ) : coverageLeagues.length === 0 ? (
          <ChartEmptyState message="Select 2+ leagues with '+ Compare' above to compare side-by-side, or wait for coverage data." />
        ) : (
          <>
            <p className="mt-2 font-mono text-[10px] text-[var(--outline)]">
              Tip: Click &ldquo;+ Compare&rdquo; on 2–4 leagues in the Top 10 to switch this panel to side-by-side comparison.
            </p>
            <div className="mt-2.5 space-y-2">
              {coverageLeagues.map((league) => {
                const covPct = (league.coverage.settled_forecast_coverage ?? 0) * 100;
                return (
                  <button
                    key={league.competition_id}
                    type="button"
                    onClick={() => onSelectLeague(league.competition_id)}
                    className="block w-full rounded-xs p-1 text-left transition-colors hover:bg-[var(--container)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
                  >
                    <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                      <span className="truncate text-[var(--ink)]">
                        {formatCompetitionDisplayName(league.country, league.league)}
                      </span>
                      <span className="shrink-0 tabular-nums text-[var(--muted)]">
                        {covPct.toFixed(0)}% settled ({league.forecasts}/{league.coverage.finished_verified}) ·{" "}
                        <span className={league.coverage.is_stale ? "text-[var(--warning)]" : "text-[var(--primary)]"}>
                          {league.coverage.is_stale ? "Stale" : "Fresh"}
                        </span>
                      </span>
                    </div>
                    <div className="mt-1 h-2 w-full rounded-xs bg-[var(--lowest)]">
                      <div className="h-full rounded-xs bg-[var(--primary)]" style={{ width: `${Math.min(100, covPct)}%` }} />
                    </div>
                  </button>
                );
              })}
            </div>
            <ChartDataTable
              label="View coverage data table"
              headers={["League", "Total Fixtures", "Verified Finished", "Settled Forecasts", "Coverage"]}
              rows={coverageLeagues.map((l) => [
                formatCompetitionDisplayName(l.country, l.league),
                String(l.coverage.total_fixtures),
                String(l.coverage.finished_verified),
                String(l.forecasts),
                formatPercent(l.coverage.settled_forecast_coverage, 0),
              ])}
            />
          </>
        )}
      </article>
    </section>
  );
}

function LeagueComparisonMatrix({
  leagues,
  onSelectLeague,
}: {
  leagues: LeagueIntelligenceRow[];
  onSelectLeague: (id: string) => void;
}) {
  return (
    <div className="mt-3 table-scroll" tabIndex={0}>
      <table>
        <caption className="sr-only">Side-by-side league comparison</caption>
        <thead>
          <tr>
            <th>Metric</th>
            {leagues.map((l) => (
              <th key={l.competition_id}>
                <button
                  type="button"
                  onClick={() => onSelectLeague(l.competition_id)}
                  className="text-left text-[var(--primary)] hover:underline"
                >
                  {l.league}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">Settled forecasts</th>
            {leagues.map((l) => <td key={l.competition_id}>n={l.forecasts}</td>)}
          </tr>
          <tr>
            <th scope="row">Brier skill</th>
            {leagues.map((l) => <td key={l.competition_id}>{formatSkill(l.brier_skill)}</td>)}
          </tr>
          <tr>
            <th scope="row">1X2 hit rate</th>
            {leagues.map((l) => <td key={l.competition_id}>{formatPercent(l.outcome_hit_rate)}</td>)}
          </tr>
          <tr>
            <th scope="row">O/U 2.5 hit rate</th>
            {leagues.map((l) => <td key={l.competition_id}>{formatPercent(l.total_goals_hit_rate)}</td>)}
          </tr>
          <tr>
            <th scope="row">BTTS hit rate</th>
            {leagues.map((l) => <td key={l.competition_id}>{formatPercent(l.btts_hit_rate)}</td>)}
          </tr>
          <tr>
            <th scope="row">Avg goals / match</th>
            {leagues.map((l) => (
              <td key={l.competition_id}>
                {l.entertainment.avg_goals !== null ? l.entertainment.avg_goals.toFixed(2) : "—"}
              </td>
            ))}
          </tr>
          <tr>
            <th scope="row">Settled coverage</th>
            {leagues.map((l) => <td key={l.competition_id}>{formatPercent(l.coverage.settled_forecast_coverage, 0)}</td>)}
          </tr>
        </tbody>
      </table>
    </div>
  );
}

export function TrendLineChart({
  series,
  distribution,
}: {
  series: PerformancePeriod[];
  distribution: PerformanceDistribution | null;
}) {
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  if (series.length < 2) {
    return (
      <ChartEmptyState message="At least 2 monthly periods of settled forecasts are required to plot a performance trend." />
    );
  }

  const width = 560;
  const height = 180;
  const padX = 36;
  const padY = 20;
  const plotW = width - padX * 2;
  const plotH = height - padY * 2;

  const allBrier = series.flatMap((s) => [s.brier, s.baseline_brier]);
  const minVal = Math.max(0, Math.min(...allBrier) - 0.05);
  const maxVal = Math.min(1.5, Math.max(...allBrier) + 0.05);
  const span = Math.max(0.05, maxVal - minVal);

  const xFor = (i: number) => padX + (i / Math.max(1, series.length - 1)) * plotW;
  const yFor = (v: number) => padY + (1 - (v - minVal) / span) * plotH;

  const modelPoints = series.map((s, i) => `${xFor(i).toFixed(1)},${yFor(s.brier).toFixed(1)}`).join(" ");
  const basePoints = series.map((s, i) => `${xFor(i).toFixed(1)},${yFor(s.baseline_brier).toFixed(1)}`).join(" ");
  const active = hoveredIdx !== null ? series[hoveredIdx] : series[series.length - 1];

  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 font-mono text-[10px]">
        <div className="flex items-center gap-3">
          <span className="flex items-center gap-1 text-[var(--primary)]">
            <span className="inline-block h-0.5 w-3 bg-[var(--primary)]" /> Model Brier (lower is better)
          </span>
          <span className="flex items-center gap-1 text-[var(--outline)]">
            <span className="inline-block h-0.5 w-3 border-t border-dashed border-[var(--outline)]" /> Baseline Brier
          </span>
        </div>
        <span className="text-[var(--secondary)] tabular-nums">
          {active.period}: Model {formatBrier(active.brier)} vs Base {formatBrier(active.baseline_brier)} (n={active.forecasts})
        </span>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Monthly model Brier score versus baseline trend"
        className="h-44 w-full rounded-xs border border-[var(--high)] bg-[var(--lowest)]"
      >
        <line x1={padX} y1={padY} x2={padX} y2={height - padY} stroke="var(--high)" strokeWidth="1" />
        <line x1={padX} y1={height - padY} x2={width - padX} y2={height - padY} stroke="var(--high)" strokeWidth="1" />
        <polyline fill="none" stroke="var(--outline)" strokeWidth="1.5" strokeDasharray="4 3" points={basePoints} />
        <polyline fill="none" stroke="var(--primary)" strokeWidth="2" points={modelPoints} />
        {series.map((s, i) => (
          <g key={s.period}>
            <circle
              cx={xFor(i)}
              cy={yFor(s.brier)}
              r={hoveredIdx === i ? 5 : 3.5}
              fill="var(--primary)"
              tabIndex={0}
              onMouseEnter={() => setHoveredIdx(i)}
              onFocus={() => setHoveredIdx(i)}
            />
            {(i === 0 || i === series.length - 1 || i % Math.max(1, Math.floor(series.length / 4)) === 0) && (
              <text
                x={xFor(i)}
                y={height - 5}
                textAnchor="middle"
                fill="var(--outline)"
                fontSize="9"
                fontFamily="JetBrains Mono, monospace"
              >
                {s.period}
              </text>
            )}
          </g>
        ))}
      </svg>

      {distribution && (
        <div className="mt-2.5 grid grid-cols-3 gap-2 rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-2.5 font-mono text-[10px] tabular-nums">
          <div>
            <span className="text-[var(--outline)] uppercase">Hit Rate Range</span>
            <p className="mt-0.5 text-[var(--ink)]">
              {formatPercent(distribution.min_hit_rate)} – {formatPercent(distribution.max_hit_rate)}
            </p>
          </div>
          <div>
            <span className="text-[var(--outline)] uppercase">Median Brier</span>
            <p className="mt-0.5 text-[var(--primary)]">{formatBrier(distribution.median_brier)}</p>
          </div>
          <div>
            <span className="text-[var(--outline)] uppercase">Brier Std Dev ({distribution.periods}m)</span>
            <p className="mt-0.5 text-[var(--secondary)]">{distribution.std_brier.toFixed(3)}</p>
          </div>
        </div>
      )}

      <ChartDataTable
        label="View monthly trend data table"
        headers={["Period", "Forecasts", "1X2 Hit Rate", "Model Brier", "Baseline Brier", "Brier Skill"]}
        rows={series.map((s) => [
          s.period,
          String(s.forecasts),
          formatPercent(s.outcome_hit_rate),
          formatBrier(s.brier),
          formatBrier(s.baseline_brier),
          formatSkill(s.brier_skill),
        ])}
      />
    </div>
  );
}

function ChartEmptyState({ message }: { message: string }) {
  return (
    <div className="mt-3 rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-4 text-center font-mono text-[11px] text-[var(--muted)]">
      {message}
    </div>
  );
}

function ChartDataTable({ label, headers, rows }: { label: string; headers: string[]; rows: string[][] }) {
  const [open, setOpen] = useState(false);
  return (
    <details
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
      className="mt-3 rounded-xs border border-[var(--high)] bg-[var(--lowest)] px-2.5 py-1.5"
    >
      <summary className="cursor-pointer font-mono text-[10px] text-[var(--secondary)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]">
        {label}
      </summary>
      {open && (
        <div className="mt-2 table-scroll" tabIndex={0}>
          <table>
            <thead>
              <tr>
                {headers.map((h) => (
                  <th key={h}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((cells, idx) => (
                <tr key={idx}>
                  {cells.map((cell, cIdx) => (
                    <td key={cIdx}>{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  );
}
