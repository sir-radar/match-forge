"use client";

import type { Competition, LeagueIntelligenceRow, Performance, PerformancePage as PerformancePageData } from "@/lib/contracts";
import {
  formatBrier,
  formatFreshness,
  formatPercent,
  formatSkill,
  type ExplorerSort,
  type QuickFilter,
} from "@/lib/league-intelligence";
import { formatCompetitionDisplayName } from "@/lib/competition-display";

export type PerformanceFiltersState = {
  continent: string;
  country: string;
  competition: string;
  rating: string;
  horizon: string;
  minimum_forecasts: string;
};

type LeagueExplorerProps = {
  filters: PerformanceFiltersState;
  setFilters: (value: PerformanceFiltersState) => void;
  competitions: Competition[];
  performanceData: PerformancePageData | null;
  intelligenceRows: LeagueIntelligenceRow[];
  quickFilter: QuickFilter;
  setQuickFilter: (value: QuickFilter) => void;
  search: string;
  setSearch: (value: string) => void;
  sortBy: ExplorerSort;
  setSortBy: (value: ExplorerSort) => void;
  pageSize: 20 | 50 | 100;
  setPageSize: (value: 20 | 50 | 100) => void;
  setPage: (value: number) => void;
  refreshing: boolean;
  onSelectLeague: (competitionId: string) => void;
};

const QUICK_FILTERS: { id: QuickFilter; label: string }[] = [
  { id: "all", label: "All leagues" },
  { id: "best_prediction", label: "Best prediction" },
  { id: "improving", label: "Improving" },
  { id: "declining", label: "Declining" },
  { id: "most_entertaining", label: "Most entertaining" },
  { id: "best_coverage", label: "Best coverage" },
  { id: "attention", label: "Needs attention" },
];

export function LeagueExplorer({
  filters,
  setFilters,
  competitions,
  performanceData,
  intelligenceRows,
  quickFilter,
  setQuickFilter,
  search,
  setSearch,
  sortBy,
  setSortBy,
  pageSize,
  setPageSize,
  setPage,
  refreshing,
  onSelectLeague,
}: LeagueExplorerProps) {
  const update = (name: keyof PerformanceFiltersState, value: string) => setFilters({ ...filters, [name]: value });
  const continents = [...new Set(competitions.map((item) => item.continent))].sort();
  const countries = [...new Set(competitions.filter((item) => !filters.continent || item.continent === filters.continent).map((item) => item.country))].sort();
  const leagues = competitions.filter((item) => (!filters.continent || item.continent === filters.continent) && (!filters.country || item.country === filters.country));

  const intelById = new Map(intelligenceRows.map((row) => [row.competition_id, row]));
  const clientFilteringActive = quickFilter !== "all" || search.trim() !== "" || sortBy !== "default";

  // When client-side quick filters, search, or custom sort are active, filter/sort over intelligenceRows;
  // otherwise use the backend-driven paginated `/v1/performance` response directly.
  const baseRows: Performance[] = performanceData?.performance ?? [];
  const filteredIntelRows = clientFilteringActive
    ? intelligenceRows.filter((row) => {
        if (filters.continent && row.continent !== filters.continent) return false;
        if (filters.country && row.country !== filters.country) return false;
        if (filters.competition && row.competition_id !== filters.competition) return false;
        if (filters.rating && row.rating !== filters.rating) return false;
        const minF = Number(filters.minimum_forecasts) || 0;
        if (row.forecasts < minF) return false;
        const q = search.trim().toLowerCase();
        if (q && !row.league.toLowerCase().includes(q) && !row.country.toLowerCase().includes(q)) return false;
        switch (quickFilter) {
          case "best_prediction":
            return row.forecasts >= 50 && (row.rating === "STRONG" || row.rating === "GOOD");
          case "improving":
            return row.trend.direction === "IMPROVING";
          case "declining":
            return row.trend.direction === "DECLINING";
          case "most_entertaining":
            return row.entertainment.verified_matches >= 20 && (row.entertainment.avg_goals ?? 0) >= 2.5;
          case "best_coverage":
            return row.coverage.total_fixtures >= 10 && row.coverage.coverage_score >= 0.6;
          case "attention":
            return row.rating === "WATCH" || row.report_status === "FAILED" || row.coverage.is_stale || row.trend.direction === "DECLINING";
          default:
            return true;
        }
      })
    : [];

  if (clientFilteringActive && sortBy !== "default") {
    filteredIntelRows.sort((a, b) => {
      switch (sortBy) {
        case "brier_skill":
          return (b.brier_skill ?? -Infinity) - (a.brier_skill ?? -Infinity) || b.forecasts - a.forecasts;
        case "hit_rate":
          return (b.outcome_hit_rate ?? -Infinity) - (a.outcome_hit_rate ?? -Infinity) || b.forecasts - a.forecasts;
        case "forecasts":
          return b.forecasts - a.forecasts;
        case "avg_goals":
          return (b.entertainment.avg_goals ?? -Infinity) - (a.entertainment.avg_goals ?? -Infinity);
        case "coverage":
          return b.coverage.coverage_score - a.coverage.coverage_score;
        default:
          return 0;
      }
    });
  }

  const pagination = performanceData?.pagination;
  const page = pagination?.page ?? 1;
  const totalItems = pagination?.total_items ?? 0;
  const totalPages = pagination?.total_pages ?? 0;
  const firstItem = pagination ? (page - 1) * pagination.page_size + 1 : 1;
  const lastItem = firstItem + baseRows.length - 1;

  return (
    <section aria-labelledby="league-explorer-heading" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <span className="font-mono text-[10px] text-[var(--primary)] uppercase">Full League Explorer</span>
          <h2 id="league-explorer-heading" className="text-lg font-semibold text-[var(--ink)]">
            All Tracked Competitions
          </h2>
        </div>

        <div className="flex flex-wrap gap-1" role="group" aria-label="Quick league filters">
          {QUICK_FILTERS.map((qf) => (
            <button
              key={qf.id}
              type="button"
              aria-pressed={quickFilter === qf.id}
              onClick={() => setQuickFilter(qf.id)}
              className={`rounded-xs border px-2.5 py-1 font-mono text-[10px] transition-colors focus-visible:outline-2 focus-visible:outline-[var(--secondary)] ${
                quickFilter === qf.id
                  ? "border-[var(--primary)] bg-[var(--primary)] font-bold text-[#003824]"
                  : "border-[var(--highest)] bg-[var(--container)] text-[var(--muted)] hover:text-[var(--ink)]"
              }`}
            >
              {qf.label}
            </button>
          ))}
        </div>
      </div>

      <div className="flex flex-wrap items-end gap-3 rounded-xs border border-[var(--high)] bg-[var(--low)] p-2.5">
        <label className="grid min-w-[200px] flex-1 gap-1 font-mono text-[10px] text-[var(--outline)] uppercase">
          Search league or country
          <input
            type="search"
            placeholder="e.g. Premier, Spain"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="h-8 rounded-xs border border-[var(--highest)] bg-[var(--lowest)] px-2.5 font-sans text-xs text-[var(--ink)]"
          />
        </label>
        <label className="grid min-w-[170px] gap-1 font-mono text-[10px] text-[var(--outline)] uppercase">
          Sort by
          <select
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as ExplorerSort)}
            className="h-8 rounded-xs border border-[var(--highest)] bg-[var(--lowest)] px-2 font-sans text-xs text-[var(--ink)]"
          >
            <option value="default">Default (Region)</option>
            <option value="brier_skill">Brier skill</option>
            <option value="hit_rate">1X2 hit rate</option>
            <option value="forecasts">Settled forecasts</option>
            <option value="avg_goals">Goals per match</option>
            <option value="coverage">Data coverage</option>
          </select>
        </label>
      </div>

      <div className="filter-strip rounded-xs border border-[var(--high)]">
        <label>
          Continent
          <select value={filters.continent} onChange={(event) => setFilters({ ...filters, continent: event.target.value, country: "", competition: "" })}>
            <option value="">All</option>
            {continents.map((item) => <option key={item}>{item}</option>)}
          </select>
        </label>
        <label>
          Country
          <select value={filters.country} onChange={(event) => setFilters({ ...filters, country: event.target.value, competition: "" })}>
            <option value="">All</option>
            {countries.map((item) => <option key={item}>{item}</option>)}
          </select>
        </label>
        <label>
          League
          <select value={filters.competition} onChange={(event) => update("competition", event.target.value)}>
            <option value="">All</option>
            {leagues.map((item) => <option key={item.id} value={item.id}>{formatCompetitionDisplayName(item.country, item.name)}</option>)}
          </select>
        </label>
        <label>
          Forecast horizon
          <select value={filters.horizon} onChange={(event) => update("horizon", event.target.value)}>
            {["LATEST", "7D", "3D", "24H", "6H", "1H", "15M"].map((item) => <option key={item}>{item}</option>)}
          </select>
        </label>
        <label>
          Rating
          <select value={filters.rating} onChange={(event) => update("rating", event.target.value)}>
            <option value="">All</option>
            {["UNRATED", "WATCH", "GOOD", "STRONG"].map((item) => <option key={item}>{item}</option>)}
          </select>
        </label>
        <label>
          Minimum forecasts
          <input type="number" min="0" value={filters.minimum_forecasts} onChange={(event) => update("minimum_forecasts", event.target.value)} />
        </label>
      </div>

      {clientFilteringActive ? (
        <section className="panel" aria-busy={refreshing}>
          {filteredIntelRows.length === 0 ? (
            <div className="p-4 text-center text-xs text-[var(--muted)]">
              No competitions match your current search or quick filter.{" "}
              <button
                type="button"
                onClick={() => {
                  setQuickFilter("all");
                  setSearch("");
                  setSortBy("default");
                }}
                className="text-[var(--primary)] underline"
              >
                Reset quick filters
              </button>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0}>
              <table>
                <caption className="sr-only">Filtered league intelligence results</caption>
                <thead>
                  <tr>
                    <th>League</th>
                    <th>Rating</th>
                    <th>Forecasts</th>
                    <th>1X2</th>
                    <th>Brier Skill</th>
                    <th>Brier</th>
                    <th>Avg Goals</th>
                    <th>Coverage</th>
                    <th>Freshness</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredIntelRows.map((item) => (
                    <tr key={item.competition_id}>
                      <th scope="row">
                        <small>{item.continent}</small>
                        <br />
                        <button
                          type="button"
                          onClick={() => onSelectLeague(item.competition_id)}
                          className="text-left hover:text-[var(--primary)] hover:underline"
                        >
                          {formatCompetitionDisplayName(item.country, item.league)}
                        </button>
                      </th>
                      <td>
                        <span className={`rating ${item.rating.toLowerCase()}`}>
                          {item.report_status === "PENDING"
                            ? "Report pending"
                            : item.report_status === "FAILED"
                              ? "Report failed; retry scheduled"
                              : item.rating}
                        </span>
                      </td>
                      <td>{item.forecasts}</td>
                      <td>{formatPercent(item.outcome_hit_rate)}</td>
                      <td>{formatSkill(item.brier_skill)}</td>
                      <td>{formatBrier(item.brier)}</td>
                      <td>{item.entertainment.avg_goals !== null ? item.entertainment.avg_goals.toFixed(2) : "—"}</td>
                      <td>{formatPercent(item.coverage.settled_forecast_coverage, 0)}</td>
                      <td>{formatFreshness(item.coverage.freshness_days)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : baseRows.length > 0 && pagination ? (
        <section className="panel" aria-busy={refreshing}>
          <div className="table-scroll" tabIndex={0}>
            <table>
              <caption className="sr-only">League performance results</caption>
              <thead>
                <tr>
                  <th>League</th>
                  <th>Rating</th>
                  <th>Forecasts</th>
                  <th>1X2</th>
                  <th>Top-3 Categories</th>
                  <th>Top-5 Categories</th>
                  <th>Brier</th>
                  <th>Log Loss</th>
                  <th>Recent</th>
                  <th>Avg Goals</th>
                </tr>
              </thead>
              <tbody>
                {baseRows.map((item) => {
                  const intel = intelById.get(item.competition_id);
                  return (
                    <tr key={item.competition_id}>
                      <th scope="row">
                        <small>{item.continent}</small>
                        <br />
                        <button
                          type="button"
                          onClick={() => onSelectLeague(item.competition_id)}
                          className="text-left hover:text-[var(--primary)] hover:underline"
                        >
                          {formatCompetitionDisplayName(item.country, item.league)}
                        </button>
                      </th>
                      <td>
                        <span className={`rating ${item.rating.toLowerCase()}`}>
                          {item.report_status === "PENDING"
                            ? "Report pending"
                            : item.report_status === "FAILED"
                              ? "Report failed; retry scheduled"
                              : item.rating}
                        </span>
                      </td>
                      <td>{item.forecasts}</td>
                      <td>{metric(item.outcome_hit_rate, true)}</td>
                      <td>{metric(item.top_three_score_rate, true)}</td>
                      <td>{metric(item.top_five_score_rate, true)}</td>
                      <td>{metric(item.brier)}</td>
                      <td>{metric(item.log_loss)}</td>
                      <td>{metric(item.latest_fifty_brier)}</td>
                      <td>
                        {intel && intel.entertainment.avg_goals !== null
                          ? intel.entertainment.avg_goals.toFixed(2)
                          : "—"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <nav className="table-pagination" aria-label="Performance table pagination">
            <label>
              Rows per page
              <select disabled={refreshing} value={pageSize} onChange={(event) => setPageSize(Number(event.target.value) as 20 | 50 | 100)}>
                <option value="20">20</option>
                <option value="50">50</option>
                <option value="100">100</option>
              </select>
            </label>
            <p aria-live="polite">Showing {firstItem}–{lastItem} of {totalItems} · Page {page} of {totalPages}</p>
            <div>
              <button type="button" disabled={refreshing || page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
              <button type="button" disabled={refreshing || page >= totalPages} onClick={() => setPage(page + 1)}>Next</button>
            </div>
          </nav>
        </section>
      ) : null}
    </section>
  );
}

function metric(value: number | null, percentage = false) {
  return value === null ? "—" : percentage ? `${(value * 100).toFixed(1)}%` : value.toFixed(3);
}
