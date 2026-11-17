import { cache } from "react";
import Link from "next/link";
import { EmptyMessage, SectionFailure } from "@/components/resolution/section-state";
import { BulkApprove, CorrectType, DisableButton, FindTeam, LinkButtons, ReviewButtons } from "@/components/rivalries/rivalry-actions";
import { RunRivalryMaintenance } from "@/components/rivalries/run-maintenance";
import { ContractError } from "@/lib/admin-errors";
import { adminGet } from "@/lib/admin-server";
import { parseAdminRivalryPage, parseRivalryLinkQueue, parseRivalryOverview, type AdminRivalry, type Pagination, type RivalryRun } from "@/lib/contracts";

// Server-rendered Admin queues for the rivalry registry. Each row says what
// happened, why a person is needed and offers the one action that resolves it.

const basePath = "/admin/rivalries";
const when = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "Africa/Lagos" });

function contract<T>(parse: (value: unknown) => T) {
  return (value: unknown) => {
    try { return parse(value); }
    catch (error) { throw new ContractError(error instanceof Error ? error.message : "Unexpected rivalry response"); }
  };
}

export type RivalryView = "review" | "links" | "verified" | "status";
export const RIVALRY_VIEWS: { view: RivalryView; label: string }[] = [
  { view: "review", label: "Needs review" },
  { view: "links", label: "Missing team links" },
  { view: "verified", label: "Verified rivalries" },
  { view: "status", label: "Automation status" },
];

const readRivalryOverview = cache(() => adminGet("/v1/admin/rivalry-overview", contract(parseRivalryOverview)));

export async function RivalryTabs({ current }: { current: RivalryView }) {
  const result = await readRivalryOverview();
  const counts: Partial<Record<RivalryView, number>> = result.ok
    ? { review: result.data.needs_review, links: result.data.missing_team_links, verified: result.data.verified } : {};
  return <nav className="resolution-nav" aria-label="Rivalry sections">
    {RIVALRY_VIEWS.map((item) => <Link key={item.view} prefetch={false} href={`${basePath}?view=${item.view}`} aria-current={current === item.view ? "page" : undefined}>
      {item.label}{counts[item.view] !== undefined && <span className="ml-1 tabular-nums">({counts[item.view]})</span>}
    </Link>)}
  </nav>;
}

function Pages({ pagination, href }: { pagination: Pagination; href: (page: number) => string }) {
  if (pagination.total_pages <= 1) return null;
  return <nav className="flex items-center gap-3" aria-label="Pages">
    {pagination.page > 1 && <Link prefetch={false} className="mf-button" href={href(pagination.page - 1)}>Previous</Link>}
    <span>Page {pagination.page} of {pagination.total_pages}</span>
    {pagination.page < pagination.total_pages && <Link prefetch={false} className="mf-button" href={href(pagination.page + 1)}>Next</Link>}
  </nav>;
}

function clubs(item: AdminRivalry) {
  return item.clubs.map((club) => `${club.name}${club.bound_teams === 0 ? " (no team linked yet)" : ""}`).join(" v ");
}

const cited = (item: AdminRivalry) => item.dedicated_source;

function reviewReason(item: AdminRivalry) {
  if (item.dedicated_source) return "A dedicated source is on file. Approve if it describes this rivalry.";
  return item.review_hint ?? "Waiting for the weekly source check, which verifies it automatically if a dedicated article exists.";
}

export async function ReviewQueue({ page, search }: { page: string; search: string }) {
  const query = new URLSearchParams({ status: "CANDIDATE", page, ...(search ? { q: search } : {}) });
  const result = await adminGet(`/v1/admin/rivalries?${query}`, contract(parseAdminRivalryPage));
  if (!result.ok) return <SectionFailure what="Rivalries needing review" failure={result.error} />;
  const { rivalries, pagination } = result.data;
  if (rivalries.length === 0) return <EmptyMessage title={search ? "No candidates match" : "Nothing needs review"} detail={search ? undefined : "Every candidate has been verified automatically or decided."} />;
  return <section className="space-y-3" aria-labelledby="review-heading">
    <h2 id="review-heading">Needs review</h2>
    <p className="mf-muted">Candidates are hidden from users. Weekly maintenance verifies those with a dedicated Wikipedia article; the rest need your decision.</p>
    <BulkApprove ids={rivalries.filter(cited).map((item) => item.id)} />
    <ul className="space-y-3">{rivalries.map((item) => <li key={item.id} className="mf-notice">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <strong>{item.name}</strong>
          <p>{clubs(item)} · {item.kind === "DERBY" ? "Derby" : "Rivalry"}</p>
          <p className="mf-muted">{reviewReason(item)}</p>
          <Link prefetch={false} className="underline" href={`${basePath}?view=review&rivalry=${item.id}`}>Evidence and history</Link>
        </div>
        <ReviewButtons id={item.id} name={item.name} />
      </div>
    </li>)}</ul>
    <Pages pagination={pagination} href={(number) => `${basePath}?${new URLSearchParams({ view: "review", page: String(number), ...(search ? { q: search } : {}) })}`} />
  </section>;
}

export async function LinkQueue({ page }: { page: string }) {
  const result = await adminGet(`/v1/admin/rivalry-links?${new URLSearchParams({ page })}`, contract(parseRivalryLinkQueue));
  if (!result.ok) return <SectionFailure what="Missing team links" failure={result.error} />;
  const { clubs: rows, pagination } = result.data;
  if (rows.length === 0) return <EmptyMessage title="Every verified rivalry has its teams" detail="Fixtures between these clubs are labelled automatically." />;
  return <section className="space-y-3" aria-labelledby="links-heading">
    <h2 id="links-heading">Missing team links</h2>
    <p className="mf-muted">These clubs are in a verified rivalry but no MatchForge team is linked, so their fixtures are not labelled. Maintenance links them automatically once a name match is confirmed by a recorded meeting.</p>
    <ul className="space-y-3">{rows.map((club) => <li key={club.club_key} className="mf-notice">
      <strong>{club.name} · {club.country}</strong>
      <p className="mf-muted">Needed for {club.rivalries.join(", ")}.</p>
      {club.suggestions.length === 0
        ? <><p>No likely team found in MatchForge. It links automatically once this club&apos;s matches are synced, or find it below.</p><FindTeam clubKey={club.club_key} clubName={club.name} /></>
        : <ul className="space-y-2">{club.suggestions.map((suggestion) => <li key={suggestion.team_id} className="flex flex-wrap items-center justify-between gap-3">
          <span><b>{suggestion.team_name}</b> · {suggestion.country ?? "country unknown"}<br /><span className="mf-muted">{suggestion.explanation}</span></span>
          <LinkButtons clubKey={club.club_key} teamId={suggestion.team_id} teamName={suggestion.team_name} clubName={club.name} />
        </li>)}</ul>}
    </li>)}</ul>
    <Pages pagination={pagination} href={(number) => `${basePath}?view=links&page=${number}`} />
  </section>;
}

export async function VerifiedList({ page, search }: { page: string; search: string }) {
  const query = new URLSearchParams({ status: "VERIFIED", page, ...(search ? { q: search } : {}) });
  const result = await adminGet(`/v1/admin/rivalries?${query}`, contract(parseAdminRivalryPage));
  if (!result.ok) return <SectionFailure what="Verified rivalries" failure={result.error} />;
  const { rivalries, pagination } = result.data;
  return <section className="space-y-3" aria-labelledby="verified-heading">
    <h2 id="verified-heading">Verified rivalries</h2>
    <form action={basePath} className="flex flex-wrap items-end gap-2">
      <input type="hidden" name="view" value="verified" />
      <label className="grid gap-1">Search<input name="q" defaultValue={search} maxLength={120} placeholder="Rivalry, club or country" className="min-h-11 rounded-sm border border-[var(--line)] bg-[var(--low)] px-2" /></label>
      <button className="mf-button" type="submit">Search</button>
    </form>
    {rivalries.length === 0 ? <EmptyMessage title="No verified rivalries match" /> : <ul className="space-y-2">{rivalries.map((item) => <li key={item.id} className="mf-notice">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span><strong>{item.name}</strong> · {clubs(item)}<br />
          <Link prefetch={false} className="underline" href={`${basePath}?view=verified&rivalry=${item.id}`}>Evidence and history</Link></span>
        <span className="flex flex-wrap items-center gap-2"><CorrectType id={item.id} current={item.types[0]} /><DisableButton id={item.id} name={item.name} /></span>
      </div>
    </li>)}</ul>}
    <Pages pagination={pagination} href={(number) => `${basePath}?${new URLSearchParams({ view: "verified", page: String(number), ...(search ? { q: search } : {}) })}`} />
  </section>;
}

function RunLine({ label, run, describe }: { label: string; run: RivalryRun | null; describe: (run: RivalryRun) => string }) {
  return <div><dt className="font-semibold">{label}</dt>
    <dd>{run ? <>{describe(run)} · <time dateTime={run.at}>{when.format(new Date(run.at))}</time></> : "Has not run yet"}</dd></div>;
}

const plural = (count: unknown, word: string) => `${typeof count === "number" ? count : Array.isArray(count) ? count.length : 0} ${word}`;

export async function AutomationStatus() {
  const result = await readRivalryOverview();
  if (!result.ok) return <SectionFailure what="Automation status" failure={result.error} />;
  const overview = result.data;
  return <section className="space-y-3" aria-labelledby="status-heading">
    <h2 id="status-heading">Automation status</h2>
    <dl className="grid gap-3 sm:grid-cols-2">
      <div><dt className="font-semibold">Upcoming fixtures labelled</dt><dd className="text-xl tabular-nums">{overview.labelled_upcoming_fixtures}</dd></div>
      <div><dt className="font-semibold">Disabled or rejected</dt><dd className="text-xl tabular-nums">{overview.disabled + overview.rejected}</dd></div>
      <RunLine label="Daily maintenance" run={overview.maintenance} describe={(run) => run.status.toLowerCase()} />
      <RunLine label="Weekly discovery" run={overview.discovery} describe={(run) => `${run.status === "COMPLETED" ? "completed" : "failed, retried next run"}: ${plural(run.detail.inserted, "new candidates")}, ${plural(run.detail.verified, "verified automatically")}`} />
      <RunLine label="Forecast-error study" run={overview.study} describe={(run) => `${run.status === "INSUFFICIENT_EVIDENCE" ? "not enough evidence yet" : run.status.toLowerCase().replaceAll("_", " ")} (${plural(run.detail.rivalry_fixtures, "qualifying rivalry fixtures")} of 300 needed)`} />
    </dl>
    <p className="mf-muted">Labels are display-only and never change forecasts. A rivalry badge is not a prediction-risk warning; that would need the study above to show evidence first.</p>
    <RunRivalryMaintenance />
  </section>;
}
