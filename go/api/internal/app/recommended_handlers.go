package app

import (
	"net/http"
	"strings"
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

	dayInput, err := application.product.RecommendedDayData(request.Context(), filters)
	if err != nil {
		application.respondProduct(response, RecommendedDayResponse{}, err)
		return
	}
	dayInput.Date = rawDate
	dayInput.Timezone = location.String()

	forceRefresh := strings.EqualFold(strings.TrimSpace(request.URL.Query().Get("refresh")), "true")
	var snapshot oddsrelay.DayOddsSnapshot
	var providerErr error
	if application.oddsRelay != nil {
		snapshot, providerErr = application.oddsRelay.FetchSoccerDayOdds(
			request.Context(),
			filters.Start.UTC(),
			filters.End.UTC(),
			forceRefresh,
		)
	} else {
		providerErr = &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnconfigured,
			Code:    "provider_unconfigured",
			Message: "OddsRelay provider is not configured",
		}
	}

	payload := BuildRecommendedDay(
		dayInput,
		snapshot,
		providerErr,
		time.Now().UTC(),
		application.config.OddsRelayMaxStaleness,
	)
	application.respondProduct(response, payload, nil)
}
