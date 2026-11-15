import Form from "next/form";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";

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

export function PerformanceFilters({ day, scope }: { day: string; scope: Scope }) {
  return <Form action="/admin/external-sources" prefetch={false} className="flex flex-wrap items-end gap-2">
    <input type="hidden" name="date" value={day} />
    <input type="hidden" name="view" value="performance" />
    {scope.source && <input type="hidden" name="source" value={scope.source} />}
    <label>Period<select name="period" defaultValue={scope.period}>
      <option value="day">Selected day</option><option value="7">Last 7 days</option>
      <option value="30">Last 30 days</option><option value="90">Last 90 days</option>
      <option value="custom">Custom range</option><option value="all">All available history</option>
    </select></label>
    <label>Custom start<input type="date" name="from" defaultValue={scope.from} /></label>
    <label>Custom end<input type="date" name="to" defaultValue={scope.to} /></label>
    <label>Market<select name="market" defaultValue={scope.market}>
      <option value="">All markets</option><option value="RESULT_1X2">1X2</option><option value="DOUBLE_CHANCE">Double chance</option>
      <option value="TOTAL_GOALS">Total goals</option><option value="BTTS">Both teams to score</option>
      <option value="UNMAPPED">Unsupported markets</option>
    </select></label>
    <label>Competition<input name="competition" defaultValue={scope.competition} maxLength={120} /></label>
    <button type="submit" className="mf-button">Apply filters</button>
  </Form>;
}

export function readPerformanceScope(query: Record<string, string | string[] | undefined>, day: string): Scope {
  const period = typeof query.period === "string" ? query.period : "30";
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

export async function SourcePerformance({ scope }: { scope: Scope }) {
  const result = await adminGet(`/v1/admin/external-sources/performance?${queryOf(scope)}`, performance);
  if (!result.ok) return <SectionFailure what="Prediction performance" failure={result.error} />;
  const summaries = result.data.cohorts.filter((row) => row.bucket === null);
  const history = Map.groupBy(result.data.cohorts.filter((row) => row.bucket !== null), cohortKey);
  return <section className="space-y-4" aria-labelledby="prediction-performance-heading">
    <h2 id="prediction-performance-heading">Prediction Performance</h2>
    <p className="mf-muted">Prediction date {scope.from || "earliest available"} to {scope.to || "latest available"}. Audit read <time dateTime={result.data.readAt}>{result.data.readAt}</time>.</p>
    <p className="mf-muted">Compare the same market and date range. Small samples can vary widely. Hit rate excludes retrospective picks, voids and unresolved outcomes. Agreement uses compatible comparisons only.</p>
    {!summaries.length ? <EmptyMessage title="No predictions match these filters" /> :
      <div className="overflow-x-auto" role="region" aria-label="Prediction performance comparison" tabIndex={0}>
        <table className="w-full min-w-max text-sm">
          <thead><tr>{["Source", "Market", "Tracked", "Prospective", "Retrospective", "Associated", "Settlement eligible", "Settled", "Void", "Unsupported", "Pending", "Hit rate", "Agreement", "Trend"].map((label) => <th key={label} scope="col">{label}</th>)}</tr></thead>
          <tbody>{summaries.map((row) => <tr key={cohortKey(row)}>
            <th scope="row">{row.name}</th><td>{row.market.replaceAll("_", " ")}</td><td>{row.tracked}</td>
            <td>{row.prospective}</td><td>{row.retrospective}</td><td>{rate(row.associated, row.tracked)}</td>
            <td>{row.eligible}</td><td>{row.settled}</td><td>{row.void}</td><td>{row.unsupported}</td><td>{row.pending}</td>
            <td>{rate(row.won, row.won + row.lost)}</td><td>{rate(row.agrees, row.comparable)}</td>
            <td><Trend rows={history.get(cohortKey(row)) ?? []} bucket={result.data.bucket} /></td>
          </tr>)}</tbody>
        </table>
      </div>}
  </section>;
}

function cohortKey(row: Cohort) {
  return `${row.source_code}:${row.market}`;
}

function Trend({ rows, bucket }: { rows: Cohort[]; bucket: string }) {
  return <details><summary className="cursor-pointer">By {bucket}</summary>
    <ul>{rows.map((row) => <li key={row.bucket} className="grid gap-1 text-sm">
      <span>{row.bucket} · {rate(row.won, row.won + row.lost)}</span>
      {row.won + row.lost > 0 && <meter aria-label={`Prospective hit rate for ${row.bucket}`} max={row.won + row.lost} value={row.won} />}
      <span>{row.tracked} captured · {row.associated} associated · {row.settled} settled</span>
    </li>)}</ul>
  </details>;
}
