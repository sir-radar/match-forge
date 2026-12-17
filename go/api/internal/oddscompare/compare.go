package oddscompare

import (
	"fmt"
	"math"
	"sort"
	"strings"
	"time"

	"football-forecasting/go/api/internal/oddfeeds"
	"football-forecasting/go/api/internal/oddsrelay"
)

const kickoffTolerance = 90 * time.Minute

// MatchOutcome classifies how a canonical MatchForge fixture matched a provider feed.
type MatchOutcome string

const (
	MatchExactCanonical   MatchOutcome = "EXACT_CANONICAL"
	MatchContextualAlias  MatchOutcome = "CONTEXTUAL_ALIAS"
	MatchUnmatched        MatchOutcome = "UNMATCHED"
	MatchAmbiguous        MatchOutcome = "AMBIGUOUS"
	MatchRejectedConflict MatchOutcome = "REJECTED_CONFLICT"
)

// TargetFixture represents one canonical MatchForge pre-match fixture.
type TargetFixture struct {
	FixtureID       string    `json:"fixture_id"`
	MatchdayDate    string    `json:"matchday_date"`
	CompetitionID   string    `json:"competition_id"`
	CompetitionName string    `json:"competition_name"`
	CountryName     string    `json:"country_name"`
	KickoffAtUTC    time.Time `json:"kickoff_at_utc"`
	HomeTeamID      string    `json:"home_team_id"`
	HomeTeamName    string    `json:"home_team_name"`
	HomeAliases     []string  `json:"home_aliases"`
	AwayTeamID      string    `json:"away_team_id"`
	AwayTeamName    string    `json:"away_team_name"`
	AwayAliases     []string  `json:"away_aliases"`
}

// FixtureMatchRecord captures the outcome of matching one TargetFixture against one provider.
type FixtureMatchRecord struct {
	FixtureID      string       `json:"fixture_id"`
	Provider       string       `json:"provider"`
	Outcome        MatchOutcome `json:"outcome"`
	ProviderIDs    []string     `json:"provider_event_ids,omitempty"`
	RejectionNote  string       `json:"rejection_note,omitempty"`
	BookmakerKeys  []string     `json:"bookmaker_keys,omitempty"`
	BookmakerNames []string     `json:"bookmaker_names,omitempty"`
}

// CoverageSummary reports fixture coverage for both providers over the same denominator.
type CoverageSummary struct {
	TotalTargetFixtures int     `json:"total_target_fixtures"`
	OddsRelayFound      int     `json:"oddsrelay_found"`
	OddFeedsFound       int     `json:"oddfeeds_found"`
	BothMatched         int     `json:"both_matched"`
	OddsRelayOnly       int     `json:"oddsrelay_only"`
	OddFeedsOnly        int     `json:"oddfeeds_only"`
	UnmatchedBoth       int     `json:"unmatched_both"`
	OddsRelayAmbiguous  int     `json:"oddsrelay_ambiguous"`
	OddFeedsAmbiguous   int     `json:"oddfeeds_ambiguous"`
	OddsRelayRejected   int     `json:"oddsrelay_rejected"`
	OddFeedsRejected    int     `json:"oddfeeds_rejected"`
	OddsRelayPct        float64 `json:"oddsrelay_coverage_pct"`
	OddFeedsPct         float64 `json:"oddfeeds_coverage_pct"`
}

// BookmakerCoverage summarizes availability per (provider, bookmaker).
type BookmakerCoverage struct {
	Provider            string   `json:"provider"`
	BookmakerKey        string   `json:"bookmaker_key"`
	BookmakerName       string   `json:"bookmaker_name"`
	FixturesWithQuotes  int      `json:"fixtures_with_quotes"`
	Competitions        []string `json:"competitions"`
	TeamGoalsFixtures   int      `json:"team_goals_fixtures"`
	HomeU35Fixtures     int      `json:"home_u35_fixtures"`
	HomeU45Fixtures     int      `json:"home_u45_fixtures"`
	AwayU35Fixtures     int      `json:"away_u35_fixtures"`
	AwayU45Fixtures     int      `json:"away_u45_fixtures"`
	MissingTeamGoalsCnt int      `json:"missing_team_goals_fixtures"`
}

// TeamGoalsLineCoverage details U3.5 and U4.5 availability for one (provider, bookmaker).
type TeamGoalsLineCoverage struct {
	Provider           string `json:"provider"`
	BookmakerKey       string `json:"bookmaker_key"`
	BookmakerName      string `json:"bookmaker_name"`
	EligibleFixtures   int    `json:"eligible_fixtures"`
	HomeU35Available   int    `json:"home_u35_available"`
	HomeU45Available   int    `json:"home_u45_available"`
	HomeBothAvailable  int    `json:"home_both_available"`
	HomeOneOnly        int    `json:"home_one_only"`
	AwayU35Available   int    `json:"away_u35_available"`
	AwayU45Available   int    `json:"away_u45_available"`
	AwayBothAvailable  int    `json:"away_both_available"`
	AwayOneOnly        int    `json:"away_one_only"`
	HomeO35Preserved   int    `json:"home_o35_preserved"`
	HomeO45Preserved   int    `json:"home_o45_preserved"`
	AwayO35Preserved   int    `json:"away_o35_preserved"`
	AwayO45Preserved   int    `json:"away_o45_preserved"`
	MissingOrUnavail   int    `json:"missing_or_unavailable"`
}

// OddsDistribution summarizes decimal prices for one (provider, bookmaker, market_id, selection_key).
type OddsDistribution struct {
	Provider                 string   `json:"provider"`
	BookmakerKey             string   `json:"bookmaker_key"`
	BookmakerName            string   `json:"bookmaker_name"`
	MarketID                 string   `json:"market_id"`
	SelectionKey             string   `json:"selection_key"`
	Count                    int      `json:"count"`
	AverageOdds              float64  `json:"average_odds"`
	MedianOdds               float64  `json:"median_odds"`
	MinOdds                  float64  `json:"min_odds"`
	MaxOdds                  float64  `json:"max_odds"`
	P10Odds                  float64  `json:"p10_odds"`
	P90Odds                  float64  `json:"p90_odds"`
	AvgImpliedProbPct        float64  `json:"avg_implied_prob_pct"`
	AvgOverroundRemovedPct   *float64 `json:"avg_overround_removed_prob_pct,omitempty"`
	OverroundPairedCount     int      `json:"overround_paired_count"`
}

// PairedPriceDiff records exact paired-bookmaker price differences (only when same bookmaker exists in both).
type PairedPriceDiff struct {
	FixtureID      string  `json:"fixture_id"`
	BookmakerName  string  `json:"bookmaker_name"`
	MarketID       string  `json:"market_id"`
	SelectionKey   string  `json:"selection_key"`
	OddsRelayPrice float64 `json:"oddsrelay_price"`
	OddFeedsPrice  float64 `json:"oddfeeds_price"`
	PriceDiff      float64 `json:"price_diff"`
}

// FreshnessStats summarizes quote age and availability lifecycle.
type FreshnessStats struct {
	Provider              string   `json:"provider"`
	QuotesEvaluated       int      `json:"quotes_evaluated"`
	AvgQuoteAgeSeconds    float64  `json:"avg_quote_age_seconds"`
	MedianQuoteAgeSeconds float64  `json:"median_quote_age_seconds"`
	AvgTimeToKickoffHours float64  `json:"avg_time_to_kickoff_hours"`
	OddsSeenChecked       int      `json:"odds_seen_checked"`
	OddsSeenLive          int      `json:"odds_seen_live"`
	OddsSeenClosed        int      `json:"odds_seen_closed"`
}

// ComparisonReport is the complete machine-readable comparison output.
type ComparisonReport struct {
	GeneratedAtUTC      time.Time               `json:"generated_at_utc"`
	WindowStartUTC      time.Time               `json:"window_start_utc"`
	WindowEndUTC        time.Time               `json:"window_end_utc"`
	TargetFixturesCount int                     `json:"target_fixtures_count"`
	OddFeedsMatchesCnt  int                     `json:"oddfeeds_discovered_matches"`
	OddsRelayEventsCnt  int                     `json:"oddsrelay_discovered_events"`
	Coverage            CoverageSummary         `json:"coverage"`
	FixtureMatches      []FixtureMatchRecord    `json:"fixture_matches"`
	Bookmakers          []BookmakerCoverage     `json:"bookmakers"`
	TeamGoalsCoverage   []TeamGoalsLineCoverage `json:"team_goals_coverage"`
	OddsDistributions   []OddsDistribution      `json:"odds_distributions"`
	PairedPriceDiffs    []PairedPriceDiff       `json:"paired_price_diffs"`
	Freshness           []FreshnessStats        `json:"freshness"`
	OddFeedsUnitsUsed   int                     `json:"oddfeeds_units_used"`
	OddFeedsRequests    int                     `json:"oddfeeds_requests_sent"`
	OddFeedsErrors      []string                `json:"oddfeeds_errors,omitempty"`
	OddsRelayError      string                  `json:"oddsrelay_error,omitempty"`
	UnknownTypeIDs      map[int]int             `json:"oddfeeds_unknown_type_ids,omitempty"`
	Conclusion          string                  `json:"conclusion"`
}

type providerQuote struct {
	Provider       string
	BookmakerKey   string
	BookmakerName  string
	Competition    string
	MarketID       string
	SelectionKey   string
	DecimalOdds    float64
	UpdatedAtUTC   time.Time
	CapturedAtUTC  time.Time
	KickoffAtUTC   time.Time
	Closed         bool
	OddsSeenLoaded bool
}

type quoteKey struct {
	fixtureID    string
	provider     string
	bookmakerKey string
	marketID     string
	selectionKey string
}

// BuildReport compares OddsRelay and OddFeeds snapshots against identical canonical fixtures.
func BuildReport(
	targets []TargetFixture,
	windowStartUTC, windowEndUTC, generatedAtUTC time.Time,
	relaySnap oddsrelay.DayOddsSnapshot,
	relayErr error,
	feedsCol oddfeeds.DayCollection,
	feedsErr error,
) ComparisonReport {
	report := ComparisonReport{
		GeneratedAtUTC:      generatedAtUTC.UTC(),
		WindowStartUTC:      windowStartUTC.UTC(),
		WindowEndUTC:        windowEndUTC.UTC(),
		TargetFixturesCount: len(targets),
		OddFeedsMatchesCnt:  len(feedsCol.Matches),
		OddsRelayEventsCnt:  len(relaySnap.Events),
		OddFeedsUnitsUsed:   feedsCol.UnitsUsed,
		OddFeedsRequests:    feedsCol.RequestsSent,
		OddFeedsErrors:      append([]string(nil), feedsCol.Errors...),
		UnknownTypeIDs:      feedsCol.UnknownTypeIDs,
	}
	if relayErr != nil {
		report.OddsRelayError = relayErr.Error()
	}
	if feedsErr != nil {
		report.OddFeedsErrors = append(report.OddFeedsErrors, feedsErr.Error())
	}

	relayByPair := indexEventsByName(relaySnap.Events)
	feedsByPair := indexEventsByName(feedsCol.Snapshot.Events)
	seenClosed := make(map[int64]bool)
	seenChecked := make(map[int64]bool)
	for id, rec := range feedsCol.OddsSeen {
		seenChecked[id] = true
		if strings.TrimSpace(rec.Closed) != "" {
			seenClosed[id] = true
		}
	}

	// Deduplicate quotes by (fixture, provider, bookmaker_key, market_id, selection_key).
	dedupQuotes := make(map[quoteKey]providerQuote)

	var cov CoverageSummary
	cov.TotalTargetFixtures = len(targets)

	for _, tf := range targets {
		relayRes := matchTargetToEvents(tf, "oddsrelay", relayByPair)
		feedsRes := matchTargetToEvents(tf, "oddfeeds", feedsByPair)
		report.FixtureMatches = append(report.FixtureMatches, relayRes.record, feedsRes.record)

		relayMatched := relayRes.record.Outcome == MatchExactCanonical || relayRes.record.Outcome == MatchContextualAlias
		feedsMatched := feedsRes.record.Outcome == MatchExactCanonical || feedsRes.record.Outcome == MatchContextualAlias

		if relayMatched {
			cov.OddsRelayFound++
		}
		if feedsMatched {
			cov.OddFeedsFound++
		}
		switch {
		case relayMatched && feedsMatched:
			cov.BothMatched++
		case relayMatched && !feedsMatched:
			cov.OddsRelayOnly++
		case !relayMatched && feedsMatched:
			cov.OddFeedsOnly++
		default:
			cov.UnmatchedBoth++
		}
		if relayRes.record.Outcome == MatchAmbiguous {
			cov.OddsRelayAmbiguous++
		}
		if feedsRes.record.Outcome == MatchAmbiguous {
			cov.OddFeedsAmbiguous++
		}
		if relayRes.record.Outcome == MatchRejectedConflict {
			cov.OddsRelayRejected++
		}
		if feedsRes.record.Outcome == MatchRejectedConflict {
			cov.OddFeedsRejected++
		}

		for _, ev := range relayRes.events {
			collectEventQuotes(tf, "oddsrelay", ev, generatedAtUTC, dedupQuotes)
		}
		for _, ev := range feedsRes.events {
			collectEventQuotes(tf, "oddfeeds", ev, generatedAtUTC, dedupQuotes)
		}
	}

	if cov.TotalTargetFixtures > 0 {
		cov.OddsRelayPct = round2(float64(cov.OddsRelayFound) * 100.0 / float64(cov.TotalTargetFixtures))
		cov.OddFeedsPct = round2(float64(cov.OddFeedsFound) * 100.0 / float64(cov.TotalTargetFixtures))
	}
	report.Coverage = cov

	allQuotes := make([]providerQuote, 0, len(dedupQuotes))
	for _, q := range dedupQuotes {
		allQuotes = append(allQuotes, q)
	}

	report.Bookmakers, report.TeamGoalsCoverage = summarizeBookmakersAndTeamGoals(targets, dedupQuotes, allQuotes)
	report.OddsDistributions = summarizeDistributions(dedupQuotes)
	report.PairedPriceDiffs = computePairedDiffs(dedupQuotes)
	report.Freshness = summarizeFreshness(allQuotes, feedsCol)
	report.Conclusion = buildConclusion(report)
	return report
}

type eventMatchResult struct {
	record FixtureMatchRecord
	events []*oddsrelay.EventOdds
}

func indexEventsByName(events []oddsrelay.EventOdds) map[string][]*oddsrelay.EventOdds {
	idx := make(map[string][]*oddsrelay.EventOdds, len(events)*2)
	for i := range events {
		ev := &events[i]
		h := oddsrelay.NormalizeTeamName(ev.HomeTeam)
		a := oddsrelay.NormalizeTeamName(ev.AwayTeam)
		if h != "" && a != "" {
			idx["exact:"+h+"|"+a] = append(idx["exact:"+h+"|"+a], ev)
		}
		hs := oddsrelay.NormalizeTeamNameStripped(ev.HomeTeam)
		as := oddsrelay.NormalizeTeamNameStripped(ev.AwayTeam)
		if hs != "" && as != "" {
			idx["strip:"+hs+"|"+as] = append(idx["strip:"+hs+"|"+as], ev)
		}
	}
	return idx
}

func matchTargetToEvents(tf TargetFixture, provider string, idx map[string][]*oddsrelay.EventOdds) eventMatchResult {
	rec := FixtureMatchRecord{FixtureID: tf.FixtureID, Provider: provider, Outcome: MatchUnmatched}
	homeCanon := oddsrelay.NormalizeTeamName(tf.HomeTeamName)
	awayCanon := oddsrelay.NormalizeTeamName(tf.AwayTeamName)

	// 1. Exact canonical match.
	if homeCanon != "" && awayCanon != "" {
		cands := idx["exact:"+homeCanon+"|"+awayCanon]
		if res, decided := evaluateCandidates(tf, rec, MatchExactCanonical, cands); decided {
			return res
		}
	}

	// 2. Contextual alias match (all approved aliases for home/away).
	aliasCands := collectAliasCandidates(tf, idx)
	if len(aliasCands) > 0 {
		if res, decided := evaluateCandidates(tf, rec, MatchContextualAlias, aliasCands); decided {
			return res
		}
	}

	// 3. Check for swapped home/away order -> explicit REJECTED_CONFLICT.
	if homeCanon != "" && awayCanon != "" {
		swapped := idx["exact:"+awayCanon+"|"+homeCanon]
		for _, ev := range swapped {
			if kickoffWithin(tf.KickoffAtUTC, ev.CommenceTime, kickoffTolerance) {
				rec.Outcome = MatchRejectedConflict
				rec.RejectionNote = "swapped home/away team order"
				rec.ProviderIDs = []string{ev.EventID}
				return eventMatchResult{record: rec}
			}
		}
	}

	return eventMatchResult{record: rec}
}

func collectAliasCandidates(tf TargetFixture, idx map[string][]*oddsrelay.EventOdds) []*oddsrelay.EventOdds {
	homeSets := make(map[string]struct{})
	awaySets := make(map[string]struct{})
	for _, h := range append([]string{tf.HomeTeamName}, tf.HomeAliases...) {
		if n := oddsrelay.NormalizeTeamName(h); n != "" {
			homeSets["exact:"+n] = struct{}{}
		}
		if s := oddsrelay.NormalizeTeamNameStripped(h); s != "" {
			homeSets["strip:"+s] = struct{}{}
		}
	}
	for _, a := range append([]string{tf.AwayTeamName}, tf.AwayAliases...) {
		if n := oddsrelay.NormalizeTeamName(a); n != "" {
			awaySets["exact:"+n] = struct{}{}
		}
		if s := oddsrelay.NormalizeTeamNameStripped(a); s != "" {
			awaySets["strip:"+s] = struct{}{}
		}
	}

	var out []*oddsrelay.EventOdds
	seen := make(map[*oddsrelay.EventOdds]struct{})
	for hk := range homeSets {
		hPrefix, hVal, _ := strings.Cut(hk, ":")
		for ak := range awaySets {
			aPrefix, aVal, _ := strings.Cut(ak, ":")
			if hPrefix != aPrefix {
				continue
			}
			for _, ev := range idx[hPrefix+":"+hVal+"|"+aVal] {
				if _, dup := seen[ev]; dup {
					continue
				}
				seen[ev] = struct{}{}
				out = append(out, ev)
			}
		}
	}
	return out
}

func evaluateCandidates(
	tf TargetFixture,
	rec FixtureMatchRecord,
	successOutcome MatchOutcome,
	cands []*oddsrelay.EventOdds,
) (eventMatchResult, bool) {
	if len(cands) == 0 {
		return eventMatchResult{}, false
	}
	var compatible []*oddsrelay.EventOdds
	var conflicted []*oddsrelay.EventOdds
	for _, ev := range cands {
		if kickoffWithin(tf.KickoffAtUTC, ev.CommenceTime, kickoffTolerance) {
			compatible = append(compatible, ev)
		} else {
			conflicted = append(conflicted, ev)
		}
	}
	if len(compatible) == 0 && len(conflicted) > 0 {
		rec.Outcome = MatchRejectedConflict
		rec.RejectionNote = fmt.Sprintf("kickoff delta exceeds %s", kickoffTolerance)
		rec.ProviderIDs = []string{conflicted[0].EventID}
		return eventMatchResult{record: rec}, true
	}

	eventIDSet := make(map[string]struct{})
	bkKeySet := make(map[string]struct{})
	bkNameSet := make(map[string]struct{})
	for _, ev := range compatible {
		eventIDSet[ev.EventID] = struct{}{}
		if ev.BookmakerKey != "" {
			bkKeySet[ev.BookmakerKey] = struct{}{}
		}
		if ev.BookmakerName != "" {
			bkNameSet[ev.BookmakerName] = struct{}{}
		}
	}
	if len(eventIDSet) > 1 {
		rec.Outcome = MatchAmbiguous
		for id := range eventIDSet {
			rec.ProviderIDs = append(rec.ProviderIDs, id)
		}
		sort.Strings(rec.ProviderIDs)
		return eventMatchResult{record: rec}, true
	}

	rec.Outcome = successOutcome
	for id := range eventIDSet {
		rec.ProviderIDs = append(rec.ProviderIDs, id)
	}
	for k := range bkKeySet {
		rec.BookmakerKeys = append(rec.BookmakerKeys, k)
	}
	for n := range bkNameSet {
		rec.BookmakerNames = append(rec.BookmakerNames, n)
	}
	sort.Strings(rec.ProviderIDs)
	sort.Strings(rec.BookmakerKeys)
	sort.Strings(rec.BookmakerNames)
	return eventMatchResult{record: rec, events: compatible}, true
}

func kickoffWithin(a, b time.Time, tol time.Duration) bool {
	diff := a.UTC().Sub(b.UTC())
	if diff < 0 {
		diff = -diff
	}
	return diff <= tol
}

func collectEventQuotes(
	tf TargetFixture,
	provider string,
	ev *oddsrelay.EventOdds,
	capturedAt time.Time,
	dest map[quoteKey]providerQuote,
) {
	bkKey := strings.TrimSpace(ev.BookmakerKey)
	if bkKey == "" {
		bkKey = oddsrelay.DefaultBookmaker
	}
	bkName := strings.TrimSpace(ev.BookmakerName)
	if bkName == "" {
		bkName = oddsrelay.DefaultBookTitle
	}
	capAt := ev.LastRead
	if capAt.IsZero() {
		capAt = capturedAt
	}

	for _, mk := range ev.Markets {
		upd := mk.LastUpdate
		if upd.IsZero() {
			upd = ev.LastUpdate
		}
		for _, oc := range mk.Outcomes {
			marketID, selKey, ok := oddsrelay.NormalizeMarketSelection(mk.Key, oc)
			if !ok {
				continue
			}
			k := quoteKey{
				fixtureID:    tf.FixtureID,
				provider:     provider,
				bookmakerKey: bkKey,
				marketID:     marketID,
				selectionKey: selKey,
			}
			existing, exists := dest[k]
			if !exists || upd.After(existing.UpdatedAtUTC) {
				dest[k] = providerQuote{
					Provider:      provider,
					BookmakerKey:  bkKey,
					BookmakerName: bkName,
					Competition:   tf.CompetitionName,
					MarketID:      marketID,
					SelectionKey:  selKey,
					DecimalOdds:   oc.Price,
					UpdatedAtUTC:  upd.UTC(),
					CapturedAtUTC: capAt.UTC(),
					KickoffAtUTC:  tf.KickoffAtUTC.UTC(),
				}
			}
		}
	}
}

func summarizeBookmakersAndTeamGoals(
	targets []TargetFixture,
	dedupQuotes map[quoteKey]providerQuote,
	allQuotes []providerQuote,
) ([]BookmakerCoverage, []TeamGoalsLineCoverage) {
	type bkID struct {
		provider     string
		bookmakerKey string
	}
	bkNames := make(map[bkID]string)
	fixturesByBk := make(map[bkID]map[string]struct{})
	compsByBk := make(map[bkID]map[string]struct{})
	selByBkFix := make(map[bkID]map[string]map[string]bool)

	for k, q := range dedupQuotes {
		id := bkID{provider: q.Provider, bookmakerKey: q.BookmakerKey}
		bkNames[id] = q.BookmakerName
		if fixturesByBk[id] == nil {
			fixturesByBk[id] = make(map[string]struct{})
			compsByBk[id] = make(map[string]struct{})
			selByBkFix[id] = make(map[string]map[string]bool)
		}
		fixturesByBk[id][k.fixtureID] = struct{}{}
		if q.Competition != "" {
			compsByBk[id][q.Competition] = struct{}{}
		}
		if selByBkFix[id][k.fixtureID] == nil {
			selByBkFix[id][k.fixtureID] = make(map[string]bool)
		}
		if q.MarketID == "TEAM_GOALS" {
			selByBkFix[id][k.fixtureID][q.SelectionKey] = true
		}
	}

	keys := make([]bkID, 0, len(bkNames))
	for id := range bkNames {
		keys = append(keys, id)
	}
	sort.Slice(keys, func(i, j int) bool {
		if keys[i].provider != keys[j].provider {
			return keys[i].provider < keys[j].provider
		}
		return keys[i].bookmakerKey < keys[j].bookmakerKey
	})

	bks := make([]BookmakerCoverage, 0, len(keys))
	tgs := make([]TeamGoalsLineCoverage, 0, len(keys))
	eligibleCount := len(targets)

	for _, id := range keys {
		comps := make([]string, 0, len(compsByBk[id]))
		for c := range compsByBk[id] {
			comps = append(comps, c)
		}
		sort.Strings(comps)

		var tgFix, hu35, hu45, au35, au45, hBoth, hOne, aBoth, aOne, ho35, ho45, ao35, ao45 int
		for _, sels := range selByBkFix[id] {
			if len(sels) > 0 {
				tgFix++
			}
			hasHU35 := sels["HOME_UNDER_3_5"]
			hasHU45 := sels["HOME_UNDER_4_5"]
			hasAU35 := sels["AWAY_UNDER_3_5"]
			hasAU45 := sels["AWAY_UNDER_4_5"]
			if hasHU35 {
				hu35++
			}
			if hasHU45 {
				hu45++
			}
			if hasHU35 && hasHU45 {
				hBoth++
			} else if hasHU35 || hasHU45 {
				hOne++
			}
			if hasAU35 {
				au35++
			}
			if hasAU45 {
				au45++
			}
			if hasAU35 && hasAU45 {
				aBoth++
			} else if hasAU35 || hasAU45 {
				aOne++
			}
			if sels["HOME_OVER_3_5"] {
				ho35++
			}
			if sels["HOME_OVER_4_5"] {
				ho45++
			}
			if sels["AWAY_OVER_3_5"] {
				ao35++
			}
			if sels["AWAY_OVER_4_5"] {
				ao45++
			}
		}

		bks = append(bks, BookmakerCoverage{
			Provider:            id.provider,
			BookmakerKey:        id.bookmakerKey,
			BookmakerName:       bkNames[id],
			FixturesWithQuotes:  len(fixturesByBk[id]),
			Competitions:        comps,
			TeamGoalsFixtures:   tgFix,
			HomeU35Fixtures:     hu35,
			HomeU45Fixtures:     hu45,
			AwayU35Fixtures:     au35,
			AwayU45Fixtures:     au45,
			MissingTeamGoalsCnt: eligibleCount - tgFix,
		})
		tgs = append(tgs, TeamGoalsLineCoverage{
			Provider:          id.provider,
			BookmakerKey:      id.bookmakerKey,
			BookmakerName:     bkNames[id],
			EligibleFixtures:  eligibleCount,
			HomeU35Available:  hu35,
			HomeU45Available:  hu45,
			HomeBothAvailable: hBoth,
			HomeOneOnly:       hOne,
			AwayU35Available:  au35,
			AwayU45Available:  au45,
			AwayBothAvailable: aBoth,
			AwayOneOnly:       aOne,
			HomeO35Preserved:  ho35,
			HomeO45Preserved:  ho45,
			AwayO35Preserved:  ao35,
			AwayO45Preserved:  ao45,
			MissingOrUnavail:  eligibleCount - tgFix,
		})
	}
	_ = allQuotes
	return bks, tgs
}

func summarizeDistributions(
	dedupQuotes map[quoteKey]providerQuote,
) []OddsDistribution {
	type distKey struct {
		provider     string
		bookmakerKey string
		marketID     string
		selectionKey string
	}
	pricesByKey := make(map[distKey][]float64)
	bkNameByKey := make(map[distKey]string)
	overroundByKey := make(map[distKey][]float64)

	for k, q := range dedupQuotes {
		dk := distKey{
			provider:     q.Provider,
			bookmakerKey: q.BookmakerKey,
			marketID:     q.MarketID,
			selectionKey: q.SelectionKey,
		}
		pricesByKey[dk] = append(pricesByKey[dk], q.DecimalOdds)
		bkNameByKey[dk] = q.BookmakerName

		// Only compute overround-removed implied probability when the opposite outcome
		// is present for the exact same fixture, provider, bookmaker, market, and line.
		if oppSel, hasOpp := oppositeSelection(q.MarketID, q.SelectionKey); hasOpp {
			oppKey := k
			oppKey.selectionKey = oppSel
			if oppQ, ok := dedupQuotes[oppKey]; ok && q.DecimalOdds > 1.0 && oppQ.DecimalOdds > 1.0 {
				p1 := 1.0 / q.DecimalOdds
				p2 := 1.0 / oppQ.DecimalOdds
				overroundByKey[dk] = append(overroundByKey[dk], (p1/(p1+p2))*100.0)
			}
		}
	}

	keys := make([]distKey, 0, len(pricesByKey))
	for k := range pricesByKey {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(i, j int) bool {
		if keys[i].provider != keys[j].provider {
			return keys[i].provider < keys[j].provider
		}
		if keys[i].bookmakerKey != keys[j].bookmakerKey {
			return keys[i].bookmakerKey < keys[j].bookmakerKey
		}
		if keys[i].marketID != keys[j].marketID {
			return keys[i].marketID < keys[j].marketID
		}
		return keys[i].selectionKey < keys[j].selectionKey
	})

	out := make([]OddsDistribution, 0, len(keys))
	for _, k := range keys {
		vals := pricesByKey[k]
		sort.Float64s(vals)
		var sum, impSum float64
		for _, v := range vals {
			sum += v
			impSum += (1.0 / v) * 100.0
		}
		dist := OddsDistribution{
			Provider:          k.provider,
			BookmakerKey:      k.bookmakerKey,
			BookmakerName:     bkNameByKey[k],
			MarketID:          k.marketID,
			SelectionKey:      k.selectionKey,
			Count:             len(vals),
			AverageOdds:       round3(sum / float64(len(vals))),
			MedianOdds:        round3(percentile(vals, 0.50)),
			MinOdds:           round3(vals[0]),
			MaxOdds:           round3(vals[len(vals)-1]),
			P10Odds:           round3(percentile(vals, 0.10)),
			P90Odds:           round3(percentile(vals, 0.90)),
			AvgImpliedProbPct: round2(impSum / float64(len(vals))),
		}
		if ov := overroundByKey[k]; len(ov) > 0 {
			var ovSum float64
			for _, x := range ov {
				ovSum += x
			}
			avgOv := round2(ovSum / float64(len(ov)))
			dist.AvgOverroundRemovedPct = &avgOv
			dist.OverroundPairedCount = len(ov)
		}
		out = append(out, dist)
	}
	return out
}

func oppositeSelection(marketID, selectionKey string) (string, bool) {
	switch {
	case strings.HasPrefix(marketID, "TOTAL_GOALS_"):
		if selectionKey == "OVER" {
			return "UNDER", true
		}
		if selectionKey == "UNDER" {
			return "OVER", true
		}
	case marketID == "BTTS":
		if selectionKey == "YES" {
			return "NO", true
		}
		if selectionKey == "NO" {
			return "YES", true
		}
	case marketID == "TEAM_GOALS":
		if strings.Contains(selectionKey, "_OVER_") {
			return strings.Replace(selectionKey, "_OVER_", "_UNDER_", 1), true
		}
		if strings.Contains(selectionKey, "_UNDER_") {
			return strings.Replace(selectionKey, "_UNDER_", "_OVER_", 1), true
		}
	}
	return "", false
}

func computePairedDiffs(
	dedupQuotes map[quoteKey]providerQuote,
) []PairedPriceDiff {
	type pairKey struct {
		fixtureID     string
		bookmakerName string
		marketID      string
		selectionKey  string
	}
	relayMap := make(map[pairKey]float64)
	feedsMap := make(map[pairKey]float64)
	for k, q := range dedupQuotes {
		pk := pairKey{
			fixtureID:     k.fixtureID,
			bookmakerName: strings.ToLower(strings.TrimSpace(q.BookmakerName)),
			marketID:      k.marketID,
			selectionKey:  k.selectionKey,
		}
		if q.Provider == "oddsrelay" {
			relayMap[pk] = q.DecimalOdds
		} else if q.Provider == "oddfeeds" {
			feedsMap[pk] = q.DecimalOdds
		}
	}
	var out []PairedPriceDiff
	for pk, rPrice := range relayMap {
		if fPrice, ok := feedsMap[pk]; ok {
			out = append(out, PairedPriceDiff{
				FixtureID:      pk.fixtureID,
				BookmakerName:  pk.bookmakerName,
				MarketID:       pk.marketID,
				SelectionKey:   pk.selectionKey,
				OddsRelayPrice: rPrice,
				OddFeedsPrice:  fPrice,
				PriceDiff:      round3(fPrice - rPrice),
			})
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].FixtureID != out[j].FixtureID {
			return out[i].FixtureID < out[j].FixtureID
		}
		return out[i].MarketID+out[i].SelectionKey < out[j].MarketID+out[j].SelectionKey
	})
	return out
}

func summarizeFreshness(allQuotes []providerQuote, feedsCol oddfeeds.DayCollection) []FreshnessStats {
	byProv := make(map[string][]providerQuote)
	for _, q := range allQuotes {
		byProv[q.Provider] = append(byProv[q.Provider], q)
	}
	provs := make([]string, 0, len(byProv))
	for p := range byProv {
		provs = append(provs, p)
	}
	sort.Strings(provs)

	out := make([]FreshnessStats, 0, len(provs))
	for _, p := range provs {
		qs := byProv[p]
		ages := make([]float64, 0, len(qs))
		var ageSum, ttkSum float64
		for _, q := range qs {
			age := q.CapturedAtUTC.Sub(q.UpdatedAtUTC).Seconds()
			if age < 0 {
				age = 0
			}
			ages = append(ages, age)
			ageSum += age
			ttkSum += q.KickoffAtUTC.Sub(q.CapturedAtUTC).Hours()
		}
		sort.Float64s(ages)
		st := FreshnessStats{
			Provider:              p,
			QuotesEvaluated:       len(qs),
			AvgQuoteAgeSeconds:    round2(ageSum / float64(len(qs))),
			MedianQuoteAgeSeconds: round2(percentile(ages, 0.50)),
			AvgTimeToKickoffHours: round2(ttkSum / float64(len(qs))),
		}
		if p == "oddfeeds" {
			st.OddsSeenChecked = len(feedsCol.OddsSeen)
			for _, rec := range feedsCol.OddsSeen {
				if strings.TrimSpace(rec.Closed) != "" {
					st.OddsSeenClosed++
				} else {
					st.OddsSeenLive++
				}
			}
		}
		out = append(out, st)
	}
	return out
}

func buildConclusion(r ComparisonReport) string {
	if r.TargetFixturesCount == 0 {
		return "No target MatchForge fixtures were available in the observation window; unable to assess OddFeeds suitability."
	}
	if len(r.OddFeedsErrors) > 0 && r.Coverage.OddFeedsFound == 0 {
		return "OddFeeds returned errors with zero matched fixtures; not yet ready to replace OddsRelay."
	}
	if r.Coverage.OddFeedsFound == 0 {
		return "OddFeeds matched zero target MatchForge fixtures in this window; further coverage evaluation is required before considering replacement."
	}
	return fmt.Sprintf(
		"OddFeeds matched %d/%d target fixtures (%.1f%%) across %d bookmaker entries using %d request units; continue accumulating prospective multi-day comparisons alongside OddsRelay (which remains primary).",
		r.Coverage.OddFeedsFound, r.TargetFixturesCount, r.Coverage.OddFeedsPct, len(r.Bookmakers), r.OddFeedsUnitsUsed,
	)
}

func percentile(sorted []float64, p float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	if len(sorted) == 1 {
		return sorted[0]
	}
	idx := p * float64(len(sorted)-1)
	lo := int(math.Floor(idx))
	hi := int(math.Ceil(idx))
	if lo == hi {
		return sorted[lo]
	}
	frac := idx - float64(lo)
	return sorted[lo]*(1-frac) + sorted[hi]*frac
}

func round2(v float64) float64 {
	return math.Round(v*100.0) / 100.0
}

func round3(v float64) float64 {
	return math.Round(v*1000.0) / 1000.0
}

// RenderMarkdown formats a concise Markdown summary of the comparison report.
func RenderMarkdown(r ComparisonReport) string {
	var b strings.Builder
	b.WriteString("# OddFeeds vs OddsRelay Comparison Report\n\n")
	b.WriteString(fmt.Sprintf("- **Generated (UTC)**: `%s`\n", r.GeneratedAtUTC.Format(time.RFC3339)))
	b.WriteString(fmt.Sprintf("- **Observation Window (UTC)**: `%s` to `%s`\n", r.WindowStartUTC.Format(time.RFC3339), r.WindowEndUTC.Format(time.RFC3339)))
	b.WriteString(fmt.Sprintf("- **Target MatchForge Fixtures**: %d\n", r.TargetFixturesCount))
	b.WriteString(fmt.Sprintf("- **OddFeeds Discovered Pre-Match Fixtures**: %d\n", r.OddFeedsMatchesCnt))
	b.WriteString(fmt.Sprintf("- **OddsRelay Discovered Events**: %d\n", r.OddsRelayEventsCnt))
	b.WriteString(fmt.Sprintf("- **OddFeeds Estimated Request Units**: %d (%d HTTP requests)\n\n", r.OddFeedsUnitsUsed, r.OddFeedsRequests))

	b.WriteString("## Fixture Coverage\n\n")
	b.WriteString("| Metric | Count |\n|---|---|\n")
	b.WriteString(fmt.Sprintf("| OddsRelay Matched | %d (%.2f%%) |\n", r.Coverage.OddsRelayFound, r.Coverage.OddsRelayPct))
	b.WriteString(fmt.Sprintf("| OddFeeds Matched | %d (%.2f%%) |\n", r.Coverage.OddFeedsFound, r.Coverage.OddFeedsPct))
	b.WriteString(fmt.Sprintf("| Matched by Both | %d |\n", r.Coverage.BothMatched))
	b.WriteString(fmt.Sprintf("| OddsRelay Only | %d |\n", r.Coverage.OddsRelayOnly))
	b.WriteString(fmt.Sprintf("| OddFeeds Only | %d |\n", r.Coverage.OddFeedsOnly))
	b.WriteString(fmt.Sprintf("| Unmatched by Both | %d |\n", r.Coverage.UnmatchedBoth))
	b.WriteString(fmt.Sprintf("| Ambiguous (OddsRelay / OddFeeds) | %d / %d |\n", r.Coverage.OddsRelayAmbiguous, r.Coverage.OddFeedsAmbiguous))
	b.WriteString(fmt.Sprintf("| Rejected Conflict (OddsRelay / OddFeeds) | %d / %d |\n\n", r.Coverage.OddsRelayRejected, r.Coverage.OddFeedsRejected))

	b.WriteString("## Bookmaker & Team-Goals Coverage\n\n")
	if len(r.TeamGoalsCoverage) == 0 {
		b.WriteString("No bookmaker quotes matched target fixtures.\n\n")
	} else {
		b.WriteString("| Provider | Bookmaker | Fixtures | H U3.5 | H U4.5 | A U3.5 | A U4.5 | Both H | Both A |\n|---|---|---:|---:|---:|---:|---:|---:|---:|\n")
		for _, tg := range r.TeamGoalsCoverage {
			b.WriteString(fmt.Sprintf("| %s | %s | %d | %d | %d | %d | %d | %d | %d |\n",
				tg.Provider, tg.BookmakerName, tg.EligibleFixtures-tg.MissingOrUnavail,
				tg.HomeU35Available, tg.HomeU45Available, tg.AwayU35Available, tg.AwayU45Available,
				tg.HomeBothAvailable, tg.AwayBothAvailable,
			))
		}
		b.WriteString("\n")
	}

	b.WriteString("## Conclusion\n\n")
	b.WriteString(r.Conclusion + "\n")
	return b.String()
}
