"use client";

import { useCallback, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type { Competition, Performance, PerformancePage as PerformancePageData } from "@/lib/contracts";
import { useResource } from "@/hooks/use-resource";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import { LiveUpdateStatus } from "@/components/live-update-status";
import { EmptyState, ResourceError, ResourceLoading } from "@/components/resource-state";
import { formatCompetitionDisplayName } from "@/lib/competition-display";

type Filters = { continent: string; country: string; competition: string; rating: string; horizon: string; minimum_forecasts: string };

export function PerformancePage() {
  const [filters, setFilters] = useState<Filters>({ continent: "", country: "", competition: "", rating: "", horizon: "LATEST", minimum_forecasts: "0" });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<20 | 50 | 100>(20);
  const competitionLoad = useCallback((signal: AbortSignal) => api.competitions(new URLSearchParams(), signal), []);
  const competitions = useResource("performance-competitions", competitionLoad);
  const query = useMemo(() => filterQuery(filters, page, pageSize), [filters, page, pageSize]);
  const performanceLoad = useCallback(async (signal: AbortSignal) => {
    const data = await api.performanceList(query, signal);
    if (!signal.aborted && data.pagination.page !== page) setPage(data.pagination.page);
    return data;
  }, [query, page]);
  const performance = useResource(`performance-${query}`, performanceLoad);
  // Published report changes reload the current page once per burst.
  const reload = useCoalesced(performance.retry, 1000);
  const checkpoint = performance.data?.checkpoint ?? null;
  useLiveScope("reports", checkpoint, {
    onChange: (event) => { if (event.invalidates.includes("performance")) reload(); },
    onReset: reload,
  });
  const updateFilters = (value: Filters) => { setPage(1); setFilters(value); };
  const updatePageSize = (value: 20 | 50 | 100) => { setPage(1); setPageSize(value); };

  return <div className="page">
    <header className="page-heading"><div><small>Model monitoring</small><h1>League-level performance</h1><p>Results from settled pre-kickoff forecasts. Ratings require 50 matches.</p></div></header>
    <PerformanceFilters filters={filters} setFilters={updateFilters} competitions={competitions.data ?? []} />
    {performance.data && <p className="fixture-count"><LiveUpdateStatus available={checkpoint !== null} onRefresh={performance.retry} /></p>}
    {competitions.error && <ResourceError message={competitions.error} retry={competitions.retry} />}
    {performance.loading && <ResourceLoading label="Calculating league performance" />}
    {performance.error && <ResourceError message={performance.error} retry={performance.retry} />}
    {performance.data?.performance.length === 0 && <EmptyState title="No leagues match these filters" detail="Performance appears only after an immutable pre-kickoff forecast has a stored completed result." />}
    {performance.data?.performance.length ? <PerformanceTable
      data={performance.data}
      pageSize={pageSize}
      refreshing={performance.refreshing}
      setPage={setPage}
      setPageSize={updatePageSize}
    /> : null}
    <details className="panel performance-note"><summary className="cursor-pointer text-sm font-semibold focus-visible:outline-2 focus-visible:outline-[var(--secondary)]"><h2 className="inline">How ratings work</h2></summary><p className="mt-3">Policy pre-match-revisions-v2 counts each verified regulation-time fixture once. LATEST uses the latest strictly pre-kickoff revision; fixed horizons use the latest revision available by that cutoff. Prior outcomes must be known by each forecast’s knowledge cutoff. Top-3 and Top-5 count score categories, including 5+. Aggregated categories never count as exact scores. UNRATED means fewer than 50 eligible fixtures. WATCH, GOOD, and STRONG use the frozen league-comparison rule. Ratings describe forecast performance, not betting advice.</p></details>
  </div>;
}

function PerformanceFilters({ filters, setFilters, competitions }: { filters: Filters; setFilters: (value: Filters) => void; competitions: Competition[] }) {
  const update = (name: keyof Filters, value: string) => setFilters({ ...filters, [name]: value });
  const continents = [...new Set(competitions.map((item) => item.continent))].sort();
  const countries = [...new Set(competitions.filter((item) => !filters.continent || item.continent === filters.continent).map((item) => item.country))].sort();
  const leagues = competitions.filter((item) => (!filters.continent || item.continent === filters.continent) && (!filters.country || item.country === filters.country));
  return <div className="filter-strip">
    <label>Continent<select value={filters.continent} onChange={(event) => setFilters({ ...filters, continent: event.target.value, country: "", competition: "" })}><option value="">All</option>{continents.map((item) => <option key={item}>{item}</option>)}</select></label>
    <label>Country<select value={filters.country} onChange={(event) => setFilters({ ...filters, country: event.target.value, competition: "" })}><option value="">All</option>{countries.map((item) => <option key={item}>{item}</option>)}</select></label>
    <label>League<select value={filters.competition} onChange={(event) => update("competition", event.target.value)}><option value="">All</option>{leagues.map((item) => <option key={item.id} value={item.id}>{formatCompetitionDisplayName(item.country, item.name)}</option>)}</select></label>
    <label>Forecast horizon<select value={filters.horizon} onChange={(event) => update("horizon", event.target.value)}>{["LATEST", "7D", "3D", "24H", "6H", "1H", "15M"].map((item) => <option key={item}>{item}</option>)}</select></label>
    <label>Rating<select value={filters.rating} onChange={(event) => update("rating", event.target.value)}><option value="">All</option>{["UNRATED", "WATCH", "GOOD", "STRONG"].map((item) => <option key={item}>{item}</option>)}</select></label>
    <label>Minimum forecasts<input type="number" min="0" value={filters.minimum_forecasts} onChange={(event) => update("minimum_forecasts", event.target.value)} /></label>
  </div>;
}

type PerformanceTableProps = {
  data: PerformancePageData;
  pageSize: 20 | 50 | 100;
  refreshing: boolean;
  setPage: (page: number) => void;
  setPageSize: (pageSize: 20 | 50 | 100) => void;
};

function PerformanceTable({ data, pageSize, refreshing, setPage, setPageSize }: PerformanceTableProps) {
  const { page, total_items: totalItems, total_pages: totalPages } = data.pagination;
  const firstItem = (page - 1) * data.pagination.page_size + 1;
  const lastItem = firstItem + data.performance.length - 1;
  return <section className="panel" aria-busy={refreshing}>
    <div className="table-scroll" tabIndex={0}><table><caption className="sr-only">League performance results</caption><thead><tr><th>League</th><th>Rating</th><th>Forecasts</th><th>1X2</th><th>Top-3 Categories</th><th>Top-5 Categories</th><th>Brier</th><th>Log Loss</th><th>Recent</th></tr></thead><tbody>{data.performance.map((item: Performance) => <tr key={item.competition_id}><th scope="row"><small>{item.continent}</small><br />{formatCompetitionDisplayName(item.country, item.league)}</th><td><span className={`rating ${item.rating.toLowerCase()}`}>{item.report_status === "PENDING" ? "Report pending" : item.report_status === "FAILED" ? "Report failed; retry scheduled" : item.rating}</span></td><td>{item.forecasts}</td><td>{metric(item.outcome_hit_rate, true)}</td><td>{metric(item.top_three_score_rate, true)}</td><td>{metric(item.top_five_score_rate, true)}</td><td>{metric(item.brier)}</td><td>{metric(item.log_loss)}</td><td>{metric(item.latest_fifty_brier)}</td></tr>)}</tbody></table></div>
    <nav className="table-pagination" aria-label="Performance table pagination">
      <label>Rows per page<select disabled={refreshing} value={pageSize} onChange={(event) => setPageSize(Number(event.target.value) as 20 | 50 | 100)}><option value="20">20</option><option value="50">50</option><option value="100">100</option></select></label>
      <p aria-live="polite">Showing {firstItem}–{lastItem} of {totalItems} · Page {page} of {totalPages}</p>
      <div><button type="button" disabled={refreshing || page <= 1} onClick={() => setPage(page - 1)}>Previous</button><button type="button" disabled={refreshing || page >= totalPages} onClick={() => setPage(page + 1)}>Next</button></div>
    </nav>
  </section>;
}

function metric(value: number | null, percentage = false) { return value === null ? "—" : percentage ? `${(value * 100).toFixed(1)}%` : value.toFixed(3); }
function filterQuery(filters: Filters, page: number, pageSize: number) { const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) }); Object.entries(filters).forEach(([key, value]) => { if (value && !(key === "minimum_forecasts" && value === "0")) query.set(key, value); }); return query; }
