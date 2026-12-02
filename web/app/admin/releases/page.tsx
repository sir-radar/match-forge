import { cookies } from "next/headers";
import { OwnerSessionProvider } from "@/components/external-sources/owner-actions";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";
import { ReleaseAdmin } from "@/components/release-admin";
import { adminGet } from "@/lib/admin-server";
import { parseReleaseView } from "@/lib/releases";

export const dynamic = "force-dynamic";
export const metadata = { title: "Releases · MatchForge" };

export default async function Page({ searchParams }: { searchParams: Promise<{ page?: string | string[] }> }) {
  const query = await searchParams;
  const page = typeof query.page === "string" && /^[1-9]\d{0,14}$/.test(query.page) ? Number(query.page) : 1;
  const result = await adminGet(`/v1/admin/releases?page=${page}`, parseReleaseView, 10_000);
  const expiry = ownerSessionExpiry((await cookies()).get(OWNER_SESSION_COOKIE)?.value);
  return <OwnerSessionProvider initialExpiry={expiry}>
    <ReleaseAdmin key={page} page={page} initial={result.ok ? result.data : null} initialError={result.ok ? null : result.error.message} />
  </OwnerSessionProvider>;
}
