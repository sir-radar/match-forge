package app

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
	"time"
)

const (
	defaultGlobalThresholdPct  = 80.0
	defaultMinRecommendedOdds  = 1.08
	minAllowedRecommendedOdds  = 1.01
	maxAllowedRecommendedOdds  = 100.0
	thresholdEpsilon           = 1e-12

	HighProbOutcomeWon     = "WON"
	HighProbOutcomeLost    = "LOST"
	HighProbOutcomeVoid    = "VOID"
	HighProbOutcomePending = "PENDING"
	HighProbStatusSettled  = "SETTLED"
)

var (
	errInvalidThreshold = errors.New("threshold must be a finite percentage between 0 and 100 with at most 2 decimal places")
	errInvalidMinOdds   = errors.New("minimum recommended odds must be a finite decimal number between 1.01 and 100.00 with at most 2 decimal places")
	errConflict         = errors.New("threshold configuration was modified by another administrator; reload and retry")
)

// FixtureHighProbabilityOutcomeSummary holds the settled outcome fraction for a finished fixture.
type FixtureHighProbabilityOutcomeSummary struct {
	Status        string `json:"status"`
	WonCount      int    `json:"won_count"`
	EligibleCount int    `json:"eligible_count"`
	VoidCount     int    `json:"void_count"`
	PendingCount  int    `json:"pending_count,omitempty"`
}

// FixtureHighProbabilitySummary is the minimal fixture-card marker payload.
// It intentionally omits market names, selections, and probabilities.
type FixtureHighProbabilitySummary struct {
	QualifyingCount int                                   `json:"qualifying_count"`
	PolicyVersion   int64                                 `json:"policy_version"`
	Outcome         *FixtureHighProbabilityOutcomeSummary `json:"outcome,omitempty"`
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
	Outcome         *string            `json:"outcome,omitempty"`
}

// FixtureHighProbabilityMarkets is the detail-tab payload for one fixture.
type FixtureHighProbabilityMarkets struct {
	FixtureID                 string                                `json:"fixture_id"`
	QualifyingCount           int                                   `json:"qualifying_count"`
	GlobalDefaultThresholdPct float64                               `json:"global_default_threshold_pct"`
	PolicyVersion             int64                                 `json:"policy_version"`
	EvaluatedAt               time.Time                             `json:"evaluated_at"`
	Outcome                   *FixtureHighProbabilityOutcomeSummary `json:"outcome,omitempty"`
	Markets                   []QualifyingMarketEntry               `json:"markets"`
}

type fixtureSettlementContext struct {
	Status           string
	HomeScore        *int
	AwayScore        *int
	ResultScoreBasis string
	Disputed         bool
	HomeTeamName     string
	AwayTeamName     string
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
	MinRecommendedOdds  float64   `json:"min_recommended_odds"`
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
	EventID              string    `json:"event_id"`
	Scope                string    `json:"scope"`
	MarketID             *string   `json:"market_id,omitempty"`
	MarketName           *string   `json:"market_name,omitempty"`
	Action               string    `json:"action"`
	PreviousThresholdPct *float64  `json:"previous_threshold_pct"`
	NewThresholdPct      *float64  `json:"new_threshold_pct"`
	PreviousEffectivePct float64   `json:"previous_effective_pct"`
	NewEffectivePct      float64   `json:"new_effective_pct"`
	ActorID              string    `json:"actor_id"`
	ChangeReason         *string   `json:"change_reason,omitempty"`
	RestoredFromEventID  *string   `json:"restored_from_event_id,omitempty"`
	AffectedMarketsCount int       `json:"affected_markets_count"`
	CreatedAt            time.Time `json:"created_at"`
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

// UpdateRecommendedMinOddsRequest updates the minimum decimal odds floor for Recommended picks.
type UpdateRecommendedMinOddsRequest struct {
	MinOdds         *float64 `json:"min_odds"`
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
	GlobalDefaultPct   float64
	MinRecommendedOdds float64
	PolicyVersion      int64
	Overrides          map[string]float64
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

func validateRecommendedMinOdds(raw *float64) (float64, error) {
	if raw == nil {
		return 0, errInvalidMinOdds
	}
	v := *raw
	if math.IsNaN(v) || math.IsInf(v, 0) || v < minAllowedRecommendedOdds || v > maxAllowedRecommendedOdds {
		return 0, errInvalidMinOdds
	}
	scaled := v * 100.0
	rounded := math.Round(scaled)
	if math.Abs(scaled-rounded) > 1e-6 {
		return 0, errInvalidMinOdds
	}
	return rounded / 100.0, nil
}

type eligibleForecastRecord struct {
	FixtureID            string
	ForecastID           string
	ModelID              string
	ModelVersion         string
	CreatedAt            time.Time
	ForecastHorizon      string
	ProbabilitiesJSON    []byte
	Interpretation       []byte
	ParsedInterpretation *projectedInterpretationReport
}

type projectedInterpretationReport struct {
	Markets []projectedMarketPayload `json:"markets"`
}

type projectedMarketPayload struct {
	MarketID   string                      `json:"market_id"`
	Group      string                      `json:"group"`
	Label      string                      `json:"label"`
	Parameters map[string]any              `json:"parameters"`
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

type totalGoalLineSpec struct {
	Line        float64
	LineText    string
	KeySuffix   string
	MarketID    string
	DisplayName string
}

var supportedTotalGoalLines = []totalGoalLineSpec{
	{Line: 1.5, LineText: "1.5", KeySuffix: "1_5", MarketID: "TOTAL_GOALS_1_5", DisplayName: "Over/Under 1.5 Goals"},
	{Line: 2.5, LineText: "2.5", KeySuffix: "2_5", MarketID: "TOTAL_GOALS_2_5", DisplayName: "Over/Under 2.5 Goals"},
	{Line: 3.5, LineText: "3.5", KeySuffix: "3_5", MarketID: "TOTAL_GOALS_3_5", DisplayName: "Over/Under 3.5 Goals"},
	{Line: 4.5, LineText: "4.5", KeySuffix: "4_5", MarketID: "TOTAL_GOALS_4_5", DisplayName: "Over/Under 4.5 Goals"},
	{Line: 5.5, LineText: "5.5", KeySuffix: "5_5", MarketID: "TOTAL_GOALS_5_5", DisplayName: "Over/Under 5.5 Goals"},
}

func findTotalGoalLineByFloat(line float64) (totalGoalLineSpec, bool) {
	for _, spec := range supportedTotalGoalLines {
		if math.Abs(line-spec.Line) < 1e-6 {
			return spec, true
		}
	}
	return totalGoalLineSpec{}, false
}

func findTotalGoalLineByMarketID(marketID string) (totalGoalLineSpec, bool) {
	for _, spec := range supportedTotalGoalLines {
		if spec.MarketID == marketID {
			return spec, true
		}
	}
	return totalGoalLineSpec{}, false
}

func parseTotalGoalLineParam(params map[string]any) (totalGoalLineSpec, bool) {
	if len(params) == 0 {
		return totalGoalLineSpec{}, false
	}
	raw, ok := params["line"]
	if !ok || raw == nil {
		return totalGoalLineSpec{}, false
	}
	switch v := raw.(type) {
	case float64:
		return findTotalGoalLineByFloat(v)
	case int:
		return findTotalGoalLineByFloat(float64(v))
	case string:
		trimmed := strings.TrimSpace(v)
		for _, spec := range supportedTotalGoalLines {
			if trimmed == spec.LineText || trimmed == spec.KeySuffix {
				return spec, true
			}
		}
	}
	return totalGoalLineSpec{}, false
}

func parseTotalGoalSelectionKey(rawKey string) (side string, lineSuffix string) {
	upper := strings.ToUpper(strings.TrimSpace(rawKey))
	upper = strings.TrimPrefix(upper, "TOTAL_")
	switch {
	case upper == "OVER":
		return "OVER", ""
	case upper == "UNDER":
		return "UNDER", ""
	case strings.HasPrefix(upper, "OVER_"):
		return "OVER", strings.TrimPrefix(upper, "OVER_")
	case strings.HasPrefix(upper, "UNDER_"):
		return "UNDER", strings.TrimPrefix(upper, "UNDER_")
	default:
		return "", ""
	}
}

func resolveTotalGoalsCandidate(
	market projectedMarketPayload,
	sel projectedSelectionPayload,
) (marketID, defaultName, selectionKey, selectionLabel string, ok bool) {
	side, keySuffix := parseTotalGoalSelectionKey(sel.Key)
	if side == "" {
		return "", "", "", "", false
	}

	var spec totalGoalLineSpec
	var found bool
	if market.MarketID == "TOTAL_GOALS" {
		if spec, found = parseTotalGoalLineParam(market.Parameters); !found && keySuffix != "" {
			for _, candidate := range supportedTotalGoalLines {
				if candidate.KeySuffix == keySuffix {
					spec, found = candidate, true
					break
				}
			}
		}
	} else {
		spec, found = findTotalGoalLineByMarketID(market.MarketID)
	}
	if !found {
		return "", "", "", "", false
	}

	if side == "OVER" {
		return spec.MarketID, spec.DisplayName, "OVER", "Over " + spec.LineText, true
	}
	return spec.MarketID, spec.DisplayName, "UNDER", "Under " + spec.LineText, true
}

func isProductionEnabledMarket(catalogue map[string]MarketCatalogueEntry, marketID string) (MarketCatalogueEntry, bool) {
	entry, ok := catalogue[marketID]
	if !ok || entry.Deprecated || !entry.PredictionEnabled || entry.SupportStatus != "PREDICTION_ENABLED" {
		return MarketCatalogueEntry{}, false
	}
	return entry, true
}

func canonicalHighProbMarketName(marketID, catalogueDisplayName, fallbackLabel string) string {
	if marketID == "BTTS" {
		return "Both Teams to Score (BTTS)"
	}
	if catalogueDisplayName != "" {
		return catalogueDisplayName
	}
	return fallbackLabel
}

func substituteTeamPlaceholders(text, homeName, awayName string) string {
	home := strings.TrimSpace(homeName)
	if home == "" {
		home = "Home"
	}
	away := strings.TrimSpace(awayName)
	if away == "" {
		away = "Away"
	}
	text = strings.ReplaceAll(text, "{home}", home)
	return strings.ReplaceAll(text, "{away}", away)
}

func paramString(params map[string]any, key string) string {
	if len(params) == 0 {
		return ""
	}
	raw, ok := params[key]
	if !ok || raw == nil {
		return ""
	}
	s, ok := raw.(string)
	if !ok {
		return ""
	}
	return strings.ToUpper(strings.TrimSpace(s))
}

func paramFloat(params map[string]any, key string) (float64, bool) {
	if len(params) == 0 {
		return 0, false
	}
	raw, ok := params[key]
	if !ok || raw == nil {
		return 0, false
	}
	switch v := raw.(type) {
	case float64:
		return v, true
	case int:
		return float64(v), true
	case string:
		f, err := strconv.ParseFloat(strings.TrimSpace(v), 64)
		return f, err == nil
	default:
		return 0, false
	}
}

func formatLineSuffix(line float64) string {
	s := strconv.FormatFloat(line, 'f', -1, 64)
	return strings.ReplaceAll(s, ".", "_")
}

func disambiguateSelection(
	market projectedMarketPayload,
	sel projectedSelectionPayload,
	homeName, awayName string,
) (string, string) {
	selKey := strings.TrimSpace(sel.Key)
	selLabel := substituteTeamPlaceholders(sel.Label, homeName, awayName)
	team := paramString(market.Parameters, "team")
	teamLabel := "Home"
	if team == "AWAY" {
		teamLabel = "Away"
	}
	if team == "HOME" && strings.TrimSpace(homeName) != "" {
		teamLabel = strings.TrimSpace(homeName)
	} else if team == "AWAY" && strings.TrimSpace(awayName) != "" {
		teamLabel = strings.TrimSpace(awayName)
	}

	switch market.MarketID {
	case "TEAM_TO_SCORE":
		if team != "" {
			return team + "_" + strings.ToUpper(selKey), teamLabel + " to score — " + selLabel
		}
	case "CLEAN_SHEET":
		if team != "" {
			return team + "_" + strings.ToUpper(selKey), teamLabel + " clean sheet — " + selLabel
		}
	case "WIN_TO_NIL":
		if team != "" {
			return team + "_" + strings.ToUpper(selKey), teamLabel + " win to nil — " + selLabel
		}
	case "TEAM_GOALS":
		if line, ok := paramFloat(market.Parameters, "line"); ok && team != "" {
			return team + "_" + strings.ToUpper(selKey) + "_" + formatLineSuffix(line), selLabel
		}
	case "TEAM_EXACT_GOALS", "TEAM_GOAL_RANGE":
		if team != "" {
			return team + "_" + strings.ToUpper(selKey), selLabel
		}
	case "ASIAN_GOAL_HANDICAP", "EUROPEAN_GOAL_HANDICAP":
		if hcap, ok := paramFloat(market.Parameters, "home_handicap"); ok {
			return strings.ToUpper(selKey) + "_" + strconv.FormatFloat(hcap, 'f', -1, 64), selLabel
		}
	case "RESULT_GOALS", "DOUBLE_CHANCE_GOALS", "GOALS_BTTS":
		if line, ok := paramFloat(market.Parameters, "goal_line"); ok {
			return strings.ToUpper(selKey) + "_" + formatLineSuffix(line), selLabel
		}
	}
	return selKey, selLabel
}

func extractReportCandidateSelections(
	report *projectedInterpretationReport,
	catalogue map[string]MarketCatalogueEntry,
	homeName, awayName string,
) []candidateMarketSelection {
	out := make([]candidateMarketSelection, 0, len(report.Markets)*2)
	for _, market := range report.Markets {
		if market.MarketID == "TOTAL_GOALS" || strings.HasPrefix(market.MarketID, "TOTAL_GOALS_") {
			for _, sel := range market.Selections {
				if !sel.Exact || sel.Probability == nil || !validProbability(*sel.Probability) {
					continue
				}
				resolvedID, defaultName, selKey, selLabel, ok := resolveTotalGoalsCandidate(market, sel)
				if !ok {
					continue
				}
				catEntry, enabled := isProductionEnabledMarket(catalogue, resolvedID)
				if !enabled {
					continue
				}
				marketName := canonicalHighProbMarketName(resolvedID, catEntry.DisplayName, defaultName)
				category := "GOALS"
				if catEntry.Category != "" {
					category = catEntry.Category
				}
				out = append(out, candidateMarketSelection{
					MarketID:       resolvedID,
					MarketName:     marketName,
					Category:       category,
					SelectionKey:   selKey,
					SelectionLabel: selLabel,
					Probability:    *sel.Probability,
				})
			}
			continue
		}

		catEntry, ok := isProductionEnabledMarket(catalogue, market.MarketID)
		if !ok {
			continue
		}
		marketName := canonicalHighProbMarketName(
			market.MarketID,
			catEntry.DisplayName,
			substituteTeamPlaceholders(market.Label, homeName, awayName),
		)
		category := market.Group
		if catEntry.Category != "" {
			category = catEntry.Category
		}
		for _, sel := range market.Selections {
			if !sel.Exact || sel.Probability == nil || !validProbability(*sel.Probability) {
				continue
			}
			selKey, selLabel := disambiguateSelection(market, sel, homeName, awayName)
			out = append(out, candidateMarketSelection{
				MarketID:       market.MarketID,
				MarketName:     marketName,
				Category:       category,
				SelectionKey:   selKey,
				SelectionLabel: selLabel,
				Probability:    *sel.Probability,
			})
		}
	}
	return out
}

func extractCandidateSelections(
	record eligibleForecastRecord,
	catalogue map[string]MarketCatalogueEntry,
	homeName, awayName string,
) []candidateMarketSelection {
	if record.ParsedInterpretation != nil && len(record.ParsedInterpretation.Markets) > 0 {
		return extractReportCandidateSelections(record.ParsedInterpretation, catalogue, homeName, awayName)
	}
	if len(record.Interpretation) > 0 {
		var report projectedInterpretationReport
		if err := json.Unmarshal(record.Interpretation, &report); err == nil && len(report.Markets) > 0 {
			return extractReportCandidateSelections(&report, catalogue, homeName, awayName)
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
		name := canonicalHighProbMarketName(m.marketID, entry.DisplayName, m.defaultName)
		cat := m.defaultCat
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
			name := canonicalHighProbMarketName("BTTS", entry.DisplayName, "Both Teams to Score (BTTS)")
			cat := "GOALS"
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
	for _, spec := range supportedTotalGoalLines {
		entry, enabled := isProductionEnabledMarket(catalogue, spec.MarketID)
		if !enabled {
			continue
		}
		name, cat := spec.DisplayName, "GOALS"
		if entry.DisplayName != "" {
			name = entry.DisplayName
		}
		if entry.Category != "" {
			cat = entry.Category
		}
		overVal, hasOver := probs["total_over_"+spec.KeySuffix]
		underVal, hasUnder := probs["total_under_"+spec.KeySuffix]
		if hasOver && validProbability(overVal) {
			out = append(out, candidateMarketSelection{
				MarketID:       spec.MarketID,
				MarketName:     name,
				Category:       cat,
				SelectionKey:   "OVER",
				SelectionLabel: "Over " + spec.LineText,
				Probability:    overVal,
			})
			if !hasUnder {
				comp := 1.0 - overVal
				if validProbability(comp) {
					out = append(out, candidateMarketSelection{
						MarketID:       spec.MarketID,
						MarketName:     name,
						Category:       cat,
						SelectionKey:   "UNDER",
						SelectionLabel: "Under " + spec.LineText,
						Probability:    comp,
					})
				}
			}
		}
		if hasUnder && validProbability(underVal) {
			out = append(out, candidateMarketSelection{
				MarketID:       spec.MarketID,
				MarketName:     name,
				Category:       cat,
				SelectionKey:   "UNDER",
				SelectionLabel: "Under " + spec.LineText,
				Probability:    underVal,
			})
			if !hasOver {
				comp := 1.0 - underVal
				if validProbability(comp) {
					out = append(out, candidateMarketSelection{
						MarketID:       spec.MarketID,
						MarketName:     name,
						Category:       cat,
						SelectionKey:   "OVER",
						SelectionLabel: "Over " + spec.LineText,
						Probability:    comp,
					})
				}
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
	return evaluateHighProbabilityMarkets(forecasts, policy, catalogue, "", "")
}

func evaluateAndSettleHighProbabilityMarkets(
	forecasts []eligibleForecastRecord,
	policy ThresholdPolicy,
	catalogue map[string]MarketCatalogueEntry,
	settlementCtx fixtureSettlementContext,
) ([]QualifyingMarketEntry, int, *FixtureHighProbabilityOutcomeSummary) {
	entries, distinctCount := evaluateHighProbabilityMarkets(
		forecasts, policy, catalogue, settlementCtx.HomeTeamName, settlementCtx.AwayTeamName,
	)
	entries, summary := SettleHighProbabilityMarkets(entries, settlementCtx)
	return entries, distinctCount, summary
}

func evaluateHighProbabilityMarkets(
	forecasts []eligibleForecastRecord,
	policy ThresholdPolicy,
	catalogue map[string]MarketCatalogueEntry,
	homeName, awayName string,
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
		candidates := extractCandidateSelections(fc, catalogue, homeName, awayName)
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

// SettleHighProbabilityMarkets evaluates qualifying entries against an authoritative
// finished regulation result. It leaves all outcomes nil unless the fixture is FINISHED,
// has non-negative regulation-90 scores, has no active result dispute, and every
// qualifying market can be deterministically settled.
func SettleHighProbabilityMarkets(
	entries []QualifyingMarketEntry,
	ctx fixtureSettlementContext,
) ([]QualifyingMarketEntry, *FixtureHighProbabilityOutcomeSummary) {
	if len(entries) == 0 {
		return entries, nil
	}
	if ctx.Status != "FINISHED" ||
		ctx.HomeScore == nil || ctx.AwayScore == nil ||
		*ctx.HomeScore < 0 || *ctx.AwayScore < 0 ||
		ctx.ResultScoreBasis != "REGULATION_90" ||
		ctx.Disputed {
		return entries, nil
	}

	home, away := *ctx.HomeScore, *ctx.AwayScore
	type marketSelectionKey struct {
		marketID     string
		selectionKey string
	}
	distinctOutcomes := make(map[marketSelectionKey]string, len(entries))
	entryOutcomes := make([]string, len(entries))
	for i, entry := range entries {
		key := marketSelectionKey{marketID: entry.MarketID, selectionKey: entry.SelectionKey}
		outcome, seen := distinctOutcomes[key]
		if !seen {
			outcome = settleQualifyingSelection(entry.MarketID, entry.SelectionKey, home, away)
			distinctOutcomes[key] = outcome
		}
		entryOutcomes[i] = outcome
	}

	wonCount, eligibleCount, voidCount, pendingCount := 0, 0, 0, 0
	for _, outcome := range distinctOutcomes {
		switch outcome {
		case HighProbOutcomeWon:
			wonCount++
			eligibleCount++
		case HighProbOutcomeLost:
			eligibleCount++
		case HighProbOutcomeVoid:
			voidCount++
		case HighProbOutcomePending:
			pendingCount++
		}
	}
	if eligibleCount == 0 && voidCount == 0 {
		return entries, nil
	}
	for i := range entries {
		o := entryOutcomes[i]
		entries[i].Outcome = &o
	}
	return entries, &FixtureHighProbabilityOutcomeSummary{
		Status:        HighProbStatusSettled,
		WonCount:      wonCount,
		EligibleCount: eligibleCount,
		VoidCount:     voidCount,
		PendingCount:  pendingCount,
	}
}

type persistedSettlementKey struct {
	ForecastID   string
	ModelID      string
	ModelVersion string
	MarketID     string
	SelectionKey string
}

func applyPersistedHighProbabilitySettlements(
	entries []QualifyingMarketEntry,
	persisted map[persistedSettlementKey]string,
) ([]QualifyingMarketEntry, *FixtureHighProbabilityOutcomeSummary, bool) {
	if len(entries) == 0 || len(persisted) == 0 {
		return entries, nil, false
	}
	type marketSelectionKey struct {
		marketID     string
		selectionKey string
	}
	distinctOutcomes := make(map[marketSelectionKey]string, len(entries))
	matched := 0
	for i := range entries {
		k := persistedSettlementKey{
			ForecastID:   entries[i].ForecastID,
			ModelID:      entries[i].ModelID,
			ModelVersion: entries[i].ModelVersion,
			MarketID:     entries[i].MarketID,
			SelectionKey: entries[i].SelectionKey,
		}
		outcome, ok := persisted[k]
		if !ok {
			continue
		}
		matched++
		o := outcome
		entries[i].Outcome = &o
		msKey := marketSelectionKey{marketID: entries[i].MarketID, selectionKey: entries[i].SelectionKey}
		if _, exists := distinctOutcomes[msKey]; !exists {
			distinctOutcomes[msKey] = o
		}
	}
	if matched == 0 {
		return entries, nil, false
	}
	wonCount, eligibleCount, voidCount, pendingCount := 0, 0, 0, 0
	for _, outcome := range distinctOutcomes {
		switch outcome {
		case HighProbOutcomeWon:
			wonCount++
			eligibleCount++
		case HighProbOutcomeLost:
			eligibleCount++
		case HighProbOutcomeVoid:
			voidCount++
		default:
			pendingCount++
		}
	}
	if eligibleCount == 0 && voidCount == 0 {
		return entries, nil, true
	}
	return entries, &FixtureHighProbabilityOutcomeSummary{
		Status:        HighProbStatusSettled,
		WonCount:      wonCount,
		EligibleCount: eligibleCount,
		VoidCount:     voidCount,
		PendingCount:  pendingCount,
	}, true
}

// ResolveHighProbabilitySettlements resolves entry outcomes using persisted settlement
// records first, falling back to SettleHighProbabilityMarkets for any entries without
// a persisted outcome.
func ResolveHighProbabilitySettlements(
	entries []QualifyingMarketEntry,
	persisted map[persistedSettlementKey]string,
	ctx fixtureSettlementContext,
) ([]QualifyingMarketEntry, *FixtureHighProbabilityOutcomeSummary) {
	if len(entries) == 0 {
		return entries, nil
	}
	if len(persisted) == 0 {
		return SettleHighProbabilityMarkets(entries, ctx)
	}

	resolved := make([]QualifyingMarketEntry, len(entries))
	copy(resolved, entries)

	resolved, persistedSummary, used := applyPersistedHighProbabilitySettlements(resolved, persisted)
	if !used {
		return SettleHighProbabilityMarkets(resolved, ctx)
	}

	unmatchedIdx := make([]int, 0)
	unmatchedEntries := make([]QualifyingMarketEntry, 0)
	for i := range resolved {
		if resolved[i].Outcome == nil {
			unmatchedIdx = append(unmatchedIdx, i)
			unmatchedEntries = append(unmatchedEntries, resolved[i])
		}
	}
	if len(unmatchedEntries) == 0 {
		return resolved, persistedSummary
	}

	settledUnmatched, _ := SettleHighProbabilityMarkets(unmatchedEntries, ctx)
	for j, idx := range unmatchedIdx {
		resolved[idx].Outcome = settledUnmatched[j].Outcome
	}
	return resolved, summarizeEntryOutcomes(resolved)
}

func summarizeEntryOutcomes(entries []QualifyingMarketEntry) *FixtureHighProbabilityOutcomeSummary {
	type marketSelectionKey struct {
		marketID     string
		selectionKey string
	}
	distinctOutcomes := make(map[marketSelectionKey]string, len(entries))
	for _, entry := range entries {
		if entry.Outcome == nil {
			continue
		}
		msKey := marketSelectionKey{marketID: entry.MarketID, selectionKey: entry.SelectionKey}
		if _, exists := distinctOutcomes[msKey]; !exists {
			distinctOutcomes[msKey] = *entry.Outcome
		}
	}
	wonCount, eligibleCount, voidCount, pendingCount := 0, 0, 0, 0
	for _, outcome := range distinctOutcomes {
		switch outcome {
		case HighProbOutcomeWon:
			wonCount++
			eligibleCount++
		case HighProbOutcomeLost:
			eligibleCount++
		case HighProbOutcomeVoid:
			voidCount++
		default:
			pendingCount++
		}
	}
	if eligibleCount == 0 && voidCount == 0 {
		return nil
	}
	return &FixtureHighProbabilityOutcomeSummary{
		Status:        HighProbStatusSettled,
		WonCount:      wonCount,
		EligibleCount: eligibleCount,
		VoidCount:     voidCount,
		PendingCount:  pendingCount,
	}
}

func boolOutcome(win bool) string {
	if win {
		return HighProbOutcomeWon
	}
	return HighProbOutcomeLost
}

func settleQualifyingSelection(marketID, selectionKey string, home, away int) string {
	key := strings.ToUpper(strings.TrimSpace(selectionKey))
	total := home + away

	switch marketID {
	case "RESULT_1X2":
		switch key {
		case "HOME", "HOME_WIN":
			return boolOutcome(home > away)
		case "DRAW":
			return boolOutcome(home == away)
		case "AWAY", "AWAY_WIN":
			return boolOutcome(away > home)
		}
	case "DOUBLE_CHANCE":
		switch key {
		case "HOME_OR_DRAW":
			return boolOutcome(home >= away)
		case "AWAY_OR_DRAW", "DRAW_OR_AWAY":
			return boolOutcome(away >= home)
		case "HOME_OR_AWAY":
			return boolOutcome(home != away)
		}
	case "DRAW_NO_BET":
		if home == away {
			return HighProbOutcomeVoid
		}
		switch key {
		case "HOME":
			return boolOutcome(home > away)
		case "AWAY":
			return boolOutcome(away > home)
		}
	case "HOME_NO_BET":
		if home > away {
			return HighProbOutcomeVoid
		}
		switch key {
		case "DRAW":
			return boolOutcome(home == away)
		case "AWAY":
			return boolOutcome(away > home)
		}
	case "AWAY_NO_BET":
		if away > home {
			return HighProbOutcomeVoid
		}
		switch key {
		case "HOME":
			return boolOutcome(home > away)
		case "DRAW":
			return boolOutcome(home == away)
		}
	case "WINNING_MARGIN":
		diff := home - away
		switch key {
		case "HOME_4_PLUS":
			return boolOutcome(diff >= 4)
		case "HOME_3":
			return boolOutcome(diff == 3)
		case "HOME_2":
			return boolOutcome(diff == 2)
		case "HOME_1":
			return boolOutcome(diff == 1)
		case "DRAW":
			return boolOutcome(diff == 0)
		case "AWAY_1":
			return boolOutcome(diff == -1)
		case "AWAY_2":
			return boolOutcome(diff == -2)
		case "AWAY_3":
			return boolOutcome(diff == -3)
		case "AWAY_4_PLUS":
			return boolOutcome(diff <= -4)
		}
	case "TOTAL_GOALS_1_5", "TOTAL_GOALS_2_5", "TOTAL_GOALS_3_5", "TOTAL_GOALS_4_5", "TOTAL_GOALS_5_5":
		spec, ok := findTotalGoalLineByMarketID(marketID)
		if !ok {
			return HighProbOutcomePending
		}
		switch key {
		case "OVER":
			return boolOutcome(float64(total) > spec.Line)
		case "UNDER":
			return boolOutcome(float64(total) < spec.Line)
		}
	case "BTTS":
		switch key {
		case "YES", "BTTS_YES":
			return boolOutcome(home > 0 && away > 0)
		case "NO", "BTTS_NO":
			return boolOutcome(home == 0 || away == 0)
		}
	case "SCORING_TEAMS":
		switch key {
		case "ONLY_HOME":
			return boolOutcome(home > 0 && away == 0)
		case "ONLY_AWAY":
			return boolOutcome(home == 0 && away > 0)
		case "BOTH":
			return boolOutcome(home > 0 && away > 0)
		case "NEITHER":
			return boolOutcome(home == 0 && away == 0)
		}
	case "TEAM_TO_SCORE":
		switch key {
		case "HOME_YES":
			return boolOutcome(home > 0)
		case "HOME_NO":
			return boolOutcome(home == 0)
		case "AWAY_YES":
			return boolOutcome(away > 0)
		case "AWAY_NO":
			return boolOutcome(away == 0)
		}
	case "CLEAN_SHEET":
		switch key {
		case "HOME", "HOME_YES":
			return boolOutcome(away == 0)
		case "HOME_NO":
			return boolOutcome(away > 0)
		case "AWAY", "AWAY_YES":
			return boolOutcome(home == 0)
		case "AWAY_NO":
			return boolOutcome(home > 0)
		}
	case "WIN_TO_NIL":
		switch key {
		case "HOME_YES":
			return boolOutcome(home > away && away == 0)
		case "HOME_NO":
			return boolOutcome(!(home > away && away == 0))
		case "AWAY_YES":
			return boolOutcome(away > home && home == 0)
		case "AWAY_NO":
			return boolOutcome(!(away > home && home == 0))
		}
	case "ODD_EVEN_GOALS":
		switch key {
		case "ODD":
			return boolOutcome(total%2 == 1)
		case "EVEN":
			return boolOutcome(total%2 == 0)
		}
	case "EXACT_TOTAL_GOALS":
		if key == "7_PLUS" {
			return boolOutcome(total >= 7)
		}
		if n, err := strconv.Atoi(key); err == nil && n >= 0 {
			return boolOutcome(total == n)
		}
	case "EXCLUDED_TOTAL_GOALS":
		if key == "NOT_5_PLUS" || key == "5_PLUS" {
			return boolOutcome(total < 5)
		}
		trimmed := strings.TrimPrefix(key, "NOT_")
		if n, err := strconv.Atoi(trimmed); err == nil && n >= 0 && n <= 4 {
			return boolOutcome(total != n)
		}
	case "EXCLUDED_HOME_GOALS":
		return settleExcludedTeamGoals(key, home)
	case "EXCLUDED_AWAY_GOALS":
		return settleExcludedTeamGoals(key, away)
	case "GOAL_RANGE":
		if low, high, ok := parseIntRange(key); ok {
			return boolOutcome(total >= low && total <= high)
		}
	case "TEAM_GOALS":
		return settleTeamGoals(key, home, away)
	case "TEAM_EXACT_GOALS":
		return settleTeamExactGoals(key, home, away)
	case "TEAM_GOAL_RANGE":
		return settleTeamGoalRange(key, home, away)
	case "CORRECT_SCORE":
		return settleCorrectScore(key, home, away)
	case "ASIAN_GOAL_HANDICAP":
		return settleAsianHandicap(key, home, away)
	case "EUROPEAN_GOAL_HANDICAP":
		return settleEuropeanHandicap(key, home, away)
	case "RESULT_GOALS", "DOUBLE_CHANCE_GOALS", "GOALS_BTTS", "RESULT_BTTS", "DOUBLE_CHANCE_BTTS", "RESULT_OR_GOALS", "RESULT_OR_BTTS":
		return settleCombinedMarket(marketID, key, home, away)
	}
	return HighProbOutcomePending
}

func parseIntRange(s string) (int, int, bool) {
	parts := strings.Split(s, "_")
	if len(parts) != 2 {
		return 0, 0, false
	}
	low, err1 := strconv.Atoi(parts[0])
	high, err2 := strconv.Atoi(parts[1])
	if err1 != nil || err2 != nil {
		return 0, 0, false
	}
	return low, high, true
}

func parseLineSuffix(s string) (float64, bool) {
	f, err := strconv.ParseFloat(strings.ReplaceAll(s, "_", "."), 64)
	return f, err == nil
}

func settleTeamGoals(key string, home, away int) string {
	parts := strings.SplitN(key, "_", 3)
	if len(parts) != 3 {
		return HighProbOutcomePending
	}
	goals := home
	switch parts[0] {
	case "HOME":
		goals = home
	case "AWAY":
		goals = away
	default:
		return HighProbOutcomePending
	}
	line, ok := parseLineSuffix(parts[2])
	if !ok {
		return HighProbOutcomePending
	}
	switch parts[1] {
	case "OVER":
		return boolOutcome(float64(goals) > line)
	case "UNDER":
		return boolOutcome(float64(goals) < line)
	default:
		return HighProbOutcomePending
	}
}

func settleTeamExactGoals(key string, home, away int) string {
	parts := strings.SplitN(key, "_", 2)
	if len(parts) != 2 {
		return HighProbOutcomePending
	}
	goals := home
	switch parts[0] {
	case "HOME":
		goals = home
	case "AWAY":
		goals = away
	default:
		return HighProbOutcomePending
	}
	if parts[1] == "3_PLUS" {
		return boolOutcome(goals >= 3)
	}
	n, err := strconv.Atoi(parts[1])
	if err != nil || n < 0 {
		return HighProbOutcomePending
	}
	return boolOutcome(goals == n)
}

func settleExcludedTeamGoals(key string, goals int) string {
	if key == "NOT_3_PLUS" || key == "3_PLUS" {
		return boolOutcome(goals < 3)
	}
	trimmed := strings.TrimPrefix(key, "NOT_")
	n, err := strconv.Atoi(trimmed)
	if err != nil || n < 0 || n > 2 {
		return HighProbOutcomePending
	}
	return boolOutcome(goals != n)
}

func settleTeamGoalRange(key string, home, away int) string {
	parts := strings.SplitN(key, "_", 2)
	if len(parts) != 2 {
		return HighProbOutcomePending
	}
	goals := home
	switch parts[0] {
	case "HOME":
		goals = home
	case "AWAY":
		goals = away
	default:
		return HighProbOutcomePending
	}
	low, high, ok := parseIntRange(parts[1])
	if !ok {
		return HighProbOutcomePending
	}
	return boolOutcome(goals >= low && goals <= high)
}

func settleCorrectScore(key string, home, away int) string {
	switch key {
	case "OTHER_HOME":
		return boolOutcome((home > 4 || away > 4) && home > away)
	case "OTHER_DRAW":
		return boolOutcome((home > 4 || away > 4) && home == away)
	case "OTHER_AWAY":
		return boolOutcome((home > 4 || away > 4) && away > home)
	}
	trimmed := strings.TrimPrefix(key, "SCORE_")
	parts := strings.Split(trimmed, "_")
	if len(parts) != 2 {
		return HighProbOutcomePending
	}
	h, err1 := strconv.Atoi(parts[0])
	a, err2 := strconv.Atoi(parts[1])
	if err1 != nil || err2 != nil || h < 0 || a < 0 {
		return HighProbOutcomePending
	}
	return boolOutcome(home == h && away == a)
}

func settleAsianHandicap(key string, home, away int) string {
	parts := strings.SplitN(key, "_", 2)
	if len(parts) != 2 {
		return HighProbOutcomePending
	}
	homeHcap, err := strconv.ParseFloat(parts[1], 64)
	if err != nil {
		return HighProbOutcomePending
	}
	var margin float64
	switch parts[0] {
	case "HOME":
		margin = float64(home-away) + homeHcap
	case "AWAY":
		margin = float64(away-home) - homeHcap
	default:
		return HighProbOutcomePending
	}
	switch {
	case margin >= 0.5-1e-9:
		return HighProbOutcomeWon
	case margin <= -0.5+1e-9:
		return HighProbOutcomeLost
	default:
		// Push (0) or split-stake half-win/half-loss (+/-0.25) cannot be reduced to a binary win/loss.
		return HighProbOutcomeVoid
	}
}

func settleEuropeanHandicap(key string, home, away int) string {
	parts := strings.SplitN(key, "_", 2)
	if len(parts) != 2 {
		return HighProbOutcomePending
	}
	homeHcap, err := strconv.Atoi(parts[1])
	if err != nil {
		return HighProbOutcomePending
	}
	adjHome := home + homeHcap
	switch parts[0] {
	case "HOME":
		return boolOutcome(adjHome > away)
	case "DRAW":
		return boolOutcome(adjHome == away)
	case "AWAY":
		return boolOutcome(away > adjHome)
	default:
		return HighProbOutcomePending
	}
}

func matchResultCondition(token string, home, away int) (bool, bool) {
	switch token {
	case "HOME":
		return home > away, true
	case "DRAW":
		return home == away, true
	case "AWAY":
		return away > home, true
	case "HOME_OR_DRAW":
		return home >= away, true
	case "AWAY_OR_DRAW", "DRAW_OR_AWAY":
		return away >= home, true
	case "HOME_OR_AWAY":
		return home != away, true
	default:
		return false, false
	}
}

func bttsCondition(token string, home, away int) (bool, bool) {
	switch token {
	case "YES":
		return home > 0 && away > 0, true
	case "NO":
		return home == 0 || away == 0, true
	default:
		return false, false
	}
}

func totalGoalsCondition(side string, line float64, home, away int) (bool, bool) {
	total := float64(home + away)
	switch side {
	case "OVER":
		return total > line, true
	case "UNDER":
		return total < line, true
	default:
		return false, false
	}
}

func settleCombinedMarket(marketID, key string, home, away int) string {
	switch marketID {
	case "RESULT_BTTS", "DOUBLE_CHANCE_BTTS", "RESULT_OR_BTTS":
		idx := strings.LastIndex(key, "_")
		if idx <= 0 {
			return HighProbOutcomePending
		}
		resCond, ok1 := matchResultCondition(key[:idx], home, away)
		bttsCond, ok2 := bttsCondition(key[idx+1:], home, away)
		if !ok1 || !ok2 {
			return HighProbOutcomePending
		}
		if marketID == "RESULT_OR_BTTS" {
			return boolOutcome(resCond || bttsCond)
		}
		return boolOutcome(resCond && bttsCond)

	case "RESULT_GOALS", "DOUBLE_CHANCE_GOALS":
		// Expected format: <RESULT_OR_DC>_<OVER|UNDER>_<lineSuffix>
		parts := strings.Split(key, "_")
		if len(parts) < 4 {
			return HighProbOutcomePending
		}
		line, okLine := parseLineSuffix(parts[len(parts)-2] + "_" + parts[len(parts)-1])
		if !okLine {
			return HighProbOutcomePending
		}
		side := parts[len(parts)-3]
		resToken := strings.Join(parts[:len(parts)-3], "_")
		resCond, ok1 := matchResultCondition(resToken, home, away)
		totCond, ok2 := totalGoalsCondition(side, line, home, away)
		if !ok1 || !ok2 {
			return HighProbOutcomePending
		}
		return boolOutcome(resCond && totCond)

	case "GOALS_BTTS":
		// Expected format: <OVER|UNDER>_<YES|NO>_<lineSuffix>
		parts := strings.Split(key, "_")
		if len(parts) != 4 {
			return HighProbOutcomePending
		}
		line, okLine := parseLineSuffix(parts[2] + "_" + parts[3])
		if !okLine {
			return HighProbOutcomePending
		}
		totCond, ok1 := totalGoalsCondition(parts[0], line, home, away)
		bttsCond, ok2 := bttsCondition(parts[1], home, away)
		if !ok1 || !ok2 {
			return HighProbOutcomePending
		}
		return boolOutcome(totCond && bttsCond)

	case "RESULT_OR_GOALS":
		// Expected format: <HOME|DRAW|AWAY>_<OVER|UNDER> (line is always 2.5)
		idx := strings.LastIndex(key, "_")
		if idx <= 0 {
			return HighProbOutcomePending
		}
		resCond, ok1 := matchResultCondition(key[:idx], home, away)
		totCond, ok2 := totalGoalsCondition(key[idx+1:], 2.5, home, away)
		if !ok1 || !ok2 {
			return HighProbOutcomePending
		}
		return boolOutcome(resCond || totCond)
	}
	return HighProbOutcomePending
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
