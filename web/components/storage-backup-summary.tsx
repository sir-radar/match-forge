import Link from "next/link";
import { adminGet } from "@/lib/admin-server";
import { destinationLabel, formatBytes, formatDate, parseBackupView } from "@/lib/backup";

// Independent server data keeps a missing backup drive from hiding storage reviews.
export async function StorageBackupSummary() {
  const result = await adminGet("/v1/admin/backup", parseBackupView, 5_000);
  return <section aria-labelledby="storage-backups" className="space-y-3 rounded-sm border border-mf-outline p-5">
    <h2 id="storage-backups" className="text-xl font-semibold">Backup storage</h2>
    {!result.ok && <p role="alert">{result.error.message}</p>}
    {result.ok && <dl className="grid gap-4 sm:grid-cols-4">
      <div><dt>Last verified backup</dt><dd>{formatDate(result.data.latest?.finished_at)}</dd></div>
      <div><dt>Backup storage used</dt><dd>{formatBytes(result.data.stored.repository_bytes)}</dd></div>
      <div><dt>Destination</dt><dd>{destinationLabel(result.data.destination.configured)}</dd></div>
      <div><dt>Free on the drive at the last check</dt><dd>{formatBytes(result.data.destination.check?.drive?.free_bytes)}</dd></div>
    </dl>}
    <Link className="inline-block min-h-11 py-2 underline focus-visible:outline-2 focus-visible:outline-offset-4" href="/admin/backup">Open Backup &amp; Recovery</Link>
  </section>;
}
