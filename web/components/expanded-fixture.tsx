"use client";

import { useCallback, useEffect, useState, useId, useRef, type KeyboardEvent, type CSSProperties, type ReactNode } from "react";
import { api } from "@/lib/api";
import type { Competition, Fixture, FixtureHighProbabilityMarkets, FormWindow, Forecast, LiveMatch, MatchContext, ScoreCell } from "@/lib/contracts";
import { useResource } from "@/hooks/use-resource";
import { EmptyState, ResourceError, ResourceLoading } from "@/components/resource-state";
import { percent, ProbabilityBar } from "@/components/probability-bar";
import { ForecastHistory } from "@/components/forecast-history";
import { Icon } from "@/components/icon";
import { MissingLiveScore } from "@/components/missing-live-score";
import { TableScroll } from "@/components/table-scroll";
import { ForecastReading, MarketExplorer } from "@/components/market-explorer";
import { HighProbabilityMarketsPanel } from "@/components/high-probability-markets-panel";
import type { InterpretationResponse } from "@/lib/interpretation";
import { RivalryNote } from "@/components/rivalry-badge";
import type { FixtureChanges } from "@/components/fixture-explorer";
import { pendingResultLabel } from "@/lib/fixture-filters";

const HIGH_PROB_TAB = "High-Probability Markets" as const;
const baseTabs = ["Live Match", "Overview", "Markets", "Score matrix", "H2H context", "Team statistics", "Simulation evidence", "Diagnostics", "Forecast history"] as const;
type Tab = typeof HIGH_PROB_TAB | (typeof baseTabs)[number];

export function ExpandedFixture({ fixture, competition, changes }: { fixture: Fixture; competition: Competition; changes?: FixtureChanges }) {
  const resources = useMatchAnalysisResources(fixture, changes);

  return <div className="expanded-panel">
    <div className="match-identity">
      <div><small>{competition.name} · {fixture.round ?? "Current round"}</small><h3>{fixture.home.name} <span>vs</span> {fixture.away.name}</h3><p>{fixture.venue ?? "Venue unavailable"} · {formatDateTime(fixture.kickoff_at)}</p>{fixture.rivalry && <RivalryNote rivalry={fixture.rivalry} />}{fixture.last_successful_update && <p className="provider-observation">Last verified <time dateTime={fixture.last_successful_update}>{formatDateTime(fixture.last_successful_update)}</time></p>}</div>
      <span className={`status-badge ${fixture.forecast ? "ok" : "muted"}`}>{fixture.forecast ? "Pre-match forecast" : availabilityCopy(fixture.forecast_availability)}</span>
    </div>
    {fixture.forecast && <section className="forecast-hero" aria-label="MatchForge forecast">
      <div className="outcome-cards"><Metric label={`${fixture.home.name} win`} value={percent(fixture.forecast.probabilities.home)} tone="home" /><Metric label="Draw" value={percent(fixture.forecast.probabilities.draw)} /><Metric label={`${fixture.away.name} win`} value={percent(fixture.forecast.probabilities.away)} tone="away" /></div>
      <ProbabilityBar values={fixture.forecast.probabilities} />
      <div className="expected-goals"><span><small>{fixture.home.name} expected goals</small><b>{fixture.forecast.expected_home_goals.toFixed(2)}</b></span><span><small>{fixture.away.name} expected goals</small><b>{fixture.forecast.expected_away_goals.toFixed(2)}</b></span></div>
    </section>}
    <MatchAnalysisTabs fixture={fixture} resources={resources} competitionId={competition.id} />
    <div className="integrity-note"><Icon name="verified" /><b>Model boundary</b><span>H2H, form, standings, and external selections are context only. They do not change this stored forecast.</span></div>
  </div>;
}

type Resource<T> = { data: T | null; loading: boolean; error: string | null; errorStatus: number | null; retry: () => void };
type AnalysisResources = {
  context: Resource<MatchContext>;
  forecast: Resource<Forecast>;
  interpretation: Resource<InterpretationResponse>;
  live: Resource<LiveMatch>;
  highProbability: Resource<FixtureHighProbabilityMarkets>;
};

// Bounded retries for a context report that is still being built (503).
const CONTEXT_RETRIES = 5;

// Detail resources load once and reload only when a committed change names them.
function useMatchAnalysisResources(fixture: Fixture, changes: FixtureChanges = {}): AnalysisResources {
  const contextLoad = useCallback((signal: AbortSignal) => api.context(fixture.id, signal), [fixture.id]);
  const context = useResource(`context-${fixture.id}`, contextLoad);
  const contextRetryCount = useRef(0);
  const { data: contextData, errorStatus: contextErrorStatus, loading: contextLoading, retry: retryContext } = context;
  useEffect(() => { contextRetryCount.current = 0; }, [fixture.id]);
  useEffect(() => {
    if (contextErrorStatus !== 503) {
      if (!contextLoading && !context.refreshing && contextErrorStatus === null && contextData !== null) contextRetryCount.current = 0;
      return;
    }
    if (contextRetryCount.current >= CONTEXT_RETRIES) return;
    const contextRetryDelay = Math.min(5_000 * 2 ** contextRetryCount.current, 60_000);
    const timer = window.setTimeout(() => { contextRetryCount.current += 1; retryContext(); }, contextRetryDelay);
    return () => window.clearTimeout(timer);
  }, [contextData, contextErrorStatus, contextLoading, context.refreshing, context.completedRequest, retryContext]);
  const forecastId = fixture.forecast?.id ?? null;
  const forecastLoad = useCallback((signal: AbortSignal) => forecastId ? api.forecast(fixture.id, forecastId, signal) : Promise.reject(new Error("Forecast unavailable")), [fixture.id, forecastId]);
  const forecast = useResource(`forecast-${fixture.id}-${forecastId ?? "none"}`, forecastLoad);
  // Interpretations belong to one immutable forecast; a new forecast id is a new resource.
  const interpretationLoad = useCallback((signal: AbortSignal) => forecastId ? api.interpretation(fixture.id, forecastId, signal) : Promise.reject(new Error("Forecast unavailable")), [fixture.id, forecastId]);
  const interpretation = useResource(`interpretation-${fixture.id}-${forecastId ?? "none"}`, interpretationLoad);
  const liveLoad = useCallback((signal: AbortSignal) => api.live(fixture.id, signal), [fixture.id]);
  const live = useResource(`live-${fixture.id}`, liveLoad);
  const hasForecastOrMarker = fixture.forecast !== null || (fixture.high_probability_markets?.qualifying_count ?? 0) > 0;
  const highProbLoad = useCallback((signal: AbortSignal) => hasForecastOrMarker ? api.highProbabilityMarkets(fixture.id, signal) : Promise.reject(new Error("Forecast unavailable")), [fixture.id, hasForecastOrMarker]);
  const highProbability = useResource(`high-prob-${fixture.id}-${forecastId ?? "none"}`, highProbLoad);
  useReloadOnChange(changes.live, () => { live.retry(); highProbability.retry(); });
  useReloadOnChange(changes.fixture, highProbability.retry);
  useReloadOnChange(changes.context, () => { contextRetryCount.current = 0; retryContext(); });
  useReloadOnChange(changes.interpretation, interpretation.retry);
  useReloadOnChange(changes.high_probability_markets, highProbability.retry);
  return { context, forecast, interpretation, live, highProbability };
}

// Reloads when the change counter moves past the value seen at mount.
function useReloadOnChange(count: number | undefined, reload: () => void) {
  const seen = useRef(count ?? 0);
  const latest = useRef(reload);
  useEffect(() => { latest.current = reload; });
  useEffect(() => {
    if ((count ?? 0) <= seen.current) return;
    seen.current = count ?? 0;
    latest.current();
  }, [count]);
}

function defaultStandardTab(fixture: Fixture): Tab {
  return ["LIVE", "HALF_TIME", "INTERRUPTED", "SUSPENDED"].includes(fixture.status) ? "Live Match" : "Overview";
}

function MatchAnalysisTabs({ fixture, resources, competitionId }: { fixture: Fixture; resources: AnalysisResources; competitionId: string }) {
  const qualifyingCount = resources.highProbability.data
    ? resources.highProbability.data.qualifying_count
    : (fixture.high_probability_markets?.qualifying_count ?? 0);
  const hasHighProbability = qualifyingCount > 0;
  const visibleTabs: readonly Tab[] = hasHighProbability ? [HIGH_PROB_TAB, ...baseTabs] : baseTabs;
  const [tab, setTab] = useState<Tab>(hasHighProbability ? HIGH_PROB_TAB : defaultStandardTab(fixture));
  const activeTab: Tab = !hasHighProbability && tab === HIGH_PROB_TAB ? defaultStandardTab(fixture) : tab;
  const tabsId = useId();
  const tabButtons = useRef<(HTMLButtonElement | null)[]>([]);
  const navigateTabs = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const target = event.key === "ArrowRight" ? (index + 1) % visibleTabs.length : event.key === "ArrowLeft" ? (index + visibleTabs.length - 1) % visibleTabs.length : event.key === "Home" ? 0 : event.key === "End" ? visibleTabs.length - 1 : null;
    if (target === null) return; event.preventDefault(); setTab(visibleTabs[target]); tabButtons.current[target]?.focus();
  };
  const { context, forecast, live } = resources;
  return <>
    <div className="tab-list" role="tablist" aria-label="Match analysis">
      {visibleTabs.map((name, index) => <button key={name} ref={(node) => { tabButtons.current[index] = node; }} id={`${tabsId}-tab-${index}`} role="tab" tabIndex={activeTab === name ? 0 : -1} aria-selected={activeTab === name} aria-controls={`${tabsId}-panel-${index}`} onKeyDown={(event) => navigateTabs(event, index)} onClick={() => setTab(name)}>{name}</button>)}
    </div>
    {visibleTabs.map((name, index) => <div key={name} id={`${tabsId}-panel-${index}`} role="tabpanel" aria-labelledby={`${tabsId}-tab-${index}`} tabIndex={0} hidden={activeTab !== name} className="tab-panel">
      {activeTab === name && <>
      <TabContent tab={activeTab} fixture={fixture} resources={resources} competitionId={competitionId} />
      {activeTab === "Live Match" && live.error && <ResourceError message={live.error} retry={live.retry} />}
      <AnalysisStatus tab={activeTab} hasForecast={fixture.forecast !== null} context={context} forecast={forecast} />
      </>}
    </div>)}
  </>;
}

function TabContent({ tab, fixture, resources, competitionId }: { tab: Tab; fixture: Fixture; resources: AnalysisResources; competitionId: string }) {
  const content: Record<Tab, ReactNode> = {
    [HIGH_PROB_TAB]: <HighProbabilityMarketsPanel data={resources.highProbability.data} fixtureStatus={fixture.status} loading={resources.highProbability.loading} error={resources.highProbability.error} retry={resources.highProbability.retry} />,
    "Live Match": resources.live.error && resources.live.data === null ? null : <LiveMatchPanel fixture={fixture} live={resources.live.data} />,
    "Overview": <Overview fixture={fixture} forecast={resources.forecast.data} context={resources.context} interpretation={resources.interpretation} />,
    "Markets": <MarketsTab fixture={fixture} forecast={resources.forecast.data} interpretation={resources.interpretation} competitionId={competitionId} />,
    "Score matrix": <ScoreMatrix forecast={resources.forecast.data} />,
    "H2H context": <H2H fixture={fixture} context={resources.context.data} />,
    "Team statistics": <TeamStatistics fixture={fixture} context={resources.context.data} />,
    "Simulation evidence": <UnavailablePanel title="Simulation validation unavailable" detail="The public MVP forecast API does not expose a linked simulation-validation artifact. No validation result is inferred from forecast availability." />,
    "Diagnostics": <UnavailablePanel title="Research diagnostics restricted" detail="Diagnostics remain research-only and are not exposed by the public MVP API." />,
    "Forecast history": <ForecastHistory key={`${fixture.id}-${fixture.forecast?.id ?? "none"}`} fixtureId={fixture.id} currentId={fixture.forecast?.id ?? null} />,
  };
  return content[tab];
}

function AnalysisStatus({ tab, hasForecast, context, forecast }: { tab: Tab; hasForecast: boolean; context: Resource<MatchContext>; forecast: Resource<Forecast> }) {
  if (tab === "Live Match" || tab === HIGH_PROB_TAB) return null;
  if (["Simulation evidence", "Diagnostics", "Forecast history"].includes(tab)) return null;
  return <>
    {(context.loading || (hasForecast && forecast.loading)) && <ResourceLoading label="Loading match analysis" />}
    {context.error && <ResourceError message={context.error} retry={context.retry} />}
    {hasForecast && forecast.error && <ResourceError message={forecast.error} retry={forecast.retry} />}
  </>;
}

function LiveMatchPanel({ fixture, live }: { fixture: Fixture; live: LiveMatch | null }) {
  if (!live) return <ResourceLoading label="Loading live match" />;
  const fullMatch = live.statistics.filter((stat) => stat.period === "FULL_MATCH");
  const showFreshness = fixture.status !== "FINISHED" && live.status !== "FINISHED";
  return <div className="live-match-grid">
    <LiveScorePanel fixture={fixture} live={live} />
    {live.score_conflict && <p role="status">Retained provider scores disagree at the current or an unknown match clock. The canonical score remains visible while the update is unresolved.</p>}
    {live.resource_identity_conflict && <p role="status">Provider incidents or statistics are withheld because their native fixture mapping conflicts with this match. Identity review is required.</p>}
    <section className="panel"><header><h4>Match incidents</h4><small>Chronological provider events</small></header>{live.events.length ? <ol className="incident-list">{[...live.events].sort(eventOrder).map((event) => <li key={event.id}><time>{event.minute === null ? "—" : `${event.minute}${event.added_time ? `+${event.added_time}` : ""}′`}</time><b>{eventLabel(event.type)}</b><span>{event.player_name ?? "Player unavailable"}{event.penalty ? " · penalty" : ""}{event.own_goal ? " · own goal" : ""}{event.disallowed ? " · disallowed" : ""}</span></li>)}</ol> : <EmptyState title="Incidents unavailable" detail="The provider has not supplied a verified incident feed for this match." />}</section>
    <section className="panel live-stats"><header><h4>Current match statistics</h4><small>Provider-reported · not model λ</small></header>{fullMatch.length ? fullMatch.map((stat) => <LiveStat key={`${stat.period}-${stat.metric}`} label={stat.label} home={stat.home} away={stat.away} unit={stat.unit} />) : <EmptyState title="Statistics unavailable" detail="No current match-statistics resource is available. Missing values are not treated as zero." />}</section>
    <section className="panel provenance"><header><h4>Live data provenance</h4><small>{live.partial ? "Partial coverage" : "Complete available coverage"}</small></header><dl><div><dt>Score</dt><dd>{sourceLabel(live.score_source, showFreshness)}</dd></div><div><dt>Events</dt><dd>{sourceLabel(live.event_source, showFreshness)}</dd></div><div><dt>Statistics</dt><dd>{sourceLabel(live.statistics_source, showFreshness)}</dd></div><div><dt>Fixture</dt><dd>{fixture.id}</dd></div></dl></section>
  </div>;
}

function LiveScorePanel({ fixture, live }: { fixture: Fixture; live: LiveMatch }) {
  const scoreState = fixture.status === "FINISHED" && fixture.home_score !== null && fixture.away_score !== null ? fixture : live;
  const score = scoreState.home_score === null || scoreState.away_score === null
    ? <MissingLiveScore fixture={fixture} status={scoreState.status} fallback="Score unavailable" />
    : `${scoreState.home_score}–${scoreState.away_score}`;
  const clock = liveScoreStatus(fixture, scoreState);
  const homeGoals = live.events.filter((event) => event.type === "GOAL" && !event.disallowed && event.team_side === "HOME");
  const awayGoals = live.events.filter((event) => event.type === "GOAL" && !event.disallowed && event.team_side === "AWAY");
  const lifecycleConflict = live.status === "SCHEDULED" && live.events.some((event) => event.minute !== null && event.minute > 0);
  return <>
    {lifecycleConflict && <p role="status">Match status unresolved: timed incidents are available while the fixture is listed as scheduled. Score and lifecycle data may be missing or inconsistent. Incidents do not establish a result or confirm fixture identity.</p>}
    <section className="panel live-score-panel"><header><h4>Live score</h4><span className={`status-badge ${scoreState.status === "LIVE" && !pendingResultLabel(fixture) ? "live" : "muted"}`}>{clock}</span></header><div className="live-score"><span>{live.home.name}</span><b>{score}</b><span>{live.away.name}</span></div><div className="live-scorers"><GoalList name={live.home.name} goals={homeGoals} /><GoalList name={live.away.name} goals={awayGoals} /></div></section>
  </>;
}

function liveScoreStatus(fixture: Fixture, scoreState: Fixture | LiveMatch): string {
  if (scoreState.status === "FINISHED" && scoreState.home_score !== null && scoreState.away_score !== null) return "FT";
  const waiting = pendingResultLabel(fixture);
  if (waiting) return waiting;
  if (scoreState.status === "HALF_TIME") return "HT";
  if (scoreState.status !== "LIVE" || scoreState.match_minute === null) return scoreState.status;
  return `${scoreState.match_minute}${scoreState.added_time ? `+${scoreState.added_time}` : ""}′`;
}

function GoalList({ name, goals }: { name: string; goals: LiveMatch["events"] }) {
  return <div><b>{name}</b>{goals.length ? goals.map((event) => <span key={event.id}>{event.player_name ?? "Scorer unavailable"} {event.minute === null ? "" : `${event.minute}${event.added_time ? `+${event.added_time}` : ""}′`}{event.penalty ? " (pen)" : ""}{event.own_goal ? " (OG)" : ""}</span>) : <small>No verified scorers</small>}</div>;
}

function LiveStat({ label, home, away, unit }: { label: string; home: number | null; away: number | null; unit: string }) {
  const total = Math.max((home ?? 0) + (away ?? 0), 1);
  const suffix = unit === "percent" ? "%" : "";
  return <div className="live-stat"><div><b>{home === null ? "—" : `${home}${suffix}`}</b><span>{label}</span><b>{away === null ? "—" : `${away}${suffix}`}</b></div><i><span style={{ width: `${home === null ? 0 : home / total * 100}%` }} /><span style={{ width: `${away === null ? 0 : away / total * 100}%` }} /></i></div>;
}

function eventOrder(left: LiveMatch["events"][number], right: LiveMatch["events"][number]) { return (left.minute ?? 999) - (right.minute ?? 999) || (left.added_time ?? 0) - (right.added_time ?? 0); }
function eventLabel(value: string) { return value.replaceAll("_", " ").toLocaleLowerCase(); }
function sourceLabel(source: LiveMatch["score_source"], showFreshness: boolean) {
  if (!source) return "Unavailable";
  const freshness = source.freshness === "FRESH" ? "fetch fresh" : source.stale || source.freshness === "STALE" ? "fetch stale" : "fetch freshness unknown";
  const order = source.ordering_basis === "MATCH_CLOCK" ? "match clock available" : source.ordering_basis === "PROVIDER_TIMESTAMP" ? "provider update time available" : "football update order unknown";
  return [source.provider, showFreshness ? freshness : null, `fetched ${formatDateTime(source.last_fetched_at)}`, order, source.source_updated_at ? `source updated ${formatDateTime(source.source_updated_at)}` : null].filter(Boolean).join(" · ");
}

function Overview({ fixture, forecast, context, interpretation }: { fixture: Fixture; forecast: Forecast | null; context: Resource<MatchContext>; interpretation: Resource<InterpretationResponse> }) {
  const likely = forecast ? [...forecast.score_matrix].sort((a, b) => b.probability - a.probability).slice(0, 3) : [];
  return <div className="overview-grid">
    {forecast ? <>
      <InterpretationState fixture={fixture} interpretation={interpretation} render={(value) => <ForecastReading interpretation={value} teams={{ home: fixture.home.name, away: fixture.away.name }} />} />
      <section className="panel"><header><h4>Top scoreline densities</h4><small>Exact scores and aggregate categories</small></header><div className="score-cards">{likely.map((cell, index) => <div key={scoreLabel(cell)} className={index === 0 ? "modal" : ""}><b>{scoreLabel(cell)}</b><strong>{percent(cell.probability)}</strong><small>{isExactScore(cell) ? index === 0 ? "Modal score" : "Supporting outcome" : "Aggregate score category"}</small></div>)}</div></section>
      <section className="panel provenance"><header><h4>Forecast record</h4><small>Immutable pre-match snapshot</small></header><dl><div><dt>Model</dt><dd>MatchForge Forecast</dd></div><div><dt>Algorithm</dt><dd>{forecast.model_algorithm_version}</dd></div><div><dt>Knowledge cutoff</dt><dd>{formatDateTime(forecast.knowledge_cutoff)}</dd></div><div><dt>Publication</dt><dd>Owner-authorized MVP</dd></div></dl></section>
    </> : <EmptyState title={availabilityCopy(fixture.forecast_availability)} detail="Fixture remains visible. MatchForge does not fabricate probabilities when history or source data is insufficient." />}
    <section className="panel"><header><h4>Recent form</h4><small>{formLabel(context.data?.form)}</small></header><TeamForm name={fixture.home.name} values={context.data?.home_form ?? null} placeholder={contextPlaceholder(context)} window={defaultWindow(context.data?.form, "home")} /><TeamForm name={fixture.away.name} values={context.data?.away_form ?? null} placeholder={contextPlaceholder(context)} window={defaultWindow(context.data?.form, "away")} /></section>
  </div>;
}

function contextPlaceholder(context: Resource<MatchContext>) {
  if (context.loading) return "Loading recent form";
  if (context.errorStatus === 503) return "Recent form is refreshing";
  if (context.error) return "Recent form unavailable";
  return "No qualified match history";
}

function MarketsTab({ fixture, forecast, interpretation, competitionId }: { fixture: Fixture; forecast: Forecast | null; interpretation: Resource<InterpretationResponse>; competitionId: string }) {
  if (!forecast) return <Markets forecast={forecast} />;
  return <InterpretationState fixture={fixture} interpretation={interpretation} fallback={<Markets forecast={forecast} />} render={(value) => <MarketExplorer interpretation={value} teams={{ home: fixture.home.name, away: fixture.away.name }} competitionId={competitionId} />} />;
}

/** Valid empty states stay calm; only transport failures show an error with retry. */
function InterpretationState({ fixture, interpretation, render, fallback = null }: { fixture: Fixture; interpretation: Resource<InterpretationResponse>; render: (value: NonNullable<InterpretationResponse["interpretation"]>) => ReactNode; fallback?: ReactNode }) {
  if (!fixture.forecast) return null;
  if (interpretation.loading) return <ResourceLoading label="Loading forecast interpretation" />;
  if (interpretation.error) return <><ResourceError message={`Forecast interpretation could not be loaded: ${interpretation.error}`} retry={interpretation.retry} />{fallback}</>;
  const value = interpretation.data;
  if (value?.interpretation?.distribution_status === "INVALID") return <><section className="panel" role="status"><header><h4>No reading for this forecast</h4><span className="status-badge muted">Incomplete distribution</span></header><p>{value.interpretation.claims[0]?.text ?? "This forecast's stored probabilities cannot be interpreted."}</p></section>{fallback}</>;
  if (value?.interpretation) return <>{render(value.interpretation)}</>;
  return <><section className="panel" role="status"><header><h4>Interpretation not ready</h4><span className="status-badge muted">{value?.status === "PENDING" ? "Being prepared" : "Not generated"}</span></header><p>{value?.status === "PENDING" ? "MatchForge is preparing the full reading and market list for this forecast. The published probabilities above are final; check back shortly or retry." : "No interpretation was generated for this forecast revision. The published probabilities above remain valid."}</p><button type="button" className="mt-2 underline" onClick={interpretation.retry}>Retry</button></section>{fallback}</>;
}

function Markets({ forecast }: { forecast: Forecast | null }) {
  if (!forecast) return <EmptyState title="Markets unavailable" detail="No published MatchForge forecast exists for this fixture." />;
  const values = forecast.probabilities;
  return <div className="markets-grid">
    <section className="panel market-primary"><header><h4>Full-time result (1X2) — probabilistic forecast</h4><small>{forecast.model_algorithm_version}</small></header>{[["Home win", values.home, "home"], ["Draw", values.draw, "draw"], ["Away win", values.away, "away"]].map(([label, value, tone]) => <MarketBar key={String(label)} label={String(label)} value={Number(value)} tone={String(tone)} />)}</section>
    <section className="panel"><header><h4>Expected goals</h4><small>Poisson λ targets</small></header><div className="stat-pair"><Metric label="Home λ" value={forecast.expected_home_goals.toFixed(2)} tone="home" /><Metric label="Away λ" value={forecast.expected_away_goals.toFixed(2)} tone="away" /></div></section>
    <section className="panel"><header><h4>Total goals over / under</h4><small>2.5 benchmark</small></header><MarketBar label="Over 2.5" value={values.total_over_2_5} tone="home" /><MarketBar label="Under 2.5" value={values.total_under_2_5} tone="away" /></section>
    <section className="panel"><header><h4>Both teams to score</h4><small>Derived jointly</small></header><MarketBar label="BTTS Yes" value={values.btts_yes} tone="home" /><MarketBar label="BTTS No" value={Number.isFinite(values.btts_yes) ? 1 - values.btts_yes : undefined} tone="draw" /></section>
    <section className="panel"><header><h4>Clean sheets</h4><small>Zero conceded</small></header><div className="stat-pair"><Metric label="Home clean sheet" value={percent(values.home_clean_sheet)} tone="home" /><Metric label="Away clean sheet" value={percent(values.away_clean_sheet)} tone="away" /></div></section>
    <section className="panel unavailable-registry"><header><h4>Unsupported / pending</h4><small>Public contract boundary</small></header><p>Corners, cards, half-time results, and other absent markets are not fabricated.</p></section>
  </div>;
}

function ScoreMatrix({ forecast }: { forecast: Forecast | null }) {
  if (!forecast) return <EmptyState title="Score matrix unavailable" detail="No published score distribution exists for this fixture." />;
  const cells = forecast.score_matrix.filter((cell) => isExactScore(cell) && cell.home_goals <= 3 && cell.away_goals <= 3);
  if (!cells.length) return <EmptyState title="Score matrix unavailable" detail="The published forecast contains no displayable 0–3 exact-score cells." />;
  const labels = [0, 1, 2, 3];
  const likely = [...forecast.score_matrix].sort((a, b) => b.probability - a.probability).slice(0, 5);
  return <div className="matrix-layout"><section className="panel matrix-panel"><header><h4>Exact-score full-time joint probability matrix</h4><small>0–3 goals · fixed intensity scale: 0–20%</small></header><TableScroll label="Score matrix scroll area"><table className="matrix"><caption>Exact score probabilities — home goals by row, away goals by column</caption><thead><tr><th scope="col">Home / Away goals</th>{labels.map((away) => <th scope="col" key={away}>{away}</th>)}</tr></thead><tbody>{labels.map((home) => <tr key={home}><th scope="row">{home}</th>{labels.map((away) => { const cell = cells.find((item) => item.home_goals === home && item.away_goals === away); return <td key={away} className="matrix-cell" style={{ "--heat": cell ? Math.min(cell.probability / 0.2, 1) : 0 } as CSSProperties}><span className="sr-only">{home}–{away}: </span><b>{percent(cell?.probability)}</b></td>; })}</tr>)}</tbody></table></TableScroll></section><section className="panel density-list"><header><h4>Top 5 probability densities</h4><small>Exact scores and aggregate categories</small></header>{likely.map((cell, index) => <div key={scoreLabel(cell)}><span>{index + 1}</span><b>{scoreLabel(cell)}</b><strong>{percent(cell.probability)}</strong></div>)}</section></div>;
}

function isExactScore(cell: ScoreCell): boolean {
  return cell.home_bucket_kind === "EXACT" && cell.away_bucket_kind === "EXACT";
}

function scoreLabel(cell: ScoreCell): string {
  return `${cell.home_label}–${cell.away_label}`;
}

function H2H({ fixture, context }: { fixture: Fixture; context: MatchContext | null }) {
  if (!context) return null;
  const summary = context.h2h_summary;
  return <section className="panel"><header><h4>Head-to-head context</h4><span className="status-badge muted">Display only · 0% model weight</span></header>{context.h2h.length === 0 ? <EmptyState title="Limited H2H history" detail="No matched meetings are available from the current qualified history." /> : <><div className="summary-grid metric-grid"><Metric label="Meetings" value={String(summary.meetings)} /><Metric label="Home-side wins" value={String(summary.home_wins)} tone="home" /><Metric label="Draws" value={String(summary.draws)} /><Metric label="Away-side wins" value={String(summary.away_wins)} tone="away" /><Metric label="Aggregate goals" value={`${summary.home_goals}–${summary.away_goals}`} /></div><div className="table-scroll"><table><thead><tr><th>Date</th><th>Home</th><th>Score</th><th>Away</th><th>xG</th></tr></thead><tbody>{context.h2h.map((match) => <tr key={`${match.kickoff_at}-${match.home_team}`}><td>{dateLabel(match.kickoff_at)}</td><td>{match.home_team}</td><td>{match.home_goals}–{match.away_goals}</td><td>{match.away_team}</td><td>{match.home_xg === null || match.away_xg === null ? "—" : `${match.home_xg.toFixed(2)}–${match.away_xg.toFixed(2)}`}</td></tr>)}</tbody></table></div></>}<p className="context-copy"><b>H2H is context only and does not alter MatchForge probabilities.</b> Previous meetings support human review only for {fixture.home.name} vs {fixture.away.name}.</p></section>;
}

function TeamStatistics({ fixture, context }: { fixture: Fixture; context: MatchContext | null }) {
  if (!context) return null;
  return <div className="team-stats-grid"><TeamStatCard name={fixture.home.name} form={context.home_form} stats={context.home_team_statistics} /><TeamStatCard name={fixture.away.name} form={context.away_form} stats={context.away_team_statistics} /></div>;
}

function UnavailablePanel({ title, detail }: { title: string; detail: string }) {
  return <section className="panel unavailable-panel"><header><h4>{title}</h4><span className="status-badge muted">Unavailable</span></header><p>{detail}</p></section>;
}

function Metric({ label, value, tone = "draw" }: { label: string; value: string; tone?: string }) { return <div className={`metric ${tone}`}><small>{label}</small><b>{value}</b></div>; }
function MarketBar({ label, value, tone }: { label: string; value: number | undefined; tone: string }) { const valid = value !== undefined && Number.isFinite(value) && value >= 0 && value <= 1; return <div className="market-bar"><div><span>{label}</span><b>{valid ? percent(value) : "Unavailable"}</b></div><i><span className={tone} style={{ width: valid ? `${value * 100}%` : "0%" }} /></i></div>; }
const FORM_FLAG_TEXT: Record<string, string> = {
  STALE: "Oldest match is more than 180 days before kickoff",
  RESULT_PENDING: "A later match has no result yet",
  UNQUALIFIED_RESULT: "Includes results not yet qualified as history",
  ORDER_AMBIGUOUS: "Same-day matches; order uncertain",
  AWARDED_INCLUDED: "Includes awarded results",
  SCORE_CONFLICT: "Official and on-field scores disagree",
};
function formLabel(form: MatchContext["form"]) { return form ? "Last 5 official results · newest first →" : "Qualified completed matches · newest first →"; }
function defaultWindow(form: MatchContext["form"], side: "home" | "away") { return form ? form[side][form.default_window] ?? null : null; }
function formSymbolLabel(match: MatchContext["home_form"][number]) { return `${match.result} ${match.goals_for}-${match.goals_against} ${match.venue === "HOME" ? "vs" : "at"} ${match.opponent}, ${match.kickoff_at.slice(0, 10)}${match.result_class && match.result_class !== "PLAYED" ? ", awarded" : ""}`; }
function TeamForm({ name, values, placeholder = "No qualified match history", window = null }: { name: string; values: MatchContext["home_form"] | null; placeholder?: string; window?: FormWindow | null }) {
  const notes = window ? window.flags.filter((flag) => FORM_FLAG_TEXT[flag]).map((flag) => FORM_FLAG_TEXT[flag]) : [];
  if (window && window.coverage === "PARTIAL") notes.unshift(`Only ${window.actual} of ${window.requested} results available`);
  return <div className="team-form"><span>{name}</span><div>{values?.length ? values.map((match, index) => <b key={formMatchKey(match, index)} className={match.result} title={formSymbolLabel(match)} aria-label={formSymbolLabel(match)} data-awarded={match.result_class && match.result_class !== "PLAYED" ? "true" : undefined}>{match.result}{match.result_class && match.result_class !== "PLAYED" ? "*" : ""}</b>) : <small>{placeholder}</small>}</div>{window && values?.length ? <details className="form-details"><summary>Form details</summary>{notes.length ? <ul>{notes.map((note) => <li key={note}>{note}</li>)}</ul> : null}<ol>{values.map((match, index) => <li key={formMatchKey(match, index)}>{formSymbolLabel(match)}{match.verification === "CANONICAL_RESULT" ? " (not yet qualified)" : ""}</li>)}</ol></details> : null}</div>;
}
function formMatchKey(match: MatchContext["home_form"][number], index: number) { return [match.kickoff_at, match.opponent, match.venue, match.goals_for, match.goals_against, match.result, index].join("|"); }
function TeamStatCard({ name, form, stats }: { name: string; form: MatchContext["home_form"]; stats: MatchContext["home_team_statistics"] }) { return <section className="panel team-stat"><header><h4>{name}</h4><TeamForm name="Recent form" values={form} /></header>{stats ? <div className="stat-pair"><Metric label={`Goals scored (${stats.recent_matches})`} value={String(stats.goals_for)} tone="home" /><Metric label={`Goals conceded (${stats.recent_matches})`} value={String(stats.goals_against)} tone="away" /><Metric label="Average goals scored" value={stats.average_goals_for.toFixed(2)} tone="home" /><Metric label="Average goals conceded" value={stats.average_goals_against.toFixed(2)} tone="away" /></div> : <EmptyState title="Team statistics unavailable" detail="No qualified completed-match sample is stored for this team." />}<div className="unavailable-block"><b>Advanced team metrics unavailable</b><span>xG, field tilt, lineup, and player availability are shown only when a qualified source provides them.</span></div></section>; }
function dateLabel(value: string) { return new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" }).format(new Date(value)); }
function formatDateTime(value: string) { return new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }).format(new Date(value)); }
function availabilityCopy(value: string) { return value === "NOT_ENOUGH_HISTORY" ? "Not enough qualified match history" : value === "SOURCE_DATA_INCOMPLETE" ? "Source data incomplete" : value === "TEMPORARILY_UNAVAILABLE" ? "Forecast temporarily unavailable" : "Forecast unavailable"; }
