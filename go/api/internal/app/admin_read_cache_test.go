package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

var testCachePolicy = cachePolicy{
	Name: "test", Version: 1, MinAge: time.Minute, MaxAge: 10 * time.Minute,
	MaxBytes: 1 << 10, Timeout: 5 * time.Second,
}

func quietLogger() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

// countingCompute returns a computation that counts its calls and returns n.
func countingCompute(calls *atomic.Int64, delay time.Duration) func(context.Context) (json.RawMessage, error) {
	return func(ctx context.Context) (json.RawMessage, error) {
		calls.Add(1)
		select {
		case <-time.After(delay):
		case <-ctx.Done():
			return nil, ctx.Err()
		}
		return json.RawMessage(`{"n":` + strconv.FormatInt(calls.Load(), 10) + `}`), nil
	}
}

// Twenty simultaneous page loads of a cold key run the aggregate once.
func TestReadCacheRunsOneComputationForConcurrentMisses(t *testing.T) {
	cache := newReadCache(Config{}, quietLogger())
	var calls atomic.Int64
	var group sync.WaitGroup
	for range 20 {
		group.Go(func() {
			if _, err := cache.Read(context.Background(), testCachePolicy, "r1", nil, countingCompute(&calls, 50*time.Millisecond)); err != nil {
				t.Error(err)
			}
		})
	}
	group.Wait()
	if calls.Load() != 1 {
		t.Fatalf("computations = %d, want 1", calls.Load())
	}
}

// A caller that stops waiting does not cancel the computation others share.
func TestReadCacheComputationOutlivesAnImpatientCaller(t *testing.T) {
	cache := newReadCache(Config{}, quietLogger())
	var calls atomic.Int64
	compute := countingCompute(&calls, 100*time.Millisecond)
	short, cancel := context.WithTimeout(context.Background(), 10*time.Millisecond)
	defer cancel()
	if _, err := cache.Read(short, testCachePolicy, "r1", nil, compute); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("impatient read error = %v", err)
	}
	result, err := cache.Read(context.Background(), testCachePolicy, "r1", nil, compute)
	if err != nil || calls.Load() != 1 || string(result.Value) != `{"n":1}` {
		t.Fatalf("joined read = %s, %v after %d computations", result.Value, err, calls.Load())
	}
}

// With Redis unreachable the first read is computed from PostgreSQL and later
// reads are served from the value this process computed.
func TestReadCacheFallsBackWhenRedisIsDown(t *testing.T) {
	cache := newReadCache(Config{RedisAddress: "127.0.0.1:1"}, quietLogger())
	var calls atomic.Int64
	for range 2 {
		result, err := cache.Read(context.Background(), testCachePolicy, "r1", nil, countingCompute(&calls, 0))
		if err != nil || string(result.Value) != `{"n":1}` {
			t.Fatalf("read = %s, %v", result.Value, err)
		}
	}
	report := cache.report(context.Background())
	if calls.Load() != 1 || report.RedisErrors < 2 || report.RedisReachable {
		t.Fatalf("calls %d, report %+v", calls.Load(), report)
	}
}

// An entry whose revision never changes is refreshed in the background once it
// passes half of its maximum age, so it does not expire into a cold read.
func TestReadCacheRefreshesUnchangedRevisionBeforeExpiry(t *testing.T) {
	cache := newReadCache(Config{}, quietLogger())
	key := testCachePolicy.key()
	cache.local[key] = cacheEntry{Revision: "r1", ComputedAt: time.Now().Add(-testCachePolicy.MaxAge/2 - time.Second), Value: json.RawMessage(`{"n":0}`)}
	var calls atomic.Int64
	result, err := cache.Read(context.Background(), testCachePolicy, "r1", nil, countingCompute(&calls, 0))
	if err != nil || !result.Cached || !result.Refreshing || string(result.Value) != `{"n":0}` {
		t.Fatalf("ageing entry should be served and refreshed: %+v, %v", result, err)
	}
	waitFor(t, func() bool {
		cache.mu.Lock()
		defer cache.mu.Unlock()
		return string(cache.local[key].Value) == `{"n":1}`
	})
}

// The process keeps a bounded number of local entries.
func TestReadCacheBoundsLocalEntries(t *testing.T) {
	cache := newReadCache(Config{}, quietLogger())
	var calls atomic.Int64
	for index := range maxLocalEntries + 5 {
		if _, err := cache.Read(context.Background(), testCachePolicy, "r1", []string{strconv.Itoa(index)}, countingCompute(&calls, 0)); err != nil {
			t.Fatal(err)
		}
	}
	if len(cache.local) != maxLocalEntries {
		t.Fatalf("local entries = %d, want %d", len(cache.local), maxLocalEntries)
	}
}

// Concurrent Data Sync loads with Redis unreachable: once the slow coverage has
// been computed every following load shows it instead of COMPUTING.
func TestSyncRunsKeepCoverageUnderConcurrentLoadWithoutRedis(t *testing.T) {
	application := NewWithSyncRunner(Config{AllowedOrigin: "http://127.0.0.1:3000", HandlerTimeout: 300 * time.Millisecond, RedisAddress: "127.0.0.1:1"},
		quietLogger(), readinessStub{}, unavailableProductStore{},
		&slowCoverageRunner{syncRunnerStub: syncRunnerStub{runs: []SyncRun{{ID: "one", Type: SyncMVP, Status: "SUCCEEDED"}}}})
	load := func() string {
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs", nil))
		var body struct {
			Status string `json:"coverage_status"`
		}
		if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &body) != nil {
			t.Errorf("response = %d %s", response.Code, response.Body)
		}
		return body.Status
	}
	if status := load(); status != coverageComputing {
		t.Fatalf("cold status = %s", status)
	}
	waitFor(t, func() bool { return load() == coverageCurrent })
	var group sync.WaitGroup
	var lost atomic.Int64
	for range 20 {
		group.Go(func() {
			if load() != coverageCurrent {
				lost.Add(1)
			}
		})
	}
	group.Wait()
	if lost.Load() != 0 {
		t.Fatalf("%d of 20 concurrent loads lost coverage", lost.Load())
	}
}

// Data Sync shows its runs while a cold coverage is still being computed.
func TestSyncRunsShowRunsWhileCoverageComputes(t *testing.T) {
	application := NewWithSyncRunner(Config{AllowedOrigin: "http://127.0.0.1:3000", HandlerTimeout: 300 * time.Millisecond},
		quietLogger(), readinessStub{}, unavailableProductStore{},
		&slowCoverageRunner{syncRunnerStub: syncRunnerStub{runs: []SyncRun{{ID: "one", Type: SyncMVP, Status: "SUCCEEDED"}}}})
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs", nil))
	var body struct {
		Runs     []SyncRun       `json:"runs"`
		Coverage json.RawMessage `json:"coverage"`
		Status   string          `json:"coverage_status"`
	}
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &body) != nil ||
		len(body.Runs) != 1 || string(body.Coverage) != "null" || body.Status != coverageComputing {
		t.Fatalf("response = %d %s", response.Code, response.Body)
	}
}

type slowCoverageRunner struct{ syncRunnerStub }

func (slowCoverageRunner) Coverage(ctx context.Context) (Coverage, error) {
	select {
	case <-time.After(time.Second):
		return Coverage{HistoricalMatches: 1}, nil
	case <-ctx.Done():
		return Coverage{}, ctx.Err()
	}
}

// testRedisCache uses the disposable Redis named by TEST_REDIS_ADDR and removes
// its own keys afterwards.
func testRedisCache(t *testing.T) (*readCache, cachePolicy) {
	t.Helper()
	address := os.Getenv("TEST_REDIS_ADDR")
	if address == "" {
		t.Skip("requires the disposable Redis (TEST_REDIS_ADDR)")
	}
	cache := newReadCache(Config{
		RedisAddress: address, RedisUsername: os.Getenv("REDIS_USERNAME"), RedisPassword: os.Getenv("REDIS_PASSWORD"),
		RedisKeyPrefix: os.Getenv("REDIS_KEY_PREFIX"),
	}, quietLogger())
	policy := testCachePolicy
	suffix, err := newUUID()
	if err != nil {
		t.Fatal(err)
	}
	policy.Name = "test-" + suffix
	t.Cleanup(func() {
		keys, _ := cache.client.Keys(context.Background(), cache.prefix+cacheKeyPrefix+policy.Name+":*").Result()
		if len(keys) > 0 {
			cache.client.Del(context.Background(), keys...)
		}
		_ = cache.client.Close()
	})
	return cache, policy
}

func putEntry(t *testing.T, cache *readCache, key string, entry cacheEntry) {
	t.Helper()
	raw, _ := json.Marshal(entry)
	if err := cache.client.Set(context.Background(), key, raw, time.Minute).Err(); err != nil {
		t.Fatal(err)
	}
}

// A young entry is served as it is, even after the revision changes.
func TestReadCacheRedisServesYoungEntries(t *testing.T) {
	cache, policy := testRedisCache(t)
	var calls atomic.Int64
	compute := countingCompute(&calls, 0)
	first, err := cache.Read(context.Background(), policy, "r1", nil, compute)
	if err != nil || first.Cached {
		t.Fatalf("first read = %+v, %v", first, err)
	}
	second, err := cache.Read(context.Background(), policy, "r2", nil, compute)
	if err != nil || !second.Cached || second.Refreshing || calls.Load() != 1 {
		t.Fatalf("young entry should be served without refresh: %+v after %d", second, calls.Load())
	}
}

// An older entry refreshes only once its revision has changed, and is served
// while the refresh runs.
func TestReadCacheRedisRefreshesOlderEntriesOnNewRevisions(t *testing.T) {
	cache, policy := testRedisCache(t)
	ctx := context.Background()
	var calls atomic.Int64
	compute := countingCompute(&calls, 0)
	key := cache.prefix + policy.key()
	putEntry(t, cache, key, cacheEntry{Revision: "r1", ComputedAt: time.Now().Add(-2 * time.Minute), Value: json.RawMessage(`{"n":0}`)})
	same, err := cache.Read(ctx, policy, "r1", nil, compute)
	if err != nil || same.Refreshing || calls.Load() != 0 {
		t.Fatalf("unchanged revision should not refresh: %+v", same)
	}
	stale, err := cache.Read(ctx, policy, "r2", nil, compute)
	if err != nil || !stale.Cached || !stale.Refreshing || string(stale.Value) != `{"n":0}` {
		t.Fatalf("changed revision should serve stale and refresh: %+v", stale)
	}
	waitFor(t, func() bool {
		entry, ok := cache.load(ctx, key)
		return ok && entry.Revision == "r2" && string(entry.Value) == `{"n":1}`
	})
}

// An entry at or beyond its maximum age is recomputed before it is returned.
func TestReadCacheRedisNeverServesExpiredEntries(t *testing.T) {
	cache, policy := testRedisCache(t)
	var calls atomic.Int64
	putEntry(t, cache, cache.prefix+policy.key(), cacheEntry{Revision: "r1", ComputedAt: time.Now().Add(-policy.MaxAge), Value: json.RawMessage(`{"n":0}`)})
	expired, err := cache.Read(context.Background(), policy, "r1", nil, countingCompute(&calls, 0))
	if err != nil || expired.Cached || string(expired.Value) != `{"n":1}` {
		t.Fatalf("expired entry must not be served: %+v", expired)
	}
}

func TestReadCacheRedisRejectsCorruptAndOversizedValues(t *testing.T) {
	cache, policy := testRedisCache(t)
	ctx := context.Background()
	if err := cache.client.Set(ctx, cache.prefix+policy.key(), "not json", time.Minute).Err(); err != nil {
		t.Fatal(err)
	}
	var calls atomic.Int64
	result, err := cache.Read(ctx, policy, "r1", nil, countingCompute(&calls, 0))
	if err != nil || result.Cached || calls.Load() != 1 {
		t.Fatalf("corrupt entry was served: %+v %v", result, err)
	}
	policy.MaxBytes = 8
	if _, err = cache.Read(ctx, policy, "r1", []string{"big"}, countingCompute(&calls, 0)); err != nil {
		t.Fatal(err)
	}
	if exists, _ := cache.client.Exists(ctx, cache.prefix+policy.key("big")).Result(); exists != 0 {
		t.Fatal("an oversized value was stored")
	}
	report := cache.report(ctx)
	if report.Oversized != 1 || report.RedisErrors != 1 || !report.RedisReachable {
		t.Fatalf("report = %+v", report)
	}
}

func waitFor(t *testing.T, done func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !done() {
		if time.Now().After(deadline) {
			t.Fatal("condition not reached")
		}
		time.Sleep(10 * time.Millisecond)
	}
}
