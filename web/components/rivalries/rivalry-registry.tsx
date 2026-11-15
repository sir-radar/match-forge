import Form from "next/form";
import Link from "next/link";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { parseAdminRivalryPage, type RivalryStatus } from "@/lib/contracts";

const basePath = "/admin/rivalries";
export const RIVALRY_STATUS_LABELS: Record<RivalryStatus, string> = { VERIFIED: "Verified", CANDIDATE: "Needs review", REJECTED: "Rejected", DISABLED: "Disabled" };

function parse(value: unknown) {
  try { return parseAdminRivalryPage(value); }
  catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid rivalry registry"); }
}

export function RivalryFilters({ status, search }: { status: string; search: string }) {
  return <Form action={basePath} prefetch={false} className="flex flex-wrap items-end gap-2" aria-label="Rivalry filters">
    <label className="grid gap-1">Status<select name="status" defaultValue={status} className="min-h-11 rounded-sm border border-[var(--line)] bg-[var(--low)] px-2">
      <option value="">All statuses</option>{Object.entries(RIVALRY_STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select></label>
    <label className="grid gap-1">Search<input name="q" defaultValue={search} maxLength={120} placeholder="Rivalry, club or country" className="min-h-11 rounded-sm border border-[var(--line)] bg-[var(--low)] px-2" /></label>
    <button type="submit" className="mf-button">Apply</button>
    {(status || search) && <Link prefetch={false} href={basePath} className="mf-button">Clear filters</Link>}
  </Form>;
}

export async function RivalryRegistry({ status, search, page }: { status: string; search: string; page: string }) {
  const query = new URLSearchParams({ page, ...(status ? { status } : {}), ...(search ? { q: search } : {}) });
  const result = await adminGet(`/v1/admin/rivalries?${query}`, parse);
  if (!result.ok) return <SectionFailure what="Rivalry registry" failure={result.error} />;
  const { rivalries, counts, pagination } = result.data;
  const href = (changes: Record<string, string>) => `${basePath}?${new URLSearchParams({ ...(status ? { status } : {}), ...(search ? { q: search } : {}), page, ...changes })}`;
  return <section className="space-y-3" aria-labelledby="rivalry-registry-heading">
    <h2 id="rivalry-registry-heading">Registry</h2>
    <dl className="flex flex-wrap gap-x-8 gap-y-2">
      {Object.entries(RIVALRY_STATUS_LABELS).map(([key, label]) => <div key={key}><dt>{label}</dt><dd className="text-xl font-semibold tabular-nums">{counts[key as RivalryStatus] ?? 0}</dd></div>)}
    </dl>
    {rivalries.length === 0 ? <EmptyMessage title={status || search ? "No rivalries match these filters" : "The registry is empty"} detail={status || search ? undefined : "Run rivalry maintenance to import the versioned registry."}>
      {(status || search) && <Link prefetch={false} href={basePath} className="underline">Clear filters</Link>}
    </EmptyMessage> : <div className="table-scroll"><table>
      <thead><tr><th>Rivalry</th><th>Clubs (bound teams)</th><th>Label</th><th>Status</th><th>Origin</th><th>Valid</th><th><span className="sr-only">Review</span></th></tr></thead>
      <tbody>{rivalries.map((item) => <tr key={item.id}>
        <td className="whitespace-normal font-semibold">{item.name}</td>
        <td className="whitespace-normal">{item.clubs.map((club) => `${club.name} (${club.bound_teams})`).join(" vs ")}</td>
        <td>{item.kind === "DERBY" ? "Derby" : "Rivalry"}</td>
        <td><span className="mf-badge" data-priority={item.status === "CANDIDATE" ? 1 : item.status === "VERIFIED" ? 2 : undefined}>{RIVALRY_STATUS_LABELS[item.status]}</span></td>
        <td>{item.origin.toLowerCase()}</td>
        <td>{item.valid_from}{item.valid_to ? ` – ${item.valid_to}` : " onward"}</td>
        <td><Link prefetch={false} className="inline-flex min-h-11 items-center underline" href={href({ rivalry: item.id })}>Review<span className="sr-only"> {item.name}</span></Link></td>
      </tr>)}</tbody>
    </table></div>}
    {pagination.total_pages > 1 && <nav className="flex items-center gap-3" aria-label="Registry pages">
      {pagination.page > 1 && <Link prefetch={false} className="mf-button" href={href({ page: String(pagination.page - 1) })}>Previous</Link>}
      <span>Page {pagination.page} of {pagination.total_pages} · {pagination.total_items} rivalries</span>
      {pagination.page < pagination.total_pages && <Link prefetch={false} className="mf-button" href={href({ page: String(pagination.page + 1) })}>Next</Link>}
    </nav>}
  </section>;
}
