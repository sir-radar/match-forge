"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError } from "@/lib/api";
import type { ExternalCollectionSummary, ExternalSourceCollection, SyncRun, SyncRunHistory, SyncRunHistoryItem, SyncType } from "@/lib/contracts";
import { issueCategory } from "@/lib/external-source-actions";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import { FullSyncStages } from "@/components/full-sync-stages";
import { TableScroll } from "@/components/table-scroll";
import { durationLabel, externalCollectionLabel, formatTime, plural, runLabel, runSummary, STATUS_LABELS, syncTypeLabel } from "@/lib/sync-labels";

// The shared, backend-paged sync-run audit log. Filters and page size are sent to
// the API; nothing is sliced in the browser. Committed admin:sync changes reload
// the first page in place; on a later page they only offer "Show newest", so an
// operator reading history keeps their page, filters and scroll position.

export type AuditFilters = { status: string; window: string; q: string; type: string; page_size: string };
const DEFAULT_AUDIT_FILTERS: AuditFilters = { status: "", window: "", q: "", type: "", page_size: "25" };

function auditQuery(filters: AuditFilters, defaults: Record<string, string> = {}, cursor?: string): URLSearchParams {
  const query = new URLSearchParams(defaults);
  for (const [key, value] of Object.entries(filters)) if (value) query.set(key, value);
  if (cursor) query.set("cursor", cursor);
  return query;
}

/** The page's own run state and stop action, for a log that controls operations. */
type RunControls = {
  runs: SyncRun[];
  canStop: (run: SyncRun) => boolean;
  stopping: (run: SyncRun) => boolean;
  onStop: (run: SyncRun) => void;
};

function runActive(run: SyncRun): boolean { return run.status === "QUEUED" || run.status === "RUNNING"; }

// A run the page already knows has ended replaces its older active row. With
// pin, every active run leads the list: frequent live runs would otherwise push
// a long one, and its Stop button, off the first page.
function currentRows(items: SyncRunHistoryItem[], runs: SyncRun[], pin: boolean): SyncRunHistoryItem[] {
  const known = new Map(runs.map((run) => [run.run_id, run]));
  const rows = items.map((item) => {
    const latest = known.get(item.run_id);
    return latest && runActive(item) && !runActive(latest) ? { ...latest, retryable: false } : item;
  });
  if (!pin) return rows;
  const listed = new Set(items.map((item) => item.run_id));
  const unlisted = runs.filter((run) => runActive(run) && !listed.has(run.run_id)).map((run) => ({ ...run, retryable: false }));
  const active = [...unlisted, ...rows.filter(runActive)].sort((a, b) => Date.parse(b.requested_at) - Date.parse(a.requested_at));
  return [...active, ...rows.filter((run) => !runActive(run))];
}

type Props = {
  title: string;
  initial?: SyncRunHistory;
  initialFilters?: AuditFilters;
  /** Filters applied when the operator has not chosen one, such as provider operations on Live Sync. */
  defaults?: Record<string, string>;
  typeOptions?: SyncType[];
  /** Retry through the page's sync state; the backend still decides. */
  onRetry?: (run: SyncRunHistoryItem) => Promise<void>;
  retryBlocked?: (run: SyncRunHistoryItem) => boolean;
  /** Changes when the page knows a run started or finished, to reload page one. */
  revision?: number;
  controls?: RunControls;
  /** Messages about the listed operations, such as a failed stop. */
  children?: ReactNode;
};

export function SyncAuditLog({ title, initial, initialFilters = DEFAULT_AUDIT_FILTERS, defaults = {}, typeOptions = [], onRetry, retryBlocked, revision = 0, controls, children }: Props) {
  const [filters, setFilters] = useState<AuditFilters>(initialFilters);
  const [history, setHistory] = useState<SyncRunHistory | null>(initial ?? null);
  const [cursors, setCursors] = useState<string[]>([]);
  const [loading, setLoading] = useState(!initial);
  const [error, setError] = useState<string | null>(null);
  const [newer, setNewer] = useState(false);
  const [retrying, setRetrying] = useState<string | null>(null);
  // Durations of running operations use the page's read time, so server and
  // client render the same text; each reload advances it.
  const [now, setNow] = useState(() => initial ? Date.parse(initial.observed_at) : 0);
  const [resetCount, setResetCount] = useState(0);
  const request = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const defaultsKey = JSON.stringify(defaults);
  const cursor = cursors.at(-1);

  const load = useCallback(async (next: AuditFilters, nextCursor?: string) => {
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    const generation = ++request.current;
    setLoading(true);
    try {
      const page = await api.syncRunHistory(auditQuery(next, JSON.parse(defaultsKey) as Record<string, string>, nextCursor), abort.signal);
      if (generation !== request.current || abort.signal.aborted) return;
      setHistory(page); setError(null); setNow(Date.now());
      if (!nextCursor) setNewer(false);
    } catch (cause) {
      if (generation !== request.current || abort.signal.aborted) return;
      setError(cause instanceof ApiError ? cause.message : "The audit log could not be loaded. Retry in a moment.");
    } finally {
      if (generation === request.current && !abort.signal.aborted) setLoading(false);
    }
  }, [defaultsKey]);

  useEffect(() => () => controller.current?.abort(), []);

  const firstRender = useRef(Boolean(initial));
  useEffect(() => {
    if (firstRender.current) { firstRender.current = false; return; }
    let cancelled = false;
    queueMicrotask(() => { if (!cancelled) void load(filters, cursor); });
    return () => { cancelled = true; };
  }, [filters, cursor, load]);

  const reloadFirst = useCoalesced(() => { if (cursors.length === 0) void load(filters); else setNewer(true); }, 750);
  const seenRevision = useRef(revision);
  useEffect(() => {
    if (revision === seenRevision.current) return;
    seenRevision.current = revision;
    reloadFirst();
  }, [revision, reloadFirst]);
  useLiveScope("admin:sync", history?.checkpoint ?? (initial ? initial.checkpoint ?? "" : null), {
    onChange: (event) => { if (event.entity_type === "sync_run") reloadFirst(); },
    onReset: () => { reloadFirst(); },
  });

  const update = (change: Partial<AuditFilters>) => { setCursors([]); setFilters((current) => ({ ...current, ...change })); };
  const retry = async (run: SyncRunHistoryItem) => {
    if (!onRetry) return;
    setRetrying(run.run_id);
    try { await onRetry(run); } finally { setRetrying(null); }
  };
  const items = history?.items ?? [];
  const start = history ? cursors.length * history.page_size + (items.length ? 1 : 0) : 0;
  const end = history ? cursors.length * history.page_size + items.length : 0;
  const filtered = Boolean(filters.status || filters.window || filters.q || filters.type);
  const rows = currentRows(items, controls?.runs ?? [], controls !== undefined && cursors.length === 0 && !filtered);
  const activeCount = controls?.runs.filter(runActive).length ?? 0;

  return <section className="run-history" aria-labelledby="audit-log-title" aria-busy={loading}>
    <header><div><small>Audit log</small><h2 id="audit-log-title">{title}</h2></div>{history && <span role="status">{activeCount > 0 && `${activeCount.toLocaleString("en-GB")} active · `}{plural(history.total, "operation")}</span>}</header>
    <AuditFilterBar filters={filters} typeOptions={typeOptions} update={update} resetCount={resetCount} />
    {children}
    {newer && <p className="sync-status" role="status">New operations have arrived. <button type="button" className="ml-2 underline" onClick={() => { setNewer(false); if (cursors.length > 0) setCursors([]); else void load(filters); }}>Show newest</button></p>}
    {error && <div className="sync-error" role="alert"><strong>Audit log unavailable</strong><span>{error}</span><button type="button" onClick={() => void load(filters, cursor)}>Retry</button></div>}
    <AuditTableBody
      title={title}
      hasHistory={Boolean(history)}
      loading={loading}
      filtered={filtered}
      rows={rows}
      now={now}
      retrying={retrying}
      controls={controls}
      onRetry={onRetry ? (run) => void retry(run) : undefined}
      retryBlocked={retryBlocked}
      onClearFilters={() => { setResetCount((count) => count + 1); update({ status: "", window: "", q: "", type: "" }); }}
    />
    {history && (
      <AuditPagination
        start={start}
        end={end}
        total={history.total}
        itemCount={items.length}
        pageSize={filters.page_size}
        hasPrev={cursors.length > 0}
        hasNext={Boolean(history.next_cursor)}
        loading={loading}
        onPageSizeChange={(size) => update({ page_size: size })}
        onPrev={() => setCursors((stack) => stack.slice(0, -1))}
        onNext={() => setCursors((stack) => history.next_cursor ? [...stack, history.next_cursor] : stack)}
      />
    )}
  </section>;
}

function AuditTableBody({
  title,
  hasHistory,
  loading,
  filtered,
  rows,
  now,
  retrying,
  controls,
  onRetry,
  retryBlocked,
  onClearFilters,
}: {
  title: string;
  hasHistory: boolean;
  loading: boolean;
  filtered: boolean;
  rows: SyncRunHistoryItem[];
  now: number;
  retrying: string | null;
  controls?: RunControls;
  onRetry?: (run: SyncRunHistoryItem) => void;
  retryBlocked?: (run: SyncRunHistoryItem) => boolean;
  onClearFilters: () => void;
}) {
  if (!hasHistory && loading) return <p>Loading operations…</p>;
  if (rows.length === 0) {
    return (
      <p>
        {filtered ? "No operations match these filters." : "No operations recorded yet."}
        {filtered && <button type="button" className="ml-2 underline" onClick={onClearFilters}>Clear filters</button>}
      </p>
    );
  }
  return (
    <TableScroll label={`${title} table`}>
      <table className="w-full text-sm">
        <caption className="sr-only">{title}, {controls ? "active operations first, then newest first" : "newest first"}</caption>
        <thead><tr><th scope="col">Time</th><th scope="col">Operation</th><th scope="col">Status</th><th scope="col">Duration</th><th scope="col">Summary</th><th scope="col">Action</th></tr></thead>
        <tbody>
          {rows.map((run) => (
            <AuditRow
              key={run.run_id}
              run={run}
              now={now}
              busy={retrying === run.run_id}
              canRetry={Boolean(onRetry) && run.retryable && !(retryBlocked?.(run) ?? false)}
              onRetry={() => onRetry?.(run)}
              stopping={controls?.stopping(run) ?? false}
              onStop={controls && runActive(run) && controls.canStop(run) ? () => controls.onStop(run) : undefined}
            />
          ))}
        </tbody>
      </table>
    </TableScroll>
  );
}

function AuditPagination({
  start,
  end,
  total,
  itemCount,
  pageSize,
  hasPrev,
  hasNext,
  loading,
  onPageSizeChange,
  onPrev,
  onNext,
}: {
  start: number;
  end: number;
  total: number;
  itemCount: number;
  pageSize: string;
  hasPrev: boolean;
  hasNext: boolean;
  loading: boolean;
  onPageSizeChange: (size: string) => void;
  onPrev: () => void;
  onNext: () => void;
}) {
  return (
    <nav className="table-pagination px-3 pb-3" aria-label="Audit log pages">
      <p>{itemCount ? `${start.toLocaleString("en-GB")}–${end.toLocaleString("en-GB")} of ${total.toLocaleString("en-GB")}` : "0 operations"}</p>
      <label>Rows<select value={pageSize} onChange={(event) => onPageSizeChange(event.target.value)}>{["10", "25", "50"].map((size) => <option key={size}>{size}</option>)}</select></label>
      <div>
        <button type="button" disabled={!hasPrev || loading} onClick={onPrev}>Newer</button>
        <button type="button" disabled={!hasNext || loading} onClick={onNext}>Older</button>
      </div>
    </nav>
  );
}

function AuditFilterBar({ filters, typeOptions, update, resetCount }: { filters: AuditFilters; typeOptions: SyncType[]; update: (change: Partial<AuditFilters>) => void; resetCount: number }) {
  const [search, setSearch] = useState(filters.q);
  const [prevQ, setPrevQ] = useState(filters.q);
  const [lastSubmittedQ, setLastSubmittedQ] = useState(filters.q);
  const [prevReset, setPrevReset] = useState(resetCount);
  if (resetCount !== prevReset) {
    setPrevReset(resetCount);
    setPrevQ(filters.q);
    setLastSubmittedQ(filters.q);
    setSearch(filters.q);
  } else if (filters.q !== prevQ) {
    setPrevQ(filters.q);
    if (filters.q !== lastSubmittedQ) {
      setSearch(filters.q);
      setLastSubmittedQ(filters.q);
    }
  }
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  useEffect(() => { if (search === filters.q) clearTimeout(timer.current); }, [search, filters.q, resetCount]);
  const onSearchChange = (value: string) => {
    setSearch(value);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      const next = value.trim();
      setLastSubmittedQ(next);
      update({ q: next });
    }, 400);
  };
  return <div className="filter-strip mx-3 mt-3" role="search" aria-label="Filter operations">
    {typeOptions.length > 0 && <label>Operation<select value={filters.type} onChange={(event) => update({ type: event.target.value })}>
      <option value="">All operations</option>{typeOptions.map((type) => <option key={type} value={type}>{syncTypeLabel(type)}</option>)}
    </select></label>}
    <label>Status<select value={filters.status} onChange={(event) => update({ status: event.target.value })}>
      <option value="">Any status</option>{Object.entries(STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select></label>
    <label>Time range<select value={filters.window} onChange={(event) => update({ window: event.target.value })}>
      <option value="">All time</option><option value="1h">Last hour</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option><option value="30d">Last 30 days</option>
    </select></label>
    <label>Search<input type="search" value={search} maxLength={100} placeholder="Error text, competition…" onChange={(event) => onSearchChange(event.target.value)} /></label>
  </div>;
}

type AuditRowProps = {
  run: SyncRunHistoryItem; now: number; busy: boolean; canRetry: boolean; onRetry: () => void;
  stopping: boolean;
  /** Absent when the run cannot be stopped from this log. */
  onStop?: () => void;
};

function AuditRow({ run, now, busy, canRetry, onRetry, stopping, onStop }: AuditRowProps) {
  return <tr>
    <td><time dateTime={run.started_at ?? run.requested_at}>{formatTime(run.started_at ?? run.requested_at)}</time></td>
    <th scope="row">{runLabel(run)}</th>
    <td><span className={`run-status ${run.status.toLowerCase()}`}>{STATUS_LABELS[run.status]}</span></td>
    <td>{durationLabel(run, now)}</td>
    <td><details><summary>{runSummary(run)}</summary>
      {run.full_sync && <FullSyncStages run={run} pipeline={run.full_sync} />}
      {run.external_collection && <ExternalCollectionDetails collection={run.external_collection} fullSync={run.sync_type === "ALL_DATA"} />}
      <dl className="grid gap-1 p-2 text-xs">
        <div><dt className="inline font-semibold">Run ID: </dt><dd className="inline break-all">{run.run_id}</dd></div>
        <div><dt className="inline font-semibold">Requested: </dt><dd className="inline">{formatTime(run.requested_at)}</dd></div>
        {Object.keys(run.parameters).length > 0 && <div><dt className="font-semibold">Parameters</dt><dd><pre tabIndex={0} role="region" aria-label="Run parameters">{JSON.stringify(run.parameters, null, 2)}</pre></dd></div>}
        {run.error_message && (run.external_collection || run.full_sync) && <div><dt className="font-semibold">Run error</dt><dd>{run.error_message}</dd></div>}
        <div><dt className="font-semibold">Technical summary</dt><dd><pre tabIndex={0} role="region" aria-label="Technical summary">{JSON.stringify(run.summary, null, 2)}</pre></dd></div>
      </dl>
    </details></td>
    <td>{onStop && <button type="button" className="stop" onClick={onStop} disabled={stopping} aria-label={`Stop ${runLabel(run)} from ${formatTime(run.requested_at)}`}>{stopping ? "Stopping…" : "Stop"}</button>}
      {canRetry && <button type="button" onClick={onRetry} disabled={busy} aria-label={`Retry ${runLabel(run)} from ${formatTime(run.requested_at)}`}>{busy ? "Retrying…" : "Retry"}</button>}</td>
  </tr>;
}

const COLLECTION_OUTCOMES: Record<string, string> = {
  ENABLED: "Collected",
  NO_PREDICTIONS: "No predictions available",
  NO_DATE_PAGE: "No page for this date",
  NOT_YET_PUBLISHED: "Predictions not published yet",
  SOURCE_DISABLED: "Source disabled",
  SOURCE_BUSY: "Source is already running",
  SOURCE_COOLDOWN: "Source is cooling down",
  PARTIAL: "Completed with issues",
  PERSISTENCE_FAILED: "Persistence failed",
  DATE_MISMATCH: "Page date did not match",
};

function ExternalCollectionDetails({ collection, fullSync }: { collection: ExternalCollectionSummary; fullSync: boolean }) {
  return <div className="min-w-44 max-w-md space-y-2 p-2 text-xs">
    {fullSync && <p><strong>External predictions</strong> · {externalCollectionLabel(collection)}</p>}
    {collection.issue && <p>{collection.issue}</p>}
    {collection.sources.length > 0 && <ul className="space-y-2">
      {collection.sources.map((source) => <ExternalSourceResult key={`${source.source}:${source.requested_date}`} source={source} />)}
    </ul>}
  </div>;
}

function ExternalSourceResult({ source }: { source: ExternalSourceCollection }) {
  const rejected = Object.entries(source.rejected ?? {});
  const counts = source.counts;
  const metrics = [
    [counts.detected, "detected"],
    [source.attempted ? counts.parsed : undefined, "accepted"],
    [source.rejected ? rejected.reduce((total, [, count]) => total + count, 0) : undefined, "rejected"],
    [counts.inserted, "new"],
    [counts.existing, "existing retained"],
    [counts.source_revisions, "source revisions"],
    [counts.captures, "captures"],
    [counts.fixture_evidence, "fixture evidence updates"],
    [counts.duplicates || undefined, "duplicates"],
    [counts.conflicts || undefined, "quarantined conflicts"],
    [counts.persistence_failures || undefined, "persistence failures"],
  ].flatMap(([count, label]) => typeof count === "number" ? [`${count.toLocaleString("en-GB")} ${label}`] : []);
  const action = sourceFollowUp(source.status);
  const sourceAndDate = [source.source, source.requested_date].filter(Boolean).join(" · ");
  const href = `/admin/external-sources?${new URLSearchParams({ manage: source.source, ...(source.requested_date ? { date: source.requested_date } : {}) })}`;
  return <li className="space-y-1 break-words">
    <p><strong>{sourceAndDate}</strong> · <span>{COLLECTION_OUTCOMES[source.status] ?? source.status.replaceAll("_", " ").toLowerCase()}</span></p>
    {source.source_local_date && source.source_local_date !== source.requested_date && <p>Source date {source.source_local_date}</p>}
    {source.observed_at && <p>Observed <time dateTime={source.observed_at}>{formatTime(source.observed_at)}</time></p>}
    {source.configuration_version !== null && <p>Configuration version {source.configuration_version}</p>}
    {metrics.length > 0 && <p>{metrics.join(" · ")}</p>}
    {source.error && <p>{source.error}</p>}
    {rejected.length > 0 && <ul className="list-disc pl-4">{rejected.map(([reason, count]) => <li key={reason}>{reason} ({count})</li>)}</ul>}
    {action && <Link href={href} prefetch={false} className="underline">{action}<span className="sr-only"> · {sourceAndDate}</span></Link>}
  </li>;
}

function sourceFollowUp(status: string): string | null {
  if (status === "NOT_YET_PUBLISHED") return "Check source after publication";
  if (status === "DATE_MISMATCH") return "Review source before retrying";
  switch (issueCategory(status)) {
    case "mapping": return "Review source before retrying";
    case "transient": return "Review source and retry";
    case "rate_limited": return "Review source and retry after cooldown";
    case "access": return "Review source access";
    default: return null;
  }
}
