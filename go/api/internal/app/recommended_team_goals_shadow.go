package app

import (
	"bufio"
	"encoding/json"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

const (
	shadowGridMaxGoals          = 8
	shadowGridSize              = shadowGridMaxGoals + 1
	shadowNeutralPoissonLambda  = 1.35
	shadowMinProbForU35Strict   = 0.90
	shadowMinProbForAdaptiveU35 = 0.93
	shadowMinProbForAdaptiveU45 = 0.95
	shadowMinAlignmentScore     = 0.30
	shadowMaxContradictionLoad  = 0.45
)

// ShadowAlignmentMetrics captures read-only cross-market compatibility and contradiction
// metrics for a Team Goals candidate against other qualifying markets on the same fixture.
type ShadowAlignmentMetrics struct {
	MarketCompatibilityScore   float64 `json:"market_compatibility_score"`
	IndependentConsensusScore  float64 `json:"independent_consensus_score"`
	ContradictionStrengthScore float64 `json:"contradiction_strength_score"`
	FinalAlignmentScore        float64 `json:"final_alignment_score"`
	CompatibleCount            int     `json:"compatible_count"`
	DirectContradictionCount   int     `json:"direct_contradiction_count"`
	ComparableOutcomeCount     int     `json:"comparable_outcome_count"`
	Eligible                   bool    `json:"eligible"`
}

// TeamGoalsShadowObservation stores an immutable decision-time shadow evaluation record
// for one canonical fixture and one team side (HOME or AWAY).
type TeamGoalsShadowObservation struct {
	FixtureID                   string                  `json:"fixture_id"`
	Competition                 string                  `json:"competition"`
	HomeTeam                    string                  `json:"home_team"`
	AwayTeam                    string                  `json:"away_team"`
	KickoffAt                   time.Time               `json:"kickoff_at"`
	DecisionAt                  time.Time               `json:"decision_at"`
	TeamSide                    string                  `json:"team_side"`
	Under35Prob                 *float64                `json:"under_3_5_prob,omitempty"`
	Under45Prob                 *float64                `json:"under_4_5_prob,omitempty"`
	ProbDelta                   *float64                `json:"prob_delta,omitempty"`
	Under35Odds                 *float64                `json:"under_3_5_odds,omitempty"`
	Under45Odds                 *float64                `json:"under_4_5_odds,omitempty"`
	Under35OverOdds             *float64                `json:"under_3_5_over_odds,omitempty"`
	Under45OverOdds             *float64                `json:"under_4_5_over_odds,omitempty"`
	Under35StaleRejected        bool                    `json:"under_3_5_stale_rejected,omitempty"`
	Under45StaleRejected        bool                    `json:"under_4_5_stale_rejected,omitempty"`
	OddsProvider                string                  `json:"odds_provider,omitempty"`
	OddsObservedAt              *time.Time              `json:"odds_observed_at,omitempty"`
	MinutesToKickoff            float64                 `json:"minutes_to_kickoff"`
	ModelID                     string                  `json:"model_id,omitempty"`
	ModelVersion                string                  `json:"model_version,omitempty"`
	ForecastID                  string                  `json:"forecast_id,omitempty"`
	Under35Eligible             bool                    `json:"under_3_5_eligible"`
	Under45Eligible             bool                    `json:"under_4_5_eligible"`
	Under35Alignment            *ShadowAlignmentMetrics `json:"under_3_5_alignment,omitempty"`
	Under45Alignment            *ShadowAlignmentMetrics `json:"under_4_5_alignment,omitempty"`
	SameFixturePairRelationship string                  `json:"same_fixture_pair_relationship,omitempty"`
	CompatibleMarkets           []string                `json:"compatible_markets,omitempty"`
	StrategyDecisions           map[string]string       `json:"strategy_decisions"`
	HomeScore                   *int                    `json:"home_score,omitempty"`
	AwayScore                   *int                    `json:"away_score,omitempty"`
	Under35Outcome              string                  `json:"under_3_5_outcome"`
	Under45Outcome              string                  `json:"under_4_5_outcome"`
}

type shadowSelectionKey struct {
	marketID     string
	selectionKey string
}

type shadowGridProfile struct {
	supported bool
	family    string
	mask      [shadowGridSize][shadowGridSize]float64
	mass      float64
}

var shadowRefWeights = buildShadowRefWeights()

func buildShadowRefWeights() [shadowGridSize][shadowGridSize]float64 {
	var probs [shadowGridSize]float64
	fact := 1.0
	expNeg := math.Exp(-shadowNeutralPoissonLambda)
	for k := 0; k < shadowGridSize; k++ {
		if k > 0 {
			fact *= float64(k)
		}
		probs[k] = expNeg * math.Pow(shadowNeutralPoissonLambda, float64(k)) / fact
	}
	var w [shadowGridSize][shadowGridSize]float64
	total := 0.0
	for h := 0; h < shadowGridSize; h++ {
		for a := 0; a < shadowGridSize; a++ {
			w[h][a] = probs[h] * probs[a]
			total += w[h][a]
		}
	}
	for h := 0; h < shadowGridSize; h++ {
		for a := 0; a < shadowGridSize; a++ {
			w[h][a] /= total
		}
	}
	return w
}

// EvaluateTeamGoalsShadowDay runs a read-only shadow comparison of HOME/AWAY Under 3.5 vs Under 4.5
// for all actionable fixtures in input without altering production recommendations.
func EvaluateTeamGoalsShadowDay(
	input RecommendedDayInput,
	snapshot oddsrelay.DayOddsSnapshot,
	providerErr error,
	decisionAt time.Time,
	maxStaleness time.Duration,
) []TeamGoalsShadowObservation {
	if maxStaleness <= 0 {
		maxStaleness = 6 * time.Hour
	}
	decisionUTC := decisionAt.UTC()
	var eventIndex *oddsEventIndex
	if providerErr == nil && len(snapshot.Events) > 0 {
		eventIndex = newOddsEventIndex(snapshot.Events)
	}

	observations := make([]TeamGoalsShadowObservation, 0, len(input.Fixtures)*2)
	for _, item := range input.Fixtures {
		if !isActionableFixtureStatus(item.Fixture.Status) {
			continue
		}
		deduped := deduplicateShadowCandidates(item.Markets)
		priceIndex := resolveShadowPriceIndex(item, eventIndex, decisionUTC, maxStaleness)
		for _, side := range []string{"HOME", "AWAY"} {
			obs := evaluateTeamSideShadow(item, side, deduped, priceIndex, decisionUTC)
			if obs != nil {
				observations = append(observations, *obs)
			}
		}
	}
	return observations
}

func resolveShadowPriceIndex(
	item RecommendedFixtureInput,
	eventIndex *oddsEventIndex,
	decisionUTC time.Time,
	maxStaleness time.Duration,
) map[string]matchedOutcomePrice {
	if eventIndex == nil {
		return nil
	}
	ev, ambiguous := matchOddsRelayEvent(item, eventIndex)
	if ambiguous || ev == nil {
		return nil
	}
	return indexEventMarketPrices(*ev, decisionUTC, maxStaleness)
}

func deduplicateShadowCandidates(entries []QualifyingMarketEntry) map[shadowSelectionKey]QualifyingMarketEntry {
	out := make(map[shadowSelectionKey]QualifyingMarketEntry, len(entries))
	for _, e := range entries {
		if !validProbability(e.Probability) {
			continue
		}
		k := shadowSelectionKey{
			marketID:     strings.ToUpper(strings.TrimSpace(e.MarketID)),
			selectionKey: strings.ToUpper(strings.TrimSpace(e.SelectionKey)),
		}
		if k.marketID == "" || k.selectionKey == "" {
			continue
		}
		prev, exists := out[k]
		if !exists || e.Probability > prev.Probability {
			out[k] = e
		}
	}
	return out
}

func evaluateTeamSideShadow(
	item RecommendedFixtureInput,
	side string,
	deduped map[shadowSelectionKey]QualifyingMarketEntry,
	priceIndex map[string]matchedOutcomePrice,
	decisionUTC time.Time,
) *TeamGoalsShadowObservation {
	u35Key := shadowSelectionKey{marketID: "TEAM_GOALS", selectionKey: side + "_UNDER_3_5"}
	u45Key := shadowSelectionKey{marketID: "TEAM_GOALS", selectionKey: side + "_UNDER_4_5"}
	u35Entry, hasU35 := deduped[u35Key]
	u45Entry, hasU45 := deduped[u45Key]
	if !hasU35 && !hasU45 {
		return nil
	}

	obs := &TeamGoalsShadowObservation{
		FixtureID:        item.Fixture.ID,
		Competition:      item.Competition.Name,
		HomeTeam:         item.Fixture.Home.Name,
		AwayTeam:         item.Fixture.Away.Name,
		KickoffAt:        item.Fixture.KickoffAt.UTC(),
		DecisionAt:       decisionUTC,
		TeamSide:         side,
		MinutesToKickoff: math.Round(item.Fixture.KickoffAt.UTC().Sub(decisionUTC).Minutes()*100) / 100,
		HomeScore:        item.Fixture.HomeScore,
		AwayScore:        item.Fixture.AwayScore,
		Under35Outcome:   settleShadowTeamGoal(item.Fixture, u35Key.selectionKey),
		Under45Outcome:   settleShadowTeamGoal(item.Fixture, u45Key.selectionKey),
	}

	assignShadowModelMetadata(obs, u35Entry, hasU35, u45Entry, hasU45)
	assignShadowProbabilities(obs, u35Entry, hasU35, u45Entry, hasU45)
	assignShadowOdds(obs, side, priceIndex)
	assignShadowAlignmentAndStrategies(obs, side, deduped, u35Entry, hasU35, u45Entry, hasU45)
	return obs
}

func settleShadowTeamGoal(fx Fixture, selKey string) string {
	if fx.HomeScore == nil || fx.AwayScore == nil {
		return HighProbOutcomePending
	}
	return settleQualifyingSelection("TEAM_GOALS", selKey, *fx.HomeScore, *fx.AwayScore)
}

func assignShadowModelMetadata(
	obs *TeamGoalsShadowObservation,
	u35 QualifyingMarketEntry,
	hasU35 bool,
	u45 QualifyingMarketEntry,
	hasU45 bool,
) {
	ref := u45
	if hasU35 {
		ref = u35
	}
	obs.ModelID = ref.ModelID
	obs.ModelVersion = ref.ModelVersion
	obs.ForecastID = ref.ForecastID
	if !hasU35 && hasU45 {
		obs.ModelID = u45.ModelID
		obs.ModelVersion = u45.ModelVersion
		obs.ForecastID = u45.ForecastID
	}
}

func assignShadowProbabilities(
	obs *TeamGoalsShadowObservation,
	u35 QualifyingMarketEntry,
	hasU35 bool,
	u45 QualifyingMarketEntry,
	hasU45 bool,
) {
	if hasU35 {
		p := u35.Probability
		obs.Under35Prob = &p
	}
	if hasU45 {
		p := u45.Probability
		obs.Under45Prob = &p
	}
	if hasU35 && hasU45 {
		delta := math.Round((u45.Probability-u35.Probability)*1e6) / 1e6
		obs.ProbDelta = &delta
	}
}

func assignShadowOdds(
	obs *TeamGoalsShadowObservation,
	side string,
	priceIndex map[string]matchedOutcomePrice,
) {
	if len(priceIndex) == 0 {
		return
	}
	u35Odds, u35Obs, u35Stale := lookupShadowOdds(priceIndex, "TEAM_GOALS|"+side+"_UNDER_3_5")
	u45Odds, u45Obs, u45Stale := lookupShadowOdds(priceIndex, "TEAM_GOALS|"+side+"_UNDER_4_5")
	u35Over, _, _ := lookupShadowOdds(priceIndex, "TEAM_GOALS|"+side+"_OVER_3_5")
	u45Over, _, _ := lookupShadowOdds(priceIndex, "TEAM_GOALS|"+side+"_OVER_4_5")

	obs.Under35Odds = u35Odds
	obs.Under45Odds = u45Odds
	obs.Under35OverOdds = u35Over
	obs.Under45OverOdds = u45Over
	obs.Under35StaleRejected = u35Stale
	obs.Under45StaleRejected = u45Stale

	if u35Odds != nil || u45Odds != nil {
		obs.OddsProvider = oddsrelay.DefaultBookmaker
		if u35Obs != nil {
			obs.OddsObservedAt = u35Obs
		} else {
			obs.OddsObservedAt = u45Obs
		}
	}
}

func lookupShadowOdds(priceIndex map[string]matchedOutcomePrice, key string) (*float64, *time.Time, bool) {
	p, ok := priceIndex[key]
	if !ok {
		return nil, nil, false
	}
	if p.Stale {
		return nil, nil, true
	}
	if !oddsrelay.IsValidDecimalOdds(p.DecimalOdds) {
		return nil, nil, false
	}
	val := p.DecimalOdds
	ts := p.UpdatedAt.UTC()
	return &val, &ts, false
}

func assignShadowAlignmentAndStrategies(
	obs *TeamGoalsShadowObservation,
	side string,
	deduped map[shadowSelectionKey]QualifyingMarketEntry,
	u35 QualifyingMarketEntry,
	hasU35 bool,
	u45 QualifyingMarketEntry,
	hasU45 bool,
) {
	if hasU35 {
		al := computeShadowAlignment(shadowSelectionKey{marketID: "TEAM_GOALS", selectionKey: side + "_UNDER_3_5"}, deduped)
		obs.Under35Alignment = &al
		obs.Under35Eligible = u35.Probability >= u35.ThresholdPct/100.0 && al.Eligible
		obs.CompatibleMarkets = listShadowCompatibleMarkets(side+"_UNDER_3_5", deduped)
	}
	if hasU45 {
		al := computeShadowAlignment(shadowSelectionKey{marketID: "TEAM_GOALS", selectionKey: side + "_UNDER_4_5"}, deduped)
		obs.Under45Alignment = &al
		obs.Under45Eligible = u45.Probability >= u45.ThresholdPct/100.0 && al.Eligible
	}
	obs.SameFixturePairRelationship = classifyShadowPairRelationship(
		"TEAM_GOALS", "HOME_UNDER_3_5",
		"TEAM_GOALS", "AWAY_UNDER_3_5",
	)
	obs.StrategyDecisions = evaluateShadowStrategies(obs, u35, hasU35, u45, hasU45)
}

func evaluateShadowStrategies(
	obs *TeamGoalsShadowObservation,
	u35 QualifyingMarketEntry,
	hasU35 bool,
	u45 QualifyingMarketEntry,
	hasU45 bool,
) map[string]string {
	decisions := map[string]string{
		"A_EXISTING_U45":               "ABSTAIN",
		"B_STRICT_U35":                 "ABSTAIN",
		"C_HOME_AWAY_U35_INDEPENDENT":  "ABSTAIN",
		"D_ADAPTIVE_THRESHOLD":         "ABSTAIN",
		"E_PROB_VALUE_BALANCE":         "ABSTAIN",
	}
	if hasU45 && obs.Under45Eligible {
		decisions["A_EXISTING_U45"] = "UNDER_4_5"
	}
	if hasU35 && obs.Under35Eligible {
		decisions["B_STRICT_U35"] = "UNDER_3_5"
		if u35.Probability >= shadowMinProbForU35Strict {
			decisions["C_HOME_AWAY_U35_INDEPENDENT"] = "UNDER_3_5"
		}
	}
	decisions["D_ADAPTIVE_THRESHOLD"] = evaluateAdaptiveDecision(obs, u35, hasU35, u45, hasU45)
	decisions["E_PROB_VALUE_BALANCE"] = evaluateValueBalanceDecision(obs, u35, hasU35, u45, hasU45)
	return decisions
}

func evaluateAdaptiveDecision(
	obs *TeamGoalsShadowObservation,
	u35 QualifyingMarketEntry,
	hasU35 bool,
	u45 QualifyingMarketEntry,
	hasU45 bool,
) string {
	if hasU35 && obs.Under35Eligible && u35.Probability >= shadowMinProbForAdaptiveU35 {
		if obs.Under35Odds == nil || (u35.Probability*(*obs.Under35Odds)-1.0) >= -0.02 {
			return "UNDER_3_5"
		}
	}
	if hasU45 && obs.Under45Eligible && u45.Probability >= shadowMinProbForAdaptiveU45 {
		if obs.Under45Odds != nil && *obs.Under45Odds >= 1.02 && (u45.Probability*(*obs.Under45Odds)-1.0) >= -0.02 {
			return "UNDER_4_5"
		}
		if obs.Under45Odds == nil {
			return "UNDER_4_5"
		}
	}
	return "ABSTAIN"
}

func evaluateValueBalanceDecision(
	obs *TeamGoalsShadowObservation,
	u35 QualifyingMarketEntry,
	hasU35 bool,
	u45 QualifyingMarketEntry,
	hasU45 bool,
) string {
	bestChoice := "ABSTAIN"
	bestScore := 0.0
	if hasU35 && obs.Under35Eligible && obs.Under35Odds != nil && u35.Probability >= shadowMinProbForU35Strict {
		ev := u35.Probability*(*obs.Under35Odds) - 1.0
		if ev > 0 {
			score := ev * u35.Probability
			if score > bestScore {
				bestScore = score
				bestChoice = "UNDER_3_5"
			}
		}
	}
	if hasU45 && obs.Under45Eligible && obs.Under45Odds != nil && u45.Probability >= shadowMinProbForU35Strict {
		ev := u45.Probability*(*obs.Under45Odds) - 1.0
		if ev > 0 {
			score := ev * u45.Probability
			if score > bestScore {
				bestChoice = "UNDER_4_5"
			}
		}
	}
	return bestChoice
}

func computeShadowAlignment(
	target shadowSelectionKey,
	deduped map[shadowSelectionKey]QualifyingMarketEntry,
) ShadowAlignmentMetrics {
	tp := buildShadowGridProfile(target.marketID, target.selectionKey)
	if !tp.supported {
		return ShadowAlignmentMetrics{Eligible: true}
	}
	compatSum, compatCount := 0.0, 0
	contraLoad, directContra := 0.0, 0
	supportingFamilies := make(map[string]struct{})

	for k, e := range deduped {
		if k == target {
			continue
		}
		op := buildShadowGridProfile(k.marketID, k.selectionKey)
		if !op.supported {
			continue
		}
		rel := classifyShadowProfiles(tp, op)
		w := 1.0
		if op.family == tp.family {
			w = 0.35
		}
		if rel == "REINFORCING" || rel == "COMPATIBLE" {
			compatSum += w * e.Probability
			compatCount++
			if op.family != tp.family {
				supportingFamilies[op.family] = struct{}{}
			}
		} else if rel == "DIRECT_CONTRADICTION" && e.Probability >= 0.55 {
			directContra++
			if e.Probability > contraLoad {
				contraLoad = e.Probability
			}
		}
	}

	compatScore := math.Min(1.0, compatSum/3.0)
	consensusScore := math.Min(1.0, float64(len(supportingFamilies))/3.0)
	finalScore := math.Max(0.0, 0.55*compatScore+0.45*consensusScore-0.65*contraLoad)
	eligible := contraLoad <= shadowMaxContradictionLoad && finalScore >= shadowMinAlignmentScore
	if compatCount == 0 && directContra == 0 {
		finalScore = 0.50
		eligible = true
	}
	return ShadowAlignmentMetrics{
		MarketCompatibilityScore:   math.Round(compatScore*10000) / 10000,
		IndependentConsensusScore:  math.Round(consensusScore*10000) / 10000,
		ContradictionStrengthScore: math.Round(contraLoad*10000) / 10000,
		FinalAlignmentScore:        math.Round(finalScore*10000) / 10000,
		CompatibleCount:            compatCount,
		DirectContradictionCount:   directContra,
		ComparableOutcomeCount:     compatCount + directContra,
		Eligible:                   eligible,
	}
}

func listShadowCompatibleMarkets(
	selKey string,
	deduped map[shadowSelectionKey]QualifyingMarketEntry,
) []string {
	tp := buildShadowGridProfile("TEAM_GOALS", selKey)
	if !tp.supported {
		return nil
	}
	var out []string
	for k := range deduped {
		if k.marketID == "TEAM_GOALS" && k.selectionKey == selKey {
			continue
		}
		op := buildShadowGridProfile(k.marketID, k.selectionKey)
		if !op.supported {
			continue
		}
		rel := classifyShadowProfiles(tp, op)
		if rel == "REINFORCING" || rel == "COMPATIBLE" {
			out = append(out, k.marketID+":"+k.selectionKey+"("+rel+")")
		}
	}
	sort.Strings(out)
	return out
}

func buildShadowGridProfile(marketID, selectionKey string) shadowGridProfile {
	var mask [shadowGridSize][shadowGridSize]float64
	mass := 0.0
	anyWin := false
	allWin := true
	for h := 0; h < shadowGridSize; h++ {
		for a := 0; a < shadowGridSize; a++ {
			outcome := settleQualifyingSelection(marketID, selectionKey, h, a)
			if outcome == HighProbOutcomePending {
				return shadowGridProfile{}
			}
			if outcome == HighProbOutcomeWon {
				mask[h][a] = 1.0
				anyWin = true
				mass += shadowRefWeights[h][a]
			} else {
				allWin = false
			}
		}
	}
	if !anyWin || allWin || mass <= 0 {
		return shadowGridProfile{}
	}
	return shadowGridProfile{
		supported: true,
		family:    shadowMarketFamily(marketID, selectionKey),
		mask:      mask,
		mass:      mass,
	}
}

func shadowMarketFamily(marketID, selectionKey string) string {
	switch {
	case strings.HasPrefix(marketID, "TOTAL_GOALS_"), marketID == "EXACT_TOTAL_GOALS", marketID == "GOAL_RANGE":
		return "TOTAL_GOALS"
	case marketID == "BTTS", marketID == "SCORING_TEAMS":
		return "BTTS"
	case marketID == "TEAM_GOALS", marketID == "TEAM_EXACT_GOALS", marketID == "TEAM_GOAL_RANGE", marketID == "TEAM_TO_SCORE":
		if strings.HasPrefix(selectionKey, "HOME_") {
			return "HOME_TEAM_GOALS"
		}
		if strings.HasPrefix(selectionKey, "AWAY_") {
			return "AWAY_TEAM_GOALS"
		}
		return "TEAM_GOALS"
	case marketID == "RESULT_1X2", marketID == "DOUBLE_CHANCE", marketID == "DRAW_NO_BET":
		return "MATCH_RESULT"
	case marketID == "ASIAN_GOAL_HANDICAP", marketID == "EUROPEAN_GOAL_HANDICAP":
		return "HANDICAP"
	default:
		return marketID
	}
}

func classifyShadowPairRelationship(aMarket, aSel, bMarket, bSel string) string {
	pa := buildShadowGridProfile(aMarket, aSel)
	pb := buildShadowGridProfile(bMarket, bSel)
	return classifyShadowProfiles(pa, pb)
}

func classifyShadowProfiles(pa, pb shadowGridProfile) string {
	if !pa.supported || !pb.supported {
		return "UNRELATED"
	}
	shared := 0.0
	for h := 0; h < shadowGridSize; h++ {
		for a := 0; a < shadowGridSize; a++ {
			if pa.mask[h][a] > 0 && pb.mask[h][a] > 0 {
				shared += shadowRefWeights[h][a]
			}
		}
	}
	if shared <= 0 {
		return "DIRECT_CONTRADICTION"
	}
	lift := shared / (pa.mass * pb.mass)
	ochiai := shared / math.Sqrt(pa.mass*pb.mass)
	if lift >= 1.05 || ochiai >= 0.70 {
		return "REINFORCING"
	}
	if lift >= 0.85 {
		return "COMPATIBLE"
	}
	return "NARROW_COMPATIBILITY"
}

// AppendTeamGoalsShadowObservations persists decision-time shadow observations to JSONL
// without overwriting existing (fixture_id, team_side) records and recovering safely from
// any truncated trailing line left by an interrupted previous write.
func AppendTeamGoalsShadowObservations(path string, observations []TeamGoalsShadowObservation) (int, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return 0, err
	}
	existingLines, seen, err := readValidShadowLines(path)
	if err != nil {
		return 0, err
	}

	added := 0
	for _, obs := range observations {
		key := obs.FixtureID + "|" + obs.TeamSide
		if seen[key] {
			continue
		}
		raw, err := json.Marshal(obs)
		if err != nil {
			return added, err
		}
		existingLines = append(existingLines, string(raw))
		seen[key] = true
		added++
	}

	if added == 0 && len(existingLines) == 0 {
		return 0, nil
	}
	return added, writeShadowLinesAtomic(path, existingLines)
}

func readValidShadowLines(path string) ([]string, map[string]bool, error) {
	seen := make(map[string]bool)
	f, err := os.Open(path)
	if os.IsNotExist(err) {
		return nil, seen, nil
	}
	if err != nil {
		return nil, nil, err
	}
	defer f.Close()

	var lines []string
	scanner := bufio.NewScanner(f)
	scanner.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" {
			continue
		}
		var obs TeamGoalsShadowObservation
		if err := json.Unmarshal([]byte(line), &obs); err != nil || obs.FixtureID == "" || obs.TeamSide == "" {
			// Skip incomplete/corrupted line from an interrupted write.
			continue
		}
		key := obs.FixtureID + "|" + obs.TeamSide
		if !seen[key] {
			seen[key] = true
			lines = append(lines, line)
		}
	}
	return lines, seen, scanner.Err()
}

func writeShadowLinesAtomic(path string, lines []string) error {
	tmpFile, err := os.CreateTemp(filepath.Dir(path), ".shadow-*.jsonl")
	if err != nil {
		return err
	}
	tmpPath := tmpFile.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpPath)
		}
	}()

	content := strings.Join(lines, "\n") + "\n"
	if _, err := tmpFile.WriteString(content); err != nil {
		_ = tmpFile.Close()
		return err
	}
	if err := tmpFile.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmpPath, path); err != nil {
		return err
	}
	cleanup = false
	return nil
}
