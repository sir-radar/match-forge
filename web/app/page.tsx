import { Suspense } from "react";
import { BackupReminder } from "@/components/backup-reminder";
import { FixtureExplorer } from "@/components/fixture-explorer";
import { InternationalBreakReminder } from "@/components/international-break-reminder";

import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";

export default function Home() {
  return <>
    <Suspense fallback={null}><BackupReminder /></Suspense>
    <Suspense fallback={null}><InternationalBreakReminder /></Suspense>
    <FixtureExplorer initialDate={displayDay()} />
  </>;
}
