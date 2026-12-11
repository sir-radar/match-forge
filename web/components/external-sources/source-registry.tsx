import Form from "next/form";
import Link from "next/link";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { parseExternalSourceRegistry, type ExternalSource } from "@/lib/contracts";
import { describeIssue, primaryAction, secondaryActions } from "@/lib/external-source-actions";
import { SourceRowActions } from "./registry-actions";

const basePath = "/admin/external-sources";
const percent = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });

function parseRegistry(value: unknown) {
  try { return parseExternalSourceRegistry(value); }
  catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid source registry"); }
}

function label(status: string) {
  return status.toLowerCase().replaceAll("_", " ");
}

function website(value: string) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url : null;
  } catch { return null; }
}

function SourceDetails({ source, day }: { source: ExternalSource; day: string }) {
  const url = website(source.url);
  const auditQuery = new URLSearchParams({ view: "audit", date: day, source: source.code });
  const activityQuery = new URLSearchParams({ view: "activity", date: day, source: source.code });
  return <details>
    <summary className="min-h-11 cursor-pointer py-3">Details<span className="sr-only"> for {source.name}</span></summary>
    <dl className="grid gap-1 whitespace-normal">
      <div><dt className="inline font-semibold">Access </dt><dd className="inline">{label(source.automated_access_status)}</dd></div>
      <div><dt className="inline font-semibold">Adapter </dt><dd className="inline">{label(source.adapter_status)}</dd></div>
      <div><dt className="inline font-semibold">Website </dt><dd className="inline">{url ? <a href={url.href} rel="noreferrer">{url.hostname}</a> : "Not applicable"}</dd></div>
      <div><dt className="inline font-semibold">Access checked </dt><dd className="inline"><time dateTime={source.checked_at}>{source.checked_at}</time></dd></div>
      <div><dt className="inline font-semibold">Public predictions </dt><dd className="inline">{source.public_predictions ? "Yes" : "No"}</dd></div>
      <div><dt className="inline font-semibold">Login required </dt><dd className="inline">{source.login_required ? "Yes" : "No"}</dd></div>
      <div><dt className="inline font-semibold">Paid content present </dt><dd className="inline">{source.paid_content ? "Yes" : "No"}</dd></div>
    </dl>
    {source.known_issues && <p className="mt-2 max-w-md whitespace-normal">{source.known_issues}</p>}
    {source.collection_error && <p className="mt-2 max-w-md whitespace-normal">{source.collection_error}</p>}
    <Link prefetch={false} className="mt-2 inline-flex min-h-11 items-center underline" href={`${basePath}?${auditQuery}`}>View audit<span className="sr-only"> for {source.name}</span></Link>
    <Link prefetch={false} className="ml-3 inline-flex min-h-11 items-center underline" href={`${basePath}?${activityQuery}`}>Collection history<span className="sr-only"> for {source.name}</span></Link>
  </details>;
}

type Runtime = ReturnType<typeof parseExternalSourceRegistry>["runtime"][string];

function sourceState(source: ExternalSource, runtime: Runtime) {
  return {
    engine: runtime.engine, lifecycle: runtime.lifecycle, approved_version: runtime.version,
    candidate_version: runtime.candidate_version, activation_ready: runtime.activation_ready,
    removable: runtime.removable, last_collection_status: source.last_collection_status,
  };
}

const LIFECYCLE: Record<string, string> = {
  ACTIVE: "Active", PAUSED: "Paused", RETIRED: "Retired", DRAFT: "Setup incomplete",
  CONFIGURING: "Awaiting approval", CUSTOM_ADAPTER_REQUIRED: "Needs a custom adapter",
};

function SourceStatus({ source, runtime }: { source: ExternalSource; runtime?: Runtime }) {
  if (!runtime) return <>Unavailable</>;
  const issue = runtime.lifecycle === "ACTIVE" ? describeIssue(source.last_collection_status) : null;
  return <>
    <span className="mf-badge" data-priority={issue ? "1" : runtime.lifecycle === "ACTIVE" ? "2" : undefined}>{LIFECYCLE[runtime.lifecycle] ?? label(runtime.lifecycle)}</span>
    {runtime.activation_ready && <div className="text-sm">Tests passed; ready to activate.</div>}
    {issue && <div className="text-sm"><strong>{issue.title}.</strong> {issue.explanation}</div>}
    <div className="mf-muted text-xs">{runtime.last_success ? <>Last success <time dateTime={runtime.last_success}>{runtime.last_success}</time></> : "No successful collection yet"}</div>
  </>;
}

export async function SourceRegistry({ day, search, page }: { day: string; search: string; page: string }) {
  const query = new URLSearchParams({ date: day, page, q: search });
  const result = await adminGet(`/v1/admin/external-sources/registry?${query}`, parseRegistry);
  if (!result.ok) return <SectionFailure what="Source registry" failure={result.error} />;
  const { sources, registered, enabled, pagination, active, paused, retired, pending, attention, runtime } = result.data;
  const pageHref = (number: number) => `${basePath}?${new URLSearchParams({ date: day, q: search, page: String(number) })}`;
  return <section className="space-y-3" aria-labelledby="source-registry-heading">
    <h2 id="source-registry-heading">Source Management</h2>
    <dl className="flex flex-wrap gap-x-8 gap-y-2">
      <div><dt>Registered sources</dt><dd className="text-xl font-semibold tabular-nums">{registered}</dd></div>
      {[["Active", active], ["Paused", paused], ["Retired", retired], ["Setup pending", pending], ["Requires attention", attention]].map(([label, value]) =>
        <div key={label}><dt>{label}</dt><dd className="text-xl font-semibold tabular-nums">{value ?? "Unavailable"}</dd></div>)}
      <div><dt>Enabled adapters</dt><dd className="text-xl font-semibold tabular-nums">{enabled}</dd></div>
    </dl>
    <Form action={basePath} prefetch={false} className="flex flex-wrap items-end gap-2">
      <input type="hidden" name="date" value={day} />
      <label className="grid gap-1">Search sources<input type="search" name="q" maxLength={120} defaultValue={search} /></label>
      <button type="submit" className="mf-button">Search</button>
    </Form>
    {!sources.length ? <EmptyMessage title={search ? "No sources match the search" : "No registered sources"}>
      {search && <Link prefetch={false} href={`${basePath}?date=${day}`}>Clear search</Link>}
    </EmptyMessage> : <>
      <div role="region" aria-label="Source registry table" tabIndex={0} className="contain-paint overflow-x-auto">
        <table className="w-full min-w-max text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
          <thead><tr>{["Source", "Status", "Next action", "Latest collection attempt", "Tracked picks", "Verified associations", "Eligible to settle", "Prospective hit rate", "Source details"].map((heading) => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
          <tbody>{sources.map((source) => <tr className="align-top" key={source.code}>
            <th scope="row">{source.name}<div className="mf-muted text-xs font-normal">{website(source.url)?.hostname ?? "Not applicable"}</div></th>
            <td className="max-w-64 whitespace-normal"><SourceStatus source={source} runtime={runtime[source.code]} /></td>
            <td>{runtime[source.code] ? <SourceRowActions code={source.code} name={source.name} day={day}
              version={runtime[source.code].candidate_version}
              primary={primaryAction(sourceState(source, runtime[source.code]))}
              secondary={secondaryActions(sourceState(source, runtime[source.code]))} /> : "Unavailable"}</td>
            <td>{source.last_collection_status ? label(source.last_collection_status) : "Unobserved"}
              {source.last_collection_at && <div><time dateTime={source.last_collection_at}>{source.last_collection_at}</time></div>}
            </td>
            <td className="tabular-nums">{source.tracked_selections}</td>
            <td>{!runtime[source.code] ? "Unavailable" : source.tracked_selections
              ? `${percent.format(runtime[source.code].associated / source.tracked_selections)} (${runtime[source.code].associated}/${source.tracked_selections})`
              : "No picks"}</td>
            <td>{runtime[source.code]?.settlement_eligible ?? "Unavailable"}</td>
            <td>{source.settled_hit_rate === null ? "No eligible sample" :
              `${percent.format(source.settled_hit_rate)} (${source.correct_selections}/${source.settled_selections})`}</td>
            <td><SourceDetails source={source} day={day} /></td>
          </tr>)}</tbody>
        </table>
      </div>
      <nav aria-label="Source registry pages" className="flex flex-wrap items-center gap-3">
        {pagination.page > 1 && <Link prefetch={false} href={pageHref(pagination.page - 1)} className="mf-button">Previous</Link>}
        <span>Page {pagination.page} of {pagination.total_pages} · {pagination.total_items} sources</span>
        {pagination.page < pagination.total_pages && <Link prefetch={false} href={pageHref(pagination.page + 1)} className="mf-button">Next</Link>}
      </nav>
    </>}
    <p className="mf-muted">Tracked picks use prediction day {day}.</p>
    <Link prefetch={false} href="/admin/resolution?tab=external" className="inline-flex min-h-11 items-center underline">Review prediction association issues</Link>
  </section>;
}
