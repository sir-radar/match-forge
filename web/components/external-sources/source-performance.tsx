import Link from "next/link";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { displayDay } from "@/lib/display-date";
import { interpretPerformance, MIN_RELIABLE_SAMPLE } from "@/lib/external-source-actions";
import { PerformanceRefinements } from "./performance-filters";

const marks = ["tracked", "prospective", "retrospective", "associated", "eligible", "settled", "won", "lost", "void", "unsupported", "pending", "agrees", "comparable"] as const;
type Cohort = Record<(typeof marks)[number], number> & { name: string; source_code: string; market: string; bucket: string | null };
type Scope = { period: string; market: string; competition: string; source: string; from: string; to: string };

function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function performance(value: unknown) {
  if (!object(value) || typeof value.read_at !== "string" || typeof value.bucket !== "string" || !Array.isArray(value.cohorts)) throw new ContractError("Invalid prediction performance response");
  const cohorts = value.cohorts.map((cohort: unknown) => {
    if (!object(cohort) || !["name", "source_code", "market"].every((field) => typeof cohort[field] === "string") ||
        (cohort.bucket !== null && typeof cohort.bucket !== "string") ||
        !marks.every((field) => typeof cohort[field] === "number" && Number.isSafeInteger(cohort[field]) && Number(cohort[field]) >= 0)) {
      throw new ContractError("Invalid prediction performance cohort");
    }
    return cohort as Cohort;
  });
  return { readAt: value.read_at, bucket: value.bucket, cohorts };
}

function queryOf(scope: Scope) {
  const query = new URLSearchParams();
  for (const [key, value] of [["date_from", scope.from], ["date_to", scope.to], ["market", scope.market], ["competition", scope.competition], ["source", scope.source]]) {
    if (value) query.set(key, value);
  }
  return query;
}

const PRESETS = [["day", "Today"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["all", "All history"], ["custom", "Custom range"]] as const;

// Presets apply in one click; custom dates appear only for a custom range.
export function PerformanceFilters({ day, scope }: { day: string; scope: Scope }) {
  const today = displayDay();
  const href = (period: string) => `?${new URLSearchParams({
    view: "performance", date: period === "day" ? today : day, period,
    ...(scope.market ? { market: scope.market } : {}), ...(scope.competition ? { competition: scope.competition } : {}),
    ...(scope.source ? { source: scope.source } : {}),
    ...(period === "custom" ? { from: scope.from, to: scope.to } : {}),
  })}`;
  return <div className="mb-4 grid gap-3">
    <nav aria-label="Performance period" className="flex flex-wrap gap-2">
      {PRESETS.map(([period, label]) => <Link key={period} className="mf-chip" href={href(period)} scroll={false}
        aria-current={scope.period === period ? "page" : undefined}>{period === "day" && day !== today && scope.period === "day" ? `Day ${day}` : label}</Link>)}
    </nav>
    <PerformanceRefinements market={scope.market} competition={scope.competition} custom={scope.period === "custom"} from={scope.from} to={scope.to} />
    {scope.source && <p className="text-sm">Showing one source. <Link className="underline" href={`?${new URLSearchParams({ view: "performance", date: day, period: scope.period })}`}>Show all sources</Link></p>}
  </div>;
}

export function readPerformanceScope(query: Record<string, string | string[] | undefined>, day: string): Scope {
  const period = typeof query.period === "string" && PRESETS.some(([value]) => value === query.period) ? query.period : "30";
  const range = dateRange(period, day, query);
  return {
    period, ...range,
    market: typeof query.market === "string" ? query.market : "",
    competition: typeof query.competition === "string" ? query.competition : "",
    source: typeof query.source === "string" ? query.source : "",
  };
}

function dateRange(period: string, day: string, query: Record<string, string | string[] | undefined>) {
  if (period === "all") return { from: "", to: "" };
  if (period === "custom") return {
    from: typeof query.from === "string" ? query.from : "",
    to: typeof query.to === "string" ? query.to : "",
  };
  const days = ["7", "30", "90"].includes(period) ? Number(period) : 1;
  const from = new Date(`${day}T00:00:00Z`);
  from.setUTCDate(from.getUTCDate() - days + 1);
  return { from: Number.isFinite(from.valueOf()) ? from.toISOString().slice(0, 10) : day, to: day };
}

const percent = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });
function rate(top: number, bottom: number) {
  return bottom ? `${percent.format(top / bottom)} (${top}/${bottom})` : "No eligible sample";
}

export async function SourcePerformance({ scope, day }: { scope: Scope; day: string }) {
  const result = await adminGet(`/v1/admin/external-sources/performance?${queryOf(scope)}`, performance);
  if (!result.ok) return <SectionFailure what="Prediction performance" failure={result.error} />;
  const summaries = result.data.cohorts.filter((row) => row.bucket === null)
    .sort((left, right) => (right.won + right.lost) - (left.won + left.lost) || left.name.localeCompare(right.name));
  const history = Map.groupBy(result.data.cohorts.filter((row) => row.bucket !== null), cohortKey);
  return <section className="space-y-4" aria-labelledby="prediction-performance-heading">
    <h2 id="prediction-performance-heading">Prediction Performance</h2>
    <p className="mf-muted">Prediction date {scope.from || "earliest available"} to {scope.to || "latest available"}. Compare sources within the same market. Fewer than {MIN_RELIABLE_SAMPLE} settled predictions is too few to judge a source.</p>
    {!summaries.length ? <EmptyMessage title="No predictions match these filters" detail="Try a longer period or clear the market filter." /> :
      <div className="overflow-x-auto" role="region" aria-label="Prediction performance comparison" tabIndex={0}>
        <table className="w-full min-w-max text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
          <thead><tr>{["Source", "Market", "Settled predictions", "Hit rate", "Fixture coverage", "Recent trend", "Assessment", ""].map((label, index) => <th key={label || index} scope="col">{label || <span className="sr-only">Actions</span>}</th>)}</tr></thead>
          <tbody>{summaries.map((row) => {
            const settled = row.won + row.lost;
            const coverage = row.tracked ? row.associated / row.tracked : 0;
            return <tr key={cohortKey(row)} className="align-top">
              <th scope="row">{row.name}</th>
              <td>{row.market.replaceAll("_", " ").toLowerCase()}</td>
              <td className="tabular-nums">{settled}</td>
              <td>{settled ? <span className="inline-flex items-center gap-2">
                <meter aria-label={`Hit rate for ${row.name} ${row.market}`} min={0} max={1} low={0.4} high={0.6} optimum={1} value={row.won / settled} />
                {rate(row.won, settled)}</span> : "No eligible sample"}</td>
              <td>{row.tracked ? `${percent.format(coverage)} of ${row.tracked}` : "No predictions"}</td>
              <td><Trend rows={history.get(cohortKey(row)) ?? []} bucket={result.data.bucket} /></td>
              <td className="max-w-72 whitespace-normal">{interpretPerformance(row)}
                <details><summary className="cursor-pointer text-xs">Full counts</summary>
                  <ul className="text-xs">
                    <li>Tracked {row.tracked} · prospective {row.prospective} · retrospective {row.retrospective}</li>
                    <li>Eligible {row.eligible} · settled {row.settled} · void {row.void} · unsupported {row.unsupported} · pending {row.pending}</li>
                    <li>MatchForge agreement {rate(row.agrees, row.comparable)}</li>
                  </ul>
                </details>
              </td>
              <td><Link className="inline-flex min-h-11 items-center underline" href={`?${new URLSearchParams({ date: day, manage: row.source_code })}#manage-source`}>View source<span className="sr-only"> {row.name}</span></Link></td>
            </tr>;
          })}</tbody>
        </table>
      </div>}
    <p className="mf-muted text-sm">Hit rate counts wins among conclusively settled pre-kickoff predictions; it excludes retrospective picks, voids and unresolved outcomes. Agreement uses compatible comparisons only. Read <time dateTime={result.data.readAt}>{result.data.readAt}</time>.</p>
  </section>;
}

function cohortKey(row: Cohort) {
  return `${row.source_code}:${row.market}`;
}

function Trend({ rows, bucket }: { rows: Cohort[]; bucket: string }) {
  const recent = rows.slice(-8);
  if (!recent.some((row) => row.won + row.lost > 0)) return <span className="mf-muted">Not enough results</span>;
  return <details><summary className="cursor-pointer">
    <span className="inline-flex items-end gap-0.5 align-middle" aria-hidden="true">
      {recent.map((row) => {
        const settled = row.won + row.lost;
        return <span key={row.bucket} className="inline-block w-1.5 bg-[var(--primary)]" style={{ height: settled ? `${Math.max(2, Math.round((row.won / settled) * 20))}px` : "1px", opacity: settled ? 1 : 0.3 }} />;
      })}
    </span>
    <span className="ml-2">By {bucket}</span>
  </summary>
    <ul>{rows.map((row) => <li key={row.bucket} className="grid gap-1 text-sm">
      <span>{row.bucket} · {rate(row.won, row.won + row.lost)}</span>
      <span>{row.tracked} captured · {row.associated} associated · {row.settled} settled</span>
    </li>)}</ul>
  </details>;
}
