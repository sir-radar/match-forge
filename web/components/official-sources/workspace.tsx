import Link from "next/link";
import { JobProgress } from "@/components/external-sources/owner-actions";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { STATUS_TEXT, parseOfficialDetail, type OfficialDetail, type OfficialScope, type OfficialWorkspace } from "@/lib/official-sources";
import { safeHttpUrl } from "@/lib/url";
import { OFFICIAL_PATH, WORKSPACE_TABS, href, strict, when, type OfficialQuery } from "./shared";
import { RestoreRevision } from "./restore-revision";
import { ScopeActions } from "./scope-actions";
import { SourceEditor, type DetectedTable } from "./source-editor";

// The selected source, rendered on the server: readiness and the next step
// first, then configuration, extraction, acquisition and history as tabs that
// are plain links, so every view is a shareable URL that works without script.

const INITIATORS: Record<string, string> = { FULL_SYNC: "Full Sync", OFFICIAL_SOURCE_SCHEDULE: "scheduled" };

type Tab = (typeof WORKSPACE_TABS)[number][0];
const OVERVIEW_ACTIONS = ["inspect", "reopen", "admit", "map", "timezone", "reject", "retire"] as const;
const ACQUISITION_ACTIONS = ["enable", "schedule", "pause", "resume", "run", "backfill"] as const;

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : null;
}
function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function detectedTables(inspection: Record<string, unknown> | null): DetectedTable[] {
  const tables = Array.isArray(inspection?.tables) ? inspection.tables : [];
  return tables.flatMap((item) => {
    const table = record(item);
    if (!table || typeof table.index !== "number" || !Array.isArray(table.headers)) return [];
    return [{
      index: table.index, kind: str(table.kind) || "OTHER", headers: table.headers.map(String),
      sample_rows: Array.isArray(table.sample_rows) ? table.sample_rows.map((row) => Array.isArray(row) ? row.map(String) : []) : [],
      suggested_mapping: record(table.suggested_mapping),
    }];
  });
}

export async function ScopeWorkspace({ id, query }: { id: string; query: OfficialQuery }) {
  const result = await adminGet(`/v1/admin/official-sources/${id}`, strict(parseOfficialDetail));
  if (!result.ok) return <SectionFailure what={`Official source ${id}`} failure={result.error} />;
  const detail = result.data;
  const { scope } = detail;
  const workspace = detail.workspace;
  const tab: Tab = WORKSPACE_TABS.some(([key]) => key === query.tab) ? query.tab as Tab : "overview";
  const link = (change: Partial<OfficialQuery>) => href(query, { open: id, ...change });
  return <section className="coverage-panel grid gap-4 p-3" aria-labelledby="official-detail">
    <header className="grid gap-2">
      <p className="mf-muted text-sm">{scope.publisher_code}/{scope.scope_code} · revision {scope.revision}</p>
      <h2 id="official-detail">{scope.publisher_name} · {scope.name}</h2>
      <p className="flex flex-wrap items-center gap-2"><span className="mf-badge">{STATUS_TEXT[scope.status]}</span>
        <span className="text-sm">{scope.reason}</span></p>
      <div className="flex flex-wrap items-center gap-2">
        {workspace && <Link prefetch={false} className="mf-button mf-button-primary" href={link({ tab: "configuration", edit: "1" })}>Edit source</Link>}
        <Link prefetch={false} className="underline" href={href(query, { open: "" })}>Close</Link>
      </div>
      {!workspace && <p className="sync-error" role="note">This API build does not support editing sources yet; it updates with the next release.</p>}
    </header>
    <nav aria-label="Source sections" className="flex flex-wrap gap-1 border-b">
      {WORKSPACE_TABS.map(([key, label]) => <Link key={key} prefetch={false} href={link({ tab: key })}
        aria-current={tab === key ? "page" : undefined}
        className={`min-h-11 px-3 py-2 ${tab === key ? "border-b-2 border-current font-semibold" : "underline"}`}>{label}</Link>)}
    </nav>
    {scope.active && scope.last_run && <JobProgress runId={scope.last_run.run_id} label="Current job" />}
    {tab === "overview" && <Overview detail={detail} link={link} />}
    {tab === "configuration" && <Configuration detail={detail} query={query} link={link} />}
    {tab === "extraction" && <Extraction detail={detail} link={link} />}
    {tab === "acquisition" && <Acquisition detail={detail} />}
    {tab === "history" && <History detail={detail} />}
  </section>;
}

type LinkTo = (change: Partial<OfficialQuery>) => string;

function NextStep({ workspace, scope, link }: { workspace: OfficialWorkspace; scope: OfficialScope; link: LinkTo }) {
  const next = workspace.next_action;
  const target = next.action === "edit" ? link({ tab: "configuration", edit: "1" })
    : next.action === "mapping" ? link({ tab: "configuration", edit: "1" }) : link({ tab: next.tab });
  return <section className={next.code === "NONE" ? "sync-status" : "sync-error"} aria-labelledby="next-step">
    <h3 id="next-step" className="font-semibold">Next: {next.title}</h3>
    {next.detail && <p className="text-sm">{next.detail}</p>}
    {next.action !== "none" && !(next.tab === "overview" && ["inspect", "reopen"].includes(next.action)) &&
      <Link prefetch={false} className="underline" href={target}>{next.action === "edit" || next.action === "mapping" ? "Open the editor" : "Go to " + next.tab}</Link>}
    {["inspect", "reopen"].includes(next.action) && <p className="text-sm">Use <strong>{next.action === "inspect" ? "Inspect" : "Reopen"}</strong> below.{scope.inspected_at && <> Last inspected {when(scope.inspected_at)}.</>}</p>}
  </section>;
}

function Overview({ detail, link }: { detail: OfficialDetail; link: LinkTo }) {
  const { scope, workspace, history } = detail;
  const task = record(history.inspection?.development_task);
  return <div className="grid gap-4">
    {workspace && <NextStep workspace={workspace} scope={scope} link={link} />}
    {workspace && <section aria-labelledby="readiness"><h3 id="readiness" className="font-semibold">Readiness</h3>
      <ul className="grid gap-1 text-sm">{workspace.readiness.map((item) => <li key={item.key}>
        <span aria-hidden="true">{item.done ? "✓" : "○"}</span> <span className="sr-only">{item.done ? "Done: " : "Not yet: "}</span>
        {item.label}{item.detail && <span className="mf-muted"> · {item.detail}</span>}</li>)}</ul></section>}
    {task && <div className="sync-error" role="note"><strong>{str(task.title)}</strong><span>{str(task.body)}</span></div>}
    <section aria-labelledby="overview-actions" className="grid gap-2"><h3 id="overview-actions" className="font-semibold">Actions</h3>
      <ScopeActions scope={scope} only={OVERVIEW_ACTIONS} /></section>
    <p className="mf-muted text-sm">Editing and inspecting are safe: they never change fixtures or results. Canonical corrections stay behind the G1/G2 gates shown on the Data Sync page.</p>
  </div>;
}

function Suggestions({ workspace, link }: { workspace: OfficialWorkspace; link: LinkTo }) {
  if (!workspace.suggestions.length) return null;
  return <section aria-labelledby="suggestions" className="grid gap-2">
    <h3 id="suggestions" className="font-semibold">Suggested resources (unverified)</h3>
    <p className="mf-muted text-sm">Found on the publisher&apos;s own pages. Nothing is admitted from a suggestion: it is inspected after you save it.</p>
    <ul className="grid gap-2 text-sm">{workspace.suggestions.map((item) => {
      const itemHref = safeHttpUrl(item.url);
      return <li key={item.url} className="grid gap-1">
        {itemHref ? <a href={itemHref} rel="noreferrer" className="break-all underline">{item.url}</a> : <span className="break-all">{item.url}</span>}
        <span className="mf-muted">{item.label && `“${item.label}” · `}{item.reason} · {item.source}</span>
        <Link prefetch={false} className="mf-button w-fit" href={link({ tab: "configuration", edit: "1", prefill: item.url, prefill_role: item.role })}>
          Use as primary resource<span className="sr-only"> {item.url}</span></Link></li>;
    })}</ul>
  </section>;
}

function Configuration({ detail, query, link }: { detail: OfficialDetail; query: OfficialQuery; link: LinkTo }) {
  const { scope, workspace, history } = detail;
  if (!workspace) return <p>Editing needs a newer API build.</p>;
  const state = workspace.state;
  const roles = workspace.resource_roles;
  const prefill = query.prefill && /^https:\/\/\S{1,1000}$/.test(query.prefill)
    ? { url: query.prefill, role: query.prefill_role && roles[query.prefill_role] ? query.prefill_role : "UNSPECIFIED" } : null;
  if (query.edit === "1") return <SourceEditor publisher={scope.publisher_code} scope={scope.scope_code} workspace={workspace}
    prefill={prefill} tables={detectedTables(history.inspection)} closeHref={link({ tab: "configuration" })} />;
  const row = (label: string, value: React.ReactNode) => <div className="grid gap-0.5 sm:grid-cols-[14rem_1fr]"><dt className="font-semibold">{label}</dt><dd className="break-words">{value || "—"}</dd></div>;
  const websiteHref = safeHttpUrl(state.website);
  const termsHref = safeHttpUrl(state.terms_url);
  return <div className="grid gap-4">
    <dl className="grid gap-2 text-sm">
      {row("Resources", <ul className="grid gap-1">{state.resources.map((item) => {
        const itemHref = safeHttpUrl(item.url);
        return <li key={item.url}>
          {item.primary && <strong>Primary · </strong>}{roles[item.role] ?? item.role}: {itemHref ? <a className="break-all underline" href={itemHref} rel="noreferrer">{item.url}</a> : <span className="break-all">{item.url}</span>}</li>;
      })}</ul>)}
      {row("Competition or scope", `${state.name}${state.season_label ? ` · ${state.season_label}` : ""}`)}
      {row("Gender, type, age", [state.gender, state.competition_type, state.age_category].filter(Boolean).join(" · "))}
      {row("Mapped competition", scope.competition_name ?? "Not mapped")}
      {row("Score basis", state.score_basis)}
      {row("Source competition code", state.source_competition_code)}
      {row("Acquisition route", state.acquisition_method)}
      {row("Adapter", scope.adapter ?? "Detected by inspection")}
      {row("Kickoff timezone", state.kickoff_timezone ? `${state.kickoff_timezone} · ${state.timezone_authority}` : "Not verified; kickoffs stay date-only")}
      {row("Publisher", `${state.publisher_name} · ${state.region}${state.country_code ? ` · ${state.country_code}` : ""}`)}
      {row("Publisher website", websiteHref ? <a className="underline" href={websiteHref} rel="noreferrer">{workspace.canonical_domain}</a> : workspace.canonical_domain)}
      {row("Terms of use", state.terms_url ? (termsHref ? <a className="underline" href={termsHref} rel="noreferrer">{state.terms_url}</a> : state.terms_url) : "Not recorded")}
      {row("Evidence", state.evidence_urls.length + state.ownership_evidence_urls.length ? <ul>{[...state.evidence_urls, ...state.ownership_evidence_urls].map((url) => {
        const evidenceHref = safeHttpUrl(url);
        return <li key={url}>{evidenceHref ? <a className="break-all underline" href={evidenceHref} rel="noreferrer">{url}</a> : <span className="break-all">{url}</span>}</li>;
      })}</ul> : "")}
      {row("Fixed identifiers", workspace.immutable_fields.join(", "))}
    </dl>
    <Link prefetch={false} className="mf-button mf-button-primary w-fit" href={link({ tab: "configuration", edit: "1" })}>Edit source</Link>
    <Suggestions workspace={workspace} link={link} />
  </div>;
}

function Extraction({ detail, link }: { detail: OfficialDetail; link: LinkTo }) {
  const { scope, workspace, history } = detail;
  const inspection = history.inspection;
  const tried = record(inspection?.adapters_tried) ?? {};
  const attempts = Array.isArray(inspection?.attempts) ? inspection.attempts.map(record).filter(Boolean) as Array<Record<string, unknown>> : [];
  const tables = detectedTables(inspection);
  const task = record(inspection?.development_task);
  return <div className="grid gap-4">
    {!inspection ? <p>Not inspected yet. Inspect the scope to see what the resource contains.</p> : <dl className="grid gap-1 text-sm">
      <div><dt className="inline font-semibold">Inspected </dt><dd className="inline">{when(str(inspection.checked_at) || scope.inspected_at)}</dd></div>
      <div><dt className="inline font-semibold">Read </dt><dd className="inline break-all">{str(inspection.final_url) || str(inspection.url)} · {str(inspection.access)}{inspection.content_type ? ` · ${str(inspection.content_type)}` : ""}{typeof inspection.size_bytes === "number" ? ` · ${inspection.size_bytes} bytes` : ""}</dd></div>
      {str(inspection.message) && <div><dt className="inline font-semibold">Access </dt><dd className="inline">{str(inspection.message)}</dd></div>}
      {attempts.length > 1 && <div><dt className="font-semibold">Attempts</dt><dd><ul>{attempts.map((item, index) => <li key={index} className="break-all">{str(item.url)}: {str(item.access)}{item.message ? ` (${str(item.message)})` : ""}</li>)}</ul></dd></div>}
      <div><dt className="font-semibold">Adapters tried</dt><dd><ul>{Object.entries(tried).map(([code, value]) => {
        const counts = record(value) ?? {};
        return <li key={code}><strong>{code}</strong>: {str(counts.skipped) || `${typeof counts.fixtures === "number" ? counts.fixtures : 0} fixtures, ${typeof counts.results === "number" ? counts.results : 0} results`}</li>;
      })}</ul></dd></div>
    </dl>}
    {task && <div className="sync-error" role="note"><strong>{str(task.title)}</strong><span>{str(task.body)}</span></div>}
    {tables.length > 0 && <section aria-labelledby="tables" className="grid gap-2"><h3 id="tables" className="font-semibold">Tables on the page</h3>
      {tables.map((table) => <div key={table.index} role="region" aria-label={`Table ${table.index + 1}`} tabIndex={0} className="overflow-x-auto">
        <p className="text-sm">Table {table.index + 1}: <strong>{table.kind === "RESULTS" ? "looks like results" : table.kind === "STANDINGS" ? "standings (no match results)" : "other"}</strong></p>
        <table className="min-w-max text-left text-xs [&_td]:p-1 [&_th]:p-1 [&_tr]:border-b">
          <thead><tr>{table.headers.map((header, index) => <th key={index} scope="col">{header}</th>)}</tr></thead>
          <tbody>{table.sample_rows.map((row, index) => <tr key={index}>{row.map((cell, column) => <td key={column}>{cell}</td>)}</tr>)}</tbody>
        </table></div>)}
      {workspace && <Link prefetch={false} className="mf-button w-fit" href={link({ tab: "configuration", edit: "1" })}>Configure the mapping in the editor</Link>}
    </section>}
    {scope.extraction && <p className="text-sm"><strong>Declared mapping:</strong> <code className="break-all">{JSON.stringify(scope.extraction)}</code></p>}
    {workspace && <Suggestions workspace={workspace} link={link} />}
    <details><summary className="min-h-11 cursor-pointer py-2">Extractions ({history.extractions.length})</summary>
      {!history.extractions.length ? <p className="mf-muted">No extractions recorded yet.</p> :
        <ul className="grid gap-1 text-sm">{history.extractions.map((item) => <li key={item.extraction_id}>
          {when(item.extracted_at)} · {item.adapter} v{item.extraction_version} · {item.kickoff_timezone ?? "no verified timezone"} ·{" "}
          {item.fixtures} fixtures ({item.exact_kickoffs} exact, {item.date_only_kickoffs} date-only), {item.results} results
          {Object.keys(item.finding_counts).length > 0 && ` · ${Object.entries(item.finding_counts).map(([rule, count]) => `${rule.replace(/^MF_NORM_/, "")} ${count}`).join(", ")}`}
          {" "}· snapshot <code>{item.snapshot_id.slice(0, 8)}</code></li>)}</ul>}
    </details>
  </div>;
}

function Acquisition({ detail }: { detail: OfficialDetail }) {
  const { scope, history } = detail;
  return <div className="grid gap-4">
    <dl className="grid gap-1 text-sm sm:grid-cols-2">
      <div><dt className="inline font-semibold">Schedule </dt><dd className="inline">{scope.schedule_interval_hours ? `Every ${scope.schedule_interval_hours} h${scope.status === "ENABLED" ? "" : " (not active)"}` : "On demand"}</dd></div>
      <div><dt className="inline font-semibold">Next due </dt><dd className="inline">{scope.status === "ENABLED" ? when(scope.next_due_at) : "—"}</dd></div>
      <div><dt className="inline font-semibold">Last run </dt><dd className="inline">{scope.last_run ? <>{scope.last_run.status.toLowerCase()} · {when(scope.last_run.finished_at ?? scope.last_run.requested_at)}</> : "Never"}</dd></div>
      <div><dt className="inline font-semibold">Last success </dt><dd className="inline">{when(scope.last_success_at)}</dd></div>
      {scope.consecutive_failures > 0 && <div className="sm:col-span-2">{scope.consecutive_failures} failed in a row; retrying with backoff</div>}
    </dl>
    <ScopeActions scope={scope} only={ACQUISITION_ACTIONS} />
    <p className="mf-muted text-sm">The API schedules runs itself; no browser needs to stay open.</p>
    <section aria-labelledby="runs"><h3 id="runs" className="font-semibold">Runs ({history.runs.length})</h3>
      <ul className="grid gap-1 text-sm">{history.runs.map((run) => <li key={run.run_id}>
        {when(run.requested_at)} · {String(run.parameters.source_operation ?? "")} · {run.status.toLowerCase()}
        {typeof run.parameters.initiator === "string" && ` · ${INITIATORS[run.parameters.initiator] ?? run.parameters.initiator.toLowerCase()}`}
        {run.error_message && ` · ${run.error_message}`} · <code>{run.run_id}</code></li>)}</ul></section>
  </div>;
}

function History({ detail }: { detail: OfficialDetail }) {
  const { scope, workspace, history } = detail;
  return <div className="grid gap-4">
    {workspace && <section aria-labelledby="revisions" className="grid gap-2"><h3 id="revisions" className="font-semibold">Revisions ({workspace.revisions.length})</h3>
      {!workspace.revisions.length ? <p className="mf-muted text-sm">Not edited yet. The first edit records the current values as the starting revision.</p> :
        <ol className="grid gap-3 text-sm">{workspace.revisions.map((item) => <li key={item.event_id} className="grid gap-1 border-b pb-2">
          <p><strong>Revision {item.revision_from} → {item.revision_to}</strong> · {item.kind === "ROLLBACK" ? `restored revision ${item.rolled_back_to}` : "edited"} · {item.actor} · {when(item.recorded_at)}</p>
          <p>{item.reason}</p>
          <ul className="mf-muted">{item.changes.map((change) => <li key={change.field} className="break-all">{change.label}: {summary(change.before)} → {summary(change.after)}</li>)}</ul>
          <RestoreRevision publisher={scope.publisher_code} scope={scope.scope_code} revision={scope.revision} target={item.revision_from} />
        </li>)}</ol>}
    </section>}
    <details open><summary className="min-h-11 cursor-pointer py-2">Audit history ({history.events.length})</summary>
      <ul className="grid gap-1 text-sm">{history.events.map((event) => <li key={event.event_id}>
        {when(event.recorded_at)} · <strong>{event.action}</strong>{event.from_status !== event.to_status && event.to_status && ` · ${event.from_status ?? "—"} → ${event.to_status}`} · {event.actor} · {event.reason}</li>)}</ul>
    </details>
    <details><summary className="min-h-11 cursor-pointer py-2">Snapshots ({history.snapshots.length})</summary>
      {!history.snapshots.length ? <p className="mf-muted">No acquired snapshots yet.</p> :
        <ul className="grid gap-1 text-sm">{history.snapshots.map((item) => <li key={item.snapshot_id} className="break-all">
          {when(item.acquired_at)} · {item.url} · {item.fixtures} fixtures, {item.results} results · {item.adapter} · sha256 {item.sha256.slice(0, 12)}…
          {item.findings.length > 0 && ` · ${item.findings.length} findings`}</li>)}</ul>}
    </details>
    <details><summary className="min-h-11 cursor-pointer py-2">Official results ({Object.entries(history.result_counts).map(([outcome, count]) => `${count} ${outcome.toLowerCase().replaceAll("_", " ")}`).join(", ") || "none"})</summary>
      {!history.results.length ? <p className="mf-muted">No official results reconciled yet.</p> :
        <ul className="grid gap-1 text-sm">{history.results.map((item) => <li key={item.decision_id}>
          {when(item.decided_at)} · <strong>{item.outcome}</strong> · {item.home_team} {item.official_home}–{item.official_away} {item.away_team}
          {item.canonical_status && ` · MatchForge ${item.canonical_status.toLowerCase()}${item.canonical_home === null ? "" : ` ${item.canonical_home}–${item.canonical_away}`}`}
          {" "}· {item.reason}{item.applied_at ? ` · applied ${when(item.applied_at)}` : ""}</li>)}</ul>}
    </details>
    <Link prefetch={false} className="underline" href={OFFICIAL_PATH}>Back to all sources</Link>
  </div>;
}

function summary(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.map((item) => record(item) ? str(record(item)!.url) || JSON.stringify(item) : String(item)).join(", ") || "—";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}
