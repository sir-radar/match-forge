package app

import (
	"fmt"
	"math"
	"sort"
	"strings"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

const (
	maxRecommendationsPerFixture = 2
	recommendedKickoffTolerance  = 90 * time.Minute
	correlationOddsTolerance     = 0.85
)

// RecommendedOddsProviderStatus describes OddsRelay / SportyBet NG availability for the request.
type RecommendedOddsProviderStatus struct {
	Provider      string     `json:"provider"`
	Bookmaker     string     `json:"bookmaker"`
	BookmakerName string     `json:"bookmaker_name"`
	Status        string     `json:"status"`
	Message       string     `json:"message,omitempty"`
	Cached        bool       `json:"cached"`
	FetchedAt     *time.Time `json:"fetched_at,omitempty"`
}

// RecommendedSummary aggregates day-level counts for the Recommended UI header.
type RecommendedSummary struct {
	TotalFixtures              int `json:"total_fixtures"`
	QualifyingFixtures         int `json:"qualifying_fixtures"`
	RecommendedFixtures        int `json:"recommended_fixtures"`
	TotalRecommendations       int `json:"total_recommendations"`
	QualifyingMarketsEvaluated int `json:"qualifying_markets_evaluated"`
	OddsMatchedMarkets         int `json:"odds_matched_markets"`
	ProbabilityOnlyFixtures    int `json:"probability_only_fixtures"`
}

// RecommendedSelection is one verified SportyBet NG high-odds pick from an existing
// High Probability Markets candidate.
type RecommendedSelection struct {
	MarketID              string           `json:"market_id"`
	MarketName            string           `json:"market_name"`
	Category              string           `json:"category"`
	SelectionKey          string           `json:"selection_key"`
	SelectionLabel        string           `json:"selection_label"`
	Probability           float64          `json:"probability"`
	ProbabilityPct        float64          `json:"probability_pct"`
	ThresholdPct          float64          `json:"threshold_pct"`
	ThresholdSource       string           `json:"threshold_source"`
	ModelID               string           `json:"model_id"`
	ModelVersion          string           `json:"model_version"`
	ForecastID            string           `json:"forecast_id"`
	ModelAgreementCount   int              `json:"model_agreement_count"`
	DecimalOdds           float64          `json:"decimal_odds"`
	Bookmaker             string           `json:"bookmaker"`
	BookmakerKey          string           `json:"bookmaker_key"`
	OddsUpdatedAt         time.Time        `json:"odds_updated_at"`
	ImpliedProbabilityPct float64          `json:"implied_probability_pct"`
	EstimatedEVPct        float64          `json:"estimated_ev_pct"`
	RankPosition          int              `json:"rank_position"`
	EligibleMarketCount   int              `json:"eligible_market_count"`
	OddsMatchedCount      int              `json:"odds_matched_count"`
	Reasons               []string         `json:"reasons"`
	ComparisonNote        string           `json:"comparison_note,omitempty"`
	Outcome               *string          `json:"outcome,omitempty"`
	Alignment             *AlignmentScores `json:"alignment,omitempty"`
}

// RecommendedFixtureCard groups up to 2 verified recommendations for one canonical fixture.
type RecommendedFixtureCard struct {
	Competition            Competition            `json:"competition"`
	Fixture                Fixture                `json:"fixture"`
	QualifyingMarketsCount int                    `json:"qualifying_markets_count"`
	OddsMatchedCount       int                    `json:"odds_matched_count"`
	Selections             []RecommendedSelection `json:"selections"`
}

// ProbabilityOnlyFixture represents a fixture with qualifying HP markets that lacks valid
// SportyBet NG odds (separated clearly from verified recommendations).
type ProbabilityOnlyFixture struct {
	Competition            Competition `json:"competition"`
	Fixture                Fixture     `json:"fixture"`
	QualifyingMarketsCount int         `json:"qualifying_markets_count"`
	ReasonCode             string      `json:"reason_code"`
	Reason                 string      `json:"reason"`
	TopProbabilityPct      float64     `json:"top_probability_pct"`
	TopMarketLabel         string      `json:"top_market_label"`
}

// RecommendedDayResponse is the complete GET /v1/recommended HTTP payload.
type RecommendedDayResponse struct {
	Date                      string                        `json:"date"`
	Timezone                  string                        `json:"timezone"`
	GlobalDefaultThresholdPct float64                       `json:"global_default_threshold_pct"`
	PolicyVersion             int64                         `json:"policy_version"`
	OddsProvider              RecommendedOddsProviderStatus `json:"odds_provider"`
	Summary                   RecommendedSummary            `json:"summary"`
	Fixtures                  []RecommendedFixtureCard      `json:"fixtures"`
	ProbabilityOnlyFixtures   []ProbabilityOnlyFixture      `json:"probability_only_fixtures"`
}

type matchedOutcomePrice struct {
	DecimalOdds float64
	UpdatedAt   time.Time
	Stale       bool
}

type rankedCandidate struct {
	entry          QualifyingMarketEntry
	agreementCount int
	decimalOdds    float64
	oddsUpdatedAt  time.Time
	impliedProbPct float64
	estimatedEVPct float64
	corrGroup      string
	alignment      AlignmentScores
}

// BuildRecommendedDay selects up to two highest-odds verified SportyBet NG recommendations
// per fixture from existing High Probability Markets outputs.
func BuildRecommendedDay(
	input RecommendedDayInput,
	snapshot oddsrelay.DayOddsSnapshot,
	providerErr error,
	now time.Time,
	maxStaleness time.Duration,
) RecommendedDayResponse {
	if maxStaleness <= 0 {
		maxStaleness = 6 * time.Hour
	}

	providerStatus := buildProviderStatus(snapshot, providerErr)
	oddsAvailable := providerErr == nil
	var eventIndex *oddsEventIndex
	if oddsAvailable && len(snapshot.Events) > 0 {
		eventIndex = newOddsEventIndex(snapshot.Events)
	}

	resp := RecommendedDayResponse{
		Date:                      input.Date,
		Timezone:                  input.Timezone,
		GlobalDefaultThresholdPct: input.GlobalDefaultThresholdPct,
		PolicyVersion:             input.PolicyVersion,
		OddsProvider:              providerStatus,
		Summary: RecommendedSummary{
			TotalFixtures:      input.TotalFixtures,
			QualifyingFixtures: len(input.Fixtures),
		},
		Fixtures:                []RecommendedFixtureCard{},
		ProbabilityOnlyFixtures: []ProbabilityOnlyFixture{},
	}

	for _, item := range input.Fixtures {
		resp.Summary.QualifyingMarketsEvaluated += item.QualifyingCount
		card, probOnly := evaluateRecommendedFixture(
			item, oddsAvailable, providerStatus, eventIndex, now, maxStaleness, &resp.Summary,
		)
		if probOnly != nil {
			resp.ProbabilityOnlyFixtures = append(resp.ProbabilityOnlyFixtures, *probOnly)
			continue
		}
		resp.Summary.RecommendedFixtures++
		resp.Summary.TotalRecommendations += len(card.Selections)
		resp.Fixtures = append(resp.Fixtures, *card)
	}

	sort.Slice(resp.Fixtures, func(i, j int) bool {
		hi := highestSelectionOdds(resp.Fixtures[i].Selections)
		hj := highestSelectionOdds(resp.Fixtures[j].Selections)
		if hi != hj {
			return hi > hj
		}
		return resp.Fixtures[i].Fixture.KickoffAt.Before(resp.Fixtures[j].Fixture.KickoffAt)
	})
	resp.Summary.ProbabilityOnlyFixtures = len(resp.ProbabilityOnlyFixtures)
	return resp
}

func evaluateRecommendedFixture(
	item RecommendedFixtureInput,
	oddsAvailable bool,
	providerStatus RecommendedOddsProviderStatus,
	eventIndex *oddsEventIndex,
	now time.Time,
	maxStaleness time.Duration,
	summary *RecommendedSummary,
) (*RecommendedFixtureCard, *ProbabilityOnlyFixture) {
	if !isActionableFixtureStatus(item.Fixture.Status) {
		p := buildProbabilityOnlyFixture(
			item,
			"FIXTURE_NOT_ACTIONABLE",
			fmt.Sprintf("Fixture status is %s; excluded from actionable recommendations.", item.Fixture.Status),
		)
		return nil, &p
	}
	if !oddsAvailable {
		p := buildProbabilityOnlyFixture(item, "ODDS_PROVIDER_UNAVAILABLE", providerUnavailableFixtureReason(providerStatus))
		return nil, &p
	}

	matchedEvent, ambiguous := matchOddsRelayEvent(item, eventIndex)
	if ambiguous {
		p := buildProbabilityOnlyFixture(
			item,
			"AMBIGUOUS_FIXTURE_MATCH",
			"Multiple conflicting SportyBet NG events matched this fixture; excluded for safety.",
		)
		return nil, &p
	}
	if matchedEvent == nil {
		p := buildProbabilityOnlyFixture(item, "FIXTURE_NOT_COVERED", "No matching SportyBet NG event was found for this fixture.")
		return nil, &p
	}

	priceIndex := indexEventMarketPrices(*matchedEvent, now, maxStaleness)
	candidates, staleExcluded := matchQualifyingCandidates(item.Markets, priceIndex)
	summary.OddsMatchedMarkets += len(candidates)

	if len(candidates) == 0 {
		code := "NO_MATCHED_MARKETS"
		msg := "None of the qualifying High Probability Markets have an active SportyBet NG price."
		if staleExcluded > 0 {
			code = "STALE_ODDS"
			msg = "Matching SportyBet NG odds were excluded because they exceeded freshness limits."
		}
		p := buildProbabilityOnlyFixture(item, code, msg)
		return nil, &p
	}

	alignmentByKey := EvaluateFixtureAlignment(item.Markets)
	eligibleCandidates := filterAndRankByAlignment(candidates, alignmentByKey)
	if len(eligibleCandidates) == 0 {
		p := buildProbabilityOnlyFixture(
			item,
			"CONFLICTING_PREDICTIONS",
			"Qualifying markets for this fixture had material cross-market contradictions or insufficient alignment; excluded for safety.",
		)
		return nil, &p
	}

	selections := selectTopTwoWithExplanations(eligibleCandidates, item.QualifyingCount, len(candidates))
	return &RecommendedFixtureCard{
		Competition:            item.Competition,
		Fixture:                item.Fixture,
		QualifyingMarketsCount: item.QualifyingCount,
		OddsMatchedCount:       len(candidates),
		Selections:             selections,
	}, nil
}

func buildProviderStatus(snapshot oddsrelay.DayOddsSnapshot, providerErr error) RecommendedOddsProviderStatus {
	status := RecommendedOddsProviderStatus{
		Provider:      "oddsrelay",
		Bookmaker:     oddsrelay.DefaultBookmaker,
		BookmakerName: oddsrelay.DefaultBookTitle,
		Status:        oddsrelay.StatusOK,
		Cached:        snapshot.Cached,
	}
	if !snapshot.FetchedAt.IsZero() {
		ts := snapshot.FetchedAt.UTC()
		status.FetchedAt = &ts
	}
	if providerErr == nil {
		return status
	}
	if pe, ok := providerErr.(*oddsrelay.ProviderError); ok {
		status.Status = pe.Status
		status.Message = pe.Message
	} else {
		status.Status = oddsrelay.StatusUnavailable
		status.Message = "SportyBet NG odds are temporarily unavailable."
	}
	return status
}

func providerUnavailableFixtureReason(st RecommendedOddsProviderStatus) string {
	switch st.Status {
	case oddsrelay.StatusExpired:
		return "OddsRelay subscription expired; showing probability-qualified status only."
	case oddsrelay.StatusAuthFailed, oddsrelay.StatusUnconfigured:
		return "OddsRelay authentication is unavailable; SportyBet NG odds could not be verified."
	case oddsrelay.StatusRateLimited:
		return "OddsRelay rate limit reached; SportyBet NG odds could not be verified."
	default:
		return "SportyBet NG odds are temporarily unavailable."
	}
}

func isActionableFixtureStatus(status string) bool {
	switch strings.ToUpper(strings.TrimSpace(status)) {
	case "POSTPONED", "CANCELLED", "ABANDONED", "AWARDED":
		return false
	default:
		return true
	}
}

func buildProbabilityOnlyFixture(item RecommendedFixtureInput, code, reason string) ProbabilityOnlyFixture {
	topProb := 0.0
	topLabel := ""
	if len(item.Markets) > 0 {
		topProb = item.Markets[0].ProbabilityPct
		topLabel = item.Markets[0].MarketName + " — " + item.Markets[0].SelectionLabel
	}
	return ProbabilityOnlyFixture{
		Competition:            item.Competition,
		Fixture:                item.Fixture,
		QualifyingMarketsCount: item.QualifyingCount,
		ReasonCode:             code,
		Reason:                 reason,
		TopProbabilityPct:      topProb,
		TopMarketLabel:         topLabel,
	}
}

type normalizedTeamPair struct {
	home string
	away string
}

type oddsEventIndex struct {
	byExact    map[normalizedTeamPair][]*oddsrelay.EventOdds
	byStripped map[normalizedTeamPair][]*oddsrelay.EventOdds
}

func newOddsEventIndex(events []oddsrelay.EventOdds) *oddsEventIndex {
	idx := &oddsEventIndex{
		byExact:    make(map[normalizedTeamPair][]*oddsrelay.EventOdds, len(events)),
		byStripped: make(map[normalizedTeamPair][]*oddsrelay.EventOdds, len(events)),
	}
	for i := range events {
		ev := &events[i]
		if homeExact, awayExact := oddsrelay.NormalizeTeamName(ev.HomeTeam), oddsrelay.NormalizeTeamName(ev.AwayTeam); homeExact != "" && awayExact != "" {
			pair := normalizedTeamPair{home: homeExact, away: awayExact}
			idx.byExact[pair] = append(idx.byExact[pair], ev)
		}
		if homeStripped, awayStripped := oddsrelay.NormalizeTeamNameStripped(ev.HomeTeam), oddsrelay.NormalizeTeamNameStripped(ev.AwayTeam); homeStripped != "" && awayStripped != "" {
			pair := normalizedTeamPair{home: homeStripped, away: awayStripped}
			idx.byStripped[pair] = append(idx.byStripped[pair], ev)
		}
	}
	return idx
}

func matchOddsRelayEvent(item RecommendedFixtureInput, index *oddsEventIndex) (*oddsrelay.EventOdds, bool) {
	if index == nil {
		return nil, false
	}
	homeExact, homeStripped := buildAliasSets(item.HomeAliases)
	awayExact, awayStripped := buildAliasSets(item.AwayAliases)
	dateOnly := isDateOnlyKickoffTime(item.Fixture.KickoffAt)

	if exactMatches := lookupCompatibleEvents(index.byExact, homeExact, awayExact, item.Fixture.KickoffAt, dateOnly); len(exactMatches) == 1 {
		return exactMatches[0], false
	} else if len(exactMatches) > 1 {
		return nil, true
	}

	if strippedMatches := lookupCompatibleEvents(index.byStripped, homeStripped, awayStripped, item.Fixture.KickoffAt, dateOnly); len(strippedMatches) == 1 {
		return strippedMatches[0], false
	} else if len(strippedMatches) > 1 {
		return nil, true
	}
	return nil, false
}

func lookupCompatibleEvents(
	buckets map[normalizedTeamPair][]*oddsrelay.EventOdds,
	homeSet, awaySet map[string]bool,
	kickoffAt time.Time,
	dateOnly bool,
) []*oddsrelay.EventOdds {
	var matches []*oddsrelay.EventOdds
	var seen map[*oddsrelay.EventOdds]struct{}
	for h := range homeSet {
		for a := range awaySet {
			for _, ev := range buckets[normalizedTeamPair{home: h, away: a}] {
				if !kickoffCompatible(kickoffAt, ev.CommenceTime, dateOnly) {
					continue
				}
				if seen == nil {
					seen = make(map[*oddsrelay.EventOdds]struct{}, 2)
				}
				if _, dup := seen[ev]; dup {
					continue
				}
				seen[ev] = struct{}{}
				matches = append(matches, ev)
			}
		}
	}
	return matches
}

func buildAliasSets(aliases []string) (map[string]bool, map[string]bool) {
	exact := make(map[string]bool, len(aliases))
	stripped := make(map[string]bool, len(aliases))
	for _, a := range aliases {
		if norm := oddsrelay.NormalizeTeamName(a); norm != "" {
			exact[norm] = true
		}
		if st := oddsrelay.NormalizeTeamNameStripped(a); st != "" {
			stripped[st] = true
		}
	}
	return exact, stripped
}

func isDateOnlyKickoffTime(ts time.Time) bool {
	u := ts.UTC()
	return u.Hour() == 23 && u.Minute() == 59 && u.Second() == 59
}

func kickoffCompatible(fixtureTime, eventTime time.Time, dateOnly bool) bool {
	if dateOnly {
		fy, fm, fd := fixtureTime.UTC().Date()
		ey, em, ed := eventTime.UTC().Date()
		return fy == ey && fm == em && fd == ed
	}
	diff := fixtureTime.UTC().Sub(eventTime.UTC())
	if diff < 0 {
		diff = -diff
	}
	return diff <= recommendedKickoffTolerance
}

func indexEventMarketPrices(ev oddsrelay.EventOdds, now time.Time, maxStaleness time.Duration) map[string]matchedOutcomePrice {
	out := make(map[string]matchedOutcomePrice)
	for _, mk := range ev.Markets {
		updatedAt := mk.LastUpdate
		if updatedAt.IsZero() {
			updatedAt = ev.LastUpdate
		}
		stale := updatedAt.IsZero() || now.UTC().Sub(updatedAt.UTC()) > maxStaleness
		for _, oc := range mk.Outcomes {
			marketID, selKey, ok := oddsrelay.NormalizeMarketSelection(mk.Key, oc)
			if !ok {
				continue
			}
			composite := marketID + "|" + selKey
			existing, exists := out[composite]
			if !exists || (!stale && existing.Stale) || (stale == existing.Stale && oc.Price > existing.DecimalOdds) {
				out[composite] = matchedOutcomePrice{
					DecimalOdds: oc.Price,
					UpdatedAt:   updatedAt.UTC(),
					Stale:       stale,
				}
			}
		}
	}
	return out
}

func matchQualifyingCandidates(
	entries []QualifyingMarketEntry,
	priceIndex map[string]matchedOutcomePrice,
) ([]rankedCandidate, int) {
	type groupKey struct {
		marketID     string
		selectionKey string
	}
	bestBySelection := make(map[groupKey]QualifyingMarketEntry)
	agreementCounts := make(map[groupKey]int)
	for _, entry := range entries {
		k := groupKey{marketID: entry.MarketID, selectionKey: entry.SelectionKey}
		agreementCounts[k]++
		prev, exists := bestBySelection[k]
		if !exists || entry.Probability > prev.Probability {
			bestBySelection[k] = entry
		}
	}

	candidates := make([]rankedCandidate, 0, len(bestBySelection))
	staleExcluded := 0
	for k, entry := range bestBySelection {
		price, ok := priceIndex[k.marketID+"|"+k.selectionKey]
		if !ok {
			continue
		}
		if price.Stale {
			staleExcluded++
			continue
		}
		if !oddsrelay.IsValidDecimalOdds(price.DecimalOdds) {
			continue
		}
		impliedPct := math.Round((1.0/price.DecimalOdds)*10000.0) / 100.0
		evPct := math.Round(((entry.Probability*price.DecimalOdds)-1.0)*10000.0) / 100.0
		candidates = append(candidates, rankedCandidate{
			entry:          entry,
			agreementCount: agreementCounts[k],
			decimalOdds:    price.DecimalOdds,
			oddsUpdatedAt:  price.UpdatedAt,
			impliedProbPct: impliedPct,
			estimatedEVPct: evPct,
			corrGroup:      correlationGroup(k.marketID, k.selectionKey),
		})
	}

	sort.Slice(candidates, func(i, j int) bool {
		if candidates[i].decimalOdds != candidates[j].decimalOdds {
			return candidates[i].decimalOdds > candidates[j].decimalOdds
		}
		if candidates[i].entry.Probability != candidates[j].entry.Probability {
			return candidates[i].entry.Probability > candidates[j].entry.Probability
		}
		if !candidates[i].oddsUpdatedAt.Equal(candidates[j].oddsUpdatedAt) {
			return candidates[i].oddsUpdatedAt.After(candidates[j].oddsUpdatedAt)
		}
		if candidates[i].entry.MarketID != candidates[j].entry.MarketID {
			return candidates[i].entry.MarketID < candidates[j].entry.MarketID
		}
		return candidates[i].entry.SelectionKey < candidates[j].entry.SelectionKey
	})

	return candidates, staleExcluded
}

func correlationGroup(marketID, selectionKey string) string {
	switch marketID {
	case "RESULT_1X2", "DRAW_NO_BET":
		if selectionKey == "HOME" || selectionKey == "AWAY" || selectionKey == "DRAW" {
			return selectionKey + "_SIDE"
		}
	case "DOUBLE_CHANCE":
		switch selectionKey {
		case "HOME_OR_DRAW":
			return "HOME_SIDE"
		case "AWAY_OR_DRAW":
			return "AWAY_SIDE"
		}
	case "TOTAL_GOALS_1_5", "TOTAL_GOALS_2_5", "TOTAL_GOALS_3_5", "TOTAL_GOALS_4_5", "TOTAL_GOALS_5_5":
		return "TOTAL_" + selectionKey
	case "BTTS":
		return "BTTS_" + selectionKey
	case "TEAM_GOALS":
		if strings.HasPrefix(selectionKey, "HOME_OVER") {
			return "HOME_GOALS_OVER"
		}
		if strings.HasPrefix(selectionKey, "HOME_UNDER") {
			return "HOME_GOALS_UNDER"
		}
		if strings.HasPrefix(selectionKey, "AWAY_OVER") {
			return "AWAY_GOALS_OVER"
		}
		if strings.HasPrefix(selectionKey, "AWAY_UNDER") {
			return "AWAY_GOALS_UNDER"
		}
	}
	return marketID + ":" + selectionKey
}

func filterAndRankByAlignment(
	candidates []rankedCandidate,
	alignmentByKey map[alignmentSelectionKey]AlignmentScores,
) []rankedCandidate {
	eligible := make([]rankedCandidate, 0, len(candidates))
	for _, c := range candidates {
		k := alignmentSelectionKey{
			marketID:     strings.ToUpper(strings.TrimSpace(c.entry.MarketID)),
			selectionKey: strings.ToUpper(strings.TrimSpace(c.entry.SelectionKey)),
		}
		al, ok := alignmentByKey[k]
		if !ok || !al.Eligible {
			continue
		}
		c.alignment = al
		eligible = append(eligible, c)
	}
	sortRankedCandidatesByAlignment(eligible)
	return eligible
}

func alignmentTier(score float64) int {
	switch {
	case score >= 0.55:
		return 2
	case score >= 0.38:
		return 1
	default:
		return 0
	}
}

func sortRankedCandidatesByAlignment(candidates []rankedCandidate) {
	sort.Slice(candidates, func(i, j int) bool {
		ti := alignmentTier(candidates[i].alignment.FinalAlignmentScore)
		tj := alignmentTier(candidates[j].alignment.FinalAlignmentScore)
		if ti != tj {
			return ti > tj
		}
		if candidates[i].decimalOdds != candidates[j].decimalOdds {
			return candidates[i].decimalOdds > candidates[j].decimalOdds
		}
		if candidates[i].alignment.FinalAlignmentScore != candidates[j].alignment.FinalAlignmentScore {
			return candidates[i].alignment.FinalAlignmentScore > candidates[j].alignment.FinalAlignmentScore
		}
		return compareCandidateFallback(candidates[i], candidates[j])
	})
}

func compareCandidateFallback(a, b rankedCandidate) bool {
	if a.entry.Probability != b.entry.Probability {
		return a.entry.Probability > b.entry.Probability
	}
	if !a.oddsUpdatedAt.Equal(b.oddsUpdatedAt) {
		return a.oddsUpdatedAt.After(b.oddsUpdatedAt)
	}
	if a.entry.MarketID != b.entry.MarketID {
		return a.entry.MarketID < b.entry.MarketID
	}
	return a.entry.SelectionKey < b.entry.SelectionKey
}

func pickSecondCandidateIdx(candidates []rankedCandidate) (idx int, found bool, correlationAdjusted bool) {
	if len(candidates) <= 1 {
		return -1, false, false
	}
	first := candidates[0]
	fallbackIdx := -1
	for i := 1; i < len(candidates); i++ {
		rel := ClassifyOutcomeRelationship(
			first.entry.MarketID, first.entry.SelectionKey,
			candidates[i].entry.MarketID, candidates[i].entry.SelectionKey,
		)
		if rel.Relationship == RelationshipDirectContradiction {
			continue
		}
		if fallbackIdx == -1 {
			fallbackIdx = i
		}
		if candidates[i].corrGroup != first.corrGroup {
			if fallbackIdx == i {
				return i, true, false
			}
			if candidates[i].decimalOdds >= candidates[fallbackIdx].decimalOdds*correlationOddsTolerance {
				return i, true, true
			}
		}
	}
	if fallbackIdx == -1 {
		return -1, false, false
	}
	return fallbackIdx, true, false
}

func selectTopTwoWithExplanations(candidates []rankedCandidate, eligibleCount, oddsMatchedCount int) []RecommendedSelection {
	if len(candidates) == 0 {
		return nil
	}
	chosenIdx := []int{0}
	correlationAdjusted := false

	if secondIdx, ok, corrAdj := pickSecondCandidateIdx(candidates); ok {
		chosenIdx = append(chosenIdx, secondIdx)
		correlationAdjusted = corrAdj
	}

	out := make([]RecommendedSelection, 0, len(chosenIdx))
	for pos, idx := range chosenIdx {
		c := candidates[idx]
		rank := idx + 1
		reasons := buildSelectionReasons(c, rank, eligibleCount, oddsMatchedCount, pos == 1 && correlationAdjusted)
		comparison := buildComparisonNote(candidates, idx)
		alCopy := c.alignment
		out = append(out, RecommendedSelection{
			MarketID:              c.entry.MarketID,
			MarketName:            c.entry.MarketName,
			Category:              c.entry.Category,
			SelectionKey:          c.entry.SelectionKey,
			SelectionLabel:        c.entry.SelectionLabel,
			Probability:           c.entry.Probability,
			ProbabilityPct:        c.entry.ProbabilityPct,
			ThresholdPct:          c.entry.ThresholdPct,
			ThresholdSource:       c.entry.ThresholdSource,
			ModelID:               c.entry.ModelID,
			ModelVersion:          c.entry.ModelVersion,
			ForecastID:            c.entry.ForecastID,
			ModelAgreementCount:   c.agreementCount,
			DecimalOdds:           c.decimalOdds,
			Bookmaker:             oddsrelay.DefaultBookTitle,
			BookmakerKey:          oddsrelay.DefaultBookmaker,
			OddsUpdatedAt:         c.oddsUpdatedAt,
			ImpliedProbabilityPct: c.impliedProbPct,
			EstimatedEVPct:        c.estimatedEVPct,
			RankPosition:          rank,
			EligibleMarketCount:   eligibleCount,
			OddsMatchedCount:      oddsMatchedCount,
			Reasons:               reasons,
			ComparisonNote:        comparison,
			Outcome:               c.entry.Outcome,
			Alignment:             &alCopy,
		})
	}
	return out
}

func buildSelectionReasons(
	c rankedCandidate,
	rank, eligibleCount, matchedCount int,
	correlationPreferred bool,
) []string {
	reasons := []string{
		fmt.Sprintf(
			"Qualifies at %.1f%% under MatchForge's %.1f%% High Probability Markets threshold (%s).",
			c.entry.ProbabilityPct,
			c.entry.ThresholdPct,
			thresholdSourceText(c.entry.ThresholdSource),
		),
	}
	if rank == 1 {
		reasons = append(reasons, fmt.Sprintf(
			"Highest available SportyBet NG odds (%.2f) among %d odds-verified qualifying %s.",
			c.decimalOdds,
			matchedCount,
			pluralMarket(matchedCount),
		))
	} else {
		reasons = append(reasons, fmt.Sprintf(
			"Ranked #%d by SportyBet NG odds (%.2f) among %d odds-verified qualifying %s.",
			rank,
			c.decimalOdds,
			matchedCount,
			pluralMarket(matchedCount),
		))
	}
	if c.alignment.ComparableOutcomeCount > 0 {
		reasons = append(reasons, fmt.Sprintf(
			"Cross-market alignment %.0f%% (%d compatible across %d independent %s, %d direct conflicts).",
			c.alignment.FinalAlignmentScore*100.0,
			c.alignment.CompatibleCount,
			c.alignment.SupportingFamilyCount,
			pluralFamily(c.alignment.SupportingFamilyCount),
			c.alignment.DirectContradictionCount,
		))
	}
	if correlationPreferred {
		reasons = append(reasons, "Preferred over a closely priced correlated market to avoid duplicating the same match angle.")
	}
	if c.agreementCount > 1 {
		reasons = append(reasons, fmt.Sprintf("Supported by %d eligible production models.", c.agreementCount))
	}
	reasons = append(reasons, fmt.Sprintf(
		"SportyBet NG price verified (updated %s); ranked %s of %d eligible %s for this fixture.",
		c.oddsUpdatedAt.UTC().Format("15:04 UTC"),
		ordinalRank(rank),
		eligibleCount,
		pluralMarket(eligibleCount),
	))
	return reasons
}

func buildComparisonNote(candidates []rankedCandidate, selectedIdx int) string {
	for i := range candidates {
		if i == selectedIdx {
			continue
		}
		if i > selectedIdx {
			next := candidates[i]
			return fmt.Sprintf(
				"Chosen ahead of %s — %s (%.2f odds, %.1f%% model probability).",
				next.entry.MarketName,
				next.entry.SelectionLabel,
				next.decimalOdds,
				next.entry.ProbabilityPct,
			)
		}
	}
	return ""
}

func thresholdSourceText(source string) string {
	switch source {
	case "MARKET_OVERRIDE":
		return "market override"
	case "GLOBAL_DEFAULT":
		return "global default"
	default:
		return "fallback default"
	}
}

func pluralMarket(n int) string {
	if n == 1 {
		return "market"
	}
	return "markets"
}

func pluralFamily(n int) string {
	if n == 1 {
		return "family"
	}
	return "families"
}

func ordinalRank(n int) string {
	switch n {
	case 1:
		return "1st"
	case 2:
		return "2nd"
	case 3:
		return "3rd"
	default:
		return fmt.Sprintf("%dth", n)
	}
}

func highestSelectionOdds(selections []RecommendedSelection) float64 {
	best := 0.0
	for _, s := range selections {
		if s.DecimalOdds > best {
			best = s.DecimalOdds
		}
	}
	return best
}
