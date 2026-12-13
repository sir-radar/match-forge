import Link from "next/link";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { parseExternalCollectionActivity } from "@/lib/contracts";
import { attemptAction, describeIssue } from "@/lib/external-source-actions";
import { JobProgress } from "./owner-actions";
import { AttemptAction, RetryFailedSources } from "./registry-actions";

function parseActivity(value: unknown) {
  try { return parseExternalCollectionActivity(value); }
  catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid collection activity"); }
}

const percent = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });
const basePath = "/admin/external-sources";
const OPERATIONS: Record<string, string> = {
  collect: "Collection", inspect: "Website check", repair: "Mapping repair", preview: "Preview",
  test: "Test", qualify: "Approval tests",
};

type Activity = ReturnType<typeof parseExternalCollectionActivity>;
type Attempt = Activity["attempts"][number];

const SKIPPED_COLLECTION: Record<string, string> = {
  SOURCE_DISABLED: "The source was disabled.",
  NO_DATE_PAGE: "The source has no supported page for this date.",
  NOT_YET_PUBLISHED: "The source had yet to publish predictions for this date.",
  SOURCE_BUSY: "Another operation was using this source.",
  SOURCE_COOLDOWN: "The source was cooling down.",
  SOURCE_ACCESS_REVIEW: "The source is waiting for an access review.",
};

// A successful empty page, a skipped run and a failure read differently.
function outcome(attempt: Attempt) {
  if (!attempt.attempted) return { label: "Skipped", detail: attempt.error ?? SKIPPED_COLLECTION[attempt.status] ?? "Collection skipped." };
  if (attempt.status === "ENABLED") return { label: "Completed", detail: `${attempt.parsed} predictions accepted.` };
  if (attempt.status === "NO_PREDICTIONS") return { label: "Completed", detail: "The page had no predictions for this day." };
  const issue = describeIssue(attempt.status);
  if (attempt.status === "PARTIAL") return { label: "Completed with issues", detail: `${attempt.parsed} predictions accepted. Review the extraction details.` };
  return { label: "Failed", detail: issue ? `${issue.title}. ${issue.explanation}` : "The collection did not complete." };
}

function CollectionJobs({ activity, source }: { activity: Activity; source: string }) {
  const jobs = activity.latest_run ? [activity.latest_run] : activity.active_runs;
  if (jobs.length === 0) return source ? <p className="mf-muted">Source synchronization · Idle</p> : null;
  return <div className="grid gap-2" aria-label={source ? "Latest source job" : "Jobs in progress"} role="group">
    {jobs.map((run) => <JobProgress key={run.run_id} runId={run.run_id} cancellable retryable
      initial={{ status: run.status, error: run.error ?? undefined }}
      label={[OPERATIONS[run.operation] ?? "Source job", run.source_code, run.prediction_date].filter(Boolean).join(" · ")} />)}
  </div>;
}

// Page links carry the first page's read time (as_of), so moving between pages
// neither repeats nor skips attempts recorded meanwhile.
export async function CollectionActivity({ day, source, page, asOf }: { day: string; source: string; page: string; asOf?: string }) {
  const query = new URLSearchParams({ page });
  if (source) query.set("source", source);
  if (asOf) query.set("as_of", asOf);
  const result = await adminGet(`/v1/admin/external-sources/activity?${query}`, parseActivity);
  if (!result.ok) return <SectionFailure what="Collection activity" failure={result.error} />;
  const activity = result.data;
  const total = activity.successful + activity.partial + activity.failed;
  const pagination = activity.pagination;
  const href = (number: number) => `${basePath}?${new URLSearchParams({ view: "activity", date: day, ...(source ? { source } : {}), page: String(number), as_of: activity.read_at })}`;
  const newest = `${basePath}?${new URLSearchParams({ view: "activity", date: day, ...(source ? { source } : {}) })}`;
  return <section aria-labelledby="collection-heading" className="space-y-3">
    <h2 id="collection-heading">Collection Activity &amp; Issue Resolution</h2>
    {source && <Link href={`${basePath}?view=activity&date=${day}`} className="underline">Show all sources</Link>}
    <CollectionJobs activity={activity} source={source} />
    {activity.recovery.length > 0 && <section aria-labelledby="external-recovery-heading">
      <h3 id="external-recovery-heading">Dates to collect again</h3>
      <ul className="space-y-1">
        {activity.recovery.map((item) => <li key={`${item.source_code}:${item.prediction_date}`}>
          {item.source_code} · {item.prediction_date} · {describeIssue(item.status)?.title ?? item.status}
          {" · "}{item.retry_count} retries · {Date.parse(item.retry_at) <= Date.parse(activity.read_at)
            ? "Ready to retry"
            : <>Retry available from <time dateTime={item.retry_at}>{item.retry_at}</time></>}
        </li>)}
      </ul>
      {!source && activity.recovery.some((item) => item.prediction_date === day &&
        item.status !== "NOT_YET_PUBLISHED" && Date.parse(item.retry_at) <= Date.parse(activity.read_at)) &&
        <RetryFailedSources day={day} />}
    </section>}
    <dl className="flex flex-wrap gap-x-8 gap-y-2 tabular-nums">
      <div><dt>Success rate (7 days)</dt><dd className="text-xl font-semibold">{total ? `${percent.format(activity.successful / total)} (${activity.successful}/${total})` : "No runs attempted"}</dd></div>
      <div><dt>Completed with issues</dt><dd>{activity.partial}</dd></div>
      <div><dt>Failed</dt><dd>{activity.failed}</dd></div>
      <div><dt>Skipped</dt><dd>{activity.skipped}</dd></div>
      <div><dt>Latest success</dt><dd>{activity.last_success ? <time dateTime={activity.last_success}>{activity.last_success}</time> : "Unobserved"}</dd></div>
    </dl>
    <details>
      <summary className="cursor-pointer">Reliability details</summary>
      <p className="mf-muted">Seven-day summary by attempt record time, from <time dateTime={activity.since}>{activity.since}</time> to <time dateTime={activity.read_at}>{activity.read_at}</time>. Successful runs include confirmed empty pages. Partial runs count as attempted. Skipped runs are excluded from the rate. Median recorded duration: {activity.median_elapsed_ms === null ? "unavailable" : `${activity.median_elapsed_ms} ms (${activity.measured_elapsed} attempts measured)`}.</p>
      {activity.daily.length > 0 && <>
        <h3>Daily collection reliability (UTC)</h3>
        <ul className="grid gap-2">
          {activity.daily.map((item) => <li key={item.day} className="flex flex-wrap items-center gap-2">
            <time dateTime={item.day}>{item.day}</time>
            {item.attempted > 0 && <meter aria-label={`Successful attempts on ${item.day}`} max={item.attempted} value={item.succeeded} />}
            <span>{item.succeeded}/{item.attempted} successful · {item.partial} partial · {item.failed} failed · {item.skipped} skipped</span>
          </li>)}
        </ul>
      </>}
    </details>
    {!activity.attempts.length ? <EmptyMessage title="No collection attempts recorded" detail="Attempts appear here after a scheduled or manual collection runs." /> : <>
      <div role="region" aria-label="Collection history table" tabIndex={0} className="overflow-x-auto">
        <table className="w-full min-w-max text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
          <caption className="sr-only">Retained collection history</caption>
          <thead><tr>{["Source", "Prediction day", "Outcome", "What happened", "Next step", "Details"].map((heading) => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
          <tbody>{activity.attempts.map((attempt) => {
            const result = outcome(attempt);
            const action = attempt.source_code ? attemptAction(attempt) : null;
            return <tr key={attempt.id} className="align-top">
              <th scope="row">{attempt.source}</th>
              <td>{attempt.prediction_date}</td>
              <td><span className="mf-badge" data-priority={result.label === "Failed" ? "1" : result.label === "Completed" ? "2" : undefined}>{result.label}</span></td>
              <td className="max-w-md whitespace-normal">{result.detail}</td>
              <td>{action ? <AttemptAction action={action} code={attempt.source_code} day={attempt.prediction_date} name={attempt.source} /> : "None needed"}</td>
              <td><details><summary className="min-h-11 cursor-pointer py-2">View details</summary>
                <p>Recorded <time dateTime={attempt.recorded_at}>{attempt.recorded_at}</time>{attempt.telemetry.configuration_version != null && ` · revision ${attempt.telemetry.configuration_version}`}</p>
                {attempt.error && <p>{attempt.error}</p>}
                <dl>{Object.entries(attempt.telemetry).map(([key, value]) => <div key={key}><dt className="inline">{key.replaceAll("_", " ")} </dt><dd className="inline">{value ?? "Unavailable"}</dd></div>)}</dl>
                {attempt.rejected && Object.entries(attempt.rejected).map(([issue, total]) => <p key={issue}>{issue} · {String(total)}</p>)}
              </details></td>
            </tr>;
          })}</tbody>
        </table>
      </div>
      <nav className="flex flex-wrap items-center gap-3" aria-label="Collection history pages">
        {pagination.page > 1 && <Link className="mf-button" href={href(pagination.page - 1)}>Previous</Link>}
        <span>Page {pagination.page} of {pagination.total_pages} · {pagination.total_items} records</span>
        {pagination.page < pagination.total_pages && <Link className="mf-button" href={href(pagination.page + 1)}>Next</Link>}
        {asOf && <span>Attempts recorded up to <time dateTime={activity.read_at}>{activity.read_at}</time>. <Link className="underline" href={newest}>Show newest</Link></span>}
      </nav>
    </>}
    <Link className="inline-flex min-h-11 items-center underline" href="/admin/resolution?tab=external">Review prediction association issues</Link>
  </section>;
}
