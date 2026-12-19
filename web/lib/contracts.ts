type Availability = {
  fixtures: boolean;
  results: boolean;
  standings: boolean;
  h2h: boolean;
  forecast: boolean;
  xg: boolean;
  team_stats: boolean;
};

export type Competition = {
  id: string;
  name: string;
  country: string;
  continent: string;
  division: number | null;
  type: "LEAGUE" | "CUP" | "UNKNOWN";
  season: string;
  availability: Availability;
  availability_status: string;
  sources: Record<string, string[]>;
};

export type TeamStanding = {
  position: number;
  label: string;
  scope: "LEAGUE" | "LEAGUE_PHASE" | "GROUP";
  group?: string;
};

export type Team = {
  id: string;
  name: string;
  crest_url: string | null;
  standing?: TeamStanding | null;
};

type ForecastSummary = {
  id: string;
  expected_home_goals: number;
  expected_away_goals: number;
  probabilities: Record<string, number>;
};

const fixtureStatuses = ["SCHEDULED", "LIVE", "HALF_TIME", "FINISHED", "POSTPONED", "CANCELLED", "ABANDONED", "SUSPENDED", "INTERRUPTED", "AWARDED"] as const;

export type Fixture = {
  id: string;
  kickoff_at: string;
  status: (typeof fixtureStatuses)[number];
  home: Team;
  away: Team;
  home_score: number | null;
  away_score: number | null;
  result_score_basis?: string | null;
  venue: string | null;
  round: string | null;
  forecast_availability: string;
  forecast: ForecastSummary | null;
  provider: string | null;
  provider_status: string | null;
  match_minute: number | null;
  added_time: number | null;
  period: string | null;
  last_successful_update: string | null;
  freshness?: "UNKNOWN" | "FRESH" | "STALE";
  stale: boolean;
  lifecycle_state: FixtureLifecycle;
  recovery_blocker?: RecoveryBlocker;
  score_availability?: ScoreAvailability;
  goal_scorers: LiveEvent[];
  rivalry: FixtureRivalry | null;
  high_probability_markets?: FixtureHighProbabilitySummary | null;
  goal_scoring_outlook?: FixtureGoalScoringOutlook | null;
  /** Committed event version; 0 from builds or fixtures without one. */
  version: number;
  /** Freshness deadline of the served live observation; null is unknown. */
  stale_after: string | null;
  /** Why an unconsolidated record is listed; absent for ordinary served fixtures. */
  visibility?: FixtureVisibility;
};

const rivalryKinds = ["DERBY", "RIVALRY"] as const;
const rivalryTypes = ["SAME_CITY", "REGIONAL", "HISTORIC", "CULTURAL_OR_POLITICAL", "INSTITUTIONAL"] as const;

export type HighProbabilityMarketOutcome = "WON" | "LOST" | "VOID" | "PENDING";

type FixtureHighProbabilityOutcomeSummary = {
  status: "SETTLED";
  won_count: number;
  eligible_count: number;
  void_count: number;
  pending_count?: number;
};

type HighProbabilitySettlementFailedFixture = {
  fixture_id: string;
  label: string;
  reason: string;
};

type HighProbabilitySettlementSummary = {
  enqueued: number;
  fixtures_scanned: number;
  fixtures_settled: number;
  fixtures_pending: number;
  fixtures_failed: number;
  predictions_settled: number;
  predictions_won: number;
  predictions_lost: number;
  predictions_void: number;
  predictions_pending: number;
  failed_fixtures?: HighProbabilitySettlementFailedFixture[];
};

export type HighProbabilitySettlementRun = {
  run_id: string;
  status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
  date?: string;
  joined?: boolean;
  requested_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  summary?: HighProbabilitySettlementSummary | null;
  error?: string | null;
};

export type FixtureHighProbabilitySummary = {
  qualifying_count: number;
  policy_version: number;
  outcome?: FixtureHighProbabilityOutcomeSummary | null;
};

export type GoalScoringOutlookDirection = "OVER_2_5" | "UNDER_2_5" | "NEUTRAL";

export type FixtureGoalScoringOutlook = {
  direction: GoalScoringOutlookDirection;
  threshold_goals: number;
  confidence_threshold: number;
  over_2_5_probability?: number | null;
  under_2_5_probability?: number | null;
  over_3_5_probability?: number | null;
  under_3_5_probability?: number | null;
  expected_total_goals?: number | null;
  forecast_id?: string;
  unavailable_reason?: string;
};

type BookmakerOddsInfo = {
  bookmaker: string;
  decimal_odds: number;
};

type QualifyingMarketEntry = {
  market_id: string;
  market_name: string;
  category: string;
  selection_key: string;
  selection_label: string;
  probability: number;
  probability_pct: number;
  threshold_pct: number;
  threshold_source: string;
  model_id: string;
  model_version: string;
  forecast_id: string;
  predicted_at: string;
  freshness: string;
  bookmaker_odds: BookmakerOddsInfo | null;
  outcome?: HighProbabilityMarketOutcome | null;
};

export type FixtureHighProbabilityMarkets = {
  fixture_id: string;
  qualifying_count: number;
  global_default_threshold_pct: number;
  policy_version: number;
  evaluated_at: string;
  outcome?: FixtureHighProbabilityOutcomeSummary | null;
  markets: QualifyingMarketEntry[];
};

type GlobalThresholdSetting = {
  default_threshold_pct: number;
  min_recommended_odds: number;
  version: number;
  updated_at: string;
  updated_by: string;
  change_reason?: string | null;
};

export type MarketThresholdItem = {
  market_id: string;
  display_name: string;
  category: string;
  aliases: string[];
  prediction_enabled: boolean;
  support_status: string;
  external_normalization_supported: boolean;
  settlement_supported: boolean;
  producing_models: string[];
  deprecated: boolean;
  inconsistencies: string[];
  effective_threshold_pct: number;
  override_threshold_pct: number | null;
  is_overridden: boolean;
  override_version: number;
  threshold_updated_at: string | null;
  threshold_updated_by: string | null;
  change_reason?: string | null;
};

export type MarketThresholdAuditEvent = {
  event_id: string;
  scope: string;
  market_id?: string | null;
  market_name?: string | null;
  action: string;
  previous_threshold_pct: number | null;
  new_threshold_pct: number | null;
  previous_effective_pct: number;
  new_effective_pct: number;
  actor_id: string;
  change_reason?: string | null;
  restored_from_event_id?: string | null;
  affected_markets_count: number;
  created_at: string;
};

export type MarketThresholdsView = {
  global: GlobalThresholdSetting;
  markets: MarketThresholdItem[];
  history: MarketThresholdAuditEvent[];
};

/** Display-only registry membership. Never a forecast input or an unpredictability claim. */
export type FixtureRivalry = {
  id: string;
  name: string;
  kind: (typeof rivalryKinds)[number];
  types: (typeof rivalryTypes)[number][];
  summary: string;
};

const fixtureLifecycles = ["UPCOMING", "LIVE", "AWAITING_RESULT", "RECOVERY_IN_PROGRESS", "RECOVERY_BLOCKED", "FINISHED", "NOT_PLAYED"] as const;
export type FixtureLifecycle = (typeof fixtureLifecycles)[number];
const recoveryBlockers = ["IDENTITY_BLOCKED", "SOURCE_UNAVAILABLE", "CONFLICTING_EVIDENCE", "PROVIDER_RESTRICTED", "EVIDENCE_UNQUALIFIED", "RESULT_UNAVAILABLE"] as const;
type RecoveryBlocker = (typeof recoveryBlockers)[number];

export type FixtureGroup = { competition: Competition; fixtures: Fixture[] };

type LiveEvent = {
  id: string;
  type: string;
  team_id: string | null;
  team_side: "HOME" | "AWAY" | null;
  player_id: string | null;
  player_name: string | null;
  minute: number | null;
  added_time: number | null;
  period: string | null;
  own_goal: boolean;
  penalty: boolean;
  disallowed: boolean;
  provider: string;
};

type LiveStatistic = {
  metric: string;
  label: string;
  period: string;
  home: number | null;
  away: number | null;
  unit: string;
  original_field: string;
  available: boolean;
};

type LiveSource = { source_updated_at?: string | null; ordering_basis?: "UNKNOWN" | "MATCH_CLOCK" | "PROVIDER_TIMESTAMP"; freshness?: "UNKNOWN" | "FRESH" | "STALE"; provider: string; provider_match_id: string; observed_at: string; last_fetched_at: string; stale: boolean };

export type LiveMatch = {
  score_conflict?: boolean;
  fixture_id: string;
  status: Fixture["status"];
  home: Team;
  away: Team;
  home_score: number | null;
  away_score: number | null;
  match_minute: number | null;
  added_time: number | null;
  period: string | null;
  events: LiveEvent[];
  statistics: LiveStatistic[];
  score_source: LiveSource | null;
  event_source: LiveSource | null;
  statistics_source: LiveSource | null;
  availability: Record<string, boolean>;
  partial: boolean;
  resource_identity_conflict?: boolean;
};

export type Forecast = ForecastSummary & {
  fixture_id: string;
  model_label: string;
  model_algorithm_version: string;
  created_at: string;
  football_cutoff: string;
  knowledge_cutoff: string;
  knowledge_mode: string;
  publication_mode: string;
  score_matrix_version: "legacy-compact-index-v1" | "compact-buckets-v2";
  score_matrix: ScoreCell[];
};

export type ScoreCell = {
  home_goals: number;
  away_goals: number;
  probability: number;
  home_label: string;
  away_label: string;
  home_bucket_kind: "EXACT" | "AT_LEAST";
  away_bucket_kind: "EXACT" | "AT_LEAST";
};

export type FormMatch = {
  kickoff_at: string;
  opponent: string;
  venue: "HOME" | "AWAY";
  goals_for: number;
  goals_against: number;
  result: "W" | "D" | "L";
  fixture_id?: string;
  result_class?: "PLAYED" | "AWARDED" | "AWARDED_AFTER_PLAY";
  score_basis?: string;
  competition_scope?: string;
  verification?: "QUALIFIED_HISTORY" | "CANONICAL_RESULT";
  ht_home_goals?: number | null;
  ht_away_goals?: number | null;
  ht_home_corners?: number | null;
  ht_away_corners?: number | null;
  ft_home_corners?: number | null;
  ft_away_corners?: number | null;
  home_yellow_cards?: number | null;
  away_yellow_cards?: number | null;
  home_red_cards?: number | null;
  away_red_cards?: number | null;
};

export type FormWindow = {
  basis: string;
  scope: string;
  venue: string;
  requested: number;
  actual: number;
  coverage: "COMPLETE" | "PARTIAL" | "EMPTY";
  flags: string[];
  results: string;
  fixture_ids: string[];
  oldest_kickoff_at: string | null;
};

type FormContext = {
  policy_version: string;
  order: "NEWEST_FIRST";
  default_window: string;
  home: Record<string, FormWindow>;
  away: Record<string, FormWindow>;
};

type H2HMatch = {
  kickoff_at: string;
  home_team: string;
  away_team: string;
  home_goals: number;
  away_goals: number;
  home_xg: number | null;
  away_xg: number | null;
};

type TeamStatistics = {
  recent_matches: number;
  goals_for: number;
  goals_against: number;
  average_goals_for: number;
  average_goals_against: number;
};

type Standing = {
  position: number;
  team_id: string;
  team: string;
  played: number;
  won: number;
  drawn: number;
  lost: number;
  goals_for: number;
  goals_against: number;
  goal_difference: number;
  points: number;
  // What the table means: a provider's table, or one calculated from results
  // with assumed 3-1-0 points and no competition tie breaks or deductions.
  source_provider?: string;
  basis?: "PROVIDER_TABLE" | "CALCULATED_FROM_RESULTS";
  rules?: "PROVIDER_REPORTED" | "DEFAULT_POINTS_UNVERIFIED_RULES";
};

export type MatchContext = {
  fixture_id: string;
  home_form: FormMatch[];
  away_form: FormMatch[];
  form?: FormContext | null;
  h2h: H2HMatch[];
  h2h_summary: { meetings: number; home_wins: number; draws: number; away_wins: number; home_goals: number; away_goals: number };
  home_team_statistics: TeamStatistics | null;
  away_team_statistics: TeamStatistics | null;
  standings: Standing[];
  data_availability: Record<string, boolean>;
};

export type Performance = {
  report_status?: "READY" | "EMPTY" | "PENDING" | "FAILED";
  analytics_policy_version: "pre-match-revisions-v2";
  analytics_horizon: "LATEST" | "7D" | "3D" | "24H" | "6H" | "1H" | "15M";
  competition_id: string;
  league: string;
  country: string;
  continent: string;
  rating: "UNRATED" | "WATCH" | "GOOD" | "STRONG";
  forecasts: number;
  outcome_hit_rate: number | null;
  brier: number | null;
  log_loss: number | null;
  baseline_brier: number | null;
  baseline_log_loss: number | null;
  exact_score_rate: number | null;
  top_three_score_rate: number | null;
  top_five_score_rate: number | null;
  total_goals_hit_rate: number | null;
  btts_hit_rate: number | null;
  latest_fifty_brier: number | null;
  latest_fifty_log_loss: number | null;
  latest_fifty_baseline_brier: number | null;
  latest_fifty_baseline_log_loss: number | null;
};

export type Pagination = { page: number; page_size: 20 | 50 | 100; total_items: number; total_pages: number };

export type PerformancePage = {
  performance: Performance[];
  pagination: Pagination;
  checkpoint?: string;
};

export type PerformancePeriod = {
  period: string;
  forecasts: number;
  outcome_hit_rate: number;
  brier: number;
  baseline_brier: number;
  brier_skill: number | null;
  log_loss: number;
  total_goals_hit_rate: number;
  btts_hit_rate: number;
  hp_fixtures?: number;
  hp_raw_rate?: number | null;
  composite_score?: number | null;
};

export type PerformanceDistribution = {
  periods: number;
  min_hit_rate: number;
  median_hit_rate: number;
  max_hit_rate: number;
  min_brier: number;
  median_brier: number;
  max_brier: number;
  std_brier: number;
  min_brier_skill: number | null;
  median_brier_skill: number | null;
  max_brier_skill: number | null;
};

type PerformanceSeason = {
  season: string;
  forecasts: number;
  outcome_hit_rate: number;
  brier: number;
  baseline_brier: number;
  brier_skill: number | null;
  log_loss: number;
  total_goals_hit_rate: number;
  btts_hit_rate: number;
  avg_goals: number;
  over_2_5_rate: number;
  btts_rate: number;
  hp_fixtures?: number;
  hp_raw_rate?: number | null;
  composite_score?: number | null;
};

export type PerformanceTrend = {
  direction: "IMPROVING" | "DECLINING" | "STABLE" | "INSUFFICIENT_DATA";
  brier_delta: number | null;
  recent_forecasts: number;
};

type EntertainmentProfile = {
  verified_matches: number;
  avg_goals: number | null;
  over_1_5_rate: number | null;
  over_2_5_rate: number | null;
  over_3_5_rate: number | null;
  btts_rate: number | null;
  draw_rate: number | null;
  home_win_rate: number | null;
  away_win_rate: number | null;
  high_scoring_rate: number | null;
  goalless_rate: number | null;
};

type CoverageProfile = {
  total_fixtures: number;
  finished_verified: number;
  scheduled_fixtures: number;
  postponed_fixtures: number;
  cancelled_fixtures: number;
  abandoned_fixtures: number;
  unresolved_fixtures: number;
  settled_forecast_coverage: number | null;
  capability_score: number;
  coverage_score: number;
  availability_status: string;
  forecast_available: boolean;
  results_available: boolean;
  fixtures_available: boolean;
  standings_available: boolean;
  h2h_available: boolean;
  xg_available: boolean;
  team_stats_available: boolean;
  updated_at: string;
  latest_kickoff_at: string | null;
  freshness_days: number | null;
  is_stale: boolean;
};

export type CompositePerformance = {
  methodology_version: string;
  status: "QUALIFIED" | "PROVISIONAL" | "INSUFFICIENT";
  sample_confidence: "HIGH" | "MODERATE" | "LIMITED" | "PROVISIONAL" | "INSUFFICIENT";
  composite_score: number | null;
  weight_1x2: number;
  weight_hp: number;
  prior_strength_k: number;
  min_1x2_fixtures: number;
  min_hp_fixtures: number;
  team_result_fixtures: number;
  team_result_raw_rate: number | null;
  team_result_adjusted_rate: number | null;
  team_result_prior: number | null;
  hp_fixtures: number;
  hp_raw_rate: number | null;
  hp_adjusted_rate: number | null;
  hp_prior: number | null;
  hp_won_selections: number;
  hp_lost_selections: number;
  hp_void_selections: number;
  hp_pending_selections: number;
};

export type HPMarketBreakdownRow = {
  market_id: string;
  label: string;
  won_selections: number;
  lost_selections: number;
  void_selections: number;
  pending_selections: number;
  settled_selections: number;
  score_sum: number;
  hit_rate: number | null;
  leagues_covered: number;
};

export type LeagueIntelligenceRow = {
  competition_id: string;
  league: string;
  country: string;
  continent: string;
  division: number | null;
  competition_type: string;
  season_label: string;
  report_status: string;
  rating: "UNRATED" | "WATCH" | "GOOD" | "STRONG";
  sample_confidence: "HIGH" | "MODERATE" | "LIMITED" | "INSUFFICIENT";
  forecasts: number;
  outcome_hit_rate: number | null;
  brier: number | null;
  log_loss: number | null;
  baseline_brier: number | null;
  baseline_log_loss: number | null;
  brier_skill: number | null;
  log_loss_skill: number | null;
  exact_score_rate: number | null;
  top_three_score_rate: number | null;
  top_five_score_rate: number | null;
  total_goals_hit_rate: number | null;
  btts_hit_rate: number | null;
  latest_fifty_brier: number | null;
  latest_fifty_log_loss: number | null;
  trend: PerformanceTrend;
  entertainment: EntertainmentProfile;
  coverage: CoverageProfile;
  prediction_rank: number | null;
  entertainment_rank: number | null;
  coverage_rank: number | null;
  composite?: CompositePerformance | null;
};

export type RankingEntry = {
  rank: number;
  competition_id: string;
  ranking_reason: string;
  league: LeagueIntelligenceRow;
};

export type ExecutiveSummary = {
  total_leagues: number;
  rated_leagues: number;
  unrated_leagues: number;
  qualified_composite_leagues?: number;
  provisional_composite_leagues?: number;
  total_settled_predictions: number;
  total_settled_hp_fixtures?: number;
  overall_composite_score?: number | null;
  overall_team_result_prior?: number | null;
  overall_hp_performance?: number | null;
  overall_hit_rate: number | null;
  overall_brier: number | null;
  overall_baseline_brier: number | null;
  overall_brier_skill: number | null;
  overall_total_goals_rate: number | null;
  overall_btts_rate: number | null;
  best_performing_league: {
    competition_id: string;
    league: string;
    country: string;
    metric_label: string;
    metric_value: number | null;
    sample_size: number;
  } | null;
  strongest_market: {
    market_key: string;
    label: string;
    hit_rate: number | null;
    sample_size: number;
  } | null;
  improving_leagues: number;
  declining_leagues: number;
  attention_leagues: number;
  stale_leagues: number;
};

export type MarketSummaryRow = {
  market_key: string;
  label: string;
  category: string;
  hit_rate: number | null;
  mean_probability: number | null;
  brier: number | null;
  sample_size: number;
  leagues_covered: number;
};

export type GroundedInsight = {
  id: string;
  severity: "positive" | "warning" | "neutral" | "info";
  category: string;
  title: string;
  detail: string;
  metric_explanation: string;
  competition_id?: string;
};

export type UnavailableMetric = {
  key: string;
  label: string;
  reason: string;
};

export type LeagueIntelligence = {
  analytics_policy_version: string;
  analytics_horizon: string;
  checkpoint?: string;
  summary: ExecutiveSummary;
  rankings: {
    prediction_performance: RankingEntry[];
    entertainment: RankingEntry[];
    data_coverage: RankingEntry[];
  };
  methodology: {
    prediction_min_sample: number;
    entertainment_min_sample: number;
    coverage_min_fixtures: number;
    composite_version?: string;
    composite_weight_1x2?: number;
    composite_weight_hp?: number;
    composite_prior_k?: number;
    composite_min_1x2?: number;
    composite_min_hp?: number;
    global_1x2_prior?: number | null;
    global_hp_prior?: number | null;
    note: string;
  };
  market_summary: MarketSummaryRow[];
  hp_market_summary?: HPMarketBreakdownRow[];
  insights: GroundedInsight[];
  leagues: LeagueIntelligenceRow[];
  unavailable_metrics: UnavailableMetric[];
};

export type CompetitionIntelligence = {
  analytics_policy_version: string;
  analytics_horizon: string;
  league: LeagueIntelligenceRow;
  matchforge_average: ExecutiveSummary;
  market_summary: MarketSummaryRow[];
  hp_market_summary?: HPMarketBreakdownRow[];
  market_reliability: {
    competition_id: string;
    status: string;
    reliability: unknown;
  } | null;
  monthly_series: PerformancePeriod[];
  distribution: PerformanceDistribution | null;
  season_breakdown: PerformanceSeason[];
  insights: GroundedInsight[];
  unavailable_metrics: UnavailableMetric[];
};

export type ExternalPrediction = {
  source_code?: string;
  fixture_identity_status?: string | null;
  source_date_status?: string;
  source_revision_conflict?: boolean;
  comparison_status?: "READY" | "PENDING" | "FAILED" | "UNSUPPORTED" | "NO_FORECAST" | "UNMATCHED" | "QUARANTINED";
  id: string;
  source: string;
  source_page: string;
  prediction_date: string;
  original_date_text: string;
  collected_at: string;
  fixture_id: string | null;
  kickoff_at: string | null;
  competition: string;
  home_team: string;
  away_team: string;
  market: string;
  selection: string;
  match_status: string;
  fixture_association?: string;
  association?: ExternalAssociation;
  comparison_reason?: string;
  matchforge_probability: number | null;
  agreement: "AGREES" | "WEAK_SUPPORT" | "DISAGREES" | "UNABLE_TO_EVALUATE";
  settlement_state: "WON" | "LOST" | "VOID" | "PENDING";
  settlement_revision_id?: string;
  settlement_recorded_at?: string;
  settlement_verification_reason?: string;
  actual_home_score: number | null;
  actual_away_score: number | null;
  result_score_basis: string | null;
  result_provider: string | null;
  result_updated_at: string | null;
  rivalry: FixtureRivalry | null;
  source_odds?: number | null;
  source_bookmaker?: string | null;
  source_published_at?: string | null;
  provider_metadata?: Record<string, unknown> | null;
};

export type ExternalAssociation = {
  classification: "VERIFIED" | "CONTEXTUAL_MATCH" | "NEEDS_REVIEW" | "UNMATCHED";
  reason: string;
  basis: "POLICY" | "REVIEW" | null;
  policy_version: string | null;
  decided_at: string | null;
  candidate_count: number;
  candidates?: ExternalAssociationCandidate[];
  refresh_pending?: boolean;
  fixture_home_team: string | null;
  fixture_away_team: string | null;
  fixture_competition: string | null;
  settlement_eligible: boolean;
  settlement_blocker: string | null;
  evaluation: "PROSPECTIVE" | "RETROSPECTIVE" | null;
};

export type ExternalAssociationCandidate = {
  fixture_id: string;
  home_team: string;
  away_team: string;
  kickoff_at: string;
  competition: string;
  home_rule: string | null;
  away_rule: string | null;
  orientation: string;
  competition_relation: string;
  date_relation: string | null;
  identity_status: string;
  resolution_status: string | null;
  category_unconfirmed?: boolean;
  season_relation?: string | null;
};

export function parseExternalAssociationCandidate(value: unknown): ExternalAssociationCandidate {
  const item = object(value, "association candidate");
  return {
    fixture_id: text(item.fixture_id, "candidate.fixture_id"),
    home_team: text(item.home_team, "candidate.home_team"),
    away_team: text(item.away_team, "candidate.away_team"),
    kickoff_at: timestamp(item.kickoff_at, "candidate.kickoff_at"),
    competition: text(item.competition, "candidate.competition"),
    home_rule: nullableText(item.home_rule, "candidate.home_rule"),
    away_rule: nullableText(item.away_rule, "candidate.away_rule"),
    orientation: text(item.orientation, "candidate.orientation"),
    competition_relation: text(item.competition_relation, "candidate.competition_relation"),
    date_relation: nullableText(item.date_relation, "candidate.date_relation"),
    identity_status: text(item.identity_status, "candidate.identity_status"),
    resolution_status: nullableText(item.resolution_status, "candidate.resolution_status"),
    category_unconfirmed: item.category_unconfirmed === undefined ? undefined : boolean(item.category_unconfirmed, "candidate.category_unconfirmed"),
    season_relation: item.season_relation === undefined ? undefined : nullableText(item.season_relation, "candidate.season_relation"),
  };
}

export type ExternalSource = {
  prospectively_captured_selections?: number;
  retrospectively_captured_selections?: number;
  last_collection_at?: string | null;
  last_collection_status?: string | null;
  collection_error?: string | null;
  code: string;
  name: string;
  url: string;
  public_predictions: boolean;
  prediction_date_available: boolean;
  login_required: boolean;
  paid_content: boolean;
  automated_access_status: string;
  adapter_status: string;
  known_issues: string;
  checked_at: string;
  tracked_selections: number;
  settled_selections: number;
  correct_selections: number;
  settled_hit_rate: number | null;
  matchforge_agreement_rate: number | null;
};

export const SYNC_TYPES = [
  "MVP_SYNC",
  "OPENFOOTBALL",
  "FOOTBALL_DATA_UK",
  "HISTORY_BACKFILL",
  "FORECAST_REFRESH",
  "CONTEXT_REPORTS",
  "PUBLIC_REPORTS",
  "EXTERNAL_PREDICTIONS",
  "EXTERNAL_PREDICTION_SETTLEMENT",
  "EXTERNAL_MATCH_RECOVERY",
  "HIGH_PROBABILITY_SETTLEMENT",
  "FOTMOB_SYNC",
  "PITCHAPI_SYNC",
  "ALL_DATA",
  "MANUAL_BACKUP",
  "STORAGE_LIFECYCLE",
  "RESULT_RECOVERY",
  "RIVALRY_MAINTENANCE",
  "OFFICIAL_SOURCES",
  "SOCCERWAY_LIVE",
  "SOCCERWAY_BACKFILL",
  "SOCCERWAY_FIXTURES",
  "SOCCERWAY_STANDINGS",
  "STATISTICS_RECOVERY",
  "PROVIDER_INTEGRITY",
  "PROVIDER_COVERAGE_AUDIT",
  "COVERAGE_GAP_REPAIR",
  "RETRY_RECOVERABLE_MAPPINGS",
  "SOCCERVITAL_SYNC",
  "SOCCERVITAL_LIVE",
  "BTFSCORES_SYNC",
  "BTFSCORES_LIVE",
] as const;

export type SyncType = (typeof SYNC_TYPES)[number];
type SyncStatus = "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
type HistoryQueueProgress = {
  total: number;
  pending: number;
  running: number;
  succeeded: number;
  failed: number;
};
const COLLECTION_COUNTS = [
  "detected", "parsed", "duplicates", "conflicts", "inserted", "existing", "source_revisions",
  "captures", "fixture_evidence", "persistence_failures",
] as const;
type CollectionCount = typeof COLLECTION_COUNTS[number];

export type ExternalSourceCollection = {
  source: string;
  requested_date: string | null;
  source_local_date: string | null;
  observed_at: string | null;
  configuration_version: number | null;
  attempted: boolean;
  status: string;
  error: string | null;
  counts: Partial<Record<CollectionCount, number>>;
  rejected: Record<string, number> | null;
};

export type ExternalCollectionSummary = {
  status: string;
  collected: number | null;
  failed_sources: number | null;
  issue: string | null;
  sources: ExternalSourceCollection[];
};

type SoccerwayRichDetails = {
  requests: number;
  fixtures_checked: number;
  resources: Record<string, number>;
  findings: Record<string, number>;
  errors: Record<string, number>;
};

export type FullSyncStep = {
  name: string;
  label: string;
  status: string;
  duration_seconds: number | null;
  detail: string | null;
  reused: boolean;
  attempts: number;
  next_retry_at: string | null;
  last_succeeded_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  records: { acquired: number | null; processed: number | null } | null;
  /** DISABLED, SUSPENDED or UNAVAILABLE when the step did not run for that reason. */
  reason: string | null;
  /** The provider's own sync; a step without one cannot be retried alone. */
  sync_type: string | null;
};
export type FullSyncSchedule = { enabled: boolean; timezone: string; next_run_at: string | null };
export type FullSyncPipeline = {
  outcome: string;
  stages: { name: string; label: string; status: string; started_at: string | null; finished_at: string | null; steps: FullSyncStep[] }[];
};

export type SyncRun = {
  lanes?: string[];
  queue_position?: number;
  queue_duration_seconds?: number;
  execution_duration_seconds?: number;
  blocking_reason?: string;
  blocking_run_id?: string | null;
  recovery_state?: string;
  run_id: string;
  sync_type: SyncType;
  status: SyncStatus;
  requested_at: string;
  started_at: string | null;
  finished_at: string | null;
  requested_date: string | null;
  parameters: Record<string, unknown>;
  summary: Record<string, unknown>;
  error_message: string | null;
  log_path: string | null;
  history_queue?: HistoryQueueProgress;
  external_collection?: ExternalCollectionSummary;
  soccerway_rich_details?: SoccerwayRichDetails | null;
  full_sync?: FullSyncPipeline;
};
export type HistoricalCoverage = {
  provider_history?: ProviderHistoryProgress[];
  eligible_history: number;
  excluded_history: number;
  provisional_fixtures: number;
  verified_provider_matches: number;
  identity_conflicts: number;
  historical_matches: number;
  competitions_with_history: number;
  teams_with_10_matches: number;
  teams_below_10_matches: number;
  scheduled_fixtures: number;
  forecast_available: number;
  not_enough_history: number;
  forecast_refresh_pending?: number;
  forecast_refresh_complete?: number;
  mapping_failures: number;
  source_conflicts: number;
  missing_live_scores: number;
  fotmob_mapped: number;
  fotmob_unmapped: number;
  pitchapi_mapped: number;
  pitchapi_unmapped: number;
  fotmob_history: number;
  pitchapi_history: number;
  api_football_requests_used: number;
  api_football_remaining: number;
  api_football_exhausted: boolean;
  provider_matchdays?: ProviderMatchdayCoverage[];
  soccerway_integrity?: SoccerwayIntegritySummary;
};
export type SoccerwayIntegritySummary = {
  active_holds_by_reason: Record<string, number>;
  discovery_by_reason: Record<string, number>;
  enrichment_by_category?: Record<string, number>;
  rich_match_succeeded?: number;
  rich_match_errored?: number;
  coach_observations?: number;
  teams_with_coach?: number;
  distinct_coaches?: number;
  coach_conflicts?: number;
  coach_backlog_lineups?: number;
  total_active_fixtures?: number;
  mapped_fixtures?: number;
  unmapped_fixtures?: number;
  distinct_observed_matches?: number;
  unbound_observed_matches?: number;
  stale_live_fixtures?: number;
  cohort_coverage?: Record<string, { total: number; mapped: number }>;
  latest_timing_seconds?: Record<string, number>;
  latest_convergence?: Record<string, unknown>;
  latest_hybrid_acquisition?: Record<string, unknown>;
};
export type ProviderMatchdayCoverage = {
  provider: string;
  matchday: string;
  source_count: number | null;
  acquired_count: number;
  mapped_count: number;
  unique_contribution: number;
  missing_count: number;
  canonical_missing_count: number;
  recoverable_gaps: number;
  coverage_pct: number;
  acquisition_pct: number | null;
  mapping_pct: number | null;
  admission_blockers: string[];
  enumeration_status: string;
  last_successful_at: string | null;
  last_duration_seconds: number | null;
  request_failures: number;
  recovery_progress: string;
  enriched_count?: number;
  coach_observations?: number;
  stats_coverage_pct?: number | null;
};
export type ProviderConfiguration = {
  history_sync_enabled?: boolean;
  history_sync_interval?: string;
  fotmob_enabled: boolean;
  pitchapi_enabled: boolean;
  operational_sync_interval: string;
  soccerway_enabled?: boolean;
  soccerway_live_enabled?: boolean;
  soccerway_automatic_backfill_enabled?: boolean;
  soccerway_manual_backfill_enabled?: boolean;
  soccerway_fixtures_enabled?: boolean;
  soccervital_enabled?: boolean;
  soccervital_live_enabled?: boolean;
  soccervital_sync_interval_seconds?: number;
  btfscores_enabled?: boolean;
};
type ProviderHistoryProgress = {
  provider: "fotmob" | "pitchapi";
  pending: number; running: number; completed: number; failed: number; deferred: number;
  oldest_pending_observed_at: string | null;
  completions_24_hours: number; observed_seconds: number;
  requests_used: number; historical_requests_used: number;
  remaining_requests: number | null; exhausted: boolean; deferred_until: string | null;
  completions_per_hour: number | null; estimated_drain_hours: number | null;
};
// coverage is null while the backend computes it for the first time
// (coverage_status COMPUTING); the runs are complete without it.
export type CoverageStatus = "CURRENT" | "REFRESHING" | "COMPUTING";
// Every non-backup run requested in the last 24 hours, counted by the backend.
export type SyncOperationCounts = { window_hours: number; since: string; queued: number; running: number; succeeded: number; failed: number; cancelled: number };
type SyncLaneClaim = { lane: string; run_id: string; sync_type: string; status: string };
type SyncOperationEligibility = { lanes: string[]; conflicts: SyncLaneClaim[]; eligible: boolean; queues: boolean; reason?: string };
export type SyncEligibility = { operations: Record<string, SyncOperationEligibility>; claims: SyncLaneClaim[] };
export type SyncRunsResponse = {
  eligibility?: SyncEligibility;
  runs: SyncRun[]; coverage: HistoricalCoverage | null; coverage_status?: CoverageStatus; coverage_computed_at?: string | null;
  operations_24h?: SyncOperationCounts; provider_configuration: ProviderConfiguration; checkpoint?: string;
  full_sync_schedule?: FullSyncSchedule;
};
export type FixtureDay = { groups: FixtureGroup[]; checkpoint: string | null };

export function parseCompetitions(value: unknown): Competition[] {
  const envelope = object(value, "competitions response");
  return array(envelope.competitions, "competitions").map(parseCompetition);
}

/** A checkpoint is opaque; an absent or empty one means live updates are off. */
export function parseCheckpoint(value: unknown): string | null {
  if (value === undefined || value === null || value === "") return null;
  const checkpoint = text(value, "checkpoint");
  if (checkpoint.length > 512 || !/^v1(;[a-z:0-9-]+=[0-9]{1,18})*$/.test(checkpoint)) throw new Error("Invalid checkpoint");
  return checkpoint;
}

export function parseFixtureDay(value: unknown): FixtureDay {
  return { groups: parseFixtureGroups(value), checkpoint: parseCheckpoint(object(value, "fixtures response").checkpoint) };
}

export function parseFixtureGroups(value: unknown): FixtureGroup[] {
  const envelope = object(value, "fixtures response");
  return array(envelope.groups, "groups").map((item) => {
    const group = object(item, "fixture group");
    return { competition: parseCompetition(group.competition), fixtures: array(group.fixtures, "fixtures").map(parseFixture) };
  });
}

export function parseLiveMatch(value: unknown): LiveMatch {
  const item = object(value, "live match");
  return {
    fixture_id: text(item.fixture_id, "fixture_id"), status: parseFixtureStatus(item.status),
    home: parseTeam(item.home), away: parseTeam(item.away),
    home_score: nullableNumber(item.home_score, "home_score"), away_score: nullableNumber(item.away_score, "away_score"),
    match_minute: nullableNumber(item.match_minute, "match_minute"), added_time: nullableNumber(item.added_time, "added_time"),
    period: nullableText(item.period, "period"),
    events: array(item.events, "events").map(parseLiveEvent),
    statistics: array(item.statistics, "statistics").map(parseLiveStatistic),
    score_source: item.score_source === null ? null : parseLiveSource(item.score_source),
    event_source: item.event_source === null ? null : parseLiveSource(item.event_source),
    statistics_source: item.statistics_source === null ? null : parseLiveSource(item.statistics_source),
    availability: booleanRecord(item.availability, "availability"),
    partial: boolean(item.partial, "partial"),
    score_conflict: item.score_conflict === undefined ? false : boolean(item.score_conflict, "score_conflict"),
    resource_identity_conflict: item.resource_identity_conflict === undefined ? false : boolean(item.resource_identity_conflict, "resource_identity_conflict"),
  };
}

export function parseForecast(value: unknown): Forecast {
  const item = object(value, "forecast");
  const summary = parseForecastSummary(item);
  const algorithm = text(item.model_algorithm_version, "model_algorithm_version");
  const version = scoreMatrixVersion(item.score_matrix_version, algorithm);
  return {
    ...summary,
    fixture_id: text(item.fixture_id, "fixture_id"),
    model_label: text(item.model_label, "model_label"),
    model_algorithm_version: algorithm,
    created_at: timestamp(item.created_at, "created_at"),
    football_cutoff: timestamp(item.football_cutoff, "football_cutoff"),
    knowledge_cutoff: timestamp(item.knowledge_cutoff, "knowledge_cutoff"),
    knowledge_mode: text(item.knowledge_mode, "knowledge_mode"),
    publication_mode: text(item.publication_mode, "publication_mode"),
    score_matrix_version: version,
    score_matrix: array(item.score_matrix, "score_matrix").map((entry) => parseScoreCell(entry, version)),
  };
}

function scoreMatrixVersion(value: unknown, algorithm: string): Forecast["score_matrix_version"] {
  if (value === "compact-buckets-v2" || value === "legacy-compact-index-v1") return value;
  if (value === undefined && ["transferable-rolling-goals-poisson-v1", "transferable-rolling-goals-poisson-v1-rolling10-v2"].includes(algorithm)) return "legacy-compact-index-v1";
  throw new Error("unsupported score_matrix_version");
}

function parseScoreCell(value: unknown, version: Forecast["score_matrix_version"]): ScoreCell {
  const cell = object(value, "score cell");
  const home = parseScoreBucket(cell, "home", version);
  const away = parseScoreBucket(cell, "away", version);
  return {
    home_goals: home.goals, away_goals: away.goals,
    home_label: home.label, away_label: away.label,
    home_bucket_kind: home.kind, away_bucket_kind: away.kind,
    probability: probability(cell.probability, "probability"),
  };
}

function parseScoreBucket(cell: Record<string, unknown>, side: "home" | "away", version: Forecast["score_matrix_version"]): { goals: number; label: string; kind: ScoreCell["home_bucket_kind"] } {
  const goals = integer(cell[`${side}_goals`], `${side}_goals`, 0);
  if (version === "legacy-compact-index-v1") {
    if (goals > 5) throw new Error("invalid legacy score bucket");
    return { goals, label: goals === 5 ? "5+" : String(goals), kind: goals === 5 ? "AT_LEAST" as const : "EXACT" as const };
  }
  const kind = text(cell[`${side}_bucket_kind`], `${side}_bucket_kind`);
  if (kind !== "EXACT" && kind !== "AT_LEAST") throw new Error(`invalid ${side}_bucket_kind`);
  const label = text(cell[`${side}_label`], `${side}_label`);
  if (label !== `${goals}${kind === "AT_LEAST" ? "+" : ""}`) throw new Error(`inconsistent ${side}_label`);
  return { goals, label, kind };
}

export function parseContext(value: unknown): MatchContext {
  const item = object(value, "match context");
  const form = (entry: unknown): FormMatch => {
    const row = object(entry, "form match");
    const result = text(row.result, "result");
    if (!(["W", "D", "L"] as string[]).includes(result)) throw new Error("invalid form result");
    const venue = row.venue;
    if (venue !== "HOME" && venue !== "AWAY") throw new Error("invalid form venue");
    return {
      kickoff_at: timestamp(row.kickoff_at, "kickoff_at"),
      opponent: text(row.opponent, "opponent"),
      venue,
      goals_for: numeric(row.goals_for, "goals_for"),
      goals_against: numeric(row.goals_against, "goals_against"),
      result: result as FormMatch["result"],
      ...optionalFormFields(row),
    };
  };
  return {
    fixture_id: text(item.fixture_id, "fixture_id"),
    home_form: array(item.home_form, "home_form").map(form),
    away_form: array(item.away_form, "away_form").map(form),
    form: item.form === undefined || item.form === null ? null : parseFormContext(item.form),
    h2h: array(item.h2h, "h2h").map((entry) => {
      const row = object(entry, "h2h match");
      return {
        kickoff_at: timestamp(row.kickoff_at, "kickoff_at"),
        home_team: text(row.home_team, "home_team"),
        away_team: text(row.away_team, "away_team"),
        home_goals: numeric(row.home_goals, "home_goals"),
        away_goals: numeric(row.away_goals, "away_goals"),
        home_xg: nullableNumber(row.home_xg, "home_xg"),
        away_xg: nullableNumber(row.away_xg, "away_xg"),
      };
    }),
    h2h_summary: parseH2HSummary(item.h2h_summary),
    home_team_statistics: item.home_team_statistics === null ? null : parseTeamStatistics(item.home_team_statistics),
    away_team_statistics: item.away_team_statistics === null ? null : parseTeamStatistics(item.away_team_statistics),
    standings: array(item.standings, "standings").map(parseStanding),
    data_availability: booleanRecord(item.data_availability, "data_availability"),
  };
}

export function parsePerformance(value: unknown): Performance {
  const item = object(value, "performance");
  const reportStatus = item.report_status === undefined ? undefined : text(item.report_status, "report_status");
  if (reportStatus && !["READY", "EMPTY", "PENDING", "FAILED"].includes(reportStatus)) throw new Error("invalid report_status");
  const rating = text(item.rating, "rating") as Performance["rating"];
  if (!["UNRATED", "WATCH", "GOOD", "STRONG"].includes(rating)) throw new Error("invalid rating");
  if (item.analytics_policy_version !== "pre-match-revisions-v2") throw new Error("unsupported analytics policy");
  const horizon = text(item.analytics_horizon, "analytics_horizon") as Performance["analytics_horizon"];
  if (!["LATEST", "7D", "3D", "24H", "6H", "1H", "15M"].includes(horizon)) throw new Error("invalid analytics horizon");
  return {
    report_status: reportStatus as Performance["report_status"],
    analytics_policy_version: "pre-match-revisions-v2", analytics_horizon: horizon,
    competition_id: text(item.competition_id, "competition_id"),
    league: text(item.league, "league"),
    country: text(item.country, "country"),
    continent: text(item.continent, "continent"),
    rating,
    forecasts: numeric(item.forecasts, "forecasts"),
    outcome_hit_rate: nullableNumber(item.outcome_hit_rate, "outcome_hit_rate"),
    brier: nullableNumber(item.brier, "brier"),
    log_loss: nullableNumber(item.log_loss, "log_loss"),
    baseline_brier: nullableNumber(item.baseline_brier, "baseline_brier"),
    baseline_log_loss: nullableNumber(item.baseline_log_loss, "baseline_log_loss"),
    exact_score_rate: nullableNumber(item.exact_score_rate, "exact_score_rate"),
    top_three_score_rate: nullableNumber(item.top_three_score_rate, "top_three_score_rate"),
    top_five_score_rate: nullableNumber(item.top_five_score_rate, "top_five_score_rate"),
    total_goals_hit_rate: nullableNumber(item.total_goals_hit_rate, "total_goals_hit_rate"),
    btts_hit_rate: nullableNumber(item.btts_hit_rate, "btts_hit_rate"),
    latest_fifty_brier: nullableNumber(item.latest_fifty_brier, "latest_fifty_brier"),
    latest_fifty_log_loss: nullableNumber(item.latest_fifty_log_loss, "latest_fifty_log_loss"),
    latest_fifty_baseline_brier: nullableNumber(item.latest_fifty_baseline_brier, "latest_fifty_baseline_brier"),
    latest_fifty_baseline_log_loss: nullableNumber(item.latest_fifty_baseline_log_loss, "latest_fifty_baseline_log_loss"),
  };
}

export function parsePagination(value: unknown): Pagination {
  const pagination = object(value, "pagination");
  const page = integer(pagination.page, "page", 1);
  const pageSize = integer(pagination.page_size, "page_size", 1);
  const totalItems = integer(pagination.total_items, "total_items", 0);
  const totalPages = integer(pagination.total_pages, "total_pages", 0);
  if (pageSize !== 20 && pageSize !== 50 && pageSize !== 100) throw new Error("page_size must be 20, 50, or 100");
  if (totalItems === 0 && totalPages !== 0) throw new Error("total_pages must be 0 when total_items is 0");
  if (totalItems > 0 && (totalPages < 1 || page > totalPages)) throw new Error("pagination page range is invalid");
  if (totalPages !== Math.ceil(totalItems / pageSize)) throw new Error("pagination total_pages is inconsistent");
  return { page, page_size: pageSize, total_items: totalItems, total_pages: totalPages };
}

export function parsePerformanceList(value: unknown): PerformancePage {
  const envelope = object(value, "performance response");
  const checkpoint = parseCheckpoint(envelope.checkpoint);
  return { performance: array(envelope.performance, "performance").map(parsePerformance), pagination: parsePagination(envelope.pagination), ...(checkpoint ? { checkpoint } : {}) };
}

export function parseLeagueIntelligence(value: unknown): LeagueIntelligence {
  const root = object(value, "league intelligence");
  const rankingsObj = object(root.rankings, "rankings");
  const methodologyObj = object(root.methodology, "methodology");
  const checkpoint = parseCheckpoint(root.checkpoint);
  return {
    analytics_policy_version: text(root.analytics_policy_version, "analytics_policy_version"),
    analytics_horizon: text(root.analytics_horizon, "analytics_horizon"),
    ...(checkpoint ? { checkpoint } : {}),
    summary: root.summary as ExecutiveSummary,
    rankings: {
      prediction_performance: array(rankingsObj.prediction_performance ?? [], "prediction_performance") as RankingEntry[],
      entertainment: array(rankingsObj.entertainment ?? [], "entertainment") as RankingEntry[],
      data_coverage: array(rankingsObj.data_coverage ?? [], "data_coverage") as RankingEntry[],
    },
    methodology: {
      prediction_min_sample: integer(methodologyObj.prediction_min_sample, "prediction_min_sample", 0),
      entertainment_min_sample: integer(methodologyObj.entertainment_min_sample, "entertainment_min_sample", 0),
      coverage_min_fixtures: integer(methodologyObj.coverage_min_fixtures, "coverage_min_fixtures", 0),
      note: text(methodologyObj.note, "methodology.note"),
    },
    market_summary: array(root.market_summary ?? [], "market_summary") as MarketSummaryRow[],
    insights: array(root.insights ?? [], "insights") as GroundedInsight[],
    leagues: array(root.leagues ?? [], "leagues") as LeagueIntelligenceRow[],
    unavailable_metrics: array(root.unavailable_metrics ?? [], "unavailable_metrics") as UnavailableMetric[],
  };
}

export function parseCompetitionIntelligence(value: unknown): CompetitionIntelligence {
  const root = object(value, "competition intelligence");
  return {
    analytics_policy_version: text(root.analytics_policy_version, "analytics_policy_version"),
    analytics_horizon: text(root.analytics_horizon, "analytics_horizon"),
    league: object(root.league, "league") as unknown as LeagueIntelligenceRow,
    matchforge_average: object(root.matchforge_average, "matchforge_average") as unknown as ExecutiveSummary,
    market_summary: array(root.market_summary ?? [], "market_summary") as MarketSummaryRow[],
    market_reliability: root.market_reliability === null || root.market_reliability === undefined ? null : (root.market_reliability as CompetitionIntelligence["market_reliability"]),
    monthly_series: array(root.monthly_series ?? [], "monthly_series") as PerformancePeriod[],
    distribution: root.distribution === null || root.distribution === undefined ? null : (root.distribution as PerformanceDistribution),
    season_breakdown: array(root.season_breakdown ?? [], "season_breakdown") as PerformanceSeason[],
    insights: array(root.insights ?? [], "insights") as GroundedInsight[],
    unavailable_metrics: array(root.unavailable_metrics ?? [], "unavailable_metrics") as UnavailableMetric[],
  };
}

function parseH2HSummary(value: unknown): MatchContext["h2h_summary"] {
  const item = object(value, "h2h summary");
  return { meetings: numeric(item.meetings, "meetings"), home_wins: numeric(item.home_wins, "home_wins"), draws: numeric(item.draws, "draws"), away_wins: numeric(item.away_wins, "away_wins"), home_goals: numeric(item.home_goals, "home_goals"), away_goals: numeric(item.away_goals, "away_goals") };
}

const RESULT_CLASSES = ["PLAYED", "AWARDED", "AWARDED_AFTER_PLAY"] as const;

function optionalFormFields(row: Record<string, unknown>): Partial<FormMatch> {
  const fields: Partial<FormMatch> = {};
  if (row.fixture_id !== undefined) fields.fixture_id = text(row.fixture_id, "fixture_id");
  if (row.result_class !== undefined) {
    const value = text(row.result_class, "result_class");
    if (!(RESULT_CLASSES as readonly string[]).includes(value)) throw new Error("invalid result_class");
    fields.result_class = value as FormMatch["result_class"];
  }
  if (row.score_basis !== undefined) fields.score_basis = text(row.score_basis, "score_basis");
  if (row.competition_scope !== undefined) fields.competition_scope = text(row.competition_scope, "competition_scope");
  if (row.verification !== undefined) {
    const value = text(row.verification, "verification");
    if (value !== "QUALIFIED_HISTORY" && value !== "CANONICAL_RESULT") throw new Error("invalid verification");
    fields.verification = value;
  }
  if (row.ht_home_goals !== undefined) fields.ht_home_goals = nullableNumber(row.ht_home_goals, "ht_home_goals");
  if (row.ht_away_goals !== undefined) fields.ht_away_goals = nullableNumber(row.ht_away_goals, "ht_away_goals");
  if (row.ht_home_corners !== undefined) fields.ht_home_corners = nullableNumber(row.ht_home_corners, "ht_home_corners");
  if (row.ht_away_corners !== undefined) fields.ht_away_corners = nullableNumber(row.ht_away_corners, "ht_away_corners");
  if (row.ft_home_corners !== undefined) fields.ft_home_corners = nullableNumber(row.ft_home_corners, "ft_home_corners");
  if (row.ft_away_corners !== undefined) fields.ft_away_corners = nullableNumber(row.ft_away_corners, "ft_away_corners");
  if (row.home_yellow_cards !== undefined) fields.home_yellow_cards = nullableNumber(row.home_yellow_cards, "home_yellow_cards");
  if (row.away_yellow_cards !== undefined) fields.away_yellow_cards = nullableNumber(row.away_yellow_cards, "away_yellow_cards");
  if (row.home_red_cards !== undefined) fields.home_red_cards = nullableNumber(row.home_red_cards, "home_red_cards");
  if (row.away_red_cards !== undefined) fields.away_red_cards = nullableNumber(row.away_red_cards, "away_red_cards");
  return fields;
}

function parseFormWindow(value: unknown): FormWindow {
  const item = object(value, "form window");
  const coverage = text(item.coverage, "coverage");
  if (coverage !== "COMPLETE" && coverage !== "PARTIAL" && coverage !== "EMPTY") throw new Error("invalid form coverage");
  return {
    basis: text(item.basis, "basis"),
    scope: text(item.scope, "scope"),
    venue: text(item.venue, "venue"),
    requested: integer(item.requested, "requested", 1),
    actual: integer(item.actual, "actual", 0),
    coverage,
    flags: array(item.flags, "flags").map((flag) => text(flag, "flag")),
    results: formResults(item.results),
    fixture_ids: array(item.fixture_ids, "fixture_ids").map((id) => text(id, "fixture_id")),
    oldest_kickoff_at: nullableTimestamp(item.oldest_kickoff_at, "oldest_kickoff_at"),
  };
}

function formResults(value: unknown): string {
  // An EMPTY window serves "", so this field cannot use the non-empty text rule.
  if (typeof value !== "string" || !/^[WDL]*$/.test(value)) throw new Error("invalid form results");
  return value;
}

function parseFormContext(value: unknown): FormContext {
  const item = object(value, "form");
  if (item.order !== "NEWEST_FIRST") throw new Error("unsupported form order");
  const windows = (team: unknown, field: string) => {
    const entry = object(object(team, field).windows, `${field}.windows`);
    return Object.fromEntries(Object.entries(entry).map(([key, window]) => [key, parseFormWindow(window)]));
  };
  return {
    policy_version: text(item.policy_version, "policy_version"),
    order: "NEWEST_FIRST",
    default_window: text(item.default_window, "default_window"),
    home: windows(item.home, "home"),
    away: windows(item.away, "away"),
  };
}

function parseTeamStatistics(value: unknown): TeamStatistics {
  const item = object(value, "team statistics");
  return { recent_matches: numeric(item.recent_matches, "recent_matches"), goals_for: numeric(item.goals_for, "goals_for"), goals_against: numeric(item.goals_against, "goals_against"), average_goals_for: numeric(item.average_goals_for, "average_goals_for"), average_goals_against: numeric(item.average_goals_against, "average_goals_against") };
}

function oneOf<T extends string>(value: unknown, field: string, allowed: readonly T[]): T {
  if (typeof value !== "string" || !(allowed as readonly string[]).includes(value)) throw new Error(`invalid ${field}`);
  return value as T;
}

function parseAssociation(value: unknown): ExternalAssociation {
  const item = object(value, "association");
  return {
    classification: oneOf(item.classification, "association.classification", ["VERIFIED", "CONTEXTUAL_MATCH", "NEEDS_REVIEW", "UNMATCHED"] as const),
    reason: text(item.reason, "association.reason"),
    basis: item.basis === null ? null : oneOf(item.basis, "association.basis", ["POLICY", "REVIEW"] as const),
    policy_version: nullableText(item.policy_version, "association.policy_version"),
    decided_at: nullableTimestamp(item.decided_at, "association.decided_at"),
    candidate_count: integer(item.candidate_count, "association.candidate_count", 0),
    candidates: item.candidates === undefined ? undefined : array(item.candidates, "association.candidates").map(parseExternalAssociationCandidate),
    refresh_pending: item.refresh_pending === undefined ? undefined : boolean(item.refresh_pending, "association.refresh_pending"),
    fixture_home_team: nullableText(item.fixture_home_team, "association.fixture_home_team"),
    fixture_away_team: nullableText(item.fixture_away_team, "association.fixture_away_team"),
    fixture_competition: nullableText(item.fixture_competition, "association.fixture_competition"),
    settlement_eligible: boolean(item.settlement_eligible, "association.settlement_eligible"),
    settlement_blocker: nullableText(item.settlement_blocker, "association.settlement_blocker"),
    evaluation: item.evaluation === null ? null : oneOf(item.evaluation, "association.evaluation", ["PROSPECTIVE", "RETROSPECTIVE"] as const),
  };
}

export function parsePredictions(value: unknown): ExternalPrediction[] {
  const envelope = object(value, "external predictions response");
  return array(envelope.predictions, "predictions").map((entry) => {
    const item = object(entry, "external prediction");
    const comparisonStatus = parseComparisonStatus(item.comparison_status);
    const agreement = parseAgreement(item.agreement);
    const settlement = item.settlement_state === undefined ? "PENDING" : text(item.settlement_state, "settlement_state");
    if (!["WON", "LOST", "VOID", "PENDING"].includes(settlement)) throw new Error("invalid settlement_state");
    const competition = item.competition;
    if (typeof competition !== "string") throw new Error("competition must be text");
    return {
      id: text(item.id, "id"),
      ...parseExternalIdentity(item),
      source: text(item.source, "source"),
      source_page: text(item.source_page, "source_page"),
      prediction_date: text(item.prediction_date, "prediction_date"),
      original_date_text: text(item.original_date_text, "original_date_text"),
      collected_at: timestamp(item.collected_at, "collected_at"),
      fixture_id: nullableText(item.fixture_id, "fixture_id"),
      kickoff_at: nullableTimestamp(item.kickoff_at, "kickoff_at"),
      competition,
      home_team: text(item.home_team, "home_team"),
      away_team: text(item.away_team, "away_team"),
      market: text(item.market, "market"),
      selection: text(item.selection, "selection"),
      match_status: text(item.match_status, "match_status"),
      ...(item.fixture_association === undefined ? {} : { fixture_association: text(item.fixture_association, "fixture_association") }),
      ...(item.association === undefined ? {} : { association: parseAssociation(item.association) }),
      matchforge_probability: item.matchforge_probability === null ? null : probability(item.matchforge_probability, "matchforge_probability"),
      comparison_status: comparisonStatus as ExternalPrediction["comparison_status"],
      comparison_reason: nullableText(item.comparison_reason ?? null, "comparison_reason") ?? undefined,
      settlement_revision_id: nullableText(item.settlement_revision_id ?? null, "settlement_revision_id") ?? undefined,
      settlement_recorded_at: nullableText(item.settlement_recorded_at ?? null, "settlement_recorded_at") ?? undefined,
      settlement_verification_reason: nullableText(item.settlement_verification_reason ?? null, "settlement_verification_reason") ?? undefined,
      agreement: agreement as ExternalPrediction["agreement"],
      settlement_state: settlement as ExternalPrediction["settlement_state"],
      actual_home_score: item.actual_home_score === undefined ? null : nullableNumber(item.actual_home_score, "actual_home_score"),
      actual_away_score: item.actual_away_score === undefined ? null : nullableNumber(item.actual_away_score, "actual_away_score"),
      result_score_basis: item.result_score_basis === undefined ? null : nullableText(item.result_score_basis, "result_score_basis"),
      result_provider: item.result_provider === undefined ? null : nullableText(item.result_provider, "result_provider"),
      result_updated_at: item.result_updated_at === undefined ? null : nullableTimestamp(item.result_updated_at, "result_updated_at"),
      rivalry: parseFixtureRivalry(item.rivalry),
      ...(item.source_odds === undefined ? {} : { source_odds: nullableNumber(item.source_odds, "source_odds") }),
      ...(item.source_bookmaker === undefined ? {} : { source_bookmaker: nullableText(item.source_bookmaker, "source_bookmaker") }),
      ...(item.source_published_at === undefined ? {} : { source_published_at: nullableTimestamp(item.source_published_at, "source_published_at") }),
      ...(item.provider_metadata === undefined || item.provider_metadata === null || typeof item.provider_metadata !== "object" || Array.isArray(item.provider_metadata)
        ? {}
        : { provider_metadata: item.provider_metadata as Record<string, unknown> }),
    };
  });
}

export function parseSources(value: unknown): ExternalSource[] {
  const envelope = object(value, "sources response");
  return array(envelope.sources, "sources").map((entry) => {
    const item = object(entry, "external source");
    if (typeof item.known_issues !== "string") throw new Error("known_issues must be a string");
    return {
      prospectively_captured_selections: item.prospectively_captured_selections === undefined ? undefined : integer(item.prospectively_captured_selections, "prospectively_captured_selections", 0),
      retrospectively_captured_selections: item.retrospectively_captured_selections === undefined ? undefined : integer(item.retrospectively_captured_selections, "retrospectively_captured_selections", 0),
      last_collection_at: item.last_collection_at === undefined ? undefined : nullableTimestamp(item.last_collection_at, "last_collection_at"),
      last_collection_status: item.last_collection_status === undefined ? undefined : nullableText(item.last_collection_status, "last_collection_status"),
      collection_error: item.collection_error === undefined ? undefined : nullableText(item.collection_error, "collection_error"),
      code: text(item.code, "code"),
      name: text(item.name, "name"),
      url: text(item.url, "url"),
      public_predictions: boolean(item.public_predictions, "public_predictions"),
      prediction_date_available: boolean(item.prediction_date_available, "prediction_date_available"),
      login_required: boolean(item.login_required, "login_required"),
      paid_content: boolean(item.paid_content, "paid_content"),
      automated_access_status: text(item.automated_access_status, "automated_access_status"),
      adapter_status: text(item.adapter_status, "adapter_status"),
      known_issues: item.known_issues,
      checked_at: text(item.checked_at, "checked_at"),
      tracked_selections: numeric(item.tracked_selections, "tracked_selections"),
      settled_selections: numeric(item.settled_selections, "settled_selections"),
      correct_selections: numeric(item.correct_selections, "correct_selections"),
      settled_hit_rate: nullableNumber(item.settled_hit_rate, "settled_hit_rate"),
      matchforge_agreement_rate: nullableNumber(item.matchforge_agreement_rate, "matchforge_agreement_rate"),
    };
  });
}

export function parseExternalSourceRegistry(value: unknown) {
  const envelope = object(value, "external source registry");
  const pagination = parsePagination(envelope.pagination);
  const sources = parseSources(envelope);
  if (sources.length > pagination.page_size) throw new Error("registry page exceeds row bound");
  return {
    sources, pagination,
    registered: integer(envelope.registered, "registered", 0),
    enabled: integer(envelope.enabled, "enabled", 0),
    runtime: Object.fromEntries(Object.entries(envelope.runtime === undefined ? {} : object(envelope.runtime, "runtime"))
      .map(([code, value]) => {
        const state = object(value, "source runtime");
        return [code, { engine: text(state.engine, "engine"), lifecycle: text(state.lifecycle, "lifecycle"),
          version: state.version === null ? null : integer(state.version, "version", 1),
          candidate_version: state.candidate_version == null ? null : integer(state.candidate_version, "candidate_version", 1),
          activation_ready: state.activation_ready === true, removable: state.removable === true,
          last_success: nullableTimestamp(state.last_success, "last_success"),
          associated: integer(state.associated, "associated", 0), settlement_eligible: integer(state.settlement_eligible, "settlement_eligible", 0) }] as const;
      })),
    active: envelope.active === undefined ? null : integer(envelope.active, "active", 0),
    paused: envelope.paused === undefined ? null : integer(envelope.paused, "paused", 0),
    retired: envelope.retired === undefined ? null : integer(envelope.retired, "retired", 0),
    pending: envelope.pending === undefined ? null : integer(envelope.pending, "pending", 0),
    attention: envelope.attention === undefined ? null : integer(envelope.attention, "attention", 0),
  };
}

const SYNC_STATUSES = ["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"] as const;

function parseSyncStatus(value: unknown): SyncStatus {
  const status = text(value, "status") as SyncStatus;
  if (!SYNC_STATUSES.includes(status)) throw new Error("invalid sync status");
  return status;
}

function parseExternalSourceRun(value: unknown) {
  const run = object(value, "source run");
  return {
    run_id: text(run.run_id, "run_id"), status: parseSyncStatus(run.status), source_code: text(run.source_code, "source_code"),
    operation: text(run.operation, "operation"), prediction_date: run.prediction_date == null ? null : text(run.prediction_date, "prediction_date"),
    error: run.error == null ? null : text(run.error, "error"),
  };
}

export function parseExternalCollectionActivity(value: unknown) {
  const data = object(value, "collection activity");
  const pagination = parsePagination(data.pagination);
  const attempts = array(data.attempts, "attempts").map((entry) => {
    const attempt = object(entry, "collection attempt");
    return {
      id: text(attempt.id, "id"), source: text(attempt.source, "source"),
      source_code: attempt.source_code === undefined ? "" : text(attempt.source_code, "source_code"),
      lifecycle: attempt.lifecycle === undefined ? "UNKNOWN" : text(attempt.lifecycle, "lifecycle"),
      prediction_date: text(attempt.prediction_date, "prediction_date"),
      recorded_at: timestamp(attempt.recorded_at, "recorded_at"),
      status: text(attempt.status, "status"), attempted: boolean(attempt.attempted, "attempted"),
      parsed: integer(attempt.parsed, "parsed", 0),
      error: nullableText(attempt.error, "error"),
      telemetry: Object.fromEntries(
        ["configuration_version", "elapsed_ms", "requests", "response_bytes", "pages", "detected", "accepted", "duplicates", "conflicts"]
          .map((key) => [key, attempt[key] == null ? null : integer(attempt[key], key, 0)]),
      ),
      rejected: attempt.rejected == null ? null : object(attempt.rejected, "rejected"),
    };
  });
  if (attempts.length > pagination.page_size) throw new Error("collection page exceeds row bound");
  return {
    attempts, pagination,
    recovery: (data.recovery == null ? [] : array(data.recovery, "recovery")).map((value) => {
      const item = object(value, "collection recovery");
      return {
        source_code: text(item.source_code, "source_code"),
        prediction_date: text(item.prediction_date, "prediction_date"),
        status: text(item.status, "status"),
        retry_count: integer(item.retry_count, "retry_count", 0),
        retry_at: timestamp(item.retry_at, "retry_at"),
      };
    }),
    read_at: timestamp(data.read_at, "read_at"), since: timestamp(data.since, "since"),
    successful: integer(data.successful, "successful", 0), partial: integer(data.partial, "partial", 0),
    failed: integer(data.failed, "failed", 0), skipped: integer(data.skipped, "skipped", 0),
    last_success: nullableTimestamp(data.last_success, "last_success"),
    active_runs: (data.active_runs == null ? [] : array(data.active_runs, "active_runs")).map(parseExternalSourceRun),
    latest_run: data.latest_run == null ? null : parseExternalSourceRun(data.latest_run),
    daily: (data.daily === undefined ? [] : array(data.daily, "daily")).map((value) => {
      const day = object(value, "collection day");
      return { day: text(day.day, "day"), attempted: integer(day.attempted, "attempted", 0),
        succeeded: integer(day.succeeded, "succeeded", 0), partial: integer(day.partial, "partial", 0),
        failed: integer(day.failed, "failed", 0), skipped: integer(day.skipped, "skipped", 0) };
    }),
    median_elapsed_ms: data.median_elapsed_ms == null ? null : numeric(data.median_elapsed_ms, "median_elapsed_ms"),
    measured_elapsed: data.measured_elapsed == null ? 0 : integer(data.measured_elapsed, "measured_elapsed", 0),
  };
}

function parseExternalSourceCollection(value: unknown, requestedDate: string | null): ExternalSourceCollection {
  const item = object(value, "collection source");
  const counts: ExternalSourceCollection["counts"] = {};
  for (const key of COLLECTION_COUNTS) {
    if (item[key] != null) counts[key] = integer(item[key], key, 0);
  }
  return {
    source: text(item.source, "collection source code"),
    requested_date: item.requested_date == null ? requestedDate : text(item.requested_date, "source requested date"),
    source_local_date: item.source_local_date == null ? null : text(item.source_local_date, "source local date"),
    observed_at: item.observed_at == null ? null : timestamp(item.observed_at, "source observed_at"),
    configuration_version: item.configuration_version == null ? null : integer(item.configuration_version, "configuration_version", 1),
    attempted: boolean(item.attempted, "source attempted"),
    status: text(item.status, "source status"),
    error: item.error == null ? null : nullableText(item.error, "source error"),
    counts,
    rejected: item.rejected == null ? null : countRecord(item.rejected, "source rejected"),
  };
}

function parseExternalCollectionSummary(summary: Record<string, unknown>, fallbackDate: string | null): ExternalCollectionSummary | undefined {
  // Review jobs and pre-collection errors do not have a collection result.
  if (summary.sources === undefined && summary.collected === undefined) return undefined;
  const requestedDate = summary.requested_date == null ? fallbackDate : text(summary.requested_date, "collection requested date");
  return {
    status: text(summary.status, "collection status"),
    collected: summary.collected == null ? null : integer(summary.collected, "collected", 0),
    failed_sources: summary.failed_sources == null ? null : integer(summary.failed_sources, "failed_sources", 0),
    issue: summary.issue == null ? null : text(summary.issue, "collection issue"),
    sources: summary.sources == null ? [] : array(summary.sources, "collection sources")
      .map((source) => parseExternalSourceCollection(source, requestedDate)),
  };
}

function parseSoccerwayRichDetails(value: unknown): SoccerwayRichDetails | undefined | null {
  if (value === undefined) return undefined;
  try {
    const rich = object(value, "rich_details");
    return {
      requests: integer(rich.requests, "rich_details.requests", 0),
      fixtures_checked: integer(rich.fixtures_checked, "rich_details.fixtures_checked", 0),
      resources: countRecord(rich.resources, "rich_details.resources"),
      findings: countRecord(rich.findings, "rich_details.findings"),
      errors: countRecord(rich.errors, "rich_details.errors"),
    };
  } catch {
    // Keep the run, controls and other operations usable if this summary drifts.
    return null;
  }
}

function parseStepRecords(value: unknown): FullSyncStep["records"] {
  const records = object(value, "step.records");
  const count = (key: string) => records[key] == null ? null : numeric(records[key], `step.records.${key}`);
  return { acquired: count("acquired"), processed: count("processed") };
}

function parseFullSyncSchedule(value: unknown): FullSyncSchedule {
  const schedule = object(value, "full_sync_schedule");
  return {
    enabled: boolean(schedule.enabled, "full_sync_schedule.enabled"), timezone: text(schedule.timezone, "full_sync_schedule.timezone"),
    next_run_at: nullableText(schedule.next_run_at, "full_sync_schedule.next_run_at"),
  };
}

function parseFullSyncPipeline(value: unknown): FullSyncPipeline | undefined {
  if (value === undefined) return undefined;
  try {
    const pipeline = object(value, "pipeline");
    return {
      outcome: text(pipeline.outcome, "pipeline.outcome"),
      stages: array(pipeline.stages, "pipeline.stages").map((entry) => {
        const stage = object(entry, "pipeline stage");
        return {
          name: text(stage.name, "stage.name"), label: text(stage.label, "stage.label"), status: text(stage.status, "stage.status"),
          started_at: nullableText(stage.started_at, "stage.started_at"), finished_at: nullableText(stage.finished_at, "stage.finished_at"),
          steps: array(stage.steps, "stage.steps").map((item) => {
            const step = object(item, "pipeline step");
            return {
              name: text(step.name, "step.name"), label: text(step.label, "step.label"), status: text(step.status, "step.status"),
              duration_seconds: step.duration_seconds == null ? null : numeric(step.duration_seconds, "step.duration_seconds"),
              detail: step.detail == null ? null : text(step.detail, "step.detail"),
              reused: step.reused === true,
              attempts: step.attempts == null ? 0 : numeric(step.attempts, "step.attempts"),
              next_retry_at: step.next_retry_at == null ? null : text(step.next_retry_at, "step.next_retry_at"),
              last_succeeded_at: step.last_succeeded_at == null ? null : text(step.last_succeeded_at, "step.last_succeeded_at"),
              started_at: step.started_at == null ? null : text(step.started_at, "step.started_at"),
              finished_at: step.finished_at == null ? null : text(step.finished_at, "step.finished_at"),
              records: step.records == null ? null : parseStepRecords(step.records),
              reason: step.reason == null ? null : text(step.reason, "step.reason"),
              sync_type: step.sync_type == null ? null : text(step.sync_type, "step.sync_type"),
            };
          }),
        };
      }),
    };
  } catch {
    // Keep the run, controls and other operations usable if this summary drifts.
    return undefined;
  }
}

export function parseSyncRun(value: unknown): SyncRun {
  const item = object(value, "sync run");
  const syncType = text(item.sync_type, "sync_type") as SyncType;
  const status = parseSyncStatus(item.status);
  if (!(SYNC_TYPES as readonly string[]).includes(syncType)) throw new Error("invalid sync_type");
  const historyQueue = item.history_queue === undefined ? undefined : object(item.history_queue, "history_queue");
  const summary = object(item.summary, "summary");
  const requestedDate = nullableText(item.requested_date, "requested_date");
  const collection = syncType === "EXTERNAL_PREDICTIONS" ? summary
    : syncType === "ALL_DATA" && summary.external_predictions !== undefined
      ? object(summary.external_predictions, "external_predictions") : undefined;
  return {
    run_id: text(item.run_id, "run_id"), sync_type: syncType, status,
    ...(item.lanes === undefined ? {} : { lanes: array(item.lanes, "lanes").map((lane) => text(lane, "lane")) }),
    ...(item.queue_position === undefined ? {} : { queue_position: numeric(item.queue_position, "queue_position") }),
    ...(item.queue_duration_seconds === undefined ? {} : { queue_duration_seconds: numeric(item.queue_duration_seconds, "queue_duration_seconds") }),
    ...(item.execution_duration_seconds === undefined ? {} : { execution_duration_seconds: numeric(item.execution_duration_seconds, "execution_duration_seconds") }),
    ...(item.blocking_reason === undefined ? {} : { blocking_reason: text(item.blocking_reason, "blocking_reason") }),
    ...(item.blocking_run_id === undefined ? {} : { blocking_run_id: nullableText(item.blocking_run_id, "blocking_run_id") }),
    ...(item.recovery_state === undefined ? {} : { recovery_state: text(item.recovery_state, "recovery_state") }),
    requested_at: text(item.requested_at, "requested_at"),
    started_at: nullableText(item.started_at, "started_at"),
    finished_at: nullableText(item.finished_at, "finished_at"),
    requested_date: requestedDate,
    parameters: object(item.parameters, "parameters"), summary,
    external_collection: collection && parseExternalCollectionSummary(collection, requestedDate),
    soccerway_rich_details: syncType === "SOCCERWAY_BACKFILL" ? parseSoccerwayRichDetails(summary.rich_details) : undefined,
    full_sync: syncType === "ALL_DATA" ? parseFullSyncPipeline(summary.pipeline) : undefined,
    error_message: nullableText(item.error_message, "error_message"),
    log_path: nullableText(item.log_path, "log_path"),
    history_queue: historyQueue ? {
      total: numeric(historyQueue.total, "history_queue.total"),
      pending: numeric(historyQueue.pending, "history_queue.pending"),
      running: numeric(historyQueue.running, "history_queue.running"),
      succeeded: numeric(historyQueue.succeeded, "history_queue.succeeded"),
      failed: numeric(historyQueue.failed, "history_queue.failed"),
    } : undefined,
  };
}

function parseSyncLaneClaim(value: unknown): SyncLaneClaim {
  const claim = object(value, "lane claim");
  return { lane: text(claim.lane, "lane"), run_id: text(claim.run_id, "run_id"), sync_type: text(claim.sync_type, "sync_type"), status: text(claim.status, "status") };
}

function parseSyncEligibility(value: unknown): SyncEligibility {
  const eligibility = object(value, "eligibility");
  const operations = Object.fromEntries(Object.entries(object(eligibility.operations, "operations")).map(([kind, value]) => {
    const operation = object(value, kind);
    return [kind, {
      lanes: array(operation.lanes, "lanes").map((lane) => text(lane, "lane")),
      conflicts: array(operation.conflicts, "conflicts").map(parseSyncLaneClaim),
      eligible: boolean(operation.eligible, "eligible"),
      queues: boolean(operation.queues, "queues"),
      reason: operation.reason === undefined ? undefined : text(operation.reason, "reason"),
    }];
  }));
  return { operations, claims: array(eligibility.claims, "claims").map(parseSyncLaneClaim) };
}

export function parseSyncRuns(value: unknown): SyncRunsResponse {
  const envelope = object(value, "sync runs response");
  const providerConfiguration = envelope.provider_configuration === undefined ? null : object(envelope.provider_configuration, "provider_configuration");
  const checkpoint = parseCheckpoint(envelope.checkpoint);
  const status = envelope.coverage_status;
  if (status !== undefined && status !== "CURRENT" && status !== "REFRESHING" && status !== "COMPUTING") throw new Error("invalid coverage_status");
  return {
    ...(checkpoint ? { checkpoint } : {}),
    ...(status === undefined ? {} : { coverage_status: status }),
    ...(envelope.coverage_computed_at === undefined ? {} : { coverage_computed_at: nullableText(envelope.coverage_computed_at, "coverage_computed_at") }),
    ...(envelope.eligibility === undefined ? {} : { eligibility: parseSyncEligibility(envelope.eligibility) }),
    ...(envelope.operations_24h === undefined ? {} : { operations_24h: parseOperationCounts(envelope.operations_24h) }),
    ...(envelope.full_sync_schedule === undefined ? {} : { full_sync_schedule: parseFullSyncSchedule(envelope.full_sync_schedule) }),
    runs: array(envelope.runs, "runs").map(parseSyncRun),
    provider_configuration: providerConfiguration ? {
      fotmob_enabled: boolean(providerConfiguration.fotmob_enabled, "fotmob_enabled"),
      pitchapi_enabled: boolean(providerConfiguration.pitchapi_enabled, "pitchapi_enabled"),
      operational_sync_interval: text(providerConfiguration.operational_sync_interval, "operational_sync_interval"),
      history_sync_enabled: providerConfiguration.history_sync_enabled === undefined ? undefined : boolean(providerConfiguration.history_sync_enabled, "history_sync_enabled"),
      history_sync_interval: providerConfiguration.history_sync_interval === undefined ? undefined : text(providerConfiguration.history_sync_interval, "history_sync_interval"),
      ...(providerConfiguration.soccerway_enabled === undefined ? {} : { soccerway_enabled: boolean(providerConfiguration.soccerway_enabled, "soccerway_enabled") }),
      ...(providerConfiguration.soccerway_live_enabled === undefined ? {} : { soccerway_live_enabled: boolean(providerConfiguration.soccerway_live_enabled, "soccerway_live_enabled") }),
      ...(providerConfiguration.soccerway_automatic_backfill_enabled === undefined ? {} : { soccerway_automatic_backfill_enabled: boolean(providerConfiguration.soccerway_automatic_backfill_enabled, "soccerway_automatic_backfill_enabled") }),
      ...(providerConfiguration.soccerway_manual_backfill_enabled === undefined ? {} : { soccerway_manual_backfill_enabled: boolean(providerConfiguration.soccerway_manual_backfill_enabled, "soccerway_manual_backfill_enabled") }),
      ...(providerConfiguration.soccerway_fixtures_enabled === undefined ? {} : { soccerway_fixtures_enabled: boolean(providerConfiguration.soccerway_fixtures_enabled, "soccerway_fixtures_enabled") }),
      ...(providerConfiguration.soccervital_enabled === undefined ? {} : { soccervital_enabled: boolean(providerConfiguration.soccervital_enabled, "soccervital_enabled") }),
      ...(providerConfiguration.soccervital_live_enabled === undefined ? {} : { soccervital_live_enabled: boolean(providerConfiguration.soccervital_live_enabled, "soccervital_live_enabled") }),
      ...(providerConfiguration.soccervital_sync_interval_seconds === undefined ? {} : { soccervital_sync_interval_seconds: integer(providerConfiguration.soccervital_sync_interval_seconds, "soccervital_sync_interval_seconds", 0) }),
      ...(providerConfiguration.btfscores_enabled === undefined ? {} : { btfscores_enabled: boolean(providerConfiguration.btfscores_enabled, "btfscores_enabled") }),
    } : { fotmob_enabled: false, pitchapi_enabled: false, operational_sync_interval: "0s" },
    coverage: envelope.coverage === null ? null : parseHistoricalCoverage(envelope.coverage),
  };
}

function parseOperationCounts(value: unknown): SyncOperationCounts {
  const item = object(value, "operations_24h");
  return {
    window_hours: integer(item.window_hours, "window_hours", 1), since: text(item.since, "since"),
    queued: integer(item.queued, "queued", 0), running: integer(item.running, "running", 0),
    succeeded: integer(item.succeeded, "succeeded", 0), failed: integer(item.failed, "failed", 0),
    cancelled: integer(item.cancelled, "cancelled", 0),
  };
}

function parseHistoricalCoverage(value: unknown): HistoricalCoverage {
  const coverage = object(value, "coverage");
  return {
      provider_history: coverage.provider_history == null ? undefined : array(coverage.provider_history, "provider_history").map(parseProviderHistory),
      historical_matches: numeric(coverage.historical_matches, "historical_matches"),
      competitions_with_history: numeric(coverage.competitions_with_history, "competitions_with_history"),
      teams_with_10_matches: numeric(coverage.teams_with_10_matches, "teams_with_10_matches"),
      teams_below_10_matches: numeric(coverage.teams_below_10_matches, "teams_below_10_matches"),
      scheduled_fixtures: numeric(coverage.scheduled_fixtures, "scheduled_fixtures"),
      forecast_available: numeric(coverage.forecast_available, "forecast_available"),
      not_enough_history: numeric(coverage.not_enough_history, "not_enough_history"),
      forecast_refresh_pending: coverage.forecast_refresh_pending === undefined ? undefined : integer(coverage.forecast_refresh_pending, "forecast_refresh_pending", 0),
      forecast_refresh_complete: coverage.forecast_refresh_complete === undefined ? undefined : integer(coverage.forecast_refresh_complete, "forecast_refresh_complete", 0),
      mapping_failures: numeric(coverage.mapping_failures, "mapping_failures"),
      source_conflicts: numeric(coverage.source_conflicts, "source_conflicts"),
      missing_live_scores: numeric(coverage.missing_live_scores, "missing_live_scores"),
      fotmob_mapped: numeric(coverage.fotmob_mapped, "fotmob_mapped"),
      fotmob_unmapped: numeric(coverage.fotmob_unmapped, "fotmob_unmapped"),
      pitchapi_mapped: numeric(coverage.pitchapi_mapped, "pitchapi_mapped"),
      pitchapi_unmapped: numeric(coverage.pitchapi_unmapped, "pitchapi_unmapped"),
      fotmob_history: numeric(coverage.fotmob_history, "fotmob_history"),
      pitchapi_history: numeric(coverage.pitchapi_history, "pitchapi_history"),
      eligible_history: numeric(coverage.eligible_history, "eligible_history"),
      excluded_history: numeric(coverage.excluded_history, "excluded_history"),
      provisional_fixtures: numeric(coverage.provisional_fixtures, "provisional_fixtures"),
      verified_provider_matches: numeric(coverage.verified_provider_matches, "verified_provider_matches"),
      identity_conflicts: numeric(coverage.identity_conflicts, "identity_conflicts"),
      api_football_requests_used: numeric(coverage.api_football_requests_used, "api_football_requests_used"),
      api_football_remaining: numeric(coverage.api_football_remaining, "api_football_remaining"),
      api_football_exhausted: boolean(coverage.api_football_exhausted, "api_football_exhausted"),
      ...(coverage.provider_matchdays == null ? {} : { provider_matchdays: array(coverage.provider_matchdays, "provider_matchdays").map(parseProviderMatchdayCoverage) }),
      ...(coverage.soccerway_integrity == null ? {} : { soccerway_integrity: parseSoccerwayIntegrity(coverage.soccerway_integrity) }),
  };
}

function parseSoccerwayIntegrity(value: unknown): SoccerwayIntegritySummary {
  const item = object(value, "soccerway_integrity");
  const parseCounts = (raw: unknown, label: string): Record<string, number> => {
    const rec = object(raw ?? {}, label);
    const out: Record<string, number> = {};
    for (const [k, v] of Object.entries(rec)) {
      out[k] = numeric(v, `${label}.${k}`);
    }
    return out;
  };
  return {
    active_holds_by_reason: parseCounts(item.active_holds_by_reason, "active_holds_by_reason"),
    discovery_by_reason: parseCounts(item.discovery_by_reason, "discovery_by_reason"),
    ...(item.enrichment_by_category == null ? {} : { enrichment_by_category: parseCounts(item.enrichment_by_category, "enrichment_by_category") }),
    ...(item.rich_match_succeeded == null ? {} : { rich_match_succeeded: numeric(item.rich_match_succeeded, "rich_match_succeeded") }),
    ...(item.rich_match_errored == null ? {} : { rich_match_errored: numeric(item.rich_match_errored, "rich_match_errored") }),
    ...(item.coach_observations == null ? {} : { coach_observations: numeric(item.coach_observations, "coach_observations") }),
    ...(item.teams_with_coach == null ? {} : { teams_with_coach: numeric(item.teams_with_coach, "teams_with_coach") }),
    ...(item.distinct_coaches == null ? {} : { distinct_coaches: numeric(item.distinct_coaches, "distinct_coaches") }),
    ...(item.coach_conflicts == null ? {} : { coach_conflicts: numeric(item.coach_conflicts, "coach_conflicts") }),
    ...(item.coach_backlog_lineups == null ? {} : { coach_backlog_lineups: numeric(item.coach_backlog_lineups, "coach_backlog_lineups") }),
    ...(item.total_active_fixtures == null ? {} : { total_active_fixtures: numeric(item.total_active_fixtures, "total_active_fixtures") }),
    ...(item.mapped_fixtures == null ? {} : { mapped_fixtures: numeric(item.mapped_fixtures, "mapped_fixtures") }),
    ...(item.unmapped_fixtures == null ? {} : { unmapped_fixtures: numeric(item.unmapped_fixtures, "unmapped_fixtures") }),
    ...(item.distinct_observed_matches == null ? {} : { distinct_observed_matches: numeric(item.distinct_observed_matches, "distinct_observed_matches") }),
    ...(item.unbound_observed_matches == null ? {} : { unbound_observed_matches: numeric(item.unbound_observed_matches, "unbound_observed_matches") }),
    ...(item.stale_live_fixtures == null ? {} : { stale_live_fixtures: numeric(item.stale_live_fixtures, "stale_live_fixtures") }),
    ...(item.cohort_coverage == null ? {} : {
      cohort_coverage: Object.fromEntries(
        Object.entries(object(item.cohort_coverage, "cohort_coverage")).map(([k, v]) => {
          const rec = object(v, `cohort_coverage.${k}`);
          return [k, { total: numeric(rec.total, "total"), mapped: numeric(rec.mapped, "mapped") }];
        }),
      ),
    }),
    ...(item.latest_timing_seconds == null ? {} : { latest_timing_seconds: parseCounts(item.latest_timing_seconds, "latest_timing_seconds") }),
    ...(item.latest_convergence == null ? {} : { latest_convergence: object(item.latest_convergence, "latest_convergence") }),
    ...(item.latest_hybrid_acquisition == null ? {} : { latest_hybrid_acquisition: object(item.latest_hybrid_acquisition, "latest_hybrid_acquisition") }),
  };
}

function parseProviderMatchdayCoverage(value: unknown): ProviderMatchdayCoverage {
  const item = object(value, "provider_matchday");
  return {
    provider: text(item.provider, "provider"),
    matchday: text(item.matchday, "matchday"),
    source_count: item.source_count == null ? null : integer(item.source_count, "source_count", 0),
    acquired_count: integer(item.acquired_count, "acquired_count", 0),
    mapped_count: integer(item.mapped_count, "mapped_count", 0),
    unique_contribution: integer(item.unique_contribution, "unique_contribution", 0),
    missing_count: integer(item.missing_count, "missing_count", 0),
    canonical_missing_count: item.canonical_missing_count === undefined ? 0 : integer(item.canonical_missing_count, "canonical_missing_count", 0),
    recoverable_gaps: item.recoverable_gaps === undefined ? integer(item.missing_count, "missing_count", 0) : integer(item.recoverable_gaps, "recoverable_gaps", 0),
    coverage_pct: numeric(item.coverage_pct, "coverage_pct"),
    acquisition_pct: item.acquisition_pct == null ? null : numeric(item.acquisition_pct, "acquisition_pct"),
    mapping_pct: item.mapping_pct == null ? null : numeric(item.mapping_pct, "mapping_pct"),
    admission_blockers: array(item.admission_blockers ?? [], "admission_blockers").map((v, i) => text(v, `admission_blockers[${i}]`)),
    enumeration_status: text(item.enumeration_status, "enumeration_status"),
    last_successful_at: nullableText(item.last_successful_at, "last_successful_at"),
    last_duration_seconds: item.last_duration_seconds == null ? null : numeric(item.last_duration_seconds, "last_duration_seconds"),
    request_failures: integer(item.request_failures, "request_failures", 0),
    recovery_progress: text(item.recovery_progress, "recovery_progress"),
    ...(item.enriched_count === undefined ? {} : { enriched_count: integer(item.enriched_count, "enriched_count", 0) }),
    ...(item.coach_observations === undefined ? {} : { coach_observations: integer(item.coach_observations, "coach_observations", 0) }),
    ...(item.stats_coverage_pct === undefined ? {} : { stats_coverage_pct: item.stats_coverage_pct == null ? null : numeric(item.stats_coverage_pct, "stats_coverage_pct") }),
  };
}

type ProviderCapabilitySummary = {
  code: string;
  name: string;
  source_type: string;
  fetch_permission: string;
  canonical_permission: string;
  permitted: boolean;
  capabilities: Record<string, boolean>;
};

type ProviderCoverageOverviewRow = {
  provider: string;
  name: string;
  permitted: boolean;
  fetch_permission: string;
  canonical_permission: string;
  source_count: number | null;
  acquired_count: number;
  mapped_count: number;
  reference_canonical_count: number;
  canonical_mapped_count: number;
  canonical_missing_count: number;
  recoverable_gaps: number;
  blocked_count: number;
  unknown_count: number;
  unsupported_count: number;
  competition_total: number;
  competition_mapped: number;
  incorrect_mapping_count: number;
  recovered_count: number;
  acquisition_pct: number | null;
  mapping_pct: number | null;
  reference_coverage_pct: number | null;
  last_audit_at: string | null;
  last_duration_seconds: number | null;
};

type AllProvidersCoverageSummary = {
  reference_canonical_count: number;
  any_provider_mapped_count: number;
  unmapped_canonical_count: number;
  reference_coverage_pct: number | null;
  providers_count: number;
  open_gaps_count: number;
  recovered_count: number;
};

type ProviderCoverageGapItem = {
  gap_id: string;
  provider_code: string;
  gap_key: string;
  entity_kind: string;
  gap_type: string;
  matchday: string | null;
  country: string | null;
  competition_name: string | null;
  fixture_status: string | null;
  canonical_fixture_id: string | null;
  provider_match_id: string | null;
  provider_competition_id: string | null;
  status: string;
  failure_reason: string;
  next_action: string;
  evidence: Record<string, unknown>;
  attempted_methods: string[];
  attempt_count: number;
  retry_eligible: boolean;
  next_attempt_at: string | null;
  first_seen_at: string;
  last_seen_at: string;
  resolved_at: string | null;
};

type ProviderCoverageKnowledgeItem = {
  knowledge_id: string;
  provider_code: string;
  kind: string;
  scope_key: string;
  scope_kind: string;
  payload: Record<string, unknown>;
  evidence: Record<string, unknown>;
  status: string;
  requalified_count: number;
  recovered_count: number;
  updated_at: string;
};

export type ProviderCoverageResponse = {
  checkpoint?: string;
  scope: { provider: string; from_date: string; to_date: string; timezone: string; snapshot_at: string };
  providers: ProviderCapabilitySummary[];
  overview: { all_providers: AllProvidersCoverageSummary; providers: ProviderCoverageOverviewRow[] };
  gaps: { total: number; page: number; page_size: number; items: ProviderCoverageGapItem[] };
  activity: { status_counts: Record<string, number>; recent_runs: SyncRun[] };
  improvements: ProviderCoverageKnowledgeItem[];
};

export function parseProviderCoverage(value: unknown): ProviderCoverageResponse {
  const root = object(value, "provider coverage");
  const scopeObj = object(root.scope, "scope");
  const overviewObj = object(root.overview, "overview");
  const allObj = object(overviewObj.all_providers, "all_providers");
  const gapsObj = object(root.gaps, "gaps");
  const activityObj = object(root.activity, "activity");
  const checkpoint = parseCheckpoint(root.checkpoint);
  return {
    ...(checkpoint ? { checkpoint } : {}),
    scope: {
      provider: text(scopeObj.provider, "provider"),
      from_date: text(scopeObj.from_date, "from_date"),
      to_date: text(scopeObj.to_date, "to_date"),
      timezone: text(scopeObj.timezone, "timezone"),
      snapshot_at: text(scopeObj.snapshot_at, "snapshot_at"),
    },
    providers: array(root.providers ?? [], "providers").map((raw) => {
      const p = object(raw, "provider");
      const caps = object(p.capabilities ?? {}, "capabilities");
      const capabilities: Record<string, boolean> = {};
      for (const [k, v] of Object.entries(caps)) capabilities[k] = Boolean(v);
      return {
        code: text(p.code, "code"),
        name: text(p.name, "name"),
        source_type: text(p.source_type, "source_type"),
        fetch_permission: text(p.fetch_permission, "fetch_permission"),
        canonical_permission: text(p.canonical_permission, "canonical_permission"),
        permitted: boolean(p.permitted, "permitted"),
        capabilities,
      };
    }),
    overview: {
      all_providers: {
        reference_canonical_count: integer(allObj.reference_canonical_count, "reference_canonical_count", 0),
        any_provider_mapped_count: integer(allObj.any_provider_mapped_count, "any_provider_mapped_count", 0),
        unmapped_canonical_count: integer(allObj.unmapped_canonical_count, "unmapped_canonical_count", 0),
        reference_coverage_pct: allObj.reference_coverage_pct == null ? null : numeric(allObj.reference_coverage_pct, "reference_coverage_pct"),
        providers_count: integer(allObj.providers_count, "providers_count", 0),
        open_gaps_count: integer(allObj.open_gaps_count, "open_gaps_count", 0),
        recovered_count: integer(allObj.recovered_count, "recovered_count", 0),
      },
      providers: array(overviewObj.providers ?? [], "overview.providers").map((raw) => {
        const r = object(raw, "overview.provider");
        return {
          provider: text(r.provider, "provider"),
          name: text(r.name, "name"),
          permitted: boolean(r.permitted, "permitted"),
          fetch_permission: text(r.fetch_permission, "fetch_permission"),
          canonical_permission: text(r.canonical_permission, "canonical_permission"),
          source_count: r.source_count == null ? null : integer(r.source_count, "source_count", 0),
          acquired_count: integer(r.acquired_count, "acquired_count", 0),
          mapped_count: integer(r.mapped_count, "mapped_count", 0),
          reference_canonical_count: integer(r.reference_canonical_count, "reference_canonical_count", 0),
          canonical_mapped_count: integer(r.canonical_mapped_count, "canonical_mapped_count", 0),
          canonical_missing_count: integer(r.canonical_missing_count, "canonical_missing_count", 0),
          recoverable_gaps: integer(r.recoverable_gaps, "recoverable_gaps", 0),
          blocked_count: integer(r.blocked_count, "blocked_count", 0),
          unknown_count: integer(r.unknown_count, "unknown_count", 0),
          unsupported_count: integer(r.unsupported_count, "unsupported_count", 0),
          competition_total: integer(r.competition_total, "competition_total", 0),
          competition_mapped: integer(r.competition_mapped, "competition_mapped", 0),
          incorrect_mapping_count: integer(r.incorrect_mapping_count, "incorrect_mapping_count", 0),
          recovered_count: integer(r.recovered_count, "recovered_count", 0),
          acquisition_pct: r.acquisition_pct == null ? null : numeric(r.acquisition_pct, "acquisition_pct"),
          mapping_pct: r.mapping_pct == null ? null : numeric(r.mapping_pct, "mapping_pct"),
          reference_coverage_pct: r.reference_coverage_pct == null ? null : numeric(r.reference_coverage_pct, "reference_coverage_pct"),
          last_audit_at: nullableText(r.last_audit_at, "last_audit_at"),
          last_duration_seconds: r.last_duration_seconds == null ? null : numeric(r.last_duration_seconds, "last_duration_seconds"),
        };
      }),
    },
    gaps: {
      total: integer(gapsObj.total, "gaps.total", 0),
      page: integer(gapsObj.page, "gaps.page", 1),
      page_size: integer(gapsObj.page_size, "gaps.page_size", 1),
      items: array(gapsObj.items ?? [], "gaps.items").map((raw) => {
        const g = object(raw, "gap");
        return {
          gap_id: text(g.gap_id, "gap_id"),
          provider_code: text(g.provider_code, "provider_code"),
          gap_key: text(g.gap_key, "gap_key"),
          entity_kind: text(g.entity_kind, "entity_kind"),
          gap_type: text(g.gap_type, "gap_type"),
          matchday: nullableText(g.matchday, "matchday"),
          country: nullableText(g.country, "country"),
          competition_name: nullableText(g.competition_name, "competition_name"),
          fixture_status: nullableText(g.fixture_status, "fixture_status"),
          canonical_fixture_id: nullableText(g.canonical_fixture_id, "canonical_fixture_id"),
          provider_match_id: nullableText(g.provider_match_id, "provider_match_id"),
          provider_competition_id: nullableText(g.provider_competition_id, "provider_competition_id"),
          status: text(g.status, "status"),
          failure_reason: text(g.failure_reason, "failure_reason"),
          next_action: text(g.next_action, "next_action"),
          evidence: object(g.evidence ?? {}, "evidence"),
          attempted_methods: array(g.attempted_methods ?? [], "attempted_methods").map((v, i) => text(v, `attempted_methods[${i}]`)),
          attempt_count: integer(g.attempt_count, "attempt_count", 0),
          retry_eligible: boolean(g.retry_eligible, "retry_eligible"),
          next_attempt_at: nullableText(g.next_attempt_at, "next_attempt_at"),
          first_seen_at: text(g.first_seen_at, "first_seen_at"),
          last_seen_at: text(g.last_seen_at, "last_seen_at"),
          resolved_at: nullableText(g.resolved_at, "resolved_at"),
        };
      }),
    },
    activity: {
      status_counts: Object.fromEntries(Object.entries(object(activityObj.status_counts ?? {}, "status_counts")).map(([k, v]) => [k, integer(v, k, 0)])),
      recent_runs: array(activityObj.recent_runs ?? [], "recent_runs").map(parseSyncRun),
    },
    improvements: array(root.improvements ?? [], "improvements").map((raw) => {
      const k = object(raw, "improvement");
      return {
        knowledge_id: text(k.knowledge_id, "knowledge_id"),
        provider_code: text(k.provider_code, "provider_code"),
        kind: text(k.kind, "kind"),
        scope_key: text(k.scope_key, "scope_key"),
        scope_kind: text(k.scope_kind, "scope_kind"),
        payload: object(k.payload ?? {}, "payload"),
        evidence: object(k.evidence ?? {}, "evidence"),
        status: text(k.status, "status"),
        requalified_count: integer(k.requalified_count, "requalified_count", 0),
        recovered_count: integer(k.recovered_count, "recovered_count", 0),
        updated_at: text(k.updated_at, "updated_at"),
      };
    }),
  };
}

// The shared sync-run audit log (GET /v1/admin/sync-runs/history), paged by the backend.
export type SyncRunHistoryItem = SyncRun & { retryable: boolean };
export type SyncRunHistory = { items: SyncRunHistoryItem[]; page_size: number; total: number; next_cursor: string | null; checkpoint?: string; observed_at: string };

export function parseSyncRunHistory(value: unknown): SyncRunHistory {
  const envelope = object(value, "sync run history");
  const checkpoint = parseCheckpoint(envelope.checkpoint);
  return {
    items: array(envelope.items, "items").map((item) => ({ ...parseSyncRun(item), retryable: boolean(object(item, "item").retryable, "retryable") })),
    page_size: integer(envelope.page_size, "page_size", 1),
    total: integer(envelope.total, "total", 0),
    next_cursor: nullableText(envelope.next_cursor, "next_cursor"),
    observed_at: text(envelope.observed_at, "observed_at"),
    ...(checkpoint ? { checkpoint } : {}),
  };
}

// P05-02 provider monitoring. A null metric is unknown, never zero.
type LiveProviderCode = "fotmob" | "pitchapi" | "soccerway" | "soccervital" | "btfscores" | "api_football";
export type LiveProvider = {
  provider: LiveProviderCode;
  refresh: { tracked_resources: number; last_attempt_at: string | null; last_success_at: string | null; next_attempt_at: string | null; failing_resources: number; cooling_down: number } | null;
  observations: { last_new_observation_at: string | null; last_fetched_at: string | null; new_observations: number; fixtures_seen: number; unmatched_fixtures: number; match_state_changes: number } | null;
  associations: Record<string, number> | null;
  runs: { sync_type: SyncType; succeeded: number; failed: number; cancelled: number; active: number; last_finished_at: string | null; last_succeeded_at: string | null; last_heartbeat_at?: string | null };
  quota: { window_date: string; requests_used: number; remaining_requests: number | null; exhausted: boolean; deferred_until: string | null } | null;
  recovery: Record<string, number>;
  // PitchAPI live snapshot polling (gate 4); null when no enabled run fell in the window.
  live_snapshots: LiveSnapshotMetrics | null;
  // Soccerway live sessions (#505); null for other providers or with no session in the window.
  live_sessions: LiveSessionMetrics | null;
  post_match?: PostMatchCycle | null;
  events?: SoccerVitalEventHealth | null;
  live_reliability?: { handoffs: number; handoff_p50_seconds: number | null; handoff_p95_seconds: number | null; handoff_max_seconds: number | null; ends: Record<string, number> } | null;
  fixture_discovery?: Record<string, number> | null;
  // Live states the cross-provider resolver held from this provider (#505); null when it observes nothing.
  discrepancies: { open: number; score_conflicts: number; contradicted_finals: number; last_detected_at: string | null } | null;
};
export type SoccerVitalEventHealth = {
  last_event_fetch_at: string | null;
  matches_with_events: number;
  matches_empty: number;
  total_events: number;
  linked_matches: number;
  unlinked_matches: number;
  awaiting_review_matches: number;
  awaiting_repair_matches: number;
  served_matches: number;
  shadowed_matches: number;
  recent_failed_runs: number;
  recent_cancelled_runs: number;
  live_health_status: string;
};
// SoccerVital's daily retrieval of finished matches; null for other providers.
export type PostMatchCycle = {
  last_succeeded_at: string | null; last_matchday: string | null;
  last_run: {
    status: string; finished_at: string | null; error_message: string | null; stopped: string | null;
    competitions_examined: number | null; matches_discovered: number | null; matches_processed: number | null;
    matches_incomplete: number | null; matches_failed: number | null; events_stored: number | null;
    statistics_stored: number | null; backlog: number | null; expired_matches: number | null;
  } | null;
};
type LiveSessionMetrics = {
  max_discovery_candidates: number | null; newly_mapped: number | null;
  sessions: number; session_seconds: number; change_requests: number; failed_requests: number; listing_rereads: number;
  canonical_updates: number; max_covered_fixtures: number | null; change_lag_p50_seconds: number | null; change_lag_p95_seconds: number | null;
};
type LiveSnapshotMetrics = {
  runs: number; requests: number; successful: number; accepted: number; refused: number; canonical_updates: number;
  rate_limited: number; failed: number; stale_snapshots: number; max_snapshot_age_seconds: number | null;
  // Fallback mode: matches left to a fresh primary (FotMob or Soccerway), and matches polled because neither was.
  skipped_fotmob_fresh: number; fallback_polls: number;
};
export type LiveEventDelivery = {
  sample_limit: number; publications: number; clock_skew: number;
  p50_seconds: number | null; p95_seconds: number | null; max_seconds: number | null;
  pending: number; oldest_pending_seconds: number | null;
};
export type LiveSyncProviders = { window: string; observed_at: string; checkpoint?: string; delivery: LiveEventDelivery | null; configuration: { fotmob_enabled: boolean; pitchapi_enabled: boolean; pitchapi_live_enabled: boolean; soccerway_live_enabled: boolean; soccerway_automatic_backfill_enabled?: boolean; soccerway_manual_backfill_enabled?: boolean; soccerway_fixtures_enabled?: boolean; soccervital_enabled?: boolean; soccervital_live_enabled?: boolean; soccervital_sync_interval_seconds?: number; btfscores_enabled?: boolean; operational_sync_interval: string }; providers: LiveProvider[] };

function countRecord(value: unknown, field: string): Record<string, number> {
  return Object.fromEntries(Object.entries(object(value, field)).map(([key, entry]) => [key, integer(entry, `${field}.${key}`, 0)]));
}
function nullableObject<T>(value: unknown, parse: (item: Record<string, unknown>) => T, field: string): T | null {
  return value === null || value === undefined ? null : parse(object(value, field));
}

function parseLiveProvider(value: unknown): LiveProvider {
  const item = object(value, "provider");
  const runs = object(item.runs, "runs");
  return {
    provider: enumMember(item.provider, ["fotmob", "pitchapi", "soccerway", "soccervital", "btfscores", "api_football"] as const, "provider"),
    refresh: nullableObject(item.refresh, (refresh) => ({
      tracked_resources: integer(refresh.tracked_resources, "tracked_resources", 0), last_attempt_at: nullableText(refresh.last_attempt_at, "last_attempt_at"),
      last_success_at: nullableText(refresh.last_success_at, "last_success_at"), next_attempt_at: nullableText(refresh.next_attempt_at, "next_attempt_at"),
      failing_resources: integer(refresh.failing_resources, "failing_resources", 0), cooling_down: integer(refresh.cooling_down, "cooling_down", 0),
    }), "refresh"),
    observations: nullableObject(item.observations, (observations) => ({
      last_new_observation_at: nullableText(observations.last_new_observation_at, "last_new_observation_at"), last_fetched_at: nullableText(observations.last_fetched_at, "last_fetched_at"),
      new_observations: integer(observations.new_observations, "new_observations", 0), fixtures_seen: integer(observations.fixtures_seen, "fixtures_seen", 0),
      unmatched_fixtures: integer(observations.unmatched_fixtures, "unmatched_fixtures", 0), match_state_changes: integer(observations.match_state_changes, "match_state_changes", 0),
    }), "observations"),
    associations: item.associations === null ? null : countRecord(item.associations, "associations"),
    runs: {
      sync_type: text(runs.sync_type, "runs.sync_type") as SyncType, succeeded: integer(runs.succeeded, "succeeded", 0), failed: integer(runs.failed, "failed", 0),
      cancelled: integer(runs.cancelled, "cancelled", 0), active: integer(runs.active, "active", 0),
      last_finished_at: nullableText(runs.last_finished_at, "last_finished_at"), last_succeeded_at: nullableText(runs.last_succeeded_at, "last_succeeded_at"),
      last_heartbeat_at: runs.last_heartbeat_at === undefined ? null : nullableTimestamp(runs.last_heartbeat_at, "last_heartbeat_at"),
    },
    quota: nullableObject(item.quota, (quota) => ({
      window_date: text(quota.window_date, "window_date"), requests_used: integer(quota.requests_used, "requests_used", 0),
      remaining_requests: quota.remaining_requests === null ? null : integer(quota.remaining_requests, "remaining_requests", 0),
      exhausted: boolean(quota.exhausted, "exhausted"), deferred_until: nullableText(quota.deferred_until, "deferred_until"),
    }), "quota"),
    recovery: countRecord(item.recovery, "recovery"),
    live_snapshots: nullableObject(item.live_snapshots, (live) => ({
      runs: integer(live.runs, "live.runs", 0), requests: integer(live.requests, "live.requests", 0),
      successful: integer(live.successful, "live.successful", 0), accepted: integer(live.accepted, "live.accepted", 0),
      refused: integer(live.refused, "live.refused", 0), canonical_updates: integer(live.canonical_updates, "live.canonical_updates", 0),
      rate_limited: integer(live.rate_limited, "live.rate_limited", 0), failed: integer(live.failed, "live.failed", 0),
      stale_snapshots: integer(live.stale_snapshots, "live.stale_snapshots", 0),
      max_snapshot_age_seconds: live.max_snapshot_age_seconds === null || live.max_snapshot_age_seconds === undefined ? null : integer(live.max_snapshot_age_seconds, "live.max_snapshot_age_seconds", 0),
      skipped_fotmob_fresh: live.skipped_fotmob_fresh === undefined ? 0 : integer(live.skipped_fotmob_fresh, "live.skipped_fotmob_fresh", 0),
      fallback_polls: live.fallback_polls === undefined ? 0 : integer(live.fallback_polls, "live.fallback_polls", 0),
    }), "live_snapshots"),
    live_sessions: nullableObject(item.live_sessions, (live) => ({
      sessions: integer(live.sessions, "sessions.sessions", 0), session_seconds: integer(live.session_seconds, "sessions.session_seconds", 0),
      change_requests: integer(live.change_requests, "sessions.change_requests", 0), failed_requests: integer(live.failed_requests, "sessions.failed_requests", 0),
      listing_rereads: integer(live.listing_rereads, "sessions.listing_rereads", 0), canonical_updates: integer(live.canonical_updates, "sessions.canonical_updates", 0),
      max_covered_fixtures: optionalCount(live.max_covered_fixtures, "sessions.max_covered_fixtures"),
      max_discovery_candidates: optionalCount(live.max_discovery_candidates, "sessions.max_discovery_candidates"),
      newly_mapped: optionalCount(live.newly_mapped, "sessions.newly_mapped"),
      change_lag_p50_seconds: optionalCount(live.change_lag_p50_seconds, "sessions.change_lag_p50_seconds"),
      change_lag_p95_seconds: optionalCount(live.change_lag_p95_seconds, "sessions.change_lag_p95_seconds"),
    }), "live_sessions"),
    post_match: nullableObject(item.post_match, (cycle) => ({
      last_succeeded_at: nullableText(cycle.last_succeeded_at, "post_match.last_succeeded_at"),
      last_matchday: nullableText(cycle.last_matchday, "post_match.last_matchday"),
      last_run: nullableObject(cycle.last_run, (run) => ({
        status: text(run.status, "post_match.status"), finished_at: nullableText(run.finished_at, "post_match.finished_at"),
        error_message: nullableText(run.error_message, "post_match.error_message"), stopped: nullableText(run.stopped, "post_match.stopped"),
        competitions_examined: optionalCount(run.competitions_examined, "post_match.competitions_examined"),
        matches_discovered: optionalCount(run.matches_discovered, "post_match.matches_discovered"),
        matches_processed: optionalCount(run.matches_processed, "post_match.matches_processed"),
        matches_incomplete: optionalCount(run.matches_incomplete, "post_match.matches_incomplete"),
        matches_failed: optionalCount(run.matches_failed, "post_match.matches_failed"),
        events_stored: optionalCount(run.events_stored, "post_match.events_stored"),
        statistics_stored: optionalCount(run.statistics_stored, "post_match.statistics_stored"),
        backlog: optionalCount(run.backlog, "post_match.backlog"),
        expired_matches: optionalCount(run.expired_matches, "post_match.expired_matches"),
      }), "post_match.last_run"),
    }), "post_match"),
    events: nullableObject(item.events, (ev) => ({
      last_event_fetch_at: nullableText(ev.last_event_fetch_at, "events.last_event_fetch_at"),
      matches_with_events: integer(ev.matches_with_events, "events.matches_with_events", 0),
      matches_empty: integer(ev.matches_empty, "events.matches_empty", 0),
      total_events: integer(ev.total_events, "events.total_events", 0),
      linked_matches: integer(ev.linked_matches, "events.linked_matches", 0),
      unlinked_matches: integer(ev.unlinked_matches, "events.unlinked_matches", 0),
      awaiting_review_matches: integer(ev.awaiting_review_matches, "events.awaiting_review_matches", 0),
      awaiting_repair_matches: integer(ev.awaiting_repair_matches, "events.awaiting_repair_matches", 0),
      served_matches: integer(ev.served_matches, "events.served_matches", 0),
      shadowed_matches: integer(ev.shadowed_matches, "events.shadowed_matches", 0),
      recent_failed_runs: integer(ev.recent_failed_runs, "events.recent_failed_runs", 0),
      recent_cancelled_runs: integer(ev.recent_cancelled_runs, "events.recent_cancelled_runs", 0),
      live_health_status: text(ev.live_health_status, "events.live_health_status"),
    }), "events"),
    live_reliability: nullableObject(item.live_reliability, (live) => ({
      handoffs: integer(live.handoffs, "reliability.handoffs", 0),
      handoff_p50_seconds: nullableSeconds(live.handoff_p50_seconds, "reliability.handoff_p50_seconds"),
      handoff_p95_seconds: nullableSeconds(live.handoff_p95_seconds, "reliability.handoff_p95_seconds"),
      handoff_max_seconds: nullableSeconds(live.handoff_max_seconds, "reliability.handoff_max_seconds"),
      ends: countRecord(live.ends, "reliability.ends"),
    }), "live_reliability"),
    fixture_discovery: item.fixture_discovery === null || item.fixture_discovery === undefined
      ? null : countRecord(item.fixture_discovery, "fixture discovery"),
    discrepancies: nullableObject(item.discrepancies, (held) => ({
      open: integer(held.open, "discrepancies.open", 0), score_conflicts: integer(held.score_conflicts, "discrepancies.score_conflicts", 0),
      contradicted_finals: integer(held.contradicted_finals, "discrepancies.contradicted_finals", 0),
      last_detected_at: nullableText(held.last_detected_at, "discrepancies.last_detected_at"),
    }), "discrepancies"),
  };
}

// A whole-number metric that the provider may not have recorded (null), rounded from SQL numerics.
function nullableSeconds(value: unknown, field: string): number | null {
  if (value === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) throw new Error(`Invalid ${field}`);
  return value;
}

function optionalCount(value: unknown, field: string): number | null {
  return value === null || value === undefined ? null : integer(typeof value === "number" ? Math.round(value) : value, field, 0);
}

export function parseLiveSyncProviders(value: unknown): LiveSyncProviders {
  const envelope = object(value, "live sync providers");
  const configuration = object(envelope.configuration, "configuration");
  const checkpoint = parseCheckpoint(envelope.checkpoint);
  return {
    window: text(envelope.window, "window"), observed_at: text(envelope.observed_at, "observed_at"),
    configuration: {
      fotmob_enabled: boolean(configuration.fotmob_enabled, "fotmob_enabled"),
      pitchapi_enabled: boolean(configuration.pitchapi_enabled, "pitchapi_enabled"),
      pitchapi_live_enabled: configuration.pitchapi_live_enabled === undefined ? false : boolean(configuration.pitchapi_live_enabled, "pitchapi_live_enabled"),
      soccerway_live_enabled: configuration.soccerway_live_enabled === undefined ? false : boolean(configuration.soccerway_live_enabled, "soccerway_live_enabled"),
      ...(configuration.soccerway_automatic_backfill_enabled === undefined ? {} : { soccerway_automatic_backfill_enabled: boolean(configuration.soccerway_automatic_backfill_enabled, "soccerway_automatic_backfill_enabled") }),
      ...(configuration.soccerway_manual_backfill_enabled === undefined ? {} : { soccerway_manual_backfill_enabled: boolean(configuration.soccerway_manual_backfill_enabled, "soccerway_manual_backfill_enabled") }),
      ...(configuration.soccerway_fixtures_enabled === undefined ? {} : { soccerway_fixtures_enabled: boolean(configuration.soccerway_fixtures_enabled, "soccerway_fixtures_enabled") }),
      ...(configuration.soccervital_enabled === undefined ? {} : { soccervital_enabled: boolean(configuration.soccervital_enabled, "soccervital_enabled") }),
      ...(configuration.soccervital_live_enabled === undefined ? {} : { soccervital_live_enabled: boolean(configuration.soccervital_live_enabled, "soccervital_live_enabled") }),
      ...(configuration.soccervital_sync_interval_seconds === undefined ? {} : { soccervital_sync_interval_seconds: integer(configuration.soccervital_sync_interval_seconds, "soccervital_sync_interval_seconds", 0) }),
      ...(configuration.btfscores_enabled === undefined ? {} : { btfscores_enabled: boolean(configuration.btfscores_enabled, "btfscores_enabled") }),
      operational_sync_interval: text(configuration.operational_sync_interval, "operational_sync_interval"),
    },
    providers: array(envelope.providers, "providers").map(parseLiveProvider),
    delivery: nullableObject(envelope.delivery, (delivery) => ({
      sample_limit: integer(delivery.sample_limit, "delivery.sample_limit", 1),
      publications: integer(delivery.publications, "delivery.publications", 0),
      clock_skew: integer(delivery.clock_skew, "delivery.clock_skew", 0),
      p50_seconds: nullableNumber(delivery.p50_seconds, "delivery.p50_seconds"),
      p95_seconds: nullableNumber(delivery.p95_seconds, "delivery.p95_seconds"),
      max_seconds: nullableNumber(delivery.max_seconds, "delivery.max_seconds"),
      pending: integer(delivery.pending, "delivery.pending", 0),
      oldest_pending_seconds: nullableNumber(delivery.oldest_pending_seconds, "delivery.oldest_pending_seconds"),
    }), "delivery"),
    ...(checkpoint ? { checkpoint } : {}),
  };
}

// Manual settlement scope preview (GET /v1/admin/external-settlement/preview).
export type SettlementScope = { from_date?: string; date?: string; source?: string };
export type SettlementPreview = SettlementScope & { total: number; settled: number; voided: number; eligible: number; pending: number; blocked: Record<string, number> };

export function parseSettlementPreview(value: unknown): SettlementPreview {
  const item = object(value, "settlement preview");
  const scope = Object.fromEntries((["from_date", "date", "source"] as const).filter((key) => typeof item[key] === "string").map((key) => [key, item[key] as string]));
  return {
    ...scope, total: integer(item.total, "total", 0), settled: integer(item.settled, "settled", 0), voided: integer(item.voided, "voided", 0),
    eligible: integer(item.eligible, "eligible", 0), pending: integer(item.pending, "pending", 0), blocked: countRecord(item.blocked, "blocked"),
  };
}

// Market Readiness selector (GET /v1/admin/market-readiness/scopes).
export type MarketScopeSeason = { season_id: string; start_date: string | null; end_date: string | null };
export type MarketScopeCompetition = { competition_id: string; name: string; country: string | null; seasons: MarketScopeSeason[] };

// The selector shows the first matches; matched and has_more say whether the
// search must be narrowed to reach the rest.
export type MarketScopes = { competitions: MarketScopeCompetition[]; matched: number; has_more: boolean };

export function parseMarketScopes(value: unknown): MarketScopes {
  const envelope = object(value, "market scopes");
  const competitions = parseMarketScopeCompetitions(envelope.competitions);
  return {
    competitions,
    matched: envelope.matched === undefined ? competitions.length : integer(envelope.matched, "matched", competitions.length),
    has_more: envelope.has_more === undefined ? false : boolean(envelope.has_more, "has_more"),
  };
}

function parseMarketScopeCompetitions(value: unknown): MarketScopeCompetition[] {
  return array(value, "competitions").map((entry) => {
    const item = object(entry, "competition");
    return {
      competition_id: text(item.competition_id, "competition_id"), name: text(item.name, "name"),
      country: item.country === null || item.country === undefined ? null : text(item.country, "country"),
      seasons: array(item.seasons, "seasons").map((season) => {
        const row = object(season, "season");
        return { season_id: text(row.season_id, "season_id"), start_date: nullableText(row.start_date ?? null, "start_date"), end_date: nullableText(row.end_date ?? null, "end_date") };
      }),
    };
  });
}

function parseProviderHistory(value: unknown): ProviderHistoryProgress {
  const item = object(value, "provider history");
  const provider = text(item.provider, "provider");
  if (provider !== "fotmob" && provider !== "pitchapi") throw new Error("invalid history provider");
  return {
    provider,
    pending: integer(item.pending, "pending", 0), running: integer(item.running, "running", 0),
    completed: integer(item.completed, "completed", 0), failed: integer(item.failed, "failed", 0),
    deferred: integer(item.deferred, "deferred", 0),
    oldest_pending_observed_at: nullableTimestamp(item.oldest_pending_observed_at, "oldest_pending_observed_at"),
    completions_24_hours: integer(item.completions_24_hours, "completions_24_hours", 0),
    observed_seconds: nonNegativeNumber(item.observed_seconds, "observed_seconds"),
    requests_used: integer(item.requests_used, "requests_used", 0),
    historical_requests_used: integer(item.historical_requests_used, "historical_requests_used", 0),
    remaining_requests: item.remaining_requests === null ? null : integer(item.remaining_requests, "remaining_requests", 0),
    exhausted: boolean(item.exhausted, "exhausted"),
    deferred_until: nullableTimestamp(item.deferred_until, "deferred_until"),
    completions_per_hour: item.completions_per_hour === null ? null : nonNegativeNumber(item.completions_per_hour, "completions_per_hour"),
    estimated_drain_hours: item.estimated_drain_hours === null ? null : nonNegativeNumber(item.estimated_drain_hours, "estimated_drain_hours"),
  };
}

function nonNegativeNumber(value: unknown, field: string): number {
  const result = numeric(value, field);
  if (result < 0) throw new Error(`${field} must be non-negative`);
  return result;
}

function nullableTimestamp(value: unknown, field: string): string | null {
  return value === null ? null : timestamp(value, field);
}

function timestamp(value: unknown, field: string): string {
  const result = text(value, field);
  if (!/T.*(?:Z|[+-]\d{2}:\d{2})$/.test(result) || !Number.isFinite(Date.parse(result))) throw new Error(`${field} must be a timestamp with a timezone`);
  return result;
}

function parseFixtureStatus(value: unknown): Fixture["status"] {
  const status = fixtureStatuses.find((status) => status === value);
  if (status === undefined) throw new Error("invalid fixture status");
  return status;
}

function parseCompetition(value: unknown): Competition {
  const item = object(value, "competition");
  const availability = object(item.availability, "availability");
  return {
    id: text(item.id, "id"),
    name: text(item.name, "name"),
    country: text(item.country, "country"),
    continent: text(item.continent, "continent"),
    division: item.division === null ? null : numeric(item.division, "division"),
    type: text(item.type, "type") as Competition["type"],
    season: text(item.season, "season"),
    availability: {
      fixtures: boolean(availability.fixtures, "fixtures"),
      results: boolean(availability.results, "results"),
      standings: boolean(availability.standings, "standings"),
      h2h: boolean(availability.h2h, "h2h"),
      forecast: boolean(availability.forecast, "forecast"),
      xg: boolean(availability.xg, "xg"),
      team_stats: boolean(availability.team_stats, "team_stats"),
    },
    availability_status: text(item.availability_status, "availability_status"),
    sources: stringArrayRecord(item.sources, "sources"),
  };
}

function parseFixture(value: unknown): Fixture {
  const item = object(value, "fixture");
  return {
    id: text(item.id, "id"),
    kickoff_at: timestamp(item.kickoff_at, "kickoff_at"),
    status: parseFixtureStatus(item.status),
    home: parseTeam(item.home),
    away: parseTeam(item.away),
    ...parseFixtureResult(item),
    venue: nullableText(item.venue, "venue"),
    round: nullableText(item.round, "round"),
    forecast_availability: text(item.forecast_availability, "forecast_availability"),
    forecast: item.forecast === null ? null : parseForecastSummary(item.forecast),
    provider: item.provider === undefined ? null : nullableText(item.provider, "provider"),
    provider_status: item.provider_status === undefined ? null : nullableText(item.provider_status, "provider_status"),
    match_minute: item.match_minute === undefined ? null : nullableNumber(item.match_minute, "match_minute"),
    added_time: item.added_time === undefined ? null : nullableNumber(item.added_time, "added_time"),
    period: item.period === undefined ? null : nullableText(item.period, "period"),
    last_successful_update: item.last_successful_update === undefined ? null : nullableTimestamp(item.last_successful_update, "last_successful_update"),
    freshness: parseFreshness(item.freshness),
    stale: item.stale === undefined ? false : boolean(item.stale, "stale"),
    ...parseLifecycle(item),
    ...(isScoreAvailability(item.score_availability) ? { score_availability: item.score_availability } : {}),
    goal_scorers: item.goal_scorers === undefined ? [] : array(item.goal_scorers, "goal_scorers").map(parseLiveEvent),
    rivalry: parseFixtureRivalry(item.rivalry),
    ...(item.high_probability_markets === undefined ? {} : { high_probability_markets: parseHighProbabilitySummary(item.high_probability_markets) }),
    ...(item.goal_scoring_outlook === undefined ? {} : { goal_scoring_outlook: parseGoalScoringOutlook(item.goal_scoring_outlook) }),
    version: item.version === undefined ? 0 : integer(item.version, "version", 0),
    stale_after: item.stale_after === undefined ? null : nullableTimestamp(item.stale_after, "stale_after"),
    ...(isFixtureVisibility(item.visibility) ? { visibility: item.visibility } : {}),
  };
}

/** An absent field is an older API without the registry; both mean "no rivalry". */
export function parseFixtureRivalry(value: unknown): FixtureRivalry | null {
  if (value === undefined || value === null) return null;
  const item = object(value, "rivalry");
  return {
    id: text(item.id, "rivalry.id"),
    name: text(item.name, "rivalry.name"),
    kind: oneOf(item.kind, "rivalry.kind", rivalryKinds),
    types: array(item.types, "rivalry.types").map((type) => oneOf(type, "rivalry.types", rivalryTypes)),
    summary: text(item.summary, "rivalry.summary"),
  };
}

// The API derives the lifecycle. Responses from builds before it carried only
// RESULT_OVERDUE for a past unresolved fixture, so the stored status is the fallback.
function parseLifecycle(item: Record<string, unknown>): Pick<Fixture, "lifecycle_state" | "recovery_blocker"> {
  const blocker = recoveryBlockers.find((value) => value === item.recovery_blocker);
  const served = fixtureLifecycles.find((value) => value === item.lifecycle_state);
  if (served) return { lifecycle_state: served, ...(served === "RECOVERY_BLOCKED" && blocker ? { recovery_blocker: blocker } : {}) };
  if (item.lifecycle_state !== undefined && item.lifecycle_state !== "RESULT_OVERDUE") throw new Error("Invalid lifecycle_state");
  if (item.lifecycle_state === "RESULT_OVERDUE") return { lifecycle_state: "AWAITING_RESULT" };
  const status = parseFixtureStatus(item.status);
  if (status === "SCHEDULED") return { lifecycle_state: "UPCOMING" };
  if (status === "FINISHED" || status === "AWARDED") return { lifecycle_state: "FINISHED" };
  if (status === "POSTPONED" || status === "CANCELLED" || status === "ABANDONED") return { lifecycle_state: "NOT_PLAYED" };
  return { lifecycle_state: status === "LIVE" || status === "HALF_TIME" ? "LIVE" : "AWAITING_RESULT" };
}

function parseFixtureResult(item: Record<string, unknown>): Pick<Fixture, "home_score" | "away_score" | "result_score_basis"> {
  return {
    home_score: nullableNumber(item.home_score, "home_score"),
    away_score: nullableNumber(item.away_score, "away_score"),
    result_score_basis: nullableText(item.result_score_basis ?? null, "result_score_basis"),
  };
}

function parseLiveEvent(value: unknown): LiveEvent {
  const item = object(value, "live event");
  const side = item.team_side === null ? null : text(item.team_side, "team_side");
  if (side !== null && side !== "HOME" && side !== "AWAY") throw new Error("invalid team_side");
  return {
    id: text(item.id, "id"), type: text(item.type, "type"),
    team_id: nullableText(item.team_id, "team_id"), team_side: side,
    player_id: nullableText(item.player_id, "player_id"), player_name: nullableText(item.player_name, "player_name"),
    minute: nullableNumber(item.minute, "minute"), added_time: nullableNumber(item.added_time, "added_time"),
    period: nullableText(item.period, "period"), own_goal: boolean(item.own_goal, "own_goal"),
    penalty: boolean(item.penalty, "penalty"), disallowed: boolean(item.disallowed, "disallowed"),
    provider: text(item.provider, "provider"),
  };
}

function parseLiveStatistic(value: unknown): LiveStatistic {
  const item = object(value, "live statistic");
  return { metric: text(item.metric, "metric"), label: text(item.label, "label"), period: text(item.period, "period"), home: nullableNumber(item.home, "home"), away: nullableNumber(item.away, "away"), unit: text(item.unit, "unit"), original_field: text(item.original_field, "original_field"), available: boolean(item.available, "available") };
}

function parseLiveSource(value: unknown): LiveSource {
  const item = object(value, "live source");
  const ordering = item.ordering_basis ?? "UNKNOWN";
  if (ordering !== "UNKNOWN" && ordering !== "MATCH_CLOCK" && ordering !== "PROVIDER_TIMESTAMP") throw new Error("invalid live ordering_basis");
  return { source_updated_at: item.source_updated_at === undefined ? null : nullableTimestamp(item.source_updated_at, "source_updated_at"), ordering_basis: ordering, freshness: parseFreshness(item.freshness), provider: text(item.provider, "provider"), provider_match_id: text(item.provider_match_id, "provider_match_id"), observed_at: timestamp(item.observed_at, "observed_at"), last_fetched_at: timestamp(item.last_fetched_at, "last_fetched_at"), stale: boolean(item.stale, "stale") };
}

const standingScopes = ["LEAGUE", "LEAGUE_PHASE", "GROUP"] as const;

function parseTeamStanding(value: unknown): TeamStanding {
  const item = object(value, "standing");
  const position = numeric(item.position, "position");
  if (!Number.isInteger(position) || position <= 0) {
    throw new Error("standing position must be a positive integer");
  }
  const standing: TeamStanding = {
    position,
    label: text(item.label, "label"),
    scope: oneOf(item.scope, "scope", standingScopes),
  };
  if (item.group !== undefined && item.group !== null && item.group !== "") {
    standing.group = text(item.group, "group");
  }
  return standing;
}

function parseTeam(value: unknown): Team {
  const item = object(value, "team");
  const team: Team = { id: text(item.id, "id"), name: text(item.name, "name"), crest_url: nullableText(item.crest_url, "crest_url") };
  if (item.standing !== undefined && item.standing !== null) {
    team.standing = parseTeamStanding(item.standing);
  }
  return team;
}

function parseForecastSummary(value: unknown): ForecastSummary {
  const item = object(value, "forecast summary");
  return {
    id: text(item.id, "id"),
    expected_home_goals: numeric(item.expected_home_goals, "expected_home_goals"),
    expected_away_goals: numeric(item.expected_away_goals, "expected_away_goals"),
    probabilities: probabilityRecord(item.probabilities, "probabilities"),
  };
}

function parseStanding(value: unknown): Standing {
  const item = object(value, "standing");
  return {
    position: numeric(item.position, "position"), team_id: text(item.team_id, "team_id"),
    team: text(item.team, "team"), played: numeric(item.played, "played"),
    won: numeric(item.won, "won"), drawn: numeric(item.drawn, "drawn"),
    lost: numeric(item.lost, "lost"), goals_for: numeric(item.goals_for, "goals_for"),
    goals_against: numeric(item.goals_against, "goals_against"),
    goal_difference: numeric(item.goal_difference, "goal_difference"), points: numeric(item.points, "points"),
    ...(item.basis === undefined ? {} : {
      source_provider: text(item.source_provider, "source_provider"),
      basis: oneOf(item.basis, "basis", ["PROVIDER_TABLE", "CALCULATED_FROM_RESULTS"] as const),
      rules: oneOf(item.rules, "rules", ["PROVIDER_REPORTED", "DEFAULT_POINTS_UNVERIFIED_RULES"] as const),
    }),
  };
}

function object(value: unknown, field: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw new Error(`${field} must be an object`);
  return value as Record<string, unknown>;
}
function array(value: unknown, field: string): unknown[] {
  if (!Array.isArray(value)) throw new Error(`${field} must be an array`);
  return value;
}
function text(value: unknown, field: string): string {
  if (typeof value !== "string" || value.length === 0) throw new Error(`${field} must be text`);
  return value;
}
function nullableText(value: unknown, field: string): string | null {
  return value === null ? null : text(value, field);
}
function numeric(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new Error(`${field} must be finite`);
  return value;
}
function integer(value: unknown, field: string, minimum: number): number {
  const result = numeric(value, field);
  if (!Number.isInteger(result) || result < minimum) throw new Error(`${field} must be an integer of at least ${minimum}`);
  return result;
}
function nullableNumber(value: unknown, field: string): number | null {
  return value === null ? null : numeric(value, field);
}
function probability(value: unknown, field: string): number {
  const result = numeric(value, field);
  if (result < 0 || result > 1) throw new Error(`${field} must be in [0,1]`);
  return result;
}
function boolean(value: unknown, field: string): boolean {
  if (typeof value !== "boolean") throw new Error(`${field} must be boolean`);
  return value;
}
function probabilityRecord(value: unknown, field: string): Record<string, number> {
  return Object.fromEntries(Object.entries(object(value, field)).map(([key, entry]) => [key, probability(entry, `${field}.${key}`)]));
}
function booleanRecord(value: unknown, field: string): Record<string, boolean> {
  return Object.fromEntries(Object.entries(object(value, field)).map(([key, entry]) => [key, boolean(entry, `${field}.${key}`)]));
}
function stringArrayRecord(value: unknown, field: string): Record<string, string[]> {
  return Object.fromEntries(Object.entries(object(value, field)).map(([key, entry]) => [key, array(entry, `${field}.${key}`).map((item) => text(item, `${field}.${key}`))]));
}

type ForecastRevision = {
  forecast_id: string; fixture_id: string; issued_at: string; football_cutoff: string; knowledge_cutoff: string;
  forecast_horizon: string; supersedes_forecast_id: string | null; model_id: string; artifact_sha256: string;
  predictive_input_snapshot_sha256: string; context_snapshot_sha256: string; payload_sha256: string;
  revision_reason_codes: string[]; new_information_ids: string[]; probability_payload: Forecast;
};

export function parseForecastHistory(value: unknown): ForecastRevision[] {
  const envelope = object(value, "forecast history");
  return array(envelope.forecasts, "forecasts").map((value) => {
    const item = object(value, "forecast revision");
    const model = text(item.model_id, "model_id");
    const checksum = (field: string) => { const value = text(item[field], field); if (!/^[0-9a-f]{64}$/.test(value)) throw new Error(`invalid ${field}`); return value; };
    const id = text(item.forecast_id, "forecast_id");
    const fixture = text(item.fixture_id, "fixture_id");
    const issued = timestamp(item.issued_at, "issued_at"), football = timestamp(item.football_cutoff, "football_cutoff"), knowledge = timestamp(item.knowledge_cutoff, "knowledge_cutoff");
    const payload = object(item.probability_payload, "probability_payload");
    return {
      forecast_id: id, fixture_id: fixture, issued_at: issued, football_cutoff: football, knowledge_cutoff: knowledge,
      forecast_horizon: text(item.forecast_horizon, "forecast_horizon"), supersedes_forecast_id: nullableText(item.supersedes_forecast_id, "supersedes_forecast_id"),
      model_id: model, artifact_sha256: checksum("artifact_sha256"), predictive_input_snapshot_sha256: checksum("predictive_input_snapshot_sha256"),
      context_snapshot_sha256: checksum("context_snapshot_sha256"), payload_sha256: checksum("payload_sha256"),
      revision_reason_codes: array(item.revision_reason_codes, "revision_reason_codes").map((value) => text(value, "revision reason")),
      new_information_ids: array(item.new_information_ids, "new_information_ids").map((value) => text(value, "information ID")),
      probability_payload: parseForecast({ ...payload, id, fixture_id: fixture, model_label: "MVP_FORECAST", model_algorithm_version: model,
        created_at: issued, football_cutoff: football, knowledge_cutoff: knowledge, knowledge_mode: "bitemporal", publication_mode: "MVP_OWNER_AUTHORIZED" }),
    };
  });
}

function parseFreshness(value: unknown): "UNKNOWN" | "FRESH" | "STALE" {
  if (value === undefined) return "UNKNOWN";
  if (value !== "UNKNOWN" && value !== "FRESH" && value !== "STALE") throw new Error("invalid freshness");
  return value;
}

function parseComparisonStatus(value: unknown): ExternalPrediction["comparison_status"] {
  if (value === undefined) return undefined;
  const status = text(value, "comparison_status");
  if (!["READY", "PENDING", "FAILED", "UNSUPPORTED", "NO_FORECAST", "UNMATCHED", "QUARANTINED"].includes(status)) throw new Error("invalid comparison_status");
  return status as ExternalPrediction["comparison_status"];
}

export type ExternalConsensus = { id: string; fixture: string; market: string; kickoff: string; selection: string; count: number; total: number; agreement: ExternalPrediction["agreement"]; conflicting_sources: number };
type ExternalPredictionArchive = { predictions: ExternalPrediction[]; consensus: ExternalConsensus[]; checkpoint?: string };
type ExternalPredictionPage = ExternalPredictionArchive & { pagination: Pagination };

function parseAgreement(value: unknown): ExternalPrediction["agreement"] {
  const agreement = text(value, "agreement");
  if (!["AGREES", "WEAK_SUPPORT", "DISAGREES", "UNABLE_TO_EVALUATE"].includes(agreement)) throw new Error("invalid agreement");
  return agreement as ExternalPrediction["agreement"];
}

export function parsePredictionPage(value: unknown): ExternalPredictionPage {
  const envelope = object(value, "prediction page");
  const archive = parsePredictionArchive(value);
  const pagination = parsePagination(envelope.pagination);
  if (archive.predictions.length > pagination.page_size) throw new Error("prediction page exceeds row bound");
  return { ...archive, pagination };
}

function parsePredictionArchive(value: unknown): ExternalPredictionArchive {
  const envelope = object(value, "prediction archive");
  const predictions = parsePredictions(value);
  const consensus = array(envelope.consensus, "consensus").map((entry) => {
    const item = object(entry, "consensus item");
    const count = integer(item.count, "count", 2), total = integer(item.total, "total", 2);
    if (count > total || count * 2 <= total) throw new Error("invalid consensus majority");
    return { id: text(item.id, "id"), fixture: text(item.fixture, "fixture"), market: text(item.market, "market"), kickoff: timestamp(item.kickoff, "kickoff"), selection: text(item.selection, "selection"), count, total, agreement: parseAgreement(item.agreement), conflicting_sources: integer(item.conflicting_sources, "conflicting_sources", 0) };
  });
  const checkpoint = parseCheckpoint(envelope.checkpoint);
  return { predictions, consensus, ...(checkpoint ? { checkpoint } : {}) };
}

export type ExternalSourceSummary = {
  code: string;
  name: string;
  tracked_selections: number;
};

function parseExternalSourceSummary(value: unknown): ExternalSourceSummary {
  const item = object(value, "external source summary");
  return {
    code: text(item.code, "code"),
    name: text(item.name, "name"),
    tracked_selections: integer(item.tracked_selections, "tracked_selections", 0),
  };
}

// One bounded chunk of the selected archive scope. total counts the whole scope
// at as_of; next_cursor continues it. Only the first chunk carries consensus.
export type ExternalPredictionChunk = {
  predictions: ExternalPrediction[]; consensus: ExternalConsensus[] | null; checkpoint?: string;
  consensus_unavailable?: boolean; sources?: ExternalSourceSummary[];
  total: number; next_cursor: string | null; as_of: string;
};

export function parsePredictionChunk(value: unknown): ExternalPredictionChunk {
  const envelope = object(value, "prediction chunk");
  const first = envelope.consensus !== undefined;
  const archive = parsePredictionArchive(first ? value : { ...envelope, consensus: [] });
  const total = integer(envelope.total, "total", 0);
  if (archive.predictions.length > total) throw new Error("chunk exceeds its total");
  const sources = envelope.sources === undefined
    ? undefined
    : array(envelope.sources, "sources").map(parseExternalSourceSummary);
  return {
    predictions: archive.predictions, consensus: first ? archive.consensus : null,
    ...(archive.checkpoint ? { checkpoint: archive.checkpoint } : {}),
    ...(envelope.consensus_unavailable === undefined ? {} : { consensus_unavailable: boolean(envelope.consensus_unavailable, "consensus_unavailable") }),
    ...(sources ? { sources } : {}),
    total, next_cursor: nullableText(envelope.next_cursor, "next_cursor"), as_of: timestamp(envelope.as_of, "as_of"),
  };
}

function parseExternalIdentity(item: Record<string, unknown>) {
  return {
    source_code: item.source_code === undefined ? undefined : text(item.source_code, "source_code"),
    fixture_identity_status: item.fixture_identity_status === undefined ? undefined : nullableText(item.fixture_identity_status, "fixture_identity_status"),
    source_date_status: item.source_date_status === undefined ? undefined : text(item.source_date_status, "source_date_status"),
    source_revision_conflict: item.source_revision_conflict === undefined ? undefined : boolean(item.source_revision_conflict, "source_revision_conflict"),
  };
}

export const MARKET_STATUSES = ["SUPPORTED", "SHADOW", "ENGINEERING_READY", "RESEARCH_REQUIRED", "DATA_COLLECTION_REQUIRED", "INSUFFICIENT_HISTORY", "INSUFFICIENT_PLAYER_DATA", "SEMANTIC_MISMATCH", "BLOCKED"] as const;
export const MARKET_GROUPS = ["GOALS", "PERIODS", "CORNERS", "CARDS", "TEAM_STATISTICS", "PLAYERS", "JOINT"] as const;
export type MarketScope = { competition_id: string; season_id: string; knowledge_cutoff: string };
type MarketDiagnostic = {
  market_id: string; group: typeof MARKET_GROUPS[number]; semantic_version: string; definition_sha256: string;
  status: typeof MARKET_STATUSES[number]; unavailable_reason: string | null; next_action: string;
  source_compatibility: string; unqualified_inputs: string[];
  model_id: string | null; model_version: string | null; model_artifact_sha256: string | null; model_role: string | null;
  evaluation_status: string; publication_status: string; publication_eligible: boolean;
};
export type MarketCapabilitySummary = MarketScope & {
  contract: "MarketCapabilitySummary"; contract_version: "1"; recorded_at: string; read_only: "on";
  authoritative: false; automatic_promotion: false; monitoring_scope: string; new_market_settlement: string;
  limitations: string[]; markets: MarketDiagnostic[];
  provider_candidates: { provider: string; resource: string; availability: string }[];
};

function enumMember<T extends string>(value: unknown, values: readonly T[], field: string): T {
  const result = values.find((candidate) => candidate === value);
  if (result === undefined) throw new Error(`invalid ${field}`);
  return result;
}
function marketDigest(value: unknown): string | null {
  const result = nullableText(value, "model_artifact_sha256");
  if (result !== null && !/^[0-9a-f]{64}$/.test(result)) throw new Error("invalid market checksum");
  return result;
}
function parseMarketDiagnostic(value: unknown): MarketDiagnostic {
  const item = object(value, "market diagnostic");
  const definition = marketDigest(item.definition_sha256);
  if (!definition) throw new Error("missing market checksum");
  const id = text(item.market_id, "market_id"), version = text(item.semantic_version, "semantic_version");
  if (!/^[A-Z][A-Z0-9_]*$/.test(id) || !new RegExp(`^${id.toLowerCase()}-v[1-9][0-9]*$`).test(version)) throw new Error("market semantic version mismatch");
  const modelID = nullableText(item.model_id, "model_id"), modelVersion = nullableText(item.model_version, "model_version"), modelHash = marketDigest(item.model_artifact_sha256);
  const modelRole = item.model_role === null ? null : enumMember(item.model_role, ["CHAMPION", "CHALLENGER", "RESEARCH", "RETIRED"], "model role");
  const model = [modelID, modelVersion, modelHash, modelRole];
  if (model.some((value) => value === null) && model.some((value) => value !== null)) throw new Error("incomplete model metadata");
  return {
    market_id: id, group: enumMember(item.group, MARKET_GROUPS, "market group"), semantic_version: version, definition_sha256: definition,
    status: enumMember(item.status, MARKET_STATUSES, "market status"), unavailable_reason: nullableText(item.unavailable_reason, "unavailable_reason"), next_action: text(item.next_action, "next_action"),
    source_compatibility: enumMember(item.source_compatibility, ["EXACT_OR_VERIFIED_EQUIVALENT", "TRANSFORMABLE_WITH_EVIDENCE", "NORMALIZABLE", "RESEARCH_COMPATIBLE_ONLY", "INCOMPATIBLE", "UNKNOWN"], "source compatibility"),
    unqualified_inputs: array(item.unqualified_inputs, "unqualified_inputs").map((value) => text(value, "input")),
    model_id: modelID, model_version: modelVersion, model_artifact_sha256: modelHash, model_role: modelRole,
    evaluation_status: enumMember(item.evaluation_status, ["UNASSESSED", "PASS", "PASS_WITH_WARNINGS", "FAIL"], "evaluation status"),
    publication_status: enumMember(item.publication_status, ["UNKNOWN", "NOT_PUBLISHED", "SHADOW", "PUBLISHED", "SUSPENDED"], "publication status"),
    publication_eligible: boolean(item.publication_eligible, "publication_eligible"),
  };
}
export function parseMarketCapabilitySummary(value: unknown): MarketCapabilitySummary {
  const item = object(value, "market capability summary");
  if (item.contract !== "MarketCapabilitySummary" || item.contract_version !== "1" || item.read_only !== "on" || item.authoritative !== false || item.automatic_promotion !== false) throw new Error("invalid diagnostic report boundary");
  const markets = array(item.markets, "markets").map(parseMarketDiagnostic);
  if (new Set(markets.map((row) => row.market_id)).size !== markets.length) throw new Error("duplicate market diagnostic");
  return {
    contract: "MarketCapabilitySummary", contract_version: "1", read_only: "on", authoritative: false, automatic_promotion: false,
    competition_id: text(item.competition_id, "competition_id"), season_id: text(item.season_id, "season_id"),
    knowledge_cutoff: timestamp(item.knowledge_cutoff, "knowledge_cutoff"), recorded_at: timestamp(item.recorded_at, "recorded_at"),
    monitoring_scope: enumMember(item.monitoring_scope, ["EXISTING_PUBLISHED_GOAL_FORECASTS_ONLY"], "monitoring_scope"),
    new_market_settlement: enumMember(item.new_market_settlement, ["NOT_IMPLEMENTED"], "new_market_settlement"),
    limitations: array(item.limitations, "limitations").map((value) => text(value, "limitation")), markets,
    provider_candidates: array(item.provider_candidates, "provider_candidates").map((value) => {
      const candidate = object(value, "provider candidate");
      return { provider: text(candidate.provider, "provider"), resource: text(candidate.resource, "resource"), availability: enumMember(candidate.availability, ["SUPPORTED", "UNSUPPORTED", "PARTIAL", "UNKNOWN", "PLAN_RESTRICTED", "AUTHORIZATION_REQUIRED", "TEMPORARILY_UNAVAILABLE"], "availability") };
    }),
  };
}

// Admin review of the rivalry registry (GET /v1/admin/rivalries).
export type RivalryStatus = "VERIFIED" | "CANDIDATE" | "REJECTED" | "DISABLED";
const rivalryStatuses: readonly RivalryStatus[] = ["VERIFIED", "CANDIDATE", "REJECTED", "DISABLED"];
type RivalryClub = { key: string; name: string; country: string; bound_teams: number };
export type AdminRivalry = {
  id: string; name: string; kind: FixtureRivalry["kind"]; types: FixtureRivalry["types"]; geographic_scope: string;
  competition_scope: string[]; valid_from: string; valid_to: string | null; status: RivalryStatus; origin: string;
  summary: string; clubs: RivalryClub[]; reviewed_by: string | null; reviewed_at: string | null; updated_at: string; revision: number;
  review_hint: string | null; dedicated_source: boolean;
};
type RivalryReference = { kind: string; url: string | null; detail: string | null; retrieved_at: string | null };
type RivalryBinding = { club_key: string; team_id: string; team_name: string; country: string | null; status: "ACTIVE" | "REJECTED"; method: string; decided_by: string; decided_at: string };
type RivalryEvent = { id: number; action: string; actor: string; reason: string | null; created_at: string };
// events holds the latest audit events; event_count is the total recorded.
type AdminRivalryDetail = AdminRivalry & { notes: string | null; source_references: RivalryReference[]; bindings: RivalryBinding[]; events: RivalryEvent[]; event_count: number };
export type RivalryTeam = { team_id: string; name: string; country: string | null; bound_club: string | null };

function parseAdminRivalry(value: unknown): AdminRivalry {
  const item = object(value, "rivalry");
  const fixture = parseFixtureRivalry({ id: item.id, name: item.name, kind: item.kind, types: item.types, summary: item.summary })!;
  return {
    ...fixture,
    geographic_scope: text(item.geographic_scope, "geographic_scope"),
    competition_scope: array(item.competition_scope, "competition_scope").map((scope) => text(scope, "competition_scope")),
    valid_from: text(item.valid_from, "valid_from"),
    valid_to: nullableText(item.valid_to, "valid_to"),
    status: oneOf(item.status, "status", rivalryStatuses),
    origin: text(item.origin, "origin"),
    clubs: array(item.clubs, "clubs").map((entry) => {
      const club = object(entry, "club");
      return { key: text(club.key, "club.key"), name: text(club.name, "club.name"), country: text(club.country, "club.country"), bound_teams: integer(club.bound_teams, "club.bound_teams", 0) };
    }),
    reviewed_by: nullableText(item.reviewed_by, "reviewed_by"),
    reviewed_at: nullableTimestamp(item.reviewed_at, "reviewed_at"),
    updated_at: timestamp(item.updated_at, "updated_at"),
    revision: integer(item.revision, "revision", 1),
    review_hint: item.review_hint === undefined ? null : nullableText(item.review_hint, "review_hint"),
    dedicated_source: item.dedicated_source === true,
  };
}

export function parseAdminRivalryPage(value: unknown): { rivalries: AdminRivalry[]; counts: Partial<Record<RivalryStatus, number>>; pagination: Pagination } {
  const envelope = object(value, "rivalries response");
  const counts = object(envelope.counts, "counts");
  return {
    rivalries: array(envelope.rivalries, "rivalries").map(parseAdminRivalry),
    counts: Object.fromEntries(rivalryStatuses.filter((status) => counts[status] !== undefined).map((status) => [status, integer(counts[status], status, 0)])),
    pagination: parsePagination(envelope.pagination),
  };
}

export function parseAdminRivalryDetail(value: unknown): AdminRivalryDetail {
  const item = object(value, "rivalry detail");
  return {
    ...parseAdminRivalry(item),
    notes: nullableText(item.notes, "notes"),
    source_references: array(item.source_references, "source_references").map((entry) => {
      const reference = object(entry, "reference");
      const optional = (field: string) => reference[field] === undefined ? null : nullableText(reference[field], field);
      return { kind: text(reference.kind, "reference.kind"), url: optional("url"), detail: optional("detail"), retrieved_at: optional("retrieved_at") };
    }),
    bindings: array(item.bindings, "bindings").map((entry) => {
      const binding = object(entry, "binding");
      return {
        club_key: text(binding.club_key, "club_key"), team_id: text(binding.team_id, "team_id"), team_name: text(binding.team_name, "team_name"),
        country: nullableText(binding.country, "country"), status: oneOf(binding.status, "binding.status", ["ACTIVE", "REJECTED"] as const),
        method: text(binding.method, "method"), decided_by: text(binding.decided_by, "decided_by"), decided_at: timestamp(binding.decided_at, "decided_at"),
      };
    }),
    events: array(item.events, "events").map((entry) => {
      const event = object(entry, "event");
      return { id: integer(event.id, "event.id", 1), action: text(event.action, "action"), actor: text(event.actor, "actor"), reason: nullableText(event.reason, "reason"), created_at: timestamp(event.created_at, "created_at") };
    }),
    event_count: item.event_count === undefined ? array(item.events, "events").length : integer(item.event_count, "event_count", 0),
  };
}

export function parseRivalryTeams(value: unknown): RivalryTeam[] {
  return array(object(value, "teams response").teams, "teams").map((entry) => {
    const team = object(entry, "team");
    return { team_id: text(team.team_id, "team_id"), name: text(team.name, "name"), country: nullableText(team.country, "country"), bound_club: nullableText(team.bound_club, "bound_club") };
  });
}

export type RivalryRun = { status: string; at: string; detail: Record<string, unknown> };
type RivalryOverview = {
  needs_review: number; missing_team_links: number; link_suggestions: number; verified: number; disabled: number;
  rejected: number; labelled_upcoming_fixtures: number; maintenance: RivalryRun | null; discovery: RivalryRun | null; study: RivalryRun | null;
};
type RivalryLinkSuggestion = { team_id: string; team_name: string; country: string | null; reason: string; explanation: string };
type RivalryMissingClub = { club_key: string; name: string; country: string; rivalries: string[]; suggestions: RivalryLinkSuggestion[] };

function parseRivalryRun(value: unknown, field: string): RivalryRun | null {
  if (value === null || value === undefined) return null;
  const run = object(value, field);
  return { status: text(run.status, `${field}.status`), at: timestamp(run.at, `${field}.at`), detail: run.detail === null ? {} : object(run.detail, `${field}.detail`) };
}

export function parseRivalryOverview(value: unknown): RivalryOverview {
  const item = object(value, "rivalry overview");
  const count = (field: string) => integer(item[field], field, 0);
  return {
    needs_review: count("needs_review"), missing_team_links: count("missing_team_links"), link_suggestions: count("link_suggestions"),
    verified: count("verified"), disabled: count("disabled"), rejected: count("rejected"), labelled_upcoming_fixtures: count("labelled_upcoming_fixtures"),
    maintenance: parseRivalryRun(item.maintenance, "maintenance"), discovery: parseRivalryRun(item.discovery, "discovery"), study: parseRivalryRun(item.study, "study"),
  };
}

export function parseRivalryLinkQueue(value: unknown): { clubs: RivalryMissingClub[]; pagination: Pagination } {
  const envelope = object(value, "rivalry link queue");
  return {
    clubs: array(envelope.clubs, "clubs").map((entry) => {
      const club = object(entry, "club");
      return {
        club_key: text(club.club_key, "club_key"), name: text(club.name, "name"), country: text(club.country, "country"),
        rivalries: array(club.rivalries, "rivalries").map((name) => text(name, "rivalries")),
        suggestions: array(club.suggestions, "suggestions").map((raw) => {
          const item = object(raw, "suggestion");
          return { team_id: text(item.team_id, "team_id"), team_name: text(item.team_name, "team_name"), country: nullableText(item.country, "country"), reason: text(item.reason, "reason"), explanation: text(item.explanation, "explanation") };
        }),
      };
    }),
    pagination: parsePagination(envelope.pagination),
  };
}

const SCORE_AVAILABILITY = ["AVAILABLE", "AWAITING_PROVIDER_UPDATE", "SOURCE_NOT_COVERED", "IDENTITY_REVIEW_REQUIRED", "SOURCE_FRESHNESS_UNKNOWN"] as const;
type ScoreAvailability = (typeof SCORE_AVAILABILITY)[number];

const FIXTURE_VISIBILITY = ["DUPLICATE_UNCONSOLIDATED", "PROVISIONAL_UNMAPPED"] as const;
export type FixtureVisibility = (typeof FIXTURE_VISIBILITY)[number];

function isFixtureVisibility(value: unknown): value is FixtureVisibility {
  return typeof value === "string" && (FIXTURE_VISIBILITY as readonly string[]).includes(value);
}

// Unknown codes from a newer API are dropped, so the row falls back to the generic text.
function isScoreAvailability(value: unknown): value is ScoreAvailability {
  return typeof value === "string" && (SCORE_AVAILABILITY as readonly string[]).includes(value);
}

const productEventInvalidations = ["fixture", "live", "context", "forecasts", "interpretation", "high_probability_markets", "performance", "market_reliability", "predictions", "sync_run"] as const;
export type ProductEventInvalidation = (typeof productEventInvalidations)[number];

/** One committed change (schemas/contracts/product-event-v1.schema.json). */
export type ProductEvent = {
  change_id: string;
  scope: string;
  offset: number;
  entity_type: "fixture" | "sync_run" | "report" | "prediction";
  entity_id: string;
  version: number;
  changes: string[];
  /** Unknown resource names from a newer API are dropped, never guessed. */
  invalidates: ProductEventInvalidation[];
  payload: Record<string, unknown>;
  published_at: string;
};

/** Throws for any schema version other than 1: the caller reloads a snapshot. */
export function parseProductEvent(value: unknown): ProductEvent {
  const item = object(value, "product event");
  if (item.schema_version !== 1) throw new Error("Unsupported product event schema");
  const invalidates = array(item.invalidates, "invalidates").map((name) => text(name, "invalidates"));
  return {
    change_id: text(item.change_id, "change_id"),
    scope: text(item.scope, "scope"),
    offset: integer(item.offset, "offset", 1),
    entity_type: oneOf(item.entity_type, "entity_type", ["fixture", "sync_run", "report", "prediction"] as const),
    entity_id: text(item.entity_id, "entity_id"),
    version: integer(item.version, "version", 1),
    changes: array(item.changes, "changes").map((change) => text(change, "changes")),
    invalidates: invalidates.filter((name): name is ProductEventInvalidation => (productEventInvalidations as readonly string[]).includes(name)),
    payload: object(item.payload, "payload"),
    published_at: timestamp(item.published_at, "published_at"),
  };
}

const highProbabilityOutcomeStates = ["WON", "LOST", "VOID", "PENDING"] as const;

function parseHighProbabilityOutcomeSummary(value: unknown, field: string): FixtureHighProbabilityOutcomeSummary | null {
  if (value === undefined || value === null) return null;
  const item = object(value, field);
  return {
    status: oneOf(item.status, `${field}.status`, ["SETTLED"] as const),
    won_count: integer(item.won_count, `${field}.won_count`, 0),
    eligible_count: integer(item.eligible_count, `${field}.eligible_count`, 0),
    void_count: integer(item.void_count, `${field}.void_count`, 0),
  };
}

const goalScoringOutlookDirections = ["OVER_2_5", "UNDER_2_5", "NEUTRAL"] as const;

function parseGoalScoringOutlook(value: unknown): FixtureGoalScoringOutlook | null {
  if (value === undefined || value === null) return null;
  const item = object(value, "goal_scoring_outlook");
  const over25 = item.over_2_5_probability === undefined ? undefined : nullableNumber(item.over_2_5_probability, "goal_scoring_outlook.over_2_5_probability");
  const under25 = item.under_2_5_probability === undefined ? undefined : nullableNumber(item.under_2_5_probability, "goal_scoring_outlook.under_2_5_probability");
  const over35 = item.over_3_5_probability === undefined ? undefined : nullableNumber(item.over_3_5_probability, "goal_scoring_outlook.over_3_5_probability");
  const under35 = item.under_3_5_probability === undefined ? undefined : nullableNumber(item.under_3_5_probability, "goal_scoring_outlook.under_3_5_probability");
  const expectedTotal = item.expected_total_goals === undefined ? undefined : nullableNumber(item.expected_total_goals, "goal_scoring_outlook.expected_total_goals");
  return {
    direction: oneOf(item.direction, "goal_scoring_outlook.direction", goalScoringOutlookDirections),
    threshold_goals: numeric(item.threshold_goals, "goal_scoring_outlook.threshold_goals"),
    confidence_threshold: numeric(item.confidence_threshold, "goal_scoring_outlook.confidence_threshold"),
    ...(over25 === undefined ? {} : { over_2_5_probability: over25 }),
    ...(under25 === undefined ? {} : { under_2_5_probability: under25 }),
    ...(over35 === undefined ? {} : { over_3_5_probability: over35 }),
    ...(under35 === undefined ? {} : { under_3_5_probability: under35 }),
    ...(expectedTotal === undefined ? {} : { expected_total_goals: expectedTotal }),
    ...(item.forecast_id === undefined ? {} : { forecast_id: text(item.forecast_id, "goal_scoring_outlook.forecast_id") }),
    ...(item.unavailable_reason === undefined ? {} : { unavailable_reason: text(item.unavailable_reason, "goal_scoring_outlook.unavailable_reason") }),
  };
}

function parseHighProbabilitySummary(value: unknown): FixtureHighProbabilitySummary | null {
  if (value === undefined || value === null) return null;
  const item = object(value, "high_probability_markets");
  const outcome = parseHighProbabilityOutcomeSummary(item.outcome, "high_probability_markets.outcome");
  return {
    qualifying_count: integer(item.qualifying_count, "high_probability_markets.qualifying_count", 0),
    policy_version: integer(item.policy_version, "high_probability_markets.policy_version", 1),
    ...(outcome === null ? {} : { outcome }),
  };
}

function percentage(value: unknown, field: string): number {
  const num = numeric(value, field);
  if (num < 0 || num > 100) throw new Error(`${field} must be between 0 and 100`);
  return num;
}

export function parseFixtureHighProbabilityMarkets(value: unknown): FixtureHighProbabilityMarkets {
  const item = object(value, "fixture high-probability markets");
  const outcome = parseHighProbabilityOutcomeSummary(item.outcome, "outcome");
  return {
    fixture_id: text(item.fixture_id, "fixture_id"),
    qualifying_count: integer(item.qualifying_count, "qualifying_count", 0),
    global_default_threshold_pct: percentage(item.global_default_threshold_pct, "global_default_threshold_pct"),
    policy_version: integer(item.policy_version, "policy_version", 1),
    evaluated_at: timestamp(item.evaluated_at, "evaluated_at"),
    ...(outcome === null ? {} : { outcome }),
    markets: array(item.markets, "markets").map((raw) => {
      const m = object(raw, "qualifying market");
      let bookmaker_odds: BookmakerOddsInfo | null = null;
      if (m.bookmaker_odds !== undefined && m.bookmaker_odds !== null) {
        const odds = object(m.bookmaker_odds, "bookmaker_odds");
        const decimal = numeric(odds.decimal_odds, "decimal_odds");
        if (decimal < 1.0) throw new Error("decimal_odds must be >= 1.0");
        bookmaker_odds = {
          bookmaker: text(odds.bookmaker, "bookmaker"),
          decimal_odds: decimal,
        };
      }
      const entryOutcome = m.outcome === undefined || m.outcome === null
        ? null
        : oneOf(m.outcome, "market.outcome", highProbabilityOutcomeStates);
      return {
        market_id: text(m.market_id, "market_id"),
        market_name: text(m.market_name, "market_name"),
        category: text(m.category, "category"),
        selection_key: text(m.selection_key, "selection_key"),
        selection_label: text(m.selection_label, "selection_label"),
        probability: probability(m.probability, "probability"),
        probability_pct: percentage(m.probability_pct, "probability_pct"),
        threshold_pct: percentage(m.threshold_pct, "threshold_pct"),
        threshold_source: text(m.threshold_source, "threshold_source"),
        model_id: text(m.model_id, "model_id"),
        model_version: text(m.model_version, "model_version"),
        forecast_id: text(m.forecast_id, "forecast_id"),
        predicted_at: timestamp(m.predicted_at, "predicted_at"),
        freshness: text(m.freshness, "freshness"),
        bookmaker_odds,
        ...(entryOutcome === null ? {} : { outcome: entryOutcome }),
      };
    }),
  };
}

function parseMarketThresholdAuditEvent(raw: unknown): MarketThresholdAuditEvent {
  const item = object(raw, "threshold audit event");
  return {
    event_id: text(item.event_id, "event_id"),
    scope: text(item.scope, "scope"),
    market_id: nullableText(item.market_id ?? null, "market_id"),
    market_name: nullableText(item.market_name ?? null, "market_name"),
    action: text(item.action, "action"),
    previous_threshold_pct: item.previous_threshold_pct === null || item.previous_threshold_pct === undefined ? null : percentage(item.previous_threshold_pct, "previous_threshold_pct"),
    new_threshold_pct: item.new_threshold_pct === null || item.new_threshold_pct === undefined ? null : percentage(item.new_threshold_pct, "new_threshold_pct"),
    previous_effective_pct: percentage(item.previous_effective_pct, "previous_effective_pct"),
    new_effective_pct: percentage(item.new_effective_pct, "new_effective_pct"),
    actor_id: text(item.actor_id, "actor_id"),
    change_reason: nullableText(item.change_reason ?? null, "change_reason"),
    restored_from_event_id: nullableText(item.restored_from_event_id ?? null, "restored_from_event_id"),
    affected_markets_count: integer(item.affected_markets_count, "affected_markets_count", 0),
    created_at: timestamp(item.created_at, "created_at"),
  };
}

export function parseMarketThresholdsView(value: unknown): MarketThresholdsView {
  const item = object(value, "market thresholds view");
  const g = object(item.global, "global");
  return {
    global: {
      default_threshold_pct: percentage(g.default_threshold_pct, "default_threshold_pct"),
      min_recommended_odds: g.min_recommended_odds === undefined || g.min_recommended_odds === null
        ? 1.08
        : numeric(g.min_recommended_odds, "min_recommended_odds"),
      version: integer(g.version, "version", 1),
      updated_at: timestamp(g.updated_at, "updated_at"),
      updated_by: text(g.updated_by, "updated_by"),
      change_reason: nullableText(g.change_reason ?? null, "change_reason"),
    },
    markets: array(item.markets, "markets").map((raw) => {
      const m = object(raw, "market threshold");
      return {
        market_id: text(m.market_id, "market_id"),
        display_name: text(m.display_name, "display_name"),
        category: text(m.category, "category"),
        aliases: array(m.aliases, "aliases").map((a) => text(a, "alias")),
        prediction_enabled: boolean(m.prediction_enabled, "prediction_enabled"),
        support_status: text(m.support_status, "support_status"),
        external_normalization_supported: boolean(m.external_normalization_supported, "external_normalization_supported"),
        settlement_supported: boolean(m.settlement_supported, "settlement_supported"),
        producing_models: array(m.producing_models, "producing_models").map((p) => text(p, "producing_model")),
        deprecated: boolean(m.deprecated, "deprecated"),
        inconsistencies: array(m.inconsistencies, "inconsistencies").map((i) => text(i, "inconsistency")),
        effective_threshold_pct: percentage(m.effective_threshold_pct, "effective_threshold_pct"),
        override_threshold_pct: m.override_threshold_pct === null || m.override_threshold_pct === undefined ? null : percentage(m.override_threshold_pct, "override_threshold_pct"),
        is_overridden: boolean(m.is_overridden, "is_overridden"),
        override_version: integer(m.override_version, "override_version", 0),
        threshold_updated_at: m.threshold_updated_at === null || m.threshold_updated_at === undefined ? null : nullableTimestamp(m.threshold_updated_at, "threshold_updated_at"),
        threshold_updated_by: m.threshold_updated_by === null || m.threshold_updated_by === undefined ? null : nullableText(m.threshold_updated_by, "threshold_updated_by"),
        change_reason: nullableText(m.change_reason ?? null, "change_reason"),
      };
    }),
    history: array(item.history, "history").map(parseMarketThresholdAuditEvent),
  };
}

export type RecommendedOddsProviderStatus = {
  provider: string;
  bookmaker: string;
  bookmaker_name: string;
  status: string;
  /** Why the last refresh failed; with status OK the earlier prices are still valid. */
  code?: string;
  message?: string;
  cached: boolean;
  fetched_at?: string;
};

export type RecommendedSummary = {
  total_fixtures: number;
  qualifying_fixtures: number;
  recommended_fixtures: number;
  total_recommendations: number;
  qualifying_markets_evaluated: number;
  odds_matched_markets: number;
  probability_only_fixtures: number;
};

export type RecommendedAlignmentScores = {
  market_compatibility_score: number;
  independent_consensus_score: number;
  contradiction_strength_score: number;
  final_alignment_score: number;
  compatible_count: number;
  reinforcing_count: number;
  narrow_conflict_count: number;
  direct_contradiction_count: number;
  supporting_family_count: number;
  contradicting_family_count: number;
  comparable_outcome_count: number;
  market_diversity_count?: number;
  independent_source_count?: number;
  unknown_provenance_count?: number;
  single_source_dominated?: boolean;
  eligible: boolean;
  rejection_reason?: string;
};

export type RecommendedSelection = {
  market_id: string;
  market_name: string;
  category: string;
  selection_key: string;
  selection_label: string;
  probability: number;
  probability_pct: number;
  threshold_pct: number;
  threshold_source: string;
  model_id: string;
  model_version: string;
  forecast_id: string;
  model_agreement_count: number;
  decimal_odds: number;
  bookmaker: string;
  bookmaker_key: string;
  odds_updated_at: string;
  implied_probability_pct: number;
  estimated_ev_pct: number;
  rank_position: number;
  eligible_market_count: number;
  odds_matched_count: number;
  reasons: string[];
  comparison_note?: string;
  outcome?: HighProbabilityMarketOutcome | null;
  alignment?: RecommendedAlignmentScores;
  original_recommended_odds?: number;
  current_odds?: number;
  locked_odds?: number;
  odds_lifecycle_state?: "DYNAMIC" | "TEMPORARILY_UNAVAILABLE" | "LOCKED" | "UNAVAILABLE";
  odds_locked_at?: string;
  odds_lock_reason?: string;
  odds_availability_note?: string;
  odds_provider?: string;
};

export type RecommendedFixtureCard = {
  competition: Competition;
  fixture: Fixture;
  qualifying_markets_count: number;
  odds_matched_count: number;
  selections: RecommendedSelection[];
};

export type RecommendedFeaturePick = {
  feature_key: string;
  feature_label: string;
  selection_note: string;
  competition: Competition;
  fixture: Fixture;
  feature_candidate_count: number;
  selection: RecommendedSelection;
};

export type ProbabilityOnlyFixture = {
  competition: Competition;
  fixture: Fixture;
  qualifying_markets_count: number;
  reason_code: string;
  reason: string;
  top_probability_pct: number;
  top_market_label: string;
};

export type SnapshotStatus =
  | "NOT_EVALUATED"
  | "GENERATING"
  | "FAILED"
  | "PUBLISHED"
  | "PUBLISHED_EMPTY"
  | "NOT_STARTED";

export type RecommendedDayResponse = {
  date: string;
  timezone: string;
  global_default_threshold_pct: number;
  min_recommended_odds?: number;
  policy_version: number;
  snapshot_id?: string;
  snapshot_status?: string;
  evaluation_started_at?: string;
  data_cutoff_at?: string;
  published_at?: string;
  failure_reason?: string;
  revision_number?: number;
  is_empty_snapshot?: boolean;
  odds_provider: RecommendedOddsProviderStatus;
  summary: RecommendedSummary;
  fixtures: RecommendedFixtureCard[];
  feature_picks: RecommendedFeaturePick[];
  probability_only_fixtures: ProbabilityOnlyFixture[];
};

function parseRecommendedAlignment(value: unknown): RecommendedAlignmentScores | undefined {
  if (value === undefined || value === null) return undefined;
  const a = object(value, "alignment");
  return {
    market_compatibility_score: numeric(a.market_compatibility_score, "market_compatibility_score"),
    independent_consensus_score: numeric(a.independent_consensus_score, "independent_consensus_score"),
    contradiction_strength_score: numeric(a.contradiction_strength_score, "contradiction_strength_score"),
    final_alignment_score: numeric(a.final_alignment_score, "final_alignment_score"),
    compatible_count: integer(a.compatible_count, "compatible_count", 0),
    reinforcing_count: integer(a.reinforcing_count, "reinforcing_count", 0),
    narrow_conflict_count: integer(a.narrow_conflict_count, "narrow_conflict_count", 0),
    direct_contradiction_count: integer(a.direct_contradiction_count, "direct_contradiction_count", 0),
    supporting_family_count: integer(a.supporting_family_count, "supporting_family_count", 0),
    contradicting_family_count: integer(a.contradicting_family_count, "contradicting_family_count", 0),
    comparable_outcome_count: integer(a.comparable_outcome_count, "comparable_outcome_count", 0),
    market_diversity_count: a.market_diversity_count === undefined ? undefined : integer(a.market_diversity_count, "market_diversity_count", 0),
    independent_source_count: a.independent_source_count === undefined ? undefined : integer(a.independent_source_count, "independent_source_count", 0),
    unknown_provenance_count: a.unknown_provenance_count === undefined ? undefined : integer(a.unknown_provenance_count, "unknown_provenance_count", 0),
    single_source_dominated: a.single_source_dominated === undefined ? undefined : boolean(a.single_source_dominated, "single_source_dominated"),
    eligible: boolean(a.eligible, "eligible"),
    rejection_reason: a.rejection_reason === undefined || a.rejection_reason === null ? undefined : String(a.rejection_reason),
  };
}

function parseRecommendedSelection(rawSel: unknown): RecommendedSelection {
  const s = object(rawSel, "recommended selection");
  const entryOutcome = s.outcome === undefined || s.outcome === null
    ? null
    : oneOf(s.outcome, "selection.outcome", highProbabilityOutcomeStates);
  const alignment = parseRecommendedAlignment(s.alignment);
  return {
    market_id: text(s.market_id, "market_id"),
    market_name: text(s.market_name, "market_name"),
    category: text(s.category, "category"),
    selection_key: text(s.selection_key, "selection_key"),
    selection_label: text(s.selection_label, "selection_label"),
    probability: probability(s.probability, "probability"),
    probability_pct: percentage(s.probability_pct, "probability_pct"),
    threshold_pct: percentage(s.threshold_pct, "threshold_pct"),
    threshold_source: text(s.threshold_source, "threshold_source"),
    model_id: text(s.model_id, "model_id"),
    model_version: text(s.model_version, "model_version"),
    forecast_id: text(s.forecast_id, "forecast_id"),
    model_agreement_count: integer(s.model_agreement_count, "model_agreement_count", 1),
    decimal_odds: numeric(s.decimal_odds, "decimal_odds"),
    bookmaker: text(s.bookmaker, "bookmaker"),
    bookmaker_key: text(s.bookmaker_key, "bookmaker_key"),
    odds_updated_at: timestamp(s.odds_updated_at, "odds_updated_at"),
    implied_probability_pct: percentage(s.implied_probability_pct, "implied_probability_pct"),
    estimated_ev_pct: numeric(s.estimated_ev_pct, "estimated_ev_pct"),
    rank_position: integer(s.rank_position, "rank_position", 1),
    eligible_market_count: integer(s.eligible_market_count, "eligible_market_count", 1),
    odds_matched_count: integer(s.odds_matched_count, "odds_matched_count", 1),
    reasons: array(s.reasons, "reasons").map((r) => text(r, "reason")),
    comparison_note: s.comparison_note === undefined || s.comparison_note === null ? undefined : String(s.comparison_note),
    ...(entryOutcome === null ? {} : { outcome: entryOutcome }),
    ...(alignment === undefined ? {} : { alignment }),
    ...(s.original_recommended_odds === undefined || s.original_recommended_odds === null ? {} : { original_recommended_odds: numeric(s.original_recommended_odds, "original_recommended_odds") }),
    ...(s.current_odds === undefined || s.current_odds === null ? {} : { current_odds: numeric(s.current_odds, "current_odds") }),
    ...(s.locked_odds === undefined || s.locked_odds === null ? {} : { locked_odds: numeric(s.locked_odds, "locked_odds") }),
    ...(s.odds_lifecycle_state === undefined || s.odds_lifecycle_state === null ? {} : { odds_lifecycle_state: oneOf(s.odds_lifecycle_state, "odds_lifecycle_state", ["DYNAMIC", "TEMPORARILY_UNAVAILABLE", "LOCKED", "UNAVAILABLE"] as const) }),
    ...(s.odds_locked_at === undefined || s.odds_locked_at === null ? {} : { odds_locked_at: timestamp(s.odds_locked_at, "odds_locked_at") }),
    ...(s.odds_lock_reason === undefined || s.odds_lock_reason === null ? {} : { odds_lock_reason: String(s.odds_lock_reason) }),
    ...(s.odds_availability_note === undefined || s.odds_availability_note === null ? {} : { odds_availability_note: String(s.odds_availability_note) }),
    ...(s.odds_provider === undefined || s.odds_provider === null ? {} : { odds_provider: String(s.odds_provider) }),
  };
}

export function parseRecommendedDay(value: unknown): RecommendedDayResponse {
  const root = object(value, "recommended day");
  const prov = object(root.odds_provider, "odds_provider");
  const sum = object(root.summary, "summary");
  return {
    date: text(root.date, "date"),
    timezone: text(root.timezone, "timezone"),
    global_default_threshold_pct: percentage(root.global_default_threshold_pct, "global_default_threshold_pct"),
    ...(root.min_recommended_odds === undefined || root.min_recommended_odds === null ? {} : { min_recommended_odds: numeric(root.min_recommended_odds, "min_recommended_odds") }),
    policy_version: integer(root.policy_version, "policy_version", 0),
    ...(root.snapshot_id === undefined || root.snapshot_id === null ? {} : { snapshot_id: String(root.snapshot_id) }),
    ...(root.snapshot_status === undefined || root.snapshot_status === null ? {} : { snapshot_status: String(root.snapshot_status) }),
    ...(root.evaluation_started_at === undefined || root.evaluation_started_at === null ? {} : { evaluation_started_at: timestamp(root.evaluation_started_at, "evaluation_started_at") }),
    ...(root.data_cutoff_at === undefined || root.data_cutoff_at === null ? {} : { data_cutoff_at: timestamp(root.data_cutoff_at, "data_cutoff_at") }),
    ...(root.published_at === undefined || root.published_at === null ? {} : { published_at: timestamp(root.published_at, "published_at") }),
    ...(root.failure_reason === undefined || root.failure_reason === null ? {} : { failure_reason: String(root.failure_reason) }),
    ...(root.revision_number === undefined || root.revision_number === null ? {} : { revision_number: integer(root.revision_number, "revision_number", 0) }),
    ...(root.is_empty_snapshot === undefined || root.is_empty_snapshot === null ? {} : { is_empty_snapshot: boolean(root.is_empty_snapshot, "is_empty_snapshot") }),
    odds_provider: {
      provider: text(prov.provider, "provider"),
      bookmaker: text(prov.bookmaker, "bookmaker"),
      bookmaker_name: text(prov.bookmaker_name, "bookmaker_name"),
      status: text(prov.status, "status"),
      code: prov.code === undefined || prov.code === null ? undefined : String(prov.code),
      message: prov.message === undefined || prov.message === null ? undefined : String(prov.message),
      cached: boolean(prov.cached, "cached"),
      fetched_at: prov.fetched_at === undefined || prov.fetched_at === null ? undefined : timestamp(prov.fetched_at, "fetched_at"),
    },
    summary: {
      total_fixtures: integer(sum.total_fixtures, "total_fixtures", 0),
      qualifying_fixtures: integer(sum.qualifying_fixtures, "qualifying_fixtures", 0),
      recommended_fixtures: integer(sum.recommended_fixtures, "recommended_fixtures", 0),
      total_recommendations: integer(sum.total_recommendations, "total_recommendations", 0),
      qualifying_markets_evaluated: integer(sum.qualifying_markets_evaluated, "qualifying_markets_evaluated", 0),
      odds_matched_markets: integer(sum.odds_matched_markets, "odds_matched_markets", 0),
      probability_only_fixtures: integer(sum.probability_only_fixtures, "probability_only_fixtures", 0),
    },
    fixtures: array(root.fixtures, "fixtures").map((raw) => {
      const card = object(raw, "recommended fixture");
      return {
        competition: parseCompetition(card.competition),
        fixture: parseFixture(card.fixture),
        qualifying_markets_count: integer(card.qualifying_markets_count, "qualifying_markets_count", 0),
        odds_matched_count: integer(card.odds_matched_count, "odds_matched_count", 0),
        selections: array(card.selections, "selections").map(parseRecommendedSelection),
      };
    }),
    feature_picks: root.feature_picks === undefined || root.feature_picks === null
      ? []
      : array(root.feature_picks, "feature_picks").map((raw) => {
          const item = object(raw, "recommended feature pick");
          return {
            feature_key: text(item.feature_key, "feature_key"),
            feature_label: text(item.feature_label, "feature_label"),
            selection_note: text(item.selection_note, "selection_note"),
            competition: parseCompetition(item.competition),
            fixture: parseFixture(item.fixture),
            feature_candidate_count: integer(item.feature_candidate_count, "feature_candidate_count", 1),
            selection: parseRecommendedSelection(item.selection),
          };
        }),
    probability_only_fixtures: array(root.probability_only_fixtures, "probability_only_fixtures").map((raw) => {
      const f = object(raw, "probability-only fixture");
      return {
        competition: parseCompetition(f.competition),
        fixture: parseFixture(f.fixture),
        qualifying_markets_count: integer(f.qualifying_markets_count, "qualifying_markets_count", 0),
        reason_code: text(f.reason_code, "reason_code"),
        reason: text(f.reason, "reason"),
        top_probability_pct: percentage(f.top_probability_pct, "top_probability_pct"),
        top_market_label: String(f.top_market_label ?? ""),
      };
    }),
  };
}
