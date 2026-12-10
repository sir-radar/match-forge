import { PredictionsPage } from "@/components/predictions-page";
import { adminGet } from "@/lib/admin-server";
import { parsePredictionChunk } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";

export default async function PredictZPredictionsPage() {
  const initialDate = displayDay();
  const query = new URLSearchParams({ date: initialDate, source: "predictz", limit: "200" });
  const archive = await adminGet(`/v1/external-predictions/archive?${query}`, parsePredictionChunk, 3_000);
  return (
    <PredictionsPage
      initialDate={initialDate}
      initialArchive={archive.ok ? archive.data : undefined}
      lockedSource="predictz"
      pageTitle="PredictZ predictions"
      pageSubtitle="PredictZ daily and full-day (/all-games/) predictions (1X2 and Correct Score) evaluated against MatchForge."
    />
  );
}
