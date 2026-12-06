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
    {items.length ? <ol aria-label={label} className="grid gap-px bg-[var(--high)]">
      {items.map((item) => <li key={`${item.tab}-${item.title}`} className="flex flex-wrap items-center gap-3 bg-[var(--container)] p-3">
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

// Server Component: counts and priorities arrive in the first HTML response.
export async function OverviewPanel() {
  const result = await loadOverview();
  if (!result.ok) return <SectionFailure failure={result.error} what="Overview" />;
  const overview = result.data, unavailable = Object.keys(overview.errors);
  return <section aria-labelledby="overview-heading" className="grid gap-3">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 id="overview-heading" className="text-lg font-semibold">What needs attention</h2>
      <p className="mf-muted text-xs">Case snapshot · checked {checkedAt(overview.generated_at)}</p>
    </div>
    {!!unavailable.length && <p role="status" className="mf-notice mf-notice-warning">Some counts are unavailable ({unavailable.join(", ")}). Other figures are from this snapshot.</p>}
    {Object.entries(overview.stale).map(([name, item]) => <p key={name} role="status" className="mf-notice mf-notice-warning">{name} counts are from an earlier check ({checkedAt(item.checked_at)}); the latest read did not finish.</p>)}
    <dl className="grid grid-cols-2 gap-px bg-[var(--high)] md:grid-cols-4">
      {overview.categories.map((category) => <div key={category.key} className="grid gap-1 bg-[var(--container)] p-3">
        <dt className="mf-muted text-xs">{category.label}</dt>
        <dd className="text-xl font-semibold tabular-nums">{category.count === null ? <span className="text-sm font-normal">Unavailable</span> : category.count.toLocaleString("en-GB")}</dd>
        <dd className="mf-muted text-xs">{category.description}</dd>
      </div>)}
    </dl>
    {overview.priorities.length ? <>
      <PriorityList label="Needs your decision" items={overview.priorities.filter((item) => item.decision === "OWNER")} empty="Nothing is waiting for your decision." />
      <PriorityList label="Resolving automatically" items={overview.priorities.filter((item) => item.decision === "AUTOMATIC")} empty="No cases are waiting for automatic reassessment." />
    </> : <p role="status" className="mf-notice">{unavailable.length ? "No attention items were found in the sections that answered." : "There are currently no issues requiring attention."}</p>}
  </section>;
}
