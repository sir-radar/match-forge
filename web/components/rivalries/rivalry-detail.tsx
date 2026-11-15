import { SectionFailure } from "@/components/resolution/section-state";
import { RivalryReview } from "@/components/rivalries/rivalry-review";
import { RIVALRY_STATUS_LABELS } from "@/components/rivalries/rivalry-registry";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { parseAdminRivalryDetail } from "@/lib/contracts";

function parse(value: unknown) {
  try { return parseAdminRivalryDetail(value); }
  catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid rivalry"); }
}

function safeLink(value: string | null) {
  if (!value) return null;
  try { const url = new URL(value); return url.protocol === "https:" || url.protocol === "http:" ? url : null; } catch { return null; }
}

export async function RivalryDetail({ id }: { id: string }) {
  const result = await adminGet(`/v1/admin/rivalries/${encodeURIComponent(id)}`, parse);
  if (!result.ok) return <SectionFailure what="Rivalry" failure={result.error} />;
  const rivalry = result.data;
  return <section id="rivalry-review" className="space-y-4 rounded border border-[var(--line)] p-4" aria-labelledby="rivalry-review-title">
    <header className="space-y-1">
      <h2 id="rivalry-review-title">{rivalry.name}</h2>
      <p><span className="mf-badge" data-priority={rivalry.status === "CANDIDATE" ? 1 : rivalry.status === "VERIFIED" ? 2 : undefined}>{RIVALRY_STATUS_LABELS[rivalry.status]}</span> · {rivalry.kind === "DERBY" ? "Derby" : "Rivalry"} · {rivalry.types.map((type) => type.toLowerCase().replaceAll("_", " ")).join(", ")} · {rivalry.geographic_scope.toLowerCase()} · revision {rivalry.revision}</p>
      <p className="mf-muted">{rivalry.summary}</p>
      <p className="mf-muted">Competitions: {rivalry.competition_scope.join(", ").toLowerCase()} · valid {rivalry.valid_from}{rivalry.valid_to ? ` to ${rivalry.valid_to}` : " onward"}{rivalry.reviewed_by ? ` · reviewed by ${rivalry.reviewed_by}` : ""}</p>
      {rivalry.notes && <p className="mf-muted">{rivalry.notes}</p>}
    </header>
    <div>
      <h3>Evidence</h3>
      <ul className="list-disc pl-5">{rivalry.source_references.map((reference, index) => {
        const link = safeLink(reference.url);
        return <li key={index}>{reference.kind.toLowerCase().replaceAll("_", " ")}: {link ? <a className="underline" href={link.href} rel="noreferrer" target="_blank">{link.hostname}{link.pathname}</a> : reference.detail ?? "no link"}{reference.retrieved_at ? ` (retrieved ${reference.retrieved_at})` : ""}</li>;
      })}</ul>
    </div>
    <div>
      <h3>Team bindings</h3>
      <p className="mf-muted">Fixtures are matched through these canonical teams, in either home/away order.</p>
      {rivalry.clubs.map((club) => {
        const rows = rivalry.bindings.filter((binding) => binding.club_key === club.key);
        return <div key={club.key} className="mt-2">
          <h4>{club.name} · {club.country} <span className="mf-muted">({club.key})</span></h4>
          {rows.length === 0 ? <p className="mf-muted">No canonical team is bound yet. Bind one below, or wait for the next maintenance run.</p>
            : <div className="table-scroll"><table><thead><tr><th>Team</th><th>Country</th><th>Status</th><th>Method</th><th>Decided</th></tr></thead><tbody>
              {rows.map((binding) => <tr key={binding.team_id}><td>{binding.team_name} <span className="mf-muted">{binding.team_id}</span></td><td>{binding.country ?? "—"}</td><td>{binding.status.toLowerCase()}</td><td>{binding.method.toLowerCase().replaceAll("_", " ")}</td><td>{binding.decided_by} · <time dateTime={binding.decided_at}>{binding.decided_at.slice(0, 10)}</time></td></tr>)}
            </tbody></table></div>}
        </div>;
      })}
    </div>
    <RivalryReview rivalry={rivalry} />
    <div>
      <h3>Audit history</h3>
      {rivalry.events.length === 0 ? <p className="mf-muted">No recorded changes.</p> : <ol className="space-y-1">{rivalry.events.map((event) => <li key={event.id}><time dateTime={event.created_at}>{event.created_at.slice(0, 16).replace("T", " ")}</time> · {event.action.toLowerCase().replaceAll("_", " ")} by {event.actor}{event.reason ? ` — ${event.reason}` : ""}</li>)}</ol>}
    </div>
  </section>;
}
