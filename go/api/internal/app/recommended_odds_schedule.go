package app

import (
	"context"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	"football-forecasting/go/api/internal/oddfeeds"
	"football-forecasting/go/api/internal/oddsrelay"
)

const (
	defaultOddFeedsMonthlyBudget = 900
	defaultOddFeedsLookahead     = 48 * time.Hour
)

// OddFeedsCollectionResult summarizes one bounded pre-match OddFeeds collection run.
type OddFeedsCollectionResult struct {
	TargetFixtures int    `json:"target_fixtures"`
	QuotesBuilt    int    `json:"quotes_built"`
	QuotesInserted int    `json:"quotes_inserted"`
	UnitsUsed      int    `json:"units_used"`
	MonthlyUsed    int    `json:"monthly_used"`
	MonthlyBudget  int    `json:"monthly_budget"`
	SkippedReason  string `json:"skipped_reason,omitempty"`
}

type oddFeedsCollectionStore interface {
	oddsQuoteRecorder
	MonthlyOddsProviderUnitsUsed(ctx context.Context, provider string, monthStartUTC time.Time) (int, error)
	RecordOddsProviderUsage(ctx context.Context, provider string, monthStartUTC time.Time, scope string, requestUnits, httpRequests int, status string) error
	ListUpcomingPreKickoffTargetFixtures(ctx context.Context, startUTC, endUTC time.Time, limit int) ([]TargetPreKickoffFixture, error)
}

type oddFeedsCollector interface {
	FetchDayCollection(ctx context.Context, startUTC, endUTC time.Time, opts oddfeeds.CollectionOptions) (oddfeeds.DayCollection, error)
}

// runOddFeedsCollectionSchedule periodically collects pre-match OddFeeds quotes
// when both ODDFEEDS_ENABLED=true and ODDFEEDS_COLLECTION_INTERVAL > 0.
func (application *App) runOddFeedsCollectionSchedule(ctx context.Context) {
	if !application.config.OddFeedsEnabled || application.config.OddFeedsCollectionInterval <= 0 {
		return
	}
	ticker := time.NewTicker(application.config.OddFeedsCollectionInterval)
	defer ticker.Stop()
	for ctx.Err() == nil {
		if _, err := application.CollectOddFeedsPreMatchQuotes(ctx, time.Now().UTC()); err != nil && ctx.Err() == nil && application.logger != nil {
			application.logger.Warn("OddFeeds pre-match collection failed", "error", err)
		}
		select {
		case <-ctx.Done():
		case <-ticker.C:
		}
	}
}

// CollectOddFeedsPreMatchQuotes runs one budget-guarded, idempotent pre-match
// OddFeeds collection pass and persists observations without altering active recommendations.
func (application *App) CollectOddFeedsPreMatchQuotes(ctx context.Context, now time.Time) (OddFeedsCollectionResult, error) {
	monthlyBudget := application.config.OddFeedsMonthlyBudgetUnits
	if monthlyBudget <= 0 {
		monthlyBudget = defaultOddFeedsMonthlyBudget
	}
	if !application.config.OddFeedsEnabled {
		return OddFeedsCollectionResult{
			MonthlyBudget: monthlyBudget,
			SkippedReason: "ODDFEEDS_DISABLED",
		}, nil
	}
	if strings.TrimSpace(application.config.OddFeedsAPIKey) == "" {
		return OddFeedsCollectionResult{
			MonthlyBudget: monthlyBudget,
			SkippedReason: "MISSING_API_KEY",
		}, nil
	}
	store, ok := application.product.(oddFeedsCollectionStore)
	if !ok {
		return OddFeedsCollectionResult{
			MonthlyBudget: monthlyBudget,
			SkippedReason: "STORE_UNAVAILABLE",
		}, nil
	}

	nowUTC := now.UTC()
	usedThisMonth, err := store.MonthlyOddsProviderUnitsUsed(ctx, oddfeeds.ProviderName, nowUTC)
	if err != nil {
		return OddFeedsCollectionResult{MonthlyBudget: monthlyBudget}, err
	}
	if usedThisMonth >= monthlyBudget {
		_ = store.RecordOddsProviderUsage(ctx, oddfeeds.ProviderName, nowUTC, "collection", 0, 0, "BUDGET_BLOCKED")
		return OddFeedsCollectionResult{
			MonthlyUsed:   usedThisMonth,
			MonthlyBudget: monthlyBudget,
			SkippedReason: "MONTHLY_BUDGET_REACHED",
		}, nil
	}

	remaining := monthlyBudget - usedThisMonth
	perRunCap := application.config.OddFeedsMaxRequestUnits
	if perRunCap <= 0 {
		perRunCap = oddfeeds.DefaultMaxRequestUnits
	}
	if remaining < perRunCap {
		perRunCap = remaining
	}

	client := oddfeeds.NewClient(
		true,
		application.config.OddFeedsAPIKey,
		application.config.OddFeedsBaseURL,
		perRunCap,
		application.config.OddFeedsRateLimitPerMin,
		application.config.OddFeedsBookmakerIDs,
	)
	return CollectOddFeedsWithClient(ctx, store, client, nowUTC, defaultOddFeedsLookahead, usedThisMonth, monthlyBudget)
}

// CollectOddFeedsWithClient executes one collection pass with an explicit collector and store.
func CollectOddFeedsWithClient(
	ctx context.Context,
	store oddFeedsCollectionStore,
	collector oddFeedsCollector,
	nowUTC time.Time,
	lookahead time.Duration,
	usedThisMonth, monthlyBudget int,
) (OddFeedsCollectionResult, error) {
	if lookahead <= 0 {
		lookahead = defaultOddFeedsLookahead
	}
	windowStart := nowUTC.UTC()
	windowEnd := windowStart.Add(lookahead)

	targets, err := store.ListUpcomingPreKickoffTargetFixtures(ctx, windowStart, windowEnd, 200)
	if err != nil {
		return OddFeedsCollectionResult{MonthlyUsed: usedThisMonth, MonthlyBudget: monthlyBudget}, err
	}
	if len(targets) == 0 {
		return OddFeedsCollectionResult{
			MonthlyUsed:   usedThisMonth,
			MonthlyBudget: monthlyBudget,
			SkippedReason: "NO_UPCOMING_TARGETS",
		}, nil
	}

	countries := uniqueTargetCountries(targets)
	teamSet := buildTargetTeamLookup(targets)
	col, colErr := collector.FetchDayCollection(ctx, windowStart, windowEnd, oddfeeds.CollectionOptions{
		TargetCountries: countries,
		MatchFilter: func(m oddfeeds.Match) bool {
			h := oddsrelay.NormalizeTeamName(m.Teams.Home)
			a := oddsrelay.NormalizeTeamName(m.Teams.Away)
			hs := oddsrelay.NormalizeTeamNameStripped(m.Teams.Home)
			as := oddsrelay.NormalizeTeamNameStripped(m.Teams.Away)
			return (teamSet[h] || teamSet[hs]) && (teamSet[a] || teamSet[as])
		},
		IncludeOddsSeen:   true,
		MaxOddsSeenSample: 50,
		OddTypeIDs:        oddfeeds.SupportedOddTypeIDs(),
	})

	usageStatus := "OK"
	if colErr != nil {
		usageStatus = "PARTIAL_OR_ERROR"
	}
	if col.UnitsUsed > 0 || col.RequestsSent > 0 || colErr != nil {
		_ = store.RecordOddsProviderUsage(ctx, oddfeeds.ProviderName, windowStart, "collection", col.UnitsUsed, col.RequestsSent, usageStatus)
	}

	res := OddFeedsCollectionResult{
		TargetFixtures: len(targets),
		UnitsUsed:      col.UnitsUsed,
		MonthlyUsed:    usedThisMonth + col.UnitsUsed,
		MonthlyBudget:  monthlyBudget,
	}
	if colErr != nil && len(col.Snapshot.Events) == 0 {
		return res, colErr
	}

	quotes := BuildOddFeedsQuotesFromCollection(targets, col, windowStart, 6*time.Hour)
	res.QuotesBuilt = len(quotes)
	if len(quotes) > 0 {
		inserted, perr := store.RecordRecommendationOddsQuotes(ctx, quotes)
		if perr != nil {
			return res, perr
		}
		res.QuotesInserted = inserted
	}
	return res, colErr
}

// BuildOddFeedsQuotesFromCollection builds persistent RecommendationOddsQuote rows
// (including closed-quote transitions from odds_seen) for canonical target fixtures.
func BuildOddFeedsQuotesFromCollection(
	targets []TargetPreKickoffFixture,
	col oddfeeds.DayCollection,
	capturedAt time.Time,
	maxStaleness time.Duration,
) []RecommendationOddsQuote {
	if len(targets) == 0 {
		return nil
	}
	capturedUTC := capturedAt.UTC()
	bucketUTC := capturedUTC.Truncate(oddsCaptureBucketInterval)

	entries := []QualifyingMarketEntry{
		{MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5"},
		{MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_4_5"},
		{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_3_5"},
		{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5"},
		{MarketID: "TEAM_GOALS", SelectionKey: "HOME_OVER_3_5"},
		{MarketID: "TEAM_GOALS", SelectionKey: "HOME_OVER_4_5"},
		{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_OVER_3_5"},
		{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_OVER_4_5"},
		{MarketID: "RESULT_1X2", SelectionKey: "HOME"},
		{MarketID: "RESULT_1X2", SelectionKey: "DRAW"},
		{MarketID: "RESULT_1X2", SelectionKey: "AWAY"},
		{MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER"},
		{MarketID: "TOTAL_GOALS_3_5", SelectionKey: "UNDER"},
		{MarketID: "BTTS", SelectionKey: "YES"},
		{MarketID: "BTTS", SelectionKey: "NO"},
	}

	fixtures := make([]RecommendedFixtureInput, 0, len(targets))
	targetByID := make(map[string]TargetPreKickoffFixture, len(targets))
	for _, t := range targets {
		targetByID[t.FixtureID] = t
		fixtures = append(fixtures, RecommendedFixtureInput{
			Competition: Competition{ID: t.CompetitionID, Name: t.CompetitionName, Country: t.CountryName},
			Fixture: Fixture{
				ID:        t.FixtureID,
				KickoffAt: t.KickoffAtUTC,
				Status:    "SCHEDULED",
				Home:      Team{ID: t.HomeTeamID, Name: t.HomeTeamName},
				Away:      Team{ID: t.AwayTeamID, Name: t.AwayTeamName},
			},
			HomeAliases: t.HomeAliases,
			AwayAliases: t.AwayAliases,
			Markets:     entries,
		})
	}
	dayInput := RecommendedDayInput{
		Date:     capturedUTC.Format("2006-01-02"),
		Timezone: "UTC",
		Fixtures: fixtures,
	}
	quotes := BuildRecommendationOddsQuotes(dayInput, col.Snapshot, nil, capturedUTC, maxStaleness)

	// Record closed quotes discovered via odds_seen as explicit UNAVAILABLE transitions.
	eventIndex := newOddsEventIndex(col.Snapshot.Events)
	fixtureByMatchID := make(map[int64]TargetPreKickoffFixture)
	for _, item := range fixtures {
		events, ambig := matchProviderEvents(item, eventIndex)
		if ambig || len(events) == 0 {
			continue
		}
		if mid, err := strconv.ParseInt(events[0].EventID, 10, 64); err == nil {
			fixtureByMatchID[mid] = targetByID[item.Fixture.ID]
		}
	}

	closedCode := "QUOTE_CLOSED"
	fullTime := "FULL_TIME"
	type qKey struct {
		fixtureID    string
		bookmakerKey string
		marketID     string
		selectionKey string
	}
	closedByKey := make(map[qKey]RecommendationOddsQuote)
	for _, q := range col.Quotes {
		if q.SeenClosedUTC == nil {
			continue
		}
		tf, ok := fixtureByMatchID[q.MatchID]
		if !ok {
			continue
		}
		evID := strconv.FormatInt(q.MatchID, 10)
		qid := strconv.FormatInt(q.QuoteID, 10)
		obs := q.PriceChangedAtUTC.UTC()
		closedAt := q.SeenClosedUTC.UTC()
		k := qKey{fixtureID: tf.FixtureID, bookmakerKey: q.BookmakerKey, marketID: q.MarketID, selectionKey: q.SelectionKey}
		closedByKey[k] = RecommendationOddsQuote{
			FixtureID:        tf.FixtureID,
			MatchdayDate:     tf.MatchdayDate,
			Provider:         oddfeeds.ProviderName,
			BookmakerKey:     q.BookmakerKey,
			BookmakerName:    q.BookmakerName,
			MarketID:         q.MarketID,
			SelectionKey:     q.SelectionKey,
			QuoteStatus:      quoteStatusUnavailable,
			QuoteObservedAt:  &obs,
			CapturedAt:       capturedUTC,
			CaptureBucketUTC: bucketUTC,
			ErrorCode:        &closedCode,
			ProviderEventID:  &evID,
			ProviderQuoteID:  &qid,
			MarketPeriod:     &fullTime,
			QuoteClosedAt:    &closedAt,
		}
	}
	for i := range quotes {
		k := qKey{
			fixtureID:    quotes[i].FixtureID,
			bookmakerKey: quotes[i].BookmakerKey,
			marketID:     quotes[i].MarketID,
			selectionKey: quotes[i].SelectionKey,
		}
		if closedQ, ok := closedByKey[k]; ok && quotes[i].QuoteStatus == quoteStatusMissing {
			quotes[i] = closedQ
			delete(closedByKey, k)
		}
	}
	for _, closedQ := range closedByKey {
		quotes = append(quotes, closedQ)
	}
	_ = fmt.Sprint()
	return quotes
}

func uniqueTargetCountries(targets []TargetPreKickoffFixture) []string {
	set := make(map[string]struct{})
	for _, t := range targets {
		if c := strings.TrimSpace(t.CountryName); c != "" {
			set[c] = struct{}{}
		}
	}
	out := make([]string, 0, len(set))
	for c := range set {
		out = append(out, c)
	}
	sort.Strings(out)
	return out
}

func buildTargetTeamLookup(targets []TargetPreKickoffFixture) map[string]bool {
	set := make(map[string]bool, len(targets)*4)
	for _, t := range targets {
		names := make([]string, 0, 2+len(t.HomeAliases)+len(t.AwayAliases))
		names = append(names, t.HomeTeamName, t.AwayTeamName)
		names = append(names, t.HomeAliases...)
		names = append(names, t.AwayAliases...)
		for _, name := range names {
			if n := oddsrelay.NormalizeTeamName(name); n != "" {
				set[n] = true
			}
			if s := oddsrelay.NormalizeTeamNameStripped(name); s != "" {
				set[s] = true
			}
		}
	}
	return set
}
