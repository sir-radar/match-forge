import { PredictionsPage } from "@/components/predictions-page";
import { adminGet } from "@/lib/admin-server";
import { parsePredictionChunk } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";

export default async function BTFStatsPredictionsPage() {
  const initialDate = displayDay();
  const query = new URLSearchParams({ date: initialDate, limit: "100" });
  const archive = await adminGet(`/v1/external-predictions/btfstats?${query}`, parsePredictionChunk, 5_000);
  return (
    <PredictionsPage
      initialDate={initialDate}
      initialArchive={archive.ok ? archive.data : undefined}
      lockedSource="btfstats"
      pageTitle="BTFStats predictions"
      pageSubtitle="BTFStats external predictions, bookmaker odds, and settlement tracking compared with MatchForge forecasts."
    />
  );
}
