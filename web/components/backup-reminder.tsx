import { adminGet } from "@/lib/admin-server";
import { backupReminder, parseBackupView } from "@/lib/backup";
import { BackupReminderBanner } from "@/components/backup-reminder-banner";

// Rendered inside Suspense on the landing page, so a slow answer never delays fixtures.
// A failed status check shows nothing here; Backup & Recovery reports the error.
export async function BackupReminder({ now = new Date() }: { now?: Date }) {
  const result = await adminGet("/v1/admin/backup", parseBackupView, 5_000);
  const reminder = result.ok ? backupReminder(result.data, now) : null;
  return reminder ? <BackupReminderBanner reminder={reminder} /> : null;
}
