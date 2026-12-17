package app

import (
	"context"
	"strings"
	"time"
)

const (
	strategyStandardID          = "STANDARD"
	decisionStatusSelected      = "SELECTED"
	decisionStatusRejected      = "REJECTED"
	defaultSnapshotBatchTimeout = 2 * time.Second
)

// RecommendationDecisionSnapshot captures an immutable pre-kickoff recommendation decision
// for either a selected or rejected candidate market.
type RecommendationDecisionSnapshot struct {
	SnapshotID            string     `json:"snapshot_id,omitempty"`
	StrategyID            string     `json:"strategy_id"`
	PolicyVersion         int64      `json:"policy_version"`
	ThresholdPct          float64    `json:"threshold_pct"`
	FixtureID             string     `json:"fixture_id"`
	KickoffAt             time.Time  `json:"kickoff_at"`
	MatchdayDate          string     `json:"matchday_date"`
	MatchdayTimezone      string     `json:"matchday_timezone"`
	DecisionAt            time.Time  `json:"decision_at"`
	ForecastID            string     `json:"forecast_id"`
	ModelID               string     `json:"model_id"`
	ModelVersion          string     `json:"model_version"`
	ProvenanceKey         string     `json:"provenance_key"`
	FeatureKey            string     `json:"feature_key"`
	MarketID              string     `json:"market_id"`
	SelectionKey          string     `json:"selection_key"`
	RawProbability        float64    `json:"raw_probability"`
	CalibratedProbability *float64   `json:"calibrated_probability,omitempty"`
	CalibrationVersion    *string    `json:"calibration_version,omitempty"`
	OddsProvider          *string    `json:"odds_provider,omitempty"`
	DecimalOdds           *float64   `json:"decimal_odds,omitempty"`
	OddsObservedAt        *time.Time `json:"odds_observed_at,omitempty"`
	DecisionStatus        string     `json:"decision_status"`
	RankingPosition       *int       `json:"ranking_position,omitempty"`
	RejectionReason       *string    `json:"rejection_reason,omitempty"`
}

// RecommendationDecisionSettlement attaches the post-match settlement outcome to a
// previously recorded pre-kickoff RecommendationDecisionSnapshot.
type RecommendationDecisionSettlement struct {
	SnapshotID        string   `json:"snapshot_id"`
	SettlementOutcome string   `json:"settlement_outcome"`
	HomeScore         *int     `json:"home_score,omitempty"`
	AwayScore         *int     `json:"away_score,omitempty"`
	ResultScoreBasis  string   `json:"result_score_basis"`
	RealizedReturn    *float64 `json:"realized_return,omitempty"`
}

type decisionSnapshotRecorder interface {
	RecordRecommendationDecisionSnapshots(ctx context.Context, snapshots []RecommendationDecisionSnapshot) (int, error)
}

type selectionKeyPair struct {
	marketID     string
	selectionKey string
}

// BuildRecommendedDecisionSnapshots constructs append-only pre-kickoff decision records
// for both selected recommendations and rejected qualifying candidates.
func BuildRecommendedDecisionSnapshots(
	input RecommendedDayInput,
	resp RecommendedDayResponse,
	decisionAt time.Time,
) []RecommendationDecisionSnapshot {
	if len(input.Fixtures) == 0 {
		return nil
	}
	decisionUTC := decisionAt.UTC()
	selectedByFixture := indexSelectedByFixture(resp.Fixtures)
	probOnlyReasonByFixture := indexProbOnlyReasons(resp.ProbabilityOnlyFixtures)

	snapshots := make([]RecommendationDecisionSnapshot, 0, len(input.Fixtures)*2)
	for _, item := range input.Fixtures {
		if !item.Fixture.KickoffAt.After(decisionUTC) {
			continue
		}
		snapshots = appendFixtureDecisionSnapshots(
			snapshots,
			input,
			item,
			selectedByFixture[item.Fixture.ID],
			probOnlyReasonByFixture[item.Fixture.ID],
			decisionUTC,
		)
	}
	return snapshots
}

func indexSelectedByFixture(cards []RecommendedFixtureCard) map[string]map[selectionKeyPair]RecommendedSelection {
	out := make(map[string]map[selectionKeyPair]RecommendedSelection, len(cards))
	for _, card := range cards {
		m := make(map[selectionKeyPair]RecommendedSelection, len(card.Selections))
		for _, sel := range card.Selections {
			m[selectionKeyPair{
				marketID:     strings.ToUpper(strings.TrimSpace(sel.MarketID)),
				selectionKey: strings.ToUpper(strings.TrimSpace(sel.SelectionKey)),
			}] = sel
		}
		out[card.Fixture.ID] = m
	}
	return out
}

func indexProbOnlyReasons(items []ProbabilityOnlyFixture) map[string]string {
	out := make(map[string]string, len(items))
	for _, item := range items {
		out[item.Fixture.ID] = item.ReasonCode
	}
	return out
}

func appendFixtureDecisionSnapshots(
	dst []RecommendationDecisionSnapshot,
	input RecommendedDayInput,
	item RecommendedFixtureInput,
	selected map[selectionKeyPair]RecommendedSelection,
	probOnlyReason string,
	decisionUTC time.Time,
) []RecommendationDecisionSnapshot {
	seen := make(map[string]struct{}, len(item.Markets))
	for _, entry := range item.Markets {
		if strings.TrimSpace(entry.ForecastID) == "" {
			continue
		}
		prov := BuildPredictionProvenance(entry.ModelID, entry.ModelVersion, entry.ForecastID)
		dedupKey := entry.ForecastID + "|" + entry.ModelID + "|" + entry.ModelVersion + "|" + entry.MarketID + "|" + entry.SelectionKey
		if _, dup := seen[dedupKey]; dup {
			continue
		}
		seen[dedupKey] = struct{}{}

		snap := buildSingleDecisionSnapshot(input, item, entry, prov, selected, probOnlyReason, decisionUTC)
		dst = append(dst, snap)
	}
	return dst
}

func buildSingleDecisionSnapshot(
	input RecommendedDayInput,
	item RecommendedFixtureInput,
	entry QualifyingMarketEntry,
	prov PredictionProvenance,
	selected map[selectionKeyPair]RecommendedSelection,
	probOnlyReason string,
	decisionUTC time.Time,
) RecommendationDecisionSnapshot {
	key := selectionKeyPair{
		marketID:     strings.ToUpper(strings.TrimSpace(entry.MarketID)),
		selectionKey: strings.ToUpper(strings.TrimSpace(entry.SelectionKey)),
	}
	snap := RecommendationDecisionSnapshot{
		StrategyID:       strategyStandardID,
		PolicyVersion:    item.PolicyVersion,
		ThresholdPct:     entry.ThresholdPct,
		FixtureID:        item.Fixture.ID,
		KickoffAt:        item.Fixture.KickoffAt.UTC(),
		MatchdayDate:     input.Date,
		MatchdayTimezone: input.Timezone,
		DecisionAt:       decisionUTC,
		ForecastID:       entry.ForecastID,
		ModelID:          entry.ModelID,
		ModelVersion:     entry.ModelVersion,
		ProvenanceKey:    prov.ProvenanceKey,
		FeatureKey:       lineageFeatureGroup(entry.MarketID, entry.Category),
		MarketID:         entry.MarketID,
		SelectionKey:     entry.SelectionKey,
		RawProbability:   entry.Probability,
		DecisionStatus:   decisionStatusRejected,
	}
	if sel, ok := selected[key]; ok {
		snap.DecisionStatus = decisionStatusSelected
		rank := sel.RankPosition
		snap.RankingPosition = &rank
		if sel.DecimalOdds > 0 {
			odds := sel.DecimalOdds
			provider := sel.BookmakerKey
			observed := sel.OddsUpdatedAt.UTC()
			snap.DecimalOdds = &odds
			snap.OddsProvider = &provider
			snap.OddsObservedAt = &observed
		}
		return snap
	}
	reason := "NOT_SELECTED_IN_TOP_TWO"
	if probOnlyReason != "" {
		reason = probOnlyReason
	}
	snap.RejectionReason = &reason
	return snap
}

// RecordRecommendationDecisionSnapshots persists immutable pre-kickoff decision snapshots.
// Duplicate writes for the same (strategy, policy, fixture, forecast, model, market, selection)
// are ignored via ON CONFLICT DO NOTHING so existing decisions are never overwritten.
func (store *PostgresProductStore) RecordRecommendationDecisionSnapshots(
	ctx context.Context,
	snapshots []RecommendationDecisionSnapshot,
) (int, error) {
	if len(snapshots) == 0 {
		return 0, nil
	}
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return 0, productQueryError(err)
	}
	defer func() {
		_ = tx.Rollback(ctx)
	}()

	inserted := 0
	const insertSQL = `
		INSERT INTO football.recommendation_decision_snapshots (
			strategy_id, policy_version, threshold_pct,
			fixture_id, kickoff_at, matchday_date, matchday_timezone, decision_at,
			forecast_id, model_id, model_version, provenance_key,
			feature_key, market_id, selection_key,
			raw_probability, calibrated_probability, calibration_version,
			odds_provider, decimal_odds, odds_observed_at,
			decision_status, ranking_position, rejection_reason
		) VALUES (
			$1, $2, $3,
			$4::uuid, $5, $6::date, $7, $8,
			$9::uuid, $10, $11, $12,
			$13, $14, $15,
			$16, $17, $18,
			$19, $20, $21,
			$22, $23, $24
		)
		ON CONFLICT (
			strategy_id, policy_version, fixture_id,
			forecast_id, model_id, model_version, market_id, selection_key
		) DO NOTHING
	`
	for _, s := range snapshots {
		tag, execErr := tx.Exec(ctx, insertSQL,
			s.StrategyID, s.PolicyVersion, s.ThresholdPct,
			s.FixtureID, s.KickoffAt, s.MatchdayDate, s.MatchdayTimezone, s.DecisionAt,
			s.ForecastID, s.ModelID, s.ModelVersion, s.ProvenanceKey,
			s.FeatureKey, s.MarketID, s.SelectionKey,
			s.RawProbability, s.CalibratedProbability, s.CalibrationVersion,
			s.OddsProvider, s.DecimalOdds, s.OddsObservedAt,
			s.DecisionStatus, s.RankingPosition, s.RejectionReason,
		)
		if execErr != nil {
			return inserted, productQueryError(execErr)
		}
		inserted += int(tag.RowsAffected())
	}
	if err := tx.Commit(ctx); err != nil {
		return inserted, productQueryError(err)
	}
	return inserted, nil
}

// ListUnsettledDecisionSnapshots returns recorded decision snapshots whose canonical
// fixture has finished in REGULATION_90 but have not yet been settled.
func (store *PostgresProductStore) ListUnsettledDecisionSnapshots(
	ctx context.Context,
	limit int,
) ([]RecommendationDecisionSnapshot, error) {
	if limit <= 0 {
		limit = 500
	}
	rows, err := store.pool.Query(ctx, `
		SELECT d.snapshot_id::text, d.strategy_id, d.policy_version, d.threshold_pct,
		       d.fixture_id::text, d.kickoff_at, d.matchday_date::text, d.matchday_timezone, d.decision_at,
		       d.forecast_id::text, d.model_id, d.model_version, d.provenance_key,
		       d.feature_key, d.market_id, d.selection_key,
		       d.raw_probability, d.calibrated_probability, d.calibration_version,
		       d.odds_provider, d.decimal_odds, d.odds_observed_at,
		       d.decision_status, d.ranking_position, d.rejection_reason
		FROM football.recommendation_decision_snapshots d
		JOIN football.product_fixtures pf ON pf.fixture_id = d.fixture_id
		LEFT JOIN football.recommendation_decision_settlements s ON s.snapshot_id = d.snapshot_id
		WHERE s.snapshot_id IS NULL
		  AND pf.status = 'FINISHED'
		  AND pf.result_score_basis = 'REGULATION_90'
		  AND pf.home_score IS NOT NULL
		  AND pf.away_score IS NOT NULL
		ORDER BY d.kickoff_at ASC, d.snapshot_id ASC
		LIMIT $1
	`, limit)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	out := make([]RecommendationDecisionSnapshot, 0)
	for rows.Next() {
		var s RecommendationDecisionSnapshot
		if err := rows.Scan(
			&s.SnapshotID, &s.StrategyID, &s.PolicyVersion, &s.ThresholdPct,
			&s.FixtureID, &s.KickoffAt, &s.MatchdayDate, &s.MatchdayTimezone, &s.DecisionAt,
			&s.ForecastID, &s.ModelID, &s.ModelVersion, &s.ProvenanceKey,
			&s.FeatureKey, &s.MarketID, &s.SelectionKey,
			&s.RawProbability, &s.CalibratedProbability, &s.CalibrationVersion,
			&s.OddsProvider, &s.DecimalOdds, &s.OddsObservedAt,
			&s.DecisionStatus, &s.RankingPosition, &s.RejectionReason,
		); err != nil {
			return nil, err
		}
		out = append(out, s)
	}
	return out, rows.Err()
}

// RecordRecommendationDecisionSettlements persists post-match settlement rows without
// modifying existing settlements.
func (store *PostgresProductStore) RecordRecommendationDecisionSettlements(
	ctx context.Context,
	settlements []RecommendationDecisionSettlement,
) (int, error) {
	if len(settlements) == 0 {
		return 0, nil
	}
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return 0, productQueryError(err)
	}
	defer func() {
		_ = tx.Rollback(ctx)
	}()

	inserted := 0
	const insertSQL = `
		INSERT INTO football.recommendation_decision_settlements (
			snapshot_id, settlement_outcome, home_score, away_score,
			result_score_basis, realized_return
		) VALUES ($1::uuid, $2, $3, $4, $5, $6)
		ON CONFLICT (snapshot_id) DO NOTHING
	`
	for _, st := range settlements {
		tag, execErr := tx.Exec(ctx, insertSQL,
			st.SnapshotID, st.SettlementOutcome, st.HomeScore, st.AwayScore,
			st.ResultScoreBasis, st.RealizedReturn,
		)
		if execErr != nil {
			return inserted, productQueryError(execErr)
		}
		inserted += int(tag.RowsAffected())
	}
	if err := tx.Commit(ctx); err != nil {
		return inserted, productQueryError(err)
	}
	return inserted, nil
}
