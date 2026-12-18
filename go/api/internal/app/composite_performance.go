package app

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgtype"
)

// Authoritative Composite League Performance Score (LPS) constants.
// Version: composite-lps-v1
// Must remain in exact parity with python/football/src/football/product/composite_performance.py.
const (
	CompositeMethodologyVersion = "composite-lps-v1"
	CompositeWeight1X2          = 0.30
	CompositeWeightHP           = 0.70
	CompositePriorStrengthK     = 20.0
	CompositeMin1X2Fixtures     = 20
	CompositeMinHPFixtures      = 20
)

// CompositePerformance holds the authoritative Composite LPS grade and both
// underlying component metrics for a single competition.
type CompositePerformance struct {
	MethodologyVersion     string   `json:"methodology_version"`
	Status                 string   `json:"status"`            // QUALIFIED | PROVISIONAL | INSUFFICIENT
	SampleConfidence       string   `json:"sample_confidence"` // HIGH | MODERATE | LIMITED | PROVISIONAL | INSUFFICIENT
	CompositeScore         *float64 `json:"composite_score"`
	Weight1X2              float64  `json:"weight_1x2"`
	WeightHP               float64  `json:"weight_hp"`
	PriorStrengthK         float64  `json:"prior_strength_k"`
	Min1X2Fixtures         int      `json:"min_1x2_fixtures"`
	MinHPFixtures          int      `json:"min_hp_fixtures"`
	TeamResultFixtures     int      `json:"team_result_fixtures"`
	TeamResultRawRate      *float64 `json:"team_result_raw_rate"`
	TeamResultAdjustedRate *float64 `json:"team_result_adjusted_rate"`
	TeamResultPrior        *float64 `json:"team_result_prior"`
	HPFixtures             int      `json:"hp_fixtures"`
	HPRawRate              *float64 `json:"hp_raw_rate"`
	HPAdjustedRate         *float64 `json:"hp_adjusted_rate"`
	HPPrior                *float64 `json:"hp_prior"`
	HPWonSelections        int      `json:"hp_won_selections"`
	HPLostSelections       int      `json:"hp_lost_selections"`
	HPVoidSelections       int      `json:"hp_void_selections"`
	HPPendingSelections    int      `json:"hp_pending_selections"`
}

// HPMarketBreakdownRow summarizes settled outcomes for one officially eligible
// High Probability market either globally or within one competition.
type HPMarketBreakdownRow struct {
	MarketID          string   `json:"market_id"`
	Label             string   `json:"label"`
	WonSelections     int      `json:"won_selections"`
	LostSelections    int      `json:"lost_selections"`
	VoidSelections    int      `json:"void_selections"`
	PendingSelections int      `json:"pending_selections"`
	SettledSelections int      `json:"settled_selections"`
	ScoreSum          float64  `json:"score_sum"`
	HitRate           *float64 `json:"hit_rate"`
	LeaguesCovered    int      `json:"leagues_covered"`
}

type CompositePriors struct {
	TeamResultPrior         *float64
	TeamResultTotalFixtures int
	HPPrior                 *float64
	HPTotalFixtures         int
}

type compositeLeagueInput struct {
	TeamResultFixtures   int
	TeamResultSuccessSum float64
	HPFixtures           int
	HPScoreSum           float64
	HPWonSelections      int
	HPLostSelections     int
	HPVoidSelections     int
	HPPendingSelections  int
}

type hpMarketCounter struct {
	Won      int     `json:"won"`
	Lost     int     `json:"lost"`
	Void     int     `json:"void"`
	Pending  int     `json:"pending"`
	Settled  int     `json:"settled"`
	ScoreSum float64 `json:"score_sum"`
}

type leagueHPSummary struct {
	CompetitionID     string
	HPFixtures        int
	HPScoreSum        float64
	WonSelections     int
	LostSelections    int
	VoidSelections    int
	PendingSelections int
	Markets           map[string]hpMarketCounter
}

type hpPeriodAgg struct {
	Fixtures int
	ScoreSum float64
}

// ComputeGlobalPriors computes independent portfolio priors for 1X2 and HP.
func ComputeGlobalPriors(inputs []compositeLeagueInput) CompositePriors {
	var n1x2, nHP int
	var s1x2, sHP float64
	for _, in := range inputs {
		if in.TeamResultFixtures > 0 && isFiniteFloat(in.TeamResultSuccessSum) {
			n1x2 += in.TeamResultFixtures
			s1x2 += in.TeamResultSuccessSum
		}
		if in.HPFixtures > 0 && isFiniteFloat(in.HPScoreSum) {
			nHP += in.HPFixtures
			sHP += in.HPScoreSum
		}
	}
	var p1x2, pHP *float64
	if n1x2 > 0 {
		v := s1x2 / float64(n1x2)
		p1x2 = &v
	}
	if nHP > 0 {
		v := sHP / float64(nHP)
		pHP = &v
	}
	return CompositePriors{
		TeamResultPrior:         p1x2,
		TeamResultTotalFixtures: n1x2,
		HPPrior:                 pHP,
		HPTotalFixtures:         nHP,
	}
}

// ComputeAdjustedRate applies Bayesian prior shrinkage: R = (S + kP) / (N + k).
// Returns nil when N <= 0 so missing data is never turned into 0%.
func ComputeAdjustedRate(successSum float64, n int, prior *float64, k float64) *float64 {
	if n <= 0 || !isFiniteFloat(successSum) {
		return nil
	}
	if prior == nil || !isFiniteFloat(*prior) || k <= 0 {
		v := successSum / float64(n)
		return &v
	}
	v := (successSum + k*(*prior)) / (float64(n) + k)
	return &v
}

func computeCompositeConfidence(n1x2, nHP int) string {
	if n1x2 == 0 && nHP == 0 {
		return "INSUFFICIENT"
	}
	if n1x2 < CompositeMin1X2Fixtures || nHP < CompositeMinHPFixtures {
		return "PROVISIONAL"
	}
	minN := n1x2
	if nHP < minN {
		minN = nHP
	}
	switch {
	case minN >= 100:
		return "HIGH"
	case minN >= 50:
		return "MODERATE"
	default:
		return "LIMITED"
	}
}

// ComputeCompositePerformance computes the authoritative composite-lps-v1 grade
// without silent reweighting or turning missing components into 0%.
func ComputeCompositePerformance(in compositeLeagueInput, priors CompositePriors) CompositePerformance {
	var tRaw, hRaw *float64
	if in.TeamResultFixtures > 0 && isFiniteFloat(in.TeamResultSuccessSum) {
		tRaw = floatPointer(in.TeamResultSuccessSum / float64(in.TeamResultFixtures))
	}
	if in.HPFixtures > 0 && isFiniteFloat(in.HPScoreSum) {
		hRaw = floatPointer(in.HPScoreSum / float64(in.HPFixtures))
	}

	tAdj := ComputeAdjustedRate(in.TeamResultSuccessSum, in.TeamResultFixtures, priors.TeamResultPrior, CompositePriorStrengthK)
	hAdj := ComputeAdjustedRate(in.HPScoreSum, in.HPFixtures, priors.HPPrior, CompositePriorStrengthK)
	confidence := computeCompositeConfidence(in.TeamResultFixtures, in.HPFixtures)

	status := "PROVISIONAL"
	var score *float64
	if in.TeamResultFixtures == 0 && in.HPFixtures == 0 {
		status = "INSUFFICIENT"
	} else if in.TeamResultFixtures >= CompositeMin1X2Fixtures && in.HPFixtures >= CompositeMinHPFixtures && tAdj != nil && hAdj != nil {
		status = "QUALIFIED"
		score = floatPointer((CompositeWeight1X2 * (*tAdj)) + (CompositeWeightHP * (*hAdj)))
	}

	return CompositePerformance{
		MethodologyVersion:     CompositeMethodologyVersion,
		Status:                 status,
		SampleConfidence:       confidence,
		CompositeScore:         score,
		Weight1X2:              CompositeWeight1X2,
		WeightHP:               CompositeWeightHP,
		PriorStrengthK:         CompositePriorStrengthK,
		Min1X2Fixtures:         CompositeMin1X2Fixtures,
		MinHPFixtures:          CompositeMinHPFixtures,
		TeamResultFixtures:     in.TeamResultFixtures,
		TeamResultRawRate:      tRaw,
		TeamResultAdjustedRate: tAdj,
		TeamResultPrior:        priors.TeamResultPrior,
		HPFixtures:             in.HPFixtures,
		HPRawRate:              hRaw,
		HPAdjustedRate:         hAdj,
		HPPrior:                priors.HPPrior,
		HPWonSelections:        in.HPWonSelections,
		HPLostSelections:       in.HPLostSelections,
		HPVoidSelections:       in.HPVoidSelections,
		HPPendingSelections:    in.HPPendingSelections,
	}
}

func isFiniteFloat(v float64) bool {
	return !math.IsNaN(v) && !math.IsInf(v, 0)
}

func hpMarketLabel(marketID string) string {
	switch marketID {
	case "TEAM_GOALS":
		return "Team Goals"
	case "WIN_TO_NIL":
		return "Win to Nil"
	case "RESULT_OR_BTTS":
		return "Result or BTTS"
	case "TEAM_TO_SCORE":
		return "Team to Score"
	case "CLEAN_SHEET":
		return "Clean Sheet"
	case "RESULT_OR_GOALS":
		return "Result or Goals"
	case "GOAL_RANGE":
		return "Goal Range"
	case "DOUBLE_CHANCE":
		return "Double Chance"
	case "DOUBLE_CHANCE_GOALS":
		return "Double Chance & Goals"
	case "BTTS":
		return "Both Teams to Score"
	case "SCORING_TEAMS":
		return "Scoring Teams"
	case "DRAW_NO_BET":
		return "Draw No Bet"
	case "HOME_NO_BET":
		return "Home No Bet"
	case "AWAY_NO_BET":
		return "Away No Bet"
	case "RESULT_1X2":
		return "1X2 Full-Time Result"
	}
	if strings.HasPrefix(marketID, "TOTAL_GOALS_") {
		line := strings.ReplaceAll(strings.TrimPrefix(marketID, "TOTAL_GOALS_"), "_", ".")
		return fmt.Sprintf("Total Goals %s", line)
	}
	parts := strings.Split(strings.ToLower(marketID), "_")
	for i, p := range parts {
		if len(p) > 0 {
			parts[i] = strings.ToUpper(p[:1]) + p[1:]
		}
	}
	return strings.Join(parts, " ")
}

func buildHPMarketBreakdownRows(byMarket map[string]hpMarketCounter, leaguesByMarket map[string]int) []HPMarketBreakdownRow {
	rows := make([]HPMarketBreakdownRow, 0, len(byMarket))
	for marketID, c := range byMarket {
		var hitRate *float64
		if c.Settled > 0 {
			hitRate = floatPointer(c.ScoreSum / float64(c.Settled))
		}
		leagues := 1
		if leaguesByMarket != nil {
			leagues = leaguesByMarket[marketID]
		}
		rows = append(rows, HPMarketBreakdownRow{
			MarketID:          marketID,
			Label:             hpMarketLabel(marketID),
			WonSelections:     c.Won,
			LostSelections:    c.Lost,
			VoidSelections:    c.Void,
			PendingSelections: c.Pending,
			SettledSelections: c.Settled,
			ScoreSum:          c.ScoreSum,
			HitRate:           hitRate,
			LeaguesCovered:    leagues,
		})
	}
	sort.Slice(rows, func(i, j int) bool {
		if rows[i].SettledSelections != rows[j].SettledSelections {
			return rows[i].SettledSelections > rows[j].SettledSelections
		}
		return rows[i].MarketID < rows[j].MarketID
	})
	return rows
}

func (store *PostgresProductStore) loadLeagueHPSummaries(ctx context.Context) (map[string]leagueHPSummary, []HPMarketBreakdownRow, error) {
	result := make(map[string]leagueHPSummary)
	globalMarkets := make(map[string]hpMarketCounter)
	leaguesPerMarket := make(map[string]int)

	rows, err := store.pool.Query(ctx, `
		WITH served AS (
			SELECT
				s.competition_id,
				s.fixture_score,
				s.won_selections,
				s.lost_selections,
				s.void_selections,
				s.pending_selections,
				s.market_breakdown
			FROM football.high_probability_fixture_summaries s
			WHERE NOT EXISTS (
				SELECT 1 FROM football.fixture_identity_resolutions r
				WHERE r.member_fixture_id = s.fixture_id AND r.active
				  AND (r.resolution_status IN ('AMBIGUOUS_QUARANTINED', 'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
				       OR (r.resolution_status = 'DUPLICATE_RESOLVED' AND r.representative_fixture_id <> r.member_fixture_id))
			)
		),
		market_agg AS (
			SELECT
				sv.competition_id,
				kv.key AS market_id,
				SUM(COALESCE((kv.value->>'won')::int, 0))::int AS won,
				SUM(COALESCE((kv.value->>'lost')::int, 0))::int AS lost,
				SUM(COALESCE((kv.value->>'void')::int, 0))::int AS void,
				SUM(COALESCE((kv.value->>'pending')::int, 0))::int AS pending,
				SUM(COALESCE((kv.value->>'settled')::int, 0))::int AS settled,
				SUM(COALESCE((kv.value->>'score_sum')::double precision, 0.0))::double precision AS score_sum
			FROM served sv
			CROSS JOIN LATERAL jsonb_each(sv.market_breakdown) kv
			GROUP BY sv.competition_id, kv.key
		),
		comp_agg AS (
			SELECT
				competition_id,
				COUNT(*) FILTER (WHERE fixture_score IS NOT NULL)::int AS hp_fixtures,
				COALESCE(SUM(fixture_score) FILTER (WHERE fixture_score IS NOT NULL), 0.0)::double precision AS hp_score_sum,
				COALESCE(SUM(won_selections), 0)::int AS won_selections,
				COALESCE(SUM(lost_selections), 0)::int AS lost_selections,
				COALESCE(SUM(void_selections), 0)::int AS void_selections,
				COALESCE(SUM(pending_selections), 0)::int AS pending_selections
			FROM served
			GROUP BY competition_id
		)
		SELECT
			c.competition_id::text,
			c.hp_fixtures,
			c.hp_score_sum,
			c.won_selections,
			c.lost_selections,
			c.void_selections,
			c.pending_selections,
			COALESCE(
				(SELECT jsonb_object_agg(
					m.market_id,
					jsonb_build_object(
						'won', m.won,
						'lost', m.lost,
						'void', m.void,
						'pending', m.pending,
						'settled', m.settled,
						'score_sum', m.score_sum
					)
				) FROM market_agg m WHERE m.competition_id = c.competition_id),
				'{}'::jsonb
			) AS markets
		FROM comp_agg c
	`)
	if err != nil {
		return nil, nil, err
	}
	defer rows.Close()

	for rows.Next() {
		var s leagueHPSummary
		var rawMarkets []byte
		if err := rows.Scan(
			&s.CompetitionID,
			&s.HPFixtures,
			&s.HPScoreSum,
			&s.WonSelections,
			&s.LostSelections,
			&s.VoidSelections,
			&s.PendingSelections,
			&rawMarkets,
		); err != nil {
			return nil, nil, err
		}
		s.Markets = make(map[string]hpMarketCounter)
		if len(rawMarkets) > 0 {
			if err := json.Unmarshal(rawMarkets, &s.Markets); err == nil {
				for marketID, counter := range s.Markets {
					g := globalMarkets[marketID]
					g.Won += counter.Won
					g.Lost += counter.Lost
					g.Void += counter.Void
					g.Pending += counter.Pending
					g.Settled += counter.Settled
					g.ScoreSum += counter.ScoreSum
					globalMarkets[marketID] = g
					if counter.Settled > 0 || counter.Void > 0 || counter.Pending > 0 {
						leaguesPerMarket[marketID]++
					}
				}
			}
		}
		result[s.CompetitionID] = s
	}
	if err := rows.Err(); err != nil {
		return nil, nil, err
	}
	return result, buildHPMarketBreakdownRows(globalMarkets, leaguesPerMarket), nil
}

func (store *PostgresProductStore) loadCompetitionHPBreakdown(ctx context.Context, competitionID string) (map[string]hpPeriodAgg, map[string]hpPeriodAgg, error) {
	var id pgtype.UUID
	if err := id.Scan(competitionID); err != nil {
		return nil, nil, err
	}
	rows, err := store.pool.Query(ctx, `
		SELECT s.kickoff_at, s.fixture_score
		FROM football.high_probability_fixture_summaries s
		WHERE s.competition_id = football.product_competition_root($1)
		  AND s.fixture_score IS NOT NULL
		  AND NOT EXISTS (
			SELECT 1 FROM football.fixture_identity_resolutions r
			WHERE r.member_fixture_id = s.fixture_id AND r.active
			  AND (r.resolution_status IN ('AMBIGUOUS_QUARANTINED', 'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
			       OR (r.resolution_status = 'DUPLICATE_RESOLVED' AND r.representative_fixture_id <> r.member_fixture_id))
		  )
	`, id)
	if err != nil {
		return nil, nil, err
	}
	defer rows.Close()

	byMonth := make(map[string]hpPeriodAgg)
	bySeason := make(map[string]hpPeriodAgg)
	for rows.Next() {
		var kickoff time.Time
		var score float64
		if err := rows.Scan(&kickoff, &score); err != nil {
			return nil, nil, err
		}
		mKey := kickoff.UTC().Format("2006-01")
		m := byMonth[mKey]
		m.Fixtures++
		m.ScoreSum += score
		byMonth[mKey] = m

		sKey := seasonForKickoff(kickoff)
		s := bySeason[sKey]
		s.Fixtures++
		s.ScoreSum += score
		bySeason[sKey] = s
	}
	return byMonth, bySeason, rows.Err()
}
