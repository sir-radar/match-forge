package app

import (
	"context"
	"math"
	"sort"
	"strings"
	"time"

	"football-forecasting/go/api/internal/odds"
	"football-forecasting/go/api/internal/sportybetdirect"
)

// pageOddsWait bounds how long a page view waits for bookmaker prices that are not cached yet.
const pageOddsWait = 4 * time.Second

// DetermineOddsLockReason decides whether a recommendation's pre-match odds must be
// permanently locked based on canonical fixture status, kickoff evidence, or permanent
// market closure. Scheduled kickoff time alone does not lock postponed fixtures.
func DetermineOddsLockReason(
	op LiveFixtureOperationalState,
	originalKickoffAt time.Time,
	marketClosedAt *time.Time,
	now time.Time,
) (string, bool) {
	status := strings.ToUpper(strings.TrimSpace(op.Status))
	switch status {
	case "LIVE", "IN_PLAY", "IN_PROGRESS", "HALF_TIME", "HT", "1H", "2H", "ET", "PENALTIES", "BREAK", "INTERRUPTED":
		return LockReasonFixtureStarted, true
	case "FINISHED", "AWARDED":
		return LockReasonFixtureFinished, true
	case "CANCELLED":
		return LockReasonFixtureCancelled, true
	case "ABANDONED":
		return LockReasonFixtureAbandoned, true
	case "POSTPONED":
		// Postponed/rescheduled fixtures keep their pre-match lifecycle until actual kickoff.
		return "", false
	}
	if marketClosedAt != nil {
		return LockReasonMarketPermanentlyClosed, true
	}

	effectiveKickoff := op.KickoffAt
	if effectiveKickoff.IsZero() {
		effectiveKickoff = originalKickoffAt
	}
	nowUTC := now.UTC()
	if !effectiveKickoff.IsZero() && !isDateOnlyKickoffTime(effectiveKickoff) && nowUTC.After(effectiveKickoff.UTC()) {
		if (op.MatchMinute != nil && *op.MatchMinute > 0) || op.HomeScore != nil || op.AwayScore != nil {
			return LockReasonKickoffEvidenceConfirmed, true
		}
		if nowUTC.After(effectiveKickoff.UTC().Add(delayedStatusKickoffGrace)) {
			return LockReasonKickoffElapsedUnconfirmed, true
		}
	}
	return "", false
}

// RefreshSnapshotOddsAndLocks enforces permanent odds locking and updates dynamic
// pre-match odds for open items in a published snapshot without ever invoking
// recommendation selection or altering snapshot identity.
func (application *App) RefreshSnapshotOddsAndLocks(
	ctx context.Context,
	store dailyRecommendationSnapshotStore,
	bundle *DailyRecommendationSnapshotBundle,
	opStates map[string]LiveFixtureOperationalState,
	windowStartUTC, windowEndUTC time.Time,
	now time.Time,
	maxStaleness time.Duration,
	forceRefresh bool,
) (*DailyRecommendationSnapshotBundle, RecommendedOddsProviderStatus, error) {
	if bundle == nil {
		return nil, RecommendedOddsProviderStatus{}, nil
	}
	if maxStaleness <= 0 {
		maxStaleness = 6 * time.Hour
	}
	nowUTC := now.UTC()
	mutated := false

	// Phase 1: Lock any open items whose fixture has started, finished, or closed.
	openItems := make([]DailyRecommendationItem, 0, len(bundle.Items))
	for _, item := range bundle.Items {
		oddsState := bundle.OddsByItem[item.ItemID]
		if oddsState.OddsLifecycleState == OddsStateLocked || oddsState.OddsLifecycleState == OddsStateUnavailable {
			continue
		}
		op := opStates[item.FixtureID]
		if reason, shouldLock := DetermineOddsLockReason(op, item.OriginalKickoffAt, nil, nowUTC); shouldLock {
			locked, err := store.LockRecommendationOdds(ctx, buildOddsLockInput(item, oddsState, reason, nowUTC))
			if err != nil {
				return bundle, RecommendedOddsProviderStatus{}, err
			}
			if locked {
				mutated = true
			}
			continue
		}
		openItems = append(openItems, item)
	}

	// Phase 2: If all items are locked (e.g., historical day or all matches in play/finished),
	// skip external odds provider calls completely.
	if len(openItems) == 0 {
		if mutated {
			reloaded, err := store.LoadPublishedDailyRecommendationSnapshot(
				ctx,
				bundle.Snapshot.RecommendationDate,
				bundle.Snapshot.Timezone,
				bundle.Snapshot.Scope,
			)
			if err == nil && reloaded != nil {
				bundle = reloaded
			}
		}
		status := RecommendedOddsProviderStatus{
			Provider:      fallbackNonEmpty(bundle.Snapshot.OddsProvider, sportybetdirect.ProviderName),
			Bookmaker:     fallbackNonEmpty(bundle.Snapshot.OddsBookmakerKey, odds.BookmakerSportyBetNG),
			BookmakerName: fallbackNonEmpty(bundle.Snapshot.OddsBookmakerName, odds.BookmakerTitleSportyBetNG),
			Status:        odds.StatusOK,
		}
		return bundle, status, nil
	}

	// Phase 3: Refresh odds for open pre-match items only. A page view waits briefly for a first
	// fetch; the fetch itself continues and the next view or background pass picks it up.
	oddsCtx := ctx
	if !forceRefresh {
		waitCtx, cancel := context.WithTimeout(ctx, pageOddsWait)
		defer cancel()
		oddsCtx = waitCtx
	}
	oddsSnap, providerErr := application.fetchWindowOdds(oddsCtx, windowStartUTC, windowEndUTC, nowUTC, forceRefresh)
	providerStatus := buildProviderStatus(oddsSnap, providerErr)

	open := make([]ActiveDynamicRecommendationItem, 0, len(openItems))
	for _, item := range openItems {
		open = append(open, ActiveDynamicRecommendationItem{Item: item, OddsState: bundle.OddsByItem[item.ItemID]})
	}
	var quotes []RecommendationOddsQuote
	if providerErr != nil {
		expired, err := expireStaleItemOdds(ctx, store, open, providerStatus, nowUTC, maxStaleness)
		if err != nil {
			return bundle, providerStatus, err
		}
		mutated = mutated || expired > 0
		if expired == 0 {
			// Every open pick still has a price confirmed within the staleness limit.
			providerStatus.Status = odds.StatusOK
		}
	} else {
		changed, recorded, err := refreshItemOdds(ctx, store, open, opStates, oddsSnap, nowUTC, maxStaleness)
		if err != nil {
			return bundle, providerStatus, err
		}
		mutated = mutated || changed > 0
		quotes = recorded
	}
	if len(quotes) > 0 {
		application.enqueueOddsQuotes(quotes)
	}

	if mutated {
		reloaded, err := store.LoadPublishedDailyRecommendationSnapshot(
			ctx,
			bundle.Snapshot.RecommendationDate,
			bundle.Snapshot.Timezone,
			bundle.Snapshot.Scope,
		)
		if err != nil {
			return bundle, providerStatus, err
		}
		if reloaded != nil {
			bundle = reloaded
		}
	}
	return bundle, providerStatus, nil
}

// fetchWindowOdds reads the bookmaker snapshot for one match-day window. A window that has ended
// has no pre-match prices left, so it never costs an upstream request.
func (application *App) fetchWindowOdds(
	ctx context.Context,
	startUTC, endUTC, nowUTC time.Time,
	forceRefresh bool,
) (odds.DayOddsSnapshot, error) {
	activeName, provider := application.activeOddsProvider()
	if provider == nil {
		return odds.DayOddsSnapshot{}, &odds.ProviderError{
			Status:  odds.StatusUnconfigured,
			Code:    "provider_unconfigured",
			Message: activeName + " provider is not configured",
		}
	}
	if !endUTC.After(nowUTC) {
		return odds.DayOddsSnapshot{Provider: activeName, Partial: true}, nil
	}
	return provider.FetchSoccerDayOdds(ctx, startUTC.UTC(), endUTC.UTC(), forceRefresh)
}

// expireStaleItemOdds handles a failed provider request. The failure says nothing about any one
// price, so only items whose last confirmed price is already too old become unavailable.
func expireStaleItemOdds(
	ctx context.Context,
	store dailyRecommendationSnapshotStore,
	open []ActiveDynamicRecommendationItem,
	status RecommendedOddsProviderStatus,
	nowUTC time.Time,
	maxStaleness time.Duration,
) (int, error) {
	expired := 0
	for _, entry := range open {
		observed := entry.OddsState.CurrentOddsObservedAt
		if observed != nil && nowUTC.Sub(observed.UTC()) <= maxStaleness {
			continue
		}
		if _, err := markItemUnavailable(ctx, store, entry, providerUnavailableFixtureReason(status), nowUTC); err != nil {
			return expired, err
		}
		expired++
	}
	return expired, nil
}

func markItemUnavailable(
	ctx context.Context,
	store dailyRecommendationSnapshotStore,
	entry ActiveDynamicRecommendationItem,
	note string,
	nowUTC time.Time,
) (bool, error) {
	if entry.OddsState.OddsLifecycleState == OddsStateTemporarilyUnavailable && stringPtrValue(entry.OddsState.AvailabilityNote) == note {
		return false, nil
	}
	return store.MarkRecommendationOddsTemporarilyUnavailable(ctx, entry.Item.ItemID, note, nowUTC)
}

// refreshItemOdds applies one bookmaker snapshot to the open items. It is shared by page views and
// the background pass, writes only what changed, and reports the number of changed items.
func refreshItemOdds(
	ctx context.Context,
	store dailyRecommendationSnapshotStore,
	open []ActiveDynamicRecommendationItem,
	opStates map[string]LiveFixtureOperationalState,
	snap odds.DayOddsSnapshot,
	nowUTC time.Time,
	maxStaleness time.Duration,
) (int, []RecommendationOddsQuote, error) {
	var eventIndex *oddsEventIndex
	if len(snap.Events) > 0 {
		eventIndex = newOddsEventIndex(snap.Events)
	}
	changed := 0
	quotes := make([]RecommendationOddsQuote, 0, len(open))
	for _, entry := range open {
		price, note := resolveItemPrice(entry.Item, opStates[entry.Item.FixtureID], eventIndex, snap.Partial, nowUTC, maxStaleness)
		if note != "" {
			marked, err := markItemUnavailable(ctx, store, entry, note, nowUTC)
			if err != nil {
				return changed, quotes, err
			}
			if marked {
				changed++
			}
			continue
		}
		observed := entry.OddsState.CurrentOddsObservedAt
		if price == nil || (observed != nil && !price.ConfirmedAt.After(observed.UTC())) {
			continue
		}
		updated, err := store.UpdateDynamicRecommendationOdds(ctx, buildOddsUpdate(entry.Item, *price, snap.Provider, nowUTC))
		if err != nil {
			return changed, quotes, err
		}
		if updated {
			changed++
			quotes = append(quotes, buildRefreshedQuote(entry.Item, *price, snap.Provider, nowUTC))
		}
	}
	return changed, quotes, nil
}

// resolveItemPrice finds the current price of one recommended selection. It returns a price, or a
// note when the bookmaker answered but does not offer the selection, or neither when the snapshot
// cannot tell: pages were missing, or the match has started and its markets have closed.
func resolveItemPrice(
	item DailyRecommendationItem,
	op LiveFixtureOperationalState,
	eventIndex *oddsEventIndex,
	partial bool,
	nowUTC time.Time,
	maxStaleness time.Duration,
) (*matchedOutcomePrice, string) {
	input := itemFixtureInput(item, op)
	kickoff := input.Fixture.KickoffAt
	preMatch := awaitingKickoff(input.Fixture, nowUTC)

	matched, ambiguous := matchProviderEvents(input, eventIndex)
	if ambiguous {
		return nil, "Ambiguous provider event match; retaining last known valid price."
	}
	if len(matched) == 0 {
		if partial || !preMatch {
			return nil, ""
		}
		return nil, "Temporarily unavailable from odds provider; retaining last known valid price."
	}
	composite := strings.ToUpper(strings.TrimSpace(item.MarketID)) + "|" + strings.ToUpper(strings.TrimSpace(item.SelectionKey))
	price, found := indexEventsMarketPrices(matched, nowUTC, maxStaleness)[composite]
	switch {
	case found && !kickoff.IsZero() && !isDateOnlyKickoffTime(kickoff) && price.ConfirmedAt.After(kickoff):
		return nil, "" // Never take an in-play quote as a pre-match price.
	case found && price.Stale:
		return nil, "Provider odds stale; retaining last known valid price."
	case found && odds.IsValidDecimalOdds(price.DecimalOdds):
		return &price, ""
	case !preMatch:
		return nil, ""
	default:
		return nil, "Selected market temporarily unavailable; retaining last known valid price."
	}
}

func itemFixtureInput(item DailyRecommendationItem, op LiveFixtureOperationalState) RecommendedFixtureInput {
	input := RecommendedFixtureInput{
		Competition: item.CompetitionSnapshot,
		Fixture: Fixture{
			ID:        item.FixtureID,
			KickoffAt: effectiveFixtureKickoff(item, op),
			Status:    fallbackNonEmpty(op.Status, item.FixtureSnapshot.Status),
			Home:      item.FixtureSnapshot.Home,
			Away:      item.FixtureSnapshot.Away,
		},
		HomeAliases: op.HomeAliases,
		AwayAliases: op.AwayAliases,
	}
	if len(input.HomeAliases) == 0 {
		input.HomeAliases = []string{item.HomeTeamName}
	}
	if len(input.AwayAliases) == 0 {
		input.AwayAliases = []string{item.AwayTeamName}
	}
	return input
}

func buildOddsUpdate(item DailyRecommendationItem, price matchedOutcomePrice, provider string, nowUTC time.Time) OddsUpdateInput {
	return OddsUpdateInput{
		ItemID:                       item.ItemID,
		FixtureID:                    item.FixtureID,
		MarketID:                     item.MarketID,
		SelectionKey:                 item.SelectionKey,
		DecimalOdds:                  price.DecimalOdds,
		Provider:                     fallbackNonEmpty(provider, sportybetdirect.ProviderName),
		BookmakerKey:                 fallbackNonEmpty(price.BookmakerKey, odds.BookmakerSportyBetNG),
		BookmakerName:                fallbackNonEmpty(price.BookmakerName, odds.BookmakerTitleSportyBetNG),
		QuoteObservedAt:              price.ConfirmedAt,
		UpdatedAt:                    nowUTC,
		CurrentImpliedProbabilityPct: math.Round((100.0/price.DecimalOdds)*100.0) / 100.0,
		CurrentEstimatedEVPct:        math.Round(((item.ModelProbability*price.DecimalOdds)-1.0)*10000.0) / 100.0,
	}
}

func buildRefreshedQuote(item DailyRecommendationItem, price matchedOutcomePrice, provider string, nowUTC time.Time) RecommendationOddsQuote {
	decimalOdds, observed := price.DecimalOdds, price.ConfirmedAt
	return RecommendationOddsQuote{
		FixtureID:        item.FixtureID,
		MatchdayDate:     item.RecommendationDate,
		Provider:         fallbackNonEmpty(provider, sportybetdirect.ProviderName),
		BookmakerKey:     fallbackNonEmpty(price.BookmakerKey, odds.BookmakerSportyBetNG),
		BookmakerName:    fallbackNonEmpty(price.BookmakerName, odds.BookmakerTitleSportyBetNG),
		MarketID:         item.MarketID,
		SelectionKey:     item.SelectionKey,
		QuoteStatus:      quoteStatusAvailable,
		DecimalOdds:      &decimalOdds,
		QuoteObservedAt:  &observed,
		CapturedAt:       nowUTC,
		CaptureBucketUTC: nowUTC.Truncate(oddsCaptureBucketInterval),
	}
}

func buildOddsLockInput(
	item DailyRecommendationItem,
	oddsState DailyRecommendationOddsState,
	reason string,
	nowUTC time.Time,
) OddsLockInput {
	lockedOdds := oddsState.CurrentOdds
	provider := oddsState.CurrentOddsProvider
	bkKey := oddsState.CurrentBookmakerKey
	bkName := oddsState.CurrentBookmakerName
	observed := oddsState.CurrentOddsObservedAt
	if lockedOdds == nil && item.OriginalRecommendedOdds != nil {
		lockedOdds = item.OriginalRecommendedOdds
		provider = item.OriginalOddsProvider
		bkKey = item.OriginalBookmakerKey
		bkName = item.OriginalBookmakerName
		observed = item.OriginalOddsObservedAt
	}
	var note *string
	if lockedOdds == nil {
		msg := "No valid pre-match odds were available before locking."
		note = &msg
	}
	return OddsLockInput{
		ItemID:           item.ItemID,
		FixtureID:        item.FixtureID,
		LockedOdds:       lockedOdds,
		Provider:         provider,
		BookmakerKey:     bkKey,
		BookmakerName:    bkName,
		QuoteObservedAt:  observed,
		LockedAt:         nowUTC,
		LockReason:       reason,
		AvailabilityNote: note,
	}
}

func effectiveFixtureKickoff(item DailyRecommendationItem, op LiveFixtureOperationalState) time.Time {
	if !op.KickoffAt.IsZero() {
		return op.KickoffAt.UTC()
	}
	return item.OriginalKickoffAt.UTC()
}

// RefreshActiveRecommendationOdds runs one background pass over non-locked recommendation
// items, locking any started/terminal fixtures and refreshing open dynamic prices.
func (application *App) RefreshActiveRecommendationOdds(ctx context.Context, now time.Time) (int, int, error) {
	store, ok := application.product.(dailyRecommendationSnapshotStore)
	if !ok {
		return 0, 0, nil
	}
	items, err := store.ListActiveDynamicRecommendationItems(ctx, 500)
	if err != nil || len(items) == 0 {
		return 0, 0, err
	}
	fixtureIDs := uniqueFixtureIDsFromActiveItems(items)
	opStates, err := store.LoadFixtureOperationalStates(ctx, fixtureIDs)
	if err != nil {
		return 0, 0, err
	}

	nowUTC := now.UTC()
	lockedCount := 0
	var open []ActiveDynamicRecommendationItem
	for _, entry := range items {
		op := opStates[entry.Item.FixtureID]
		if reason, shouldLock := DetermineOddsLockReason(op, entry.Item.OriginalKickoffAt, nil, nowUTC); shouldLock {
			locked, lockErr := store.LockRecommendationOdds(ctx, buildOddsLockInput(entry.Item, entry.OddsState, reason, nowUTC))
			if lockErr != nil {
				return lockedCount, 0, lockErr
			}
			if locked {
				lockedCount++
			}
			continue
		}
		open = append(open, entry)
	}
	if len(open) == 0 {
		return lockedCount, 0, nil
	}

	maxStaleness := application.config.SportyBetDirectMaxStaleness
	if maxStaleness <= 0 {
		maxStaleness = 6 * time.Hour
	}
	// Each match day uses the same window, and so the same cached snapshot, as its page.
	updatedCount := 0
	for _, day := range groupItemsByMatchday(open) {
		snap, providerErr := application.fetchWindowOdds(ctx, day.filters.Start, day.filters.End, nowUTC, false)
		if providerErr != nil {
			continue // Logged by the cache; the other days still refresh.
		}
		changed, _, refreshErr := refreshItemOdds(ctx, store, day.items, opStates, snap, nowUTC, maxStaleness)
		updatedCount += changed
		if refreshErr != nil {
			return lockedCount, updatedCount, refreshErr
		}
	}
	return lockedCount, updatedCount, nil
}

type matchdayItems struct {
	filters FixtureFilters
	items   []ActiveDynamicRecommendationItem
}

func groupItemsByMatchday(items []ActiveDynamicRecommendationItem) []*matchdayItems {
	byDay := make(map[string]*matchdayItems)
	var days []*matchdayItems
	for _, entry := range items {
		key := entry.Item.RecommendationDate + "|" + entry.Item.Timezone
		day, ok := byDay[key]
		if !ok {
			date, dateErr := time.Parse("2006-01-02", entry.Item.RecommendationDate)
			location, zoneErr := parseRequestLocation(entry.Item.Timezone)
			if dateErr != nil || zoneErr != nil {
				continue
			}
			day = &matchdayItems{}
			day.filters.setMatchday(date, location)
			byDay[key] = day
			days = append(days, day)
		}
		day.items = append(day.items, entry)
	}
	return days
}

func (application *App) runRecommendedOddsLifecycleSchedule(ctx context.Context) {
	interval := application.config.RecommendedOddsRefreshInterval
	if interval <= 0 {
		return
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for ctx.Err() == nil {
		if _, _, err := application.RefreshActiveRecommendationOdds(ctx, application.utcNow()); err != nil && ctx.Err() == nil && application.logger != nil {
			application.logger.Warn("recommended odds lifecycle refresh failed", "error", err)
		}
		select {
		case <-ctx.Done():
		case <-ticker.C:
		}
	}
}

func uniqueFixtureIDsFromBundle(bundle *DailyRecommendationSnapshotBundle) []string {
	if bundle == nil || len(bundle.Items) == 0 {
		return nil
	}
	seen := make(map[string]struct{}, len(bundle.Items))
	out := make([]string, 0, len(bundle.Items))
	for _, item := range bundle.Items {
		if _, ok := seen[item.FixtureID]; ok {
			continue
		}
		seen[item.FixtureID] = struct{}{}
		out = append(out, item.FixtureID)
	}
	return out
}

func uniqueFixtureIDsFromActiveItems(items []ActiveDynamicRecommendationItem) []string {
	seen := make(map[string]struct{}, len(items))
	out := make([]string, 0, len(items))
	for _, entry := range items {
		if _, ok := seen[entry.Item.FixtureID]; ok {
			continue
		}
		seen[entry.Item.FixtureID] = struct{}{}
		out = append(out, entry.Item.FixtureID)
	}
	return out
}

// BuildRecommendedDayResponseFromSnapshot reconstructs the HTTP payload solely from the
// immutable daily snapshot, separated odds lifecycle state, and live operational fixture status.
func BuildRecommendedDayResponseFromSnapshot(
	bundle *DailyRecommendationSnapshotBundle,
	opStates map[string]LiveFixtureOperationalState,
	providerStatus RecommendedOddsProviderStatus,
	now time.Time,
) RecommendedDayResponse {
	snap := bundle.Snapshot
	if providerStatus.Provider == "" {
		providerStatus = RecommendedOddsProviderStatus{
			Provider:      fallbackNonEmpty(snap.OddsProvider, sportybetdirect.ProviderName),
			Bookmaker:     fallbackNonEmpty(snap.OddsBookmakerKey, odds.BookmakerSportyBetNG),
			BookmakerName: fallbackNonEmpty(snap.OddsBookmakerName, odds.BookmakerTitleSportyBetNG),
			Status:        odds.StatusOK,
		}
	}

	snapStatus := snap.GenerationStatus
	if snapStatus == SnapshotStatusPublished && snap.IsEmpty {
		snapStatus = SnapshotStatusPublishedEmpty
	}

	resp := RecommendedDayResponse{
		Date:                      snap.RecommendationDate,
		Timezone:                  snap.Timezone,
		GlobalDefaultThresholdPct: snap.GlobalDefaultThresholdPct,
		PolicyVersion:             snap.PolicyVersion,
		SnapshotID:                snap.SnapshotID,
		SnapshotStatus:            snapStatus,
		EvaluationStartedAt:       snap.GenerationStartedAt,
		DataCutoffAt:              snap.DataCutoffAt,
		PublishedAt:               snap.PublishedAt,
		RevisionNumber:            snap.RevisionNumber,
		IsEmptySnapshot:           snap.IsEmpty,
		OddsProvider:              providerStatus,
		Summary: RecommendedSummary{
			TotalFixtures:              snap.TotalFixtures,
			QualifyingFixtures:         snap.QualifyingFixtures,
			RecommendedFixtures:        snap.RecommendedFixtures,
			TotalRecommendations:       snap.TotalRecommendations,
			QualifyingMarketsEvaluated: snap.QualifyingMarketsEvaluated,
			OddsMatchedMarkets:         snap.OddsMatchedMarkets,
			ProbabilityOnlyFixtures:    len(snap.ProbabilityOnlyFixtures),
		},
		Fixtures:                []RecommendedFixtureCard{},
		FeaturePicks:            []RecommendedFeaturePick{},
		ProbabilityOnlyFixtures: snap.ProbabilityOnlyFixtures,
	}
	if resp.ProbabilityOnlyFixtures == nil {
		resp.ProbabilityOnlyFixtures = []ProbabilityOnlyFixture{}
	}

	type cardGroup struct {
		order      int
		card       RecommendedFixtureCard
		selections []RecommendedSelection
	}
	cardByFixture := make(map[string]*cardGroup)

	for _, item := range bundle.Items {
		oddsState := bundle.OddsByItem[item.ItemID]
		fix := mergeOperationalFixture(item, opStates[item.FixtureID], now)
		sel := buildSelectionFromDailyItem(item, oddsState, opStates[item.FixtureID], fix)

		switch item.StrategyID {
		case strategyStandardID:
			grp, ok := cardByFixture[item.FixtureID]
			if !ok {
				grp = &cardGroup{
					order: item.FixtureRankOrder,
					card: RecommendedFixtureCard{
						Competition:            item.CompetitionSnapshot,
						Fixture:                fix,
						QualifyingMarketsCount: item.QualifyingMarketsCount,
						OddsMatchedCount:       item.OddsMatchedCount,
					},
				}
				cardByFixture[item.FixtureID] = grp
			}
			grp.selections = append(grp.selections, sel)
		case strategyFeaturePickID:
			resp.FeaturePicks = append(resp.FeaturePicks, RecommendedFeaturePick{
				FeatureKey:            item.FeatureKey,
				FeatureLabel:          item.FeatureLabel,
				SelectionNote:         fallbackNonEmpty(item.SelectionNote, "Top qualifying prediction for this feature."),
				Competition:           item.CompetitionSnapshot,
				Fixture:               fix,
				FeatureCandidateCount: max(item.FeatureCandidateCount, 1),
				Selection:             sel,
			})
		}
	}

	cards := make([]*cardGroup, 0, len(cardByFixture))
	for _, grp := range cardByFixture {
		sort.Slice(grp.selections, func(i, j int) bool {
			return grp.selections[i].RankPosition < grp.selections[j].RankPosition
		})
		grp.card.Selections = grp.selections
		cards = append(cards, grp)
	}
	sort.Slice(cards, func(i, j int) bool {
		if cards[i].order != cards[j].order {
			return cards[i].order < cards[j].order
		}
		return cards[i].card.Fixture.ID < cards[j].card.Fixture.ID
	})
	for _, grp := range cards {
		resp.Fixtures = append(resp.Fixtures, grp.card)
	}

	sort.Slice(resp.FeaturePicks, func(i, j int) bool {
		oi, oj := featureSortOrder(resp.FeaturePicks[i].FeatureKey), featureSortOrder(resp.FeaturePicks[j].FeatureKey)
		if oi != oj {
			return oi < oj
		}
		return resp.FeaturePicks[i].FeatureKey < resp.FeaturePicks[j].FeatureKey
	})
	return resp
}

func mergeOperationalFixture(
	item DailyRecommendationItem,
	op LiveFixtureOperationalState,
	now time.Time,
) Fixture {
	fix := item.FixtureSnapshot
	if fix.ID == "" {
		fix.ID = item.FixtureID
	}
	if fix.GoalScorers == nil {
		fix.GoalScorers = []LiveEvent{}
	}
	if op.FixtureID == "" {
		fix.LifecycleState, fix.RecoveryBlocker = lifecycleState(fix.Status, fix.KickoffAt, now, nil)
		return fix
	}
	fix.Status = fallbackNonEmpty(op.Status, fix.Status)
	if !op.KickoffAt.IsZero() {
		fix.KickoffAt = op.KickoffAt.UTC()
	}
	fix.HomeScore = op.HomeScore
	fix.AwayScore = op.AwayScore
	if strings.TrimSpace(op.ResultScoreBasis) != "" {
		fix.ResultScoreBasis = op.ResultScoreBasis
	}
	fix.MatchMinute = op.MatchMinute
	fix.Period = op.Period
	fix.LifecycleState, fix.RecoveryBlocker = lifecycleState(fix.Status, fix.KickoffAt, now, nil)
	return fix
}

func buildSelectionFromDailyItem(
	item DailyRecommendationItem,
	oddsState DailyRecommendationOddsState,
	op LiveFixtureOperationalState,
	fix Fixture,
) RecommendedSelection {
	displayOdds := 0.0
	bkName := fallbackNonEmpty(stringPtrValue(item.OriginalBookmakerName), odds.BookmakerTitleSportyBetNG)
	bkKey := fallbackNonEmpty(stringPtrValue(item.OriginalBookmakerKey), odds.BookmakerSportyBetNG)
	provider := fallbackNonEmpty(stringPtrValue(item.OriginalOddsProvider), sportybetdirect.ProviderName)
	updatedAt := item.PublishedAt.UTC()

	if oddsState.OddsLifecycleState == OddsStateLocked {
		if oddsState.LockedOdds != nil && *oddsState.LockedOdds > 0 {
			displayOdds = *oddsState.LockedOdds
		}
		bkName = fallbackNonEmpty(stringPtrValue(oddsState.LockedBookmakerName), bkName)
		bkKey = fallbackNonEmpty(stringPtrValue(oddsState.LockedBookmakerKey), bkKey)
		provider = fallbackNonEmpty(stringPtrValue(oddsState.LockedOddsProvider), provider)
		if oddsState.LockedOddsObservedAt != nil {
			updatedAt = oddsState.LockedOddsObservedAt.UTC()
		} else if oddsState.OddsLockedAt != nil {
			updatedAt = oddsState.OddsLockedAt.UTC()
		}
	} else if oddsState.OddsLifecycleState == OddsStateUnavailable {
		// Missing odds-state row: never fabricate a live/locked quote; keep displayOdds = 0
		// while preserving OriginalRecommendedOdds on the item metadata.
	} else {
		if oddsState.CurrentOdds != nil && *oddsState.CurrentOdds > 0 {
			displayOdds = *oddsState.CurrentOdds
		} else if item.OriginalRecommendedOdds != nil && *item.OriginalRecommendedOdds > 0 {
			displayOdds = *item.OriginalRecommendedOdds
		}
		bkName = fallbackNonEmpty(stringPtrValue(oddsState.CurrentBookmakerName), bkName)
		bkKey = fallbackNonEmpty(stringPtrValue(oddsState.CurrentBookmakerKey), bkKey)
		provider = fallbackNonEmpty(stringPtrValue(oddsState.CurrentOddsProvider), provider)
		if oddsState.CurrentOddsObservedAt != nil {
			updatedAt = oddsState.CurrentOddsObservedAt.UTC()
		}
	}

	impliedPct := 0.0
	evPct := 0.0
	if displayOdds > 1.0 {
		impliedPct = math.Round((100.0/displayOdds)*100.0) / 100.0
		evPct = math.Round(((item.ModelProbability*displayOdds)-1.0)*10000.0) / 100.0
	}

	synthetic := QualifyingMarketEntry{
		MarketID:        item.MarketID,
		MarketName:      item.MarketName,
		Category:        item.MarketCategory,
		SelectionKey:    item.SelectionKey,
		SelectionLabel:  item.SelectionLabel,
		Probability:     item.ModelProbability,
		ProbabilityPct:  item.ProbabilityPct,
		ThresholdPct:    item.ThresholdPct,
		ThresholdSource: item.ThresholdSource,
		ModelID:         item.ModelID,
		ModelVersion:    item.ModelVersion,
		ForecastID:      item.ForecastID,
		PredictedAt:     item.GeneratedAt.UTC(),
	}
	resolved, _ := ResolveHighProbabilitySettlements(
		[]QualifyingMarketEntry{synthetic},
		op.PersistedSettlements,
		fixtureSettlementContext{
			Status:           fix.Status,
			HomeScore:        fix.HomeScore,
			AwayScore:        fix.AwayScore,
			ResultScoreBasis: fix.ResultScoreBasis,
			Disputed:         op.Disputed,
			HomeTeamName:     fix.Home.Name,
			AwayTeamName:     fix.Away.Name,
		},
	)

	var currentOddsPtr *float64
	if oddsState.CurrentOdds != nil {
		v := *oddsState.CurrentOdds
		currentOddsPtr = &v
	}

	return RecommendedSelection{
		MarketID:                item.MarketID,
		MarketName:              item.MarketName,
		Category:                item.MarketCategory,
		SelectionKey:            item.SelectionKey,
		SelectionLabel:          item.SelectionLabel,
		Probability:             item.ModelProbability,
		ProbabilityPct:          item.ProbabilityPct,
		ThresholdPct:            item.ThresholdPct,
		ThresholdSource:         item.ThresholdSource,
		ModelID:                 item.ModelID,
		ModelVersion:            item.ModelVersion,
		ForecastID:              item.ForecastID,
		ModelAgreementCount:     item.ModelAgreementCount,
		DecimalOdds:             displayOdds,
		Bookmaker:               bkName,
		BookmakerKey:            bkKey,
		OddsUpdatedAt:           updatedAt,
		ImpliedProbabilityPct:   impliedPct,
		EstimatedEVPct:          evPct,
		RankPosition:            item.RankPosition,
		EligibleMarketCount:     item.EligibleMarketCount,
		OddsMatchedCount:        item.OddsMatchedCount,
		Reasons:                 append([]string(nil), item.Reasons...),
		ComparisonNote:          item.ComparisonNote,
		Outcome:                 resolved[0].Outcome,
		Alignment:               item.Alignment,
		OriginalRecommendedOdds: item.OriginalRecommendedOdds,
		CurrentOdds:             currentOddsPtr,
		LockedOdds:              oddsState.LockedOdds,
		OddsLifecycleState:      oddsState.OddsLifecycleState,
		OddsLockedAt:            oddsState.OddsLockedAt,
		OddsLockReason:          oddsState.LockReason,
		OddsAvailabilityNote:    oddsState.AvailabilityNote,
		OddsProvider:            provider,
	}
}

func fallbackNonEmpty(val, fallback string) string {
	if strings.TrimSpace(val) != "" {
		return strings.TrimSpace(val)
	}
	return fallback
}

func stringPtrValue(p *string) string {
	if p == nil {
		return ""
	}
	return *p
}
