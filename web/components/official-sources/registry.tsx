import Form from "next/form";
import Link from "next/link";
import { JobProgress } from "@/components/external-sources/owner-actions";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { OFFICIAL_STATUSES, STATUS_TEXT, parseOfficialDetail, parseOfficialOverview, type OfficialOverview, type OfficialScope } from "@/lib/official-sources";
import { AddOfficialSource } from "./add-source";
import { DiscoveryControls } from "./discovery-controls";
import { ScopeActions } from "./scope-actions";

export const OFFICIAL_PATH = "/admin/data-sync/official-sources";
export type OfficialQuery = { status: string; q: string; page: string; open: string };

const time = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });
function when(value: string | null) {
  return value ? <time dateTime={value}>{time.format(new Date(value))} UTC</time> : <>—</>;
}
function strict<T>(parse: (value: unknown) => T) {
  return (value: unknown) => {
    try { return parse(value); }
    catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid official sources response"); }
  };
}
function href(query: OfficialQuery, change: Partial<OfficialQuery>) {
  const merged = { ...query, ...change };
  return `${OFFICIAL_PATH}?${new URLSearchParams(Object.entries(merged).filter(([, value]) => value))}`;
}

export async function OfficialSources({ query }: { query: OfficialQuery }) {
  const params = new URLSearchParams({ page: query.page || "1", page_size: "25" });
  if (query.status) params.set("status", query.status);
  if (query.q) params.set("q", query.q);
  const result = await adminGet(`/v1/admin/official-sources?${params}`, strict(parseOfficialOverview));
  if (!result.ok) return <SectionFailure what="Official sources" failure={result.error} />;
  const data = result.data;
  const catalogPending = data.catalog_file_sha256 !== "" && data.settings.catalog_sha256 !== data.catalog_file_sha256;
  return <>
    <Gate data={data} catalogPending={catalogPending} />
    <AddOfficialSource publishers={data.publisher_options} />
    <section className="coverage-panel grid gap-3 p-3" aria-labelledby="official-discovery">
      <h2 id="official-discovery">Discover sources</h2>
      <p className="mf-muted">Discovery looks for organizers of MatchForge competitions that have no official source, using Wikidata evidence.
        Candidates start as Discovered; nothing is trusted or acquired until it is inspected, mapped and admitted.</p>
      <DiscoveryStatus data={data} />
      <DiscoveryControls settings={data.settings} catalogPending={catalogPending} />
    </section>
    {query.open && <ScopeDetail id={query.open} />}
    <ScopeList data={data} query={query} />
  </>;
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
  const filtered = Boolean(query.status || query.q);
  return <section className="grid gap-3" aria-labelledby="official-scopes">
    <h2 id="official-scopes">Publishers and coverage</h2>
    <Form action={OFFICIAL_PATH} prefetch={false} className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1">Status<select name="status" defaultValue={query.status}>
        <option value="">All</option>{OFFICIAL_STATUSES.map((status) => <option key={status} value={status}>{STATUS_TEXT[status]}</option>)}</select></label>
      <label className="grid gap-1">Search<input type="search" name="q" maxLength={100} defaultValue={query.q} placeholder="Publisher, competition or domain" /></label>
      <button type="submit" className="mf-button">Filter</button>
      {filtered && <Link prefetch={false} href={OFFICIAL_PATH} className="underline">Clear filters</Link>}
    </Form>
    {!data.scopes.length ? <EmptyMessage title={filtered ? "No sources match the filters" : "No official sources registered yet"}
      detail={filtered ? undefined : "The scheduler loads the seed catalog shortly after the API starts."}>
      {filtered && <Link prefetch={false} href={OFFICIAL_PATH}>Clear filters</Link>}
    </EmptyMessage> : <div role="region" aria-label="Official sources table" tabIndex={0} className="overflow-x-auto">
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
      <div className="text-xs">{scope.reason}</div>{scope.adapter && <div className="mf-muted text-xs">Adapter {scope.adapter}</div>}</td>
    <td>{scope.competition_name ?? "Not mapped"}{scope.score_basis && <div className="mf-muted text-xs">{scope.score_basis}</div>}</td>
    <td>{scope.schedule_interval_hours ? `Every ${scope.schedule_interval_hours} h${scope.status === "PAUSED" ? " (paused)" : ""}` : "On demand"}</td>
    <td>{scope.last_run ? <>{scope.last_run.status.toLowerCase()}<div className="text-xs">{when(scope.last_run.finished_at ?? scope.last_run.requested_at)}</div>
      {scope.last_run.error_message && <div className="max-w-56 whitespace-normal text-xs">{scope.last_run.error_message}</div>}</> : "Never"}
      {scope.consecutive_failures > 0 && <div className="text-xs">{scope.consecutive_failures} failed in a row; retrying with backoff</div>}</td>
    <td>{scope.status === "ENABLED" ? when(scope.next_due_at) : "—"}</td>
    <td><Link prefetch={false} className="underline" href={href(query, { open: id })}>Manage<span className="sr-only"> {id}</span></Link></td>
  </tr>;
}

async function ScopeDetail({ id }: { id: string }) {
  const result = await adminGet(`/v1/admin/official-sources/${id}`, strict(parseOfficialDetail));
  if (!result.ok) return <SectionFailure what={`Official source ${id}`} failure={result.error} />;
  const { scope, history } = result.data;
  const inspection = history.inspection;
  return <section className="coverage-panel grid gap-3 p-3" aria-labelledby="official-detail">
    <h2 id="official-detail">{scope.publisher_name} · {scope.name}</h2>
    <dl className="grid gap-1 text-sm sm:grid-cols-2">
      <div><dt className="inline font-semibold">Status </dt><dd className="inline">{STATUS_TEXT[scope.status]} ({scope.reason_code})</dd></div>
      <div><dt className="inline font-semibold">Resource </dt><dd className="inline"><a href={scope.url} rel="noreferrer">{scope.url}</a></dd></div>
      <div><dt className="inline font-semibold">Publisher website </dt><dd className="inline"><a href={scope.website} rel="noreferrer">{scope.canonical_domain}</a></dd></div>
      <div><dt className="inline font-semibold">Terms </dt><dd className="inline">{scope.terms_url ? <a href={scope.terms_url} rel="noreferrer">Terms of use</a> : "Not recorded"}</dd></div>
      <div><dt className="inline font-semibold">Competition </dt><dd className="inline">{scope.competition_name ?? "Not mapped"}{scope.source_competition_code && ` · code ${scope.source_competition_code}`}</dd></div>
      <div><dt className="inline font-semibold">Last inspected </dt><dd className="inline">{when(scope.inspected_at)}{inspection && typeof inspection.content_type === "string" && ` · ${inspection.content_type}`}</dd></div>
      <div><dt className="inline font-semibold">Snapshots </dt><dd className="inline">{scope.snapshots}</dd></div>
      <div><dt className="inline font-semibold">Kickoff timezone </dt><dd className="inline">{scope.kickoff_timezone && scope.kickoff_timezone_evidence
        ? <>{scope.kickoff_timezone} · <a href={scope.kickoff_timezone_evidence.evidence_url} rel="noreferrer">{scope.kickoff_timezone_evidence.authority}</a></>
        : "Not verified; local times are kept date-only"}</dd></div>
      <div><dt className="inline font-semibold">Last success </dt><dd className="inline">{when(scope.last_success_at)}</dd></div>
    </dl>
    <p className="text-sm">{scope.reason}</p>
    {scope.evidence_urls.length > 0 && <div className="text-sm"><strong>Evidence</strong><ul>{scope.evidence_urls.map((url) => <li key={url}><a href={url} rel="noreferrer">{url}</a></li>)}</ul></div>}
    {inspection && typeof inspection.development_task === "object" && inspection.development_task !== null &&
      <div className="sync-error" role="note"><strong>Adapter required</strong>
        <span>{String((inspection.development_task as Record<string, unknown>).body ?? "")}</span></div>}
    {scope.active && scope.last_run && <JobProgress runId={scope.last_run.run_id} label="Current job" />}
    <ScopeActions scope={scope} />
    <details><summary className="min-h-11 cursor-pointer py-2">Snapshots ({history.snapshots.length})</summary>
      {!history.snapshots.length ? <p className="mf-muted">No acquired snapshots yet.</p> :
        <ul className="grid gap-1 text-sm">{history.snapshots.map((item) => <li key={item.snapshot_id}>
          {when(item.acquired_at)} · {item.fixtures} fixtures, {item.results} results · {item.adapter} · sha256 {item.sha256.slice(0, 12)}… · {item.raw_path}
          {item.findings.length > 0 && ` · ${item.findings.length} findings`}</li>)}</ul>}
    </details>
    <details><summary className="min-h-11 cursor-pointer py-2">Extractions ({history.extractions.length})</summary>
      {!history.extractions.length ? <p className="mf-muted">No extractions recorded yet.</p> :
        <ul className="grid gap-1 text-sm">{history.extractions.map((item) => <li key={item.extraction_id}>
          {when(item.extracted_at)} · {item.adapter} v{item.extraction_version} · {item.kickoff_timezone ?? "no verified timezone"} ·{" "}
          {item.fixtures} fixtures ({item.exact_kickoffs} exact, {item.date_only_kickoffs} date-only), {item.results} results
          {Object.keys(item.finding_counts).length > 0 && ` · ${Object.entries(item.finding_counts).map(([rule, count]) => `${rule.replace(/^MF_NORM_/, "")} ${count}`).join(", ")}`}
          {" "}· snapshot <code>{item.snapshot_id.slice(0, 8)}</code></li>)}</ul>}
    </details>
    <details><summary className="min-h-11 cursor-pointer py-2">Official results ({Object.entries(history.result_counts).map(([outcome, count]) => `${count} ${outcome.toLowerCase().replaceAll("_", " ")}`).join(", ") || "none"})</summary>
      {!history.results.length ? <p className="mf-muted">No official results reconciled yet.</p> :
        <ul className="grid gap-1 text-sm">{history.results.map((item) => <li key={item.decision_id}>
          {when(item.decided_at)} · <strong>{item.outcome}</strong> · {item.home_team} {item.official_home}–{item.official_away} {item.away_team}
          {item.canonical_status && ` · MatchForge ${item.canonical_status.toLowerCase()}${item.canonical_home === null ? "" : ` ${item.canonical_home}–${item.canonical_away}`}`}
          {" "}· {item.reason}{item.applied_at ? ` · applied ${when(item.applied_at)}` : ""}
          {item.fixture_id && <> · <code>{item.fixture_id.slice(0, 8)}</code></>}</li>)}</ul>}
    </details>
    <details><summary className="min-h-11 cursor-pointer py-2">Runs ({history.runs.length})</summary>
      <ul className="grid gap-1 text-sm">{history.runs.map((run) => <li key={run.run_id}>
        {when(run.requested_at)} · {String(run.parameters.source_operation ?? "")} · {run.status.toLowerCase()}
        {typeof run.parameters.initiator === "string" && ` · ${run.parameters.initiator === "OFFICIAL_SOURCE_SCHEDULE" ? "scheduled" : run.parameters.initiator.toLowerCase()}`}
        {run.error_message && ` · ${run.error_message}`} · <code>{run.run_id}</code></li>)}</ul>
    </details>
    <details open><summary className="min-h-11 cursor-pointer py-2">Audit history ({history.events.length})</summary>
      <ul className="grid gap-1 text-sm">{history.events.map((event) => <li key={event.event_id}>
        {when(event.recorded_at)} · <strong>{event.action}</strong>{event.from_status !== event.to_status && event.to_status && ` · ${event.from_status ?? "—"} → ${event.to_status}`} · {event.actor} · {event.reason}</li>)}</ul>
    </details>
    <Link prefetch={false} className="underline" href={OFFICIAL_PATH}>Close</Link>
  </section>;
}
