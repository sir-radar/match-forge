import { Suspense } from "react";
import { BackupReminder } from "@/components/backup-reminder";
import { FixtureExplorer } from "@/components/fixture-explorer";
import { InternationalBreakReminder } from "@/components/international-break-reminder";

import { displayDay, validDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";

export default async function Home({
  searchParams,
}: {
  searchParams?: Promise<{ date?: string | string[] }>;
}) {
  const params = searchParams ? await searchParams : undefined;
  const rawDate = Array.isArray(params?.date) ? params.date[0] : params?.date;
  const initialDate = rawDate && validDay(rawDate) ? rawDate : displayDay();
  return <>
    <Suspense fallback={null}><BackupReminder /></Suspense>
    <Suspense fallback={null}><InternationalBreakReminder /></Suspense>
    <FixtureExplorer initialDate={initialDate} />
  </>;
}
