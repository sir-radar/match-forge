// Client contract for owner Mark as Duplicate (V3 F10/F11). The browser calls
// the same-origin Admin bridge; the API verifies the owner on every write and the
// Resolution Center worker owns every identity rule.

export type DuplicateListing = {
  fixture_id: string; kickoff_at: string; status: string; score: [number, number] | null;
  identity_status: string; round: string | null;
  competition: { id: string; name: string; country: string | null };
  home: { id: string; name: string }; away: { id: string; name: string };
  served: boolean; resolution_status: string | null; representative_fixture_id: string | null;
  providers: string[]; has_forecasts: boolean;
};

export type DuplicateMember = {
  fixture_id: string; competition: string; kickoff_at: string; home: string; away: string;
  home_team_id: string; away_team_id: string; status: string; score: [number, number] | null;
  identity_status: string; providers: string[]; mappings: { provider: string; provider_match_id: string }[];
  forecasts: number; external_prediction_ids: string[]; has_history: boolean; served: boolean;
  resolution_status: string | null; representative_fixture_id: string | null; round: string | null;
};

export type AliasPlanEntry = { fixture_id: string; side: "home" | "away"; name: string; team_id: string; source_team_id: string; refusal?: string };

// The kickoff the surviving fixture will show, chosen from provider evidence with
// Soccerway as the primary authority; INCONCLUSIVE keeps the survivor's kickoff.
export type KickoffEvidence = {
  fixture_id: string; provider: string; native: string; kickoff_at: string; status: string | null;
  observed_at: string | null; source: "OBSERVATION" | "FIXTURE_ROW"; assessment: string;
};
export type KickoffDecision = {
  status: "ACCEPTED" | "CONFIRMED" | "INCONCLUSIVE"; authority: string;
  survivor_kickoff_at: string; recommended_kickoff_at: string | null; supported_by: string[];
  differs: boolean; evidence: KickoffEvidence[];
};
export type KickoffCorrection = {
  status: "APPLIED" | "UNRESOLVED"; prior_kickoff_at: string; kickoff_at: string | null; authority: string;
};

export type DuplicateAssessment = {
  case_key: string; fixture_ids: string[]; status: "QUALIFIED" | "BLOCKED" | "ALREADY_RESOLVED";
  recommended_survivor_id: string; recommendation_reasons?: string[]; survivor_id: string; preferred_survivor_id: string | null;
  blockers: string[]; warnings: string[]; members: DuplicateMember[]; evidence_version: string;
  // Fixtures the backend added because they are tied to the selection.
  added_fixtures?: { fixture_id: string; reason: string }[];
  kickoff_proof?: string[]; aliases?: AliasPlanEntry[]; alias_candidates?: AliasPlanEntry[];
  unexamined_fixture_ids?: string[]; kickoff?: KickoffDecision; nearby_meetings?: string[];
};

export type DuplicateOutcome = {
  status: "CONSOLIDATED" | "BLOCKED" | "ALREADY_RESOLVED" | "REVERSED" | "QUEUED";
  operation_state?: string; run_id?: string; blocking_reason?: string; retryable?: boolean;
  survivor_id?: string;
  hidden_fixture_ids?: string[]; blockers?: string[]; replayed?: boolean;
  preserved?: { forecasts: number; external_predictions: number; provider_mappings: number };
  aliases?: { team_id: string; alias_of: string; name: string }[];
  finals?: { served_fixture_id: string; applied: boolean; refusal: string | null }[];
  verification?: { status: string; failures: string[] };
  added_fixtures?: { fixture_id: string; reason: string }[];
  alias_candidates?: AliasPlanEntry[];
  cleanup?: { fixture_id: string; status: string; rule?: string; retention?: string }[];
  reopened_cleanup?: string[]; kickoff_correction?: KickoffCorrection | null;
  restored_kickoff?: { restored_kickoff_at: string | null } | null;
};

export type DuplicateSubmission = DuplicateOutcome & {
  request_id: string; case_key: string; action: string; reason: string; recorded_at: string;
  reverses_request_id: string | null; fixtures: Record<string, { served: boolean; resolution_status: string | null }>;
};

export class DuplicateRequestError extends Error {
  constructor(message: string, readonly code?: string, readonly status?: number) { super(message); }
}

const BASE = "/admin/api/fixture-duplicates";

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${BASE}/${path}`, { cache: "no-store", ...init, headers: { "Content-Type": "application/json", ...init?.headers } });
  } catch {
    throw new DuplicateRequestError("The local API could not be reached. Check that it is running.", "network");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new DuplicateRequestError(typeof body.error === "string" ? body.error : "The request failed. Try again.", body.code, response.status);
  return body as T;
}

export function searchDuplicateCandidates(query: { q?: string; competition?: string; from?: string; to?: string }, signal?: AbortSignal) {
  const params = new URLSearchParams(Object.entries(query).filter(([, value]) => value));
  return call<{ items: DuplicateListing[]; truncated: boolean }>(`search?${params}`, { signal });
}

export function previewDuplicates(fixtureIds: string[], preferred: string | null) {
  return call<DuplicateAssessment>("preview", { method: "POST", body: JSON.stringify({ fixture_ids: fixtureIds, ...(preferred ? { preferred_fixture_id: preferred } : {}) }) });
}

export function submitDuplicates(assessment: DuplicateAssessment, preferred: string | null, reason: string, requestId: string) {
  return call<DuplicateOutcome>("submit", { method: "POST", body: JSON.stringify({
    fixture_ids: assessment.fixture_ids, ...(preferred ? { preferred_fixture_id: preferred } : {}), reason,
    evidence_version: assessment.evidence_version, request_id: requestId, confirm_same_occurrence: true,
  }) });
}

export function reverseDuplicates(submissionRequestId: string, reason: string, requestId: string) {
  return call<DuplicateOutcome>("reverse", { method: "POST", body: JSON.stringify({ submission_request_id: submissionRequestId, reason, request_id: requestId }) });
}

export function duplicateSubmissions(filter: { request_id?: string; fixture_id?: string } = {}, signal?: AbortSignal) {
  const params = new URLSearchParams(Object.entries(filter).filter(([, value]) => value));
  return call<{ items: DuplicateSubmission[] }>(`submissions?${params}`, { signal });
}

export async function getDuplicateSyncRun(runId: string, signal?: AbortSignal): Promise<{ status: string; error_message?: string | null; blocking_reason?: string | null }> {
  const response = await fetch(`/admin/api/sync-runs/${encodeURIComponent(runId)}`, { cache: "no-store", signal });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new DuplicateRequestError(typeof body.error === "string" ? body.error : "Could not check merge operation status.", body.code, response.status);
  return body as { status: string; error_message?: string | null; blocking_reason?: string | null };
}

// Plain-language explanations of the server's stable reason codes.
const REASONS: Record<string, string> = {
  SCORE_CONFLICT: "The fixtures have different final scores, so they are different matches.",
  REVERSED_PAIRING_IS_ANOTHER_MEETING: "Home and away are swapped: that is the other meeting between these teams.",
  KICKOFFS_MORE_THAN_150_DAYS_APART: "The kickoffs are more than 150 days apart and no provider shows this match moving between them, so these are separate meetings.",
  OCCURRENCE_UNPROVEN: "No occurrence evidence ties these fixtures to one match yet: the same kickoff with the same or corroborated teams, the same numbered round, a provider showing the match moved, one shared team on the same day with a similarly named opponent, or the same teams of one competition and season within 36 hours with no other meeting of the pairing nearby.",
  TEAM_IDENTITY_UNPROVEN: "The fixtures share a day and one team; the other side's two team records are not yet proven to be one club. Scheduled team identity reconciliation rechecks them when new match evidence arrives.",
  SHARED_TEAM_SAME_DAY: "One team plays one match a day in this competition, and the other side's names match.",
  SHARED_TEAM_SAME_SLOT: "Same competition, exact kickoff, and one shared team with a matching opponent name.",
  CROSS_KICKOFF_OCCURRENCE: "Same teams, competition and season listed within 36 hours, and no other meeting of the pairing nearby: one match listed at different times.",
  SAME_TEAMS_NEAR_KICKOFF: "Same teams as a selected fixture, listed within 36 hours of it.",
  CORRECTED_KICKOFF_COLLIDES: "A team already has another fixture at the recommended kickoff. Add that fixture or review the schedule first.",
  PROVIDER_LISTS_BOTH_COPIES: "One provider lists both fixtures under separate IDs. Confirm it duplicated its own listing.",
  SOCCERWAY: "Soccerway, the primary schedule authority",
  UNCONTESTED: "every provider agrees",
  PROVIDER_CONSENSUS: "most providers agree",
  OFFICIAL_SCHEDULE: "an official schedule correction",
  GOVERNED_CORRECTION: "an earlier governed kickoff correction",
  CONFLICTING_EVIDENCE: "providers disagree and no authority settles it",
  NO_QUALIFIED_EVIDENCE: "no provider gives a usable kickoff",
  OUTDATED_SCHEDULE: "outdated schedule",
  TIMEZONE_DISCREPANCY: "time-zone offset",
  PLACEHOLDER_TIME: "placeholder time (date only)",
  SLOT_NOT_PLAYED: "postponed or cancelled slot",
  INCORRECT_PROVIDER_OBSERVATION: "provider error",
  PROVIDER_CONTRADICTS_ITSELF: "provider lists conflicting times",
  SUPPORTS: "supports",
  CLUSTER_EXCEEDS_LIMIT: "More fixtures are tied to this match than one decision can examine. They stay visible; merge this group, then report the rest.",
  SAME_ROUND: "The fixtures share a numbered round of one competition.",
  KICKOFF_DIFFERENCE_UNPROVEN: "The kickoffs are more than 60 days apart and no provider shows the match moving. Wait for the provider to confirm the new date.",
  ANOTHER_MEETING_BETWEEN_KICKOFFS: "The same teams have another listed meeting between these kickoffs, so they are separate meetings.",
  DIFFERENT_SEASONS: "The fixtures belong to different seasons, so forecasts and results cannot follow the merge.",
  DIFFERENT_COMPETITION_ROOTS: "The fixtures are filed under different competitions. They can be joined only when both teams match on the same day, or one team matches at the same exact kickoff and the other team's names agree.",
  RESULT_ONLY_ON_SPLIT_TEAM_COPY: "Only a copy with unconfirmed team records has the final result. Team reconciliation must link the teams first.",
  EXTERNAL_PREDICTIONS_NEED_VERIFIED_SURVIVOR: "External predictions follow only a verified survivor. Choose the verified fixture.",
  FORECASTS_NEED_VERIFIED_SURVIVOR: "A verified fixture's forecasts follow only a verified survivor. Choose the verified fixture.",
  SAME_TEAMS_AND_KICKOFF: "Same teams and kickoff as a selected fixture.",
  SERVES_SELECTED_FIXTURE: "Already serves a selected fixture.",
  SAME_EVENT_CLUSTER: "Linked to the selection by the same-event rule.",
  PROVIDER_MOVED_THE_MATCH: "A provider listed the match at the other kickoff before moving it.",
  RESCHEDULE_RULE: "The reschedule rule pairs the copies.",
  NAME_BELONGS_TO_ANOTHER_TEAM: "That name already belongs to another team, so it was not stored.",
  ROUND_CONFLICT: "The fixtures belong to different rounds.",
  SEASON_CONFLICT: "The fixtures belong to different seasons.",
  ANCHOR_COMPETITION_UNRESOLVED: "A fixture's competition copy is not yet redirected to its main competition.",
  TEAM_CATEGORY_MARKERS_DISAGREE: "Women's, youth or reserve markers differ between the teams.",
  DIFFERING_TEAMS_HAVE_MET: "The two team records have played each other, so they are different clubs.",
  DIFFERING_TEAMS_PLAY_APART: "The two team records play different schedules, so they are different clubs.",
  ONE_PROVIDER_LISTS_BOTH_TEAMS: "One provider lists both team records as separate clubs. Team reconciliation must decide first.",
  PROVIDER_LISTS_SEPARATE_MATCHES: "One provider lists these as separate matches.",
  TEAM_PLAYS_ANOTHER_FIXTURE_AT_KICKOFF: "A team has another fixture at the same kickoff. Add that fixture to the selection if it is the same match.",
  ALREADY_SERVED_BY_FIXTURE_OUTSIDE_SELECTION: "A fixture is already merged into another fixture. Add that fixture to the selection.",
  SURVIVOR_CANNOT_BE_SERVED: "The chosen survivor has no provider mapping and cannot be shown.",
  SURVIVOR_LACKS_FINAL_RESULT: "The chosen survivor has no final result while another fixture does. Keep the recommended survivor.",
  SURVIVOR_LACKS_HISTORY: "The chosen survivor has no qualified history while another fixture does.",
  SURVIVOR_NOT_VERIFIED: "The chosen survivor is provisional while another fixture is verified.",
  DIFFERENT_KICKOFFS: "Kickoffs differ; the surviving fixture takes the recommended kickoff, or keeps its own when the evidence is inconclusive.",
  DIFFERENT_COMPETITIONS: "Competitions differ; the survivor's competition is kept.",
  SPLIT_TEAM_IDENTITY: "A team appears under two records. Names are stored as aliases only when the team schedules confirm they are one club.",
  DATE_ONLY_KICKOFF: "A fixture has only a kickoff date, not a time.",
  UNSETTLED_FIXTURE_STATUS: "A fixture is postponed, cancelled or abandoned.",
  EXISTING_QUARANTINE: "A fixture is in an identity quarantine; this decision replaces it.",
  PREVIOUSLY_REVERSED_DECISION: "An earlier automatic decision for a fixture was reversed.",
  NO_VERIFIED_MEMBER: "No fixture has a verified identity.",
  VERIFIED_IDENTITY: "verified identity",
  SOCCERWAY_AUTHORITY: "Soccerway (primary mapping authority)",
  FINAL_RESULT: "verified final score",
  EXISTING_HISTORY: "existing match history",
  HOLDS_PREDICTIONS: "existing forecasts or external predictions",
  MORE_PROVIDER_MAPPINGS: "more valid provider mappings",
  COMPLETE_ROUND: "complete round metadata",
  EXISTING_CANONICAL_SURVIVOR: "existing canonical survivor",
  CANONICAL_STABILITY: "canonical identity stability",
};

export function explainReason(code: string): string {
  const [key, reference] = code.split(":", 2);
  const text = REASONS[key] ?? key.replaceAll("_", " ").toLowerCase();
  return reference ? `${text} (${reference})` : text;
}
