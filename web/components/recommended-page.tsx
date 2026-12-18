"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type {
  Fixture,
  ProbabilityOnlyFixture,
  RecommendedDayResponse,
  RecommendedFeaturePick,
  RecommendedFixtureCard,
  RecommendedOddsProviderStatus,
  RecommendedSelection,
} from "@/lib/contracts";
import { DISPLAY_TIME_ZONE, dayLabel, displayDay, isDateOnlyKickoff, validDay } from "@/lib/display-date";
import {
  isFinalSettlementStatus,
  MarketOutcomeBadge,
  marketOutcomeCardClasses,
} from "@/components/market-outcome-indicator";
import { EmptyState, ResourceError, ResourceLoading } from "@/components/resource-state";
import { TeamName } from "@/components/team-name";

type SortMode = "published_order" | "highest_odds" | "estimated_ev" | "kickoff" | "competition";
type RecommendedTab = "standard" | "one_per_feature";

function shiftDay(day: string, delta: number): string {
  const base = Date.parse(`${day}T00:00:00Z`);
  if (!Number.isFinite(base)) return displayDay();
  return new Date(base + delta * 86_400_000).toISOString().slice(0, 10);
}

function formatTime(iso: string): string {
  if (isDateOnlyKickoff(iso)) return "Time TBC";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: DISPLAY_TIME_ZONE,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(iso));
}

function formatStamp(iso: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: DISPLAY_TIME_ZONE,
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(iso));
}

function maxCardOdds(card: RecommendedFixtureCard): number {
  return card.selections.reduce((best, s) => Math.max(best, s.decimal_odds), 0);
}

function maxCardEV(card: RecommendedFixtureCard): number {
  return card.selections.reduce((best, s) => Math.max(best, s.estimated_ev_pct), -1000);
}

function providerAlertMessage(provider: RecommendedOddsProviderStatus): { title: string; detail: string } | null {
  if (provider.status === "OK") return null;
  switch (provider.status) {
    case "EXPIRED":
      return {
        title: "SportyBet NG Direct feed unavailable",
        detail: "SportyBet NG odds could not be verified. MatchForge predictions and High Probability Markets continue operating normally below.",
      };
    case "AUTH_FAILED":
    case "UNCONFIGURED":
      return {
        title: "SportyBet NG Direct unconfigured",
        detail: "SportyBet NG Direct odds retrieval is currently unavailable. Probability-qualified fixtures are listed separately without verified odds.",
      };
    case "RATE_LIMITED":
      return {
        title: "SportyBet NG rate limit reached",
        detail: "Too many odds requests in a short window. Please wait a moment before refreshing.",
      };
    default:
      return {
        title: "SportyBet NG odds temporarily unavailable",
        detail: provider.message ?? "SportyBet NG Direct did not return live prices. Probability-qualified fixtures remain available below.",
      };
  }
}

export function RecommendedPage() {
  const [date, setDate] = useState<string>(() => displayDay());
  const [activeTab, setActiveTab] = useState<RecommendedTab>("standard");
  const [sortMode, setSortMode] = useState<SortMode>("published_order");
  const [competitionFilter, setCompetitionFilter] = useState<string>("ALL");
  const [showProbOnly, setShowProbOnly] = useState<boolean>(false);
  const [data, setData] = useState<RecommendedDayResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [evaluating, setEvaluating] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const fetchDay = useCallback((targetDate: string, forceRefresh = false, signal?: AbortSignal) => {
    const query = new URLSearchParams({
      date: targetDate,
      timezone: DISPLAY_TIME_ZONE,
      ...(forceRefresh ? { refresh: "true" } : {}),
    });
    return api.recommendedDay(query, signal);
  }, []);

  const loadDay = useCallback(async (targetDate: string, forceRefresh = false, signal?: AbortSignal) => {
    if (!validDay(targetDate)) return;
    try {
      const result = await fetchDay(targetDate, forceRefresh, signal);
      setData(result);
      setCompetitionFilter("ALL");
      setError(null);
    } catch (err) {
      if ((err as { name?: string })?.name === "AbortError") return;
      setError(err instanceof Error ? err.message : "Failed to load recommended picks.");
    } finally {
      if (!signal?.aborted) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, [fetchDay]);

  const selectDate = useCallback((next: string) => {
    if (!validDay(next) || next === date) return;
    setLoading(true);
    setError(null);
    setDate(next);
  }, [date]);

  const handleRefresh = useCallback(() => {
    setRefreshing(true);
    setError(null);
    void loadDay(date, true);
  }, [date, loadDay]);

  const handleEvaluate = useCallback(async () => {
    if (evaluating || !validDay(date)) return;
    setEvaluating(true);
    setError(null);
    try {
      const result = await api.evaluateRecommendedDay({
        date,
        timezone: DISPLAY_TIME_ZONE,
      });
      setData(result);
      setCompetitionFilter("ALL");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to evaluate recommendations.");
    } finally {
      setEvaluating(false);
    }
  }, [date, evaluating]);

  useEffect(() => {
    if (!validDay(date)) return;
    const controller = new AbortController();
    fetchDay(date, false, controller.signal)
      .then((result) => {
        setData(result);
        setCompetitionFilter("ALL");
        setError(null);
      })
      .catch((err) => {
        if ((err as { name?: string })?.name === "AbortError") return;
        setError(err instanceof Error ? err.message : "Failed to load recommended picks.");
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
          setRefreshing(false);
        }
      });
    return () => controller.abort();
  }, [date, fetchDay]);

  const competitions = useMemo(() => {
    if (!data) return [];
    const seen = new Map<string, string>();
    for (const card of data.fixtures) {
      seen.set(card.competition.id, card.competition.name);
    }
    for (const fp of data.feature_picks) {
      seen.set(fp.competition.id, fp.competition.name);
    }
    return Array.from(seen.entries())
      .map(([id, name]) => ({ id, name }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [data]);

  const visibleFeaturePicks = useMemo(() => {
    if (!data) return [];
    return competitionFilter === "ALL"
      ? data.feature_picks
      : data.feature_picks.filter((fp) => fp.competition.id === competitionFilter);
  }, [data, competitionFilter]);

  const visibleFixtures = useMemo(() => {
    if (!data) return [];
    const filtered = competitionFilter === "ALL"
      ? data.fixtures
      : data.fixtures.filter((c) => c.competition.id === competitionFilter);

    const copy = [...filtered];
    if (sortMode === "published_order") {
      return copy;
    }
    copy.sort((a, b) => {
      switch (sortMode) {
        case "estimated_ev":
          return maxCardEV(b) - maxCardEV(a);
        case "kickoff":
          return Date.parse(a.fixture.kickoff_at) - Date.parse(b.fixture.kickoff_at);
        case "competition": {
          const cmp = a.competition.name.localeCompare(b.competition.name);
          return cmp !== 0 ? cmp : maxCardOdds(b) - maxCardOdds(a);
        }
        case "highest_odds":
        default:
          return maxCardOdds(b) - maxCardOdds(a);
      }
    });
    return copy;
  }, [data, competitionFilter, sortMode]);

  const providerAlert = data ? providerAlertMessage(data.odds_provider) : null;
  const snapshotStatus = data?.snapshot_status;
  const isNotEvaluated = snapshotStatus === "NOT_EVALUATED" || snapshotStatus === "NOT_STARTED";
  const isGenerating = snapshotStatus === "GENERATING";
  const isFailed = snapshotStatus === "FAILED";
  const isPublishedEmpty = snapshotStatus === "PUBLISHED_EMPTY";
  const isPublished = Boolean(data) && !isNotEvaluated && !isGenerating && !isFailed && !isPublishedEmpty;

  return (
    <section className="mx-auto max-w-6xl space-y-5 px-4 py-6 sm:px-6">
      <header className="flex flex-col gap-4 border-b border-mf-high pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="font-mono text-xs uppercase tracking-wider text-mf-primary">
            High Probability Markets · SportyBet NG (Direct)
          </p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-mf-ink">
            Recommended Daily Picks
          </h1>
          <p className="mt-1 text-sm text-mf-muted">
            {activeTab === "standard"
              ? `Probability-first, contradiction-aware selections (up to two per fixture) from MatchForge's ${data ? `${data.global_default_threshold_pct.toFixed(0)}%+` : "80%+"} qualifying markets · Min odds ${(data?.min_recommended_odds ?? 1.08).toFixed(2)}+.`
              : `Single strongest qualifying prediction per feature for the selected match day · Min odds ${(data?.min_recommended_odds ?? 1.08).toFixed(2)}+.`}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="rounded border border-mf-high bg-mf-container px-2.5 py-1.5 text-xs font-medium text-mf-ink hover:bg-mf-high"
            onClick={() => selectDate(shiftDay(date, -1))}
            aria-label="Previous day"
          >
            Prev
          </button>
          <input
            type="date"
            aria-label="Select match day"
            value={date}
            onChange={(e) => selectDate(e.target.value)}
            className="rounded border border-mf-high bg-mf-container px-2.5 py-1.5 font-mono text-xs text-mf-ink"
          />
          <button
            type="button"
            className="rounded border border-mf-high bg-mf-container px-2.5 py-1.5 text-xs font-medium text-mf-ink hover:bg-mf-high"
            onClick={() => selectDate(shiftDay(date, 1))}
            aria-label="Next day"
          >
            Next
          </button>
          <button
            type="button"
            className="rounded border border-mf-high bg-mf-low px-2.5 py-1.5 text-xs font-medium text-mf-ink hover:bg-mf-high"
            onClick={() => selectDate(displayDay())}
          >
            Today
          </button>
          {(isNotEvaluated || isFailed || isGenerating || evaluating) && (
            <button
              type="button"
              data-testid={isFailed ? "retry-evaluation-btn" : "evaluate-recommendations-btn"}
              disabled={evaluating || isGenerating || loading}
              onClick={() => void handleEvaluate()}
              className="rounded bg-mf-primary px-3 py-1.5 text-xs font-semibold text-mf-on-primary disabled:opacity-50"
            >
              {evaluating || isGenerating
                ? "Evaluating..."
                : isFailed
                  ? "Retry Evaluation"
                  : "Evaluate Recommendations"}
            </button>
          )}
          {isGenerating && !evaluating && (
            <button
              type="button"
              disabled={loading}
              onClick={() => void loadDay(date)}
              className="rounded border border-mf-high bg-mf-container px-2.5 py-1.5 text-xs font-medium text-mf-ink hover:bg-mf-high disabled:opacity-50"
            >
              Check status
            </button>
          )}
          {isPublished && (
            <button
              type="button"
              disabled={refreshing || loading}
              onClick={handleRefresh}
              className="rounded bg-mf-primary px-3 py-1.5 text-xs font-semibold text-mf-on-primary disabled:opacity-50"
            >
              {refreshing ? "Refreshing..." : "Refresh odds"}
            </button>
          )}
        </div>
      </header>

      {data && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <SummaryTile label="Match day" value={dayLabel(data.date)} mono={false} />
          <SummaryTile
            label="Recommended"
            value={`${data.summary.total_recommendations} picks · ${data.summary.recommended_fixtures} fixtures`}
          />
          <SummaryTile
            label="Qualifying evaluated"
            value={`${data.summary.qualifying_markets_evaluated} markets`}
          />
          <SummaryTile
            label="Odds source"
            value={`${data.odds_provider.bookmaker_name}${data.odds_provider.fetched_at ? ` · ${formatTime(data.odds_provider.fetched_at)}` : ""}`}
          />
        </div>
      )}

      {providerAlert && (
        <div
          role="alert"
          className="rounded-lg border border-amber-500/40 bg-amber-950/30 px-4 py-3 text-sm text-amber-100"
        >
          <strong className="font-semibold">{providerAlert.title}:</strong> {providerAlert.detail}
        </div>
      )}

      <div
        role="tablist"
        aria-label="Recommendation views"
        className="flex flex-wrap gap-2 border-b border-mf-high pb-2"
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "standard"}
          data-testid="tab-standard"
          onClick={() => setActiveTab("standard")}
          className={`rounded-lg px-3.5 py-2 text-xs font-semibold transition-colors ${
            activeTab === "standard"
              ? "bg-mf-primary text-mf-on-primary"
              : "border border-mf-high bg-mf-container text-mf-muted hover:text-mf-ink"
          }`}
        >
          Standard Recommendations
          {data ? ` (${data.summary.total_recommendations})` : ""}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "one_per_feature"}
          data-testid="tab-one-per-feature"
          onClick={() => setActiveTab("one_per_feature")}
          className={`rounded-lg px-3.5 py-2 text-xs font-semibold transition-colors ${
            activeTab === "one_per_feature"
              ? "bg-mf-primary text-mf-on-primary"
              : "border border-mf-high bg-mf-container text-mf-muted hover:text-mf-ink"
          }`}
        >
          One Pick per Feature
          {data ? ` (${data.feature_picks.length})` : ""}
        </button>
      </div>

      {data && (data.fixtures.length > 0 || data.feature_picks.length > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-mf-low px-3 py-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-3">
            {activeTab === "standard" && (
              <label className="flex items-center gap-2 text-mf-muted">
                <span>Sort by</span>
                <select
                  aria-label="Sort recommendations"
                  value={sortMode}
                  onChange={(e) => setSortMode(e.target.value as SortMode)}
                  className="rounded border border-mf-high bg-mf-container px-2 py-1 text-mf-ink"
                >
                  <option value="published_order">Published order</option>
                  <option value="highest_odds">Highest odds</option>
                  <option value="estimated_ev">Estimated EV</option>
                  <option value="kickoff">Kickoff time</option>
                  <option value="competition">Competition</option>
                </select>
              </label>
            )}
            <label className="flex items-center gap-2 text-mf-muted">
              <span>Competition</span>
              <select
                aria-label="Filter by competition"
                value={competitionFilter}
                onChange={(e) => setCompetitionFilter(e.target.value)}
                className="rounded border border-mf-high bg-mf-container px-2 py-1 text-mf-ink"
              >
                <option value="ALL">All competitions ({data.fixtures.length})</option>
                {competitions.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <span className="font-mono text-mf-muted">
            Policy v{data.policy_version}
            {data.published_at ? ` · Snapshot ${formatStamp(data.published_at)}` : ""} ·{" "}
            {activeTab === "standard" ? "Max 2 picks/fixture" : "Max 1 pick/feature"}
          </span>
        </div>
      )}

      {loading && !data && <ResourceLoading label="Loading saved recommendation snapshot" />}
      {loading && data && (
        <p role="status" className="text-xs text-mf-muted">
          Loading {date}…
        </p>
      )}
      {error && <ResourceError message={error} retry={() => void loadDay(date)} />}

      {data && isNotEvaluated && !loading && (
        <div
          data-testid="snapshot-not-evaluated"
          className="rounded-xl border border-mf-high bg-mf-container p-6 text-center"
        >
          <h2 className="text-base font-semibold text-mf-ink">Not yet evaluated</h2>
          <p className="mt-1 text-sm text-mf-muted">
            No recommendation snapshot has been published for {dayLabel(data.date)}. Wait until
            provider, prediction, and odds ingestion is complete, then click{" "}
            <span className="font-semibold text-mf-ink">Evaluate Recommendations</span>.
          </p>
          <button
            type="button"
            disabled={evaluating}
            onClick={() => void handleEvaluate()}
            className="mt-4 rounded bg-mf-primary px-4 py-2 text-xs font-semibold text-mf-on-primary disabled:opacity-50"
          >
            {evaluating ? "Evaluating..." : "Evaluate Recommendations"}
          </button>
        </div>
      )}

      {data && isGenerating && !loading && (
        <div
          data-testid="snapshot-generating"
          role="status"
          className="rounded-xl border border-mf-primary/40 bg-mf-container p-5 text-sm text-mf-ink"
        >
          <strong className="font-semibold">Evaluation in progress:</strong>{" "}
          {data.evaluation_started_at
            ? `Started at ${formatStamp(data.evaluation_started_at)}.`
            : "Evaluating eligible fixtures and markets."}{" "}
          Click <span className="font-semibold">Check status</span> to inspect progress without
          starting a duplicate evaluation.
        </div>
      )}

      {data && isFailed && !loading && (
        <div
          data-testid="snapshot-failed"
          role="alert"
          className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-5 text-sm text-rose-100"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <strong className="font-semibold">Evaluation failed:</strong>{" "}
              {data.failure_reason || "The previous evaluation could not complete."}
            </div>
            <button
              type="button"
              disabled={evaluating}
              onClick={() => void handleEvaluate()}
              className="rounded bg-mf-primary px-3 py-1.5 text-xs font-semibold text-mf-on-primary disabled:opacity-50"
            >
              {evaluating ? "Retrying..." : "Retry Evaluation"}
            </button>
          </div>
        </div>
      )}

      {data && isPublishedEmpty && !loading && (
        <div data-testid="snapshot-published-empty">
          <EmptyState
            title="Evaluated — no eligible recommendations"
            detail={
              data.summary.qualifying_fixtures === 0
                ? `Evaluation for ${dayLabel(data.date)} completed${data.published_at ? ` at ${formatStamp(data.published_at)}` : ""}, and no fixtures met MatchForge's qualifying probability thresholds.`
                : `Evaluation for ${dayLabel(data.date)} completed${data.published_at ? ` at ${formatStamp(data.published_at)}` : ""}, and no qualifying markets had valid fresh SportyBet NG odds.`
            }
          />
        </div>
      )}

      {activeTab === "standard" && isPublished && visibleFixtures.length === 0 && !loading && (
        <EmptyState
          title={
            data?.summary.qualifying_fixtures === 0
              ? "No qualifying High Probability Markets"
              : "No SportyBet NG verified recommendations"
          }
          detail={
            data?.summary.qualifying_fixtures === 0
              ? `No fixtures on ${data?.date ?? date} currently meet MatchForge's qualifying probability thresholds.`
              : "Qualifying High Probability Markets exist for this date, but no valid fresh SportyBet NG odds could be matched."
          }
        />
      )}

      {activeTab === "one_per_feature" && isPublished && visibleFeaturePicks.length === 0 && !loading && (
        <EmptyState
          title="No feature picks available"
          detail="No recommendation features had an eligible, contradiction-free SportyBet NG verified pick for this selection."
        />
      )}

      {activeTab === "one_per_feature" && visibleFeaturePicks.length > 0 && (
        <div className="grid gap-4 md:grid-cols-2" data-testid="feature-picks-grid">
          {visibleFeaturePicks.map((fp: RecommendedFeaturePick) => (
            <article
              key={`${fp.feature_key}-${fp.fixture.id}-${fp.selection.market_id}-${fp.selection.selection_key}`}
              data-testid="feature-pick-card"
              className="flex flex-col justify-between rounded-xl border border-mf-high bg-mf-container p-4 shadow-sm"
            >
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-mf-high pb-3">
                  <div>
                    <span className="inline-block rounded bg-mf-primary/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-mf-primary">
                      {fp.feature_label}
                    </span>
                    <p className="mt-1 text-xs text-mf-muted">{fp.selection_note}</p>
                  </div>
                  <span className="font-mono text-[11px] text-mf-muted">
                    1 of {fp.feature_candidate_count} eligible
                  </span>
                </div>
                <div className="mt-3">
                  <p className="text-xs font-medium text-mf-muted">
                    {fp.competition.name} · {formatTime(fp.fixture.kickoff_at)} ({DISPLAY_TIME_ZONE}) ·{" "}
                    <span className="font-mono">{fp.fixture.status}</span>
                    {isFinalSettlementStatus(fp.fixture.status) &&
                      fp.fixture.home_score !== null &&
                      fp.fixture.away_score !== null && (
                        <span className="ml-2 rounded bg-mf-high px-1.5 py-0.5 font-mono text-[11px] text-mf-ink">
                          FT {fp.fixture.home_score}–{fp.fixture.away_score}
                        </span>
                      )}
                  </p>
                  <h2 className="mt-1 flex flex-wrap items-center gap-2 text-base font-semibold text-mf-ink">
                    <TeamName team={fp.fixture.home} />
                    <span className="text-xs font-normal text-mf-muted">vs</span>
                    <TeamName team={fp.fixture.away} />
                  </h2>
                </div>
                <div className="mt-3">
                  <SelectionCard sel={fp.selection} fixture={fp.fixture} />
                </div>
              </div>
            </article>
          ))}
        </div>
      )}

      {activeTab === "standard" && (
        <div className="space-y-4">
          {visibleFixtures.map((card) => (
            <article
              key={card.fixture.id}
              data-testid={`recommended-fixture-${card.fixture.id}`}
              className="rounded-xl border border-mf-high bg-mf-container p-4 shadow-sm"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-mf-high pb-3">
                <div>
                  <p className="text-xs font-medium text-mf-muted">
                    {card.competition.name} · {formatTime(card.fixture.kickoff_at)} ({DISPLAY_TIME_ZONE}) ·{" "}
                    <span className="font-mono">{card.fixture.status}</span>
                    {isFinalSettlementStatus(card.fixture.status) &&
                      card.fixture.home_score !== null &&
                      card.fixture.away_score !== null && (
                        <span className="ml-2 rounded bg-mf-high px-1.5 py-0.5 font-mono text-[11px] text-mf-ink">
                          FT {card.fixture.home_score}–{card.fixture.away_score}
                        </span>
                      )}
                  </p>
                  <h2 className="mt-1 flex flex-wrap items-center gap-2 text-lg font-semibold text-mf-ink">
                    <TeamName team={card.fixture.home} />
                    <span className="text-sm font-normal text-mf-muted">vs</span>
                    <TeamName team={card.fixture.away} />
                  </h2>
                </div>
                <div className="text-right font-mono text-xs text-mf-muted">
                  <div>{card.selections.length} selected (max 2)</div>
                  <div>
                    {card.odds_matched_count} odds-matched of {card.qualifying_markets_count} qualifying
                  </div>
                </div>
              </div>

              <div className="mt-3 grid gap-3 md:grid-cols-2">
                {card.selections.slice(0, 2).map((sel) => (
                  <SelectionCard key={`${sel.market_id}-${sel.selection_key}`} sel={sel} fixture={card.fixture} />
                ))}
              </div>
            </article>
          ))}
        </div>
      )}

      {activeTab === "standard" && data && data.probability_only_fixtures.length > 0 && (
        <div className="rounded-xl border border-mf-high bg-mf-low p-4">
          <button
            type="button"
            onClick={() => setShowProbOnly((v) => !v)}
            className="flex w-full items-center justify-between text-left text-sm font-semibold text-mf-ink"
          >
            <span>
              Probability-qualified without verified SportyBet NG odds (
              {data.probability_only_fixtures.length})
            </span>
            <span className="font-mono text-xs text-mf-muted">
              {showProbOnly ? "Hide" : "Show"}
            </span>
          </button>
          {showProbOnly && (
            <ul className="mt-3 divide-y divide-mf-high text-xs">
              {data.probability_only_fixtures.map((item: ProbabilityOnlyFixture) => (
                <li key={item.fixture.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                  <div>
                    <span className="font-semibold text-mf-ink">
                      {item.fixture.home.name} vs {item.fixture.away.name}
                    </span>{" "}
                    <span className="text-mf-muted">· {item.competition.name}</span>
                    <div className="text-mf-muted">{item.reason}</div>
                  </div>
                  <div className="text-right font-mono text-mf-muted">
                    <div>{item.qualifying_markets_count} qualifying</div>
                    {item.top_market_label && (
                      <div>
                        Top: {item.top_market_label} ({item.top_probability_pct.toFixed(1)}%)
                      </div>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <p className="text-xs text-mf-muted">
        Estimated EV is calculated as (Model Probability × Decimal Odds) − 1 for comparison only and
        is not a guaranteed return. SportyBet NG odds never influence MatchForge&apos;s prediction or
        learning models.
      </p>
    </section>
  );
}

function SelectionCard({ sel, fixture }: { sel: RecommendedSelection; fixture: Fixture }) {
  const settledOutcome = isFinalSettlementStatus(fixture.status) ? (sel.outcome ?? undefined) : undefined;
  const lifecycle = sel.odds_lifecycle_state;
  const effectiveOdds = lifecycle === "LOCKED" ? (sel.locked_odds ?? sel.decimal_odds) : sel.decimal_odds;
  const hasValidOdds = effectiveOdds > 0;
  const origDiffers =
    sel.original_recommended_odds !== undefined &&
    sel.original_recommended_odds > 0 &&
    hasValidOdds &&
    Math.abs(sel.original_recommended_odds - effectiveOdds) > 0.005;

  return (
    <div
      data-testid="recommended-selection"
      data-market-outcome={settledOutcome}
      data-odds-lifecycle={lifecycle}
      className={`flex flex-col justify-between rounded-lg border p-3.5 ${marketOutcomeCardClasses(sel.outcome, fixture.status, "border-mf-high bg-mf-low")}`}
    >
      <div>
        <div className="flex items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-block rounded bg-mf-high px-2 py-0.5 font-mono text-[11px] text-mf-muted">
                #{sel.rank_position} of {sel.eligible_market_count} eligible
              </span>
              {lifecycle === "LOCKED" && (
                <span
                  data-testid="odds-lifecycle-badge"
                  className="inline-block rounded bg-amber-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-amber-300"
                >
                  Locked
                </span>
              )}
              {(lifecycle === "TEMPORARILY_UNAVAILABLE" || lifecycle === "UNAVAILABLE") && (
                <span
                  data-testid="odds-lifecycle-badge"
                  className="inline-block rounded bg-slate-500/20 px-2 py-0.5 font-mono text-[11px] text-slate-300"
                >
                  Odds unavailable
                </span>
              )}
              <MarketOutcomeBadge outcome={sel.outcome} fixtureStatus={fixture.status} />
            </div>
            <h3 className="mt-1.5 text-sm font-semibold text-mf-ink">
              {sel.market_name}
            </h3>
            <p className="text-base font-bold text-mf-primary">
              {sel.selection_label}
            </p>
          </div>
          <div className="text-right font-mono">
            <div className="rounded-md bg-mf-primary/15 px-2.5 py-1 text-lg font-bold text-mf-primary">
              {hasValidOdds ? effectiveOdds.toFixed(2) : "Unavailable"}
            </div>
            <div className="mt-1 text-[11px] text-mf-muted">{sel.bookmaker}</div>
            {origDiffers && sel.original_recommended_odds !== undefined && (
              <div className="mt-0.5 text-[10px] text-mf-muted">
                Orig {sel.original_recommended_odds.toFixed(2)}
              </div>
            )}
          </div>
        </div>

        <dl className="mt-3 grid grid-cols-3 gap-2 border-y border-mf-high py-2 font-mono text-xs">
          <div>
            <dt className="text-[10px] uppercase text-mf-muted">Model Prob</dt>
            <dd className="font-semibold text-mf-ink">{sel.probability_pct.toFixed(1)}%</dd>
          </div>
          <div>
            <dt className="text-[10px] uppercase text-mf-muted">Implied</dt>
            <dd className="text-mf-ink">{sel.implied_probability_pct.toFixed(1)}%</dd>
          </div>
          <div>
            <dt className="text-[10px] uppercase text-mf-muted">Est. EV</dt>
            <dd className={sel.estimated_ev_pct >= 0 ? "text-emerald-400" : "text-mf-muted"}>
              {sel.estimated_ev_pct >= 0 ? "+" : ""}
              {sel.estimated_ev_pct.toFixed(1)}%
            </dd>
          </div>
        </dl>

        <div className="mt-3">
          <p className="text-xs font-semibold uppercase tracking-wide text-mf-ink">
            Why this pick?
          </p>
          <ul className="mt-1.5 list-disc space-y-1 pl-4 text-xs text-mf-secondary">
            {sel.reasons.map((reason, idx) => (
              <li key={idx}>{reason}</li>
            ))}
          </ul>
          {sel.comparison_note && (
            <p className="mt-2 rounded bg-mf-container px-2.5 py-1.5 text-xs text-mf-muted">
              {sel.comparison_note}
            </p>
          )}
          {sel.alignment && sel.alignment.comparable_outcome_count > 0 && (
            <p
              data-testid="recommended-alignment-summary"
              className="mt-2 rounded bg-mf-container px-2.5 py-1.5 font-mono text-[11px] text-mf-muted"
            >
              Alignment {(sel.alignment.final_alignment_score * 100).toFixed(0)}% ·{" "}
              {sel.alignment.supporting_family_count}{" "}
              {sel.alignment.supporting_family_count === 1 ? "family" : "families"} ·{" "}
              {(sel.alignment.independent_source_count ?? 0) > 1
                ? `${sel.alignment.independent_source_count} independent models`
                : "Single model"}{" "}
              · {sel.alignment.direct_contradiction_count} conflicts
            </p>
          )}
        </div>
      </div>

      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-mf-high pt-2 font-mono text-[11px] text-mf-muted">
        <span>
          {sel.model_id} · {sel.model_version}
        </span>
        <span>Updated {formatStamp(sel.odds_updated_at)}</span>
      </div>
    </div>
  );
}

function SummaryTile({ label, value, mono = true }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="rounded-lg border border-mf-high bg-mf-container px-3 py-2.5">
      <div className="text-[11px] uppercase tracking-wide text-mf-muted">{label}</div>
      <div className={`mt-0.5 text-sm font-semibold text-mf-ink ${mono ? "font-mono" : ""}`}>
        {value}
      </div>
    </div>
  );
}
