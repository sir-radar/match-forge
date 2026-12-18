import { cookies } from "next/headers";
import { ProviderIncidentsPanel } from "@/components/providers/provider-worklists";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";
import type { ProviderIncidentItem } from "@/lib/provider-integrity";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider Incidents · MatchForge" };

export default async function Page() {
  const cookieStore = await cookies();
  const initialOwnerExpiry = ownerSessionExpiry(cookieStore.get(OWNER_SESSION_COOKIE)?.value);
  const result = await adminGet("/v1/admin/provider-incidents", (v) => v as { incidents: ProviderIncidentItem[] });
  if (!result.ok) {
    return (
      <div className="page">
        <SectionFailure failure={result.error} what="Provider Incidents" />
      </div>
    );
  }
  return <ProviderIncidentsPanel incidents={result.data.incidents ?? []} initialOwnerExpiry={initialOwnerExpiry} />;
}
