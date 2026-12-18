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

	// Phase 3: Refresh odds for open pre-match items only.
	activeName, activeProvider := application.activeOddsProvider()
	var (
		oddsSnap    odds.DayOddsSnapshot
		providerErr error
	)
	if activeProvider != nil {
		oddsSnap, providerErr = activeProvider.FetchSoccerDayOdds(ctx, windowStartUTC.UTC(), windowEndUTC.UTC(), forceRefresh)
	} else {
		providerErr = &odds.ProviderError{
			Status:  odds.StatusUnconfigured,
			Code:    "provider_unconfigured",
			Message: activeName + " provider is not configured",
		}
	}
	providerStatus := buildProviderStatus(oddsSnap, providerErr)

	var eventIndex *oddsEventIndex
	if providerErr == nil && len(oddsSnap.Events) > 0 {
		eventIndex = newOddsEventIndex(oddsSnap.Events)
	}

	quotesToRecord := make([]RecommendationOddsQuote, 0, len(openItems))
	bucketUTC := nowUTC.Truncate(oddsCaptureBucketInterval)

	for _, item := range openItems {
		oddsState := bundle.OddsByItem[item.ItemID]
		if oddsState.OddsLifecycleState == OddsStateLocked || oddsState.OddsLifecycleState == OddsStateUnavailable {
			continue
		}
		op := opStates[item.FixtureID]
		effectiveKickoff := effectiveFixtureKickoff(item, op)

		if providerErr != nil {
			note := providerUnavailableFixtureReason(providerStatus)
			if ok, _ := store.MarkRecommendationOddsTemporarilyUnavailable(ctx, item.ItemID, note, nowUTC); ok {
				mutated = true
			}
			continue
		}

		fixtureInput := RecommendedFixtureInput{
			Competition: item.CompetitionSnapshot,
			Fixture: Fixture{
				ID:        item.FixtureID,
				KickoffAt: effectiveKickoff,
				Status:    fallbackNonEmpty(op.Status, item.FixtureSnapshot.Status),
				Home:      item.FixtureSnapshot.Home,
				Away:      item.FixtureSnapshot.Away,
			},
			HomeAliases: op.HomeAliases,
			AwayAliases: op.AwayAliases,
		}
		if len(fixtureInput.HomeAliases) == 0 {
			fixtureInput.HomeAliases = []string{item.HomeTeamName}
		}
		if len(fixtureInput.AwayAliases) == 0 {
			fixtureInput.AwayAliases = []string{item.AwayTeamName}
		}

		matchedEvents, ambiguous := matchProviderEvents(fixtureInput, eventIndex)
		if ambiguous || len(matchedEvents) == 0 {
			note := "Temporarily unavailable from odds provider; retaining last known valid price."
			if ambiguous {
				note = "Ambiguous provider event match; retaining last known valid price."
			}
			if ok, _ := store.MarkRecommendationOddsTemporarilyUnavailable(ctx, item.ItemID, note, nowUTC); ok {
				mutated = true
			}
			continue
		}

		priceIndex := indexEventsMarketPrices(matchedEvents, nowUTC, maxStaleness)
		composite := strings.ToUpper(strings.TrimSpace(item.MarketID)) + "|" + strings.ToUpper(strings.TrimSpace(item.SelectionKey))
		price, found := priceIndex[composite]
		if !found || price.Stale || !odds.IsValidDecimalOdds(price.DecimalOdds) || price.UpdatedAt.IsZero() {
			note := "Selected market temporarily unavailable; retaining last known valid price."
			if found && price.Stale {
				note = "Provider odds stale; retaining last known valid price."
			}
			if ok, _ := store.MarkRecommendationOddsTemporarilyUnavailable(ctx, item.ItemID, note, nowUTC); ok {
				mutated = true
			}
			continue
		}

		// Reject post-kickoff / in-play quotes if kickoff has passed.
		if !effectiveKickoff.IsZero() && !isDateOnlyKickoffTime(effectiveKickoff) && price.UpdatedAt.UTC().After(effectiveKickoff.UTC()) {
			continue
		}

		// Re-check lock state atomically in DB via conditional UPDATE.
		impliedPct := math.Round((100.0/price.DecimalOdds)*100.0) / 100.0
		evPct := math.Round(((item.ModelProbability*price.DecimalOdds)-1.0)*10000.0) / 100.0
		updated, updErr := store.UpdateDynamicRecommendationOdds(ctx, OddsUpdateInput{
			ItemID:                       item.ItemID,
			FixtureID:                    item.FixtureID,
			MarketID:                     item.MarketID,
			SelectionKey:                 item.SelectionKey,
			DecimalOdds:                  price.DecimalOdds,
			Provider:                     providerStatus.Provider,
			BookmakerKey:                 fallbackNonEmpty(price.BookmakerKey, providerStatus.Bookmaker),
			BookmakerName:                fallbackNonEmpty(price.BookmakerName, providerStatus.BookmakerName),
			QuoteObservedAt:              price.UpdatedAt.UTC(),
			UpdatedAt:                    nowUTC,
			CurrentImpliedProbabilityPct: impliedPct,
			CurrentEstimatedEVPct:        evPct,
		})
		if updErr != nil {
			return bundle, providerStatus, updErr
		}
		if updated {
			mutated = true
			oddsVal := price.DecimalOdds
			obs := price.UpdatedAt.UTC()
			quotesToRecord = append(quotesToRecord, RecommendationOddsQuote{
				FixtureID:        item.FixtureID,
				MatchdayDate:     item.RecommendationDate,
				Provider:         providerStatus.Provider,
				BookmakerKey:     fallbackNonEmpty(price.BookmakerKey, providerStatus.Bookmaker),
				BookmakerName:    fallbackNonEmpty(price.BookmakerName, providerStatus.BookmakerName),
				MarketID:         item.MarketID,
				SelectionKey:     item.SelectionKey,
				QuoteStatus:      quoteStatusAvailable,
				DecimalOdds:      &oddsVal,
				QuoteObservedAt:  &obs,
				CapturedAt:       nowUTC,
				CaptureBucketUTC: bucketUTC,
			})
		}
	}

	if len(quotesToRecord) > 0 {
		application.enqueueOddsQuotes(quotesToRecord)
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

	_, activeProvider := application.activeOddsProvider()
	if activeProvider == nil {
		return lockedCount, 0, nil
	}
	minStart := open[0].Item.OriginalKickoffAt
	maxEnd := open[0].Item.OriginalKickoffAt
	for _, entry := range open[1:] {
		if entry.Item.OriginalKickoffAt.Before(minStart) {
			minStart = entry.Item.OriginalKickoffAt
		}
		if entry.Item.OriginalKickoffAt.After(maxEnd) {
			maxEnd = entry.Item.OriginalKickoffAt
		}
	}
	snap, providerErr := activeProvider.FetchSoccerDayOdds(
		ctx,
		minStart.Add(-2*time.Hour).UTC(),
		maxEnd.Add(2*time.Hour).UTC(),
		false,
	)
	if providerErr != nil {
		return lockedCount, 0, nil
	}
	eventIndex := newOddsEventIndex(snap.Events)
	maxStaleness := application.config.SportyBetDirectMaxStaleness
	if maxStaleness <= 0 {
		maxStaleness = 6 * time.Hour
	}

	updatedCount := 0
	for _, entry := range open {
		op := opStates[entry.Item.FixtureID]
		effectiveKickoff := effectiveFixtureKickoff(entry.Item, op)
		fixInput := RecommendedFixtureInput{
			Competition: entry.Item.CompetitionSnapshot,
			Fixture: Fixture{
				ID:        entry.Item.FixtureID,
				KickoffAt: effectiveKickoff,
				Status:    fallbackNonEmpty(op.Status, entry.Item.FixtureSnapshot.Status),
				Home:      entry.Item.FixtureSnapshot.Home,
				Away:      entry.Item.FixtureSnapshot.Away,
			},
			HomeAliases: op.HomeAliases,
			AwayAliases: op.AwayAliases,
		}
		matchedEvents, ambiguous := matchProviderEvents(fixInput, eventIndex)
		if ambiguous || len(matchedEvents) == 0 {
			continue
		}
		priceIndex := indexEventsMarketPrices(matchedEvents, nowUTC, maxStaleness)
		composite := strings.ToUpper(strings.TrimSpace(entry.Item.MarketID)) + "|" + strings.ToUpper(strings.TrimSpace(entry.Item.SelectionKey))
		price, found := priceIndex[composite]
		if !found || price.Stale || !odds.IsValidDecimalOdds(price.DecimalOdds) || price.UpdatedAt.IsZero() {
			continue
		}
		if !effectiveKickoff.IsZero() && !isDateOnlyKickoffTime(effectiveKickoff) && price.UpdatedAt.UTC().After(effectiveKickoff.UTC()) {
			continue
		}
		impliedPct := math.Round((100.0/price.DecimalOdds)*100.0) / 100.0
		evPct := math.Round(((entry.Item.ModelProbability*price.DecimalOdds)-1.0)*10000.0) / 100.0
		updated, updErr := store.UpdateDynamicRecommendationOdds(ctx, OddsUpdateInput{
			ItemID:                       entry.Item.ItemID,
			FixtureID:                    entry.Item.FixtureID,
			MarketID:                     entry.Item.MarketID,
			SelectionKey:                 entry.Item.SelectionKey,
			DecimalOdds:                  price.DecimalOdds,
			Provider:                     fallbackNonEmpty(snap.Provider, sportybetdirect.ProviderName),
			BookmakerKey:                 fallbackNonEmpty(price.BookmakerKey, odds.BookmakerSportyBetNG),
			BookmakerName:                fallbackNonEmpty(price.BookmakerName, odds.BookmakerTitleSportyBetNG),
			QuoteObservedAt:              price.UpdatedAt.UTC(),
			UpdatedAt:                    nowUTC,
			CurrentImpliedProbabilityPct: impliedPct,
			CurrentEstimatedEVPct:        evPct,
		})
		if updErr == nil && updated {
			updatedCount++
		}
	}
	return lockedCount, updatedCount, nil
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
