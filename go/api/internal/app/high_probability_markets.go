package app

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"sort"
	"strings"
	"time"
)

const (
	defaultGlobalThresholdPct = 80.0
	thresholdEpsilon          = 1e-12
)

var (
	errInvalidThreshold = errors.New("threshold must be a finite percentage between 0 and 100 with at most 2 decimal places")
	errConflict         = errors.New("threshold configuration was modified by another administrator; reload and retry")
)

// FixtureHighProbabilitySummary is the minimal fixture-card marker payload.
// It intentionally omits market names, selections, and probabilities.
type FixtureHighProbabilitySummary struct {
	QualifyingCount int   `json:"qualifying_count"`
	PolicyVersion   int64 `json:"policy_version"`
}

// BookmakerOddsInfo holds optional bookmaker odds for a qualifying market when available.
type BookmakerOddsInfo struct {
	Bookmaker   string  `json:"bookmaker"`
	DecimalOdds float64 `json:"decimal_odds"`
}

// QualifyingMarketEntry represents one eligible model prediction that meets its threshold.
type QualifyingMarketEntry struct {
	MarketID        string             `json:"market_id"`
	MarketName      string             `json:"market_name"`
	Category        string             `json:"category"`
	SelectionKey    string             `json:"selection_key"`
	SelectionLabel  string             `json:"selection_label"`
	Probability     float64            `json:"probability"`
	ProbabilityPct  float64            `json:"probability_pct"`
	ThresholdPct    float64            `json:"threshold_pct"`
	ThresholdSource string             `json:"threshold_source"`
	ModelID         string             `json:"model_id"`
	ModelVersion    string             `json:"model_version"`
	ForecastID      string             `json:"forecast_id"`
	PredictedAt     time.Time          `json:"predicted_at"`
	Freshness       string             `json:"freshness"`
	BookmakerOdds   *BookmakerOddsInfo `json:"bookmaker_odds"`
}

// FixtureHighProbabilityMarkets is the detail-tab payload for one fixture.
type FixtureHighProbabilityMarkets struct {
	FixtureID                 string                  `json:"fixture_id"`
	QualifyingCount           int                     `json:"qualifying_count"`
	GlobalDefaultThresholdPct float64                 `json:"global_default_threshold_pct"`
	PolicyVersion             int64                   `json:"policy_version"`
	EvaluatedAt               time.Time               `json:"evaluated_at"`
	Markets                   []QualifyingMarketEntry `json:"markets"`
}

// MarketCatalogueEntry mirrors one row of football.market_catalogue.
type MarketCatalogueEntry struct {
	MarketID                       string   `json:"market_id"`
	DisplayName                    string   `json:"display_name"`
	Category                       string   `json:"category"`
	Aliases                        []string `json:"aliases"`
	PredictionEnabled              bool     `json:"prediction_enabled"`
	SupportStatus                  string   `json:"support_status"`
	ExternalNormalizationSupported bool     `json:"external_normalization_supported"`
	SettlementSupported            bool     `json:"settlement_supported"`
	ProducingModels                []string `json:"producing_models"`
	Deprecated                     bool     `json:"deprecated"`
	Inconsistencies                []string `json:"inconsistencies"`
}

// GlobalThresholdSetting mirrors football.market_threshold_global_settings.
type GlobalThresholdSetting struct {
	DefaultThresholdPct float64   `json:"default_threshold_pct"`
	Version             int64     `json:"version"`
	UpdatedAt           time.Time `json:"updated_at"`
	UpdatedBy           string    `json:"updated_by"`
	ChangeReason        *string   `json:"change_reason,omitempty"`
}

// MarketThresholdItem is one market row in the Admin Threshold Management view.
type MarketThresholdItem struct {
	MarketCatalogueEntry
	EffectiveThresholdPct float64    `json:"effective_threshold_pct"`
	OverrideThresholdPct  *float64   `json:"override_threshold_pct"`
	IsOverridden          bool       `json:"is_overridden"`
	OverrideVersion       int64      `json:"override_version"`
	ThresholdUpdatedAt    *time.Time `json:"threshold_updated_at"`
	ThresholdUpdatedBy    *string    `json:"threshold_updated_by"`
	ChangeReason          *string    `json:"change_reason,omitempty"`
}

// MarketThresholdAuditEvent mirrors one immutable row of football.market_threshold_audit_events.
type MarketThresholdAuditEvent struct {
	EventID               string    `json:"event_id"`
	Scope                 string    `json:"scope"`
	MarketID              *string   `json:"market_id,omitempty"`
	MarketName            *string   `json:"market_name,omitempty"`
	Action                string    `json:"action"`
	PreviousThresholdPct  *float64  `json:"previous_threshold_pct"`
	NewThresholdPct       *float64  `json:"new_threshold_pct"`
	PreviousEffectivePct  float64   `json:"previous_effective_pct"`
	NewEffectivePct       float64   `json:"new_effective_pct"`
	ActorID               string    `json:"actor_id"`
	ChangeReason          *string   `json:"change_reason,omitempty"`
	RestoredFromEventID   *string   `json:"restored_from_event_id,omitempty"`
	AffectedMarketsCount  int       `json:"affected_markets_count"`
	CreatedAt             time.Time `json:"created_at"`
}

// MarketThresholdsView is the full Admin Market Threshold Management payload.
type MarketThresholdsView struct {
	Global  GlobalThresholdSetting      `json:"global"`
	Markets []MarketThresholdItem       `json:"markets"`
	History []MarketThresholdAuditEvent `json:"history"`
}

// UpdateGlobalThresholdRequest updates the global default threshold.
type UpdateGlobalThresholdRequest struct {
	ThresholdPct    *float64 `json:"threshold_pct"`
	ExpectedVersion int64    `json:"expected_version"`
	Reason          string   `json:"reason"`
}

// SetMarketThresholdRequest sets an individual market threshold override.
type SetMarketThresholdRequest struct {
	ThresholdPct    *float64 `json:"threshold_pct"`
	ExpectedVersion int64    `json:"expected_version"`
	Reason          string   `json:"reason"`
}

// ResetMarketThresholdRequest resets an individual market override back to global default.
type ResetMarketThresholdRequest struct {
	ExpectedVersion int64  `json:"expected_version"`
	Reason          string `json:"reason"`
}

// BulkResetThresholdsRequest resets all market overrides to the global default.
type BulkResetThresholdsRequest struct {
	ExpectedGlobalVersion int64  `json:"expected_global_version"`
	Reason                string `json:"reason"`
}

// RestoreThresholdRequest restores a threshold state from an audit history event.
type RestoreThresholdRequest struct {
	EventID         string `json:"event_id"`
	ExpectedVersion int64  `json:"expected_version"`
	Reason          string `json:"reason"`
}

// ThresholdPolicy is the centralized threshold resolver.
// modelID is accepted as an explicit extension point for future model-specific policies.
type ThresholdPolicy struct {
	GlobalDefaultPct float64
	PolicyVersion    int64
	Overrides        map[string]float64
}

// Resolve returns the effective threshold percentage and its source for a canonical market.
func (p ThresholdPolicy) Resolve(marketID, _ string) (float64, string) {
	if override, ok := p.Overrides[marketID]; ok {
		return override, "MARKET_OVERRIDE"
	}
	if p.GlobalDefaultPct > 0 || p.PolicyVersion > 0 {
		return p.GlobalDefaultPct, "GLOBAL_DEFAULT"
	}
	return defaultGlobalThresholdPct, "FALLBACK_DEFAULT"
}

func validateThresholdPct(raw *float64) (float64, error) {
	if raw == nil {
		return 0, errInvalidThreshold
	}
	v := *raw
	if math.IsNaN(v) || math.IsInf(v, 0) || v < 0 || v > 100 {
		return 0, errInvalidThreshold
	}
	scaled := v * 100.0
	rounded := math.Round(scaled)
	if math.Abs(scaled-rounded) > 1e-6 {
		return 0, errInvalidThreshold
	}
	return rounded / 100.0, nil
}

type eligibleForecastRecord struct {
	FixtureID         string
	ForecastID        string
	ModelID           string
	ModelVersion      string
	CreatedAt         time.Time
	ForecastHorizon   string
	ProbabilitiesJSON []byte
	Interpretation    []byte
}

type projectedInterpretationReport struct {
	Markets []projectedMarketPayload `json:"markets"`
}

type projectedMarketPayload struct {
	MarketID   string                     `json:"market_id"`
	Group      string                     `json:"group"`
	Label      string                     `json:"label"`
	Selections []projectedSelectionPayload `json:"selections"`
}

type projectedSelectionPayload struct {
	Key         string   `json:"key"`
	Label       string   `json:"label"`
	Probability *float64 `json:"probability"`
	Exact       bool     `json:"exact"`
}

type candidateMarketSelection struct {
	MarketID       string
	MarketName     string
	Category       string
	SelectionKey   string
	SelectionLabel string
	Probability    float64
}

func validProbability(value float64) bool {
	return !math.IsNaN(value) && !math.IsInf(value, 0) && value >= 0.0 && value <= 1.0
}

func isProductionEnabledMarket(catalogue map[string]MarketCatalogueEntry, marketID string) (MarketCatalogueEntry, bool) {
	entry, ok := catalogue[marketID]
	if !ok || entry.Deprecated || !entry.PredictionEnabled || entry.SupportStatus != "PREDICTION_ENABLED" {
		return MarketCatalogueEntry{}, false
	}
	return entry, true
}

func extractCandidateSelections(
	record eligibleForecastRecord,
	catalogue map[string]MarketCatalogueEntry,
) []candidateMarketSelection {
	if len(record.Interpretation) > 0 {
		var report projectedInterpretationReport
		if err := json.Unmarshal(record.Interpretation, &report); err == nil && len(report.Markets) > 0 {
			out := make([]candidateMarketSelection, 0, len(report.Markets)*2)
			for _, market := range report.Markets {
				catEntry, ok := isProductionEnabledMarket(catalogue, market.MarketID)
				if !ok {
					continue
				}
				marketName := market.Label
				category := market.Group
				if catEntry.DisplayName != "" {
					marketName = catEntry.DisplayName
				}
				if catEntry.Category != "" {
					category = catEntry.Category
				}
				for _, sel := range market.Selections {
					if !sel.Exact || sel.Probability == nil || !validProbability(*sel.Probability) {
						continue
					}
					out = append(out, candidateMarketSelection{
						MarketID:       market.MarketID,
						MarketName:     marketName,
						Category:       category,
						SelectionKey:   sel.Key,
						SelectionLabel: sel.Label,
						Probability:    *sel.Probability,
					})
				}
			}
			return out
		}
	}

	// Fallback to directly published scalar probabilities when an interpretation report
	// has not yet been generated for a newly published forecast.
	if len(record.ProbabilitiesJSON) == 0 {
		return nil
	}
	var probs map[string]float64
	if err := json.Unmarshal(record.ProbabilitiesJSON, &probs); err != nil {
		return nil
	}
	return extractPublishedScalarSelections(probs, catalogue)
}

func extractPublishedScalarSelections(
	probs map[string]float64,
	catalogue map[string]MarketCatalogueEntry,
) []candidateMarketSelection {
	type scalarMapping struct {
		probKey        string
		marketID       string
		defaultName    string
		defaultCat     string
		selectionKey   string
		selectionLabel string
	}
	mappings := []scalarMapping{
		{"home", "RESULT_1X2", "Match Result (1X2)", "MATCH_RESULT", "HOME", "Home win"},
		{"draw", "RESULT_1X2", "Match Result (1X2)", "MATCH_RESULT", "DRAW", "Draw"},
		{"away", "RESULT_1X2", "Match Result (1X2)", "MATCH_RESULT", "AWAY", "Away win"},
		{"btts_yes", "BTTS", "Both Teams to Score (BTTS)", "GOALS", "YES", "Yes"},
		{"total_over_1_5", "TOTAL_GOALS", "Total goals over/under 1.5", "GOALS", "OVER_1_5", "Over 1.5"},
		{"total_over_2_5", "TOTAL_GOALS", "Total goals over/under 2.5", "GOALS", "OVER_2_5", "Over 2.5"},
		{"total_under_2_5", "TOTAL_GOALS", "Total goals over/under 2.5", "GOALS", "UNDER_2_5", "Under 2.5"},
		{"total_under_3_5", "TOTAL_GOALS", "Total goals over/under 3.5", "GOALS", "UNDER_3_5", "Under 3.5"},
		{"home_clean_sheet", "CLEAN_SHEET", "Clean sheet", "GOALS", "HOME", "Home clean sheet"},
		{"away_clean_sheet", "CLEAN_SHEET", "Clean sheet", "GOALS", "AWAY", "Away clean sheet"},
	}
	out := make([]candidateMarketSelection, 0, len(mappings)+4)
	for _, m := range mappings {
		val, ok := probs[m.probKey]
		if !ok || !validProbability(val) {
			continue
		}
		entry, ok := isProductionEnabledMarket(catalogue, m.marketID)
		if !ok {
			continue
		}
		name, cat := m.defaultName, m.defaultCat
		if entry.DisplayName != "" {
			name = entry.DisplayName
		}
		if entry.Category != "" {
			cat = entry.Category
		}
		out = append(out, candidateMarketSelection{
			MarketID:       m.marketID,
			MarketName:     name,
			Category:       cat,
			SelectionKey:   m.selectionKey,
			SelectionLabel: m.selectionLabel,
			Probability:    val,
		})
	}
	if bttsYes, ok := probs["btts_yes"]; ok && validProbability(bttsYes) {
		bttsNo := 1.0 - bttsYes
		if entry, ok := isProductionEnabledMarket(catalogue, "BTTS"); ok && validProbability(bttsNo) {
			name, cat := "Both Teams to Score (BTTS)", "GOALS"
			if entry.DisplayName != "" {
				name = entry.DisplayName
			}
			if entry.Category != "" {
				cat = entry.Category
			}
			out = append(out, candidateMarketSelection{
				MarketID:       "BTTS",
				MarketName:     name,
				Category:       cat,
				SelectionKey:   "NO",
				SelectionLabel: "No",
				Probability:    bttsNo,
			})
		}
	}
	home, okH := probs["home"]
	draw, okD := probs["draw"]
	away, okA := probs["away"]
	if dcEntry, ok := isProductionEnabledMarket(catalogue, "DOUBLE_CHANCE"); ok && okH && okD && okA && validProbability(home) && validProbability(draw) && validProbability(away) {
		dcName, dcCat := "Double Chance", "MATCH_RESULT"
		if dcEntry.DisplayName != "" {
			dcName = dcEntry.DisplayName
		}
		if dcEntry.Category != "" {
			dcCat = dcEntry.Category
		}
		dcSelections := []struct {
			key   string
			label string
			prob  float64
		}{
			{"HOME_OR_DRAW", "Home or Draw (1X)", home + draw},
			{"AWAY_OR_DRAW", "Draw or Away (X2)", away + draw},
			{"HOME_OR_AWAY", "Home or Away (12)", home + away},
		}
		for _, dc := range dcSelections {
			if validProbability(dc.prob) {
				out = append(out, candidateMarketSelection{
					MarketID:       "DOUBLE_CHANCE",
					MarketName:     dcName,
					Category:       dcCat,
					SelectionKey:   dc.key,
					SelectionLabel: dc.label,
					Probability:    dc.prob,
				})
			}
		}
	}
	return out
}

// EvaluateHighProbabilityMarkets is the single shared qualification engine for
// both fixture-card markers and the fixture-detail High-Probability Markets tab.
// Each eligible model prediction is evaluated independently against the resolved
// market threshold; probabilities are never averaged across models, and distinct
// (market_id, selection_key) combinations are counted once for QualifyingCount.
func EvaluateHighProbabilityMarkets(
	forecasts []eligibleForecastRecord,
	policy ThresholdPolicy,
	catalogue map[string]MarketCatalogueEntry,
) ([]QualifyingMarketEntry, int) {
	type modelSelectionKey struct {
		modelID      string
		modelVersion string
		marketID     string
		selectionKey string
	}
	type marketSelectionKey struct {
		marketID     string
		selectionKey string
	}

	seenModelSelections := make(map[modelSelectionKey]struct{})
	distinctMarkets := make(map[marketSelectionKey]struct{})
	entries := []QualifyingMarketEntry{}

	for _, fc := range forecasts {
		candidates := extractCandidateSelections(fc, catalogue)
		for _, cand := range candidates {
			if !validProbability(cand.Probability) {
				continue
			}
			dedupKey := modelSelectionKey{
				modelID:      fc.ModelID,
				modelVersion: fc.ModelVersion,
				marketID:     cand.MarketID,
				selectionKey: cand.SelectionKey,
			}
			if _, exists := seenModelSelections[dedupKey]; exists {
				continue
			}
			seenModelSelections[dedupKey] = struct{}{}

			thresholdPct, source := policy.Resolve(cand.MarketID, fc.ModelID)
			probPct := cand.Probability * 100.0
			if probPct+thresholdEpsilon < thresholdPct {
				continue
			}

			distinctMarkets[marketSelectionKey{
				marketID:     cand.MarketID,
				selectionKey: cand.SelectionKey,
			}] = struct{}{}

			freshness := strings.TrimSpace(fc.ForecastHorizon)
			if freshness == "" {
				freshness = "PRE_MATCH"
			}

			entries = append(entries, QualifyingMarketEntry{
				MarketID:        cand.MarketID,
				MarketName:      cand.MarketName,
				Category:        cand.Category,
				SelectionKey:    cand.SelectionKey,
				SelectionLabel:  cand.SelectionLabel,
				Probability:     cand.Probability,
				ProbabilityPct:  math.Round(probPct*100.0) / 100.0,
				ThresholdPct:    thresholdPct,
				ThresholdSource: source,
				ModelID:         fc.ModelID,
				ModelVersion:    fc.ModelVersion,
				ForecastID:      fc.ForecastID,
				PredictedAt:     fc.CreatedAt.UTC(),
				Freshness:       freshness,
				BookmakerOdds:   nil,
			})
		}
	}

	sort.Slice(entries, func(i, j int) bool {
		if entries[i].Probability != entries[j].Probability {
			return entries[i].Probability > entries[j].Probability
		}
		if entries[i].MarketID != entries[j].MarketID {
			return entries[i].MarketID < entries[j].MarketID
		}
		if entries[i].SelectionKey != entries[j].SelectionKey {
			return entries[i].SelectionKey < entries[j].SelectionKey
		}
		if entries[i].ModelID != entries[j].ModelID {
			return entries[i].ModelID < entries[j].ModelID
		}
		return entries[i].ModelVersion < entries[j].ModelVersion
	})

	return entries, len(distinctMarkets)
}

func formatOptionalReason(raw string) *string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return nil
	}
	return &trimmed
}

func formatThresholdActor(raw string) string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return "owner"
	}
	return fmt.Sprintf("%.120s", trimmed)
}
