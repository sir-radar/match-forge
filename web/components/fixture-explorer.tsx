"use client";

import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type { Competition, Fixture, FixtureGroup, FixtureHighProbabilitySummary, FixtureVisibility, ProductEvent, ProductEventInvalidation } from "@/lib/contracts";
import { useResource } from "@/hooks/use-resource";
import { EmptyState, ResourceError, ResourceLoading } from "@/components/resource-state";
import { ProbabilityBar } from "@/components/probability-bar";
import { ExpandedFixture } from "@/components/expanded-fixture";
import { MissingLiveScore } from "@/components/missing-live-score";
import { DISPLAY_TIME_ZONE, dayLabel, isDateOnlyKickoff, validDay } from "@/lib/display-date";
import { useFixtureDay } from "@/hooks/use-fixture-day";
import { LiveUpdateStatus } from "@/components/live-update-status";
import { Icon } from "@/components/icon";
import { DEFAULT_FIXTURE_FILTERS, STATUS_FILTERS, buildFixtureNameMap, filterFixtureGroups, matchesStatus, pendingResultLabel, selectAwaitingResultFixtureIds } from "@/lib/fixture-filters";
import { FixtureFilters } from "@/components/fixture-filters";
import { formatCompetitionDisplayName } from "@/lib/competition-display";
import { RivalryBadge } from "@/components/rivalry-badge";
import { GoalScoringOutlookIndicator } from "@/components/goal-scoring-outlook-indicator";
import { TeamName } from "@/components/team-name";
import { useRivalryFilter } from "@/hooks/use-rivalry-filter";
import { DuplicateSelectionProvider, DuplicateWorkbenchLauncher, MarkDuplicateButton } from "@/components/fixture-duplicates";
import { DuplicateResolutionButton, DuplicateResolutionStatus, type DuplicateResolutionControl, useDuplicateResolution } from "@/components/duplicate-resolution";
import { CorrectFixtureDatesButton, CorrectFixtureDatesStatus, type FixtureDateCorrectionControl, useFixtureDateCorrection } from "@/components/fixture-date-correction";
import { ScoreRefreshButton, ScoreRefreshStatus, type ScoreRefreshControl, useScoreRefresh } from "@/components/score-refresh-button";
import {
  HighProbabilitySettlementButton,
  HighProbabilitySettlementStatus,
  type HighProbabilitySettlementControl,
  useHighProbabilitySettlement,
} from "@/components/high-probability-settlement-button";
import { formatSeasonStartYear } from "@/lib/score-refresh";
import {
  CompetitionIntegrityButtons,
  CompetitionIntegrityFeedback,
  type CompetitionIntegrityControls,
  useCompetitionIntegrity,
} from "@/components/competition-integrity-controls";
import { DismissAllNotificationsButton } from "@/components/operation-feedback";

export function FixtureExplorer({ initialDate }: { initialDate: string }) {
  const [date, setDate] = useState(initialDate);
  const [dateError, setDateError] = useState<string | null>(null);
  const selectDate = (value: string) => {
    if (!validDay(value)) { setDateError("Choose a valid fixture date."); return; }
    setDateError(null);
    setDate(value);
    setExpanded(null);
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href);
      url.searchParams.set("date", value);
      window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
    }
  };
  const [baseFilters, setBaseFilters] = useState(DEFAULT_FIXTURE_FILTERS);
  const [rivalry, setRivalry] = useRivalryFilter();
  const filters = useMemo(() => ({ ...baseFilters, rivalry }), [baseFilters, rivalry]);
  const setFilters = useCallback((next: typeof filters) => { setBaseFilters(next); setRivalry(next.rivalry); }, [setRivalry]);
  const [expanded, setExpanded] = useState<ExpandedRow | null>(null);
  const competitionLoad = useCallback((signal: AbortSignal) => api.competitions(new URLSearchParams(), signal), []);
  const competitions = useResource("competitions", competitionLoad);
  // Per-fixture counters of invalidated detail resources; the expanded panel reloads on change.
  const [changes, setChanges] = useState<Record<string, FixtureChanges>>({});
  const onFixtureChange = useCallback((event: ProductEvent) => {
    setChanges((current) => ({ ...current, [event.entity_id]: countChanges(current[event.entity_id], event.invalidates) }));
  }, []);
  const onSnapshotRecovery = useCallback(() => {
    if (expanded === null) return;
    setChanges((current) => ({ ...current, [expanded.fixtureId]: countChanges(current[expanded.fixtureId], ["live", "context", "interpretation", "high_probability_markets"]) }));
  }, [expanded]);
  const fixtures = useFixtureDay(date, onFixtureChange, onSnapshotRecovery);
  // Someone stepping through days gets the next one in that direction loaded ahead.
  const [step, setStep] = useState(0);
  const { loadedDate, loading: dayLoading, refreshing: dayRefreshing, prefetch } = fixtures;
  useEffect(() => {
    if (step !== 0 && loadedDate === date && !dayLoading && !dayRefreshing) prefetch(shiftDate(date, step));
  }, [date, dayLoading, dayRefreshing, loadedDate, prefetch, step]);
  const currentDateData = fixtures.loadedDate === date ? fixtures.data : null;
  const awaitingFixtureIds = useMemo(() => selectAwaitingResultFixtureIds(currentDateData ?? []), [currentDateData]);
  const fixtureNames = useMemo(() => buildFixtureNameMap(currentDateData ?? []), [currentDateData]);
  const scoreRefresh = useScoreRefresh(date, fixtures.refresh, awaitingFixtureIds, fixtureNames);
  const highProbSettlement = useHighProbabilitySettlement(fixtures.refresh);
  // Other affected days reload from the server when selected; this one reloads now.
  const duplicateResolution = useDuplicateResolution(date, fixtures.refresh);
  const dateCorrection = useFixtureDateCorrection(date, fixtures.refresh);
  const competitionIntegrity = useCompetitionIntegrity(date, fixtures.refresh, currentDateData ?? undefined);
  const allFeedbackKeys = useMemo(
    () => [
      ...(scoreRefresh.feedbackKey ? [scoreRefresh.feedbackKey] : []),
      ...(highProbSettlement.feedbackKey ? [highProbSettlement.feedbackKey] : []),
      ...(duplicateResolution.feedbackKey ? [duplicateResolution.feedbackKey] : []),
      ...(dateCorrection.feedbackKey ? [dateCorrection.feedbackKey] : []),
      ...competitionIntegrity.feedbackKeys,
    ],
    [scoreRefresh.feedbackKey, highProbSettlement.feedbackKey, duplicateResolution.feedbackKey, dateCorrection.feedbackKey, competitionIntegrity.feedbackKeys],
  );
  const now = useMinuteClock();
  const groups = useMemo(() => filterFixtureGroups(fixtures.data ?? [], filters), [fixtures.data, filters]);
  const statusGroups = useMemo(() => filterFixtureGroups(fixtures.data ?? [], { ...filters, status: "ALL" }), [fixtures.data, filters]);
  const reset = useCallback(() => { setFilters(DEFAULT_FIXTURE_FILTERS); }, [setFilters]);

  const moveDate = (days: number) => {
    setStep(days);
    selectDate(shiftDate(date, days));
  };

  return (
    <DuplicateSelectionProvider onChanged={fixtures.retry}>
    <div className="workspace">
      <h1 className="sr-only">MatchForge fixtures</h1>
      <section className="fixture-workbench" aria-label="Football fixtures">
        <div className="environment-strip"><span>Environment: <b>Production pre-match</b></span><i /> <span>Forecasts: immutable published records</span></div>
        <FixtureToolbar date={date} loadedDate={fixtures.loadedDate} count={fixtures.data === null ? "—" : fixtureCount(groups)} moveDate={moveDate} setDate={selectDate} scoreRefresh={scoreRefresh} highProbSettlement={highProbSettlement} duplicateResolution={duplicateResolution} dateCorrection={dateCorrection} />
        <DismissAllNotificationsButton keys={allFeedbackKeys} />
        <ScoreRefreshStatus control={scoreRefresh} />
        <HighProbabilitySettlementStatus control={highProbSettlement} />
        <DuplicateResolutionStatus control={duplicateResolution} />
        <CorrectFixtureDatesStatus control={dateCorrection} />
        {dateError && <p role="alert">{dateError}</p>}
        <StatusFilters groups={statusGroups} value={filters.status} onChange={(status) => setFilters({ ...filters, status })} />
        <FixtureFilters filters={filters} setFilters={setFilters} competitions={competitions.data ?? []} reset={reset} />
        {competitions.error && <ResourceError message={`Competition filters unavailable: ${competitions.error}`} retry={competitions.retry} />}
        <FixtureCount date={date} groups={groups} state={fixtures} />
        <DuplicateWorkbenchLauncher />
        <div className="engine-strip"><Icon name="monitoring" /><b>Probability engine</b><i>Real published MatchForge forecast data · no bookmaker odds</i></div>
        <FixtureResults date={date} state={fixtures} expanded={expanded} setExpanded={setExpanded} groups={groups} changes={changes} now={now} competitionIntegrity={competitionIntegrity} />
      </section>
    </div>
    </DuplicateSelectionProvider>
  );
}

function shiftDate(date: string, days: number): string {
  const next = new Date(`${date}T12:00:00Z`);
  next.setUTCDate(next.getUTCDate() + days);
  return next.toISOString().slice(0, 10);
}

type ExpandedRow = { rowKey: string; fixtureId: string };
type FixtureDayState = ReturnType<typeof useFixtureDay>;
export type FixtureChanges = Partial<Record<ProductEventInvalidation, number>>;

function countChanges(current: FixtureChanges | undefined, invalidates: ProductEventInvalidation[]): FixtureChanges {
  const next = { ...current };
  for (const name of invalidates) next[name] = (next[name] ?? 0) + 1;
  return next;
}

// A local clock that only re-renders, so a passed freshness deadline shows as
// delayed. It never requests data.
function useMinuteClock() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

function FixtureCount({ date, groups, state }: { date: string; groups: FixtureGroup[]; state: FixtureDayState }) {
  const count = fixtureCount(groups);
  const showingPreviousDate = state.loadedDate !== null && state.loadedDate !== date;
  const label = state.data === null
    ? state.error
      ? "Fixture count unavailable"
      : `Loading fixtures for ${date}…`
    : showingPreviousDate && state.refreshing
      ? `Loading fixtures for ${date}… (showing ${state.loadedDate})`
      : showingPreviousDate
        ? `${count} matching ${count === 1 ? "fixture" : "fixtures"} of ${fixtureCount(state.data)} (showing ${state.loadedDate})`
        : `${count} matching ${count === 1 ? "fixture" : "fixtures"} of ${fixtureCount(state.data)}`;
  return <p className="fixture-count"><span role="status">{label}{!showingPreviousDate && state.refreshing && " · Refreshing…"}</span>{state.data !== null && <LiveUpdateStatus available={state.live} onRefresh={state.retry} />}</p>;
}

function FixtureToolbar({ date, loadedDate, count, moveDate, setDate, scoreRefresh, highProbSettlement, duplicateResolution, dateCorrection }: { date: string; loadedDate: string | null; count: number | string; moveDate: (days: number) => void; setDate: (value: string) => void; scoreRefresh: ScoreRefreshControl; highProbSettlement: HighProbabilitySettlementControl; duplicateResolution: DuplicateResolutionControl; dateCorrection: FixtureDateCorrectionControl }) {
  const subtitle = loadedDate !== null && loadedDate !== date
    ? `${count} matching fixtures · showing ${dayLabel(loadedDate)}`
    : `${count} matching fixtures · ${dayLabel(date)}`;
  return <div className="fixture-toolbar">
    <div className="fixture-title"><Icon name="calendar" /><div><h2>Football Fixtures</h2><small>{subtitle}</small></div></div>
    <div className="date-bar">
      <button aria-label="Previous day" onClick={() => moveDate(-1)}><Icon name="chevron-left" /><span>Prev Day</span></button>
      <label><span className="sr-only">Selected date</span><input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></label>
      <button aria-label="Next day" onClick={() => moveDate(1)}><span>Next Day</span><Icon name="chevron-right" /></button>
      <ScoreRefreshButton control={scoreRefresh} />
      <HighProbabilitySettlementButton control={highProbSettlement} />
      <DuplicateResolutionButton control={duplicateResolution} />
      <CorrectFixtureDatesButton control={dateCorrection} />
    </div>
  </div>;
}

function StatusFilters({ groups, value, onChange }: { groups: FixtureGroup[]; value: string; onChange: (value: string) => void }) {
  const fixtures = groups.flatMap((group) => group.fixtures);
  return <div className="status-filters" aria-label="Fixture status">{STATUS_FILTERS.map(([key, label]) => <button key={key} aria-pressed={value === key} onClick={() => onChange(key)}>{label} <b>{fixtures.filter((item) => matchesStatus(item, key)).length}</b></button>)}</div>;
}

// These are candidates for inspection only. The server owns identity decisions.
// Unconsolidated records stay listed with their reason; none is presented as verified.
const VISIBILITY_LABEL: Record<FixtureVisibility, string> = {
  DUPLICATE_UNCONSOLIDATED: "Duplicate pending consolidation",
  PROVISIONAL_UNMAPPED: "Unconfirmed record",
};
const VISIBILITY_DETAIL: Record<FixtureVisibility, string> = {
  DUPLICATE_UNCONSOLIDATED: "Marked as a duplicate, but its surviving fixture is not available yet.",
  PROVISIONAL_UNMAPPED: "No provider currently reports this record; it awaits identity confirmation.",
};

function possibleFixtureDuplicates(groups: FixtureGroup[]) {
  const bySlot = new Map<string, Map<string, Fixture>>();
  for (const { competition, fixtures } of groups) {
    for (const fixture of fixtures) {
      const kickoff = Date.parse(fixture.kickoff_at);
      if (!Number.isFinite(kickoff)) continue;
      const key = JSON.stringify([competition.id, fixture.home.id, fixture.away.id, kickoff]);
      const records = bySlot.get(key) ?? new Map<string, Fixture>();
      records.set(fixture.id, fixture);
      bySlot.set(key, records);
    }
  }
  const possibleDuplicates = new Map<string, Fixture[]>();
  for (const records of bySlot.values()) {
    if (records.size < 2) continue;
    const members = [...records.values()];
    for (const member of members) possibleDuplicates.set(member.id, members);
  }
  return possibleDuplicates;
}

function FixtureResults({ date, state, expanded, setExpanded, groups, changes, now, competitionIntegrity }: { date: string; state: FixtureDayState; expanded: ExpandedRow | null; setExpanded: (row: ExpandedRow | null) => void; groups: FixtureGroup[]; changes: Record<string, FixtureChanges>; now: number; competitionIntegrity: CompetitionIntegrityControls }) {
  const possibleDuplicates = useMemo(() => possibleFixtureDuplicates(state.data ?? []), [state.data]);
  if (state.loading) return <ResourceLoading label={`Loading fixtures for ${date}…`} />;
  if (state.error && state.data === null) return <ResourceError message={state.error} retry={state.retry} />;
  const staleDateBanner = state.error
    ? state.loadedDate && state.loadedDate !== date
      ? `Could not load fixtures for ${date}: ${state.error}. Showing previously loaded fixtures for ${state.loadedDate}.`
      : `Showing previously loaded fixtures. Refresh failed: ${state.error}`
    : null;
  const refreshError = staleDateBanner && <ResourceError message={staleDateBanner} retry={state.retry} />;
  if (!groups.length) return <>{refreshError}<EmptyState title="No fixtures found" detail="No fixtures match the selected date and filters. Lower the minimum probability, change the result or use Reset Filters." /></>;
  return <>
    {refreshError}
    {groups.map((group, index) => <FixtureGroupView key={JSON.stringify([group.competition.id, index])} group={group} groupIndex={index} possibleDuplicates={possibleDuplicates} expanded={expanded} setExpanded={setExpanded} changes={changes} now={now} competitionIntegrity={competitionIntegrity} />)}
  </>;
}

function FixtureGroupView({ group, groupIndex, possibleDuplicates, expanded, setExpanded, changes, now, competitionIntegrity }: { group: FixtureGroup; groupIndex: number; possibleDuplicates: Map<string, Fixture[]>; expanded: ExpandedRow | null; setExpanded: (row: ExpandedRow | null) => void; changes: Record<string, FixtureChanges>; now: number; competitionIntegrity: CompetitionIntegrityControls }) {
  const headingId = useId();
  const occurrences = new Map<string, number>();
  return <section className="fixture-group" aria-labelledby={headingId}>
    <header>
      <div><span className="competition-mark" aria-hidden="true" /><h2 id={headingId}>{formatCompetitionDisplayName(group.competition.country, group.competition.name)}</h2><small>{formatSeasonStartYear(group.competition.season)}</small></div>
      <div className="fixture-group-meta">
        <span>{group.fixtures.length} {group.fixtures.length === 1 ? "match" : "matches"}</span>
        <CompetitionIntegrityButtons competitionId={group.competition.id} competitionName={group.competition.name} controls={competitionIntegrity} />
      </div>
    </header>
    <CompetitionIntegrityFeedback competitionId={group.competition.id} controls={competitionIntegrity} />
    <div className="fixture-columns" aria-hidden="true"><span>Status / time</span><span>Fixture identity</span><span>Score</span><span>Probabilistic 3-way</span><span>Poisson model xG</span><span>Inspect</span></div>
    {group.fixtures.map((fixture) => {
      const occurrence = occurrences.get(fixture.id) ?? 0;
      occurrences.set(fixture.id, occurrence + 1);
      const rowKey = JSON.stringify([group.competition.id, groupIndex, fixture.id, occurrence]);
      const isExpanded = expanded?.rowKey === rowKey;
      return <FixtureRow key={rowKey} fixture={fixture} competition={group.competition} possibleDuplicates={possibleDuplicates.get(fixture.id)} expanded={isExpanded} toggle={() => setExpanded(isExpanded ? null : { rowKey, fixtureId: fixture.id })} changes={changes[fixture.id]} now={now} />;
    })}
  </section>;
}

function FixtureRow({ fixture, competition, possibleDuplicates, expanded, toggle, changes, now }: { fixture: Fixture; competition: Competition; possibleDuplicates?: Fixture[]; expanded: boolean; toggle: () => void; changes?: FixtureChanges; now: number }) {
  const forecast = fixture.forecast;
  const panelId = useId();
  return <article data-fixture-id={fixture.id} className={`fixture ${expanded ? "expanded" : ""}`}>
    <button className="fixture-summary" aria-expanded={expanded} aria-controls={panelId} onClick={toggle}>
      <FixtureKickoffStatus fixture={fixture} now={now} />
      <span className={`teams${fixture.rivalry ? " has-rivalry" : ""}`}><strong><TeamName team={fixture.home} /><Scorers fixture={fixture} side="HOME" /></strong><i>vs</i><span className="away-team"><strong><TeamName team={fixture.away} /><Scorers fixture={fixture} side="AWAY" /></strong>{fixture.high_probability_markets && fixture.high_probability_markets.qualifying_count > 0 && <HighProbabilityMarker summary={fixture.high_probability_markets} fixtureStatus={fixture.status} />}{fixture.goal_scoring_outlook && <GoalScoringOutlookIndicator outlook={fixture.goal_scoring_outlook} />}</span>{fixture.rivalry && <RivalryBadge rivalry={fixture.rivalry} />}{possibleDuplicates && <span className="col-span-full justify-self-start rounded bg-mf-high px-1.5 py-0.5 text-xs text-mf-warning">Possible duplicate</span>}{fixture.visibility && <span className="col-span-full justify-self-start rounded bg-mf-high px-1.5 py-0.5 text-xs text-mf-warning" title={VISIBILITY_DETAIL[fixture.visibility]}>{VISIBILITY_LABEL[fixture.visibility]}</span>}</span>
      <span className="score">{fixtureScore(fixture)}</span>
      <span className="forecast-cell">{forecast ? <ProbabilityBar values={forecast.probabilities} /> : <span className="availability">{availabilityLabel(fixture.forecast_availability)}</span>}</span>
      <span className="xg">{forecast ? `λ ${forecast.expected_home_goals.toFixed(2)} · ${forecast.expected_away_goals.toFixed(2)}` : "—"}</span>
      <Icon name={expanded ? "chevron-up" : "chevron-down"} className="chevron" />
    </button>
    {expanded && <div id={panelId}>
      {possibleDuplicates && <section aria-label="Fixture records for this kickoff" className="mx-3 my-2 rounded border border-mf-high p-2">
        <p className="text-sm">These records share a competition, teams, and kickoff.</p>
        <ul className="mt-1 space-y-1">
          {possibleDuplicates.map((record) => <li key={record.id} className="flex flex-wrap gap-x-2 text-xs">
            <code className="break-all">{record.id}</code>
            <span>{record.provider ?? "Provider unavailable"}</span>
            {record.id === fixture.id && <span className="text-mf-muted">This fixture</span>}
          </li>)}
        </ul>
      </section>}
      <div className="mx-3 my-2"><MarkDuplicateButton candidate={{ id: fixture.id, label: `${fixture.home.name} vs ${fixture.away.name}`, kickoff_at: fixture.kickoff_at, competition: competition.name }} /></div>
      <ExpandedFixture fixture={fixture} competition={competition} changes={changes} />
    </div>}
  </article>;
}

// Only a match the server still considers in play is shown as live; a stored LIVE
// status long after kickoff is a missing result, not a live match.
function isActive(fixture: Fixture) {
  return fixture.lifecycle_state === "LIVE" && ["LIVE", "HALF_TIME"].includes(fixture.status);
}

function FixtureKickoffStatus({ fixture, now }: { fixture: Fixture; now: number }) {
  const active = isActive(fixture);
  const waiting = pendingResultLabel(fixture);
  const late = delayed(fixture, now);
  const verifiedAt = fixture.last_successful_update;
  const showLastVerified = verifiedAt && (late || hasPreviousLiveScore(fixture)) && fixture.home_score !== null && fixture.away_score !== null;
  return <span className="kickoff">
    <b>{active ? <span className="live-indicator">LIVE</span> : timeLabel(fixture.kickoff_at)}</b>
    <small>{waiting ?? fixtureStateLabel(fixture, now)}</small>
    {active && !late && !verifiedAt && fixture.freshness !== "FRESH" && <small>Checking score</small>}
    {showLastVerified && <small>Last verified at <time dateTime={verifiedAt}>{timeLabel(verifiedAt)}</time></small>}
  </span>;
}

function fixtureStateLabel(fixture: Fixture, now: number) {
  let label: string = fixture.status;
  if (fixture.status === "HALF_TIME") label = "HT";
  else if (fixture.status === "FINISHED") label = "FT";
  else if (fixture.status === "LIVE" && fixture.match_minute !== null) {
    label = `${fixture.match_minute}${fixture.added_time ? `+${fixture.added_time}` : ""}′`;
  }
  return `${label}${delayed(fixture, now) ? " · update delayed" : ""}`;
}

// The served observation of a match in play passed its freshness deadline: the last
// verified score stays visible but is not presented as current. Freshness is about
// live updates only, so a finished, upcoming or overdue fixture never shows it.
function delayed(fixture: Fixture, now: number) {
  if (!isActive(fixture)) return false;
  if (fixture.stale || fixture.freshness === "STALE") return true;
  return fixture.stale_after !== null && Date.parse(fixture.stale_after) < now;
}

function hasPreviousLiveScore(fixture: Fixture): boolean {
  return Boolean(pendingResultLabel(fixture) && fixture.last_successful_update)
    && fixture.recovery_blocker !== "IDENTITY_BLOCKED"
    && ["LIVE", "HALF_TIME"].includes(fixture.status);
}

function fixtureScore(fixture: Fixture) {
  const active = isActive(fixture);
  const displayScore = active || hasPreviousLiveScore(fixture) || ["FINISHED", "SUSPENDED", "INTERRUPTED"].includes(fixture.status);
  if (displayScore && fixture.home_score !== null && fixture.away_score !== null) return `${fixture.home_score}–${fixture.away_score}`;
  return <MissingLiveScore fixture={fixture} />;
}

function Scorers({ fixture, side }: { fixture: Fixture; side: "HOME" | "AWAY" }) {
  const grouped = new Map<string, string[]>();
  for (const event of fixture.goal_scorers.filter((item) => item.team_side === side && item.player_name)) {
    const minute = event.minute === null ? "" : `${event.minute}${event.added_time ? `+${event.added_time}` : ""}′`;
    const label = `${minute}${event.penalty ? " pen" : ""}${event.own_goal ? " OG" : ""}`.trim();
    const values = grouped.get(event.player_name!) ?? [];
    if (label) values.push(label);
    grouped.set(event.player_name!, values);
  }
  if (!grouped.size) return null;
  return <small className="goal-scorers">{[...grouped].map(([name, minutes]) => `${name} ${minutes.join(", ")}`).join(" · ")}</small>;
}

function timeLabel(value: string) { if (isDateOnlyKickoff(value)) return "TBC"; return new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: DISPLAY_TIME_ZONE }).format(new Date(value)); }
function availabilityLabel(value: string) { return value === "NOT_ENOUGH_HISTORY" ? "Not enough history" : value === "SOURCE_DATA_INCOMPLETE" ? "Source incomplete" : value === "TEMPORARILY_UNAVAILABLE" ? "Temporarily unavailable" : "Forecast unavailable"; }
function fixtureCount(groups: FixtureGroup[] | null) { return groups?.reduce((total, group) => total + group.fixtures.length, 0) ?? "—"; }

function HighProbabilityMarker({ summary, fixtureStatus }: { summary: FixtureHighProbabilitySummary; fixtureStatus: Fixture["status"] }) {
  const settled = fixtureStatus === "FINISHED" && summary.outcome?.status === "SETTLED" && summary.outcome.eligible_count > 0;
  const display = settled ? `${summary.outcome!.won_count}/${summary.outcome!.eligible_count}` : String(summary.qualifying_count);
  const label = settled
    ? `${summary.outcome!.won_count} of ${summary.outcome!.eligible_count} high-probability markets succeeded`
    : `${summary.qualifying_count} high-probability ${summary.qualifying_count === 1 ? "market" : "markets"}`;
  return (
    <span
      className="hp-indicator"
      data-testid="high-probability-indicator"
      title={label}
      aria-label={`High-Probability Markets: ${display}`}
    >
      <span className="hp-dot" aria-hidden="true" />
      {display}
    </span>
  );
}
