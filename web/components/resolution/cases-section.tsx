import { CaseWorkspace } from "@/components/resolution/case-workspace";
import { loadCase, loadCases } from "@/lib/resolution-server";
import { viewFor, type ResolutionQuery } from "@/lib/resolution-url";

// Server Component: the case page and, when a case is open in the URL, its
// detail are fetched in parallel before rendering.
export async function CasesSection({ query }: { query: ResolutionQuery }) {
  const view = viewFor(query);
  const detailable = query.open && !query.open.startsWith("result:") && view !== "history";
  const [cases, detail] = await Promise.all([loadCases(view, query), detailable ? loadCase(query.open) : Promise.resolve(null)]);
  return <CaseWorkspace key={view} view={view} query={query} cases={cases} detail={detail} />;
}
