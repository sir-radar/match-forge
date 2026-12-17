package app

import (
	"context"
	"net/http"
	"strings"
	"sync"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

const (
	snapshotWaitMaxDuration = 10 * time.Second
	snapshotWaitPollStep    = 50 * time.Millisecond
)

func (application *App) utcNow() time.Time {
	if application != nil && application.now != nil {
		return application.now().UTC()
	}
	return time.Now().UTC()
}

func (application *App) recommendedDay(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")

	location, err := parseRequestLocation(request.URL.Query().Get("timezone"))
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "invalid timezone")
		return
	}

	nowUTC := application.utcNow()
	rawDate := strings.TrimSpace(request.URL.Query().Get("date"))
	if rawDate == "" {
		rawDate = nowUTC.In(location).Format("2006-01-02")
	}
	requestedDate, err := time.Parse("2006-01-02", rawDate)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "date must use YYYY-MM-DD")
		return
	}

	filters := FixtureFilters{}
	filters.setMatchday(requestedDate, location)
	forceRefresh := strings.EqualFold(strings.TrimSpace(request.URL.Query().Get("refresh")), "true")

	if snapshotStore, ok := application.product.(dailyRecommendationSnapshotStore); ok {
		application.serveImmutableRecommendedDay(
			response,
			request,
			snapshotStore,
			rawDate,
			location.String(),
			filters,
			forceRefresh,
			nowUTC,
		)
		return
	}

	// Legacy fallback for unit test stubs that do not implement dailyRecommendationSnapshotStore.
	dayInput, dayInputErr, snapshot, providerErr := application.fetchRecommendedInputs(
		request.Context(),
		filters,
		forceRefresh,
	)
	if dayInputErr != nil {
		application.respondProduct(response, RecommendedDayResponse{}, dayInputErr)
		return
	}
	dayInput.Date = rawDate
	dayInput.Timezone = location.String()

	payload := BuildRecommendedDay(
		dayInput,
		snapshot,
		providerErr,
		nowUTC,
		application.config.OddsRelayMaxStaleness,
	)
	application.enqueueDecisionSnapshots(BuildRecommendedDecisionSnapshots(dayInput, payload, nowUTC))
	application.enqueueOddsQuotes(BuildRecommendationOddsQuotes(
		dayInput, snapshot, providerErr, nowUTC, application.config.OddsRelayMaxStaleness,
	))
	application.respondProduct(response, payload, nil)
}

func (application *App) serveImmutableRecommendedDay(
	response http.ResponseWriter,
	request *http.Request,
	snapshotStore dailyRecommendationSnapshotStore,
	rawDate, tzName string,
	filters FixtureFilters,
	forceRefresh bool,
	nowUTC time.Time,
) {
	ctx := request.Context()
	bundle, err := snapshotStore.LoadPublishedDailyRecommendationSnapshot(ctx, rawDate, tzName, dailySnapshotDefaultScope)
	if err != nil {
		application.respondProduct(response, RecommendedDayResponse{}, err)
		return
	}

	if bundle != nil {
		application.respondFromPublishedSnapshot(
			response,
			ctx,
			snapshotStore,
			bundle,
			filters,
			forceRefresh,
			nowUTC,
		)
		return
	}

	claim, err := application.claimOrWaitForPublishedSnapshot(ctx, snapshotStore, rawDate, tzName, nowUTC)
	if err != nil {
		application.respondProduct(response, RecommendedDayResponse{}, err)
		return
	}
	if claim.Outcome == claimOutcomePublished && claim.Bundle != nil {
		application.respondFromPublishedSnapshot(
			response,
			ctx,
			snapshotStore,
			claim.Bundle,
			filters,
			forceRefresh,
			nowUTC,
		)
		return
	}

	// Claimed generation slot: evaluate once, persist atomically, and publish.
	dayInput, dayInputErr, snapshot, providerErr := application.fetchRecommendedInputs(ctx, filters, forceRefresh)
	if dayInputErr != nil {
		_ = snapshotStore.MarkDailyRecommendationGenerationFailed(ctx, claim.SnapshotID, claim.Attempt, dayInputErr.Error())
		application.respondProduct(response, RecommendedDayResponse{}, dayInputErr)
		return
	}
	dayInput.Date = rawDate
	dayInput.Timezone = tzName

	payload := BuildRecommendedDay(
		dayInput,
		snapshot,
		providerErr,
		nowUTC,
		application.config.OddsRelayMaxStaleness,
	)
	if providerErr != nil {
		// Do not publish an empty/degraded snapshot when the odds provider failed; allow clean retry.
		_ = snapshotStore.MarkDailyRecommendationGenerationFailed(ctx, claim.SnapshotID, claim.Attempt, providerErr.Error())
		application.enqueueOddsQuotes(BuildRecommendationOddsQuotes(
			dayInput, snapshot, providerErr, nowUTC, application.config.OddsRelayMaxStaleness,
		))
		application.respondProduct(response, payload, nil)
		return
	}

	header, items, oddsStates := BuildDailySnapshotRecords(claim.SnapshotID, dayInput, payload, nowUTC, nowUTC)
	publishedBundle, pubErr := snapshotStore.PublishDailyRecommendationSnapshot(
		ctx,
		claim.SnapshotID,
		claim.Attempt,
		header,
		items,
		oddsStates,
	)
	if pubErr != nil {
		_ = snapshotStore.MarkDailyRecommendationGenerationFailed(ctx, claim.SnapshotID, claim.Attempt, pubErr.Error())
		application.respondProduct(response, RecommendedDayResponse{}, pubErr)
		return
	}

	application.enqueueDecisionSnapshots(BuildRecommendedDecisionSnapshots(dayInput, payload, nowUTC))
	application.enqueueOddsQuotes(BuildRecommendationOddsQuotes(
		dayInput, snapshot, providerErr, nowUTC, application.config.OddsRelayMaxStaleness,
	))

	opStates, _ := snapshotStore.LoadFixtureOperationalStates(ctx, uniqueFixtureIDsFromBundle(publishedBundle))
	finalResp := BuildRecommendedDayResponseFromSnapshot(publishedBundle, opStates, payload.OddsProvider, nowUTC)
	application.respondProduct(response, finalResp, nil)
}

func (application *App) claimOrWaitForPublishedSnapshot(
	ctx context.Context,
	snapshotStore dailyRecommendationSnapshotStore,
	rawDate, tzName string,
	nowUTC time.Time,
) (dailySnapshotClaimResult, error) {
	deadline := time.Now().Add(snapshotWaitMaxDuration)
	for {
		claim, err := snapshotStore.ClaimDailyRecommendationGeneration(
			ctx,
			rawDate,
			tzName,
			dailySnapshotDefaultScope,
			nowUTC,
			staleSnapshotGenerationTimeout,
		)
		if err != nil {
			return dailySnapshotClaimResult{}, err
		}
		if claim.Outcome != claimOutcomeWait {
			return claim, nil
		}
		if time.Now().After(deadline) {
			return dailySnapshotClaimResult{}, context.DeadlineExceeded
		}
		select {
		case <-ctx.Done():
			return dailySnapshotClaimResult{}, ctx.Err()
		case <-time.After(snapshotWaitPollStep):
		}
	}
}

func (application *App) respondFromPublishedSnapshot(
	response http.ResponseWriter,
	ctx context.Context,
	snapshotStore dailyRecommendationSnapshotStore,
	bundle *DailyRecommendationSnapshotBundle,
	filters FixtureFilters,
	forceRefresh bool,
	nowUTC time.Time,
) {
	opStates, opErr := snapshotStore.LoadFixtureOperationalStates(ctx, uniqueFixtureIDsFromBundle(bundle))
	if opErr != nil {
		opStates = map[string]LiveFixtureOperationalState{}
	}
	updatedBundle, providerStatus, refreshErr := application.RefreshSnapshotOddsAndLocks(
		ctx,
		snapshotStore,
		bundle,
		opStates,
		filters.Start.UTC(),
		filters.End.UTC(),
		nowUTC,
		application.config.OddsRelayMaxStaleness,
		forceRefresh,
	)
	if refreshErr == nil && updatedBundle != nil {
		bundle = updatedBundle
	}
	payload := BuildRecommendedDayResponseFromSnapshot(bundle, opStates, providerStatus, nowUTC)
	application.respondProduct(response, payload, nil)
}

func (application *App) fetchRecommendedInputs(
	ctx context.Context,
	filters FixtureFilters,
	forceRefresh bool,
) (RecommendedDayInput, error, oddsrelay.DayOddsSnapshot, error) {
	var (
		dayInput    RecommendedDayInput
		dayInputErr error
		snapshot    oddsrelay.DayOddsSnapshot
		providerErr error
	)

	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		dayInput, dayInputErr = application.product.RecommendedDayData(ctx, filters)
	}()

	activeName, activeProvider := application.activeOddsProvider()
	if activeProvider != nil {
		wg.Add(1)
		go func() {
			defer wg.Done()
			snapshot, providerErr = activeProvider.FetchSoccerDayOdds(
				ctx,
				filters.Start.UTC(),
				filters.End.UTC(),
				forceRefresh,
			)
		}()
	} else {
		providerErr = &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnconfigured,
			Code:    "provider_unconfigured",
			Message: activeName + " provider is not configured",
		}
	}
	wg.Wait()
	return dayInput, dayInputErr, snapshot, providerErr
}

func (application *App) activeOddsProvider() (string, oddsrelay.Provider) {
	if strings.EqualFold(strings.TrimSpace(application.config.OddsPrimaryProvider), "oddfeeds") {
		return "oddfeeds", application.oddFeeds
	}
	return "oddsrelay", application.oddsRelay
}
