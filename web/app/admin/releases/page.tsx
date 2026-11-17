import { ReleaseAdmin } from "@/components/release-admin";
import { fetchReleases } from "@/lib/releases";

export const dynamic = "force-dynamic";
export const metadata = { title: "Releases · MatchForge" };

export default async function Page({ searchParams }: { searchParams: Promise<{ page?: string | string[] }> }) {
  const query = await searchParams;
  const page = typeof query.page === "string" && /^[1-9]\d{0,14}$/.test(query.page) ? Number(query.page) : 1;
  const { view, error } = await fetchReleases(page, process.env.WEB_ORIGIN ?? "http://127.0.0.1:3000");
  return <ReleaseAdmin key={page} page={page} initial={view} initialError={error} />;
}
