package app

import "strings"

const unknownProvenanceKey = "UNKNOWN"

// PredictionProvenance identifies the underlying prediction model and forecast run
// that produced a candidate market probability.
type PredictionProvenance struct {
	ModelID         string `json:"model_id"`
	ModelVersion    string `json:"model_version"`
	ForecastID      string `json:"forecast_id"`
	SourceFamilyKey string `json:"source_family_key"`
	ProvenanceKey   string `json:"provenance_key"`
	Known           bool   `json:"known"`
}

// ProvenanceSummary distinguishes market diversity (different market families)
// from genuine model independence (distinct underlying prediction sources).
type ProvenanceSummary struct {
	MarketDiversityCount   int  `json:"market_diversity_count"`
	IndependentSourceCount int  `json:"independent_source_count"`
	UnknownProvenanceCount int  `json:"unknown_provenance_count"`
	SingleSourceDominated  bool `json:"single_source_dominated"`
}

// BuildPredictionProvenance constructs a canonical provenance descriptor for one
// qualifying market entry. Missing model identifiers are marked Known=false so
// downstream consensus treats them conservatively.
func BuildPredictionProvenance(modelID, modelVersion, forecastID string) PredictionProvenance {
	mid := strings.TrimSpace(modelID)
	mver := strings.TrimSpace(modelVersion)
	fid := strings.TrimSpace(forecastID)

	if mid == "" || mver == "" {
		return PredictionProvenance{
			ModelID:         mid,
			ModelVersion:    mver,
			ForecastID:      fid,
			SourceFamilyKey: unknownProvenanceKey,
			ProvenanceKey:   unknownProvenanceKey,
			Known:           false,
		}
	}

	sourceKey := strings.ToUpper(mid) + "|" + mver
	provKey := sourceKey
	if fid != "" {
		provKey += "|" + fid
	}
	return PredictionProvenance{
		ModelID:         mid,
		ModelVersion:    mver,
		ForecastID:      fid,
		SourceFamilyKey: sourceKey,
		ProvenanceKey:   provKey,
		Known:           true,
	}
}

// SummarizeCandidateProvenance counts distinct market families separately from
// distinct known underlying prediction sources.
func SummarizeCandidateProvenance(entries []QualifyingMarketEntry) ProvenanceSummary {
	if len(entries) == 0 {
		return ProvenanceSummary{}
	}
	families := make(map[string]struct{}, len(entries))
	sources := make(map[string]struct{}, len(entries))
	unknownCount := 0

	for _, entry := range entries {
		fam := lineageFeatureGroup(entry.MarketID, entry.Category)
		if fam != "" {
			families[fam] = struct{}{}
		}
		prov := BuildPredictionProvenance(entry.ModelID, entry.ModelVersion, entry.ForecastID)
		if !prov.Known {
			unknownCount++
			continue
		}
		sources[prov.SourceFamilyKey] = struct{}{}
	}

	indCount := len(sources)
	return ProvenanceSummary{
		MarketDiversityCount:   len(families),
		IndependentSourceCount: indCount,
		UnknownProvenanceCount: unknownCount,
		SingleSourceDominated:  indCount <= 1 && len(entries) > 1,
	}
}

func lineageFeatureGroup(marketID, category string) string {
	id := strings.ToUpper(strings.TrimSpace(marketID))
	switch {
	case strings.HasPrefix(id, "TOTAL_GOALS_"), id == "EXACT_TOTAL_GOALS", id == "GOAL_RANGE", id == "ODD_EVEN_GOALS":
		return "TOTAL_GOALS"
	case id == "BTTS", id == "SCORING_TEAMS":
		return "BTTS"
	case id == "RESULT_1X2", id == "DOUBLE_CHANCE", id == "DRAW_NO_BET", id == "HOME_NO_BET", id == "AWAY_NO_BET", id == "WINNING_MARGIN":
		return "MATCH_RESULT"
	case id == "TEAM_GOALS", id == "TEAM_TO_SCORE", id == "TEAM_EXACT_GOALS", id == "TEAM_GOAL_RANGE", id == "CLEAN_SHEET", id == "WIN_TO_NIL":
		return "TEAM_GOALS"
	case id == "ASIAN_GOAL_HANDICAP", id == "EUROPEAN_GOAL_HANDICAP":
		return "HANDICAP"
	case id != "":
		return id
	default:
		return strings.ToUpper(strings.TrimSpace(category))
	}
}
