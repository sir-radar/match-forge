"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { LiveEventDelivery, LiveProvider, LiveSyncProviders, PostMatchCycle, SoccerVitalEventHealth, SyncRun, SyncRunHistory, SyncRunsResponse, SyncType } from "@/lib/contracts";
import { hrefFor, plainLabel } from "@/lib/resolution-url";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import { useSyncAdminState } from "@/hooks/use-sync-admin";
import { LiveUpdateStatus } from "@/components/live-update-status";
import { SoccerwaySyncOperation } from "@/components/soccerway-sync-operation";
import { SoccerVitalSyncOperation } from "@/components/soccervital-sync-operation";
import { SyncAuditLog } from "@/components/sync-audit-log";
import { countLabel, formatTime, LIVE_HISTORY_TYPES, plural, PROVIDER_LABELS, RECOVERY_OUTCOME_LABELS, runLabel, STATUS_LABELS, syncTypeLabel } from "@/lib/sync-labels";

// Live Sync is the detailed provider monitor: acquisition activity, quotas,
// cooldowns, association outcomes and provider job history. It reads the same
// sync runs, work and recovery owners as Data Sync and starts nothing on a timer.

const WINDOWS: Record<string, string> = { "1h": "Last hour", "24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days" };

type Props = { initial: LiveSyncProviders; initialStatus?: SyncRunsResponse; initialHistory?: SyncRunHistory; initialDate: string };

export function LiveSyncAdmin({ initial, initialStatus, initialHistory, initialDate }: Props) {
  const [view, setView] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const active = useRef<{ window: string; controller: AbortController; refreshPending: boolean } | null>(null);
  const sync = useSyncAdminState(initialDate, initialStatus, false);

  const load = useCallback(async (window: string) => {
    const previous = active.current;
    if (previous?.window === window) {
      previous.refreshPending = true;
      return;
    }
    previous?.controller.abort();
    const request = { window, controller: new AbortController(), refreshPending: false };
    active.current = request;
    setLoading(true);
    do {
      request.refreshPending = false;
      try {
        const next = await api.liveSyncProviders(window, request.controller.signal);
        if (active.current !== request) return;
        setView(next);
        setError(null);
      } catch (cause) {
        if (active.current !== request) return;
        setError(cause instanceof ApiError ? cause.message : "Provider status could not be refreshed.");
      }
    } while (request.refreshPending);
    active.current = null;
    setLoading(false);
  }, []);

  useEffect(() => () => {
    active.current?.controller.abort();
    active.current = null;
  }, []);

  const refresh = () => { void load(active.current?.window ?? view.window); };
  // Provider metrics follow committed sync-run changes, coalesced; no polling.
  const reload = useCoalesced(refresh, 5000);
  useLiveScope("admin:sync", initial.checkpoint ?? "", {
    onChange: (event) => { if (event.entity_type === "sync_run") reload(); },
    onReset: () => { reload(); },
    onResume: refresh,
  });

  const revision = sync.runs.length + sync.active.length;
  return <div className="page sync-admin">
    <header className="page-heading"><div>
      <h1>Live Sync</h1>
      <p>Provider activity, request budgets and fetch history. Routine operations stay on <Link className="underline" href="/admin/data-sync">Data Sync</Link>; coverage audits and reconciliation live on <Link className="underline" href="/admin/provider-coverage">Provider Coverage &amp; Integrity</Link>.</p>
      <LiveUpdateStatus available={Boolean(initial.checkpoint)} onRefresh={refresh} />
    </div></header>
    <div className="filter-strip items-end" role="group" aria-label="Monitoring controls">
      <label>Monitoring window<select value={view.window} onChange={(event) => void load(event.target.value)}>
        {Object.entries(WINDOWS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <button type="button" className="min-h-8 border px-3" onClick={refresh} disabled={loading}>{loading ? "Refreshing…" : "Refresh providers"}</button>
      <span role="status" className="text-xs">Updated {formatTime(view.observed_at)}</span>
    </div>
    {error && <div className="sync-error" role="alert"><strong>Provider status unavailable</strong><span>{error} Showing the last loaded status.</span></div>}
    <div className="grid gap-3.5 lg:grid-cols-3">
      {view.providers.map((provider) => <ProviderCard key={provider.provider} provider={provider} enabled={enabled(view, provider.provider)} livePolling={provider.provider === "pitchapi" ? view.configuration.pitchapi_live_enabled : null} configuration={view.configuration} />)}
    </div>
    {view.delivery && <EventDelivery delivery={view.delivery} />}
    {sync.active.length > 0 && <section className="sync-status" role="status" aria-live="polite">
      <strong>Active operations</strong>{sync.active.map((run) => <span key={run.run_id}>{STATUS_LABELS[run.status]} · {runLabel(run)}</span>)}
    </section>}
    <SyncAuditLog title="Provider operations" initial={initialHistory} defaults={{ type: LIVE_HISTORY_TYPES.join(",") }} typeOptions={LIVE_HISTORY_TYPES}
      revision={revision} onRetry={async (run) => { await sync.retry(run); }} retryBlocked={(run) => sync.loading || sync.retryBlocked(run)} />
    <HistoryQueue sync={sync} />
    <ManualFetch sync={sync} configuration={view.configuration} />
  </div>;
}

function EventDelivery({ delivery }: { delivery: LiveEventDelivery }) {
  const { publications, p50_seconds: median, p95_seconds: p95, max_seconds: max } = delivery;
  const latency = median !== null && p95 !== null && max !== null
    ? `p50 ${median}s · p95 ${p95}s · max ${max}s` : "No timings in this window";
  return <section className="coverage-panel" aria-labelledby="score-event-delivery">
    <header><h2 id="score-event-delivery">Score event delivery</h2></header>
    <dl>
      <Metric term="Published score and status events sampled" value={countLabel(publications)} />
      <Metric term="Recorded to published" value={latency} />
      <Metric term="Pending publication" value={countLabel(delivery.pending)} />
      {delivery.oldest_pending_seconds !== null && <Metric term="Oldest pending event" value={`${Math.max(0, Math.floor(delivery.oldest_pending_seconds))}s`} />}
      {delivery.clock_skew > 0 && <Metric term="Timings excluded for clock skew" value={countLabel(delivery.clock_skew)} />}
    </dl>
    <p className="px-3 pb-3 text-xs">Timings use the latest {countLabel(delivery.sample_limit)} recorded events in the selected window.</p>
  </section>;
}

// Background provider history acquisition, moved from Data Sync. Throughput
// stays unavailable until a full scheduling interval has been measured.
function HistoryQueue({ sync }: { sync: SyncState }) {
  const { coverage, loading, providerConfiguration } = sync;
  const schedule = providerConfiguration.history_sync_enabled === undefined ? "Unknown" : providerConfiguration.history_sync_enabled ? `Every ${providerConfiguration.history_sync_interval ?? "unknown interval"}` : "Off";
  return <details className="coverage-panel">
    <summary className="cursor-pointer p-3 font-semibold">Provider history queue · schedule {schedule}</summary>
    {loading ? <p className="p-3">Loading history acquisition…</p> : !coverage?.provider_history ? <p className="p-3">History queue diagnostics are unavailable.</p>
      : coverage.provider_history.map((item) => <div key={item.provider}><h3 className="px-3 pt-2 font-semibold">{PROVIDER_LABELS[item.provider] ?? item.provider}</h3><dl>
        <Metric term="Pending / running / completed" value={`${item.pending} / ${item.running} / ${item.completed}`} />
        <Metric term="Failed / deferred" value={`${item.failed} / ${item.deferred}`} />
        <Metric term="Requests today / historical" value={`${item.requests_used} / ${item.historical_requests_used}`} />
        <Metric term="Quota remaining" value={item.exhausted ? "Exhausted" : item.remaining_requests === null ? "Unknown" : String(item.remaining_requests)} />
        <Metric term="Deferred until" value={formatTime(item.deferred_until)} />
        <Metric term="Oldest pending observed" value={formatTime(item.oldest_pending_observed_at)} />
        <Metric term="Completions per hour" value={item.completions_per_hour === null ? "Unavailable" : item.completions_per_hour.toFixed(2)} />
        <Metric term="Estimated drain" value={item.estimated_drain_hours === null ? "Unavailable" : `About ${item.estimated_drain_hours.toFixed(1)} hours`} />
      </dl></div>)}
  </details>;
}

function enabled(view: LiveSyncProviders, provider: LiveProvider["provider"]): boolean | null {
  if (provider === "fotmob") return view.configuration.fotmob_enabled;
  if (provider === "pitchapi") return view.configuration.pitchapi_enabled;
  if (provider === "soccerway") return view.configuration.soccerway_live_enabled;
  if (provider === "soccervital") return view.configuration.soccervital_live_enabled ?? null;
  if (provider === "btfscores") return view.configuration.btfscores_enabled ?? null;
  return null;
}

function ProviderCard({ provider, enabled: on, livePolling, configuration }: { provider: LiveProvider; enabled: boolean | null; livePolling: boolean | null; configuration: LiveSyncProviders["configuration"] }) {
  const name = PROVIDER_LABELS[provider.provider];
  const associations = provider.associations;
  const verified = associations ? (associations.AUTO_ACCEPTED ?? 0) + (associations.MANUAL_ACCEPTED ?? 0) : null;
  const recovery = Object.entries(provider.recovery).sort(([, left], [, right]) => right - left);
  return <section className="coverage-panel" aria-labelledby={`provider-${provider.provider}`}>
    <header><h2 id={`provider-${provider.provider}`}>{name}</h2><span>{providerState(provider, on)}</span></header>
    <dl className="!grid-cols-2">
      <Metric term="Last attempted" value={formatTime(provider.refresh?.last_attempt_at)} />
      <Metric term="Last successful" value={formatTime(provider.refresh?.last_success_at ?? provider.runs.last_succeeded_at)} />
      <Metric term="Next scheduled attempt" value={provider.refresh?.next_attempt_at ? formatTime(provider.refresh.next_attempt_at) : "Unknown"} />
      <Metric term="Latest new match data" value={provider.observations ? formatTime(provider.observations.last_new_observation_at) : "Not recorded"} />
      <Metric term="Jobs active · succeeded · failed" value={`${provider.runs.active} · ${provider.runs.succeeded} · ${provider.runs.failed}`} />
      {provider.runs.last_heartbeat_at && <Metric term="Active worker heartbeat" value={formatTime(provider.runs.last_heartbeat_at)} />}
      <Metric term="Fixtures checked" value={countLabel(provider.observations?.fixtures_seen)} />
      <Metric term="Score and state changes" value={countLabel(provider.observations?.match_state_changes)} />
      <Metric term="New verified associations" value={countLabel(verified)} />
      <Metric term="Unmatched fixtures" value={countLabel(provider.observations?.unmatched_fixtures)} />
      <Metric term="Conflicting associations" value={countLabel(associations ? associations.CONTRADICTORY ?? 0 : null)} />
      <Metric term="Resources cooling down" value={countLabel(provider.refresh?.cooling_down)} />
      <Metric term="Requests today" value={quota(provider)} />
      {livePolling !== null && <Metric term="Live snapshot polling" value={livePolling ? "On" : "Off"} />}
      {livePolling !== null && <Metric term="Live snapshots accepted · refused" value={liveSnapshots(provider)} />}
      {provider.provider === "soccerway" && <>
        <Metric term="Live score synchronization" value={configuration.soccerway_live_enabled ? "Enabled" : "Disabled"} />
        <Metric term="Automatic historical backfill" value={configuration.soccerway_automatic_backfill_enabled ? "Enabled" : "Disabled"} />
        <Metric term="Manual historical backfill" value={configuration.soccerway_manual_backfill_enabled === false ? "Disabled" : "Enabled"} />
        <Metric term="Live sessions" value={liveSessions(provider)} />
      </>}
      {provider.post_match && <PostMatch cycle={provider.post_match} />}
      {provider.events && <SoccerVitalEvents health={provider.events} />}
      {provider.live_reliability && <SoccerwayReliability metrics={provider.live_reliability} />}
      {provider.discrepancies && <Metric term="Live states held for review" value={discrepancies(provider)} />}
    </dl>
    {provider.fixture_discovery && <details className="p-3">
      <summary className="cursor-pointer">Soccerway fixture discovery</summary>
      {Object.keys(provider.fixture_discovery).length === 0 ? <p className="mt-2 text-sm">No discovery attempts in this window.</p> :
        <ul className="mt-2 text-sm">
          {Object.entries(provider.fixture_discovery).map(([reason, count]) =>
            <li key={reason}>{plainLabel(reason)} · {countLabel(count)}</li>)}
        </ul>}
      <Link className="underline" href={hrefFor({ tab: "fixtures", provider: "soccerway", kind: "fixture_discovery" })}>Open Soccerway fixture diagnostics</Link>
    </details>}
    {recovery.length > 0 && <details className="p-3"><summary className="cursor-pointer">Open result recovery · {plural(recovery.reduce((sum, [, count]) => sum + count, 0), "fixture")}</summary>
      <ul className="mt-2 text-sm">{recovery.map(([outcome, count]) => <li key={outcome}>{RECOVERY_OUTCOME_LABELS[outcome] ?? outcome}: {count.toLocaleString("en-GB")}</li>)}</ul>
    </details>}
    <details className="px-3 pb-3"><summary className="cursor-pointer text-sm">Technical details</summary><pre className="max-h-64 overflow-auto text-xs">{JSON.stringify(provider, null, 2)}</pre></details>
  </section>;
}

function providerState(provider: LiveProvider, on: boolean | null): string {
  if (on === false) return "Disabled";
  if (provider.runs.active > 0) return "Running";
  if (provider.refresh && provider.refresh.failing_resources > 0) return `${provider.refresh.failing_resources} failing resources`;
  if (provider.quota?.exhausted) return "Quota exhausted";
  return on === null ? "Configured by schedule" : "Enabled";
}

function liveSnapshots(provider: LiveProvider): string {
  const live = provider.live_snapshots;
  if (!live) return "None in this window";
  const extra = [
    live.rate_limited > 0 ? `${live.rate_limited} rate limited` : "",
    live.stale_snapshots > 0 ? `${live.stale_snapshots} stale` : "",
    live.max_snapshot_age_seconds === null ? "" : `oldest ${live.max_snapshot_age_seconds}s`,
    live.fallback_polls > 0 ? `${live.fallback_polls} fallback polls` : "",
    live.skipped_fotmob_fresh > 0 ? `${live.skipped_fotmob_fresh} left to FotMob or Soccerway` : "",
  ].filter(Boolean).join(" · ");
  return `${live.accepted.toLocaleString("en-GB")} · ${live.refused.toLocaleString("en-GB")} of ${live.requests.toLocaleString("en-GB")} requests${extra ? ` · ${extra}` : ""}`;
}

function liveSessions(provider: LiveProvider): string {
  const live = provider.live_sessions;
  if (!live) return "None in this window";
  return [
    `${plural(live.sessions, "session")} · ${Math.round(live.session_seconds / 60).toLocaleString("en-GB")} min`,
    `${plural(live.change_requests, "successful change poll")} · ${plural(live.failed_requests, "failed request")}`,
    live.max_covered_fixtures === null ? "" : `up to ${plural(live.max_covered_fixtures, "fixture")} covered`,
    live.max_discovery_candidates === null ? "" : `up to ${plural(live.max_discovery_candidates, "unmapped fixture")} checked`,
    live.newly_mapped === null ? "" : `${plural(live.newly_mapped, "new mapping")}`,
    live.change_lag_p95_seconds === null ? "" : `provider to fetch · median session p50 ${live.change_lag_p50_seconds ?? "?"}s · highest session p95 ${live.change_lag_p95_seconds}s`,
    `${live.canonical_updates.toLocaleString("en-GB")} score updates`,
    live.listing_rereads > 0 ? `${countLabel(live.listing_rereads)} listing ${live.listing_rereads === 1 ? "refresh" : "refreshes"}` : "",
  ].filter(Boolean).join(" · ");
}

function SoccerVitalEvents({ health }: { health: SoccerVitalEventHealth }) {
  return <>
    <Metric term="Live event fetching status" value={plainLabel(health.live_health_status)} />
    <Metric term="Last successful event fetch" value={health.last_event_fetch_at ? formatTime(health.last_event_fetch_at) : "Never"} />
    <Metric term="Returned by SoccerVital (events · empty)" value={`${countLabel(health.matches_with_events)} with events · ${countLabel(health.matches_empty)} empty (not an error)`} />
    <Metric term="Persisted SoccerVital events" value={countLabel(health.total_events)} />
    <Metric term="Canonical linkage (linked · unlinked)" value={`${countLabel(health.linked_matches)} linked · ${countLabel(health.unlinked_matches)} unlinked`} />
    <Metric term="Awaiting review · awaiting repair" value={`${countLabel(health.awaiting_review_matches)} awaiting review · ${countLabel(health.awaiting_repair_matches)} awaiting repair`} />
    <Metric term="App serving (served · shadowed)" value={`${countLabel(health.served_matches)} served · ${countLabel(health.shadowed_matches)} shadowed by higher-priority provider`} />
    <Metric term="Recent failed · cancelled live runs" value={`${countLabel(health.recent_failed_runs)} · ${countLabel(health.recent_cancelled_runs)}`} />
  </>;
}

function PostMatch({ cycle }: { cycle: PostMatchCycle }) {
  const run = cycle.last_run;
  return <>
    <Metric term="Last successful post-match retrieval" value={cycle.last_succeeded_at ? formatTime(cycle.last_succeeded_at) : "Never"} />
    <Metric term="Last completed matchday" value={cycle.last_matchday ?? "None"} />
    {run && <>
      <Metric term="Latest post-match run" value={[plainLabel(run.status), run.stopped ? plainLabel(run.stopped) : ""].filter(Boolean).join(" · ")} />
      <Metric term="Competitions examined" value={countLabel(run.competitions_examined)} />
      <Metric term="Finished matches found · processed" value={`${countLabel(run.matches_discovered)} · ${countLabel(run.matches_processed)}`} />
      <Metric term="Not finished · failed" value={`${countLabel(run.matches_incomplete)} · ${countLabel(run.matches_failed)}`} />
      <Metric term="Events retrieved" value={countLabel(run.events_stored)} />
      <Metric term="Statistics retrieved" value={`${countLabel(run.statistics_stored)} (the site publishes none)`} />
      <Metric term="Matches waiting · expired" value={`${countLabel(run.backlog)} · ${countLabel(run.expired_matches)}`} />
    </>}
  </>;
}

function SoccerwayReliability({ metrics }: { metrics: NonNullable<LiveProvider["live_reliability"]> }) {
  const { handoffs, handoff_p50_seconds: median, handoff_p95_seconds: p95, handoff_max_seconds: max, ends } = metrics;
  const latency = handoffs > 0 ? `${plural(handoffs, "handoff")} · p50 ${median}s · p95 ${p95}s · max ${max}s` : "No completed handoffs in this window";
  return <>
    <Metric term="Session handoff latency" value={latency} />
    <Metric term="Targets missing from listing" value={countLabel(ends.TARGETS_NOT_LISTED ?? 0)} />
    <Metric term="Listings unavailable" value={countLabel(ends.LISTING_UNAVAILABLE ?? 0)} />
  </>;
}

function discrepancies(provider: LiveProvider): string {
  const held = provider.discrepancies;
  if (!held) return "Not recorded";
  const recent = [held.score_conflicts > 0 ? `${held.score_conflicts} score conflicts` : "", held.contradicted_finals > 0 ? `${held.contradicted_finals} contradicted finals` : ""].filter(Boolean).join(" · ");
  return `${held.open.toLocaleString("en-GB")} open${recent ? ` · ${recent}` : ""}${held.last_detected_at ? ` · last ${formatTime(held.last_detected_at)}` : ""}`;
}

function quota(provider: LiveProvider): string {
  const budget = provider.quota;
  if (!budget) return "Unknown";
  if (budget.exhausted) return `${budget.requests_used.toLocaleString("en-GB")} used · exhausted`;
  const remaining = budget.remaining_requests === null ? "remaining unknown" : `${budget.remaining_requests.toLocaleString("en-GB")} left`;
  return `${budget.requests_used.toLocaleString("en-GB")} used · ${remaining}${budget.deferred_until ? ` · paused until ${formatTime(budget.deferred_until)}` : ""}`;
}

type SyncState = ReturnType<typeof useSyncAdminState>;

// Advanced manual provider fetches, moved here from Data Sync. Scheduled
// acquisition keeps running without them.
function ManualFetch({ sync, configuration }: { sync: SyncState; configuration: LiveSyncProviders["configuration"] }) {
  const { filters, setFilters, laneBusy, loading, actionErrors, start, submitting } = sync;
  const fetches: { type: SyncType; label: string; on: boolean; run: (body: Record<string, string>) => Promise<SyncRun> }[] = [
    { type: "FOTMOB_SYNC", label: "Fetch FotMob", on: configuration.fotmob_enabled, run: api.startFotMobSync },
    { type: "PITCHAPI_SYNC", label: "Fetch PitchAPI", on: configuration.pitchapi_enabled, run: api.startPitchAPISync },
  ];
  return <details className="coverage-panel">
    <summary className="cursor-pointer p-3 font-semibold">Advanced: fetch a provider now</summary>
    <p className="px-3 text-sm">Scheduled updates run automatically. Use this only to fetch a specific date immediately; provider limits and cooldowns still apply.</p>
    <div className="sync-controls flex-wrap">
      <label>Date<input type="date" value={filters.date} onChange={(event) => setFilters({ ...filters, date: event.target.value })} /></label>
      {fetches.map((item) => <button key={item.type} type="button" className="min-h-9 border px-4 font-semibold disabled:opacity-40" title={sync.blockedReason(item.type)}
        disabled={loading || !item.on || laneBusy(item.type)} aria-busy={submitting[item.type] === item.type}
        onClick={() => void start(item.type, item.run)}>{submitting[item.type] === item.type ? "Starting…" : item.on ? item.label : `${item.label} (disabled)`}</button>)}
    </div>
    {Object.entries(actionErrors).filter(([key, message]) => message && key !== "SOCCERWAY_LIVE" && !sync.runs.some((run) => run.run_id === key && run.sync_type === "SOCCERWAY_LIVE")).map(([key, message]) => <p key={key} role="alert" className="px-3 pb-2 text-sm">{syncTypeLabel(key as SyncType) ?? "Sync"}: {message}</p>)}
    <div className="sync-actions"><SoccerwaySyncOperation sync={sync} type="SOCCERWAY_LIVE" /><SoccerVitalSyncOperation sync={sync} type="SOCCERVITAL_LIVE" /></div>
  </details>;
}

function Metric({ term, value }: { term: string; value: string }) { return <div><dt>{term}</dt><dd>{value}</dd></div>; }
