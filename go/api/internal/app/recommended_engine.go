package app

import (
	"fmt"
	"math"
	"sort"
	"strings"
	"time"

	"football-forecasting/go/api/internal/odds"
	"football-forecasting/go/api/internal/sportybetdirect"
)

const (
	maxRecommendationsPerFixture = 2
	recommendedKickoffTolerance  = 90 * time.Minute
	correlationOddsTolerance     = 0.85
)

// RecommendedOddsProviderStatus describes SportyBet NG Direct availability for the request.
type RecommendedOddsProviderStatus struct {
	Provider      string     `json:"provider"`
	Bookmaker     string     `json:"bookmaker"`
	BookmakerName string     `json:"bookmaker_name"`
	Status        string     `json:"status"`
	Code          string     `json:"code,omitempty"`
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
	MarketID                string           `json:"market_id"`
	MarketName              string           `json:"market_name"`
	Category                string           `json:"category"`
	SelectionKey            string           `json:"selection_key"`
	SelectionLabel          string           `json:"selection_label"`
	Probability             float64          `json:"probability"`
	ProbabilityPct          float64          `json:"probability_pct"`
	ThresholdPct            float64          `json:"threshold_pct"`
	ThresholdSource         string           `json:"threshold_source"`
	ModelID                 string           `json:"model_id"`
	ModelVersion            string           `json:"model_version"`
	ForecastID              string           `json:"forecast_id"`
	ModelAgreementCount     int              `json:"model_agreement_count"`
	DecimalOdds             float64          `json:"decimal_odds"`
	Bookmaker               string           `json:"bookmaker"`
	BookmakerKey            string           `json:"bookmaker_key"`
	OddsUpdatedAt           time.Time        `json:"odds_updated_at"`
	ImpliedProbabilityPct   float64          `json:"implied_probability_pct"`
	EstimatedEVPct          float64          `json:"estimated_ev_pct"`
	RankPosition            int              `json:"rank_position"`
	EligibleMarketCount     int              `json:"eligible_market_count"`
	OddsMatchedCount        int              `json:"odds_matched_count"`
	Reasons                 []string         `json:"reasons"`
	ComparisonNote          string           `json:"comparison_note,omitempty"`
	Outcome                 *string          `json:"outcome,omitempty"`
	Alignment               *AlignmentScores `json:"alignment,omitempty"`
	OriginalRecommendedOdds *float64         `json:"original_recommended_odds,omitempty"`
	CurrentOdds             *float64         `json:"current_odds,omitempty"`
	LockedOdds              *float64         `json:"locked_odds,omitempty"`
	OddsLifecycleState      string           `json:"odds_lifecycle_state,omitempty"`
	OddsLockedAt            *time.Time       `json:"odds_locked_at,omitempty"`
	OddsLockReason          *string          `json:"odds_lock_reason,omitempty"`
	OddsAvailabilityNote    *string          `json:"odds_availability_note,omitempty"`
	OddsProvider            string           `json:"odds_provider,omitempty"`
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

// RecommendedFeaturePick is the single strongest eligible recommendation for one feature
// on the selected match day, selected independently from the Standard tab's per-fixture picks.
type RecommendedFeaturePick struct {
	FeatureKey            string               `json:"feature_key"`
	FeatureLabel          string               `json:"feature_label"`
	SelectionNote         string               `json:"selection_note"`
	Competition           Competition          `json:"competition"`
	Fixture               Fixture              `json:"fixture"`
	FeatureCandidateCount int                  `json:"feature_candidate_count"`
	Selection             RecommendedSelection `json:"selection"`
}

// RecommendedDayResponse is the complete GET /v1/recommended HTTP payload.
type RecommendedDayResponse struct {
	Date                      string                        `json:"date"`
	Timezone                  string                        `json:"timezone"`
	GlobalDefaultThresholdPct float64                       `json:"global_default_threshold_pct"`
	MinRecommendedOdds        float64                       `json:"min_recommended_odds"`
	PolicyVersion             int64                         `json:"policy_version"`
	SnapshotID                string                        `json:"snapshot_id,omitempty"`
	SnapshotStatus            string                        `json:"snapshot_status,omitempty"`
	EvaluationStartedAt       *time.Time                    `json:"evaluation_started_at,omitempty"`
	DataCutoffAt              *time.Time                    `json:"data_cutoff_at,omitempty"`
	PublishedAt               *time.Time                    `json:"published_at,omitempty"`
	FailureReason             string                        `json:"failure_reason,omitempty"`
	RevisionNumber            int                           `json:"revision_number,omitempty"`
	IsEmptySnapshot           bool                          `json:"is_empty_snapshot,omitempty"`
	OddsProvider              RecommendedOddsProviderStatus `json:"odds_provider"`
	Summary                   RecommendedSummary            `json:"summary"`
	Fixtures                  []RecommendedFixtureCard      `json:"fixtures"`
	FeaturePicks              []RecommendedFeaturePick      `json:"feature_picks"`
	ProbabilityOnlyFixtures   []ProbabilityOnlyFixture      `json:"probability_only_fixtures"`
}

type matchedOutcomePrice struct {
	DecimalOdds     float64
	UpdatedAt       time.Time // when the bookmaker last moved the price
	ConfirmedAt     time.Time // when we last saw the bookmaker offer it
	Stale           bool
	BookmakerKey    string
	BookmakerName   string
	ProviderQuoteID string
	MarketPeriod    string
}

type rankedCandidate struct {
	entry          QualifyingMarketEntry
	agreementCount int
	decimalOdds    float64
	bookmakerKey   string
	bookmakerName  string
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
	snapshot odds.DayOddsSnapshot,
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

	minOdds := effectiveMinRecommendedOddsValue(input.MinRecommendedOdds)

	resp := RecommendedDayResponse{
		Date:                      input.Date,
		Timezone:                  input.Timezone,
		GlobalDefaultThresholdPct: input.GlobalDefaultThresholdPct,
		MinRecommendedOdds:        minOdds,
		PolicyVersion:             input.PolicyVersion,
		OddsProvider:              providerStatus,
		Summary: RecommendedSummary{
			TotalFixtures:      input.TotalFixtures,
			QualifyingFixtures: len(input.Fixtures),
		},
		Fixtures:                []RecommendedFixtureCard{},
		FeaturePicks:            []RecommendedFeaturePick{},
		ProbabilityOnlyFixtures: []ProbabilityOnlyFixture{},
	}

	standardSnaps, featureSnaps := indexSelectedSnapshots(input.SelectedSnapshots)
	inputByFixture := make(map[string]RecommendedFixtureInput, len(input.Fixtures))

	var featurePool []featurePoolCandidate
	for _, item := range input.Fixtures {
		inputByFixture[item.Fixture.ID] = item
		resp.Summary.QualifyingMarketsEvaluated += item.QualifyingCount
		card, eligibleCands, probOnly := evaluateRecommendedFixture(
			item, oddsAvailable, providerStatus, eventIndex, now, maxStaleness, minOdds, &resp.Summary,
		)
		if probOnly != nil {
			if snapCard := buildCardFromSnapshots(item, standardSnaps[item.Fixture.ID], minOdds); snapCard != nil {
				resp.Summary.RecommendedFixtures++
				resp.Summary.TotalRecommendations += len(snapCard.Selections)
				resp.Fixtures = append(resp.Fixtures, *snapCard)
				continue
			}
			resp.ProbabilityOnlyFixtures = append(resp.ProbabilityOnlyFixtures, *probOnly)
			continue
		}
		resp.Summary.RecommendedFixtures++
		resp.Summary.TotalRecommendations += len(card.Selections)
		resp.Fixtures = append(resp.Fixtures, *card)
		featurePool = appendFixtureToFeaturePool(featurePool, item, card.OddsMatchedCount, eligibleCands)
	}

	resp.FeaturePicks = appendSnapshotFeaturePicks(
		selectOnePickPerFeature(featurePool),
		featureSnaps,
		inputByFixture,
		minOdds,
	)

	sort.Slice(resp.Fixtures, func(i, j int) bool {
		pi := highestSelectionProbability(resp.Fixtures[i].Selections)
		pj := highestSelectionProbability(resp.Fixtures[j].Selections)
		if pi != pj {
			return pi > pj
		}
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
	minRecommendedOdds float64,
	summary *RecommendedSummary,
) (*RecommendedFixtureCard, []rankedCandidate, *ProbabilityOnlyFixture) {
	if !isActionableFixtureStatus(item.Fixture.Status) {
		p := buildProbabilityOnlyFixture(
			item,
			"FIXTURE_NOT_ACTIONABLE",
			fmt.Sprintf("Fixture status is %s; excluded from actionable recommendations.", item.Fixture.Status),
		)
		return nil, nil, &p
	}
	if !oddsAvailable {
		p := buildProbabilityOnlyFixture(item, "ODDS_PROVIDER_UNAVAILABLE", providerUnavailableFixtureReason(providerStatus))
		return nil, nil, &p
	}

	matchedEvents, ambiguous := matchProviderEvents(item, eventIndex)
	if ambiguous {
		p := buildProbabilityOnlyFixture(
			item,
			"AMBIGUOUS_FIXTURE_MATCH",
			fmt.Sprintf("Multiple conflicting %s events matched this fixture; excluded for safety.", providerBookmakerLabel(providerStatus)),
		)
		return nil, nil, &p
	}
	if len(matchedEvents) == 0 {
		p := buildProbabilityOnlyFixture(
			item,
			"FIXTURE_NOT_COVERED",
			fmt.Sprintf("No matching %s event was found for this fixture.", providerBookmakerLabel(providerStatus)),
		)
		return nil, nil, &p
	}

	priceIndex := indexEventsMarketPrices(matchedEvents, now, maxStaleness)
	candidates, staleExcluded, belowMinOddsExcluded := matchQualifyingCandidates(item.Markets, priceIndex, minRecommendedOdds)
	summary.OddsMatchedMarkets += len(candidates)

	if len(candidates) == 0 {
		code := "NO_MATCHED_MARKETS"
		msg := fmt.Sprintf("None of the qualifying High Probability Markets have an active %s price.", providerBookmakerLabel(providerStatus))
		if staleExcluded > 0 {
			code = "STALE_ODDS"
			msg = fmt.Sprintf("Matching %s odds were excluded because they exceeded freshness limits.", providerBookmakerLabel(providerStatus))
		} else if belowMinOddsExcluded > 0 {
			code = "BELOW_MIN_ODDS"
			msg = fmt.Sprintf("Matching %s odds were below the configured minimum odds floor (%.2f).", providerBookmakerLabel(providerStatus), minRecommendedOdds)
		}
		p := buildProbabilityOnlyFixture(item, code, msg)
		return nil, nil, &p
	}

	alignmentByKey := EvaluateFixtureAlignment(item.Markets)
	eligibleCandidates := filterAndRankByAlignment(candidates, alignmentByKey)
	if len(eligibleCandidates) == 0 {
		p := buildProbabilityOnlyFixture(
			item,
			"CONFLICTING_PREDICTIONS",
			"Qualifying markets for this fixture had material cross-market contradictions or insufficient alignment; excluded for safety.",
		)
		return nil, nil, &p
	}

	selections := selectTopTwoWithExplanations(eligibleCandidates, item.QualifyingCount, len(candidates))
	return &RecommendedFixtureCard{
		Competition:            item.Competition,
		Fixture:                item.Fixture,
		QualifyingMarketsCount: item.QualifyingCount,
		OddsMatchedCount:       len(candidates),
		Selections:             selections,
	}, eligibleCandidates, nil
}

func buildProviderStatus(snapshot odds.DayOddsSnapshot, providerErr error) RecommendedOddsProviderStatus {
	providerName := strings.TrimSpace(snapshot.Provider)
	if providerName == "" {
		providerName = sportybetdirect.ProviderName
	}
	bookmakerKey := strings.TrimSpace(snapshot.Bookmaker)
	bookmakerName := odds.BookmakerTitleSportyBetNG
	if bookmakerKey == "" {
		bookmakerKey = odds.BookmakerSportyBetNG
	}
	status := RecommendedOddsProviderStatus{
		Provider:      providerName,
		Bookmaker:     bookmakerKey,
		BookmakerName: bookmakerName,
		Status:        odds.StatusOK,
		Cached:        snapshot.Cached,
	}
	if !snapshot.FetchedAt.IsZero() {
		ts := snapshot.FetchedAt.UTC()
		status.FetchedAt = &ts
	}
	if providerErr == nil && snapshot.RefreshError == nil {
		return status
	}
	failure := snapshot.RefreshError
	if providerErr != nil {
		failure = odds.AsProviderError(providerName, providerErr)
		status.Status = failure.Status
	}
	// A failed refresh covered by a still-fresh snapshot keeps Status OK and only carries the code.
	status.Code = failure.Code
	status.Message = failure.Message
	return status
}

func providerBookmakerLabel(st RecommendedOddsProviderStatus) string {
	if strings.TrimSpace(st.BookmakerName) != "" {
		return st.BookmakerName
	}
	return odds.BookmakerTitleSportyBetNG
}

func providerUnavailableFixtureReason(st RecommendedOddsProviderStatus) string {
	label := providerBookmakerLabel(st)
	switch st.Status {
	case odds.StatusExpired:
		return fmt.Sprintf("%s subscription expired; showing probability-qualified status only.", label)
	case odds.StatusAuthFailed, odds.StatusUnconfigured:
		return fmt.Sprintf("%s authentication is unavailable; %s odds could not be verified.", st.Provider, label)
	case odds.StatusRateLimited:
		return fmt.Sprintf("%s rate limit reached; %s odds could not be verified.", st.Provider, label)
	default:
		return fmt.Sprintf("%s odds could not be refreshed (%s).", label, fallbackNonEmpty(st.Code, "unknown"))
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
	byExact    map[normalizedTeamPair][]*odds.EventOdds
	byStripped map[normalizedTeamPair][]*odds.EventOdds
}

func newOddsEventIndex(events []odds.EventOdds) *oddsEventIndex {
	idx := &oddsEventIndex{
		byExact:    make(map[normalizedTeamPair][]*odds.EventOdds, len(events)),
		byStripped: make(map[normalizedTeamPair][]*odds.EventOdds, len(events)),
	}
	for i := range events {
		ev := &events[i]
		if homeExact, awayExact := odds.NormalizeTeamName(ev.HomeTeam), odds.NormalizeTeamName(ev.AwayTeam); homeExact != "" && awayExact != "" {
			pair := normalizedTeamPair{home: homeExact, away: awayExact}
			idx.byExact[pair] = append(idx.byExact[pair], ev)
		}
		if homeStripped, awayStripped := odds.NormalizeTeamNameStripped(ev.HomeTeam), odds.NormalizeTeamNameStripped(ev.AwayTeam); homeStripped != "" && awayStripped != "" {
			pair := normalizedTeamPair{home: homeStripped, away: awayStripped}
			idx.byStripped[pair] = append(idx.byStripped[pair], ev)
		}
	}
	return idx
}

func matchProviderSingleEvent(item RecommendedFixtureInput, index *oddsEventIndex) (*odds.EventOdds, bool) {
	events, ambiguous := matchProviderEvents(item, index)
	if ambiguous || len(events) == 0 {
		return nil, ambiguous
	}
	return events[0], false
}

// matchProviderEvents matches a canonical fixture against indexed provider events.
// Multiple EventOdds sharing the same EventID
// are returned together as a single non-ambiguous match; multiple distinct EventIDs are ambiguous.
func matchProviderEvents(item RecommendedFixtureInput, index *oddsEventIndex) ([]*odds.EventOdds, bool) {
	if index == nil {
		return nil, false
	}
	homeExact, homeStripped := buildAliasSets(item.HomeAliases)
	awayExact, awayStripped := buildAliasSets(item.AwayAliases)
	dateOnly := isDateOnlyKickoffTime(item.Fixture.KickoffAt)

	if exactMatches := lookupCompatibleEvents(index.byExact, homeExact, awayExact, item.Fixture.KickoffAt, dateOnly); len(exactMatches) > 0 {
		if distinctEventIDCount(exactMatches) > 1 {
			return nil, true
		}
		return exactMatches, false
	}

	if strippedMatches := lookupCompatibleEvents(index.byStripped, homeStripped, awayStripped, item.Fixture.KickoffAt, dateOnly); len(strippedMatches) > 0 {
		if distinctEventIDCount(strippedMatches) > 1 {
			return nil, true
		}
		return strippedMatches, false
	}
	return nil, false
}

func distinctEventIDCount(events []*odds.EventOdds) int {
	if len(events) <= 1 {
		return len(events)
	}
	seen := make(map[string]struct{}, len(events))
	for _, ev := range events {
		id := strings.TrimSpace(ev.EventID)
		if id == "" {
			id = fmt.Sprintf("%p", ev)
		}
		seen[id] = struct{}{}
	}
	return len(seen)
}

func lookupCompatibleEvents(
	buckets map[normalizedTeamPair][]*odds.EventOdds,
	homeSet, awaySet map[string]bool,
	kickoffAt time.Time,
	dateOnly bool,
) []*odds.EventOdds {
	var matches []*odds.EventOdds
	var seen map[*odds.EventOdds]struct{}
	for h := range homeSet {
		for a := range awaySet {
			for _, ev := range buckets[normalizedTeamPair{home: h, away: a}] {
				if !kickoffCompatible(kickoffAt, ev.CommenceTime, dateOnly) {
					continue
				}
				if seen == nil {
					seen = make(map[*odds.EventOdds]struct{}, 2)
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
		if norm := odds.NormalizeTeamName(a); norm != "" {
			exact[norm] = true
		}
		if st := odds.NormalizeTeamNameStripped(a); st != "" {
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

func indexEventMarketPrices(ev odds.EventOdds, now time.Time, maxStaleness time.Duration) map[string]matchedOutcomePrice {
	return indexEventsMarketPrices([]*odds.EventOdds{&ev}, now, maxStaleness)
}

func indexEventsMarketPrices(events []*odds.EventOdds, now time.Time, maxStaleness time.Duration) map[string]matchedOutcomePrice {
	out := make(map[string]matchedOutcomePrice)
	for _, ev := range events {
		if ev == nil {
			continue
		}
		bkKey := strings.TrimSpace(ev.BookmakerKey)
		if bkKey == "" {
			bkKey = odds.BookmakerSportyBetNG
		}
		bkName := strings.TrimSpace(ev.BookmakerName)
		if bkName == "" {
			bkName = odds.BookmakerTitleSportyBetNG
		}
		for _, mk := range ev.Markets {
			updatedAt := mk.LastUpdate
			if updatedAt.IsZero() {
				updatedAt = ev.LastUpdate
			}
			// A price the bookmaker still offers unchanged is current, however long ago it last moved.
			confirmedAt := updatedAt
			if ev.LastRead.After(confirmedAt) {
				confirmedAt = ev.LastRead
			}
			stale := confirmedAt.IsZero() || now.UTC().Sub(confirmedAt.UTC()) > maxStaleness
			for _, oc := range mk.Outcomes {
				marketID, selKey, ok := odds.NormalizeMarketSelection(mk.Key, oc)
				if !ok {
					continue
				}
				composite := marketID + "|" + selKey
				existing, exists := out[composite]
				if !exists || (!stale && existing.Stale) || (stale == existing.Stale && oc.Price > existing.DecimalOdds) {
					out[composite] = matchedOutcomePrice{
						DecimalOdds:     oc.Price,
						UpdatedAt:       updatedAt.UTC(),
						ConfirmedAt:     confirmedAt.UTC(),
						Stale:           stale,
						BookmakerKey:    bkKey,
						BookmakerName:   bkName,
						ProviderQuoteID: oc.QuoteID,
						MarketPeriod:    oc.Period,
					}
				}
			}
		}
	}
	return out
}

func matchQualifyingCandidates(
	entries []QualifyingMarketEntry,
	priceIndex map[string]matchedOutcomePrice,
	minRecommendedOdds float64,
) ([]rankedCandidate, int, int) {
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
	belowMinOddsExcluded := 0
	minOdds := effectiveMinRecommendedOddsValue(minRecommendedOdds)
	for k, entry := range bestBySelection {
		price, ok := priceIndex[k.marketID+"|"+k.selectionKey]
		if !ok {
			continue
		}
		if price.Stale {
			staleExcluded++
			continue
		}
		if !odds.IsValidDecimalOdds(price.DecimalOdds) {
			continue
		}
		if price.DecimalOdds+thresholdEpsilon < minOdds {
			belowMinOddsExcluded++
			continue
		}
		impliedPct := math.Round((1.0/price.DecimalOdds)*10000.0) / 100.0
		evPct := math.Round(((entry.Probability*price.DecimalOdds)-1.0)*10000.0) / 100.0
		bkKey := strings.TrimSpace(price.BookmakerKey)
		if bkKey == "" {
			bkKey = odds.BookmakerSportyBetNG
		}
		bkName := strings.TrimSpace(price.BookmakerName)
		if bkName == "" {
			bkName = odds.BookmakerTitleSportyBetNG
		}
		candidates = append(candidates, rankedCandidate{
			entry:          entry,
			agreementCount: agreementCounts[k],
			decimalOdds:    price.DecimalOdds,
			bookmakerKey:   bkKey,
			bookmakerName:  bkName,
			oddsUpdatedAt:  price.ConfirmedAt,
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

	return candidates, staleExcluded, belowMinOddsExcluded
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

func sortRankedCandidatesByAlignment(candidates []rankedCandidate) {
	sort.Slice(candidates, func(i, j int) bool {
		if candidates[i].entry.Probability != candidates[j].entry.Probability {
			return candidates[i].entry.Probability > candidates[j].entry.Probability
		}
		if candidates[i].alignment.FinalAlignmentScore != candidates[j].alignment.FinalAlignmentScore {
			return candidates[i].alignment.FinalAlignmentScore > candidates[j].alignment.FinalAlignmentScore
		}
		if candidates[i].decimalOdds != candidates[j].decimalOdds {
			return candidates[i].decimalOdds > candidates[j].decimalOdds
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
			if candidates[i].entry.Probability >= candidates[fallbackIdx].entry.Probability-0.05 {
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
		bkName := strings.TrimSpace(c.bookmakerName)
		if bkName == "" {
			bkName = odds.BookmakerTitleSportyBetNG
		}
		bkKey := strings.TrimSpace(c.bookmakerKey)
		if bkKey == "" {
			bkKey = odds.BookmakerSportyBetNG
		}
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
			Bookmaker:             bkName,
			BookmakerKey:          bkKey,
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
	bkName := strings.TrimSpace(c.bookmakerName)
	if bkName == "" {
		bkName = odds.BookmakerTitleSportyBetNG
	}
	if rank == 1 {
		reasons = append(reasons, fmt.Sprintf(
			"Highest model probability (%.1f%%) among %d odds-verified qualifying %s (%s %.2f).",
			c.entry.ProbabilityPct,
			matchedCount,
			pluralMarket(matchedCount),
			bkName,
			c.decimalOdds,
		))
	} else {
		reasons = append(reasons, fmt.Sprintf(
			"Ranked #%d by model probability (%.1f%%) among %d odds-verified qualifying %s (%s %.2f).",
			rank,
			c.entry.ProbabilityPct,
			matchedCount,
			pluralMarket(matchedCount),
			bkName,
			c.decimalOdds,
		))
	}
	if c.alignment.ComparableOutcomeCount > 0 {
		if c.alignment.IndependentSourceCount > 1 {
			reasons = append(reasons, fmt.Sprintf(
				"Cross-market alignment %.0f%% (%d compatible across %d market %s, %d independent models, %d direct conflicts).",
				c.alignment.FinalAlignmentScore*100.0,
				c.alignment.CompatibleCount,
				c.alignment.SupportingFamilyCount,
				pluralFamily(c.alignment.SupportingFamilyCount),
				c.alignment.IndependentSourceCount,
				c.alignment.DirectContradictionCount,
			))
		} else {
			reasons = append(reasons, fmt.Sprintf(
				"Single-model cross-market compatibility %.0f%% (%d compatible across %d market %s, %d direct conflicts).",
				c.alignment.FinalAlignmentScore*100.0,
				c.alignment.CompatibleCount,
				c.alignment.SupportingFamilyCount,
				pluralFamily(c.alignment.SupportingFamilyCount),
				c.alignment.DirectContradictionCount,
			))
		}
	}
	if correlationPreferred {
		reasons = append(reasons, "Preferred over a closely priced correlated market to avoid duplicating the same match angle.")
	}
	if c.agreementCount > 1 {
		reasons = append(reasons, fmt.Sprintf("Supported by %d eligible production models.", c.agreementCount))
	}
	reasons = append(reasons, fmt.Sprintf(
		"%s price verified (updated %s); ranked %s of %d eligible %s for this fixture.",
		bkName,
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

func highestSelectionProbability(selections []RecommendedSelection) float64 {
	best := 0.0
	for _, s := range selections {
		if s.Probability > best {
			best = s.Probability
		}
	}
	return best
}

type featurePoolCandidate struct {
	competition      Competition
	fixture          Fixture
	qualifyingCount  int
	oddsMatchedCount int
	candidate        rankedCandidate
}

func appendFixtureToFeaturePool(
	pool []featurePoolCandidate,
	item RecommendedFixtureInput,
	oddsMatchedCount int,
	eligible []rankedCandidate,
) []featurePoolCandidate {
	for _, c := range eligible {
		pool = append(pool, featurePoolCandidate{
			competition:      item.Competition,
			fixture:          item.Fixture,
			qualifyingCount:  item.QualifyingCount,
			oddsMatchedCount: oddsMatchedCount,
			candidate:        c,
		})
	}
	return pool
}

func recommendedFeatureGroup(marketID, category string) (string, string) {
	id := strings.ToUpper(strings.TrimSpace(marketID))
	switch {
	case strings.HasPrefix(id, "TOTAL_GOALS_"), id == "EXACT_TOTAL_GOALS", id == "EXCLUDED_TOTAL_GOALS", id == "GOAL_RANGE", id == "ODD_EVEN_GOALS":
		return "TOTAL_GOALS", "Total Goals"
	case id == "BTTS", id == "SCORING_TEAMS":
		return "BTTS", "Both Teams to Score (BTTS)"
	case id == "RESULT_1X2", id == "DOUBLE_CHANCE", id == "DRAW_NO_BET", id == "HOME_NO_BET", id == "AWAY_NO_BET", id == "WINNING_MARGIN":
		return "MATCH_RESULT", "Match Result"
	case id == "TEAM_GOALS", id == "TEAM_TO_SCORE", id == "TEAM_EXACT_GOALS", id == "EXCLUDED_HOME_GOALS", id == "EXCLUDED_AWAY_GOALS", id == "TEAM_GOAL_RANGE", id == "CLEAN_SHEET", id == "WIN_TO_NIL":
		return "TEAM_GOALS", "Team Goals"
	case id == "ASIAN_GOAL_HANDICAP", id == "EUROPEAN_GOAL_HANDICAP":
		return "HANDICAP", "Handicap"
	case isCombinedMarketID(id):
		return "COMBINED", "Combined Markets"
	case id == "CORRECT_SCORE":
		return "CORRECT_SCORE", "Correct Score"
	default:
		cat := strings.TrimSpace(category)
		if cat != "" {
			return strings.ToUpper(cat), cat
		}
		return id, id
	}
}

func featureSortOrder(featureKey string) int {
	switch featureKey {
	case "MATCH_RESULT":
		return 1
	case "TOTAL_GOALS":
		return 2
	case "BTTS":
		return 3
	case "TEAM_GOALS":
		return 4
	case "HANDICAP":
		return 5
	case "COMBINED":
		return 6
	case "CORRECT_SCORE":
		return 7
	default:
		return 99
	}
}

func selectOnePickPerFeature(pool []featurePoolCandidate) []RecommendedFeaturePick {
	if len(pool) == 0 {
		return []RecommendedFeaturePick{}
	}
	type dedupKey struct {
		featureKey   string
		fixtureID    string
		marketID     string
		selectionKey string
	}
	deduped := make(map[dedupKey]featurePoolCandidate, len(pool))
	labels := make(map[string]string)
	for _, item := range pool {
		fKey, fLabel := recommendedFeatureGroup(item.candidate.entry.MarketID, item.candidate.entry.Category)
		labels[fKey] = fLabel
		dk := dedupKey{
			featureKey:   fKey,
			fixtureID:    item.fixture.ID,
			marketID:     item.candidate.entry.MarketID,
			selectionKey: item.candidate.entry.SelectionKey,
		}
		if prev, ok := deduped[dk]; !ok || item.candidate.entry.Probability > prev.candidate.entry.Probability {
			deduped[dk] = item
		}
	}

	byFeature := make(map[string][]featurePoolCandidate)
	for dk, item := range deduped {
		byFeature[dk.featureKey] = append(byFeature[dk.featureKey], item)
	}

	picks := make([]RecommendedFeaturePick, 0, len(byFeature))
	for fKey, items := range byFeature {
		sortFeaturePoolCandidates(items)
		best := items[0]
		c := best.candidate
		alCopy := c.alignment
		picks = append(picks, RecommendedFeaturePick{
			FeatureKey:            fKey,
			FeatureLabel:          labels[fKey],
			SelectionNote:         "Top qualifying prediction for this feature.",
			Competition:           best.competition,
			Fixture:               best.fixture,
			FeatureCandidateCount: len(items),
			Selection: RecommendedSelection{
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
				Bookmaker:             fallbackNonEmpty(c.bookmakerName, odds.BookmakerTitleSportyBetNG),
				BookmakerKey:          fallbackNonEmpty(c.bookmakerKey, odds.BookmakerSportyBetNG),
				OddsUpdatedAt:         c.oddsUpdatedAt,
				ImpliedProbabilityPct: c.impliedProbPct,
				EstimatedEVPct:        c.estimatedEVPct,
				RankPosition:          1,
				EligibleMarketCount:   best.qualifyingCount,
				OddsMatchedCount:      best.oddsMatchedCount,
				Reasons:               buildSelectionReasons(c, 1, best.qualifyingCount, len(items), false),
				Outcome:               c.entry.Outcome,
				Alignment:             &alCopy,
			},
		})
	}

	sort.Slice(picks, func(i, j int) bool {
		oi, oj := featureSortOrder(picks[i].FeatureKey), featureSortOrder(picks[j].FeatureKey)
		if oi != oj {
			return oi < oj
		}
		return picks[i].FeatureKey < picks[j].FeatureKey
	})
	return picks
}

func indexSelectedSnapshots(
	snapshots []RecommendationDecisionSnapshot,
) (map[string][]RecommendationDecisionSnapshot, map[string]RecommendationDecisionSnapshot) {
	standard := make(map[string][]RecommendationDecisionSnapshot)
	feature := make(map[string]RecommendationDecisionSnapshot)
	for _, snap := range snapshots {
		if snap.DecisionStatus != decisionStatusSelected {
			continue
		}
		switch snap.StrategyID {
		case strategyStandardID:
			standard[snap.FixtureID] = append(standard[snap.FixtureID], snap)
		case strategyFeaturePickID:
			prev, exists := feature[snap.FeatureKey]
			if !exists || snap.RawProbability > prev.RawProbability {
				feature[snap.FeatureKey] = snap
			}
		}
	}
	return standard, feature
}

func buildCardFromSnapshots(
	item RecommendedFixtureInput,
	snaps []RecommendationDecisionSnapshot,
	minRecommendedOdds float64,
) *RecommendedFixtureCard {
	if len(snaps) == 0 {
		return nil
	}
	minOdds := effectiveMinRecommendedOddsValue(minRecommendedOdds)
	ordered := make([]RecommendationDecisionSnapshot, 0, len(snaps))
	for _, snap := range snaps {
		if snap.DecimalOdds != nil && *snap.DecimalOdds > 0 && *snap.DecimalOdds+thresholdEpsilon < minOdds {
			continue
		}
		ordered = append(ordered, snap)
	}
	if len(ordered) == 0 {
		return nil
	}
	sort.Slice(ordered, func(i, j int) bool {
		ri, rj := snapshotRank(ordered[i]), snapshotRank(ordered[j])
		if ri != rj {
			return ri < rj
		}
		return ordered[i].RawProbability > ordered[j].RawProbability
	})
	if len(ordered) > 2 {
		ordered = ordered[:2]
	}

	selections := make([]RecommendedSelection, 0, len(ordered))
	for i, snap := range ordered {
		selections = append(selections, selectionFromSnapshot(item, snap, i+1))
	}
	return &RecommendedFixtureCard{
		Competition:            item.Competition,
		Fixture:                item.Fixture,
		QualifyingMarketsCount: item.QualifyingCount,
		OddsMatchedCount:       len(selections),
		Selections:             selections,
	}
}

func appendSnapshotFeaturePicks(
	picks []RecommendedFeaturePick,
	featureSnaps map[string]RecommendationDecisionSnapshot,
	inputByFixture map[string]RecommendedFixtureInput,
	minRecommendedOdds float64,
) []RecommendedFeaturePick {
	if len(featureSnaps) == 0 {
		return picks
	}
	minOdds := effectiveMinRecommendedOddsValue(minRecommendedOdds)
	present := make(map[string]bool, len(picks))
	for _, p := range picks {
		present[p.FeatureKey] = true
	}
	for fKey, snap := range featureSnaps {
		if present[fKey] {
			continue
		}
		if snap.DecimalOdds != nil && *snap.DecimalOdds > 0 && *snap.DecimalOdds+thresholdEpsilon < minOdds {
			continue
		}
		item, ok := inputByFixture[snap.FixtureID]
		if !ok {
			continue
		}
		sel := selectionFromSnapshot(item, snap, 1)
		_, fLabel := recommendedFeatureGroup(sel.MarketID, sel.Category)
		picks = append(picks, RecommendedFeaturePick{
			FeatureKey:            fKey,
			FeatureLabel:          fLabel,
			SelectionNote:         "Recorded pre-kickoff recommendation snapshot.",
			Competition:           item.Competition,
			Fixture:               item.Fixture,
			FeatureCandidateCount: 1,
			Selection:             sel,
		})
	}
	sort.Slice(picks, func(i, j int) bool {
		oi, oj := featureSortOrder(picks[i].FeatureKey), featureSortOrder(picks[j].FeatureKey)
		if oi != oj {
			return oi < oj
		}
		return picks[i].FeatureKey < picks[j].FeatureKey
	})
	return picks
}

func selectionFromSnapshot(
	item RecommendedFixtureInput,
	snap RecommendationDecisionSnapshot,
	defaultRank int,
) RecommendedSelection {
	entry := resolveSnapshotMarketEntry(item, snap)
	decimalOdds := 0.0
	if snap.DecimalOdds != nil && *snap.DecimalOdds > 0 {
		decimalOdds = *snap.DecimalOdds
	}
	impliedPct := 0.0
	evPct := 0.0
	if decimalOdds > 1.0 {
		impliedPct = math.Round((100.0/decimalOdds)*100.0) / 100.0
		evPct = math.Round(((entry.Probability*decimalOdds)-1.0)*10000.0) / 100.0
	}
	oddsUpdatedAt := snap.DecisionAt.UTC()
	if snap.OddsObservedAt != nil {
		oddsUpdatedAt = snap.OddsObservedAt.UTC()
	}
	rank := defaultRank
	if snap.RankingPosition != nil && *snap.RankingPosition > 0 {
		rank = *snap.RankingPosition
	}
	return RecommendedSelection{
		MarketID:              entry.MarketID,
		MarketName:            entry.MarketName,
		Category:              entry.Category,
		SelectionKey:          entry.SelectionKey,
		SelectionLabel:        entry.SelectionLabel,
		Probability:           entry.Probability,
		ProbabilityPct:        entry.ProbabilityPct,
		ThresholdPct:          entry.ThresholdPct,
		ThresholdSource:       entry.ThresholdSource,
		ModelID:               entry.ModelID,
		ModelVersion:          entry.ModelVersion,
		ForecastID:            entry.ForecastID,
		ModelAgreementCount:   1,
		DecimalOdds:           decimalOdds,
		Bookmaker:             odds.BookmakerTitleSportyBetNG,
		BookmakerKey:          odds.BookmakerSportyBetNG,
		OddsUpdatedAt:         oddsUpdatedAt,
		ImpliedProbabilityPct: impliedPct,
		EstimatedEVPct:        evPct,
		RankPosition:          rank,
		EligibleMarketCount:   max(item.QualifyingCount, 1),
		OddsMatchedCount:      1,
		Reasons:               []string{"Recorded pre-kickoff recommendation snapshot."},
		Outcome:               entry.Outcome,
	}
}

func resolveSnapshotMarketEntry(
	item RecommendedFixtureInput,
	snap RecommendationDecisionSnapshot,
) QualifyingMarketEntry {
	for _, m := range item.Markets {
		if m.ForecastID == snap.ForecastID &&
			m.ModelID == snap.ModelID &&
			m.ModelVersion == snap.ModelVersion &&
			strings.EqualFold(m.MarketID, snap.MarketID) &&
			strings.EqualFold(m.SelectionKey, snap.SelectionKey) {
			return m
		}
	}
	for _, m := range item.Markets {
		if strings.EqualFold(m.MarketID, snap.MarketID) &&
			strings.EqualFold(m.SelectionKey, snap.SelectionKey) {
			return m
		}
	}
	synthetic := QualifyingMarketEntry{
		MarketID:        snap.MarketID,
		MarketName:      snap.MarketID,
		Category:        snap.FeatureKey,
		SelectionKey:    snap.SelectionKey,
		SelectionLabel:  snap.SelectionKey,
		Probability:     snap.RawProbability,
		ProbabilityPct:  math.Round(snap.RawProbability*10000.0) / 100.0,
		ThresholdPct:    snap.ThresholdPct,
		ThresholdSource: "GLOBAL_DEFAULT",
		ModelID:         snap.ModelID,
		ModelVersion:    snap.ModelVersion,
		ForecastID:      snap.ForecastID,
		PredictedAt:     snap.DecisionAt.UTC(),
	}
	resolved, _ := ResolveHighProbabilitySettlements(
		[]QualifyingMarketEntry{synthetic},
		item.PersistedSettlements,
		fixtureSettlementContext{
			Status:           item.Fixture.Status,
			HomeScore:        item.Fixture.HomeScore,
			AwayScore:        item.Fixture.AwayScore,
			ResultScoreBasis: item.Fixture.ResultScoreBasis,
			Disputed:         item.Disputed,
			HomeTeamName:     item.Fixture.Home.Name,
			AwayTeamName:     item.Fixture.Away.Name,
		},
	)
	return resolved[0]
}

func snapshotRank(s RecommendationDecisionSnapshot) int {
	if s.RankingPosition != nil && *s.RankingPosition > 0 {
		return *s.RankingPosition
	}
	return 999
}

func effectiveMinRecommendedOddsValue(configured float64) float64 {
	if math.IsNaN(configured) || math.IsInf(configured, 0) || configured <= 0 {
		return defaultMinRecommendedOdds
	}
	return configured
}

// keepQualifiedRecommendations is the one rule deciding what a Recommended response may show:
// every selection needs a valid price at or above the floor that is either locked, or still
// offered and confirmed within maxStaleness. Fixtures left without a selection are dropped and
// the counts follow what remains.
func keepQualifiedRecommendations(
	resp RecommendedDayResponse,
	minOdds float64,
	now time.Time,
	maxStaleness time.Duration,
) RecommendedDayResponse {
	if maxStaleness <= 0 {
		maxStaleness = 6 * time.Hour
	}
	floor := effectiveMinRecommendedOddsValue(minOdds)
	resp.MinRecommendedOdds = floor

	fixtures := make([]RecommendedFixtureCard, 0, len(resp.Fixtures))
	totalRecs := 0
	for _, card := range resp.Fixtures {
		kept := make([]RecommendedSelection, 0, len(card.Selections))
		for _, sel := range card.Selections {
			if hasQualifiedOdds(sel, card.Fixture, floor, now, maxStaleness) {
				kept = append(kept, sel)
			}
		}
		if len(kept) == 0 {
			continue
		}
		card.Selections = kept
		totalRecs += len(kept)
		fixtures = append(fixtures, card)
	}
	resp.Fixtures = fixtures
	resp.Summary.RecommendedFixtures = len(fixtures)
	resp.Summary.TotalRecommendations = totalRecs

	picks := make([]RecommendedFeaturePick, 0, len(resp.FeaturePicks))
	for _, pick := range resp.FeaturePicks {
		if hasQualifiedOdds(pick.Selection, pick.Fixture, floor, now, maxStaleness) {
			picks = append(picks, pick)
		}
	}
	resp.FeaturePicks = picks

	// Games without qualified odds are counted in the summary but never sent for display.
	resp.ProbabilityOnlyFixtures = []ProbabilityOnlyFixture{}
	return resp
}

func hasQualifiedOdds(sel RecommendedSelection, fix Fixture, floor float64, now time.Time, maxStaleness time.Duration) bool {
	if !odds.IsValidDecimalOdds(sel.DecimalOdds) || sel.DecimalOdds+thresholdEpsilon < floor {
		return false
	}
	if sel.OddsLifecycleState == OddsStateLocked || !awaitingKickoff(fix, now) {
		return true
	}
	return sel.OddsLifecycleState != OddsStateTemporarilyUnavailable &&
		now.UTC().Sub(sel.OddsUpdatedAt.UTC()) <= maxStaleness
}

// awaitingKickoff reports whether the bookmaker should still be offering pre-match prices. Once a
// match starts its markets close, so the last pre-match price stands until it is locked.
func awaitingKickoff(fix Fixture, now time.Time) bool {
	switch strings.ToUpper(strings.TrimSpace(fix.Status)) {
	case "POSTPONED":
		return true
	case "SCHEDULED", "":
		return isDateOnlyKickoffTime(fix.KickoffAt) || now.UTC().Before(fix.KickoffAt.UTC())
	default:
		return false
	}
}

func sortFeaturePoolCandidates(items []featurePoolCandidate) {
	sort.Slice(items, func(i, j int) bool {
		a, b := items[i], items[j]
		if a.candidate.entry.Probability != b.candidate.entry.Probability {
			return a.candidate.entry.Probability > b.candidate.entry.Probability
		}
		if a.candidate.alignment.FinalAlignmentScore != b.candidate.alignment.FinalAlignmentScore {
			return a.candidate.alignment.FinalAlignmentScore > b.candidate.alignment.FinalAlignmentScore
		}
		if a.candidate.decimalOdds != b.candidate.decimalOdds {
			return a.candidate.decimalOdds > b.candidate.decimalOdds
		}
		if !a.fixture.KickoffAt.Equal(b.fixture.KickoffAt) {
			return a.fixture.KickoffAt.Before(b.fixture.KickoffAt)
		}
		if a.fixture.ID != b.fixture.ID {
			return a.fixture.ID < b.fixture.ID
		}
		return compareCandidateFallback(a.candidate, b.candidate)
	})
}
