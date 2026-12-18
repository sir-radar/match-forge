package app

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"net/http"
	"sort"
	"time"

	"github.com/jackc/pgx/v5/pgtype"
)

const (
	minPredictionSample    = 50
	minEntertainmentSample = 20
	minCoverageFixtures    = 10
	staleWarningDays       = 14
	freshWindowDays        = 7
)

type PerformancePeriod struct {
	Period            string   `json:"period"`
	Forecasts         int      `json:"forecasts"`
	OutcomeHitRate    float64  `json:"outcome_hit_rate"`
	Brier             float64  `json:"brier"`
	BaselineBrier     float64  `json:"baseline_brier"`
	BrierSkill        *float64 `json:"brier_skill"`
	LogLoss           float64  `json:"log_loss"`
	TotalGoalsHitRate float64  `json:"total_goals_hit_rate"`
	BTTSHitRate       float64  `json:"btts_hit_rate"`
	HPFixtures        int      `json:"hp_fixtures,omitempty"`
	HPRawRate         *float64 `json:"hp_raw_rate,omitempty"`
	CompositeScore    *float64 `json:"composite_score,omitempty"`
}

type PerformanceDistribution struct {
	Periods          int      `json:"periods"`
	MinHitRate       float64  `json:"min_hit_rate"`
	MedianHitRate    float64  `json:"median_hit_rate"`
	MaxHitRate       float64  `json:"max_hit_rate"`
	MinBrier         float64  `json:"min_brier"`
	MedianBrier      float64  `json:"median_brier"`
	MaxBrier         float64  `json:"max_brier"`
	StdBrier         float64  `json:"std_brier"`
	MinBrierSkill    *float64 `json:"min_brier_skill"`
	MedianBrierSkill *float64 `json:"median_brier_skill"`
	MaxBrierSkill    *float64 `json:"max_brier_skill"`
}

type PerformanceSeason struct {
	Season            string   `json:"season"`
	Forecasts         int      `json:"forecasts"`
	OutcomeHitRate    float64  `json:"outcome_hit_rate"`
	Brier             float64  `json:"brier"`
	BaselineBrier     float64  `json:"baseline_brier"`
	BrierSkill        *float64 `json:"brier_skill"`
	LogLoss           float64  `json:"log_loss"`
	TotalGoalsHitRate float64  `json:"total_goals_hit_rate"`
	BTTSHitRate       float64  `json:"btts_hit_rate"`
	AvgGoals          float64  `json:"avg_goals"`
	Over25Rate        float64  `json:"over_2_5_rate"`
	BTTSRate          float64  `json:"btts_rate"`
	HPFixtures        int      `json:"hp_fixtures,omitempty"`
	HPRawRate         *float64 `json:"hp_raw_rate,omitempty"`
	CompositeScore    *float64 `json:"composite_score,omitempty"`
}

type PerformanceTrend struct {
	Direction       string   `json:"direction"`
	BrierDelta      *float64 `json:"brier_delta"`
	RecentForecasts int      `json:"recent_forecasts"`
}

type EntertainmentProfile struct {
	VerifiedMatches int      `json:"verified_matches"`
	AvgGoals        *float64 `json:"avg_goals"`
	Over15Rate      *float64 `json:"over_1_5_rate"`
	Over25Rate      *float64 `json:"over_2_5_rate"`
	Over35Rate      *float64 `json:"over_3_5_rate"`
	BTTSRate        *float64 `json:"btts_rate"`
	DrawRate        *float64 `json:"draw_rate"`
	HomeWinRate     *float64 `json:"home_win_rate"`
	AwayWinRate     *float64 `json:"away_win_rate"`
	HighScoringRate *float64 `json:"high_scoring_rate"`
	GoallessRate    *float64 `json:"goalless_rate"`
}

type CoverageProfile struct {
	TotalFixtures           int        `json:"total_fixtures"`
	FinishedVerified        int        `json:"finished_verified"`
	ScheduledFixtures       int        `json:"scheduled_fixtures"`
	PostponedFixtures       int        `json:"postponed_fixtures"`
	CancelledFixtures       int        `json:"cancelled_fixtures"`
	AbandonedFixtures       int        `json:"abandoned_fixtures"`
	UnresolvedFixtures      int        `json:"unresolved_fixtures"`
	SettledForecastCoverage *float64   `json:"settled_forecast_coverage"`
	CapabilityScore         float64    `json:"capability_score"`
	CoverageScore           float64    `json:"coverage_score"`
	AvailabilityStatus      string     `json:"availability_status"`
	ForecastAvailable       bool       `json:"forecast_available"`
	ResultsAvailable        bool       `json:"results_available"`
	FixturesAvailable       bool       `json:"fixtures_available"`
	StandingsAvailable      bool       `json:"standings_available"`
	H2HAvailable            bool       `json:"h2h_available"`
	XGAvailable             bool       `json:"xg_available"`
	TeamStatsAvailable      bool       `json:"team_stats_available"`
	UpdatedAt               time.Time  `json:"updated_at"`
	LatestKickoffAt         *time.Time `json:"latest_kickoff_at"`
	FreshnessDays           *int       `json:"freshness_days"`
	IsStale                 bool       `json:"is_stale"`
}

type LeagueIntelligenceRow struct {
	CompetitionID      string               `json:"competition_id"`
	League             string               `json:"league"`
	Country            string               `json:"country"`
	Continent          string               `json:"continent"`
	Division           *int                 `json:"division"`
	CompetitionType    string               `json:"competition_type"`
	SeasonLabel        string               `json:"season_label"`
	ReportStatus       string               `json:"report_status"`
	Rating             string               `json:"rating"`
	SampleConfidence   string               `json:"sample_confidence"`
	Forecasts          int                  `json:"forecasts"`
	OutcomeHitRate     *float64             `json:"outcome_hit_rate"`
	Brier              *float64             `json:"brier"`
	LogLoss            *float64             `json:"log_loss"`
	BaselineBrier      *float64             `json:"baseline_brier"`
	BaselineLogLoss    *float64             `json:"baseline_log_loss"`
	BrierSkill         *float64             `json:"brier_skill"`
	LogLossSkill       *float64             `json:"log_loss_skill"`
	ExactScoreRate     *float64             `json:"exact_score_rate"`
	TopThreeScoreRate  *float64             `json:"top_three_score_rate"`
	TopFiveScoreRate   *float64             `json:"top_five_score_rate"`
	TotalGoalsHitRate  *float64             `json:"total_goals_hit_rate"`
	BTTSHitRate        *float64             `json:"btts_hit_rate"`
	LatestFiftyBrier   *float64             `json:"latest_fifty_brier"`
	LatestFiftyLogLoss *float64             `json:"latest_fifty_log_loss"`
	Trend              PerformanceTrend     `json:"trend"`
	Entertainment      EntertainmentProfile `json:"entertainment"`
	Coverage           CoverageProfile      `json:"coverage"`
	PredictionRank     *int                  `json:"prediction_rank"`
	EntertainmentRank  *int                  `json:"entertainment_rank"`
	CoverageRank       *int                  `json:"coverage_rank"`
	Composite          *CompositePerformance `json:"composite,omitempty"`
}

type RankingEntry struct {
	Rank          int                   `json:"rank"`
	CompetitionID string                `json:"competition_id"`
	RankingReason string                `json:"ranking_reason"`
	League        LeagueIntelligenceRow `json:"league"`
}

type LeagueHighlight struct {
	CompetitionID string   `json:"competition_id"`
	League        string   `json:"league"`
	Country       string   `json:"country"`
	MetricLabel   string   `json:"metric_label"`
	MetricValue   *float64 `json:"metric_value"`
	SampleSize    int      `json:"sample_size"`
}

type MarketHighlight struct {
	MarketKey  string   `json:"market_key"`
	Label      string   `json:"label"`
	HitRate    *float64 `json:"hit_rate"`
	SampleSize int      `json:"sample_size"`
}

type ExecutiveSummary struct {
	TotalLeagues                int              `json:"total_leagues"`
	RatedLeagues                int              `json:"rated_leagues"`
	UnratedLeagues              int              `json:"unrated_leagues"`
	QualifiedCompositeLeagues   int              `json:"qualified_composite_leagues"`
	ProvisionalCompositeLeagues int              `json:"provisional_composite_leagues"`
	TotalSettledPredictions     int              `json:"total_settled_predictions"`
	TotalSettledHPFixtures      int              `json:"total_settled_hp_fixtures"`
	OverallCompositeScore       *float64         `json:"overall_composite_score"`
	OverallTeamResultPrior      *float64         `json:"overall_team_result_prior"`
	OverallHPPerformance        *float64         `json:"overall_hp_performance"`
	OverallHitRate              *float64         `json:"overall_hit_rate"`
	OverallBrier            *float64         `json:"overall_brier"`
	OverallBaselineBrier    *float64         `json:"overall_baseline_brier"`
	OverallBrierSkill       *float64         `json:"overall_brier_skill"`
	OverallTotalGoalsRate   *float64         `json:"overall_total_goals_rate"`
	OverallBTTSRate         *float64         `json:"overall_btts_rate"`
	BestPerformingLeague    *LeagueHighlight `json:"best_performing_league"`
	StrongestMarket         *MarketHighlight `json:"strongest_market"`
	ImprovingLeagues        int              `json:"improving_leagues"`
	DecliningLeagues        int              `json:"declining_leagues"`
	AttentionLeagues        int              `json:"attention_leagues"`
	StaleLeagues            int              `json:"stale_leagues"`
}

type MarketSummaryRow struct {
	MarketKey       string   `json:"market_key"`
	Label           string   `json:"label"`
	Category        string   `json:"category"`
	HitRate         *float64 `json:"hit_rate"`
	MeanProbability *float64 `json:"mean_probability"`
	Brier           *float64 `json:"brier"`
	SampleSize      int      `json:"sample_size"`
	LeaguesCovered  int      `json:"leagues_covered"`
}

type GroundedInsight struct {
	ID                string  `json:"id"`
	Severity          string  `json:"severity"`
	Category          string  `json:"category"`
	Title             string  `json:"title"`
	Detail            string  `json:"detail"`
	MetricExplanation string  `json:"metric_explanation"`
	CompetitionID     *string `json:"competition_id,omitempty"`
}

type UnavailableMetric struct {
	Key    string `json:"key"`
	Label  string `json:"label"`
	Reason string `json:"reason"`
}

type RankingMethodology struct {
	PredictionMinSample    int      `json:"prediction_min_sample"`
	EntertainmentMinSample int      `json:"entertainment_min_sample"`
	CoverageMinFixtures    int      `json:"coverage_min_fixtures"`
	CompositeVersion       string   `json:"composite_version"`
	CompositeWeight1X2     float64  `json:"composite_weight_1x2"`
	CompositeWeightHP      float64  `json:"composite_weight_hp"`
	CompositePriorK        float64  `json:"composite_prior_k"`
	CompositeMin1X2        int      `json:"composite_min_1x2"`
	CompositeMinHP         int      `json:"composite_min_hp"`
	Global1X2Prior         *float64 `json:"global_1x2_prior"`
	GlobalHPPrior          *float64 `json:"global_hp_prior"`
	Note                   string   `json:"note"`
}

type LeagueIntelligenceResponse struct {
	AnalyticsPolicyVersion string `json:"analytics_policy_version"`
	AnalyticsHorizon       string `json:"analytics_horizon"`
	Checkpoint             string `json:"checkpoint,omitempty"`
	GeneratedAt            time.Time
	Summary                ExecutiveSummary `json:"summary"`
	Rankings               struct {
		PredictionPerformance []RankingEntry `json:"prediction_performance"`
		Entertainment         []RankingEntry `json:"entertainment"`
		DataCoverage          []RankingEntry `json:"data_coverage"`
	} `json:"rankings"`
	Methodology        RankingMethodology      `json:"methodology"`
	MarketSummary      []MarketSummaryRow      `json:"market_summary"`
	HPMarketSummary    []HPMarketBreakdownRow  `json:"hp_market_summary"`
	Insights           []GroundedInsight       `json:"insights"`
	Leagues            []LeagueIntelligenceRow `json:"leagues"`
	UnavailableMetrics []UnavailableMetric     `json:"unavailable_metrics"`
}

type CompetitionIntelligenceResponse struct {
	AnalyticsPolicyVersion string                   `json:"analytics_policy_version"`
	AnalyticsHorizon       string                   `json:"analytics_horizon"`
	League                 LeagueIntelligenceRow    `json:"league"`
	MatchForgeAverage      ExecutiveSummary         `json:"matchforge_average"`
	MarketSummary          []MarketSummaryRow       `json:"market_summary"`
	HPMarketSummary        []HPMarketBreakdownRow   `json:"hp_market_summary"`
	MarketReliability      *MarketReliability       `json:"market_reliability"`
	MonthlySeries          []PerformancePeriod      `json:"monthly_series"`
	Distribution           *PerformanceDistribution `json:"distribution"`
	SeasonBreakdown        []PerformanceSeason      `json:"season_breakdown"`
	Insights               []GroundedInsight        `json:"insights"`
	UnavailableMetrics     []UnavailableMetric      `json:"unavailable_metrics"`
}

func (application *App) leagueIntelligence(response http.ResponseWriter, request *http.Request) {
	horizon := request.URL.Query().Get("horizon")
	if _, err := performanceHorizonSeconds(horizon); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	payload, err := application.product.LeagueIntelligence(request.Context(), horizon)
	if err == nil {
		payload.Checkpoint = application.eventCheckpoint(request.Context(), "reports")
	}
	application.respondProduct(response, payload, err)
}

func (application *App) competitionIntelligence(response http.ResponseWriter, request *http.Request) {
	competitionID := request.PathValue("competition_id")
	if !canonicalIDPattern.MatchString(competitionID) {
		application.publicError(response, http.StatusBadRequest, "invalid competition_id")
		return
	}
	horizon := request.URL.Query().Get("horizon")
	if _, err := performanceHorizonSeconds(horizon); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	payload, err := application.product.CompetitionIntelligence(request.Context(), competitionID, horizon)
	application.respondProduct(response, payload, err)
}

func (store *PostgresProductStore) LeagueIntelligence(ctx context.Context, horizon string) (LeagueIntelligenceResponse, error) {
	if horizon == "" {
		horizon = "LATEST"
	}
	seconds, err := performanceHorizonSeconds(horizon)
	if err != nil {
		return LeagueIntelligenceResponse{}, err
	}
	metaRows, err := store.loadLeagueMetadataAndFixtures(ctx, "")
	if err != nil {
		return LeagueIntelligenceResponse{}, err
	}
	perfInput := make([]Performance, len(metaRows))
	for i, m := range metaRows {
		perfInput[i] = Performance{
			CompetitionID: m.CompetitionID,
			League:        m.League,
			Country:       m.Country,
			Continent:     m.Continent,
		}
	}
	reports, err := store.performanceReports(ctx, perfInput, seconds, horizon)
	if err != nil {
		return LeagueIntelligenceResponse{}, err
	}
	reliabilityByComp, err := store.loadMarketReliabilityBatch(ctx, metaRows)
	if err != nil {
		return LeagueIntelligenceResponse{}, err
	}
	hpByComp, globalHPMarkets, err := store.loadLeagueHPSummaries(ctx)
	if err != nil {
		return LeagueIntelligenceResponse{}, err
	}
	return buildLeagueIntelligenceResponseWithHP(horizon, time.Now().UTC(), metaRows, reports, reliabilityByComp, hpByComp, globalHPMarkets), nil
}

func (store *PostgresProductStore) CompetitionIntelligence(ctx context.Context, competitionID, horizon string) (CompetitionIntelligenceResponse, error) {
	if horizon == "" {
		horizon = "LATEST"
	}
	seconds, err := performanceHorizonSeconds(horizon)
	if err != nil {
		return CompetitionIntelligenceResponse{}, err
	}
	hpByComp, _, hpErr := store.loadLeagueHPSummaries(ctx)
	if hpErr != nil {
		return CompetitionIntelligenceResponse{}, hpErr
	}
	metaRows, err := store.loadLeagueMetadataAndFixtures(ctx, "")
	if err != nil {
		return CompetitionIntelligenceResponse{}, err
	}
	perfInput := make([]Performance, len(metaRows))
	for i, m := range metaRows {
		perfInput[i] = Performance{
			CompetitionID: m.CompetitionID,
			League:        m.League,
			Country:       m.Country,
			Continent:     m.Continent,
		}
	}
	reports, err := store.performanceReports(ctx, perfInput, seconds, horizon)
	if err != nil {
		return CompetitionIntelligenceResponse{}, err
	}
	reliabilityByComp, err := store.loadMarketReliabilityBatch(ctx, metaRows)
	if err != nil {
		return CompetitionIntelligenceResponse{}, err
	}
	overview := buildLeagueIntelligenceResponseWithHP(horizon, time.Now().UTC(), metaRows, reports, reliabilityByComp, hpByComp, nil)
	var target *LeagueIntelligenceRow
	for i := range overview.Leagues {
		if overview.Leagues[i].CompetitionID == competitionID {
			copyRow := overview.Leagues[i]
			target = &copyRow
			break
		}
	}
	if target == nil {
		return CompetitionIntelligenceResponse{}, errProductNotFound
	}
	series, distribution, seasons, err := store.loadCompetitionBreakdown(ctx, competitionID, seconds)
	if err != nil {
		return CompetitionIntelligenceResponse{}, err
	}
	if hpMonth, hpSeason, hpBreakErr := store.loadCompetitionHPBreakdown(ctx, competitionID); hpBreakErr == nil {
		priors := CompositePriors{
			TeamResultPrior: overview.Methodology.Global1X2Prior,
			HPPrior:         overview.Methodology.GlobalHPPrior,
		}
		for i := range series {
			if agg, ok := hpMonth[series[i].Period]; ok && agg.Fixtures > 0 {
				series[i].HPFixtures = agg.Fixtures
				rawHP := agg.ScoreSum / float64(agg.Fixtures)
				series[i].HPRawRate = floatPointer(rawHP)
				comp := ComputeCompositePerformance(compositeLeagueInput{
					TeamResultFixtures:   series[i].Forecasts,
					TeamResultSuccessSum: series[i].OutcomeHitRate * float64(series[i].Forecasts),
					HPFixtures:           agg.Fixtures,
					HPScoreSum:           agg.ScoreSum,
				}, priors)
				series[i].CompositeScore = comp.CompositeScore
			}
		}
		for i := range seasons {
			if agg, ok := hpSeason[seasons[i].Season]; ok && agg.Fixtures > 0 {
				seasons[i].HPFixtures = agg.Fixtures
				rawHP := agg.ScoreSum / float64(agg.Fixtures)
				seasons[i].HPRawRate = floatPointer(rawHP)
				comp := ComputeCompositePerformance(compositeLeagueInput{
					TeamResultFixtures:   seasons[i].Forecasts,
					TeamResultSuccessSum: seasons[i].OutcomeHitRate * float64(seasons[i].Forecasts),
					HPFixtures:           agg.Fixtures,
					HPScoreSum:           agg.ScoreSum,
				}, priors)
				seasons[i].CompositeScore = comp.CompositeScore
			}
		}
	}
	var reliabilityPtr *MarketReliability
	if rel, relErr := store.MarketReliability(ctx, competitionID); relErr == nil {
		reliabilityPtr = &rel
	}
	var compHPMarkets []HPMarketBreakdownRow
	if hpSummary, ok := hpByComp[competitionID]; ok {
		compHPMarkets = buildHPMarketBreakdownRows(hpSummary.Markets, nil)
	} else {
		compHPMarkets = []HPMarketBreakdownRow{}
	}
	marketRows := buildCompetitionMarketSummary(*target, reliabilityPtr)
	insights := buildCompetitionInsights(*target, overview.Summary, marketRows)

	return CompetitionIntelligenceResponse{
		AnalyticsPolicyVersion: analyticsPolicyVersion,
		AnalyticsHorizon:       horizon,
		League:                 *target,
		MatchForgeAverage:      overview.Summary,
		MarketSummary:          marketRows,
		HPMarketSummary:        compHPMarkets,
		MarketReliability:      reliabilityPtr,
		MonthlySeries:          series,
		Distribution:           distribution,
		SeasonBreakdown:        seasons,
		Insights:               insights,
		UnavailableMetrics:     defaultUnavailableMetrics(),
	}, nil
}

type leagueMetaRow struct {
	CompetitionID      string
	League             string
	Country            string
	Continent          string
	Division           *int
	CompetitionType    string
	SeasonLabel        string
	AvailabilityStatus string
	FixturesAvailable  bool
	ResultsAvailable   bool
	StandingsAvailable bool
	H2HAvailable       bool
	ForecastAvailable  bool
	XGAvailable        bool
	TeamStatsAvailable bool
	UpdatedAt          time.Time
	TotalFixtures      int
	FinishedVerified   int
	ScheduledFixtures  int
	PostponedFixtures  int
	CancelledFixtures  int
	AbandonedFixtures  int
	UnresolvedFixtures int
	TotalGoalsSum      int
	Over15Count        int
	Over25Count        int
	Over35Count        int
	BTTSCount          int
	DrawCount          int
	HomeWinCount       int
	AwayWinCount       int
	HighScoringCount   int
	GoallessCount      int
	LatestKickoffAt    *time.Time
}

func (store *PostgresProductStore) loadLeagueMetadataAndFixtures(ctx context.Context, competitionID string) ([]leagueMetaRow, error) {
	query := `
		WITH served_fixtures AS (
			SELECT pf.fixture_id, pf.competition_id, pf.kickoff_at, pf.status,
			       pf.result_score_basis, pf.identity_status, pf.home_score, pf.away_score
			FROM football.product_fixtures pf
			WHERE NOT EXISTS (
				SELECT 1 FROM football.fixture_identity_resolutions r
				WHERE r.member_fixture_id = pf.fixture_id AND r.active
				  AND (r.resolution_status IN ('AMBIGUOUS_QUARANTINED', 'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
				       OR (r.resolution_status = 'DUPLICATE_RESOLVED' AND r.representative_fixture_id <> r.member_fixture_id))
			)
		),
		agg AS (
			SELECT
				competition_id,
				COUNT(*)::int AS total_fixtures,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score IS NOT NULL AND away_score IS NOT NULL)::int AS finished_verified,
				COUNT(*) FILTER (WHERE status = 'SCHEDULED')::int AS scheduled_fixtures,
				COUNT(*) FILTER (WHERE status = 'POSTPONED')::int AS postponed_fixtures,
				COUNT(*) FILTER (WHERE status = 'CANCELLED')::int AS cancelled_fixtures,
				COUNT(*) FILTER (WHERE status = 'ABANDONED')::int AS abandoned_fixtures,
				COUNT(*) FILTER (WHERE status IN ('SCHEDULED', 'LIVE') OR (status = 'FINISHED' AND identity_status <> 'VERIFIED'))::int AS unresolved_fixtures,
				COALESCE(SUM(home_score + away_score) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score IS NOT NULL AND away_score IS NOT NULL), 0)::int AS total_goals_sum,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score + away_score > 1)::int AS over_1_5_count,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score + away_score > 2)::int AS over_2_5_count,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score + away_score > 3)::int AS over_3_5_count,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score > 0 AND away_score > 0)::int AS btts_count,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score = away_score)::int AS draw_count,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score > away_score)::int AS home_win_count,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND away_score > home_score)::int AS away_win_count,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score + away_score >= 4)::int AS high_scoring_count,
				COUNT(*) FILTER (WHERE status = 'FINISHED' AND result_score_basis = 'REGULATION_90' AND identity_status = 'VERIFIED' AND home_score = 0 AND away_score = 0)::int AS goalless_count,
				MAX(kickoff_at) AS latest_kickoff_at
			FROM served_fixtures
			GROUP BY competition_id
		)
		SELECT
			pc.competition_id::text, pc.name, COALESCE(pc.geographic_scope, pc.country), pc.continent,
			pc.division, pc.competition_type, pc.season_label, pc.availability_status,
			pc.fixtures_available, pc.results_available, pc.standings_available, pc.h2h_available,
			pc.forecast_available, pc.xg_available, pc.team_stats_available, pc.updated_at,
			COALESCE(a.total_fixtures, 0), COALESCE(a.finished_verified, 0), COALESCE(a.scheduled_fixtures, 0),
			COALESCE(a.postponed_fixtures, 0), COALESCE(a.cancelled_fixtures, 0), COALESCE(a.abandoned_fixtures, 0),
			COALESCE(a.unresolved_fixtures, 0), COALESCE(a.total_goals_sum, 0), COALESCE(a.over_1_5_count, 0),
			COALESCE(a.over_2_5_count, 0), COALESCE(a.over_3_5_count, 0), COALESCE(a.btts_count, 0),
			COALESCE(a.draw_count, 0), COALESCE(a.home_win_count, 0), COALESCE(a.away_win_count, 0),
			COALESCE(a.high_scoring_count, 0), COALESCE(a.goalless_count, 0), a.latest_kickoff_at
		FROM football.product_competitions pc
		LEFT JOIN agg a ON a.competition_id = pc.competition_id
		WHERE NOT football.product_competition_retired(pc.competition_id)`
	args := []any{}
	if competitionID != "" {
		var id pgtype.UUID
		if err := id.Scan(competitionID); err != nil {
			return nil, err
		}
		args = append(args, id)
		query += fmt.Sprintf(" AND pc.competition_id = football.product_competition_root($%d)", len(args))
	}
	query += ` ORDER BY pc.continent COLLATE "C", COALESCE(pc.geographic_scope, pc.country) COLLATE "C", pc.name COLLATE "C", pc.competition_id`

	rows, err := store.pool.Query(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	var result []leagueMetaRow
	for rows.Next() {
		var row leagueMetaRow
		var division *int16
		if err := rows.Scan(
			&row.CompetitionID, &row.League, &row.Country, &row.Continent,
			&division, &row.CompetitionType, &row.SeasonLabel, &row.AvailabilityStatus,
			&row.FixturesAvailable, &row.ResultsAvailable, &row.StandingsAvailable, &row.H2HAvailable,
			&row.ForecastAvailable, &row.XGAvailable, &row.TeamStatsAvailable, &row.UpdatedAt,
			&row.TotalFixtures, &row.FinishedVerified, &row.ScheduledFixtures,
			&row.PostponedFixtures, &row.CancelledFixtures, &row.AbandonedFixtures,
			&row.UnresolvedFixtures, &row.TotalGoalsSum, &row.Over15Count,
			&row.Over25Count, &row.Over35Count, &row.BTTSCount,
			&row.DrawCount, &row.HomeWinCount, &row.AwayWinCount,
			&row.HighScoringCount, &row.GoallessCount, &row.LatestKickoffAt,
		); err != nil {
			return nil, err
		}
		if division != nil {
			v := int(*division)
			row.Division = &v
		}
		result = append(result, row)
	}
	return result, rows.Err()
}

type marketReliabilitySelection struct {
	MarketID        string         `json:"market_id"`
	Parameters      map[string]any `json:"parameters"`
	Selection       string         `json:"selection"`
	Matches         int            `json:"matches"`
	MeanProbability *float64       `json:"mean_probability"`
	ObservedRate    *float64       `json:"observed_rate"`
	Brier           *float64       `json:"brier"`
}

type marketReliabilityPayload struct {
	Selections []marketReliabilitySelection `json:"selections"`
}

func (store *PostgresProductStore) loadMarketReliabilityBatch(ctx context.Context, metaRows []leagueMetaRow) (map[string]marketReliabilityPayload, error) {
	result := map[string]marketReliabilityPayload{}
	if len(metaRows) == 0 {
		return result, nil
	}
	ids := make([]pgtype.UUID, len(metaRows))
	for i, m := range metaRows {
		if err := ids[i].Scan(m.CompetitionID); err != nil {
			return nil, err
		}
	}
	rows, err := store.pool.Query(ctx, `
		SELECT DISTINCT ON (r.scope_id) r.scope_id::text, r.record_bytes
		FROM football.product_read_reports r
		WHERE r.report_kind = 'MARKET_RELIABILITY' AND r.scope_id = ANY($1::uuid[])
		ORDER BY r.scope_id, r.source_observed_at DESC, r.registered_at DESC, r.input_sha256`, ids)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var compID string
		var raw []byte
		if err := rows.Scan(&compID, &raw); err != nil {
			return nil, err
		}
		var payload marketReliabilityPayload
		if err := json.Unmarshal(raw, &payload); err == nil {
			result[compID] = payload
		}
	}
	return result, rows.Err()
}

type performanceBreakdownRow struct {
	KickoffAt       time.Time
	HomeScore       int
	AwayScore       int
	OutcomeKnownAt  *time.Time
	KnowledgeCutoff time.Time
	Probabilities   map[string]float64
}

func (store *PostgresProductStore) loadCompetitionBreakdown(ctx context.Context, competitionID string, seconds int) ([]PerformancePeriod, *PerformanceDistribution, []PerformanceSeason, error) {
	var id pgtype.UUID
	if err := id.Scan(competitionID); err != nil {
		return nil, nil, nil, err
	}
	rows, err := store.pool.Query(ctx, `
		SELECT kickoff_at, home_score, away_score, outcome_known_at, knowledge_cutoff, probabilities
		FROM football.public_performance_rows($1, $2)
		ORDER BY kickoff_at, fixture_id`, id, seconds)
	if err != nil {
		return nil, nil, nil, err
	}
	defer rows.Close()
	var records []performanceBreakdownRow
	for rows.Next() {
		var r performanceBreakdownRow
		var home, away int16
		var probsRaw []byte
		if err := rows.Scan(&r.KickoffAt, &home, &away, &r.OutcomeKnownAt, &r.KnowledgeCutoff, &probsRaw); err != nil {
			return nil, nil, nil, err
		}
		r.HomeScore, r.AwayScore = int(home), int(away)
		if err := json.Unmarshal(probsRaw, &r.Probabilities); err != nil {
			continue
		}
		records = append(records, r)
	}
	if err := rows.Err(); err != nil {
		return nil, nil, nil, err
	}
	series, dist, seasons := computeBreakdown(records)
	return series, dist, seasons, nil
}

func computeBreakdown(records []performanceBreakdownRow) ([]PerformancePeriod, *PerformanceDistribution, []PerformanceSeason) {
	if len(records) == 0 {
		return []PerformancePeriod{}, nil, []PerformanceSeason{}
	}
	baselines := computeSequentialBaselines(records)
	type bucket struct {
		rows  []performanceBreakdownRow
		bases []map[string]float64
	}
	byMonth := map[string]*bucket{}
	bySeason := map[string]*bucket{}
	for i, r := range records {
		mKey := r.KickoffAt.UTC().Format("2006-01")
		if byMonth[mKey] == nil {
			byMonth[mKey] = &bucket{}
		}
		byMonth[mKey].rows = append(byMonth[mKey].rows, r)
		byMonth[mKey].bases = append(byMonth[mKey].bases, baselines[i])

		sKey := seasonForKickoff(r.KickoffAt)
		if bySeason[sKey] == nil {
			bySeason[sKey] = &bucket{}
		}
		bySeason[sKey].rows = append(bySeason[sKey].rows, r)
		bySeason[sKey].bases = append(bySeason[sKey].bases, baselines[i])
	}

	monthKeys := make([]string, 0, len(byMonth))
	for k := range byMonth {
		monthKeys = append(monthKeys, k)
	}
	sort.Strings(monthKeys)
	series := make([]PerformancePeriod, 0, len(monthKeys))
	for _, k := range monthKeys {
		b := byMonth[k]
		hit, brier, baseBrier, logLoss, goalsHit, bttsHit := aggregateBucketMetrics(b.rows, b.bases)
		series = append(series, PerformancePeriod{
			Period:            k,
			Forecasts:         len(b.rows),
			OutcomeHitRate:    hit,
			Brier:             brier,
			BaselineBrier:     baseBrier,
			BrierSkill:        brierSkillPtr(brier, baseBrier),
			LogLoss:           logLoss,
			TotalGoalsHitRate: goalsHit,
			BTTSHitRate:       bttsHit,
		})
	}

	var qualifying []PerformancePeriod
	for _, p := range series {
		if p.Forecasts >= 5 {
			qualifying = append(qualifying, p)
		}
	}
	var dist *PerformanceDistribution
	if len(qualifying) >= 2 {
		dist = computeDistribution(qualifying)
	}

	seasonKeys := make([]string, 0, len(bySeason))
	for k := range bySeason {
		seasonKeys = append(seasonKeys, k)
	}
	sort.Strings(seasonKeys)
	seasons := make([]PerformanceSeason, 0, len(seasonKeys))
	for _, k := range seasonKeys {
		b := bySeason[k]
		hit, brier, baseBrier, logLoss, goalsHit, bttsHit := aggregateBucketMetrics(b.rows, b.bases)
		totalGoals, over25, btts := 0, 0, 0
		for _, r := range b.rows {
			g := r.HomeScore + r.AwayScore
			totalGoals += g
			if g > 2 {
				over25++
			}
			if r.HomeScore > 0 && r.AwayScore > 0 {
				btts++
			}
		}
		n := float64(len(b.rows))
		seasons = append(seasons, PerformanceSeason{
			Season:            k,
			Forecasts:         len(b.rows),
			OutcomeHitRate:    hit,
			Brier:             brier,
			BaselineBrier:     baseBrier,
			BrierSkill:        brierSkillPtr(brier, baseBrier),
			LogLoss:           logLoss,
			TotalGoalsHitRate: goalsHit,
			BTTSHitRate:       bttsHit,
			AvgGoals:          float64(totalGoals) / n,
			Over25Rate:        float64(over25) / n,
			BTTSRate:          float64(btts) / n,
		})
	}
	return series, dist, seasons
}

func computeSequentialBaselines(records []performanceBreakdownRow) []map[string]float64 {
	type knownEvent struct {
		knownAt time.Time
		outcome string
	}
	events := make([]knownEvent, 0, len(records))
	for _, r := range records {
		if r.OutcomeKnownAt != nil && r.OutcomeKnownAt.After(r.KickoffAt) {
			events = append(events, knownEvent{knownAt: *r.OutcomeKnownAt, outcome: matchOutcome(r.HomeScore, r.AwayScore)})
		}
	}
	sort.Slice(events, func(i, j int) bool { return events[i].knownAt.Before(events[j].knownAt) })

	order := make([]int, len(records))
	for i := range order {
		order[i] = i
	}
	sort.Slice(order, func(i, j int) bool { return records[order[i]].KnowledgeCutoff.Before(records[order[j]].KnowledgeCutoff) })

	counts := map[string]float64{"home": 1, "draw": 1, "away": 1}
	total := 3.0
	baselines := make([]map[string]float64, len(records))
	evIdx := 0
	for _, idx := range order {
		cutoff := records[idx].KnowledgeCutoff
		for evIdx < len(events) && !events[evIdx].knownAt.After(cutoff) {
			counts[events[evIdx].outcome]++
			total++
			evIdx++
		}
		baselines[idx] = map[string]float64{
			"home": counts["home"] / total,
			"draw": counts["draw"] / total,
			"away": counts["away"] / total,
		}
	}
	return baselines
}

func aggregateBucketMetrics(rows []performanceBreakdownRow, bases []map[string]float64) (hit, brier, baseBrier, logLoss, goalsHit, bttsHit float64) {
	n := float64(len(rows))
	outcomes := []string{"home", "draw", "away"}
	for i, r := range rows {
		actual := matchOutcome(r.HomeScore, r.AwayScore)
		bestKey := "home"
		bestVal := -1.0
		for _, k := range outcomes {
			v := r.Probabilities[k]
			if v > bestVal {
				bestVal = v
				bestKey = k
			}
			target := 0.0
			if k == actual {
				target = 1.0
			}
			brier += (v - target) * (v - target)
			baseBrier += (bases[i][k] - target) * (bases[i][k] - target)
		}
		if bestKey == actual {
			hit++
		}
		pActual := math.Max(r.Probabilities[actual], 1e-15)
		logLoss -= math.Log(pActual)
		if (r.Probabilities["total_over_2_5"] >= 0.5) == (r.HomeScore+r.AwayScore > 2) {
			goalsHit++
		}
		if (r.Probabilities["btts_yes"] >= 0.5) == (r.HomeScore > 0 && r.AwayScore > 0) {
			bttsHit++
		}
	}
	return hit / n, brier / n, baseBrier / n, logLoss / n, goalsHit / n, bttsHit / n
}

func computeDistribution(qualifying []PerformancePeriod) *PerformanceDistribution {
	hitRates := make([]float64, len(qualifying))
	briers := make([]float64, len(qualifying))
	var skills []float64
	for i, p := range qualifying {
		hitRates[i] = p.OutcomeHitRate
		briers[i] = p.Brier
		if p.BrierSkill != nil {
			skills = append(skills, *p.BrierSkill)
		}
	}
	sort.Float64s(hitRates)
	sort.Float64s(briers)
	sort.Float64s(skills)
	meanBrier := 0.0
	for _, b := range briers {
		meanBrier += b
	}
	meanBrier /= float64(len(briers))
	variance := 0.0
	for _, b := range briers {
		d := b - meanBrier
		variance += d * d
	}
	stdBrier := math.Sqrt(variance / float64(len(briers)))

	dist := &PerformanceDistribution{
		Periods:       len(qualifying),
		MinHitRate:    hitRates[0],
		MedianHitRate: medianSorted(hitRates),
		MaxHitRate:    hitRates[len(hitRates)-1],
		MinBrier:      briers[0],
		MedianBrier:   medianSorted(briers),
		MaxBrier:      briers[len(briers)-1],
		StdBrier:      stdBrier,
	}
	if len(skills) > 0 {
		dist.MinBrierSkill = floatPointer(skills[0])
		dist.MedianBrierSkill = floatPointer(medianSorted(skills))
		dist.MaxBrierSkill = floatPointer(skills[len(skills)-1])
	}
	return dist
}

func medianSorted(values []float64) float64 {
	n := len(values)
	if n == 0 {
		return 0
	}
	if n%2 == 1 {
		return values[n/2]
	}
	return (values[n/2-1] + values[n/2]) / 2.0
}

func seasonForKickoff(kickoff time.Time) string {
	utc := kickoff.UTC()
	year := utc.Year()
	if utc.Month() < time.July {
		year--
	}
	return fmt.Sprintf("%d/%02d", year, (year+1)%100)
}

func matchOutcome(home, away int) string {
	if home > away {
		return "home"
	}
	if away > home {
		return "away"
	}
	return "draw"
}

func brierSkillPtr(brier, baseline float64) *float64 {
	if baseline <= 0 {
		return nil
	}
	return floatPointer(1.0 - (brier / baseline))
}

func buildLeagueIntelligenceResponse(
	horizon string,
	now time.Time,
	metaRows []leagueMetaRow,
	reports map[string]Performance,
	reliability map[string]marketReliabilityPayload,
) LeagueIntelligenceResponse {
	return buildLeagueIntelligenceResponseWithHP(horizon, now, metaRows, reports, reliability, nil, nil)
}

func buildLeagueIntelligenceResponseWithHP(
	horizon string,
	now time.Time,
	metaRows []leagueMetaRow,
	reports map[string]Performance,
	reliability map[string]marketReliabilityPayload,
	hpByComp map[string]leagueHPSummary,
	globalHPMarkets []HPMarketBreakdownRow,
) LeagueIntelligenceResponse {
	leagues := make([]LeagueIntelligenceRow, 0, len(metaRows))
	compInputs := make([]compositeLeagueInput, 0, len(metaRows))
	for _, meta := range metaRows {
		report := reports[meta.CompetitionID]
		row := composeLeagueRow(meta, report, now)
		leagues = append(leagues, row)

		var n1x2 int
		var s1x2 float64
		if report.ReportStatus == "READY" && report.Forecasts > 0 && report.OutcomeHitRate != nil {
			n1x2 = report.Forecasts
			s1x2 = *report.OutcomeHitRate * float64(report.Forecasts)
		}
		hp := hpByComp[meta.CompetitionID]
		compInputs = append(compInputs, compositeLeagueInput{
			TeamResultFixtures:   n1x2,
			TeamResultSuccessSum: s1x2,
			HPFixtures:           hp.HPFixtures,
			HPScoreSum:           hp.HPScoreSum,
			HPWonSelections:      hp.WonSelections,
			HPLostSelections:     hp.LostSelections,
			HPVoidSelections:     hp.VoidSelections,
			HPPendingSelections:  hp.PendingSelections,
		})
	}

	priors := ComputeGlobalPriors(compInputs)
	for i := range leagues {
		c := ComputeCompositePerformance(compInputs[i], priors)
		leagues[i].Composite = &c
	}

	predTop := rankPredictionPerformance(leagues)
	entTop := rankEntertainment(leagues)
	covTop := rankDataCoverage(leagues)

	predRanks := map[string]int{}
	for _, e := range predTop {
		predRanks[e.CompetitionID] = e.Rank
	}
	entRanks := map[string]int{}
	for _, e := range entTop {
		entRanks[e.CompetitionID] = e.Rank
	}
	covRanks := map[string]int{}
	for _, e := range covTop {
		covRanks[e.CompetitionID] = e.Rank
	}
	for i := range leagues {
		if r, ok := predRanks[leagues[i].CompetitionID]; ok {
			leagues[i].PredictionRank = &r
		}
		if r, ok := entRanks[leagues[i].CompetitionID]; ok {
			leagues[i].EntertainmentRank = &r
		}
		if r, ok := covRanks[leagues[i].CompetitionID]; ok {
			leagues[i].CoverageRank = &r
		}
	}

	marketSummary := buildAggregateMarketSummary(leagues, reliability)
	summary := buildExecutiveSummary(leagues, predTop, marketSummary)
	summary.TotalSettledHPFixtures = priors.HPTotalFixtures
	summary.OverallTeamResultPrior = priors.TeamResultPrior
	summary.OverallHPPerformance = priors.HPPrior
	if priors.TeamResultPrior != nil && priors.HPPrior != nil {
		overall := (CompositeWeight1X2 * (*priors.TeamResultPrior)) + (CompositeWeightHP * (*priors.HPPrior))
		summary.OverallCompositeScore = &overall
	}

	insights := buildOverviewInsights(leagues, summary, marketSummary)
	if globalHPMarkets == nil {
		globalHPMarkets = []HPMarketBreakdownRow{}
	}

	resp := LeagueIntelligenceResponse{
		AnalyticsPolicyVersion: analyticsPolicyVersion,
		AnalyticsHorizon:       horizon,
		GeneratedAt:            now,
		Summary:                summary,
		Methodology: RankingMethodology{
			PredictionMinSample:    minPredictionSample,
			EntertainmentMinSample: minEntertainmentSample,
			CoverageMinFixtures:    minCoverageFixtures,
			CompositeVersion:       CompositeMethodologyVersion,
			CompositeWeight1X2:     CompositeWeight1X2,
			CompositeWeightHP:      CompositeWeightHP,
			CompositePriorK:        CompositePriorStrengthK,
			CompositeMin1X2:        CompositeMin1X2Fixtures,
			CompositeMinHP:         CompositeMinHPFixtures,
			Global1X2Prior:         priors.TeamResultPrior,
			GlobalHPPrior:          priors.HPPrior,
			Note:                   fmt.Sprintf("Primary league grade uses %s: LPS = (%.0f%% × adjusted 1X2) + (%.0f%% × adjusted High Probability fixture-balanced score) with shrinkage k=%.0f. Qualified grades require ≥%d settled 1X2 fixtures and ≥%d settled HP fixtures; missing components are never zeroed or reweighted. LPS is a historical performance index, not a match-outcome probability.", CompositeMethodologyVersion, CompositeWeight1X2*100, CompositeWeightHP*100, CompositePriorStrengthK, CompositeMin1X2Fixtures, CompositeMinHPFixtures),
		},
		MarketSummary:      marketSummary,
		HPMarketSummary:    globalHPMarkets,
		Insights:           insights,
		Leagues:            leagues,
		UnavailableMetrics: defaultUnavailableMetrics(),
	}
	resp.Rankings.PredictionPerformance = limitTen(predTop)
	resp.Rankings.Entertainment = limitTen(entTop)
	resp.Rankings.DataCoverage = limitTen(covTop)
	return resp
}

func composeLeagueRow(meta leagueMetaRow, report Performance, now time.Time) LeagueIntelligenceRow {
	var brierSkill *float64
	if report.Brier != nil && report.BaselineBrier != nil && *report.BaselineBrier > 0 {
		brierSkill = floatPointer(1.0 - (*report.Brier / *report.BaselineBrier))
	}
	var logLossSkill *float64
	if report.LogLoss != nil && report.BaselineLogLoss != nil {
		logLossSkill = floatPointer(*report.BaselineLogLoss - *report.LogLoss)
	}

	trend := computeTrend(report.Forecasts, report.Brier, report.LatestFiftyBrier)

	var ent EntertainmentProfile
	ent.VerifiedMatches = meta.FinishedVerified
	if meta.FinishedVerified > 0 {
		n := float64(meta.FinishedVerified)
		ent.AvgGoals = floatPointer(float64(meta.TotalGoalsSum) / n)
		ent.Over15Rate = floatPointer(float64(meta.Over15Count) / n)
		ent.Over25Rate = floatPointer(float64(meta.Over25Count) / n)
		ent.Over35Rate = floatPointer(float64(meta.Over35Count) / n)
		ent.BTTSRate = floatPointer(float64(meta.BTTSCount) / n)
		ent.DrawRate = floatPointer(float64(meta.DrawCount) / n)
		ent.HomeWinRate = floatPointer(float64(meta.HomeWinCount) / n)
		ent.AwayWinRate = floatPointer(float64(meta.AwayWinCount) / n)
		ent.HighScoringRate = floatPointer(float64(meta.HighScoringCount) / n)
		ent.GoallessRate = floatPointer(float64(meta.GoallessCount) / n)
	}

	var settledCov *float64
	if meta.FinishedVerified > 0 {
		cov := math.Min(1.0, float64(report.Forecasts)/float64(meta.FinishedVerified))
		settledCov = floatPointer(cov)
	}

	capCount := 0
	for _, flag := range []bool{
		meta.FixturesAvailable, meta.ResultsAvailable, meta.StandingsAvailable,
		meta.H2HAvailable, meta.ForecastAvailable, meta.TeamStatsAvailable,
	} {
		if flag {
			capCount++
		}
	}
	capScore := float64(capCount) / 6.0

	freshDays := int(math.Max(0, now.Sub(meta.UpdatedAt).Hours()/24.0))
	isStale := freshDays > staleWarningDays
	freshFactor := 0.0
	if freshDays <= freshWindowDays {
		freshFactor = 1.0
	} else if freshDays <= staleWarningDays {
		freshFactor = 0.5
	}
	readyFactor := 0.0
	if report.ReportStatus == "READY" {
		readyFactor = 1.0
	}
	settledFactor := 0.0
	if settledCov != nil {
		settledFactor = *settledCov
	}
	covScore := (0.45 * settledFactor) + (0.30 * capScore) + (0.15 * readyFactor) + (0.10 * freshFactor)

	rating := report.Rating
	if rating == "" {
		rating = "UNRATED"
	}
	status := report.ReportStatus
	if status == "" {
		status = "EMPTY"
	}

	return LeagueIntelligenceRow{
		CompetitionID:      meta.CompetitionID,
		League:             meta.League,
		Country:            meta.Country,
		Continent:          meta.Continent,
		Division:           meta.Division,
		CompetitionType:    meta.CompetitionType,
		SeasonLabel:        meta.SeasonLabel,
		ReportStatus:       status,
		Rating:             rating,
		SampleConfidence:   sampleConfidence(report.Forecasts),
		Forecasts:          report.Forecasts,
		OutcomeHitRate:     report.OutcomeHitRate,
		Brier:              report.Brier,
		LogLoss:            report.LogLoss,
		BaselineBrier:      report.BaselineBrier,
		BaselineLogLoss:    report.BaselineLogLoss,
		BrierSkill:         brierSkill,
		LogLossSkill:       logLossSkill,
		ExactScoreRate:     report.ExactScoreRate,
		TopThreeScoreRate:  report.TopThreeRate,
		TopFiveScoreRate:   report.TopFiveRate,
		TotalGoalsHitRate:  report.TotalsHitRate,
		BTTSHitRate:        report.BTTSHitRate,
		LatestFiftyBrier:   report.LatestFiftyBrier,
		LatestFiftyLogLoss: report.LatestFiftyLog,
		Trend:              trend,
		Entertainment:      ent,
		Coverage: CoverageProfile{
			TotalFixtures:           meta.TotalFixtures,
			FinishedVerified:        meta.FinishedVerified,
			ScheduledFixtures:       meta.ScheduledFixtures,
			PostponedFixtures:       meta.PostponedFixtures,
			CancelledFixtures:       meta.CancelledFixtures,
			AbandonedFixtures:       meta.AbandonedFixtures,
			UnresolvedFixtures:      meta.UnresolvedFixtures,
			SettledForecastCoverage: settledCov,
			CapabilityScore:         capScore,
			CoverageScore:           covScore,
			AvailabilityStatus:      meta.AvailabilityStatus,
			ForecastAvailable:       meta.ForecastAvailable,
			ResultsAvailable:        meta.ResultsAvailable,
			FixturesAvailable:       meta.FixturesAvailable,
			StandingsAvailable:      meta.StandingsAvailable,
			H2HAvailable:            meta.H2HAvailable,
			XGAvailable:             meta.XGAvailable,
			TeamStatsAvailable:      meta.TeamStatsAvailable,
			UpdatedAt:               meta.UpdatedAt,
			LatestKickoffAt:         meta.LatestKickoffAt,
			FreshnessDays:           &freshDays,
			IsStale:                 isStale,
		},
	}
}

func computeTrend(forecasts int, fullBrier, recentBrier *float64) PerformanceTrend {
	recent := forecasts
	if recent > 50 {
		recent = 50
	}
	if forecasts < minPredictionSample || fullBrier == nil || recentBrier == nil {
		return PerformanceTrend{Direction: "INSUFFICIENT_DATA", RecentForecasts: recent}
	}
	delta := *recentBrier - *fullBrier
	direction := "STABLE"
	if delta <= -0.01 {
		direction = "IMPROVING"
	} else if delta >= 0.01 {
		direction = "DECLINING"
	}
	return PerformanceTrend{Direction: direction, BrierDelta: &delta, RecentForecasts: recent}
}

func sampleConfidence(forecasts int) string {
	switch {
	case forecasts >= 200:
		return "HIGH"
	case forecasts >= 100:
		return "MODERATE"
	case forecasts >= minPredictionSample:
		return "LIMITED"
	default:
		return "INSUFFICIENT"
	}
}

func ratingTierOrder(rating string) int {
	switch rating {
	case "STRONG":
		return 3
	case "GOOD":
		return 2
	case "WATCH":
		return 1
	default:
		return 0
	}
}

func rankPredictionPerformance(leagues []LeagueIntelligenceRow) []RankingEntry {
	var eligible []LeagueIntelligenceRow
	for _, l := range leagues {
		if l.Composite != nil && l.Composite.Status == "QUALIFIED" && l.Composite.CompositeScore != nil {
			eligible = append(eligible, l)
		}
	}
	sort.Slice(eligible, func(i, j int) bool {
		a, b := eligible[i], eligible[j]
		if *a.Composite.CompositeScore != *b.Composite.CompositeScore {
			return *a.Composite.CompositeScore > *b.Composite.CompositeScore
		}
		aHP, bHP := derefOrZero(a.Composite.HPAdjustedRate), derefOrZero(b.Composite.HPAdjustedRate)
		if aHP != bHP {
			return aHP > bHP
		}
		a1x2, b1x2 := derefOrZero(a.Composite.TeamResultAdjustedRate), derefOrZero(b.Composite.TeamResultAdjustedRate)
		if a1x2 != b1x2 {
			return a1x2 > b1x2
		}
		minA := a.Composite.TeamResultFixtures
		if a.Composite.HPFixtures < minA {
			minA = a.Composite.HPFixtures
		}
		minB := b.Composite.TeamResultFixtures
		if b.Composite.HPFixtures < minB {
			minB = b.Composite.HPFixtures
		}
		if minA != minB {
			return minA > minB
		}
		return a.CompetitionID < b.CompetitionID
	})
	entries := make([]RankingEntry, len(eligible))
	for i, l := range eligible {
		c := l.Composite
		entries[i] = RankingEntry{
			Rank:          i + 1,
			CompetitionID: l.CompetitionID,
			RankingReason: fmt.Sprintf(
				"Composite %.1f%% · 1X2 %.1f%% adj (n=%d) · HP %.1f%% adj (n=%d)",
				*c.CompositeScore*100,
				derefOrZero(c.TeamResultAdjustedRate)*100,
				c.TeamResultFixtures,
				derefOrZero(c.HPAdjustedRate)*100,
				c.HPFixtures,
			),
			League: l,
		}
	}
	return entries
}

func rankEntertainment(leagues []LeagueIntelligenceRow) []RankingEntry {
	var eligible []LeagueIntelligenceRow
	for _, l := range leagues {
		if l.Entertainment.VerifiedMatches >= minEntertainmentSample && l.Entertainment.AvgGoals != nil {
			eligible = append(eligible, l)
		}
	}
	sort.Slice(eligible, func(i, j int) bool {
		a, b := eligible[i], eligible[j]
		if *a.Entertainment.AvgGoals != *b.Entertainment.AvgGoals {
			return *a.Entertainment.AvgGoals > *b.Entertainment.AvgGoals
		}
		aO25, bO25 := derefOrZero(a.Entertainment.Over25Rate), derefOrZero(b.Entertainment.Over25Rate)
		if aO25 != bO25 {
			return aO25 > bO25
		}
		aBTTS, bBTTS := derefOrZero(a.Entertainment.BTTSRate), derefOrZero(b.Entertainment.BTTSRate)
		if aBTTS != bBTTS {
			return aBTTS > bBTTS
		}
		if a.Entertainment.VerifiedMatches != b.Entertainment.VerifiedMatches {
			return a.Entertainment.VerifiedMatches > b.Entertainment.VerifiedMatches
		}
		return a.CompetitionID < b.CompetitionID
	})
	entries := make([]RankingEntry, len(eligible))
	for i, l := range eligible {
		entries[i] = RankingEntry{
			Rank:          i + 1,
			CompetitionID: l.CompetitionID,
			RankingReason: fmt.Sprintf("%.2f goals/match · %.1f%% Over 2.5 · %.1f%% BTTS across %d verified matches", *l.Entertainment.AvgGoals, derefOrZero(l.Entertainment.Over25Rate)*100, derefOrZero(l.Entertainment.BTTSRate)*100, l.Entertainment.VerifiedMatches),
			League:        l,
		}
	}
	return entries
}

func rankDataCoverage(leagues []LeagueIntelligenceRow) []RankingEntry {
	var eligible []LeagueIntelligenceRow
	for _, l := range leagues {
		if l.Coverage.TotalFixtures >= minCoverageFixtures {
			eligible = append(eligible, l)
		}
	}
	sort.Slice(eligible, func(i, j int) bool {
		a, b := eligible[i], eligible[j]
		if a.Coverage.CoverageScore != b.Coverage.CoverageScore {
			return a.Coverage.CoverageScore > b.Coverage.CoverageScore
		}
		if a.Forecasts != b.Forecasts {
			return a.Forecasts > b.Forecasts
		}
		if a.Coverage.FinishedVerified != b.Coverage.FinishedVerified {
			return a.Coverage.FinishedVerified > b.Coverage.FinishedVerified
		}
		return a.CompetitionID < b.CompetitionID
	})
	entries := make([]RankingEntry, len(eligible))
	for i, l := range eligible {
		covPct := derefOrZero(l.Coverage.SettledForecastCoverage) * 100
		freshText := "fresh"
		if l.Coverage.IsStale {
			freshText = fmt.Sprintf("stale (%dd)", *l.Coverage.FreshnessDays)
		}
		entries[i] = RankingEntry{
			Rank:          i + 1,
			CompetitionID: l.CompetitionID,
			RankingReason: fmt.Sprintf("%.0f%% settled forecast coverage (%d/%d verified matches) · %.0f%% capabilities · %s", covPct, l.Forecasts, l.Coverage.FinishedVerified, l.Coverage.CapabilityScore*100, freshText),
			League:        l,
		}
	}
	return entries
}

func buildExecutiveSummary(leagues []LeagueIntelligenceRow, predTop []RankingEntry, markets []MarketSummaryRow) ExecutiveSummary {
	summary := ExecutiveSummary{TotalLeagues: len(leagues)}
	var hitSum, brierSum, baseBrierSum, goalsHitSum, bttsHitSum float64
	var hitWeight, brierWeight, goalsWeight, bttsWeight int

	for _, l := range leagues {
		if l.Rating == "UNRATED" {
			summary.UnratedLeagues++
		} else {
			summary.RatedLeagues++
		}
		if l.Composite != nil {
			switch l.Composite.Status {
			case "QUALIFIED":
				summary.QualifiedCompositeLeagues++
			case "PROVISIONAL":
				summary.ProvisionalCompositeLeagues++
			}
		}
		summary.TotalSettledPredictions += l.Forecasts
		if l.Trend.Direction == "IMPROVING" {
			summary.ImprovingLeagues++
		} else if l.Trend.Direction == "DECLINING" {
			summary.DecliningLeagues++
		}
		if l.Coverage.IsStale {
			summary.StaleLeagues++
		}
		if l.Rating == "WATCH" || l.ReportStatus == "FAILED" || l.Coverage.IsStale {
			summary.AttentionLeagues++
		}
		if l.Forecasts > 0 && l.ReportStatus == "READY" {
			w := float64(l.Forecasts)
			if l.OutcomeHitRate != nil {
				hitSum += *l.OutcomeHitRate * w
				hitWeight += l.Forecasts
			}
			if l.Brier != nil && l.BaselineBrier != nil {
				brierSum += *l.Brier * w
				baseBrierSum += *l.BaselineBrier * w
				brierWeight += l.Forecasts
			}
			if l.TotalGoalsHitRate != nil {
				goalsHitSum += *l.TotalGoalsHitRate * w
				goalsWeight += l.Forecasts
			}
			if l.BTTSHitRate != nil {
				bttsHitSum += *l.BTTSHitRate * w
				bttsWeight += l.Forecasts
			}
		}
	}
	if hitWeight > 0 {
		summary.OverallHitRate = floatPointer(hitSum / float64(hitWeight))
	}
	if brierWeight > 0 {
		brier := brierSum / float64(brierWeight)
		base := baseBrierSum / float64(brierWeight)
		summary.OverallBrier = &brier
		summary.OverallBaselineBrier = &base
		summary.OverallBrierSkill = brierSkillPtr(brier, base)
	}
	if goalsWeight > 0 {
		summary.OverallTotalGoalsRate = floatPointer(goalsHitSum / float64(goalsWeight))
	}
	if bttsWeight > 0 {
		summary.OverallBTTSRate = floatPointer(bttsHitSum / float64(bttsWeight))
	}
	if len(predTop) > 0 {
		best := predTop[0].League
		metricLabel := "Composite score"
		var metricValue *float64
		sampleSize := best.Forecasts
		if best.Composite != nil && best.Composite.CompositeScore != nil {
			metricValue = best.Composite.CompositeScore
			if best.Composite.HPFixtures < sampleSize {
				sampleSize = best.Composite.HPFixtures
			}
		} else {
			metricLabel = "Brier skill"
			metricValue = best.BrierSkill
		}
		summary.BestPerformingLeague = &LeagueHighlight{
			CompetitionID: best.CompetitionID,
			League:        best.League,
			Country:       best.Country,
			MetricLabel:   metricLabel,
			MetricValue:   metricValue,
			SampleSize:    sampleSize,
		}
	}
	var strongest *MarketHighlight
	for _, m := range markets {
		if m.SampleSize < minPredictionSample || m.HitRate == nil {
			continue
		}
		if strongest == nil || *m.HitRate > *strongest.HitRate {
			strongest = &MarketHighlight{
				MarketKey:  m.MarketKey,
				Label:      m.Label,
				HitRate:    m.HitRate,
				SampleSize: m.SampleSize,
			}
		}
	}
	summary.StrongestMarket = strongest
	return summary
}

func buildAggregateMarketSummary(leagues []LeagueIntelligenceRow, reliability map[string]marketReliabilityPayload) []MarketSummaryRow {
	type coreAcc struct {
		key     string
		label   string
		cat     string
		sum     float64
		weight  int
		leagues int
	}
	cores := []*coreAcc{
		{key: "RESULT_1X2", label: "1X2 Full-Time Result", cat: "Outcome"},
		{key: "TOTAL_GOALS_2_5", label: "Over / Under 2.5 Goals", cat: "Goals"},
		{key: "BTTS", label: "Both Teams to Score", cat: "Goals"},
		{key: "TOP_3_SCORE", label: "Top-3 Score Categories", cat: "Exact Score"},
		{key: "TOP_5_SCORE", label: "Top-5 Score Categories", cat: "Exact Score"},
		{key: "EXACT_SCORE", label: "Exact Scoreline", cat: "Exact Score"},
	}
	for _, l := range leagues {
		if l.Forecasts <= 0 || l.ReportStatus != "READY" {
			continue
		}
		vals := []*float64{l.OutcomeHitRate, l.TotalGoalsHitRate, l.BTTSHitRate, l.TopThreeScoreRate, l.TopFiveScoreRate, l.ExactScoreRate}
		for i, v := range vals {
			if v != nil {
				cores[i].sum += *v * float64(l.Forecasts)
				cores[i].weight += l.Forecasts
				cores[i].leagues++
			}
		}
	}
	rows := make([]MarketSummaryRow, 0, len(cores)+4)
	for _, c := range cores {
		var rate *float64
		if c.weight > 0 {
			rate = floatPointer(c.sum / float64(c.weight))
		}
		rows = append(rows, MarketSummaryRow{
			MarketKey:      c.key,
			Label:          c.label,
			Category:       c.cat,
			HitRate:        rate,
			SampleSize:     c.weight,
			LeaguesCovered: c.leagues,
		})
	}
	type relAcc struct {
		label   string
		obsSum  float64
		probSum float64
		brier   float64
		matches int
		leagues int
	}
	relOrder := []string{"DOUBLE_CHANCE:HOME_OR_DRAW", "TOTAL_GOALS:1.5:OVER", "TOTAL_GOALS:3.5:OVER", "CLEAN_SHEET:HOME"}
	relMap := map[string]*relAcc{
		"DOUBLE_CHANCE:HOME_OR_DRAW": {label: "Double Chance (1X)"},
		"TOTAL_GOALS:1.5:OVER":       {label: "Over 1.5 Goals"},
		"TOTAL_GOALS:3.5:OVER":       {label: "Over 3.5 Goals"},
		"CLEAN_SHEET:HOME":           {label: "Home Clean Sheet"},
	}
	for _, payload := range reliability {
		for _, sel := range payload.Selections {
			key := reliabilitySelectionKey(sel)
			acc := relMap[key]
			if acc == nil || sel.Matches == 0 || sel.ObservedRate == nil {
				continue
			}
			w := float64(sel.Matches)
			acc.obsSum += *sel.ObservedRate * w
			if sel.MeanProbability != nil {
				acc.probSum += *sel.MeanProbability * w
			}
			if sel.Brier != nil {
				acc.brier += *sel.Brier * w
			}
			acc.matches += sel.Matches
			acc.leagues++
		}
	}
	for _, key := range relOrder {
		acc := relMap[key]
		if acc.matches == 0 {
			continue
		}
		n := float64(acc.matches)
		rows = append(rows, MarketSummaryRow{
			MarketKey:       key,
			Label:           acc.label,
			Category:        "Calibration",
			HitRate:         floatPointer(acc.obsSum / n),
			MeanProbability: floatPointer(acc.probSum / n),
			Brier:           floatPointer(acc.brier / n),
			SampleSize:      acc.matches,
			LeaguesCovered:  acc.leagues,
		})
	}
	return rows
}

func buildCompetitionMarketSummary(league LeagueIntelligenceRow, rel *MarketReliability) []MarketSummaryRow {
	rows := []MarketSummaryRow{
		{MarketKey: "RESULT_1X2", Label: "1X2 Full-Time Result", Category: "Outcome", HitRate: league.OutcomeHitRate, SampleSize: league.Forecasts, LeaguesCovered: 1},
		{MarketKey: "TOTAL_GOALS_2_5", Label: "Over / Under 2.5 Goals", Category: "Goals", HitRate: league.TotalGoalsHitRate, SampleSize: league.Forecasts, LeaguesCovered: 1},
		{MarketKey: "BTTS", Label: "Both Teams to Score", Category: "Goals", HitRate: league.BTTSHitRate, SampleSize: league.Forecasts, LeaguesCovered: 1},
		{MarketKey: "TOP_3_SCORE", Label: "Top-3 Score Categories", Category: "Exact Score", HitRate: league.TopThreeScoreRate, SampleSize: league.Forecasts, LeaguesCovered: 1},
		{MarketKey: "TOP_5_SCORE", Label: "Top-5 Score Categories", Category: "Exact Score", HitRate: league.TopFiveScoreRate, SampleSize: league.Forecasts, LeaguesCovered: 1},
		{MarketKey: "EXACT_SCORE", Label: "Exact Scoreline", Category: "Exact Score", HitRate: league.ExactScoreRate, SampleSize: league.Forecasts, LeaguesCovered: 1},
	}
	if rel != nil && rel.Status == "READY" && len(rel.Reliability) > 0 {
		var payload marketReliabilityPayload
		if err := json.Unmarshal(rel.Reliability, &payload); err == nil {
			for _, sel := range payload.Selections {
				if sel.Matches == 0 {
					continue
				}
				rows = append(rows, MarketSummaryRow{
					MarketKey:       reliabilitySelectionKey(sel),
					Label:           reliabilitySelectionLabel(sel),
					Category:        "Calibration",
					HitRate:         sel.ObservedRate,
					MeanProbability: sel.MeanProbability,
					Brier:           sel.Brier,
					SampleSize:      sel.Matches,
					LeaguesCovered:  1,
				})
			}
		}
	}
	return rows
}

func reliabilitySelectionKey(sel marketReliabilitySelection) string {
	switch sel.MarketID {
	case "TOTAL_GOALS":
		return fmt.Sprintf("TOTAL_GOALS:%v:%s", sel.Parameters["line"], sel.Selection)
	case "CLEAN_SHEET":
		return fmt.Sprintf("CLEAN_SHEET:%v", sel.Parameters["team"])
	default:
		return fmt.Sprintf("%s:%s", sel.MarketID, sel.Selection)
	}
}

func reliabilitySelectionLabel(sel marketReliabilitySelection) string {
	switch sel.MarketID {
	case "TOTAL_GOALS":
		return fmt.Sprintf("Total Goals %s %v", sel.Selection, sel.Parameters["line"])
	case "CLEAN_SHEET":
		return fmt.Sprintf("%v Clean Sheet", sel.Parameters["team"])
	default:
		return fmt.Sprintf("%s · %s", sel.MarketID, sel.Selection)
	}
}

func buildOverviewInsights(leagues []LeagueIntelligenceRow, summary ExecutiveSummary, markets []MarketSummaryRow) []GroundedInsight {
	var insights []GroundedInsight
	if summary.BestPerformingLeague != nil && summary.BestPerformingLeague.MetricValue != nil {
		b := summary.BestPerformingLeague
		id := b.CompetitionID
		if b.MetricLabel == "Composite score" {
			avgText := ""
			if summary.OverallCompositeScore != nil {
				avgText = fmt.Sprintf(", compared to the MatchForge baseline of %.1f%%", *summary.OverallCompositeScore*100)
			}
			insights = append(insights, GroundedInsight{
				ID:                "top-league-leader",
				Severity:          "positive",
				Category:          "Composite Leadership",
				Title:             fmt.Sprintf("%s (%s) leads Composite League Performance", b.League, b.Country),
				Detail:            fmt.Sprintf("Achieves %.1f%% composite score (30%% 1X2 / 70%% HP)%s with at least %d settled fixtures per dimension.", *b.MetricValue*100, avgText, b.SampleSize),
				MetricExplanation: "LPS = (0.30 × adjusted 1X2) + (0.70 × adjusted fixture-balanced HP score) with k=20 shrinkage.",
				CompetitionID:     &id,
			})
		} else if summary.OverallBrierSkill != nil {
			insights = append(insights, GroundedInsight{
				ID:                "top-league-leader",
				Severity:          "positive",
				Category:          "Prediction Leadership",
				Title:             fmt.Sprintf("%s (%s) leads prediction skill", b.League, b.Country),
				Detail:            fmt.Sprintf("Achieves %+.1f%% Brier skill over baseline across %d settled forecasts, compared to the MatchForge average of %+.1f%%.", *b.MetricValue*100, b.SampleSize, *summary.OverallBrierSkill*100),
				MetricExplanation: "Brier Skill = 1 - (Model Brier / Sequential Prior-Outcome Baseline Brier).",
				CompetitionID:     &id,
			})
		}
	}
	if summary.StrongestMarket != nil && summary.StrongestMarket.HitRate != nil {
		m := summary.StrongestMarket
		insights = append(insights, GroundedInsight{
			ID:                "strongest-market",
			Severity:          "positive",
			Category:          "Market Strength",
			Title:             fmt.Sprintf("%s is the highest-accuracy market", m.Label),
			Detail:            fmt.Sprintf("Settled at %.1f%% accuracy across %d observations.", *m.HitRate*100, m.SampleSize),
			MetricExplanation: "Weighted by settled pre-kickoff forecast count per competition.",
		})
	}
	for _, l := range leagues {
		if l.Trend.Direction == "DECLINING" && l.Trend.BrierDelta != nil {
			id := l.CompetitionID
			insights = append(insights, GroundedInsight{
				ID:                "declining-" + l.CompetitionID,
				Severity:          "warning",
				Category:          "Recent Drift",
				Title:             fmt.Sprintf("%s prediction accuracy softened recently", l.League),
				Detail:            fmt.Sprintf("Latest 50-match Brier (%.3f) is +%.3f worse than full history (%.3f).", derefOrZero(l.LatestFiftyBrier), *l.Trend.BrierDelta, derefOrZero(l.Brier)),
				MetricExplanation: "Recent-50 Brier minus full-history Brier (>= +0.010 triggers decline flag).",
				CompetitionID:     &id,
			})
			break
		}
	}
	for _, l := range leagues {
		if l.Forecasts > 10 && l.Forecasts < minPredictionSample && l.BrierSkill != nil && *l.BrierSkill > 0.05 {
			id := l.CompetitionID
			insights = append(insights, GroundedInsight{
				ID:                "small-sample-" + l.CompetitionID,
				Severity:          "info",
				Category:          "Sample Confidence",
				Title:             fmt.Sprintf("%s shows early promise but remains unrated", l.League),
				Detail:            fmt.Sprintf("%+.1f%% Brier skill over %d settled forecasts; requires %d+ forecasts before entering Top 10 rankings.", *l.BrierSkill*100, l.Forecasts, minPredictionSample),
				MetricExplanation: "Minimum sample gate prevents small-sample variance from distorting leaderboards.",
				CompetitionID:     &id,
			})
			break
		}
	}
	if summary.StaleLeagues > 0 {
		insights = append(insights, GroundedInsight{
			ID:                "stale-coverage",
			Severity:          "warning",
			Category:          "Data Freshness",
			Title:             fmt.Sprintf("%d competition(s) have stale data (>%d days)", summary.StaleLeagues, staleWarningDays),
			Detail:            "Check the Data Coverage ranking or League Explorer to inspect sync freshness and unresolved fixtures.",
			MetricExplanation: "Measured from competition updated_at timestamp against current UTC clock.",
		})
	}
	return insights
}

func buildCompetitionInsights(league LeagueIntelligenceRow, avg ExecutiveSummary, markets []MarketSummaryRow) []GroundedInsight {
	var insights []GroundedInsight
	id := league.CompetitionID
	if league.Composite != nil {
		c := league.Composite
		switch c.Status {
		case "QUALIFIED":
			if c.CompositeScore != nil && avg.OverallCompositeScore != nil {
				diff := (*c.CompositeScore - *avg.OverallCompositeScore) * 100
				sev := "positive"
				title := "Composite grade outperforms MatchForge baseline"
				if diff < 0 {
					sev = "warning"
					title = "Composite grade trails MatchForge baseline"
				}
				insights = append(insights, GroundedInsight{
					ID:                "comp-composite-vs-avg",
					Severity:          sev,
					Category:          "Composite Grade",
					Title:             title,
					Detail:            fmt.Sprintf("Composite LPS is %.1f%% (%+.1f pp vs %.1f%% baseline): 1X2 %.1f%% adj (n=%d) and HP %.1f%% adj (n=%d).", *c.CompositeScore*100, diff, *avg.OverallCompositeScore*100, derefOrZero(c.TeamResultAdjustedRate)*100, c.TeamResultFixtures, derefOrZero(c.HPAdjustedRate)*100, c.HPFixtures),
					MetricExplanation: "LPS = (0.30 × T) + (0.70 × H) with Bayesian shrinkage k=20. Historical performance index, not a match probability.",
					CompetitionID:     &id,
				})
			}
			if c.TeamResultAdjustedRate != nil && c.HPAdjustedRate != nil && *c.TeamResultAdjustedRate < 0.45 && *c.HPAdjustedRate >= 0.85 {
				insights = append(insights, GroundedInsight{
					ID:                "comp-hp-offsets-1x2",
					Severity:          "positive",
					Category:          "Dimension Divergence",
					Title:             "Strong High Probability markets offset modest 1X2 accuracy",
					Detail:            fmt.Sprintf("Although 1X2 adjusted accuracy is %.1f%%, fixture-balanced HP market performance is %.1f%% across %d settled fixtures.", *c.TeamResultAdjustedRate*100, *c.HPAdjustedRate*100, c.HPFixtures),
					MetricExplanation: "The 30/70 composite weighting prevents 1X2 variance alone from defining overall league quality.",
					CompetitionID:     &id,
				})
			}
		case "PROVISIONAL":
			insights = append(insights, GroundedInsight{
				ID:                "comp-provisional",
				Severity:          "info",
				Category:          "Sample Gate",
				Title:             fmt.Sprintf("Provisional composite grade (1X2: %d/%d · HP: %d/%d)", c.TeamResultFixtures, c.Min1X2Fixtures, c.HPFixtures, c.MinHPFixtures),
				Detail:            "Available component metrics are displayed, but a qualified Composite LPS requires minimum settled fixtures in both dimensions without silent reweighting.",
				MetricExplanation: "Policy composite-lps-v1 enforces minimum sample protection before issuing a qualified grade.",
				CompetitionID:     &id,
			})
		}
	}
	if league.Forecasts < minPredictionSample {
		insights = append(insights, GroundedInsight{
			ID:                "comp-small-sample",
			Severity:          "info",
			Category:          "Sample Gate",
			Title:             fmt.Sprintf("Unrated: %d of %d settled forecasts required", league.Forecasts, minPredictionSample),
			Detail:            "Results are shown for transparency, but this competition is excluded from Top 10 prediction rankings until 50 pre-kickoff forecasts settle.",
			MetricExplanation: "Policy pre-match-revisions-v2 enforces >= 50 settled forecasts for league ratings.",
			CompetitionID:     &id,
		})
	} else if league.BrierSkill != nil && avg.OverallBrierSkill != nil {
		diff := (*league.BrierSkill - *avg.OverallBrierSkill) * 100
		if diff >= 0 {
			insights = append(insights, GroundedInsight{
				ID:                "comp-vs-avg",
				Severity:          "positive",
				Category:          "Benchmark Comparison",
				Title:             "Outperforming the MatchForge average",
				Detail:            fmt.Sprintf("Brier skill is %+.1f%% vs baseline (%+.1f percentage points above the %.1f%% global average across %d forecasts).", *league.BrierSkill*100, diff, *avg.OverallBrierSkill*100, league.Forecasts),
				MetricExplanation: "Brier Skill = 1 - (Model Brier / Baseline Brier); higher is better.",
				CompetitionID:     &id,
			})
		} else {
			insights = append(insights, GroundedInsight{
				ID:                "comp-vs-avg",
				Severity:          "warning",
				Category:          "Benchmark Comparison",
				Title:             "Trailing the MatchForge average",
				Detail:            fmt.Sprintf("Brier skill is %+.1f%% vs baseline (%.1f percentage points below the %+.1f%% global average across %d forecasts).", *league.BrierSkill*100, math.Abs(diff), *avg.OverallBrierSkill*100, league.Forecasts),
				MetricExplanation: "Negative gap indicates model probabilities are less calibrated here than the global portfolio.",
				CompetitionID:     &id,
			})
		}
	}
	if league.BTTSHitRate != nil && league.OutcomeHitRate != nil {
		gap := (*league.BTTSHitRate - *league.OutcomeHitRate) * 100
		if gap >= 3.0 {
			insights = append(insights, GroundedInsight{
				ID:                "comp-btts-vs-1x2",
				Severity:          "positive",
				Category:          "Market Profile",
				Title:             "BTTS predictions outperform 1X2 in this league",
				Detail:            fmt.Sprintf("BTTS hit rate is %.1f%% compared to %.1f%% for 1X2 (+%.1f pp spread over %d forecasts).", *league.BTTSHitRate*100, *league.OutcomeHitRate*100, gap, league.Forecasts),
				MetricExplanation: "Compares binary BTTS classification accuracy against 3-way 1X2 outcome accuracy.",
				CompetitionID:     &id,
			})
		}
	}
	if league.Trend.Direction == "IMPROVING" && league.Trend.BrierDelta != nil {
		insights = append(insights, GroundedInsight{
			ID:                "comp-trend",
			Severity:          "positive",
			Category:          "Recent Trajectory",
			Title:             "Prediction accuracy improved in the latest 50 matches",
			Detail:            fmt.Sprintf("Latest-50 Brier (%.3f) improved by %.3f compared to full history (%.3f).", derefOrZero(league.LatestFiftyBrier), math.Abs(*league.Trend.BrierDelta), derefOrZero(league.Brier)),
			MetricExplanation: "Lower Brier score indicates sharper, better-calibrated probabilities.",
			CompetitionID:     &id,
		})
	} else if league.Trend.Direction == "DECLINING" && league.Trend.BrierDelta != nil {
		insights = append(insights, GroundedInsight{
			ID:                "comp-trend",
			Severity:          "warning",
			Category:          "Recent Trajectory",
			Title:             "Prediction performance declined over the latest 50 matches",
			Detail:            fmt.Sprintf("Latest-50 Brier (%.3f) regressed by +%.3f vs full history (%.3f).", derefOrZero(league.LatestFiftyBrier), *league.Trend.BrierDelta, derefOrZero(league.Brier)),
			MetricExplanation: "Investigate team turnover, promoted clubs, or stale data if drift persists.",
			CompetitionID:     &id,
		})
	}
	if league.Coverage.IsStale || (league.Coverage.SettledForecastCoverage != nil && *league.Coverage.SettledForecastCoverage < 0.7 && league.Coverage.FinishedVerified >= 10) {
		covPct := derefOrZero(league.Coverage.SettledForecastCoverage) * 100
		insights = append(insights, GroundedInsight{
			ID:                "comp-coverage-gap",
			Severity:          "warning",
			Category:          "Data & Settlement Coverage",
			Title:             "Incomplete forecast coverage or stale competition feed",
			Detail:            fmt.Sprintf("Settled forecast coverage is %.0f%% (%d/%d verified matches); last updated %d day(s) ago.", covPct, league.Forecasts, league.Coverage.FinishedVerified, *league.Coverage.FreshnessDays),
			MetricExplanation: "Coverage compares settled pre-kickoff forecasts against verified regulation-time finished fixtures.",
			CompetitionID:     &id,
		})
	}
	_ = markets
	return insights
}

func defaultUnavailableMetrics() []UnavailableMetric {
	return []UnavailableMetric{
		{
			Key:    "betting_roi_yield",
			Label:  "ROI, Yield & Betting Profitability",
			Reason: "MatchForge does not store bookmaker odds, closing lines, or stake records; ROI/yield cannot be computed.",
		},
		{
			Key:    "half_time_goal_splits",
			Label:  "First-Half / Second-Half Goal Splits",
			Reason: "Canonical product_fixtures store regulation-90 full-time scores only; half-time score splits are not persisted across competitions.",
		},
		{
			Key:    "comebacks_and_late_goals",
			Label:  "Comebacks & Late Goal Frequencies",
			Reason: "Minute-by-minute goal event timelines are not persisted in the public analytics store.",
		},
	}
}

func limitTen(entries []RankingEntry) []RankingEntry {
	if len(entries) > 10 {
		return entries[:10]
	}
	return entries
}

func derefOrZero(v *float64) float64 {
	if v == nil {
		return 0
	}
	return *v
}
