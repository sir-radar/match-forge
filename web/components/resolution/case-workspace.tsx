"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, useSyncExternalStore, useTransition, type ReactNode } from "react";
import type { AdminResult } from "@/lib/admin-errors";
import type { CaseDetail, CaseItem, ResolutionPage, ResolutionView } from "@/lib/resolution";
import { CLOSED_STATUSES, KIND_OPTIONS, PROVIDER_FILTER, STATUS_OPTIONS, hasFilters, hrefFor, plainLabel, type ResolutionQuery } from "@/lib/resolution-url";
import { CaseReview, type Recorded } from "@/components/resolution/case-review";
import { associationExplanation } from "@/components/external-association";
import { BatchReview } from "@/components/resolution/batch-review";
import { ResultRecovery } from "@/components/resolution/result-recovery";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { RetryButton } from "@/components/resolution/retry-button";

const SEARCH_DELAY = 350;
const subscribeToHydration = () => () => {};
const BATCH_VIEWS: ResolutionView[] = ["identity", "fixtures"];
const VIEW_NOTES: Partial<Record<ResolutionView, string>> = {
  external: "External prediction associations are external-only. Reviewing one never changes canonical fixtures, teams or provider mappings, and does not need an internal forecast.",
  results: "Missing results are recovered by the result-recovery worker through authorized providers, reusing retained evidence first. A finished request is not a recovered result: each row shows the verified outcome. Disputed results wait here for an independent owner decision; deciding one never changes the served score.",
  missing: "Registered source files are checked for presence and size here; opening a case verifies the checksum. Recovery requires bytes that match the original registration. Recorded synthetic retirements stay out of this queue.",
  parity: "Rechecks verify retained comparison evidence. They never establish full production-scope parity and never change cutover readiness.",
  cutover: "Production switching is blocked for every stage. Only isolated rehearsals on a disposable database are available, and a rehearsal is never acceptance.",
  history: "Every decision, mapping change and recovery request is kept. Open an entry for its evidence and outcome.",
};

export function CaseWorkspace({ view, query, cases, detail }: { view: ResolutionView; query: ResolutionQuery; cases: AdminResult<ResolutionPage>; detail: AdminResult<CaseDetail> | null }) {
  const router = useRouter();
  const [pending, start] = useTransition();
  // Each navigation is a history entry so Back and Forward restore the view;
  // typing in search replaces its entry instead of adding one per pause.
  const go = (next: Partial<ResolutionQuery>, replace = false) => start(() => {
    const href = hrefFor({ ...query, ...next });
    if (replace) router.replace(href, { scroll: false }); else router.push(href, { scroll: false });
  });
  // Keep the last good page visible when a refresh fails, marked as stale.
  // The server section keys this island by view, so state never crosses tabs.
  const [lastGood, setLastGood] = useState<ResolutionPage | null>(cases.ok ? cases.data : null);
  if (cases.ok && cases.data !== lastGood) setLastGood(cases.data);
  const shown = cases.ok ? cases.data : lastGood;
  const [selected, setSelected] = useState<string[]>([]);
  // Recovery can remove the row during refresh and remount its review as a linked case.
  const [recorded, setRecorded] = useState<{ caseKey: string; outcome: Recorded }>();
  if (recorded && recorded.caseKey !== query.open) setRecorded(undefined);
  const review = query.open && detail ? <CaseReview key={query.open} caseKey={query.open} detail={detail} go={go}
    recorded={recorded?.caseKey === query.open ? recorded.outcome : undefined}
    onApplied={(outcome) => { setRecorded({ caseKey: query.open, outcome }); start(() => router.refresh()); }} /> : null;
  const listed = shown?.items.some((item) => item.case_key === query.open);

  return <section aria-labelledby="cases-heading" className="grid gap-3" aria-busy={pending}>
    <h2 id="cases-heading" className="sr-only">Cases</h2>
    {query.tab === "missing" && <nav aria-label="Missing data sections" className="flex flex-wrap gap-2">
      <Link prefetch={false} className="mf-chip" aria-current={query.section === "results" ? "page" : undefined} href={hrefFor({ tab: "missing", section: "results" })}>Missing results</Link>
      <Link prefetch={false} className="mf-chip" aria-current={query.section === "files" ? "page" : undefined} href={hrefFor({ tab: "missing", section: "files" })}>Unavailable files and datasets</Link>
    </nav>}
    {VIEW_NOTES[view] && <p className="mf-muted text-sm">{VIEW_NOTES[view]}</p>}
    <Filters key={`${view}:${query.q}`} view={view} query={query} go={go} pending={pending} />
    {!cases.ok && <SectionFailure failure={cases.error} what={shown ? "Showing the last loaded results" : "Cases"} />}
    {review && !listed && <section aria-label="Linked case" className="mf-notice">
      <div className="flex justify-end"><button type="button" className="mf-button" onClick={() => go({ open: "" })}>Close</button></div>
      {review}
    </section>}
    {shown && <Results view={view} query={query} data={shown} review={review} go={go} pending={pending} stale={!cases.ok} selected={selected} setSelected={setSelected} />}
    {!!selected.length && <BatchReview key={selected.join(",")} keys={selected} clear={() => setSelected([])} onApplied={() => start(() => router.refresh())} />}
  </section>;
}

function Filters({ view, query, go, pending }: { view: ResolutionView; query: ResolutionQuery; go: (next: Partial<ResolutionQuery>, replace?: boolean) => void; pending: boolean }) {
  // Search needs its client handler before it can accept input.
  const hydrated = useSyncExternalStore(subscribeToHydration, () => true, () => false);
  const [search, setSearch] = useState(query.q);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const typed = (value: string) => {
    setSearch(value);
    clearTimeout(timer.current);
    // Debounced: one server render per pause in typing, not per keystroke.
    timer.current = setTimeout(() => go({ q: value.trim(), page: 1, open: "" }, true), SEARCH_DELAY);
  };
  const kinds = KIND_OPTIONS[view];
  return <form role="search" aria-label="Filter cases" className="sync-controls flex-wrap" onSubmit={(event) => { event.preventDefault(); clearTimeout(timer.current); go({ q: search.trim(), page: 1, open: "" }); }}>
    <label>Search<input type="search" value={search} disabled={!hydrated} placeholder={view === "history" ? "Case, action or reason" : "Team, fixture, provider or reason"} onChange={(event) => typed(event.target.value)} /></label>
    <label>Status<select value={query.status} onChange={(event) => go({ status: event.target.value, page: 1, open: "" })}>
      <option value="">{view === "history" ? "All statuses" : "Open cases"}</option>
      {STATUS_OPTIONS[view].map((status) => <option key={status} value={status}>{plainLabel(status)}{view !== "history" && CLOSED_STATUSES.has(status) ? " (closed)" : ""}</option>)}
    </select></label>
    {PROVIDER_FILTER[view] && <label>Provider<input value={query.provider} placeholder="e.g. fotmob" onChange={(event) => go({ provider: event.target.value.trim(), page: 1, open: "" })} /></label>}
    {kinds && <label>Type<select value={query.kind} onChange={(event) => go({ kind: event.target.value, page: 1, open: "" })}>
      <option value="">All types</option>{kinds.map((kind) => <option key={kind.value} value={kind.value}>{kind.label}</option>)}
    </select></label>}
    {hasFilters(query) && <button type="button" className="mf-button" onClick={() => { setSearch(""); go({ q: "", status: "", provider: "", kind: "", key: "", page: 1, open: "" }); }}>Clear filters</button>}
    <span role="status" aria-live="polite" className="mf-muted text-xs">{pending ? "Updating…" : ""}</span>
  </form>;
}

function Results({ view, query, data, review, go, pending, stale, selected, setSelected }: { view: ResolutionView; query: ResolutionQuery; data: ResolutionPage; review: ReactNode; go: (next: Partial<ResolutionQuery>) => void; pending: boolean; stale: boolean; selected: string[]; setSelected: (value: string[]) => void }) {
  const first = (data.page - 1) * data.page_size + 1, last = first + data.items.length - 1;
  const selectable = BATCH_VIEWS.includes(view);
  if (!data.total) {
    if (hasFilters(query)) return <EmptyMessage title="No results match the selected filters."><button type="button" className="mf-button" onClick={() => go({ q: "", status: "", provider: "", kind: "", key: "", page: 1, open: "" })}>Clear filters</button></EmptyMessage>;
    return <EmptyMessage title={view === "history" ? "No resolution activity has been recorded for this scope." : view === "results" ? "There are no missing or disputed results." : "There are currently no issues requiring attention."} />;
  }
  if (!data.items.length) return <EmptyMessage title="This page is past the end of the results."><button type="button" className="mf-button" onClick={() => go({ page: 1 })}>Go to the first page</button></EmptyMessage>;
  return <>
    <div className="flex flex-wrap gap-2" aria-label="Cases by status">
      {Object.entries(data.counts).sort((a, b) => b[1] - a[1]).map(([status, count]) => <button key={status} type="button" className="mf-chip" aria-pressed={query.status === status} onClick={() => go({ status: query.status === status ? "" : status, page: 1, open: "" })}>{plainLabel(status)} <b className="tabular-nums">{count.toLocaleString("en-GB")}</b></button>)}
    </div>
    {!!data.blockers?.length && <details className="mf-notice"><summary>Migration blockers ({data.blockers.length})</summary><ul className="list-disc pl-5">{data.blockers.map((blocker) => <li key={blocker}>{blocker}</li>)}</ul></details>}
    {!!data.groups.length && <RootCauses groups={data.groups} go={go} />}
    {stale && <p className="mf-notice mf-notice-warning">These results may be out of date. <RetryButton label="Check again" /></p>}
    <ul aria-label="Resolution cases" className="grid gap-px bg-[var(--high)]">
      {data.items.map((item) => {
        const key = item.case_key, open = query.open === key, region = `case-${cssId(key)}`;
        return <li key={`${key}:${String(item.event_id ?? "")}`} className="bg-[var(--container)]">
          <div className="grid items-start gap-2 p-3 md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto_auto] md:items-center">
            <div className="flex min-w-0 items-start gap-2">
              {selectable && <input type="checkbox" className="mt-1" value={key} aria-label={`Select ${title(item)}`} checked={selected.includes(key)} disabled={!selected.includes(key) && selected.length >= 20} onChange={() => setSelected(selected.includes(key) ? selected.filter((value) => value !== key) : [...selected, key])} />}
              <div className="min-w-0"><p className="font-semibold [overflow-wrap:anywhere]">{title(item)}</p>{subtitle(item) && <p className="mf-muted text-xs [overflow-wrap:anywhere]">{subtitle(item)}</p>}</div>
            </div>
            <p className="text-sm">{view === "external" ? associationExplanation(item.reason) ?? item.problem : item.problem}</p>
            <span className="mf-badge justify-self-start">{plainLabel(item.status)}</span>
            <button type="button" className="mf-button justify-self-start" aria-expanded={open} aria-controls={region} onClick={() => go({ open: open ? "" : key })}>{open ? "Close" : item.next_step}</button>
          </div>
          {open && <div id={region} className="border-t border-[var(--high)] px-3">
            {view === "results" && item.kind !== "result_review" ? <ResultRecovery item={item} />
              : view === "history" ? <HistoryEntry item={item} />
              : pending && !review ? <p role="status" className="py-3">Loading case…</p> : review}
          </div>}
        </li>;
      })}
    </ul>
    <nav aria-label="Pagination" className="table-pagination">
      <p>Showing {first.toLocaleString("en-GB")}–{last.toLocaleString("en-GB")} of {data.total.toLocaleString("en-GB")}</p>
      <div>
        <button type="button" disabled={data.page <= 1 || pending} onClick={() => go({ page: data.page - 1, open: "" })}>Previous</button>
        <button type="button" disabled={last >= data.total || pending} onClick={() => go({ page: data.page + 1, open: "" })}>Next</button>
      </div>
    </nav>
    {data.scope && <p className="mf-muted text-xs">Scope: {plainLabel(data.scope.split(";")[0])}{data.scope.includes(";") ? ` — ${data.scope.split(";").slice(1).join(";").trim()}` : ""}</p>}
  </>;
}

function RootCauses({ groups, go }: { groups: Record<string, unknown>[]; go: (next: Partial<ResolutionQuery>) => void }) {
  const top = groups.slice(0, 8);
  return <details className="mf-notice">
    <summary>Largest root causes ({groups.length}{groups.length >= 100 ? "+" : ""} groups)</summary>
    <p className="mf-muted text-sm">Cases that share a provider, status and reason. Filtering to a group shows its cases; grouping never authorizes a change by itself.</p>
    <ul className="grid gap-1">{top.map((group, index) => <li key={index} className="flex flex-wrap items-center gap-2">
      <span className="tabular-nums font-semibold">{Number(group.count).toLocaleString("en-GB")}</span>
      <span>{String(group.provider || "All providers")} · {plainLabel(String(group.status))} · {plainLabel(String(group.reason).split(";")[0])}</span>
      <button type="button" className="mf-button" onClick={() => go({ provider: String(group.provider ?? ""), status: String(group.status), q: "", page: 1, open: "" })}>Show these cases</button>
    </li>)}</ul>
  </details>;
}

function HistoryEntry({ item }: { item: CaseItem }) {
  const detail = (item.detail ?? {}) as Record<string, unknown>;
  const recorded = typeof item.recorded_at === "string" ? new Date(item.recorded_at).toLocaleString("en-GB") : "—";
  return <div className="grid gap-2 py-2">
    <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[max-content_1fr]">
      <dt className="mf-muted">Recorded</dt><dd>{recorded}</dd>
      <dt className="mf-muted">Action or outcome</dt><dd>{plainLabel(String(item.action ?? item.status))}</dd>
      <dt className="mf-muted">Reason</dt><dd>{item.problem}</dd>
      {typeof detail.actor === "string" && <><dt className="mf-muted">Actor</dt><dd>{detail.actor}</dd></>}
      <dt className="mf-muted">Source record</dt><dd>{plainLabel(String(item.source ?? "").split(" ")[0])}</dd>
    </dl>
    <details><summary>Technical details</summary><pre className="resolution-json">{JSON.stringify(item, null, 2)}</pre></details>
  </div>;
}

function title(item: CaseItem): string {
  return typeof item.name === "string" && item.name ? item.name : plainLabel(item.case_key.split(":")[0]);
}
function subtitle(item: CaseItem): string {
  return [item.provider, item.competition, item.country, typeof item.kickoff_at === "string" ? new Date(item.kickoff_at).toLocaleDateString("en-GB") : null]
    .filter((value): value is string => typeof value === "string" && value.length > 0).join(" · ");
}
function cssId(key: string) { return key.replace(/[^a-zA-Z0-9_-]/g, "-"); }
