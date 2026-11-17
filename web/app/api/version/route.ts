export const dynamic = "force-dynamic";

export function GET() {
  const commit = process.env.NEXT_PUBLIC_MATCHFORGE_BUILD_SHA ?? "unknown";
  return Response.json(
    {
      code_commit_sha: commit,
      version: commit === "unknown" ? "dev" : `matchforge-${commit}`,
      deployed_at: process.env.MATCHFORGE_DEPLOYED_AT ?? "",
    },
    { headers: { "Cache-Control": "no-store" } },
  );
}
