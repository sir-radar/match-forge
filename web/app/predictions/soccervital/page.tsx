import { PredictionsPage } from "@/components/predictions-page";
import { adminGet } from "@/lib/admin-server";
import { parsePredictionChunk } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";

export default async function SoccerVitalPredictionsPage() {
  const initialDate = displayDay();
  const query = new URLSearchParams({ date: initialDate, source: "soccervital", limit: "200" });
  const archive = await adminGet(`/v1/external-predictions/archive?${query}`, parsePredictionChunk, 3_000);
  return (
    <PredictionsPage
      initialDate={initialDate}
      initialArchive={archive.ok ? archive.data : undefined}
      lockedSource="soccervital"
      pageTitle="SoccerVital predictions"
      pageSubtitle="Established SoccerVital mathematical predictions (1X2, Double Chance, O/U 2.5, Correct Score) evaluated against MatchForge."
    />
  );
}
