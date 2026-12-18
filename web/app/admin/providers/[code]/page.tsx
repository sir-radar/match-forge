import { cookies } from "next/headers";
import { ProviderDetailPanel } from "@/components/providers/provider-detail-panel";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";
import type { ProviderConflictItem, ProviderDetailResponse } from "@/lib/provider-integrity";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider Detail · MatchForge" };

export default async function Page({ params }: { params: Promise<{ code: string }> }) {
  const { code } = await params;
  const cookieStore = await cookies();
  const initialOwnerExpiry = ownerSessionExpiry(cookieStore.get(OWNER_SESSION_COOKIE)?.value);

  const [detail, findings] = await Promise.all([
    adminGet(`/v1/admin/providers/${encodeURIComponent(code)}`, (v) => v as ProviderDetailResponse),
    adminGet(`/v1/admin/providers/${encodeURIComponent(code)}/findings`, (v) => v as { findings: ProviderConflictItem[] }),
  ]);

  if (!detail.ok) {
    return (
      <div className="page">
        <SectionFailure failure={detail.error} what={`Provider ${code}`} />
      </div>
    );
  }

  return (
    <ProviderDetailPanel
      detail={detail.data}
      findings={findings.ok ? (findings.data.findings ?? []) : []}
      initialOwnerExpiry={initialOwnerExpiry}
    />
  );
}
