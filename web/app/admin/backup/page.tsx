import { Suspense } from "react";
import { SectionLoading } from "@/components/resolution/section-state";
import { BackupAdmin } from "@/components/backup-admin";
import { api } from "@/lib/api";

export const dynamic = "force-dynamic";
export const metadata = { title: "Backup & Recovery · MatchForge" };

export default async function Page() {
  return <div className="page sync-admin space-y-6">
    <header className="page-heading"><div><small>Local operations</small><h1>Backup &amp; Recovery</h1><p>Encrypted recovery points on your external drive. Manual backups require confirmation.</p></div></header>
    <Suspense fallback={<SectionLoading label="Checking backup and drive status…" />}><BackupStatus /></Suspense>
  </div>;
}

async function BackupStatus() {
  const { view, error } = await api.backup(undefined, process.env.WEB_ORIGIN ?? "http://127.0.0.1:3000");
  return <BackupAdmin initial={view} initialError={error} />;
}
