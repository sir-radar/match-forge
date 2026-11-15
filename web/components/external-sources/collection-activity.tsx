import Link from "next/link";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { parseExternalCollectionActivity } from "@/lib/contracts";

function parseActivity(value: unknown) {
  try { return parseExternalCollectionActivity(value); }
  catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid collection activity"); }
}

const percent = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });
const basePath = "/admin/external-sources";

export async function CollectionActivity({ day, source, page }: { day: string; source: string; page: string }) {
  const query = new URLSearchParams({ page });
  if (source) query.set("source", source);
  const result = await adminGet(`/v1/admin/external-sources/activity?${query}`, parseActivity);
  if (!result.ok) return <SectionFailure what="Collection activity" failure={result.error} />;
  const activity = result.data;
  const total = activity.successful + activity.partial + activity.failed;
  const pagination = activity.pagination;
  const href = (number: number) => `${basePath}?${new URLSearchParams({ view: "activity", date: day, source, page: String(number) })}`;
  return <section aria-labelledby="collection-heading" className="space-y-3">
    <h2 id="collection-heading">Collection Activity &amp; Issue Resolution</h2>
    {source && <Link prefetch={false} href={`${basePath}?view=activity&date=${day}`} className="underline">Show all sources</Link>}
    <p className="mf-muted">Seven-day summary by attempt record time, from <time dateTime={activity.since}>{activity.since}</time> to <time dateTime={activity.read_at}>{activity.read_at}</time>.</p>
    <dl className="flex flex-wrap gap-x-8 gap-y-2 tabular-nums">
      <div><dt>Successful</dt><dd>{activity.successful}</dd></div>
      <div><dt>Partial</dt><dd>{activity.partial}</dd></div>
      <div><dt>Failed</dt><dd>{activity.failed}</dd></div>
      <div><dt>Skipped</dt><dd>{activity.skipped}</dd></div>
      <div><dt>Success rate</dt><dd>{total ? `${percent.format(activity.successful / total)} (${activity.successful}/${total})` : "No runs attempted"}</dd></div>
      <div><dt>Median recorded duration</dt><dd>{activity.median_elapsed_ms === null ? "Unavailable" : `${activity.median_elapsed_ms} ms (${activity.measured_elapsed} attempts measured)`}</dd></div>
      <div><dt>Latest successful record</dt><dd>{activity.last_success ? <time dateTime={activity.last_success}>{activity.last_success}</time> : "Unobserved"}</dd></div>
    </dl>
    <p className="mf-muted">Successful runs include confirmed empty pages. Partial runs count as attempted. Skipped runs are excluded from the rate.</p>
    {activity.daily.length > 0 && <details>
      <summary className="cursor-pointer">Daily collection reliability (UTC)</summary>
      <ul className="grid gap-2">
        {activity.daily.map((item) => <li key={item.day} className="flex flex-wrap items-center gap-2">
          <time dateTime={item.day}>{item.day}</time>
          {item.attempted > 0 && <meter aria-label={`Successful attempts on ${item.day}`} max={item.attempted} value={item.succeeded} />}
          <span>{item.succeeded}/{item.attempted} successful · {item.partial} partial · {item.failed} failed · {item.skipped} skipped</span>
        </li>)}
      </ul>
    </details>}
    {!activity.attempts.length ? <EmptyMessage title="No collection attempts recorded" /> : <>
      <div role="region" aria-label="Collection history table" tabIndex={0} className="overflow-x-auto">
        <table className="w-full min-w-max text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
          <caption className="sr-only">Retained collection history</caption>
          <thead><tr>{["Source", "Prediction day", "Recorded at", "Outcome", "Parsed picks", "Extraction evidence", "Issue"].map((heading) => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
          <tbody>{activity.attempts.map((attempt) => <tr key={attempt.id} className="align-top">
            <th scope="row">{attempt.source}</th>
            <td>{attempt.prediction_date}</td>
            <td><time dateTime={attempt.recorded_at}>{attempt.recorded_at}</time></td>
            <td>{attempt.attempted ? attempt.status.toLowerCase().replaceAll("_", " ") : "Skipped"}</td>
            <td className="tabular-nums">{attempt.attempted ? attempt.parsed : "Not applicable"}</td>
            <td><details><summary className="cursor-pointer">Extraction evidence</summary>
              <dl>{Object.entries(attempt.telemetry).map(([key, value]) => <div key={key}><dt>{key.replaceAll("_", " ")}</dt><dd>{value ?? "Unavailable"}</dd></div>)}</dl>
              {attempt.rejected && Object.entries(attempt.rejected).map(([issue, total]) => <p key={issue}>{issue} · {String(total)}</p>)}
            </details></td>
            <td className="max-w-md whitespace-normal">{attempt.error ? <details><summary className="min-h-11 cursor-pointer py-2">View issue</summary><p>{attempt.error}</p>
              {source && <Link prefetch={false} className="underline" href={`${basePath}?date=${attempt.prediction_date}&manage=${encodeURIComponent(source)}#manage-source`}>Inspect source and review extraction</Link>}
            </details> : "None recorded"}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <nav className="flex flex-wrap items-center gap-3" aria-label="Collection history pages">
        {pagination.page > 1 && <Link className="mf-button" prefetch={false} href={href(pagination.page - 1)}>Previous</Link>}
        <span>Page {pagination.page} of {pagination.total_pages} · {pagination.total_items} records</span>
        {pagination.page < pagination.total_pages && <Link className="mf-button" prefetch={false} href={href(pagination.page + 1)}>Next</Link>}
      </nav>
    </>}
    <Link prefetch={false} className="inline-flex min-h-11 items-center underline" href="/admin/resolution?tab=external">Review prediction association issues</Link>
  </section>;
}
