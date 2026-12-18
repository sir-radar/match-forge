package app

import (
	"math"
	"sort"
	"strings"
)

// OutcomeRelationship classifies how two outcomes on the same canonical fixture relate
// based on their underlying regulation-90 settlement conditions.
type OutcomeRelationship string

const (
	RelationshipReinforcing         OutcomeRelationship = "REINFORCING"
	RelationshipCompatible          OutcomeRelationship = "COMPATIBLE"
	RelationshipNarrowCompatibility OutcomeRelationship = "NARROW_COMPATIBILITY"
	RelationshipDirectContradiction OutcomeRelationship = "DIRECT_CONTRADICTION"
	RelationshipUnrelated           OutcomeRelationship = "UNRELATED"
)

const (
	scoreGridMaxGoals           = 8
	scoreGridSize               = scoreGridMaxGoals + 1
	neutralTeamPoissonLambda    = 1.35
	sameFamilyCompatibilityW    = 0.35
	otherFamilyCompatibilityW   = 1.0
	directContradictionMinProb  = 0.55
	maxAllowedContradictionLoad = 0.45
	minFinalAlignmentScore      = 0.30
)

// PairRelationship captures the semantic relationship and overlap metrics between two outcomes.
type PairRelationship struct {
	Relationship  OutcomeRelationship `json:"relationship"`
	OverlapRatio  float64             `json:"overlap_ratio"`
	Lift          float64             `json:"lift"`
	SharedWinMass float64             `json:"shared_win_mass"`
}

// AlignmentScores holds the three separate alignment dimensions and the combined
// eligibility decision for one candidate outcome on a canonical fixture.
type AlignmentScores struct {
	MarketCompatibilityScore   float64 `json:"market_compatibility_score"`
	IndependentConsensusScore  float64 `json:"independent_consensus_score"`
	ContradictionStrengthScore float64 `json:"contradiction_strength_score"`
	FinalAlignmentScore        float64 `json:"final_alignment_score"`
	CompatibleCount            int     `json:"compatible_count"`
	ReinforcingCount           int     `json:"reinforcing_count"`
	NarrowConflictCount        int     `json:"narrow_conflict_count"`
	DirectContradictionCount   int     `json:"direct_contradiction_count"`
	SupportingFamilyCount      int     `json:"supporting_family_count"`
	ContradictingFamilyCount   int     `json:"contradicting_family_count"`
	ComparableOutcomeCount     int     `json:"comparable_outcome_count"`
	MarketDiversityCount       int     `json:"market_diversity_count"`
	IndependentSourceCount     int     `json:"independent_source_count"`
	UnknownProvenanceCount     int     `json:"unknown_provenance_count"`
	SingleSourceDominated      bool    `json:"single_source_dominated"`
	Eligible                   bool    `json:"eligible"`
	RejectionReason            string  `json:"rejection_reason,omitempty"`
}

type alignmentSelectionKey struct {
	marketID     string
	selectionKey string
}

type semanticProfile struct {
	supported bool
	family    string
	winMask   [scoreGridSize][scoreGridSize]float64
	winMass   float64
}

type evidenceOutcome struct {
	key        alignmentSelectionKey
	prob       float64
	profile    semanticProfile
	provenance PredictionProvenance
}

type familyAggregation struct {
	compatWeightedSum float64
	compatCount       int
	bestSupportSignal float64
	bestDirectContra  float64
	bestNarrowContra  float64
	hasDirectContra   bool
}

var referenceScoreWeights = buildReferenceScoreWeights()

func buildReferenceScoreWeights() [scoreGridSize][scoreGridSize]float64 {
	var probs [scoreGridSize]float64
	fact := 1.0
	expNeg := math.Exp(-neutralTeamPoissonLambda)
	for k := 0; k < scoreGridSize; k++ {
		if k > 0 {
			fact *= float64(k)
		}
		probs[k] = expNeg * math.Pow(neutralTeamPoissonLambda, float64(k)) / fact
	}

	var weights [scoreGridSize][scoreGridSize]float64
	total := 0.0
	for h := 0; h < scoreGridSize; h++ {
		for a := 0; a < scoreGridSize; a++ {
			w := probs[h] * probs[a]
			weights[h][a] = w
			total += w
		}
	}
	for h := 0; h < scoreGridSize; h++ {
		for a := 0; a < scoreGridSize; a++ {
			weights[h][a] /= total
		}
	}
	return weights
}

func buildSemanticProfile(marketID, selectionKey string) semanticProfile {
	normMarket := strings.ToUpper(strings.TrimSpace(marketID))
	normKey := strings.ToUpper(strings.TrimSpace(selectionKey))
	if normMarket == "" || normKey == "" {
		return semanticProfile{}
	}
	mask, winMass, ok := populateScoreMask(normMarket, normKey)
	if !ok || winMass <= 0 {
		return semanticProfile{}
	}
	return semanticProfile{
		supported: true,
		family:    alignmentMarketFamily(normMarket, normKey),
		winMask:   mask,
		winMass:   winMass,
	}
}

func populateScoreMask(
	marketID, selectionKey string,
) ([scoreGridSize][scoreGridSize]float64, float64, bool) {
	var mask [scoreGridSize][scoreGridSize]float64
	winMass := 0.0
	anyWin := false
	allFullWin := true
	for h := 0; h < scoreGridSize; h++ {
		for a := 0; a < scoreGridSize; a++ {
			val, ok := evalGridWinWeight(marketID, selectionKey, h, a)
			if !ok {
				return mask, 0, false
			}
			mask[h][a] = val
			if val > 0 {
				anyWin = true
				winMass += referenceScoreWeights[h][a] * val
			}
			if val < 1.0 {
				allFullWin = false
			}
		}
	}
	return mask, winMass, anyWin && !allFullWin
}

func evalGridWinWeight(marketID, selectionKey string, home, away int) (float64, bool) {
	if strings.HasPrefix(marketID, "TOTAL_GOALS_") {
		return evalTotalGoalsGridWeight(marketID, selectionKey, home+away)
	}
	if marketID == "ASIAN_GOAL_HANDICAP" {
		return evalAsianHandicapGridWeight(selectionKey, home, away)
	}
	outcome := settleQualifyingSelection(marketID, selectionKey, home, away)
	switch outcome {
	case HighProbOutcomeWon:
		return 1.0, true
	case HighProbOutcomeLost, HighProbOutcomeVoid:
		return 0.0, true
	default:
		return 0.0, false
	}
}

func evalTotalGoalsGridWeight(marketID, selectionKey string, total int) (float64, bool) {
	line, ok := parseLineSuffix(strings.TrimPrefix(marketID, "TOTAL_GOALS_"))
	if !ok || line <= 0 {
		return 0.0, false
	}
	var margin float64
	switch selectionKey {
	case "OVER":
		margin = float64(total) - line
	case "UNDER":
		margin = line - float64(total)
	default:
		return 0.0, false
	}
	return asianMarginWeight(margin), true
}

func evalAsianHandicapGridWeight(selectionKey string, home, away int) (float64, bool) {
	parts := strings.SplitN(selectionKey, "_", 2)
	if len(parts) != 2 {
		return 0.0, false
	}
	homeHcap, ok := parseLineSuffix(parts[1])
	if !ok {
		return 0.0, false
	}
	var margin float64
	switch parts[0] {
	case "HOME":
		margin = float64(home-away) + homeHcap
	case "AWAY":
		margin = float64(away-home) - homeHcap
	default:
		return 0.0, false
	}
	return asianMarginWeight(margin), true
}

func asianMarginWeight(margin float64) float64 {
	switch {
	case margin >= 0.5-1e-9:
		return 1.0
	case margin >= 0.25-1e-9:
		return 0.5
	default:
		return 0.0
	}
}

func alignmentMarketFamily(marketID, selectionKey string) string {
	switch {
	case strings.HasPrefix(marketID, "TOTAL_GOALS_"),
		marketID == "EXACT_TOTAL_GOALS",
		marketID == "EXCLUDED_TOTAL_GOALS",
		marketID == "GOAL_RANGE",
		marketID == "ODD_EVEN_GOALS":
		return "TOTAL_GOALS"
	case marketID == "EXCLUDED_HOME_GOALS":
		return "HOME_TEAM_GOALS"
	case marketID == "EXCLUDED_AWAY_GOALS":
		return "AWAY_TEAM_GOALS"
	case marketID == "RESULT_1X2",
		marketID == "DOUBLE_CHANCE",
		marketID == "DRAW_NO_BET",
		marketID == "HOME_NO_BET",
		marketID == "AWAY_NO_BET",
		marketID == "WINNING_MARGIN":
		return "MATCH_RESULT"
	case marketID == "ASIAN_GOAL_HANDICAP",
		marketID == "EUROPEAN_GOAL_HANDICAP":
		return "HANDICAP"
	case marketID == "BTTS",
		marketID == "SCORING_TEAMS":
		return "BTTS"
	case marketID == "TEAM_GOALS",
		marketID == "TEAM_EXACT_GOALS",
		marketID == "TEAM_GOAL_RANGE",
		marketID == "TEAM_TO_SCORE":
		return teamGoalFamily(selectionKey, marketID)
	case marketID == "CLEAN_SHEET":
		return cleanSheetFamily(selectionKey)
	case isCombinedMarketID(marketID):
		return "COMBINED"
	default:
		return marketID
	}
}

func teamGoalFamily(selectionKey, fallback string) string {
	if strings.HasPrefix(selectionKey, "HOME_") {
		return "HOME_TEAM_GOALS"
	}
	if strings.HasPrefix(selectionKey, "AWAY_") {
		return "AWAY_TEAM_GOALS"
	}
	return fallback
}

func cleanSheetFamily(selectionKey string) string {
	if strings.HasPrefix(selectionKey, "HOME") {
		return "AWAY_TEAM_GOALS"
	}
	if strings.HasPrefix(selectionKey, "AWAY") {
		return "HOME_TEAM_GOALS"
	}
	return "CLEAN_SHEET"
}

func isCombinedMarketID(marketID string) bool {
	switch marketID {
	case "RESULT_GOALS", "DOUBLE_CHANCE_GOALS", "GOALS_BTTS",
		"RESULT_BTTS", "DOUBLE_CHANCE_BTTS", "RESULT_OR_GOALS", "RESULT_OR_BTTS":
		return true
	default:
		return false
	}
}

// ClassifyOutcomeRelationship evaluates the semantic relationship between two outcomes
// belonging to the same canonical fixture.
func ClassifyOutcomeRelationship(aMarketID, aSelKey, bMarketID, bSelKey string) PairRelationship {
	pa := buildSemanticProfile(aMarketID, aSelKey)
	pb := buildSemanticProfile(bMarketID, bSelKey)
	return classifyProfiles(pa, pb)
}

func classifyProfiles(pa, pb semanticProfile) PairRelationship {
	if !pa.supported || !pb.supported {
		return PairRelationship{Relationship: RelationshipUnrelated}
	}

	sharedMass, strictOverlap, aSubsetB, bSubsetA := compareWinMasks(pa.winMask, pb.winMask)
	if !strictOverlap || sharedMass <= 0 {
		return PairRelationship{Relationship: RelationshipDirectContradiction}
	}

	condMax := math.Max(sharedMass/pa.winMass, sharedMass/pb.winMass)
	ochiai := sharedMass / math.Sqrt(pa.winMass*pb.winMass)
	lift := sharedMass / (pa.winMass * pb.winMass)

	return PairRelationship{
		Relationship:  resolveOverlapRelationship(aSubsetB || bSubsetA, lift, ochiai, condMax),
		OverlapRatio:  round4(ochiai),
		Lift:          round4(lift),
		SharedWinMass: round4(sharedMass),
	}
}

func resolveOverlapRelationship(hasSubset bool, lift, ochiai, condMax float64) OutcomeRelationship {
	switch {
	case hasSubset || (lift >= 1.15 && ochiai >= 0.45):
		return RelationshipReinforcing
	case lift < 0.72 || condMax < 0.35:
		return RelationshipNarrowCompatibility
	default:
		return RelationshipCompatible
	}
}

func compareWinMasks(
	a, b [scoreGridSize][scoreGridSize]float64,
) (sharedMass float64, strictOverlap, aSubsetB, bSubsetA bool) {
	aSubsetB = true
	bSubsetA = true
	for h := 0; h < scoreGridSize; h++ {
		for col := 0; col < scoreGridSize; col++ {
			va, vb := a[h][col], b[h][col]
			if va > 0 && vb > 0 {
				strictOverlap = true
				sharedMass += referenceScoreWeights[h][col] * math.Min(va, vb)
			}
			if va > 0 && vb == 0 {
				aSubsetB = false
			}
			if vb > 0 && va == 0 {
				bSubsetA = false
			}
		}
	}
	return sharedMass, strictOverlap, aSubsetB, bSubsetA
}

// EvaluateFixtureAlignment scores every deduplicated, valid qualifying outcome for one
// canonical fixture across all three alignment dimensions and determines eligibility.
func EvaluateFixtureAlignment(entries []QualifyingMarketEntry) map[alignmentSelectionKey]AlignmentScores {
	evidence := sanitizeFixtureEvidence(entries)
	provSummary := SummarizeCandidateProvenance(entries)
	result := make(map[alignmentSelectionKey]AlignmentScores, len(evidence))
	for i := range evidence {
		result[evidence[i].key] = scoreCandidateAlignment(i, evidence, provSummary)
	}
	return result
}

func sanitizeFixtureEvidence(entries []QualifyingMarketEntry) []evidenceOutcome {
	bestByKey := make(map[alignmentSelectionKey]evidenceOutcome, len(entries))
	for _, entry := range entries {
		if !isEligibleEvidenceEntry(entry) {
			continue
		}
		k := alignmentSelectionKey{
			marketID:     strings.ToUpper(strings.TrimSpace(entry.MarketID)),
			selectionKey: strings.ToUpper(strings.TrimSpace(entry.SelectionKey)),
		}
		prev, exists := bestByKey[k]
		if !exists || entry.Probability > prev.prob {
			bestByKey[k] = evidenceOutcome{
				key:        k,
				prob:       entry.Probability,
				profile:    buildSemanticProfile(k.marketID, k.selectionKey),
				provenance: BuildPredictionProvenance(entry.ModelID, entry.ModelVersion, entry.ForecastID),
			}
		}
	}

	out := make([]evidenceOutcome, 0, len(bestByKey))
	for _, ev := range bestByKey {
		out = append(out, ev)
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].key.marketID != out[j].key.marketID {
			return out[i].key.marketID < out[j].key.marketID
		}
		return out[i].key.selectionKey < out[j].key.selectionKey
	})
	return out
}

func isEligibleEvidenceEntry(entry QualifyingMarketEntry) bool {
	if strings.TrimSpace(entry.MarketID) == "" || strings.TrimSpace(entry.SelectionKey) == "" {
		return false
	}
	if !validProbability(entry.Probability) || entry.Probability <= 0 {
		return false
	}
	if entry.Outcome != nil && *entry.Outcome == HighProbOutcomeVoid {
		return false
	}
	if strings.EqualFold(strings.TrimSpace(entry.Freshness), "STALE") {
		return false
	}
	return true
}

func scoreCandidateAlignment(idx int, evidence []evidenceOutcome, provSummary ProvenanceSummary) AlignmentScores {
	cand := evidence[idx]
	families := make(map[string]*familyAggregation)
	independentSources := make(map[string]float64)
	scores := AlignmentScores{
		MarketDiversityCount:   provSummary.MarketDiversityCount,
		IndependentSourceCount: provSummary.IndependentSourceCount,
		UnknownProvenanceCount: provSummary.UnknownProvenanceCount,
		SingleSourceDominated:  provSummary.SingleSourceDominated,
		Eligible:               true,
	}
	maxDirectProb := 0.0

	for j, peer := range evidence {
		if j == idx {
			continue
		}
		rel := classifyProfiles(cand.profile, peer.profile)
		if rel.Relationship == RelationshipUnrelated {
			continue
		}
		scores.ComparableOutcomeCount++
		agg := getOrCreateFamilyAgg(families, peer.profile.family)
		updateFamilyAggregation(&scores, agg, rel, peer.prob, &maxDirectProb)
		recordIndependentSourceSupport(independentSources, cand.provenance, peer.provenance, rel, peer.prob)
	}

	if scores.ComparableOutcomeCount == 0 {
		scores.MarketCompatibilityScore = 0.50
		scores.FinalAlignmentScore = 0.50
		return scores
	}

	finalizeAlignmentDimensions(&scores, cand, families, independentSources, maxDirectProb)
	return scores
}

func recordIndependentSourceSupport(
	sources map[string]float64,
	candProv, peerProv PredictionProvenance,
	rel PairRelationship,
	peerProb float64,
) {
	if !candProv.Known || !peerProv.Known || peerProv.SourceFamilyKey == candProv.SourceFamilyKey {
		return
	}
	var signal float64
	switch rel.Relationship {
	case RelationshipReinforcing:
		signal = peerProb
	case RelationshipCompatible:
		signal = 0.65 * peerProb
	default:
		return
	}
	if signal > sources[peerProv.SourceFamilyKey] {
		sources[peerProv.SourceFamilyKey] = signal
	}
}

func getOrCreateFamilyAgg(families map[string]*familyAggregation, family string) *familyAggregation {
	agg, exists := families[family]
	if !exists {
		agg = &familyAggregation{}
		families[family] = agg
	}
	return agg
}

func updateFamilyAggregation(
	scores *AlignmentScores,
	agg *familyAggregation,
	rel PairRelationship,
	peerProb float64,
	maxDirectProb *float64,
) {
	var compat float64
	switch rel.Relationship {
	case RelationshipReinforcing:
		scores.ReinforcingCount++
		scores.CompatibleCount++
		compat = 1.0
		if peerProb > agg.bestSupportSignal {
			agg.bestSupportSignal = peerProb
		}
	case RelationshipCompatible:
		scores.CompatibleCount++
		compat = 0.55 + 0.35*rel.OverlapRatio
		if sig := 0.65 * peerProb; sig > agg.bestSupportSignal {
			agg.bestSupportSignal = sig
		}
	case RelationshipNarrowCompatibility:
		scores.NarrowConflictCount++
		compat = 0.20 + 0.25*rel.OverlapRatio
		if sig := 0.35 * (1.0 - rel.OverlapRatio) * peerProb; sig > agg.bestNarrowContra {
			agg.bestNarrowContra = sig
		}
	case RelationshipDirectContradiction:
		scores.DirectContradictionCount++
		agg.hasDirectContra = true
		if peerProb > agg.bestDirectContra {
			agg.bestDirectContra = peerProb
		}
		if peerProb > *maxDirectProb {
			*maxDirectProb = peerProb
		}
	}
	agg.compatWeightedSum += compat
	agg.compatCount++
}

func finalizeAlignmentDimensions(
	scores *AlignmentScores,
	cand evidenceOutcome,
	families map[string]*familyAggregation,
	independentSources map[string]float64,
	maxDirectProb float64,
) {
	compatNum, compatDen := 0.0, 0.0
	contraSum := 0.0

	for fam, agg := range families {
		w := otherFamilyCompatibilityW
		if fam == cand.profile.family {
			w = sameFamilyCompatibilityW
		}
		compatNum += w * (agg.compatWeightedSum / float64(agg.compatCount))
		compatDen += w

		if fam != cand.profile.family {
			netSupport := math.Max(0.0, agg.bestSupportSignal-agg.bestDirectContra)
			if netSupport > 0 {
				scores.SupportingFamilyCount++
			}
		}

		famContra := math.Max(agg.bestDirectContra, agg.bestNarrowContra)
		if agg.hasDirectContra {
			scores.ContradictingFamilyCount++
		}
		contraSum += famContra
	}

	indSupportSum := 0.0
	for _, sig := range independentSources {
		indSupportSum += sig
	}

	compatScore := clamp01(compatNum / compatDen)
	consensusScore := clamp01(indSupportSum / (indSupportSum + 1.0))
	contraScore := computeContradictionScore(scores.DirectContradictionCount > 0, maxDirectProb, contraSum)
	finalScore := clamp01(0.45*compatScore + 0.35*consensusScore + 0.20*cand.prob - 0.85*contraScore)

	scores.MarketCompatibilityScore = round4(compatScore)
	scores.IndependentConsensusScore = round4(consensusScore)
	scores.ContradictionStrengthScore = round4(contraScore)
	scores.FinalAlignmentScore = round4(finalScore)
	applyAlignmentEligibility(scores, maxDirectProb)
}

func computeContradictionScore(hasDirect bool, maxDirectProb, contraSum float64) float64 {
	if hasDirect {
		return clamp01(0.75*maxDirectProb + 0.25*math.Min(1.0, contraSum/2.0))
	}
	return clamp01(0.50 * math.Min(1.0, contraSum))
}

func applyAlignmentEligibility(scores *AlignmentScores, maxDirectProb float64) {
	switch {
	case scores.DirectContradictionCount > 0 && maxDirectProb >= directContradictionMinProb:
		scores.Eligible = false
		scores.RejectionReason = "direct contradiction with high-probability fixture prediction"
	case scores.ContradictionStrengthScore >= maxAllowedContradictionLoad:
		scores.Eligible = false
		scores.RejectionReason = "material cross-market contradiction"
	case scores.ComparableOutcomeCount > 0 && scores.FinalAlignmentScore < minFinalAlignmentScore:
		scores.Eligible = false
		scores.RejectionReason = "insufficient cross-market alignment"
	default:
		scores.Eligible = true
	}
}

func clamp01(v float64) float64 {
	if v < 0 {
		return 0
	}
	if v > 1 {
		return 1
	}
	return v
}

func round4(v float64) float64 {
	return math.Round(v*10000.0) / 10000.0
}
