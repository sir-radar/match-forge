"use client";

import type { LeagueIntelligence, RankingEntry } from "@/lib/contracts";
import {
  compositeConfidenceLabel,
  confidenceBadgeLabel,
  formatBrier,
  formatFreshness,
  formatPercent,
  formatSkill,
  trendBadgeText,
  type RankingPerspective,
} from "@/lib/league-intelligence";
import { formatCompetitionDisplayName } from "@/lib/competition-display";

type TopTenLeaderboardProps = {
  intelligence: LeagueIntelligence;
  perspective: RankingPerspective;
  onPerspectiveChange: (perspective: RankingPerspective) => void;
  selectedLeagueId: string | null;
  onSelectLeague: (competitionId: string) => void;
  comparedIds: string[];
  onToggleCompare: (competitionId: string) => void;
};

const PERSPECTIVES: { id: RankingPerspective; label: string; subtitle: string }[] = [
  {
    id: "prediction",
    label: "Best composite performance",
    subtitle: "Ranked by Composite LPS (30% 1X2 / 70% HP, k=20 shrinkage, ≥20 settled fixtures each)",
  },
  {
    id: "entertainment",
    label: "Most entertaining leagues",
    subtitle: "Ranked by goals/match, Over 2.5 & BTTS (≥20 verified matches)",
  },
  {
    id: "coverage",
    label: "Best data & prediction coverage",
    subtitle: "Ranked by settled coverage, capabilities & freshness (≥10 fixtures)",
  },
];

export function TopTenLeaderboard({
  intelligence,
  perspective,
  onPerspectiveChange,
  selectedLeagueId,
  onSelectLeague,
  comparedIds,
  onToggleCompare,
}: TopTenLeaderboardProps) {
  const entries: RankingEntry[] =
    perspective === "prediction"
      ? intelligence.rankings.prediction_performance
      : perspective === "entertainment"
        ? intelligence.rankings.entertainment
        : intelligence.rankings.data_coverage;

  const activeMeta = PERSPECTIVES.find((p) => p.id === perspective) ?? PERSPECTIVES[0];

  return (
    <section aria-labelledby="top-ten-heading" className="rounded-xs border border-[var(--high)] bg-[var(--low)] p-4">
      <div className="flex flex-col gap-3 border-b border-[var(--high)] pb-3 lg:flex-row lg:items-center lg:justify-between">
        <div>
          <span className="font-mono text-[10px] tracking-wider text-[var(--primary)] uppercase">
            Top 10 League Intelligence
          </span>
          <h2 id="top-ten-heading" className="mt-0.5 text-lg font-semibold text-[var(--ink)]">
            {activeMeta.label}
          </h2>
          <p className="mt-0.5 text-xs text-[var(--muted)]">{activeMeta.subtitle}</p>
        </div>

        <div role="tablist" aria-label="League ranking perspectives" className="flex flex-wrap gap-1.5">
          {PERSPECTIVES.map((item) => {
            const active = item.id === perspective;
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => onPerspectiveChange(item.id)}
                className={`min-h-9 rounded-xs border px-3 py-1.5 font-mono text-[11px] transition-colors focus-visible:outline-2 focus-visible:outline-[var(--secondary)] ${
                  active
                    ? "border-[var(--primary)] bg-[var(--primary)] font-bold text-[#003824]"
                    : "border-[var(--highest)] bg-[var(--container)] text-[var(--muted)] hover:border-[var(--secondary)] hover:text-[var(--ink)]"
                }`}
              >
                {item.label}
              </button>
            );
          })}
        </div>
      </div>

      <p className="mt-2.5 font-mono text-[10px] text-[var(--outline)]">
        {intelligence.methodology.note}
      </p>

      {entries.length === 0 ? (
        <div className="mt-3 rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-5 text-center">
          <p className="text-sm font-semibold text-[var(--ink)]">
            No competitions currently meet the minimum sample threshold for this ranking
          </p>
          <p className="mt-1 text-xs text-[var(--muted)]">
            {perspective === "prediction"
              ? `Requires at least ${intelligence.methodology.composite_min_1x2 ?? 20} settled 1X2 fixtures and ${intelligence.methodology.composite_min_hp ?? 20} settled HP fixtures.`
              : perspective === "entertainment"
                ? `Requires at least ${intelligence.methodology.entertainment_min_sample} verified regulation-time matches.`
                : `Requires at least ${intelligence.methodology.coverage_min_fixtures} tracked fixtures.`}
          </p>
        </div>
      ) : (
        <div className="mt-3 grid grid-cols-1 gap-2.5 md:grid-cols-2">
          {entries.map((entry) => {
            const league = entry.league;
            const isSelected = selectedLeagueId === entry.competition_id;
            const isCompared = comparedIds.includes(entry.competition_id);
            return (
              <article
                key={entry.competition_id}
                className={`flex flex-col justify-between rounded-xs border p-3 transition-colors ${
                  isSelected
                    ? "border-[var(--primary)] bg-[var(--high)]"
                    : "border-[var(--high)] bg-[var(--lowest)] hover:border-[var(--highest)] hover:bg-[var(--container)]"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex min-w-0 items-start gap-2.5">
                    <span className="grid h-7 w-7 shrink-0 place-items-center rounded-xs bg-[var(--high)] font-mono text-xs font-bold text-[var(--primary)] tabular-nums">
                      #{entry.rank}
                    </span>
                    <div className="min-w-0">
                      <button
                        type="button"
                        onClick={() => onSelectLeague(entry.competition_id)}
                        className="truncate text-left font-sans text-sm font-semibold text-[var(--ink)] hover:text-[var(--primary)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
                      >
                        {formatCompetitionDisplayName(league.country, league.league)}
                      </button>
                      <div className="mt-0.5 flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-[var(--outline)]">
                        <span>{league.continent}</span>
                        <span>·</span>
                        <span>{league.season_label}</span>
                        <span>·</span>
                        <span>
                          {league.composite
                            ? compositeConfidenceLabel(league.composite.sample_confidence)
                            : confidenceBadgeLabel(league.sample_confidence)}
                        </span>
                      </div>
                    </div>
                  </div>

                  <div className="flex shrink-0 items-center gap-1.5">
                    <span className={`rating ${league.rating.toLowerCase()}`}>{league.rating}</span>
                    <button
                      type="button"
                      aria-pressed={isCompared}
                      onClick={() => onToggleCompare(entry.competition_id)}
                      className={`rounded-xs border px-2 py-1 font-mono text-[10px] transition-colors focus-visible:outline-2 focus-visible:outline-[var(--secondary)] ${
                        isCompared
                          ? "border-[var(--secondary)] bg-[var(--secondary)]/15 text-[var(--secondary)]"
                          : "border-[var(--highest)] bg-[var(--container)] text-[var(--muted)] hover:text-[var(--ink)]"
                      }`}
                    >
                      {isCompared ? "Comparing" : "+ Compare"}
                    </button>
                  </div>
                </div>

                {perspective === "prediction" && (
                  <dl className="mt-3 grid grid-cols-4 gap-2 border-t border-[var(--high)] pt-2.5 font-mono text-[11px] tabular-nums">
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Composite LPS</dt>
                      <dd className="font-bold text-[var(--primary)]">
                        {league.composite?.composite_score !== undefined && league.composite?.composite_score !== null
                          ? formatPercent(league.composite.composite_score)
                          : formatSkill(league.brier_skill)}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">1X2 Adj (Raw)</dt>
                      <dd className="text-[var(--ink)]">
                        {league.composite?.team_result_adjusted_rate != null
                          ? `${formatPercent(league.composite.team_result_adjusted_rate)} (${formatPercent(league.composite.team_result_raw_rate)})`
                          : formatPercent(league.outcome_hit_rate)}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">HP Adj (Raw)</dt>
                      <dd className="text-[var(--secondary)]">
                        {league.composite?.hp_adjusted_rate != null
                          ? `${formatPercent(league.composite.hp_adjusted_rate)} (${formatPercent(league.composite.hp_raw_rate)})`
                          : "—"}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Sample (1X2 / HP)</dt>
                      <dd className="text-[var(--ink)]">
                        {league.composite
                          ? `${league.composite.team_result_fixtures} / ${league.composite.hp_fixtures}`
                          : `n=${league.forecasts}`}
                      </dd>
                    </div>
                  </dl>
                )}

                {perspective === "entertainment" && (
                  <dl className="mt-3 grid grid-cols-4 gap-2 border-t border-[var(--high)] pt-2.5 font-mono text-[11px] tabular-nums">
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Goals/Match</dt>
                      <dd className="font-bold text-[var(--primary)]">
                        {league.entertainment.avg_goals !== null ? league.entertainment.avg_goals.toFixed(2) : "—"}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Over 2.5</dt>
                      <dd className="text-[var(--ink)]">{formatPercent(league.entertainment.over_2_5_rate)}</dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">BTTS</dt>
                      <dd className="text-[var(--ink)]">{formatPercent(league.entertainment.btts_rate)}</dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Sample</dt>
                      <dd className="text-[var(--secondary)]">n={league.entertainment.verified_matches}</dd>
                    </div>
                  </dl>
                )}

                {perspective === "coverage" && (
                  <dl className="mt-3 grid grid-cols-4 gap-2 border-t border-[var(--high)] pt-2.5 font-mono text-[11px] tabular-nums">
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Coverage</dt>
                      <dd className="font-bold text-[var(--primary)]">
                        {formatPercent(league.coverage.settled_forecast_coverage, 0)}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Verified</dt>
                      <dd className="text-[var(--ink)]">{league.coverage.finished_verified}/{league.coverage.total_fixtures}</dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Capabilities</dt>
                      <dd className="text-[var(--ink)]">{Math.round(league.coverage.capability_score * 100)}%</dd>
                    </div>
                    <div>
                      <dt className="text-[9px] text-[var(--outline)] uppercase">Freshness</dt>
                      <dd className={league.coverage.is_stale ? "text-[var(--warning)]" : "text-[var(--secondary)]"}>
                        {formatFreshness(league.coverage.freshness_days)}
                      </dd>
                    </div>
                  </dl>
                )}

                <div className="mt-2.5 flex items-center justify-between gap-2 border-t border-[var(--high)]/60 pt-2">
                  <p className="text-[11px] text-[var(--muted)]">{entry.ranking_reason}</p>
                  <button
                    type="button"
                    onClick={() => onSelectLeague(entry.competition_id)}
                    className="shrink-0 rounded-xs border border-[var(--highest)] bg-[var(--container)] px-2.5 py-1 font-mono text-[10px] text-[var(--primary)] hover:border-[var(--primary)] focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"
                  >
                    Inspect →
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
