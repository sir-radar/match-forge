import { ReleaseAdmin } from "@/components/release-admin";
import { fetchReleases } from "@/lib/releases";

export const dynamic = "force-dynamic";
export const metadata = { title: "Releases · MatchForge" };

export default async function Page() {
  const { view, error } = await fetchReleases(process.env.WEB_ORIGIN ?? "http://127.0.0.1:3000");
  return <ReleaseAdmin initial={view} initialError={error} />;
}
