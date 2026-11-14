import Link from "next/link";
import { Suspense } from "react";
import { AdminNavigation } from "@/components/admin-navigation";
import { CollectionActivity } from "@/components/external-sources/collection-activity";
import { SourceAudit } from "@/components/external-sources/source-audit";
import { SourceRegistry } from "@/components/external-sources/source-registry";
import { SectionLoading } from "@/components/resolution/section-state";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";
export const metadata = { title: "External Prediction Sources | MatchForge" };

export default async function Page({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const query = await searchParams;
  const day = typeof query.date === "string" && /^\d{4}-\d{2}-\d{2}$/.test(query.date) ? query.date : displayDay();
  const search = typeof query.q === "string" ? query.q : "";
  const page = typeof query.page === "string" ? query.page : "1";
  const source = typeof query.source === "string" ? query.source : "";
  const audit = query.view === "audit";
  const activity = query.view === "activity";
  return <div className="page sync-admin resolution-center">
    <AdminNavigation />
    <header className="page-heading"><div><h1>External Prediction Sources</h1></div></header>
    <nav className="resolution-nav" aria-label="External source sections">
      <Link prefetch={false} href={`?date=${day}`} aria-current={audit || activity ? undefined : "page"}>Source management</Link>
      <Link prefetch={false} href={`?view=audit&date=${day}`} aria-current={audit ? "page" : undefined}>Performance audit</Link>
      <Link prefetch={false} href={`?view=activity&date=${day}`} aria-current={activity ? "page" : undefined}>Collection activity</Link>
    </nav>
    {audit ? <>
      <form className="mb-4 flex flex-wrap items-end gap-2">
        <input type="hidden" name="view" value="audit" />
        {source && <input type="hidden" name="source" value={source} />}
        <label className="grid gap-1">Prediction day<input type="date" name="date" defaultValue={day} required /></label>
        <button className="mf-button" type="submit">Apply date</button>
      </form>
      <Suspense fallback={<SectionLoading label="Loading source audit…" />}><SourceAudit day={day} source={source} /></Suspense>
    </> : activity ? <Suspense fallback={<SectionLoading label="Loading collection activity…" />}>
      <CollectionActivity day={day} source={source} page={page} />
    </Suspense> : <Suspense fallback={<SectionLoading label="Loading source registry…" />}>
      <SourceRegistry day={day} search={search} page={page} />
    </Suspense>}
  </div>;
}
