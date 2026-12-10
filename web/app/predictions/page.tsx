import { PredictionsPage } from "@/components/predictions-page";
import { adminGet } from "@/lib/admin-server";
import { parsePredictionChunk } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";

export default async function Page() {
  const initialDate = displayDay();
  const query = new URLSearchParams({ date: initialDate, exclude_sources: "soccervital,predictz", limit: "200" });
  const archive = await adminGet(`/v1/external-predictions/archive?${query}`, parsePredictionChunk, 3_000);
  return <PredictionsPage initialDate={initialDate} initialArchive={archive.ok ? archive.data : undefined} />;
}
