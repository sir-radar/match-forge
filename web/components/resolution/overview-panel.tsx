import Link from "next/link";
import { loadOverview } from "@/lib/resolution-server";
import { hrefFor, tabForView } from "@/lib/resolution-url";
import { SectionFailure } from "@/components/resolution/section-state";
import type { OverviewPriority } from "@/lib/resolution";

const PRIORITY_LABELS: Record<number, string> = {
  1: "Blocking integrity",
  2: "Safe action available",
  3: "Root cause affecting many",
  4: "Needs review or evidence",
  5: "For information",
};

function checkedAt(value: string) {
  return new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: process.env.NEXT_PUBLIC_TIME_ZONE ?? "Africa/Lagos" }).format(new Date(value));
}

function PriorityList({ label, items, empty }: { label: string; items: OverviewPriority[]; empty: string }) {
  return <section aria-label={label} className="grid gap-2">
    <h3 className="text-base font-semibold">{label}</h3>
    {items.length ? <ol aria-label={label} className="grid gap-px bg-mf-high">
      {items.map((item) => <li key={`${item.tab}-${item.title}`} className="flex flex-wrap items-center gap-3 bg-mf-container p-3">
        <span className="mf-badge" data-priority={item.priority}>{PRIORITY_LABELS[item.priority]}</span>
        <div className="min-w-0 flex-1">
          <p className="font-semibold">{item.title} <span className="tabular-nums">({item.count.toLocaleString("en-GB")})</span></p>
          <p className="mf-muted text-sm">{item.why}</p>
        </div>
        <Link prefetch={false} className={item.decision === "OWNER" ? "mf-button mf-button-primary" : "mf-button"} href={hrefFor({ ...tabForView(item.tab), ...item.filters })}>{item.action}</Link>
      </li>)}
    </ol> : <p role="status" className="mf-muted text-sm">{empty}</p>}
  </section>;
}

const PRIMARY_CATEGORY_KEYS = new Set(["needs_attention", "recoverable", "in_progress", "quarantined", "verified"]);

// Server Component: counts and priorities arrive in the first HTML response.
export async function OverviewPanel() {
  const result = await loadOverview();
  if (!result.ok) return <SectionFailure failure={result.error} what="Overview" />;
  const overview = result.data, unavailable = Object.keys(overview.errors);
  const byKey = new Map(overview.categories.map((category) => [category.key, category]));
  const needsAttention = byKey.get("needs_attention");
  const recoverable = byKey.get("recoverable");
  const inProgress = byKey.get("in_progress");
  const quarantined = byKey.get("quarantined");
  const verified = byKey.get("verified");
  const secondary = overview.categories.filter((category) => !PRIMARY_CATEGORY_KEYS.has(category.key));
  const ownerCount = overview.priorities.filter((item) => item.decision === "OWNER").reduce((sum, item) => sum + item.count, 0);
  const autoCount = overview.priorities.filter((item) => item.decision === "AUTOMATIC").reduce((sum, item) => sum + item.count, 0);
  const recoverableTotal = recoverable?.count === null && inProgress?.count === null
    ? null
    : (recoverable?.count ?? 0) + (inProgress?.count ?? 0);

  return <section aria-labelledby="overview-heading" className="grid gap-4">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 id="overview-heading" className="text-lg font-semibold">What needs attention</h2>
      <p className="mf-muted text-xs">Snapshot checked {checkedAt(overview.generated_at)}</p>
    </div>
    {!!unavailable.length && <p role="status" className="mf-notice mf-notice-warning">Some counts are unavailable ({unavailable.join(", ")}). Other figures are from this snapshot.</p>}
    {Object.entries(overview.stale).map(([name, item]) => <p key={name} role="status" className="mf-notice mf-notice-warning">{name} counts are from an earlier check ({checkedAt(item.checked_at)}); the latest read did not finish.</p>)}
    <dl className="grid grid-cols-1 gap-px bg-mf-high sm:grid-cols-2 lg:grid-cols-4">
      <div className="grid gap-1 bg-mf-container p-3">
        <dt className="mf-muted text-xs font-medium">Actionable issues</dt>
        <dd className="text-2xl font-semibold tabular-nums">{needsAttention?.count === null || needsAttention === undefined ? <span className="text-sm font-normal">Unavailable</span> : needsAttention.count.toLocaleString("en-GB")}</dd>
        <dd className="mf-muted text-xs">{ownerCount.toLocaleString("en-GB")} owner · {autoCount.toLocaleString("en-GB")} automatic</dd>
      </div>
      <div className="grid gap-1 bg-mf-container p-3">
        <dt className="mf-muted text-xs font-medium">Recoverable &amp; active work</dt>
        <dd className="text-2xl font-semibold tabular-nums">{recoverableTotal === null ? <span className="text-sm font-normal">Unavailable</span> : recoverableTotal.toLocaleString("en-GB")}</dd>
        <dd className="mf-muted text-xs">Missing results, files due, and active recovery runs.</dd>
      </div>
      <div className="grid gap-1 bg-mf-container p-3">
        <dt className="mf-muted text-xs font-medium">Quarantined (excluded)</dt>
        <dd className="text-2xl font-semibold tabular-nums">{quarantined?.count === null || quarantined === undefined ? <span className="text-sm font-normal">0</span> : quarantined.count.toLocaleString("en-GB")}</dd>
        <dd className="mf-muted text-xs">Suspended-provider holds preserved. <Link prefetch={false} className="underline" href={hrefFor({ tab: "fixtures", status: "QUARANTINED" })}>Inspect</Link></dd>
      </div>
      <div className="grid gap-1 bg-mf-container p-3">
        <dt className="mf-muted text-xs font-medium">Verified &amp; resolved</dt>
        <dd className="text-2xl font-semibold tabular-nums">{verified?.count === null || verified === undefined ? <span className="text-sm font-normal">Unavailable</span> : verified.count.toLocaleString("en-GB")}</dd>
        <dd className="mf-muted text-xs">Verified mappings and recovered results.</dd>
      </div>
    </dl>
    {!!secondary.length && <details className="mf-notice">
      <summary className="text-sm font-medium">Operational &amp; archived counts ({secondary.length})</summary>
      <dl className="mt-2 grid grid-cols-2 gap-px bg-mf-high md:grid-cols-4">
        {secondary.map((category) => <div key={category.key} className="grid gap-1 bg-mf-container p-2.5">
          <dt className="mf-muted text-xs">{category.label}</dt>
          <dd className="text-base font-semibold tabular-nums">{category.count === null ? <span className="text-xs font-normal">Unavailable</span> : category.count.toLocaleString("en-GB")}</dd>
          <dd className="mf-muted text-xs">{category.description}</dd>
        </div>)}
      </dl>
    </details>}
    {(overview.recurrence || overview.worker_health) && <div className="grid grid-cols-1 gap-px bg-mf-high lg:grid-cols-2">
      {overview.recurrence && <section aria-label="Conflict recurrence KPI" className="grid gap-2 bg-mf-container p-3">
        <div className="flex items-baseline justify-between gap-2">
          <h3 className="text-sm font-semibold">Previously resolved conflict recurrence ({overview.recurrence.window_days}d)</h3>
          <span className="text-sm font-semibold tabular-nums">
            {overview.recurrence.overall.insufficient_history || overview.recurrence.overall.recurrence_rate === null
              ? "Insufficient history"
              : `${(overview.recurrence.overall.recurrence_rate * 100).toFixed(2)}% (${overview.recurrence.overall.recurrence_count}/${overview.recurrence.overall.resolved_count})`}
          </span>
        </div>
        <dl className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-3">
          {Object.entries(overview.recurrence.by_entity_type).map(([kind, bucket]) => <div key={kind}>
            <dt className="mf-muted">{kind.replace("_", " ")}</dt>
            <dd className="font-medium tabular-nums">
              {bucket.insufficient_history || bucket.recurrence_rate === null
                ? `— (${bucket.recurrence_count}/0)`
                : `${(bucket.recurrence_rate * 100).toFixed(2)}% (${bucket.recurrence_count}/${bucket.resolved_count})`}
            </dd>
          </div>)}
        </dl>
        <div className="border-t border-mf-high pt-2">
          <p className="mf-muted mb-1 text-xs font-medium">Recent recurrences</p>
          {overview.recurrence.recent_recurrences.length ? <ul className="max-h-40 space-y-1 overflow-y-auto text-xs">
            {[...overview.recurrence.recent_recurrences]
              .sort((a, b) => b.detected_at.localeCompare(a.detected_at))
              .slice(0, 20)
              .map((event) => <li key={`${event.entity_type}:${event.canonical_entity_key}:${event.recreating_event_id}`} className="flex flex-wrap items-baseline justify-between gap-x-2">
                <span className="truncate font-medium">
                  {event.entity_type.replace("_", " ")} · {event.root_cause}{event.provider_code ? ` (${event.provider_code})` : ""}
                </span>
                <span className="mf-muted shrink-0 tabular-nums">{checkedAt(event.detected_at)}</span>
              </li>)}
          </ul> : <p className="mf-muted text-xs">No recurrences detected in this window.</p>}
        </div>
      </section>}
      {overview.worker_health && <section aria-label="Autonomous remediation worker health" className="grid gap-2 bg-mf-container p-3">
        <div className="flex items-baseline justify-between gap-2">
          <h3 className="text-sm font-semibold">Autonomous backlog remediation</h3>
          <span className="mf-badge">{overview.worker_health.running ? "RUNNING" : overview.worker_health.last_status}</span>
        </div>
        <dl className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
          <div><dt className="mf-muted">Runs</dt><dd className="font-medium tabular-nums">{overview.worker_health.runs_total}</dd></div>
          <div><dt className="mf-muted">Failures</dt><dd className="font-medium tabular-nums">{overview.worker_health.failures_total}</dd></div>
          <div><dt className="mf-muted">Remediated</dt><dd className="font-medium tabular-nums">{overview.worker_health.remediated_total}</dd></div>
          <div><dt className="mf-muted">Remaining</dt><dd className="font-medium tabular-nums">{overview.worker_health.remaining_unresolved}</dd></div>
        </dl>
        {overview.worker_health.last_success_at && <p className="mf-muted text-xs">Last success: {checkedAt(overview.worker_health.last_success_at)}</p>}
        {overview.worker_health.last_error && <p className="text-xs text-red-600">{overview.worker_health.last_error}</p>}
      </section>}
    </div>}
    {overview.priorities.length ? <>
      <PriorityList label="Needs your decision" items={overview.priorities.filter((item) => item.decision === "OWNER")} empty="Nothing is waiting for your decision." />
      <PriorityList label="Resolving automatically" items={overview.priorities.filter((item) => item.decision === "AUTOMATIC")} empty="No cases are waiting for automatic reassessment." />
    </> : <p role="status" className="mf-notice mf-notice-success">{unavailable.length ? "No attention items were found in the sections that answered." : "All clear — there are currently no actionable issues requiring attention."}</p>}
  </section>;
}
