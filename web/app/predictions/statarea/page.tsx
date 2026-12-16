import { PredictionsPage } from "@/components/predictions-page";
import { adminGet } from "@/lib/admin-server";
import { parsePredictionChunk } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";

export default async function StatareaPredictionsPage() {
  const initialDate = displayDay();
  const query = new URLSearchParams({ date: initialDate, limit: "100" });
  const archive = await adminGet(`/v1/external-predictions/statarea?${query}`, parsePredictionChunk, 5_000);
  return (
    <PredictionsPage
      initialDate={initialDate}
      initialArchive={archive.ok ? archive.data : undefined}
      lockedSource="statarea"
      pageTitle="Statarea predictions"
      pageSubtitle="Statarea predictions compared with MatchForge forecasts."
    />
  );
}
