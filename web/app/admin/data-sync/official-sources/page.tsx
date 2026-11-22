import Link from "next/link";
import { cookies } from "next/headers";
import { Suspense } from "react";
import { OwnerSessionProvider, OwnerSessionStatus } from "@/components/external-sources/owner-actions";
import { OfficialSources, type OfficialQuery } from "@/components/official-sources/registry";
import { WORKSPACE_TABS } from "@/components/official-sources/shared";
import { SectionLoading } from "@/components/resolution/section-state";
import { OFFICIAL_OUTCOMES, OFFICIAL_STATUSES } from "@/lib/official-sources";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";

export const dynamic = "force-dynamic";
export const metadata = { title: "Official Sources · Data Sync · MatchForge" };

const CODE = /^[a-z][a-z0-9_]{0,62}\/[a-z][a-z0-9_]{0,62}$/;

// Admin → Data Sync → Official Sources. Registry state, schedules and guidance
// render on the server; islands handle proposals, approvals and job progress.
export default async function Page({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const params = await searchParams;
  const value = (key: string) => typeof params[key] === "string" ? params[key] as string : "";
  const query: OfficialQuery = {
    status: (OFFICIAL_STATUSES as readonly string[]).includes(value("status")) ? value("status") : "",
    q: value("q").slice(0, 100),
    page: /^[1-9]\d{0,4}$/.test(value("page")) ? value("page") : "",
    open: CODE.test(value("open")) ? value("open") : "",
    outcome: (OFFICIAL_OUTCOMES as readonly string[]).includes(value("outcome")) ? value("outcome") : "",
  };
  if (query.open) {
    query.tab = WORKSPACE_TABS.some(([key]) => key === value("tab")) ? value("tab") : "";
    query.edit = value("edit") === "1" ? "1" : "";
    // A suggested resource to prefill into the editor; the API validates it on preview.
    query.prefill = /^https:\/\/\S{1,1000}$/.test(value("prefill")) ? value("prefill") : "";
    query.prefill_role = /^[A-Z_]{1,40}$/.test(value("prefill_role")) ? value("prefill_role") : "";
  }
  const expiry = ownerSessionExpiry((await cookies()).get(OWNER_SESSION_COOKIE)?.value);
  return <OwnerSessionProvider initialExpiry={expiry}>
    <div className="page sync-admin">
      <header className="page-heading"><div>
        <p><Link prefetch={false} href="/admin/data-sync" className="underline">Data Sync</Link> / Official Sources</p>
        <h1>Official Sources</h1>
        <p>Official publishers, their competition coverage, admission state and scheduled acquisition.</p>
        <OwnerSessionStatus />
      </div></header>
      <Suspense key={JSON.stringify(query)} fallback={<SectionLoading label="Loading official sources…" />}>
        <OfficialSources query={query} />
      </Suspense>
    </div>
  </OwnerSessionProvider>;
}
