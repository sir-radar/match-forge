"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { SyncRunHistory, SyncRunHistoryItem, SyncType } from "@/lib/contracts";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import { TableScroll } from "@/components/table-scroll";
import { durationLabel, formatTime, runLabel, runSummary, STATUS_LABELS, syncTypeLabel } from "@/lib/sync-labels";

// The shared, backend-paged sync-run audit log. Filters and page size are sent to
// the API; nothing is sliced in the browser. Committed admin:sync changes reload
// the first page in place; on a later page they only offer "Show newest", so an
// operator reading history keeps their page, filters and scroll position.

export type AuditFilters = { status: string; window: string; q: string; type: string; page_size: string };
export const DEFAULT_AUDIT_FILTERS: AuditFilters = { status: "", window: "", q: "", type: "", page_size: "25" };

export function auditQuery(filters: AuditFilters, defaults: Record<string, string> = {}, cursor?: string): URLSearchParams {
  const query = new URLSearchParams(defaults);
  for (const [key, value] of Object.entries(filters)) if (value) query.set(key, value);
  if (cursor) query.set("cursor", cursor);
  return query;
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
};

export function SyncAuditLog({ title, initial, initialFilters = DEFAULT_AUDIT_FILTERS, defaults = {}, typeOptions = [], onRetry, retryBlocked, revision = 0 }: Props) {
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
  const request = useRef(0);
  const defaultsKey = JSON.stringify(defaults);
  const cursor = cursors.at(-1);

  const load = useCallback(async (next: AuditFilters, nextCursor?: string) => {
    const generation = ++request.current;
    setLoading(true);
    try {
      const page = await api.syncRunHistory(auditQuery(next, JSON.parse(defaultsKey) as Record<string, string>, nextCursor));
      if (generation !== request.current) return;
      setHistory(page); setError(null); setNow(Date.now());
      if (!nextCursor) setNewer(false);
    } catch (cause) {
      if (generation !== request.current) return;
      setError(cause instanceof ApiError ? cause.message : "The audit log could not be loaded. Retry in a moment.");
    } finally {
      if (generation === request.current) setLoading(false);
    }
  }, [defaultsKey]);

  const firstRender = useRef(Boolean(initial));
  useEffect(() => {
    if (firstRender.current) { firstRender.current = false; return; }
    queueMicrotask(() => { void load(filters, cursor); });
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

  return <section className="run-history" aria-labelledby="audit-log-title" aria-busy={loading}>
    <header><div><small>Audit log</small><h2 id="audit-log-title">{title}</h2></div>{history && <span role="status">{history.total.toLocaleString("en-GB")} operations</span>}</header>
    <AuditFilterBar filters={filters} typeOptions={typeOptions} update={update} />
    {newer && <p className="sync-status" role="status">New operations have arrived. <button type="button" className="ml-2 underline" onClick={() => { setCursors([]); void load(filters); }}>Show newest</button></p>}
    {error && <div className="sync-error" role="alert"><strong>Audit log unavailable</strong><span>{error}</span><button type="button" onClick={() => void load(filters, cursor)}>Retry</button></div>}
    {!history && loading ? <p>Loading operations…</p>
      : items.length === 0 ? <p>{filtered ? "No operations match these filters." : "No operations recorded yet."}{filtered && <button type="button" className="ml-2 underline" onClick={() => update({ status: "", window: "", q: "", type: "" })}>Clear filters</button>}</p>
      : <TableScroll label={`${title} table`}><table className="w-full text-sm">
        <caption className="sr-only">{title}, newest first</caption>
        <thead><tr><th scope="col">Time</th><th scope="col">Operation</th><th scope="col">Status</th><th scope="col">Duration</th><th scope="col">Summary</th><th scope="col">Action</th></tr></thead>
        <tbody>{items.map((run) => <AuditRow key={run.run_id} run={run} now={now} busy={retrying === run.run_id}
          canRetry={Boolean(onRetry) && run.retryable && !(retryBlocked?.(run) ?? false)} onRetry={() => void retry(run)} />)}</tbody>
      </table></TableScroll>}
    {history && <nav className="table-pagination px-3 pb-3" aria-label="Audit log pages">
      <p>{items.length ? `${start.toLocaleString("en-GB")}–${end.toLocaleString("en-GB")} of ${history.total.toLocaleString("en-GB")}` : "0 operations"}</p>
      <label>Rows<select value={filters.page_size} onChange={(event) => update({ page_size: event.target.value })}>{["10", "25", "50"].map((size) => <option key={size}>{size}</option>)}</select></label>
      <div>
        <button type="button" disabled={cursors.length === 0 || loading} onClick={() => setCursors((stack) => stack.slice(0, -1))}>Newer</button>
        <button type="button" disabled={!history.next_cursor || loading} onClick={() => setCursors((stack) => history.next_cursor ? [...stack, history.next_cursor] : stack)}>Older</button>
      </div>
    </nav>}
  </section>;
}

function AuditFilterBar({ filters, typeOptions, update }: { filters: AuditFilters; typeOptions: SyncType[]; update: (change: Partial<AuditFilters>) => void }) {
  const [search, setSearch] = useState(filters.q);
  const submitSearch = useCoalesced(() => update({ q: search.trim() }), 400);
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
    <label>Search<input type="search" value={search} maxLength={100} placeholder="Error text, competition…" onChange={(event) => { setSearch(event.target.value); submitSearch(); }} /></label>
  </div>;
}

function AuditRow({ run, now, busy, canRetry, onRetry }: { run: SyncRunHistoryItem; now: number; busy: boolean; canRetry: boolean; onRetry: () => void }) {
  return <tr>
    <td><time dateTime={run.started_at ?? run.requested_at}>{formatTime(run.started_at ?? run.requested_at)}</time></td>
    <th scope="row">{runLabel(run)}</th>
    <td><span className={`run-status ${run.status.toLowerCase()}`}>{STATUS_LABELS[run.status]}</span></td>
    <td>{durationLabel(run, now)}</td>
    <td><details><summary>{runSummary(run)}</summary>
      <dl className="grid gap-1 p-2 text-xs">
        <div><dt className="inline font-semibold">Run ID: </dt><dd className="inline break-all">{run.run_id}</dd></div>
        <div><dt className="inline font-semibold">Requested: </dt><dd className="inline">{formatTime(run.requested_at)}</dd></div>
        {Object.keys(run.parameters).length > 0 && <div><dt className="font-semibold">Parameters</dt><dd><pre>{JSON.stringify(run.parameters, null, 2)}</pre></dd></div>}
        <div><dt className="font-semibold">Technical summary</dt><dd><pre>{JSON.stringify(run.summary, null, 2)}</pre></dd></div>
      </dl>
    </details></td>
    <td>{canRetry ? <button type="button" onClick={onRetry} disabled={busy} aria-label={`Retry ${runLabel(run)} from ${formatTime(run.requested_at)}`}>{busy ? "Retrying…" : "Retry"}</button> : null}</td>
  </tr>;
}
