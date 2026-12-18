package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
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

type evaluateRecommendedRequest struct {
	Date     string `json:"date"`
	Timezone string `json:"timezone"`
}

func (application *App) utcNow() time.Time {
	if application != nil && application.now != nil {
		return application.now().UTC()
	}
	return time.Now().UTC()
}

func (application *App) configuredProviderStatus() RecommendedOddsProviderStatus {
	name, _ := application.activeOddsProvider()
	if name == "oddfeeds" {
		return RecommendedOddsProviderStatus{
			Provider:      "oddfeeds",
			Bookmaker:     oddsrelay.DefaultBookmaker,
			BookmakerName: oddsrelay.DefaultBookTitle,
			Status:        oddsrelay.StatusOK,
		}
	}
	return RecommendedOddsProviderStatus{
		Provider:      "oddsrelay",
		Bookmaker:     oddsrelay.DefaultBookmaker,
		BookmakerName: oddsrelay.DefaultBookTitle,
		Status:        oddsrelay.StatusOK,
	}
}

func (application *App) effectiveMinRecommendedOdds(ctx context.Context) float64 {
	if application == nil || application.product == nil {
		return defaultMinRecommendedOdds
	}
	view, err := application.product.MarketThresholds(ctx)
	if err != nil {
		return defaultMinRecommendedOdds
	}
	return effectiveMinRecommendedOddsValue(view.Global.MinRecommendedOdds)
}

func (application *App) buildNonPublishedSnapshotResponse(
	ctx context.Context,
	rawDate, tzName, status, failureReason string,
	startedAt *time.Time,
) RecommendedDayResponse {
	return RecommendedDayResponse{
		Date:                      rawDate,
		Timezone:                  tzName,
		GlobalDefaultThresholdPct: 80.0,
		MinRecommendedOdds:        application.effectiveMinRecommendedOdds(ctx),
		SnapshotStatus:            status,
		EvaluationStartedAt:       startedAt,
		FailureReason:             failureReason,
		OddsProvider:              application.configuredProviderStatus(),
		Summary:                   RecommendedSummary{},
		Fixtures:                  []RecommendedFixtureCard{},
		FeaturePicks:              []RecommendedFeaturePick{},
		ProbabilityOnlyFixtures:   []ProbabilityOnlyFixture{},
	}
}

// recommendedDay handles GET /v1/recommended.
// When backed by dailyRecommendationSnapshotStore, it is strictly read-only with respect to
// evaluation and snapshot creation: it never claims a generation lock, never calls recommendation
// selection, and never creates or publishes a snapshot.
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
		application.serveReadOnlyRecommendedDay(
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

func (application *App) serveReadOnlyRecommendedDay(
	response http.ResponseWriter,
	request *http.Request,
	snapshotStore dailyRecommendationSnapshotStore,
	rawDate, tzName string,
	filters FixtureFilters,
	forceRefresh bool,
	nowUTC time.Time,
) {
	ctx := request.Context()
	bundle, err := snapshotStore.LoadActiveDailyRecommendationSnapshotState(ctx, rawDate, tzName, dailySnapshotDefaultScope)
	if err != nil {
		application.respondProduct(response, RecommendedDayResponse{}, err)
		return
	}

	if bundle == nil {
		application.respondProduct(
			response,
			application.buildNonPublishedSnapshotResponse(ctx, rawDate, tzName, SnapshotStatusNotEvaluated, "", nil),
			nil,
		)
		return
	}

	snap := bundle.Snapshot
	switch snap.GenerationStatus {
	case SnapshotStatusGenerating:
		if snap.GenerationStartedAt != nil && nowUTC.Sub(snap.GenerationStartedAt.UTC()) >= staleSnapshotGenerationTimeout {
			application.respondProduct(
				response,
				application.buildNonPublishedSnapshotResponse(
					ctx,
					rawDate,
					tzName,
					SnapshotStatusFailed,
					"Previous evaluation timed out or was interrupted. Retry evaluation explicitly.",
					snap.GenerationStartedAt,
				),
				nil,
			)
			return
		}
		application.respondProduct(
			response,
			application.buildNonPublishedSnapshotResponse(ctx, rawDate, tzName, SnapshotStatusGenerating, "", snap.GenerationStartedAt),
			nil,
		)
		return

	case SnapshotStatusFailed:
		reason := strings.TrimSpace(stringPtrValue(snap.FailureReason))
		if reason == "" {
			reason = "Previous evaluation failed."
		}
		application.respondProduct(
			response,
			application.buildNonPublishedSnapshotResponse(ctx, rawDate, tzName, SnapshotStatusFailed, reason, snap.GenerationStartedAt),
			nil,
		)
		return

	case SnapshotStatusPublished:
		if snap.IsEmpty {
			payload := BuildRecommendedDayResponseFromSnapshot(bundle, nil, application.configuredProviderStatus(), nowUTC)
			payload = applyMinRecommendedOddsFilter(payload, application.effectiveMinRecommendedOdds(ctx))
			application.respondProduct(response, payload, nil)
			return
		}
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

	default:
		application.respondProduct(
			response,
			application.buildNonPublishedSnapshotResponse(ctx, rawDate, tzName, SnapshotStatusNotEvaluated, "", nil),
			nil,
		)
		return
	}
}

// evaluateRecommendedDay handles POST /v1/recommended/evaluate.
// This is the explicit user-triggered entrypoint for evaluating a match day and publishing
// an immutable daily snapshot.
func (application *App) evaluateRecommendedDay(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")

	var body evaluateRecommendedRequest
	if request.Body != nil {
		decErr := json.NewDecoder(io.LimitReader(request.Body, 16*1024)).Decode(&body)
		if decErr != nil && !errors.Is(decErr, io.EOF) {
			application.publicError(response, http.StatusBadRequest, "invalid request body")
			return
		}
	}

	rawTZ := strings.TrimSpace(body.Timezone)
	if rawTZ == "" {
		rawTZ = request.URL.Query().Get("timezone")
	}
	location, err := parseRequestLocation(rawTZ)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "invalid timezone")
		return
	}

	nowUTC := application.utcNow()
	rawDate := strings.TrimSpace(body.Date)
	if rawDate == "" {
		rawDate = strings.TrimSpace(request.URL.Query().Get("date"))
	}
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

	snapshotStore, ok := application.product.(dailyRecommendationSnapshotStore)
	if !ok {
		application.publicError(response, http.StatusServiceUnavailable, "snapshot store unavailable")
		return
	}

	ctx := request.Context()
	tzName := location.String()

	// Fast idempotent path: if an active PUBLISHED snapshot already exists, return it immediately.
	existing, err := snapshotStore.LoadPublishedDailyRecommendationSnapshot(ctx, rawDate, tzName, dailySnapshotDefaultScope)
	if err != nil {
		application.respondProduct(response, RecommendedDayResponse{}, err)
		return
	}
	if existing != nil {
		application.respondFromPublishedSnapshot(response, ctx, snapshotStore, existing, filters, false, nowUTC)
		return
	}

	claim, err := application.claimOrWaitForPublishedSnapshot(ctx, snapshotStore, rawDate, tzName, nowUTC)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			writeJSON(response, http.StatusAccepted, application.buildNonPublishedSnapshotResponse(
				ctx,
				rawDate,
				tzName,
				SnapshotStatusGenerating,
				"",
				&nowUTC,
			))
			return
		}
		application.respondProduct(response, RecommendedDayResponse{}, err)
		return
	}
	if claim.Outcome == claimOutcomePublished && claim.Bundle != nil {
		application.respondFromPublishedSnapshot(response, ctx, snapshotStore, claim.Bundle, filters, false, nowUTC)
		return
	}

	// Claimed generation slot: capture coherent cutoff timestamp, evaluate once, persist atomically, and publish.
	dataCutoffAt := application.utcNow()
	dayInput, dayInputErr, snapshot, providerErr := application.fetchRecommendedInputs(ctx, filters, true)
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
		dataCutoffAt,
		application.config.OddsRelayMaxStaleness,
	)
	if providerErr != nil {
		// Never publish an empty/degraded snapshot when the odds provider failed; mark FAILED for explicit retry.
		_ = snapshotStore.MarkDailyRecommendationGenerationFailed(ctx, claim.SnapshotID, claim.Attempt, providerErr.Error())
		application.enqueueOddsQuotes(BuildRecommendationOddsQuotes(
			dayInput, snapshot, providerErr, dataCutoffAt, application.config.OddsRelayMaxStaleness,
		))
		payload.SnapshotStatus = SnapshotStatusFailed
		payload.FailureReason = providerErr.Error()
		payload.EvaluationStartedAt = &nowUTC
		application.respondProduct(response, payload, nil)
		return
	}

	publishedAt := application.utcNow()
	header, items, oddsStates := BuildDailySnapshotRecords(claim.SnapshotID, dayInput, payload, dataCutoffAt, publishedAt)
	header.DataCutoffAt = &dataCutoffAt
	header.EvaluationTrigger = EvaluationTriggerExplicitUser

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

	application.enqueueDecisionSnapshots(BuildRecommendedDecisionSnapshots(dayInput, payload, dataCutoffAt))
	application.enqueueOddsQuotes(BuildRecommendationOddsQuotes(
		dayInput, snapshot, providerErr, dataCutoffAt, application.config.OddsRelayMaxStaleness,
	))

	opStates, _ := snapshotStore.LoadFixtureOperationalStates(ctx, uniqueFixtureIDsFromBundle(publishedBundle))
	finalResp := BuildRecommendedDayResponseFromSnapshot(publishedBundle, opStates, payload.OddsProvider, publishedAt)
	finalResp = applyMinRecommendedOddsFilter(finalResp, application.effectiveMinRecommendedOdds(ctx))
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
	payload = applyMinRecommendedOddsFilter(payload, application.effectiveMinRecommendedOdds(ctx))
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
