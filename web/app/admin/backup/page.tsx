import { cookies } from "next/headers";
import { BackupCenter } from "@/components/backup/backup-center";
import { OwnerSessionProvider } from "@/components/external-sources/owner-actions";
import { adminGet } from "@/lib/admin-server";
import { parseBackupView } from "@/lib/backup";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";

export const dynamic = "force-dynamic";
export const metadata = { title: "Backup & Recovery · MatchForge" };

export default async function Page() {
  const result = await adminGet("/v1/admin/backup", parseBackupView, 10_000);
  const expiry = ownerSessionExpiry((await cookies()).get(OWNER_SESSION_COOKIE)?.value);
  return <OwnerSessionProvider initialExpiry={expiry}>
    <BackupCenter initial={result.ok ? result.data : null} initialError={result.ok ? null : result.error.message} />
  </OwnerSessionProvider>;
}
