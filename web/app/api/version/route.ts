export const dynamic = "force-dynamic";

export function GET() {
  const commit =
    process.env.FOOTBALL_CODE_COMMIT_SHA ||
    process.env.NEXT_PUBLIC_MATCHFORGE_BUILD_SHA ||
    "unknown";
  return Response.json(
    {
      code_commit_sha: commit,
      version: commit === "unknown" ? "dev" : `matchforge-${commit}`,
      built_at:
        process.env.MATCHFORGE_BUILD_TIME ||
        process.env.NEXT_PUBLIC_MATCHFORGE_BUILD_TIME ||
        "unknown",
      release_id: process.env.MATCHFORGE_RELEASE_ID ?? "",
      deployed_at: process.env.MATCHFORGE_DEPLOYED_AT ?? "",
    },
    { headers: { "Cache-Control": "no-store" } },
  );
}
