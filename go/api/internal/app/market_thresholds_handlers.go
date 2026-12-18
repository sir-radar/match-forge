package app

import (
	"errors"
	"net/http"
	"regexp"
	"strconv"
	"strings"
)

var canonicalMarketIDPattern = regexp.MustCompile(`^[A-Z0-9_]{1,80}$`)

func (application *App) fixtureHighProbabilityMarkets(response http.ResponseWriter, request *http.Request) {
	fixtureID := request.PathValue("fixture_id")
	if !canonicalIDPattern.MatchString(fixtureID) {
		application.publicError(response, http.StatusBadRequest, "invalid fixture_id")
		return
	}
	payload, err := application.product.FixtureHighProbabilityMarkets(request.Context(), fixtureID)
	application.respondProduct(response, payload, err)
}

func (application *App) marketThresholds(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	view, err := application.product.MarketThresholds(request.Context())
	application.respondThresholdResult(response, view, err)
}

func (application *App) marketThresholdHistory(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	marketID := strings.TrimSpace(request.URL.Query().Get("market_id"))
	if marketID != "" && !canonicalMarketIDPattern.MatchString(marketID) {
		application.resolutionError(response, http.StatusBadRequest, "invalid_market_id", "Invalid canonical market identifier", false, "")
		return
	}
	limit := 50
	if raw := strings.TrimSpace(request.URL.Query().Get("limit")); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed <= 0 || parsed > 200 {
			application.resolutionError(response, http.StatusBadRequest, "invalid_limit", "limit must be between 1 and 200", false, "")
			return
		}
		limit = parsed
	}
	events, err := application.product.MarketThresholdHistory(request.Context(), marketID, limit)
	application.respondThresholdResult(response, map[string]any{"history": events}, err)
}

func (application *App) updateGlobalMarketThreshold(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.requireThresholdOwner(response, request) {
		return
	}
	var body UpdateGlobalThresholdRequest
	if !application.decodeResolution(response, request, &body) {
		return
	}
	view, err := application.product.UpdateGlobalMarketThreshold(request.Context(), body, thresholdActor(request))
	application.respondThresholdResult(response, view, err)
}

func (application *App) updateRecommendedMinOdds(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.requireThresholdOwner(response, request) {
		return
	}
	var body UpdateRecommendedMinOddsRequest
	if !application.decodeResolution(response, request, &body) {
		return
	}
	view, err := application.product.UpdateRecommendedMinOdds(request.Context(), body, thresholdActor(request))
	application.respondThresholdResult(response, view, err)
}

func (application *App) setMarketThresholdOverride(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.requireThresholdOwner(response, request) {
		return
	}
	marketID := strings.TrimSpace(request.PathValue("market_id"))
	if !canonicalMarketIDPattern.MatchString(marketID) {
		application.resolutionError(response, http.StatusBadRequest, "invalid_market_id", "Invalid canonical market identifier", false, "")
		return
	}
	var body SetMarketThresholdRequest
	if !application.decodeResolution(response, request, &body) {
		return
	}
	view, err := application.product.SetMarketThresholdOverride(request.Context(), marketID, body, thresholdActor(request))
	application.respondThresholdResult(response, view, err)
}

func (application *App) resetMarketThresholdOverride(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.requireThresholdOwner(response, request) {
		return
	}
	marketID := strings.TrimSpace(request.PathValue("market_id"))
	if !canonicalMarketIDPattern.MatchString(marketID) {
		application.resolutionError(response, http.StatusBadRequest, "invalid_market_id", "Invalid canonical market identifier", false, "")
		return
	}
	var body ResetMarketThresholdRequest
	if !application.decodeResolution(response, request, &body) {
		return
	}
	view, err := application.product.ResetMarketThresholdOverride(request.Context(), marketID, body, thresholdActor(request))
	application.respondThresholdResult(response, view, err)
}

func (application *App) bulkResetMarketThresholdOverrides(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.requireThresholdOwner(response, request) {
		return
	}
	var body BulkResetThresholdsRequest
	if !application.decodeResolution(response, request, &body) {
		return
	}
	view, err := application.product.BulkResetMarketThresholdOverrides(request.Context(), body, thresholdActor(request))
	application.respondThresholdResult(response, view, err)
}

func (application *App) restoreMarketThreshold(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.requireThresholdOwner(response, request) {
		return
	}
	var body RestoreThresholdRequest
	if !application.decodeResolution(response, request, &body) {
		return
	}
	view, err := application.product.RestoreMarketThreshold(request.Context(), body, thresholdActor(request))
	application.respondThresholdResult(response, view, err)
}

func (application *App) requireThresholdOwner(response http.ResponseWriter, request *http.Request) bool {
	if application.config.AdminCLIToken == "" {
		application.resolutionError(response, http.StatusServiceUnavailable, "owner_credential_unconfigured",
			"The owner credential is not configured on the API", false, "")
		return false
	}
	if !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required",
			"Owner authorization is required to update market thresholds", false, "")
		return false
	}
	return true
}

func thresholdActor(request *http.Request) string {
	if request.Header.Get(ownerSessionHeader) != "" {
		return "owner-session"
	}
	if request.Header.Get("Authorization") != "" {
		return "owner-token"
	}
	return "owner"
}

func (application *App) respondThresholdResult(response http.ResponseWriter, value any, err error) {
	switch {
	case err == nil:
		application.writeJSON(response, http.StatusOK, value)
	case errors.Is(err, errInvalidThreshold):
		application.resolutionError(response, http.StatusBadRequest, "invalid_threshold", err.Error(), false, "")
	case errors.Is(err, errInvalidMinOdds):
		application.resolutionError(response, http.StatusBadRequest, "invalid_min_odds", err.Error(), false, "")
	case errors.Is(err, errConflict):
		application.resolutionError(response, http.StatusConflict, "stale_version", err.Error(), true, "")
	case errors.Is(err, errProductNotFound):
		application.resolutionError(response, http.StatusNotFound, "not_found", "Threshold or market record not found", false, "")
	case errors.Is(err, errProductUnavailable):
		application.resolutionError(response, http.StatusServiceUnavailable, "unavailable", err.Error(), true, "")
	default:
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", err.Error(), false, "")
	}
}
