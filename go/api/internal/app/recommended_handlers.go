package app

import (
	"context"
	"log"
	"net/http"
	"strings"
	"sync"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

func (application *App) recommendedDay(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")

	location, err := parseRequestLocation(request.URL.Query().Get("timezone"))
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "invalid timezone")
		return
	}

	rawDate := strings.TrimSpace(request.URL.Query().Get("date"))
	if rawDate == "" {
		rawDate = time.Now().In(location).Format("2006-01-02")
	}
	requestedDate, err := time.Parse("2006-01-02", rawDate)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "date must use YYYY-MM-DD")
		return
	}

	filters := FixtureFilters{}
	filters.setMatchday(requestedDate, location)

	forceRefresh := strings.EqualFold(strings.TrimSpace(request.URL.Query().Get("refresh")), "true")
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
		dayInput, dayInputErr = application.product.RecommendedDayData(request.Context(), filters)
	}()

	if application.oddsRelay != nil {
		wg.Add(1)
		go func() {
			defer wg.Done()
			snapshot, providerErr = application.oddsRelay.FetchSoccerDayOdds(
				request.Context(),
				filters.Start.UTC(),
				filters.End.UTC(),
				forceRefresh,
			)
		}()
	} else {
		providerErr = &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnconfigured,
			Code:    "provider_unconfigured",
			Message: "OddsRelay provider is not configured",
		}
	}
	wg.Wait()

	if dayInputErr != nil {
		application.respondProduct(response, RecommendedDayResponse{}, dayInputErr)
		return
	}
	dayInput.Date = rawDate
	dayInput.Timezone = location.String()

	decisionAt := time.Now().UTC()
	payload := BuildRecommendedDay(
		dayInput,
		snapshot,
		providerErr,
		decisionAt,
		application.config.OddsRelayMaxStaleness,
	)
	if recorder, ok := application.product.(decisionSnapshotRecorder); ok {
		snapshots := BuildRecommendedDecisionSnapshots(dayInput, payload, decisionAt)
		if len(snapshots) > 0 {
			go func() {
				ctx, cancel := context.WithTimeout(context.Background(), defaultSnapshotBatchTimeout)
				defer cancel()
				if _, recErr := recorder.RecordRecommendationDecisionSnapshots(ctx, snapshots); recErr != nil {
					log.Printf("recommended decision snapshot write failed: %v", recErr)
				}
			}()
		}
	}
	application.respondProduct(response, payload, nil)
}
