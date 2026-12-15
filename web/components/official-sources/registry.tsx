import type { ReactNode } from "react";
import Form from "next/form";
import Link from "next/link";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { OFFICIAL_OUTCOMES, OFFICIAL_STATUSES, OUTCOME_TEXT, STATUS_TEXT, diagnosisText, parseOfficialOverview, scheduleText, type OfficialAutomation, type OfficialDailyCycle, type OfficialOverview, type OfficialScope } from "@/lib/official-sources";
import { AddOfficialSource } from "./add-source";
import { DiscoveryControls } from "./discovery-controls";
import { OFFICIAL_PATH, href, strict, when, type OfficialQuery } from "./shared";
import { ScopeWorkspace } from "./workspace";

export { type OfficialQuery };


export async function OfficialSources({ query }: { query: OfficialQuery }) {
  const params = new URLSearchParams({ page: query.page || "1", page_size: "25" });
  if (query.status) params.set("status", query.status);
  if (query.q) params.set("q", query.q);
  if (query.outcome) params.set("outcome", query.outcome);
  const result = await adminGet(`/v1/admin/official-sources?${params}`, strict(parseOfficialOverview));
  if (!result.ok) return <SectionFailure what="Official sources" failure={result.error} />;
  const data = result.data;
  const catalogPending = data.catalog_file_sha256 !== "" && data.settings.catalog_sha256 !== data.catalog_file_sha256;
  const onboarding = <>
    <AddOfficialSource publishers={data.publisher_options} />
    <section className="coverage-panel grid gap-3 p-3" aria-labelledby="official-discovery">
      <h2 id="official-discovery">Discover sources</h2>
      <p className="mf-muted">Discovery looks for organizers of MatchForge competitions that have no official source, using Wikidata evidence.
        Candidates start as Discovered; nothing is trusted or acquired until it is inspected, mapped and admitted.</p>
      <DiscoveryStatus data={data} />
      <DiscoveryControls settings={data.settings} catalogPending={catalogPending} />
    </section>
  </>;
  // Automation does the work: outcomes come first, an open source next, and
  // onboarding sits behind a disclosure.
  const addOrDiscover = <details className="grid gap-3"><summary className="min-h-11 cursor-pointer py-2 font-semibold">Add or discover sources</summary>{onboarding}</details>;
  if (query.open) return <>
    <ScopeWorkspace id={query.open} query={query} />
    <ScopeList data={data} query={query} />
    <Automation automation={data.automation} query={query} />
    <Gate data={data} catalogPending={catalogPending} />
    {addOrDiscover}
  </>;
  return <>
    <Automation automation={data.automation} query={query} />
    <ScopeList data={data} query={query} />
    <Gate data={data} catalogPending={catalogPending} />
    {addOrDiscover}
  </>;
}

function DailyCycle({ cycle }: { cycle: OfficialDailyCycle }) {
  const rows: [string, ReactNode][] = [
    ["Opened", when(cycle.opened_at)],
    ["Completed", cycle.completed_at ? when(cycle.completed_at) : <>Not yet; last successful source {when(cycle.last_success_at)}</>],
    ["Sources", `${cycle.succeeded} of ${cycle.scopes} reconciled · ${cycle.failed} failed · ${cycle.pending} waiting`],
    ["Competitions covered", String(cycle.competitions)],
    ["Records checked", String(cycle.records_checked)],
    ["Corrections", `${cycle.corrections_applied} applied of ${cycle.corrections_found} found`],
    ["Conflicts held", String(cycle.conflicts)],
  ];
  return <dl className="grid gap-1 text-sm sm:grid-cols-2" aria-label="Daily reconciliation">
    {rows.map(([term, value]) => <div key={term}><dt className="inline font-semibold">{term} </dt><dd className="inline">{value}</dd></div>)}
  </dl>;
}

function Automation({ automation, query }: { automation: OfficialAutomation | null; query: OfficialQuery }) {
  if (!automation) return null;
  const count = (outcome: keyof typeof OUTCOME_TEXT) => automation.outcomes[outcome] ?? 0;
  const tiles = [
    ["WORKING", "Admitted, scheduled and acquired without a click"],
    ["REPAIRING", "Queued for the current repair engine: URL discovery, mapping inference and competition matching"],
    ["EXCEPTION", "Inspected by the current engine and not repairable automatically yet; retried on backoff"],
  ] as const;
  return <section className="grid gap-3" aria-labelledby="official-automation">
    <h2 id="official-automation">Automation</h2>
    <ul className="grid gap-3 sm:grid-cols-3">{tiles.map(([outcome, detail]) => <li key={outcome} className="coverage-panel grid gap-1 p-3">
      <Link prefetch={false} className="underline" aria-current={query.outcome === outcome ? "true" : undefined}
        href={href({ ...query, open: "" }, { outcome: query.outcome === outcome ? "" : outcome, page: "" })}>{OUTCOME_TEXT[outcome]}</Link>
      <span className="text-2xl font-semibold tabular-nums">{count(outcome)}</span>
      <span className="mf-muted text-sm">{detail}</span>
    </li>)}</ul>
    {automation.working && <dl className="flex flex-wrap gap-x-8 gap-y-2 text-sm" aria-label="Working sources">
      <div><dt>Verified working</dt><dd className="text-xl font-semibold tabular-nums">{automation.working.verified}</dd></div>
      <div><dt>Awaiting first successful acquisition</dt><dd className="text-xl font-semibold tabular-nums">{automation.working.awaiting_acquisition}</dd></div>
      <div><dt>Producing results</dt><dd className="text-xl font-semibold tabular-nums">{automation.working.with_results}</dd></div>
      <div><dt>Fixtures only</dt><dd className="text-xl font-semibold tabular-nums">{automation.working.fixtures_only}</dd></div>
      <div><dt>Scheduled retries</dt><dd className="text-xl font-semibold tabular-nums">{automation.scheduled_retries}</dd></div>
    </dl>}
    {automation.daily_cycle && <DailyCycle cycle={automation.daily_cycle} />}
    <dl className="grid gap-1 text-sm sm:grid-cols-2">
      <div><dt className="inline font-semibold">Acquired </dt><dd className="inline">{automation.fixtures} fixtures and {automation.results} results from {automation.scopes_with_snapshots} sources{automation.last_acquired_at && <>, latest {when(automation.last_acquired_at)}</>}</dd></div>
      <div><dt className="inline font-semibold">Repaired automatically </dt><dd className="inline">{automation.repaired} sources (URL, mapping or competition)</dd></div>
      <div><dt className="inline font-semibold">Current engine progress </dt><dd className="inline">{automation.unresolved - count("REPAIRING")} of {automation.unresolved} unresolved sources inspected</dd></div>
      <div><dt className="inline font-semibold">Next automatic retry </dt><dd className="inline">{when(automation.next_attempt_at)}</dd></div>
    </dl>
    {automation.exceptions.length > 0 && <div className="grid gap-1">
      <h3>Technical exceptions by cause</h3>
      <ul className="grid gap-1 text-sm">{automation.exceptions.map((item) => <li key={item.diagnosis}>
        <span className="tabular-nums font-semibold">{item.scopes}</span> · {diagnosisText(item.diagnosis)} <code className="mf-muted text-xs">{item.diagnosis}</code></li>)}</ul>
    </div>}
  </section>;
}

function Gate({ data, catalogPending }: { data: OfficialOverview; catalogPending: boolean }) {
  return <section className="grid gap-2" aria-label="Official source state">
    <div className={data.gate.canonical_writes === "GATED" ? "sync-error" : "sync-status"} role="status">
      <strong>{data.gate.canonical_writes === "GATED" ? "Canonical corrections are gated" : "Canonical corrections allowed"}</strong>
      <span>{data.gate.reason}</span>
      <Link prefetch={false} className="underline" href="/admin/resolution?tab=results">Resolution Center</Link>
    </div>
    <dl className="flex flex-wrap gap-x-8 gap-y-2">
      <div><dt>Publishers</dt><dd className="text-xl font-semibold tabular-nums">{data.publishers}</dd></div>
      {(["ENABLED", "PAUSED", "ADMITTED", "EXTRACTABLE", "MAPPING_REQUIRED", "DISCOVERED", "INSPECTION_REQUIRED", "ADAPTER_REQUIRED", "ACCESS_RESTRICTED", "BLOCKED"] as const)
        .map((status) => <div key={status}><dt>{STATUS_TEXT[status]}</dt><dd className="text-xl font-semibold tabular-nums">{data.counts[status] ?? 0}</dd></div>)}
    </dl>
    {catalogPending && <p className="mf-muted">This build carries a newer seed catalog. The scheduler loads it automatically; you can also load it now.</p>}
  </section>;
}

function DiscoveryStatus({ data }: { data: OfficialOverview }) {
  const last = data.settings.discovery_last_run;
  const nominated = last?.summary.nominated_count;
  return <dl className="grid gap-1 text-sm sm:grid-cols-3">
    <div><dt className="font-semibold">Schedule</dt><dd>{data.settings.discovery_enabled ? `Every ${data.settings.discovery_interval_hours} h, up to ${data.settings.discovery_max_candidates} candidates` : "Off (manual only)"}</dd></div>
    <div><dt className="font-semibold">Last run</dt><dd>{last ? <>{last.status.toLowerCase()} · {when(last.finished_at ?? last.requested_at)}{typeof nominated === "number" && ` · ${nominated} nominated`}{last.error_message && ` · ${last.error_message}`}</> : "Never"}</dd></div>
    <div><dt className="font-semibold">Next run</dt><dd>{data.settings.discovery_enabled ? when(data.settings.discovery_next_due_at) : "—"}</dd></div>
    {last && <DiscoveryLookup summary={last.summary} />}
  </dl>;
}

// Lookup diagnostics a discovery run reports: requests, cache, deferrals and why it stopped.
export function DiscoveryLookup({ summary }: { summary: Record<string, unknown> }) {
  const lookup = typeof summary.lookup === "object" && summary.lookup !== null ? summary.lookup as Record<string, unknown> : null;
  if (!lookup) return null;
  const count = (key: string) => typeof lookup[key] === "number" ? lookup[key] as number : 0;
  const registry = typeof summary.registry_nominated === "number" ? summary.registry_nominated : 0;
  const stopped = typeof lookup.stopped_reason === "string" ? lookup.stopped_reason : null;
  const resume = typeof summary.resume_at === "string" ? summary.resume_at : null;
  return <div className="sm:col-span-3"><dt className="font-semibold">Last lookup</dt><dd>
    {count("requests")} requests · {count("cache_hits")} from cache · {count("found")} found, {count("no_match")} not on Wikidata
    {count("action_api_names") > 0 && ` · ${count("action_api_names")} via the Wikidata API`}
    {registry > 0 && ` · ${registry} nominated from admitted publishers`}
    {(count("deferred") + count("failed")) > 0 && ` · ${count("deferred") + count("failed")} waiting to retry${resume ? ` from ${when(resume)}` : ""}`}
    {stopped && ` · stopped: ${stopped.replaceAll("_", " ").toLowerCase()}`}
  </dd></div>;
}

function ScopeList({ data, query }: { data: OfficialOverview; query: OfficialQuery }) {
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  const filtered = Boolean(query.status || query.q || query.outcome);
  return <section className="grid gap-3" aria-labelledby="official-scopes">
    <h2 id="official-scopes">Publishers and coverage</h2>
    <Form action={OFFICIAL_PATH} prefetch={false} className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1">Status<select name="status" defaultValue={query.status}>
        <option value="">All</option>{OFFICIAL_STATUSES.map((status) => <option key={status} value={status}>{STATUS_TEXT[status]}</option>)}</select></label>
      <label className="grid gap-1">Outcome<select name="outcome" defaultValue={query.outcome ?? ""}>
        <option value="">All</option>{OFFICIAL_OUTCOMES.map((outcome) => <option key={outcome} value={outcome}>{OUTCOME_TEXT[outcome]}</option>)}</select></label>
      <label className="grid gap-1">Search<input type="search" name="q" maxLength={100} defaultValue={query.q} placeholder="Publisher, competition or domain" /></label>
      <button type="submit" className="mf-button">Filter</button>
      {filtered && <Link prefetch={false} href={OFFICIAL_PATH} className="underline">Clear filters</Link>}
    </Form>
    {!data.scopes.length ? <EmptyMessage title={filtered ? "No sources match the filters" : "No official sources registered yet"}
      detail={filtered ? undefined : "The scheduler loads the seed catalog shortly after the API starts."}>
      {filtered && <Link prefetch={false} href={OFFICIAL_PATH}>Clear filters</Link>}
    </EmptyMessage> : <div role="region" aria-label="Official sources table" tabIndex={0} className="contain-paint overflow-x-auto">
      <table className="w-full min-w-max text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
        <thead><tr>{["Publisher / scope", "Status", "Competition", "Schedule", "Last run", "Next run", ""].map((heading) => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
        <tbody>{data.scopes.map((scope) => <ScopeRow key={`${scope.publisher_code}/${scope.scope_code}`} scope={scope} query={query} />)}</tbody>
      </table>
    </div>}
    <nav aria-label="Official source pages" className="flex flex-wrap items-center gap-3">
      {data.page > 1 && <Link prefetch={false} className="mf-button" href={href(query, { page: String(data.page - 1) })}>Previous</Link>}
      <span>Page {data.page} of {pages} · {data.total} scopes</span>
      {data.page < pages && <Link prefetch={false} className="mf-button" href={href(query, { page: String(data.page + 1) })}>Next</Link>}
    </nav>
  </section>;
}

function ScopeRow({ scope, query }: { scope: OfficialScope; query: OfficialQuery }) {
  const id = `${scope.publisher_code}/${scope.scope_code}`;
  return <tr className="align-top">
    <th scope="row" className="max-w-72 whitespace-normal">{scope.publisher_name}<div className="font-normal">{scope.name}</div>
      <div className="mf-muted text-xs font-normal">{scope.canonical_domain} · {scope.origin.toLowerCase()}</div></th>
    <td className="max-w-80 whitespace-normal"><span className="mf-badge">{STATUS_TEXT[scope.status]}</span>
      {scope.diagnosis ? <div className="text-xs">{diagnosisText(scope.diagnosis.code)}{scope.diagnosis.detail && ` · ${scope.diagnosis.detail}`}</div>
        : <div className="text-xs">{scope.reason}</div>}
      {scope.adapter && <div className="mf-muted text-xs">Adapter {scope.adapter}</div>}
      {scope.latest_acquisition
        ? <div className="text-xs">Latest: {scope.latest_acquisition.fixtures} fixtures, {scope.latest_acquisition.results} results · {when(scope.latest_acquisition.acquired_at)}</div>
        : scope.outcome === "WORKING" && <div className="text-xs">Awaiting its first successful acquisition</div>}
      {scope.repair_failures > 1 && scope.outcome === "EXCEPTION" && <div className="mf-muted text-xs">{scope.repair_failures} repair attempts with the same outcome</div>}
      {scope.outcome === "EXCEPTION" && scope.next_attempt_at && <div className="mf-muted text-xs">Next automatic attempt {when(scope.next_attempt_at)}</div>}
      {scope.outcome === "REPAIRING" && <div className="mf-muted text-xs">Queued for automatic repair</div>}</td>
    <td>{scope.competition_name ?? "Not mapped"}{scope.score_basis && <div className="mf-muted text-xs">{scope.score_basis}</div>}</td>
    <td>{scope.schedule_interval_hours ? `${scheduleText(scope.schedule_interval_hours)}${scope.status === "PAUSED" ? " (paused)" : ""}` : "On demand"}</td>
    <td>{scope.last_run ? <>{scope.last_run.status.toLowerCase()}<div className="text-xs">{when(scope.last_run.finished_at ?? scope.last_run.requested_at)}</div>
      {scope.last_run.error_message && <div className="max-w-56 whitespace-normal text-xs">{scope.last_run.error_message}</div>}</> : "Never"}
      {scope.consecutive_failures > 0 && <div className="text-xs">{scope.consecutive_failures} failed in a row; retried today, then daily</div>}</td>
    <td>{scope.status === "ENABLED" ? when(scope.next_due_at) : "—"}</td>
    <td><Link prefetch={false} className="underline" aria-current={query.open === id ? "true" : undefined}
      href={href(query, { open: id })}>Manage<span className="sr-only"> {id}</span></Link></td>
  </tr>;
}
