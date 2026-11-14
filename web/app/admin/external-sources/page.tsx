import { Suspense } from "react";
import { AdminNavigation } from "@/components/admin-navigation";
import { SourceAudit } from "@/components/external-sources/source-audit";
import { SectionLoading } from "@/components/resolution/section-state";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";
export const metadata = { title: "External Prediction Sources | MatchForge" };

export default async function Page({ searchParams }: { searchParams: Promise<{ date?: string | string[] }> }) {
  const { date } = await searchParams;
  const day = typeof date === "string" && /^\d{4}-\d{2}-\d{2}$/.test(date) ? date : displayDay();
  return <div className="page sync-admin resolution-center">
    <AdminNavigation />
    <header className="page-heading">
      <div><h1>External Prediction Sources</h1></div>
    </header>
    <form className="mb-4 flex flex-wrap items-end gap-2">
      <label className="grid gap-1">Prediction day<input type="date" name="date" defaultValue={day} required /></label>
      <button className="mf-button" type="submit">Apply date</button>
    </form>
    <Suspense fallback={<SectionLoading label="Loading source audit…" />}><SourceAudit day={day} /></Suspense>
  </div>;
}
