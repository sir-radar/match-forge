package app

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
)

func TestRespondProductErrors(t *testing.T) {
	for _, test := range []struct {
		name    string
		err     error
		status  int
		message string
		logged  bool
	}{
		{"canceled", context.Canceled, http.StatusRequestTimeout, "request cancelled", false},
		{"wrapped cancellation", fmt.Errorf("timeout: context already done: %w", context.Canceled), http.StatusRequestTimeout, "request cancelled", false},
		{"deadline", fmt.Errorf("query: %w", context.DeadlineExceeded), http.StatusGatewayTimeout, "request timed out", false},
		{"unexpected failure", errors.New("query failed"), http.StatusInternalServerError, "internal error", true},
	} {
		t.Run(test.name, func(t *testing.T) {
			var logs bytes.Buffer
			application := &App{logger: slog.New(slog.NewTextHandler(&logs, nil))}
			response := httptest.NewRecorder()
			application.respondProduct(response, nil, test.err)
			if response.Code != test.status || !strings.Contains(response.Body.String(), test.message) {
				t.Fatalf("response = %d %s, want %d with %q", response.Code, response.Body, test.status, test.message)
			}
			if strings.Contains(logs.String(), "level=ERROR") != test.logged {
				t.Fatalf("unexpected error logging: %q", logs.String())
			}
		})
	}
}

type failingJSONWriter struct {
	*httptest.ResponseRecorder
	err error
}

func (writer failingJSONWriter) Write([]byte) (int, error) { return 0, writer.err }

func TestWriteJSONLogsUnexpectedErrors(t *testing.T) {
	for _, test := range []struct {
		name   string
		err    error
		logged bool
	}{
		{"canceled", context.Canceled, false},
		{"unexpected failure", io.ErrClosedPipe, true},
	} {
		t.Run(test.name, func(t *testing.T) {
			var logs bytes.Buffer
			application := &App{logger: slog.New(slog.NewTextHandler(&logs, nil))}
			application.writeJSON(failingJSONWriter{httptest.NewRecorder(), test.err}, http.StatusOK, nil)
			if strings.Contains(logs.String(), "level=ERROR") != test.logged {
				t.Fatalf("unexpected error logging: %q", logs.String())
			}
		})
	}
}

type fixtureStoreStub struct {
	unavailableProductStore
	filters FixtureFilters
}

type performanceStoreStub struct {
	unavailableProductStore
	filters PerformanceFilters
	items   []Performance
}

type forecastHistoryStoreStub struct {
	unavailableProductStore
	fixtureID string
}

func (store *forecastHistoryStoreStub) ForecastHistory(
	_ context.Context, fixtureID string,
) ([]ForecastRevision, error) {
	store.fixtureID = fixtureID
	return []ForecastRevision{{ForecastID: "forecast-1", FixtureID: fixtureID}}, nil
}

func (store *performanceStoreStub) Performances(_ context.Context, filters PerformanceFilters) (PerformancePage, error) {
	store.filters = filters
	return paginatePerformances(store.items, filters.Page, filters.PageSize), nil
}

func (store *fixtureStoreStub) Fixtures(_ context.Context, filters FixtureFilters) ([]FixtureGroup, error) {
	store.filters = filters
	return []FixtureGroup{}, nil
}

func TestFixtureListAPI(t *testing.T) {
	store := &fixtureStoreStub{}
	application := New(
		Config{AllowedOrigin: "http://127.0.0.1:3000"},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store,
	)
	request := httptest.NewRequest(http.MethodGet, "/v1/fixtures?date=2026-09-30&continent=Africa&forecast_availability=NOT_ENOUGH_HISTORY", nil)
	request.Header.Set("Origin", "http://127.0.0.1:3000")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"groups":[]`) {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
	if store.filters.Start != time.Date(2026, 9, 30, 0, 0, 0, 0, time.UTC) || store.filters.End != time.Date(2026, 10, 1, 0, 0, 0, 0, time.UTC) || store.filters.Continent != "Africa" || store.filters.ForecastAvailability != "NOT_ENOUGH_HISTORY" {
		t.Fatalf("filters = %+v", store.filters)
	}
	if response.Header().Get("Access-Control-Allow-Origin") != "http://127.0.0.1:3000" {
		t.Fatal("expected exact configured CORS origin")
	}
}

func TestFixtureListAPIAppliesSelectedTimezoneDay(t *testing.T) {
	store := &fixtureStoreStub{}
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store)
	request := httptest.NewRequest(http.MethodGet, "/v1/fixtures?date=2026-09-30&timezone=Africa%2FLagos", nil)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusOK {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
	if store.filters.Start != time.Date(2026, 9, 29, 23, 0, 0, 0, time.UTC) || store.filters.End != time.Date(2026, 9, 30, 23, 0, 0, 0, time.UTC) {
		t.Fatalf("filters = %+v", store.filters)
	}
}

type liveStoreStub struct {
	unavailableProductStore
	fixtureID string
}

func (store *liveStoreStub) LiveFixture(_ context.Context, fixtureID string) (LiveMatch, error) {
	store.fixtureID = fixtureID
	zero := 0
	return LiveMatch{FixtureID: fixtureID, Status: "LIVE", HomeScore: &zero, AwayScore: &zero, Events: []LiveEvent{}, Statistics: []LiveStatistic{}, Availability: map[string]bool{"score": true}}, nil
}

func TestLiveFixtureAPIKeepsZeroScore(t *testing.T) {
	store := &liveStoreStub{}
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store)
	request := httptest.NewRequest(http.MethodGet, "/v1/fixtures/ffc284d9-08fe-52b5-bab0-a8fb639daed5/live", nil)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"home_score":0`) || !strings.Contains(response.Body.String(), `"away_score":0`) {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
}

func TestLiveFixtureAPIRejectsMalformedID(t *testing.T) {
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, &liveStoreStub{})
	request := httptest.NewRequest(http.MethodGet, "/v1/fixtures/not-a-uuid/live", nil)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusBadRequest {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
}

func TestForecastHistoryAPI(t *testing.T) {
	store := &forecastHistoryStoreStub{}
	application := New(
		Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store,
	)
	request := httptest.NewRequest(http.MethodGet, "/v1/fixtures/fixture-1/forecasts", nil)
	response := httptest.NewRecorder()

	application.Handler().ServeHTTP(response, request)

	if response.Code != http.StatusOK || store.fixtureID != "fixture-1" {
		t.Fatalf("response = %d %s, fixture = %s", response.Code, response.Body.String(), store.fixtureID)
	}
	if !strings.Contains(response.Body.String(), `"forecast_id":"forecast-1"`) {
		t.Fatalf("response = %s", response.Body.String())
	}
}

func TestPerformanceListAPIParsesBrowseFilters(t *testing.T) {
	store := &performanceStoreStub{}
	application := New(
		Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store,
	)
	request := httptest.NewRequest(
		http.MethodGet,
		"/v1/performance?continent=Europe&country=England&rating=GOOD&minimum_forecasts=50&page=2&page_size=50",
		nil,
	)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusOK {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
	if store.filters.Continent != "Europe" || store.filters.Country != "England" ||
		store.filters.Rating != "GOOD" || store.filters.MinimumForecasts != 50 ||
		store.filters.Page != 2 || store.filters.PageSize != 50 {
		t.Fatalf("filters = %+v", store.filters)
	}
}

func TestPerformanceListAPIPaginationDefaultsAndMetadata(t *testing.T) {
	store := &performanceStoreStub{items: make([]Performance, 45)}
	application := New(
		Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store,
	)
	request := httptest.NewRequest(http.MethodGet, "/v1/performance", nil)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusOK {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
	if store.filters.Page != 1 || store.filters.PageSize != 20 {
		t.Fatalf("filters = %+v", store.filters)
	}
	want := `"pagination":{"page":1,"page_size":20,"total_items":45,"total_pages":3}`
	if !strings.Contains(response.Body.String(), want) {
		t.Fatalf("response = %s, want %s", response.Body.String(), want)
	}
}

func TestPerformanceListAPIRejectsInvalidPagination(t *testing.T) {
	tests := []string{
		"page=0", "page=not-a-number", "page_size=0", "page_size=25", "page_size=not-a-number",
	}
	for _, query := range tests {
		t.Run(query, func(t *testing.T) {
			application := New(
				Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, &performanceStoreStub{},
			)
			request := httptest.NewRequest(http.MethodGet, "/v1/performance?"+query, nil)
			response := httptest.NewRecorder()
			application.Handler().ServeHTTP(response, request)
			if response.Code != http.StatusBadRequest {
				t.Fatalf("response = %d %s", response.Code, response.Body.String())
			}
		})
	}
}

func TestPerformanceListAPIAcceptsSupportedPageSizes(t *testing.T) {
	for _, pageSize := range []int{20, 50, 100} {
		t.Run(fmt.Sprintf("page_size_%d", pageSize), func(t *testing.T) {
			store := &performanceStoreStub{}
			application := New(
				Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store,
			)
			request := httptest.NewRequest(http.MethodGet, fmt.Sprintf("/v1/performance?page_size=%d", pageSize), nil)
			response := httptest.NewRecorder()
			application.Handler().ServeHTTP(response, request)
			if response.Code != http.StatusOK || store.filters.PageSize != pageSize {
				t.Fatalf("response = %d %s, filters = %+v", response.Code, response.Body.String(), store.filters)
			}
		})
	}
}

func TestPaginatePerformances(t *testing.T) {
	items := make([]Performance, 45)
	for index := range items {
		items[index].CompetitionID = fmt.Sprintf("competition-%02d", index+1)
	}

	last := paginatePerformances(items, 3, 20)
	if len(last.Performance) != 5 || last.Performance[0].CompetitionID != "competition-41" ||
		last.Pagination != (Pagination{Page: 3, PageSize: 20, TotalItems: 45, TotalPages: 3}) {
		t.Fatalf("last page = %+v", last)
	}

	clamped := paginatePerformances(items, 99, 20)
	if clamped.Pagination.Page != 3 || len(clamped.Performance) != 5 {
		t.Fatalf("clamped page = %+v", clamped)
	}

	empty := paginatePerformances([]Performance{}, 7, 50)
	if empty.Pagination != (Pagination{Page: 1, PageSize: 50, TotalItems: 0, TotalPages: 0}) ||
		len(empty.Performance) != 0 {
		t.Fatalf("empty page = %+v", empty)
	}
}

func TestPerformanceFilteringAndOrderingPrecedePagination(t *testing.T) {
	items := []Performance{
		{CompetitionID: "excluded-rating", League: "League 00", Country: "England", Continent: "Europe", Rating: "WATCH", Forecasts: 80},
		{CompetitionID: "excluded-count", League: "League 00", Country: "England", Continent: "Europe", Rating: "GOOD", Forecasts: 49},
	}
	for index := 23; index >= 1; index-- {
		items = append(items, Performance{
			CompetitionID: fmt.Sprintf("competition-%02d", index), League: fmt.Sprintf("League %02d", index),
			Country: "England", Continent: "Europe", Rating: "GOOD", Forecasts: 60,
		})
	}

	result := filterSortAndPaginatePerformances(items, PerformanceFilters{
		Rating: "GOOD", MinimumForecasts: 50, Page: 2, PageSize: 20,
	})
	if result.Pagination.TotalItems != 23 || result.Pagination.TotalPages != 2 || len(result.Performance) != 3 ||
		result.Performance[0].CompetitionID != "competition-21" {
		t.Fatalf("filtered page = %+v", result)
	}
}

type interpretationStoreStub struct {
	unavailableProductStore
	item ForecastInterpretation
	err  error
}

func (store *interpretationStoreStub) ForecastInterpretation(
	_ context.Context, fixtureID, forecastID string,
) (ForecastInterpretation, error) {
	if store.err != nil {
		return ForecastInterpretation{}, store.err
	}
	store.item.FixtureID, store.item.ForecastID = fixtureID, forecastID
	return store.item, nil
}

func TestForecastInterpretationAPI(t *testing.T) {
	fixture := "11111111-1111-5111-8111-111111111111"
	forecast := "22222222-2222-5222-9222-222222222222"
	cases := []struct {
		name   string
		path   string
		store  *interpretationStoreStub
		status int
		body   string
	}{
		{"available", "/v1/fixtures/" + fixture + "/forecasts/" + forecast + "/interpretation",
			&interpretationStoreStub{item: ForecastInterpretation{Status: "AVAILABLE", Interpretation: []byte(`{"claims":[]}`)}},
			http.StatusOK, `"interpretation":{"claims":[]}`},
		{"pending is not an error", "/v1/fixtures/" + fixture + "/forecasts/" + forecast + "/interpretation",
			&interpretationStoreStub{item: ForecastInterpretation{Status: "PENDING"}},
			http.StatusOK, `"status":"PENDING","interpretation":null`},
		{"unknown forecast", "/v1/fixtures/" + fixture + "/forecasts/" + forecast + "/interpretation",
			&interpretationStoreStub{err: errProductNotFound}, http.StatusNotFound, `forecast not found`},
		{"store unavailable", "/v1/fixtures/" + fixture + "/forecasts/" + forecast + "/interpretation",
			&interpretationStoreStub{err: errProductUnavailable}, http.StatusServiceUnavailable, `product data unavailable`},
		{"invalid id", "/v1/fixtures/not-a-uuid/forecasts/" + forecast + "/interpretation",
			&interpretationStoreStub{}, http.StatusBadRequest, `invalid fixture_id`},
	}
	for _, test := range cases {
		t.Run(test.name, func(t *testing.T) {
			application := New(
				Config{AllowedOrigin: "http://127.0.0.1:3000"},
				slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, test.store,
			)
			request := httptest.NewRequest(http.MethodGet, test.path, nil)
			response := httptest.NewRecorder()
			application.Handler().ServeHTTP(response, request)
			if response.Code != test.status || !strings.Contains(response.Body.String(), test.body) {
				t.Fatalf("response = %d %s", response.Code, response.Body.String())
			}
		})
	}
}

type reliabilityStoreStub struct {
	unavailableProductStore
}

func (reliabilityStoreStub) MarketReliability(_ context.Context, competitionID string) (MarketReliability, error) {
	if competitionID == "33333333-3333-5333-8333-333333333333" {
		return MarketReliability{}, errProductNotFound
	}
	return MarketReliability{CompetitionID: competitionID, Status: "AVAILABLE", Reliability: []byte(`{"selections":[]}`)}, nil
}

func TestMarketReliabilityAPI(t *testing.T) {
	application := New(
		Config{AllowedOrigin: "http://127.0.0.1:3000"},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, reliabilityStoreStub{},
	)
	for path, expected := range map[string]struct {
		status int
		body   string
	}{
		"/v1/competitions/11111111-1111-5111-8111-111111111111/market-reliability": {http.StatusOK, `"reliability":{"selections":[]}`},
		"/v1/competitions/33333333-3333-5333-8333-333333333333/market-reliability": {http.StatusNotFound, `not found`},
		"/v1/competitions/nope/market-reliability":                                 {http.StatusBadRequest, `invalid competition_id`},
	} {
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, path, nil))
		if response.Code != expected.status || !strings.Contains(response.Body.String(), expected.body) {
			t.Fatalf("%s = %d %s", path, response.Code, response.Body.String())
		}
	}
}

func TestScoreAvailabilityExplainsMissingInPlayScores(t *testing.T) {
	now := time.Date(2026, 11, 15, 18, 0, 0, 0, time.UTC)
	verified, provisional := "VERIFIED", "PROVISIONAL"
	bound, unbound := true, false
	zero := 0
	live := Fixture{Status: "LIVE", KickoffAt: now.Add(-30 * time.Minute)}
	scored := live
	scored.HomeScore, scored.AwayScore = &zero, &zero
	fresh := live
	fresh.Freshness = "FRESH"
	overdue := live
	overdue.KickoffAt = now.Add(-6 * time.Hour)
	tests := []struct {
		name     string
		fixture  Fixture
		identity *string
		bound    *bool
		want     string
	}{
		{"goalless score is available", scored, nil, nil, ScoreAvailable},
		{"unverified identity", live, &provisional, &bound, ScoreIdentityReviewRequired},
		{"no live provider bound", live, &verified, &unbound, ScoreSourceNotCovered},
		{"fresh source without score", fresh, &verified, &bound, ScoreAwaitingProviderUpdate},
		{"stale or unknown source", live, &verified, &bound, ScoreSourceFreshnessUnknown},
		{"overdue uses lifecycle state", overdue, &verified, &bound, ""},
		{"scheduled fixture", Fixture{Status: "SCHEDULED"}, nil, nil, ""},
	}
	for _, test := range tests {
		if got := scoreAvailability(test.fixture, now, test.identity, test.bound); got != test.want {
			t.Errorf("%s: got %q, want %q", test.name, got, test.want)
		}
	}
}

// TestFixturePresentationCombinesLifecycleAndScoreAvailability proves the row the
// fixture list receives: lifecycle_state, recovery_blocker and score_availability
// are derived with one clock and never give two explanations for one fixture.
func TestFixturePresentationCombinesLifecycleAndScoreAvailability(t *testing.T) {
	now := time.Date(2026, 11, 15, 18, 0, 0, 0, time.UTC)
	verified := "VERIFIED"
	bound := true
	one, two := 1, 2
	checking := &RecoverySignal{Verified: true, Routed: true, Checks: 1, Active: 1}
	unrouted := &RecoverySignal{Verified: true}
	cases := []struct {
		name      string
		status    string
		after     time.Duration
		score     bool
		freshness string
		recovery  *RecoverySignal
		state     string
		blocker   string
		available string
	}{
		{"live with a score", "LIVE", 30 * time.Minute, true, "FRESH", nil, "LIVE", "", ScoreAvailable},
		{"live missing its score", "LIVE", 30 * time.Minute, false, "FRESH", nil, "LIVE", "", ScoreAwaitingProviderUpdate},
		{"half time missing its score", "HALF_TIME", 50 * time.Minute, false, "STALE", nil, "LIVE", "", ScoreSourceFreshnessUnknown},
		{"suspended inside the window", "SUSPENDED", time.Hour, true, "FRESH", nil, "AWAITING_RESULT", "", ScoreAvailable},
		{"live at the overdue boundary", "LIVE", resultOverdueAfter, false, "FRESH", nil, "LIVE", "", ScoreAwaitingProviderUpdate},
		{"stored LIVE before a moved kickoff", "LIVE", -time.Hour, false, "FRESH", nil, "UPCOMING", "", ""},
		{"overdue LIVE while recovery checks", "LIVE", 6 * time.Hour, false, "STALE", checking, "RECOVERY_IN_PROGRESS", "", ""},
		{"overdue LIVE with no recovery source", "LIVE", 6 * time.Hour, true, "STALE", unrouted, "RECOVERY_BLOCKED", "SOURCE_UNAVAILABLE", ""},
		{"overdue SCHEDULED", "SCHEDULED", 6 * time.Hour, false, "UNKNOWN", nil, "AWAITING_RESULT", "", ""},
		{"finished", "FINISHED", 2 * time.Hour, true, "FRESH", nil, "FINISHED", "", ""},
		{"recovered long after kickoff", "FINISHED", 30 * time.Hour, true, "UNKNOWN", nil, "FINISHED", "", ""},
		{"postponed", "POSTPONED", time.Hour, false, "UNKNOWN", nil, "NOT_PLAYED", "", ""},
	}
	for _, item := range cases {
		fixture := Fixture{Status: item.status, KickoffAt: now.Add(-item.after), Freshness: item.freshness}
		if item.score {
			fixture.HomeScore, fixture.AwayScore = &one, &two
		}
		state, blocker := lifecycleState(fixture.Status, fixture.KickoffAt, now, item.recovery)
		available := scoreAvailability(fixture, now, &verified, &bound)
		if state != item.state || blocker != item.blocker || available != item.available {
			t.Errorf("%s: got %q/%q/%q want %q/%q/%q", item.name, state, blocker, available, item.state, item.blocker, item.available)
		}
		if available != "" && state != lifecycleLive && state != lifecycleAwaitingResult {
			t.Errorf("%s: score_availability %q beside lifecycle %q", item.name, available, state)
		}
	}
}

func TestFixtureListAPIRejectsLocalTimezoneAndProductQueryNotFound(t *testing.T) {
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, &fixtureStoreStub{})
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/fixtures?date=2026-09-30&timezone=Local", nil))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("Local timezone response = %d %s", response.Code, response.Body.String())
	}
	if err := productQueryError(pgx.ErrNoRows); !errors.Is(err, errProductNotFound) {
		t.Fatalf("productQueryError(ErrNoRows) = %v, want errProductNotFound", err)
	}
}
