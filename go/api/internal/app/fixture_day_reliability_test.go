package app

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

type fixtureSnapshotRevisionStub struct {
	unavailableProductStore
	mu       sync.Mutex
	revision fixtureDayRevision
	calls    atomic.Int32
	gate     chan struct{}
}

func (s *fixtureSnapshotRevisionStub) FixtureDayRevision(_ context.Context, _ []string) (fixtureDayRevision, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.revision, nil
}

func (s *fixtureSnapshotRevisionStub) FixtureSnapshot(
	_ context.Context,
	filters FixtureFilters,
	_ []string,
) ([]FixtureGroup, string, error) {
	s.calls.Add(1)
	if s.gate != nil {
		<-s.gate
	}
	return []FixtureGroup{
		{
			Competition: Competition{
				ID:        "11111111-1111-4111-8111-111111111111",
				Name:      "Premier League",
				Country:   filters.Country,
				Continent: "Europe",
				Season:    "2026/27",
			},
			Fixtures: []Fixture{
				{
					ID:        "22222222-2222-4222-8222-222222222222",
					KickoffAt: filters.Start.Add(14 * time.Hour),
					Status:    "FINISHED",
				},
			},
		},
	}, "v1;fixtures:2026-12-12=1", nil
}

func TestFixtureDayCacheServesChangedDataWhileRefreshing(t *testing.T) {
	store := &fixtureSnapshotRevisionStub{revision: fixtureDayRevision{Rules: "LEGACY|1", Data: "v1;fixtures:2026-12-12=1"}}
	application := New(
		Config{},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{},
		store,
	)

	get := func(path string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodGet, path, nil)
		rec := httptest.NewRecorder()
		application.Handler().ServeHTTP(rec, req)
		return rec
	}

	// 1. Cold miss populates cache.
	r1 := get("/v1/fixtures?date=2026-12-12&timezone=Africa/Lagos")
	if r1.Code != http.StatusOK || r1.Header().Get("X-Cache") != "MISS" || r1.Header().Get("X-Request-Id") == "" {
		t.Fatalf("r1 = %d cache=%q reqid=%q body=%s", r1.Code, r1.Header().Get("X-Cache"), r1.Header().Get("X-Request-Id"), r1.Body.String())
	}
	if store.calls.Load() != 1 {
		t.Fatalf("expected 1 store call, got %d", store.calls.Load())
	}

	// 2. Warm hit serves cached response without hitting store.
	r2 := get("/v1/fixtures?date=2026-12-12&timezone=Africa/Lagos")
	if r2.Code != http.StatusOK || r2.Header().Get("X-Cache") != "HIT" {
		t.Fatalf("r2 = %d cache=%q", r2.Code, r2.Header().Get("X-Cache"))
	}
	if store.calls.Load() != 1 {
		t.Fatalf("expected cached hit with 1 store call, got %d", store.calls.Load())
	}

	// 3. Different filter scopes do not collide.
	r3 := get("/v1/fixtures?date=2026-12-12&timezone=Africa/Lagos&country=England")
	if r3.Code != http.StatusOK || r3.Header().Get("X-Cache") != "MISS" || store.calls.Load() != 2 {
		t.Fatalf("r3 = %d cache=%q calls=%d", r3.Code, r3.Header().Get("X-Cache"), store.calls.Load())
	}

	setRevision := func(rules, data string) {
		store.mu.Lock()
		defer store.mu.Unlock()
		store.revision = fixtureDayRevision{Rules: rules, Data: data}
	}

	// 4. New data: the earlier body, which names its own checkpoint, is served while one refresh runs.
	setRevision("LEGACY|1", "v1;fixtures:2026-12-12=2")
	r4 := get("/v1/fixtures?date=2026-12-12&timezone=Africa/Lagos")
	if r4.Code != http.StatusOK || r4.Header().Get("X-Cache") != "STALE" || r4.Body.String() != r1.Body.String() {
		t.Fatalf("r4 = %d cache=%q", r4.Code, r4.Header().Get("X-Cache"))
	}
	for deadline := time.Now().Add(5 * time.Second); ; time.Sleep(time.Millisecond) {
		if get("/v1/fixtures?date=2026-12-12&timezone=Africa/Lagos").Header().Get("X-Cache") == "HIT" {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the background refresh never replaced the stale day")
		}
	}

	// A page whose event stream was reset asks for the latest data and waits for it.
	setRevision("LEGACY|1", "v1;fixtures:2026-12-12=3")
	before := store.calls.Load()
	if fresh := get("/v1/fixtures?date=2026-12-12&timezone=Africa/Lagos&fresh=true"); fresh.Header().Get("X-Cache") != "MISS" || store.calls.Load() != before+1 {
		t.Fatalf("fresh cache=%q calls=%d", fresh.Header().Get("X-Cache"), store.calls.Load()-before)
	}

	// A day built under an old route or threshold policy is never served.
	setRevision("CANONICAL|2", "v1;fixtures:2026-12-12=3")
	before = store.calls.Load()
	if changed := get("/v1/fixtures?date=2026-12-12&timezone=Africa/Lagos"); changed.Header().Get("X-Cache") != "MISS" || store.calls.Load() != before+1 {
		t.Fatalf("policy change cache=%q calls=%d", changed.Header().Get("X-Cache"), store.calls.Load()-before)
	}
	before = store.calls.Load()

	// 5. Targeted fixture-ID refetch bypasses the day cache.
	r5 := get("/v1/fixtures?date=2026-12-12&timezone=Africa/Lagos&fixtures=22222222-2222-4222-8222-222222222222")
	if r5.Code != http.StatusOK || r5.Header().Get("X-Cache") != "" || store.calls.Load() != before+1 {
		t.Fatalf("r5 = %d cache=%q calls=%d", r5.Code, r5.Header().Get("X-Cache"), store.calls.Load())
	}
}

func TestFixtureDaySingleflightCoalescing(t *testing.T) {
	gate := make(chan struct{})
	store := &fixtureSnapshotRevisionStub{
		revision: fixtureDayRevision{Rules: "LEGACY|1", Data: "v1;fixtures:2026-12-11=1"},
		gate:     gate,
	}
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store)

	var wg sync.WaitGroup
	codes := make([]int, 5)
	for i := range 5 {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			req := httptest.NewRequest(http.MethodGet, "/v1/fixtures?date=2026-12-11&timezone=Africa/Lagos", nil)
			rec := httptest.NewRecorder()
			application.Handler().ServeHTTP(rec, req)
			codes[idx] = rec.Code
		}(i)
	}
	// Allow goroutines to enter singleflight, then release.
	time.Sleep(30 * time.Millisecond)
	close(gate)
	wg.Wait()

	for i, code := range codes {
		if code != http.StatusOK {
			t.Fatalf("request %d returned %d", i, code)
		}
	}
	if store.calls.Load() != 1 {
		t.Fatalf("expected singleflight to coalesce 5 concurrent requests into 1 store call, got %d", store.calls.Load())
	}
}

func TestInterpretationReportCacheAndParsedSelection(t *testing.T) {
	cache := newInterpretationReportCache(2)
	p := 0.85
	r1 := &projectedInterpretationReport{
		Markets: []projectedMarketPayload{{
			MarketID:   "RESULT_1X2",
			Group:      "MATCH_RESULT",
			Label:      "Match Result",
			Selections: []projectedSelectionPayload{{Key: "HOME", Label: "Home", Probability: &p, Exact: true}},
		}},
	}
	r2 := &projectedInterpretationReport{Markets: r1.Markets}
	r3 := &projectedInterpretationReport{Markets: r1.Markets}

	cache.set("sha1", r1)
	cache.set("sha2", r2)
	if got, ok := cache.get("sha1"); !ok || got != r1 {
		t.Fatalf("expected sha1 cache hit")
	}
	// Evicts oldest ("sha1") when capacity 2 is exceeded.
	cache.set("sha3", r3)
	if _, ok := cache.get("sha1"); ok {
		t.Fatalf("expected sha1 to be evicted")
	}
	if _, ok := cache.get("sha3"); !ok {
		t.Fatalf("expected sha3 cache hit")
	}

	catalogue := map[string]MarketCatalogueEntry{
		"RESULT_1X2": {MarketID: "RESULT_1X2", DisplayName: "Match Result (1X2)", Category: "MATCH_RESULT", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
	}
	selections := extractCandidateSelections(eligibleForecastRecord{
		ParsedInterpretation: r1,
	}, catalogue, "Home FC", "Away FC")
	if len(selections) != 1 || selections[0].Probability != 0.85 || selections[0].SelectionKey != "HOME" {
		t.Fatalf("unexpected selections from ParsedInterpretation: %+v", selections)
	}
}

func TestFixtureDayLagosMidnightBoundary(t *testing.T) {
	lagos, err := time.LoadLocation("Africa/Lagos")
	if err != nil {
		t.Fatalf("LoadLocation: %v", err)
	}
	var filters FixtureFilters
	filters.setMatchday(time.Date(2026, 12, 12, 0, 0, 0, 0, time.UTC), lagos)
	wantStart := time.Date(2026, 12, 11, 23, 0, 0, 0, time.UTC)
	wantEnd := time.Date(2026, 12, 12, 23, 0, 0, 0, time.UTC)
	if !filters.Start.Equal(wantStart) || !filters.End.Equal(wantEnd) {
		t.Fatalf("Lagos matchday bounds = [%s, %s), want [%s, %s)", filters.Start, filters.End, wantStart, wantEnd)
	}
}

func TestReadCacheStrictRevisionDoesNotCoalesceOrOverwriteNewerRevision(t *testing.T) {
	cache := newReadCache(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	policy := cachePolicy{
		Name:           "fixture-day-test",
		Version:        1,
		MaxAge:         time.Minute,
		MaxBytes:       1 << 20,
		Timeout:        5 * time.Second,
		StrictRevision: true,
	}

	r1Started := make(chan struct{})
	releaseR1 := make(chan struct{})
	r1Done := make(chan cacheResult, 1)
	r1Err := make(chan error, 1)

	go func() {
		res, err := cache.Read(context.Background(), policy, "r1", []string{"2026-12-12"}, func(context.Context) (json.RawMessage, error) {
			close(r1Started)
			<-releaseR1
			return json.RawMessage(`{"rev":"r1"}`), nil
		})
		r1Err <- err
		r1Done <- res
	}()

	<-r1Started

	// Concurrent r2 must not coalesce onto the in-flight r1 computation.
	res2, err := cache.Read(context.Background(), policy, "r2", []string{"2026-12-12"}, func(context.Context) (json.RawMessage, error) {
		return json.RawMessage(`{"rev":"r2"}`), nil
	})
	if err != nil {
		t.Fatalf("r2 Read failed: %v", err)
	}
	if string(res2.Value) != `{"rev":"r2"}` {
		t.Fatalf("r2 Read = %s, want r2", res2.Value)
	}

	// Now let slower r1 finish; it must not overwrite the newer r2 entry.
	close(releaseR1)
	if err := <-r1Err; err != nil {
		t.Fatalf("r1 Read failed: %v", err)
	}
	res1 := <-r1Done
	if string(res1.Value) != `{"rev":"r1"}` {
		t.Fatalf("r1 Read = %s, want r1", res1.Value)
	}

	// Subsequent r2 read must still hit r2 from cache without recomputing.
	var recomputed atomic.Bool
	res2Again, err := cache.Read(context.Background(), policy, "r2", []string{"2026-12-12"}, func(context.Context) (json.RawMessage, error) {
		recomputed.Store(true)
		return json.RawMessage(`{"rev":"r2-recomputed"}`), nil
	})
	if err != nil {
		t.Fatalf("r2 second Read failed: %v", err)
	}
	if recomputed.Load() {
		t.Fatalf("expected r2 to remain cached and not be overwritten by slower r1")
	}
	if !res2Again.Cached || string(res2Again.Value) != `{"rev":"r2"}` {
		t.Fatalf("r2 second Read = cached:%v val:%s, want cached r2", res2Again.Cached, res2Again.Value)
	}
}

func TestWarmFixtureDaysPreparesTodayAndNeighbours(t *testing.T) {
	store := &fixtureSnapshotRevisionStub{revision: fixtureDayRevision{Rules: "LEGACY|1", Data: "1"}}
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store)
	// 23:30 UTC on the 11th is already the 12th in Lagos.
	application.now = func() time.Time { return time.Date(2026, 12, 11, 23, 30, 0, 0, time.UTC) }
	application.warmFixtureDays(context.Background())
	if store.calls.Load() != 3 {
		t.Fatalf("expected three days to be built, got %d", store.calls.Load())
	}
	for _, date := range []string{"2026-12-11", "2026-12-12", "2026-12-13"} {
		rec := httptest.NewRecorder()
		application.Handler().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/v1/fixtures?date="+date+"&timezone=Africa/Lagos", nil))
		if rec.Header().Get("X-Cache") != "HIT" {
			t.Errorf("%s was not warm: %q", date, rec.Header().Get("X-Cache"))
		}
	}
}
