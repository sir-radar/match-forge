import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { parseExternalSourceRegistry, parseSources, type ExternalSource } from "@/lib/contracts";
import { describeIssue, issueCategory, primaryAction, secondaryActions } from "@/lib/external-source-actions";
import { SourceRowActions } from "./registry-actions";

const percent = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });
const count = new Intl.NumberFormat("en");

type Runtime = ReturnType<typeof parseExternalSourceRegistry>["runtime"][string];
type Check = { label: string; ok: boolean | null };

function parseAudit(value: unknown) {
  try { return parseSources(value); }
  catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid source audit"); }
}

function parseRegistry(value: unknown) {
  try { return parseExternalSourceRegistry(value); }
  catch (error) { throw new ContractError(error instanceof Error ? error.message : "Invalid source registry"); }
}

function accessCheck(source: ExternalSource): Check {
  if (source.automated_access_status === "ALLOWED") return { label: "Permitted", ok: true };
  if (source.automated_access_status === "REVIEW_REQUIRED") return { label: "Owner decision needed", ok: false };
  return { label: source.automated_access_status.toLowerCase().replaceAll("_", " "), ok: false };
}

function extractionCheck(source: ExternalSource, runtime?: Runtime): Check {
  if (issueCategory(source.last_collection_status) === "mapping") return { label: "Layout changed", ok: false };
  if (source.adapter_status === "ENABLED") return { label: "Working", ok: true };
  if (runtime?.lifecycle === "PAUSED" || runtime?.lifecycle === "RETIRED") return { label: "Not running", ok: null };
  return { label: "Not enabled", ok: null };
}

function configurationCheck(runtime?: Runtime): Check {
  if (!runtime || runtime.engine === "MANUAL") return { label: "Not applicable", ok: null };
  if (runtime.engine === "CUSTOM") return { label: "Reviewed adapter", ok: true };
  if (runtime.candidate_version === null) return { label: "Setup incomplete", ok: false };
  if (runtime.candidate_version !== runtime.version) return { label: "Change awaiting approval", ok: false };
  return { label: `Revision ${runtime.version} approved`, ok: true };
}

function collectionCheck(source: ExternalSource): Check {
  if (!source.last_collection_status) return { label: "No attempts yet", ok: null };
  const issue = describeIssue(source.last_collection_status);
  if (!issue) return { label: source.last_collection_status === "NO_PREDICTIONS" ? "Succeeding (empty day)" : "Succeeding", ok: true };
  return { label: issue.title, ok: issue.category === "paused" || issue.category === "configuration" ? null : false };
}

function CheckCell({ check }: { check: Check }) {
  const symbol = check.ok === true ? "✓" : check.ok === false ? "!" : "–";
  return <td><span aria-hidden="true" className={check.ok === false ? "text-[var(--error)]" : check.ok ? "text-[var(--primary)]" : "mf-muted"}>{symbol} </span>{check.label}</td>;
}

function attention(source: ExternalSource, runtime?: Runtime) {
  if (source.automated_access_status === "REVIEW_REQUIRED" && runtime?.lifecycle !== "ACTIVE") {
    return { title: "Access review required", explanation: "This source needs an owner access decision before activation." };
  }
  if (runtime?.lifecycle === "ACTIVE") return describeIssue(source.last_collection_status);
  if (runtime?.activation_ready) return { title: "Ready to activate", explanation: "Tests passed after the access review." };
  return null;
}

// Operational health per source: access, extraction, configuration and
// collection are shown separately from prediction accuracy.
export async function SourceAudit({ day, source }: { day: string; source: string }) {
  const query = new URLSearchParams({ date: day });
  if (source) query.set("source", source);
  const [audit, registry] = await Promise.all([
    adminGet(`/v1/admin/external-sources?${query}`, parseAudit),
    adminGet(`/v1/admin/external-sources/registry?${new URLSearchParams({ date: day, page_size: "100" })}`, parseRegistry),
  ]);
  if (!audit.ok) return <SectionFailure what="Source audit" failure={audit.error} />;
  const runtime = registry.ok ? registry.data.runtime : {};
  const sources = audit.data;
  const needing = sources.filter((item) => attention(item, runtime[item.code]));
  return <section className="space-y-3" aria-labelledby="source-audit-heading">
    <h2 id="source-audit-heading">Source Access &amp; Adapter Health</h2>
    <p>{!sources.length ? "" : needing.length ? `${needing.length} of ${sources.length} sources need attention.` : `All ${sources.length} sources are working.`}</p>
    {!registry.ok && <p role="alert">Source actions are unavailable: {registry.error.message}</p>}
    {sources.length ? <div className="overflow-x-auto" role="region" aria-label="Source audit table" tabIndex={0}>
      <table className="w-full min-w-max text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
        <thead><tr>
          {["Source", "Access", "Extraction", "Configuration", "Collection", "Attention", "Prediction results"].map((label) => <th key={label} scope="col">{label}</th>)}
        </tr></thead>
        <tbody>{sources.map((item) => {
          const state = runtime[item.code];
          const issue = attention(item, state);
          const sourceState = state && {
            engine: state.engine, lifecycle: state.lifecycle, approved_version: state.version, candidate_version: state.candidate_version,
            activation_ready: state.activation_ready, removable: state.removable, last_collection_status: item.last_collection_status,
          };
          return <tr key={item.code} className="align-top">
            <th scope="row">{item.name}</th>
            <CheckCell check={accessCheck(item)} />
            <CheckCell check={extractionCheck(item, state)} />
            <CheckCell check={configurationCheck(state)} />
            <CheckCell check={collectionCheck(item)} />
            <td className="max-w-80 whitespace-normal">
              {issue ? <><strong>{issue.title}.</strong> {issue.explanation}</> : "None"}
              {issue && item.collection_error && <details><summary className="cursor-pointer">Technical detail</summary><p>{item.collection_error}</p></details>}
              {issue && sourceState && <SourceRowActions code={item.code} name={item.name} day={day} version={state.candidate_version}
                primary={primaryAction(sourceState)} secondary={secondaryActions(sourceState)} />}
            </td>
            <td><details><summary className="cursor-pointer">{item.settled_hit_rate === null ? "No eligible results" : percent.format(item.settled_hit_rate)}</summary>
              <ul>
                <li>Tracked {count.format(item.tracked_selections)}</li>
                <li>Pre-kickoff {item.prospectively_captured_selections ?? "unavailable"} · retrospective {item.retrospectively_captured_selections ?? "unavailable"}</li>
                <li>Settled {count.format(item.settled_selections)} · correct {count.format(item.correct_selections)}</li>
                <li>MatchForge agreement {item.matchforge_agreement_rate === null ? "no comparisons" : percent.format(item.matchforge_agreement_rate)}</li>
              </ul>
            </details></td>
          </tr>;
        })}</tbody>
      </table>
    </div> : <EmptyMessage title="No registered sources" />}
    <p className="mf-muted text-sm">Health shows whether MatchForge can reach and read each website. Prediction results are separate: hit rate counts wins among conclusively settled pre-kickoff selections. Read <time dateTime={audit.fetchedAt}>{audit.fetchedAt}</time>.</p>
  </section>;
}
