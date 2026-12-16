import type { ExternalAssociation, ExternalAssociationCandidate, ExternalPrediction } from "@/lib/contracts";

const REVIEW_LABELS: Record<string, string> = {
  MULTIPLE_CANDIDATES: "Multiple possible fixtures",
  COMPETITION_MISMATCH: "Competition mismatch",
  COMPETITION_UNCONFIRMED: "Competition unconfirmed",
  COMPETITION_SEASON_UNCONFIRMED: "Season unconfirmed",
  TEAM_CATEGORY_UNCONFIRMED: "Team category unconfirmed",
  DATE_OFFSET: "Date or kickoff mismatch",
  KICKOFF_MISMATCH: "Date or kickoff mismatch",
  RESCHEDULED_KICKOFF: "Date or kickoff mismatch",
  HOME_AWAY_REVERSED: "Home and away reversed",
  SOURCE_EVIDENCE_CONFLICT: "Source evidence conflicts",
};
const UNMATCHED_LABELS: Record<string, string> = {
  NO_FIXTURES_FOR_DATE: "No fixtures recorded for this date",
  SOURCE_CONTEXT_MISSING: "Source evidence unavailable",
  NOT_EVALUATED: "Awaiting fixture evaluation",
  REVIEWED_REJECTION: "Association rejected on review",
};
const EXPLANATIONS: Record<string, string> = {
  VERIFIED_PROVIDER_ID: "The source's fixture ID matches a verified provider mapping.",
  UNIQUE_SAME_DAY: "Teams, home/away order, competition and the source's day point to exactly one fixture.",
  UNIQUE_MIDNIGHT_ADJACENT: "One fixture fits; it kicks off within three hours of the source day's midnight.",
  UNIQUE_ADJACENT_DAY: "One fixture in the source's named competition fits; it kicks off on the neighbouring day.",
  UNIQUE_EXACT_KICKOFF: "The source's kickoff time and teams point to exactly one fixture.",
  UNIQUE_VERIFIED_TWIN: "One verified fixture fits; the other records are provisional copies at the same kickoff.",
  AUTO_MATCHED_SINGLE_RECOMMENDATION: "Revalidated the sole recommended fixture against canonical team, competition, season and occurrence evidence.",
  REVIEWED_ASSOCIATION: "An owner chose this fixture from the retained candidates.",
  REVIEWED_REJECTION: "An owner rejected the proposed fixture.",
  MULTIPLE_CANDIDATES: "More than one fixture fits the source's teams and date.",
  COMPETITION_MISMATCH: "The fixture's country, tier or cup/league type contradicts the source's competition.",
  COMPETITION_UNCONFIRMED: "The source names a different competition in MatchForge’s catalogue.",
  COMPETITION_SEASON_UNCONFIRMED: "The source names an edition that the fixture’s season data cannot confirm.",
  TEAM_CATEGORY_UNCONFIRMED: "The team names agree, but the source does not establish the fixture’s age group or team category.",
  DATE_OFFSET: "The teams play on a neighbouring day, outside the source's publication day.",
  KICKOFF_MISMATCH: "The source's kickoff time contradicts the fixture's kickoff.",
  RESCHEDULED_KICKOFF: "The fixture was moved from the source's day; the pick may refer to the original date.",
  HOME_AWAY_REVERSED: "The teams play, but with home and away reversed.",
  SOURCE_EVIDENCE_CONFLICT: "The source page gives conflicting fixture references.",
  CANONICAL_IDENTITY_UNRESOLVED: "The only candidate fixture has an unresolved identity.",
  WEAK_CORROBORATION: "The source gives no competition and a team name is abbreviated, so a person must confirm.",
  OPPONENT_UNCONFIRMED: "One team matches a fixture on the day; the other name is not recognised.",
  ONE_TEAM_ONLY: "Only one of the two teams appears near the source's date.",
  NO_CORRESPONDING_FIXTURE: "No fixture between these teams is recorded near the source's date.",
  NO_FIXTURES_FOR_DATE: "MatchForge has no fixtures recorded around the source's date yet.",
  SOURCE_CONTEXT_MISSING: "The source does not give usable team names.",
  NOT_EVALUATED: "Matching has not run for this pick yet.",
};

// Shared with the Resolution Center so both explain a pick the same way.
export function associationExplanation(reason: unknown): string | undefined {
  return typeof reason === "string" ? EXPLANATIONS[reason] : undefined;
}

export function associationLabel(association: ExternalAssociation): string {
  if (association.classification === "VERIFIED") return "Verified fixture";
  if (association.classification === "CONTEXTUAL_MATCH") {
    if (association.evaluation === "RETROSPECTIVE") return "Retrospectively associated";
    return association.basis === "REVIEW" ? "Reviewed association" : "Contextually matched";
  }
  if (association.classification === "NEEDS_REVIEW") return REVIEW_LABELS[association.reason] ?? "Awaiting fixture review";
  return UNMATCHED_LABELS[association.reason] ?? "No corresponding fixture found";
}

function readable(value: string): string {
  return value.toLowerCase().replaceAll("_", " ").replace(/^./, (character) => character.toUpperCase());
}

const UTC_TIME = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

export function associationTime(value: string): string {
  return `${UTC_TIME.format(new Date(value))} UTC`;
}

export function CandidateChecks({ candidate }: { candidate: ExternalAssociationCandidate }) {
  return <div>
    <p>{candidate.home_team} vs {candidate.away_team} · {candidate.competition} · {associationTime(candidate.kickoff_at)}</p>
    <p className="text-sm">
      Home {candidate.home_rule ? readable(candidate.home_rule) : "unconfirmed"} · Away {candidate.away_rule ? readable(candidate.away_rule) : "unconfirmed"}
      {candidate.orientation === "REVERSED" ? " · Home and away reversed" : ""}
      {candidate.category_unconfirmed ? " · Team category unconfirmed" : ""}
      {" · "}Competition {readable(candidate.competition_relation)}
      {candidate.season_relation ? ` · Season ${readable(candidate.season_relation)}` : ""}
      {" · "}{candidate.date_relation ? readable(candidate.date_relation) : "Date unconfirmed"}
      {" · "}{readable(candidate.resolution_status ?? candidate.identity_status)}
    </p>
  </div>;
}

export function associationRefresh(pending: boolean | undefined, basis: string | null): string {
  if (pending) return "Refresh queued";
  if (basis === "REVIEW") return "Owner review recorded";
  return "Rechecks when relevant evidence changes";
}

export function AssociationSummary({ item }: { item: ExternalPrediction }) {
  const association = item.association;
  if (!association) return item.match_status === "MATCHED" ? null : <p className="text-mf-muted">{readable(item.match_status)} fixture</p>;
  const linked = association.fixture_home_team && association.fixture_away_team;
  const reviewable = association.classification === "NEEDS_REVIEW" || association.classification === "UNMATCHED";
  return <details className="text-mf-muted">
    <summary className="cursor-pointer">{associationLabel(association)}</summary>
    <dl className="mt-1 grid max-w-md grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 whitespace-normal">
      <dt className="text-mf-outline">Source</dt><dd>{item.home_team} vs {item.away_team} · {item.competition && `${item.competition} · `}{item.prediction_date}</dd>
      {linked && <><dt className="text-mf-outline">MatchForge fixture</dt><dd>{association.fixture_home_team} vs {association.fixture_away_team}{association.fixture_competition ? ` · ${association.fixture_competition}` : ""}</dd></>}
      <dt className="text-mf-outline">How</dt><dd>{EXPLANATIONS[association.reason] ?? readable(association.reason)}{association.candidate_count > 1 ? ` ${association.candidate_count} candidate fixtures retained.` : ""}</dd>
      <dt className="text-mf-outline">Settlement</dt><dd>{association.settlement_eligible ? "Eligible" : association.settlement_blocker ? `Waiting: ${readable(association.settlement_blocker)}` : "Not eligible yet"}</dd>
      {association.evaluation && <><dt className="text-mf-outline">Accuracy</dt><dd>{association.evaluation === "PROSPECTIVE" ? "Counts as a pre-kickoff prediction" : "Retrospective only; excluded from prospective accuracy"}</dd></>}
      {association.policy_version && <><dt className="text-mf-outline">Policy</dt><dd className="break-all">{association.policy_version}</dd></>}
      {association.decided_at && <><dt className="text-mf-outline">Last evaluation</dt><dd>{associationTime(association.decided_at)}</dd></>}
      {reviewable && <>
        <dt className="text-mf-outline">Refresh</dt><dd>{associationRefresh(association.refresh_pending, association.basis)}</dd>
        {!!association.candidates?.length && <>
          <dt className="text-mf-outline">Candidate fixtures</dt>
          <dd><ul className="space-y-2">{association.candidates.map((candidate) => <li key={candidate.fixture_id}><CandidateChecks candidate={candidate} /></li>)}</ul></dd>
        </>}
        <dt className="text-mf-outline">Action</dt><dd>{association.classification === "NEEDS_REVIEW" ? "Owner review required." : "Owner review available."} See Admin › Resolution Center › External Predictions.</dd>
      </>}
    </dl>
  </details>;
}
