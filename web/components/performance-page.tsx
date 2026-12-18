"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { CompetitionIntelligence, LeagueIntelligence } from "@/lib/contracts";
import { useResource } from "@/hooks/use-resource";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import { LiveUpdateStatus } from "@/components/live-update-status";
import { EmptyState, ResourceError, ResourceLoading } from "@/components/resource-state";
import {
  deriveIntelligenceFromPerformance,
  type ExplorerSort,
  type QuickFilter,
  type RankingPerspective,
} from "@/lib/league-intelligence";
import { ExecutiveKpis } from "@/components/performance/executive-kpis";
import { TopTenLeaderboard } from "@/components/performance/top-ten-leaderboard";
import { IntelligenceCharts } from "@/components/performance/intelligence-charts";
import { LeagueDetailDrawer } from "@/components/performance/league-detail-drawer";
import { ActionableInsights } from "@/components/performance/actionable-insights";
import { LeagueExplorer, type PerformanceFiltersState } from "@/components/performance/league-explorer";

export function PerformancePage() {
  const [filters, setFilters] = useState<PerformanceFiltersState>({
    continent: "",
    country: "",
    competition: "",
    rating: "",
    horizon: "LATEST",
    minimum_forecasts: "0",
  });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<20 | 50 | 100>(20);
  const [perspective, setPerspective] = useState<RankingPerspective>("prediction");
  const [quickFilter, setQuickFilter] = useState<QuickFilter>("all");
  const [search, setSearch] = useState("");
  const [sortBy, setSortBy] = useState<ExplorerSort>("default");
  const [selectedLeagueId, setSelectedLeagueId] = useState<string | null>(null);
  const [comparedIds, setComparedIds] = useState<string[]>([]);
  const [detail, setDetail] = useState<CompetitionIntelligence | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const detailRef = useRef<HTMLDivElement | null>(null);

  const competitionLoad = useCallback((signal: AbortSignal) => api.competitions(new URLSearchParams(), signal), []);
  const competitions = useResource("performance-competitions", competitionLoad);

  const query = useMemo(() => filterQuery(filters, page, pageSize), [filters, page, pageSize]);
  const performanceLoad = useCallback(async (signal: AbortSignal) => {
    const data = await api.performanceList(query, signal);
    if (!signal.aborted && data.pagination.page !== page) setPage(data.pagination.page);
    return data;
  }, [query, page]);
  const performance = useResource(`performance-${query}`, performanceLoad);

  const intelQuery = useMemo(() => {
    const q = new URLSearchParams();
    if (filters.horizon && filters.horizon !== "LATEST") q.set("horizon", filters.horizon);
    return q;
  }, [filters.horizon]);

  const intelligenceLoad = useCallback(
    async (signal: AbortSignal): Promise<LeagueIntelligence | null> => {
      try {
        return await api.leagueIntelligence(intelQuery, signal);
      } catch (err) {
        if (signal.aborted) throw err;
        return null;
      }
    },
    [intelQuery],
  );
  const intelligenceResource = useResource(`performance-intel-${intelQuery}`, intelligenceLoad);

  // Published report changes reload the current page once per burst.
  const reload = useCoalesced(() => {
    performance.retry();
    intelligenceResource.retry();
  }, 1000);
  const checkpoint = intelligenceResource.data?.checkpoint ?? performance.data?.checkpoint ?? null;
  useLiveScope("reports", checkpoint, {
    onChange: (event) => { if (event.invalidates.includes("performance")) reload(); },
    onReset: reload,
  });

  const resolvedIntelligence = useMemo<LeagueIntelligence | null>(() => {
    if (intelligenceResource.data) return intelligenceResource.data;
    if (performance.data && performance.data.performance.length > 0) {
      return deriveIntelligenceFromPerformance(
        performance.data.performance,
        competitions.data ?? [],
        filters.horizon,
      );
    }
    return null;
  }, [intelligenceResource.data, performance.data, competitions.data, filters.horizon]);

  const loadLeagueDetail = useCallback(
    async (competitionId: string, signal?: AbortSignal) => {
      setDetailLoading(true);
      setDetailError(null);
      try {
        const q = new URLSearchParams();
        if (filters.horizon && filters.horizon !== "LATEST") q.set("horizon", filters.horizon);
        const result = await api.competitionIntelligence(competitionId, q, signal);
        if (!signal?.aborted) setDetail(result);
      } catch (err) {
        if (!signal?.aborted) {
          setDetail(null);
          setDetailError(err instanceof Error ? err.message : "Failed to load competition intelligence");
        }
      } finally {
        if (!signal?.aborted) setDetailLoading(false);
      }
    },
    [filters.horizon],
  );

  useEffect(() => {
    if (!selectedLeagueId) {
      setDetail(null);
      setDetailError(null);
      return;
    }
    const controller = new AbortController();
    void loadLeagueDetail(selectedLeagueId, controller.signal);
    return () => controller.abort();
  }, [selectedLeagueId, loadLeagueDetail]);

  const handleSelectLeague = (competitionId: string) => {
    setSelectedLeagueId(competitionId);
    detailRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
  };

  const handleToggleCompare = (competitionId: string) => {
    setComparedIds((prev) =>
      prev.includes(competitionId)
        ? prev.filter((id) => id !== competitionId)
        : prev.length >= 4
          ? [...prev.slice(1), competitionId]
          : [...prev, competitionId],
    );
  };

  const updateFilters = (value: PerformanceFiltersState) => { setPage(1); setFilters(value); };
  const updatePageSize = (value: 20 | 50 | 100) => { setPage(1); setPageSize(value); };

  const selectedFallbackRow =
    resolvedIntelligence?.leagues.find((l) => l.competition_id === selectedLeagueId) ?? null;

  return (
    <div className="page space-y-4">
      <header className="page-heading flex flex-wrap items-start justify-between gap-3">
        <div>
          <small>League Intelligence Dashboard</small>
          <h1>League-level performance</h1>
          <p>
            Primary league grades use Composite League Performance Score (LPS = 30% adjusted 1X2 + 70% adjusted fixture-balanced High Probability markets). LPS is a historical performance index, not a match-outcome probability.
          </p>
        </div>
        {performance.data && (
          <div className="shrink-0">
            <LiveUpdateStatus available={checkpoint !== null} onRefresh={reload} />
          </div>
        )}
      </header>

      {competitions.error && <ResourceError message={competitions.error} retry={competitions.retry} />}
      {performance.loading && !resolvedIntelligence && <ResourceLoading label="Calculating league intelligence" />}
      {performance.error && <ResourceError message={performance.error} retry={performance.retry} />}

      {resolvedIntelligence && (
        <>
          <ExecutiveKpis
            summary={resolvedIntelligence.summary}
            onSelectLeague={handleSelectLeague}
            onApplyQuickFilter={(qf) => setQuickFilter(qf)}
            onSelectPerspective={(p) => setPerspective(p)}
          />

          <TopTenLeaderboard
            intelligence={resolvedIntelligence}
            perspective={perspective}
            onPerspectiveChange={setPerspective}
            selectedLeagueId={selectedLeagueId}
            onSelectLeague={handleSelectLeague}
            comparedIds={comparedIds}
            onToggleCompare={handleToggleCompare}
          />

          {selectedLeagueId && (
            <div ref={detailRef}>
              <LeagueDetailDrawer
                competitionId={selectedLeagueId}
                detail={detail}
                fallbackRow={selectedFallbackRow}
                allLeagues={resolvedIntelligence.leagues}
                loading={detailLoading}
                error={detailError}
                onRetry={() => void loadLeagueDetail(selectedLeagueId)}
                onClose={() => setSelectedLeagueId(null)}
              />
            </div>
          )}

          <IntelligenceCharts
            intelligence={resolvedIntelligence}
            comparedIds={comparedIds}
            onSelectLeague={handleSelectLeague}
          />

          <ActionableInsights
            insights={resolvedIntelligence.insights}
            unavailableMetrics={resolvedIntelligence.unavailable_metrics}
            onSelectLeague={handleSelectLeague}
          />
        </>
      )}

      {performance.data?.performance.length === 0 && (
        <EmptyState
          title="No leagues match these filters"
          detail="Performance appears only after an immutable pre-kickoff forecast has a stored completed result."
        />
      )}

      <LeagueExplorer
        filters={filters}
        setFilters={updateFilters}
        competitions={competitions.data ?? []}
        performanceData={performance.data}
        intelligenceRows={resolvedIntelligence?.leagues ?? []}
        quickFilter={quickFilter}
        setQuickFilter={setQuickFilter}
        search={search}
        setSearch={setSearch}
        sortBy={sortBy}
        setSortBy={setSortBy}
        pageSize={pageSize}
        setPageSize={updatePageSize}
        setPage={setPage}
        refreshing={performance.refreshing}
        onSelectLeague={handleSelectLeague}
      />

      <details className="panel performance-note">
        <summary className="cursor-pointer text-sm font-semibold focus-visible:outline-2 focus-visible:outline-[var(--secondary)]">
          <h2 className="inline">How ratings work</h2>
        </summary>
        <p className="mt-3">
          Composite League Performance Score (composite-lps-v1) combines adjusted 1X2 team-result accuracy (30% weight) with adjusted fixture-balanced High Probability market performance (70% weight): LPS = (0.30 × T) + (0.70 × H), where each component uses Bayesian prior shrinkage R = (S + kP) / (N + k) with k = 20 and its own portfolio prior P. Qualified composite grades require at least 20 settled 1X2 fixtures and 20 settled HP fixtures; missing components are never treated as 0% or silently reweighted. Policy pre-match-revisions-v2 remains the underlying source for 1X2, Brier, and Log Loss metrics. LPS is a historical performance index, not a prediction probability or betting advice.
        </p>
      </details>
    </div>
  );
}

function filterQuery(filters: PerformanceFiltersState, page: number, pageSize: number) {
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  Object.entries(filters).forEach(([key, value]) => {
    if (value && !(key === "minimum_forecasts" && value === "0")) query.set(key, value);
  });
  return query;
}
