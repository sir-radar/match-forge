import Link from "next/link";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { LifecycleBadge } from "@/components/release-admin";
import { operationNextStep, operationProgress, operationStateLabel, operationWorkerLabel, parseReleaseView } from "@/lib/releases";

const CLOSED_OPERATIONS = new Set(["CANCELLED", "SUPERSEDED", "COMPLETED", "NOT_REQUIRED"]);
const dateTime = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium",
  timeStyle: "short",
  timeZone: DISPLAY_TIME_ZONE,
});

function date(value: string | undefined) {
  return value && Number.isFinite(Date.parse(value)) ? dateTime.format(new Date(value)) : "Not recorded";
}

export async function ReleaseOperationsPanel() {
  const result = await adminGet("/v1/admin/releases?page=1", parseReleaseView, 10_000);
  if (!result.ok) return <SectionFailure failure={result.error} what="Release operations" />;

  const { installed, message, agent, active_operations: operations = [], operation_worker: worker } = result.data;
  const outstanding = operations.filter(({ status }) => !CLOSED_OPERATIONS.has(status));
  const href = outstanding.length ? "/admin/releases#active-release-operations" : "/admin/releases";
  return <section aria-labelledby="release-operations-heading" className="grid gap-3">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 id="release-operations-heading" className="text-lg font-semibold">Release operations</h2>
      <Link prefetch={false} href={href} className="mf-button">Open Releases</Link>
    </div>
    {!installed ? <p className="mf-notice">Release operation status is unavailable. {message}</p> : <>
      <div className="mf-muted text-xs">
        <p>Release snapshot · checked {date(result.fetchedAt)}</p>
        {agent.health === "STALE" && <p>The release agent status is stale.</p>}
        {worker ? <>
          <p>Operation worker last reported {date(worker.checked_at)}.</p>
          {worker.stale ? <p>Its report is stale.</p> : <p>Operation worker is {operationWorkerLabel(worker.worker)}. {worker.reason}</p>}
        </> : <p>No operation worker report is available.</p>}
      </div>
      {outstanding.length ? <ul aria-label="Outstanding release operations" className="grid gap-px bg-mf-high">
        {outstanding.map((operation) => {
          const progress = operationProgress(operation, date);
          const next = operationNextStep(operation, date);
          const needsResumeReview = operation.resume_review?.state === "REVIEW_REQUIRED" ||
            operation.resume_review?.state === "STALE_RESUME_RECORD";
          return <li key={operation.id} className="min-w-0 wrap-break-word bg-mf-container p-3">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <p className="flex flex-wrap items-center gap-2 font-semibold">
                <LifecycleBadge lifecycle={operation.lifecycle} />
                <span>{operation.purpose}</span>
              </p>
              <p className="text-sm">{operationStateLabel(operation)}</p>
            </div>
            {operation.progress?.current_activity && <p className="text-sm">{operation.progress.current_activity}</p>}
            {operation.reason && <p className="mf-muted text-sm">{operation.reason}</p>}
            {operation.failure && operation.failure.summary !== operation.reason && <p className="mf-muted text-sm">Last reported problem: {operation.failure.summary}</p>}
            {progress && <p className="mf-muted text-sm">{progress}</p>}
            {next && <p className="mf-muted text-sm">{next}</p>}
            {needsResumeReview && <p className="text-sm">Resume checkpoint review required in Releases.</p>}
          </li>;
        })}
      </ul> : <p className="mf-notice">No outstanding operations were recorded in this snapshot.</p>}
    </>}
  </section>;
}
