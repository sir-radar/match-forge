import Link from "next/link";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { parseSources } from "@/lib/contracts";

const percent = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });
const count = new Intl.NumberFormat("en");

function readable(status: string) {
  return status.toLowerCase().replaceAll("_", " ");
}

function parseAudit(value: unknown) {
  try { return parseSources(value); }
  catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid source audit"); }
}

export async function SourceAudit({ day, source }: { day: string; source: string }) {
  const query = new URLSearchParams({ date: day });
  if (source) query.set("source", source);
  const result = await adminGet(`/v1/admin/external-sources?${query}`, parseAudit);
  if (!result.ok) return <SectionFailure what="Source audit" failure={result.error} />;
  const sources = result.data;
  return <section className="space-y-3" aria-labelledby="source-audit-heading">
    <h2 id="source-audit-heading">Source Access &amp; Adapter Performance Audit</h2>
    <p className="mf-muted">Prediction day {day}. Access review and latest collection are independent of the selected day. Audit read <time dateTime={result.fetchedAt}>{result.fetchedAt}</time>.</p>
    {sources.length ? <div className="overflow-x-auto" role="region" aria-label="Source audit table" tabIndex={0}>
      <table className="w-full min-w-max text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
        <thead><tr>
          {["Source", "Access", "Adapter", "Latest collection", "Tracked", "Pre-kickoff", "Retrospective", "Prospective settled", "Correct", "Hit rate", "MatchForge agreement", "Known issues"].map((label) => <th key={label} scope="col">{label}</th>)}
        </tr></thead>
        <tbody>{sources.map((source) => <tr key={source.code}>
          <th scope="row">{source.name}</th>
          <td><details><summary className="cursor-pointer">{readable(source.automated_access_status)}</summary>
            <ul>
              <li>Last access review <time dateTime={source.checked_at}>{source.checked_at}</time></li>
              <li>Login required · {source.login_required ? "Yes" : "No recorded requirement"}</li>
              <li>Paid content · {source.paid_content ? "Present" : "None recorded"}</li>
              <li>Published source date · {source.prediction_date_available ? "Available" : "Unavailable"}</li>
            </ul>
            <Link prefetch={false} className="underline" href={`?date=${day}&manage=${encodeURIComponent(source.code)}#manage-source`}>Review source access</Link>
          </details></td>
          <td>{readable(source.adapter_status)}</td>
          <td>{source.last_collection_status ? readable(source.last_collection_status) : "Unobserved"}
            {source.last_collection_at && <div><time dateTime={source.last_collection_at}>{source.last_collection_at}</time></div>}
          </td>
          <td>{count.format(source.tracked_selections)}</td>
          <td>{source.prospectively_captured_selections ?? "Unavailable"}</td>
          <td>{source.retrospectively_captured_selections ?? "Unavailable"}</td>
          <td>{count.format(source.settled_selections)}</td>
          <td>{count.format(source.correct_selections)}</td>
          <td>{source.settled_hit_rate === null ? "No eligible results" : percent.format(source.settled_hit_rate)}</td>
          <td>{source.matchforge_agreement_rate === null ? "No comparisons" : percent.format(source.matchforge_agreement_rate)}</td>
          <td className="max-w-72 whitespace-normal">{source.known_issues || "None recorded"}
            {source.collection_error && <p>{source.collection_error}</p>}
          </td>
        </tr>)}</tbody>
      </table>
    </div> : <EmptyMessage title="No registered sources" />}
    <p className="mf-muted">Prospective hit rate uses wins divided by conclusively settled prospective selections.</p>
  </section>;
}
