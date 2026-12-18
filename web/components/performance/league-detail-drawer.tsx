"use client";

import { useEffect, useState } from "react";
import type { CompetitionIntelligence, LeagueIntelligenceRow } from "@/lib/contracts";
import {
  confidenceBadgeLabel,
  formatBrier,
  formatFreshness,
  formatPercent,
  formatSkill,
  trendBadgeText,
} from "@/lib/league-intelligence";
import { formatCompetitionDisplayName } from "@/lib/competition-display";
import { TrendLineChart } from "@/components/performance/intelligence-charts";
import { ResourceError, ResourceLoading } from "@/components/resource-state";

type LeagueDetailDrawerProps = {
  competitionId: string;
  detail: CompetitionIntelligence | null;
  fallbackRow: LeagueIntelligenceRow | null;
  allLeagues: LeagueIntelligenceRow[];
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onClose: () => void;
};

export function LeagueDetailDrawer({
  competitionId,
  detail,
  fallbackRow,
  allLeagues,
  loading,
  error,
  onRetry,
  onClose,
}: LeagueDetailDrawerProps) {
  const [compareWithId, setCompareWithId] = useState<string>("");

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const league = detail?.league ?? fallbackRow;
  const compareTarget = allLeagues.find((l) => l.competition_id === compareWithId && l.competition_id !== competitionId) ?? null;

  return (
    <section
      aria-label={league ? `${league.league} detailed performance analysis` : "Detailed league analysis"}
      className="rounded-xs border border-[var(--primary)] bg-[var(--low)] p-4"
    >
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--high)] pb-3">
        <div>
          <span className="font-mono text-[10px] tracking-wider text-[var(--primary)] uppercase">
            Individual League Analysis
          </span>
          <h2 className="mt-0.5 text-xl font-bold text-[var(--ink)]">
            {league ? formatCompetitionDisplayName(league.country, league.league) : competitionId}
          </h2>
          {league && (
            <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[10px] text-[var(--muted)]">
              <span className={`rating ${league.rating.toLowerCase()}`}>{league.rating}</span>
              <span>{league.continent}</span>
              <span>·</span>
              <span>Season {league.season_label}</span>
              <span>·</span>
              <span>{confidenceBadgeLabel(league.sample_confidence)}</span>
              {league.prediction_rank && <span className="text-[var(--primary)]">· Prediction #{league.prediction_rank}</span>}
              {league.entertainment_rank && <span className="text-[var(--tertiary)]">· Entertainment #{league.entertainment_rank}</span>}
              {league.coverage_rank && <span className="text-[var(--secondary)]">· Coverage #{league.coverage_rank}</span>}
            </div>
          )}
        </div>

        <button
          type="button"
          onClick={onClose}
          className="min-h-9 rounded-xs border border-[var(--highest)] bg-[var(--container)] px-3 py-1.5 font-mono text-xs text-[var(--ink)] hover:border-[var(--secondary)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
        >
          Close detail
        </button>
      </header>

      {loading && !league && <ResourceLoading label="Loading league intelligence" />}
      {error && !league && <ResourceError message={error} retry={onRetry} />}

      {league && (
        <div className="mt-4 space-y-4">
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            <BenchmarkComparisonCard
              competitionId={competitionId}
              league={league}
              detail={detail}
              compareTarget={compareTarget}
              compareWithId={compareWithId}
              allLeagues={allLeagues}
              onCompareChange={setCompareWithId}
            />
            <CompletenessCard league={league} />
          </div>

          <div className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-3">
            <h3 className="border-b border-[var(--high)] pb-2 font-mono text-xs font-semibold text-[var(--ink)] uppercase">
              Prediction Performance Over Time
            </h3>
            <div className="mt-3">
              <TrendLineChart series={detail?.monthly_series ?? []} distribution={detail?.distribution ?? null} />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <MarketBreakdownCard marketSummary={detail?.market_summary ?? []} />
            <EntertainmentProfileCard league={league} />
          </div>

          {detail?.hp_market_summary && detail.hp_market_summary.length > 0 && (
            <HPMarketBreakdownCard markets={detail.hp_market_summary} />
          )}

          {detail && detail.season_breakdown.length > 0 && (
            <SeasonBreakdownCard seasons={detail.season_breakdown} />
          )}

          {detail && detail.insights.length > 0 && (
            <div className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-3">
              <h3 className="border-b border-[var(--high)] pb-2 font-mono text-xs font-semibold text-[var(--ink)] uppercase">
                Strengths, Weaknesses &amp; Investigation Notes
              </h3>
              <ul className="mt-2.5 grid grid-cols-1 gap-2 md:grid-cols-2">
                {detail.insights.map((ins) => (
                  <li key={ins.id} className="rounded-xs border border-[var(--high)] bg-[var(--low)] p-2.5">
                    <span className="font-mono text-[9px] text-[var(--outline)] uppercase">{ins.category}</span>
                    <p className="mt-0.5 text-xs font-semibold text-[var(--ink)]">{ins.title}</p>
                    <p className="mt-1 text-[11px] text-[var(--muted)]">{ins.detail}</p>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </section>
  );
}

function BenchmarkComparisonCard({
  competitionId,
  league,
  detail,
  compareTarget,
  compareWithId,
  allLeagues,
  onCompareChange,
}: {
  competitionId: string;
  league: LeagueIntelligenceRow;
  detail: CompetitionIntelligence | null;
  compareTarget: LeagueIntelligenceRow | null;
  compareWithId: string;
  allLeagues: LeagueIntelligenceRow[];
  onCompareChange: (id: string) => void;
}) {
  const avg = detail?.matchforge_average;
  return (
    <div className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-3 lg:col-span-2">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--high)] pb-2">
        <h3 className="font-mono text-xs font-semibold text-[var(--ink)] uppercase">Benchmark Comparison</h3>
        <label className="flex items-center gap-2 font-mono text-[10px] text-[var(--muted)]">
          Compare against
          <select
            value={compareWithId}
            onChange={(e) => onCompareChange(e.target.value)}
            className="h-7 rounded-xs border border-[var(--highest)] bg-[var(--container)] px-2 text-[11px] text-[var(--ink)]"
          >
            <option value="">MatchForge average</option>
            {allLeagues
              .filter((l) => l.competition_id !== competitionId && l.forecasts > 0)
              .map((l) => (
                <option key={l.competition_id} value={l.competition_id}>
                  {formatCompetitionDisplayName(l.country, l.league)} (n={l.forecasts})
                </option>
              ))}
          </select>
        </label>
      </div>
      <div className="mt-2 table-scroll" tabIndex={0}>
        <table>
          <thead>
            <tr>
              <th>Metric</th>
              <th>{league.league}</th>
              <th>{compareTarget ? compareTarget.league : "MatchForge Average"}</th>
              <th>Latest 50</th>
            </tr>
          </thead>
          <tbody>
            {league.composite && (
              <>
                <tr>
                  <th scope="row">Composite LPS (30/70)</th>
                  <td className="font-bold text-[var(--primary)]">
                    {league.composite.composite_score != null
                      ? formatPercent(league.composite.composite_score)
                      : league.composite.status}
                  </td>
                  <td>{formatPercent(compareTarget ? (compareTarget.composite?.composite_score ?? null) : (avg?.overall_composite_score ?? null))}</td>
                  <td>{league.composite.methodology_version}</td>
                </tr>
                <tr>
                  <th scope="row">HP Markets Adj (Raw)</th>
                  <td>
                    {league.composite.hp_adjusted_rate != null
                      ? `${formatPercent(league.composite.hp_adjusted_rate)} (${formatPercent(league.composite.hp_raw_rate)})`
                      : "—"}
                  </td>
                  <td>
                    {compareTarget?.composite?.hp_adjusted_rate != null
                      ? formatPercent(compareTarget.composite.hp_adjusted_rate)
                      : formatPercent(avg?.overall_hp_performance ?? null)}
                  </td>
                  <td>
                    n={league.composite.hp_fixtures} ({league.composite.hp_won_selections}W/{league.composite.hp_lost_selections}L/{league.composite.hp_void_selections}V)
                  </td>
                </tr>
              </>
            )}
            <tr>
              <th scope="row">Settled forecasts (1X2)</th>
              <td>n={league.forecasts}</td>
              <td>{compareTarget ? `n=${compareTarget.forecasts}` : detail ? `n=${detail.matchforge_average.total_settled_predictions}` : "—"}</td>
              <td>n={league.trend.recent_forecasts}</td>
            </tr>
            <tr>
              <th scope="row">1X2 hit rate</th>
              <td>{formatPercent(league.outcome_hit_rate)}</td>
              <td>{formatPercent(compareTarget ? compareTarget.outcome_hit_rate : (avg?.overall_hit_rate ?? null))}</td>
              <td>—</td>
            </tr>
            <tr>
              <th scope="row">Brier score</th>
              <td>{formatBrier(league.brier)}</td>
              <td>{formatBrier(compareTarget ? compareTarget.brier : (avg?.overall_brier ?? null))}</td>
              <td>{formatBrier(league.latest_fifty_brier)}</td>
            </tr>
            <tr>
              <th scope="row">Brier skill vs baseline</th>
              <td className="text-[var(--primary)]">{formatSkill(league.brier_skill)}</td>
              <td>{formatSkill(compareTarget ? compareTarget.brier_skill : (avg?.overall_brier_skill ?? null))}</td>
              <td>{trendBadgeText(league.trend)}</td>
            </tr>
            <tr>
              <th scope="row">O/U 2.5 hit rate</th>
              <td>{formatPercent(league.total_goals_hit_rate)}</td>
              <td>{formatPercent(compareTarget ? compareTarget.total_goals_hit_rate : (avg?.overall_total_goals_rate ?? null))}</td>
              <td>—</td>
            </tr>
            <tr>
              <th scope="row">BTTS hit rate</th>
              <td>{formatPercent(league.btts_hit_rate)}</td>
              <td>{formatPercent(compareTarget ? compareTarget.btts_hit_rate : (avg?.overall_btts_rate ?? null))}</td>
              <td>—</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  );
}

function CompletenessCard({ league }: { league: LeagueIntelligenceRow }) {
  return (
    <div className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-3">
      <h3 className="border-b border-[var(--high)] pb-2 font-mono text-xs font-semibold text-[var(--ink)] uppercase">
        Settlement &amp; Data Completeness
      </h3>
      <dl className="mt-2.5 grid grid-cols-2 gap-2 font-mono text-[11px] tabular-nums">
        <div><dt className="text-[9px] text-[var(--outline)] uppercase">Total fixtures</dt><dd className="text-[var(--ink)]">{league.coverage.total_fixtures}</dd></div>
        <div><dt className="text-[9px] text-[var(--outline)] uppercase">Verified finished</dt><dd className="text-[var(--primary)]">{league.coverage.finished_verified}</dd></div>
        <div><dt className="text-[9px] text-[var(--outline)] uppercase">Settled forecasts</dt><dd className="text-[var(--secondary)]">{league.forecasts}</dd></div>
        <div><dt className="text-[9px] text-[var(--outline)] uppercase">Coverage</dt><dd className="text-[var(--ink)]">{formatPercent(league.coverage.settled_forecast_coverage, 0)}</dd></div>
        <div><dt className="text-[9px] text-[var(--outline)] uppercase">Scheduled / Unresolved</dt><dd className="text-[var(--muted)]">{league.coverage.scheduled_fixtures} / {league.coverage.unresolved_fixtures}</dd></div>
        <div><dt className="text-[9px] text-[var(--outline)] uppercase">Postponed / Cancelled</dt><dd className="text-[var(--muted)]">{league.coverage.postponed_fixtures} / {league.coverage.cancelled_fixtures + league.coverage.abandoned_fixtures}</dd></div>
        <div><dt className="text-[9px] text-[var(--outline)] uppercase">Freshness</dt><dd className={league.coverage.is_stale ? "text-[var(--warning)]" : "text-[var(--primary)]"}>{formatFreshness(league.coverage.freshness_days)}</dd></div>
        <div><dt className="text-[9px] text-[var(--outline)] uppercase">Report status</dt><dd className="text-[var(--ink)]">{league.report_status}</dd></div>
      </dl>
    </div>
  );
}

function HPMarketBreakdownCard({ markets }: { markets: NonNullable<CompetitionIntelligence["hp_market_summary"]> }) {
  return (
    <div className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--high)] pb-2">
        <h3 className="font-mono text-xs font-semibold text-[var(--ink)] uppercase">
          High Probability Market Performance
        </h3>
        <span className="font-mono text-[10px] text-[var(--outline)]">
          Historical performance index — not a match-outcome probability
        </span>
      </div>
      <div className="mt-2 table-scroll" tabIndex={0}>
        <table>
          <thead>
            <tr>
              <th>HP Market</th>
              <th>Hit Rate</th>
              <th>Won</th>
              <th>Lost</th>
              <th>Void / Pending</th>
              <th>Settled</th>
            </tr>
          </thead>
          <tbody>
            {markets.map((m) => (
              <tr key={m.market_id}>
                <th scope="row">{m.label}</th>
                <td className="font-semibold text-[var(--primary)]">{formatPercent(m.hit_rate)}</td>
                <td>{m.won_selections}</td>
                <td>{m.lost_selections}</td>
                <td>{m.void_selections} / {m.pending_selections}</td>
                <td>n={m.settled_selections}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function MarketBreakdownCard({ marketSummary }: { marketSummary: CompetitionIntelligence["market_summary"] }) {
  return (
    <div className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-3">
      <h3 className="border-b border-[var(--high)] pb-2 font-mono text-xs font-semibold text-[var(--ink)] uppercase">
        Market-by-Market &amp; Predicted vs Actual
      </h3>
      {marketSummary.length ? (
        <div className="mt-2 table-scroll" tabIndex={0}>
          <table>
            <thead>
              <tr><th>Market</th><th>Observed / Hit</th><th>Mean Pred</th><th>Sample</th></tr>
            </thead>
            <tbody>
              {marketSummary.map((m) => (
                <tr key={m.market_key}>
                  <th scope="row">{m.label}</th>
                  <td>{formatPercent(m.hit_rate)}</td>
                  <td>{formatPercent(m.mean_probability)}</td>
                  <td>n={m.sample_size}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="mt-3 text-xs text-[var(--muted)]">Detailed market breakdown unavailable.</p>
      )}
    </div>
  );
}

function EntertainmentProfileCard({ league }: { league: LeagueIntelligenceRow }) {
  return (
    <div className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-3">
      <h3 className="border-b border-[var(--high)] pb-2 font-mono text-xs font-semibold text-[var(--ink)] uppercase">
        Goals &amp; Entertainment Profile (n={league.entertainment.verified_matches} verified)
      </h3>
      {league.entertainment.verified_matches === 0 ? (
        <p className="mt-3 text-xs text-[var(--muted)]">No verified regulation-time match results available.</p>
      ) : (
        <dl className="mt-2.5 grid grid-cols-3 gap-2 font-mono text-[11px] tabular-nums">
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">Avg Goals</dt><dd className="text-base font-bold text-[var(--tertiary)]">{league.entertainment.avg_goals !== null ? league.entertainment.avg_goals.toFixed(2) : "—"}</dd></div>
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">Over 1.5</dt><dd className="text-[var(--ink)]">{formatPercent(league.entertainment.over_1_5_rate)}</dd></div>
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">Over 2.5</dt><dd className="text-[var(--ink)]">{formatPercent(league.entertainment.over_2_5_rate)}</dd></div>
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">Over 3.5</dt><dd className="text-[var(--ink)]">{formatPercent(league.entertainment.over_3_5_rate)}</dd></div>
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">BTTS Yes</dt><dd className="text-[var(--ink)]">{formatPercent(league.entertainment.btts_rate)}</dd></div>
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">Draw Rate</dt><dd className="text-[var(--ink)]">{formatPercent(league.entertainment.draw_rate)}</dd></div>
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">Home / Away</dt><dd className="text-[var(--muted)]">{formatPercent(league.entertainment.home_win_rate, 0)} / {formatPercent(league.entertainment.away_win_rate, 0)}</dd></div>
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">4+ Goals</dt><dd className="text-[var(--ink)]">{formatPercent(league.entertainment.high_scoring_rate)}</dd></div>
          <div><dt className="text-[9px] text-[var(--outline)] uppercase">0–0 Goalless</dt><dd className="text-[var(--ink)]">{formatPercent(league.entertainment.goalless_rate)}</dd></div>
        </dl>
      )}
      <p className="mt-3 font-mono text-[10px] text-[var(--outline)]">
        1H/2H splits and late-goal comebacks are unavailable (full-time regulation-90 scores only).
      </p>
    </div>
  );
}

function SeasonBreakdownCard({ seasons }: { seasons: CompetitionIntelligence["season_breakdown"] }) {
  return (
    <div className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-3">
      <h3 className="border-b border-[var(--high)] pb-2 font-mono text-xs font-semibold text-[var(--ink)] uppercase">
        Season-by-Season Performance
      </h3>
      <div className="mt-2 table-scroll" tabIndex={0}>
        <table>
          <thead>
            <tr><th>Season</th><th>Forecasts</th><th>1X2 Hit</th><th>Brier</th><th>Brier Skill</th><th>O/U 2.5 Hit</th><th>BTTS Hit</th><th>Avg Goals</th></tr>
          </thead>
          <tbody>
            {seasons.map((s) => (
              <tr key={s.season}>
                <th scope="row">{s.season}</th>
                <td>n={s.forecasts}</td>
                <td>{formatPercent(s.outcome_hit_rate)}</td>
                <td>{formatBrier(s.brier)}</td>
                <td>{formatSkill(s.brier_skill)}</td>
                <td>{formatPercent(s.total_goals_hit_rate)}</td>
                <td>{formatPercent(s.btts_hit_rate)}</td>
                <td>{s.avg_goals.toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
