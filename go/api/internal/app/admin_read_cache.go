package app

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/redis/go-redis/v9"
	"golang.org/x/sync/singleflight"
)

// readCache keeps the latest result of an expensive Admin read in Redis.
// Redis is a disposable copy: PostgreSQL stays authoritative, every entry has
// a TTL, and when Redis is missing, slow or wrong the read is computed from
// PostgreSQL instead. One computation per key runs at a time in this process;
// it runs detached from the request that started it, so a slow aggregate can
// finish and serve the next request even when the first one stopped waiting.
//
// The process also keeps the last value it computed for each key. Under load a
// Redis read or write can miss its budget; without this copy a value that took
// seconds to compute was thrown away and the next page waited for a cold
// computation again. Redis still shares values across processes and restarts.
type readCache struct {
	client *redis.Client
	// prefix is this environment's namespace on a Redis it shares (REDIS_KEY_PREFIX).
	prefix string
	logger *slog.Logger
	flight singleflight.Group
	stats  readCacheStats

	mu    sync.Mutex
	local map[string]cacheEntry
}

// cachePolicy describes one cached read. Entries newer than MinAge are served
// as they are. Older entries are still served, and refreshed in the
// background, when the caller's revision has changed or when they are past
// half of MaxAge, so a key that is read keeps a value even while its revision
// stays the same; entries older than MaxAge are never served.
type cachePolicy struct {
	Name           string
	Version        int
	MinAge         time.Duration
	MaxAge         time.Duration
	MaxBytes       int
	Timeout        time.Duration
	StrictRevision bool
}

type cacheEntry struct {
	Revision   string          `json:"revision"`
	ComputedAt time.Time       `json:"computed_at"`
	Value      json.RawMessage `json:"value"`
}

// cacheResult says where a value came from so responses can report its age.
type cacheResult struct {
	Value      json.RawMessage
	ComputedAt time.Time
	Cached     bool
	Refreshing bool
}

type readCacheStats struct {
	hits, stale, misses, computations, computeErrors, redisErrors, oversized atomic.Int64
	computeNanos                                                             atomic.Int64
}

const (
	cacheKeyPrefix     = "matchforge:admin-read:"
	redisCommandBudget = 250 * time.Millisecond
	// A write runs after the computation, off the request path, so it can
	// wait longer than a read before the value is kept only in this process.
	redisWriteBudget = 2 * time.Second
	maxLocalEntries  = 64
)

var errCacheValueInvalid = errors.New("cached value is not valid JSON")

func newReadCache(config Config, logger *slog.Logger) *readCache {
	cache := &readCache{prefix: config.RedisKeyPrefix, logger: logger, local: map[string]cacheEntry{}}
	if config.RedisAddress != "" {
		cache.client = redis.NewClient(&redis.Options{
			Addr: config.RedisAddress, Username: config.RedisUsername, Password: config.RedisPassword,
			DialTimeout: redisCommandBudget, ReadTimeout: redisWriteBudget,
			WriteTimeout: redisWriteBudget, PoolSize: 4, MaxRetries: -1,
		})
	}
	return cache
}

func (cache *readCache) Close() {
	if cache != nil && cache.client != nil {
		_ = cache.client.Close()
	}
}

func (policy cachePolicy) key(parts ...string) string {
	digest := sha256.Sum256([]byte(strings.Join(parts, "\x00")))
	return cacheKeyPrefix + policy.Name + ":v" + strconv.Itoa(policy.Version) + ":" + hex.EncodeToString(digest[:16])
}

// Read returns the cached value for parts at revision, or computes it. A stale
// entry is returned at once while one background computation replaces it.
func (cache *readCache) Read(ctx context.Context, policy cachePolicy, revision string, parts []string,
	compute func(context.Context) (json.RawMessage, error),
) (cacheResult, error) {
	key := cache.prefix + policy.key(parts...)
	if entry, ok := cache.newest(ctx, key); ok {
		age := time.Since(entry.ComputedAt)
		if age >= 0 && age < policy.MaxAge && (!policy.StrictRevision || entry.Revision == revision) {
			result := cacheResult{Value: entry.Value, ComputedAt: entry.ComputedAt, Cached: true}
			if age < policy.MinAge || (entry.Revision == revision && age < policy.MaxAge/2) {
				cache.stats.hits.Add(1)
				return result, nil
			}
			// Not waiting is safe: singleflight buffers the result channel.
			cache.stats.stale.Add(1)
			cache.start(policy, key, revision, compute)
			result.Refreshing = true
			return result, nil
		}
	}
	cache.stats.misses.Add(1)
	return cache.wait(ctx, cache.start(policy, key, revision, compute))
}

// newest returns the more recent of the Redis entry and this process's copy.
func (cache *readCache) newest(ctx context.Context, key string) (cacheEntry, bool) {
	entry, ok := cache.load(ctx, key)
	cache.mu.Lock()
	local, found := cache.local[key]
	cache.mu.Unlock()
	if found && (!ok || local.ComputedAt.After(entry.ComputedAt)) {
		return local, true
	}
	return entry, ok
}

func (cache *readCache) remember(policy cachePolicy, key string, entry cacheEntry) {
	if len(entry.Value) > policy.MaxBytes {
		return
	}
	cache.mu.Lock()
	defer cache.mu.Unlock()
	if existing, found := cache.local[key]; found && existing.ComputedAt.After(entry.ComputedAt) {
		return
	}
	if _, found := cache.local[key]; !found && len(cache.local) >= maxLocalEntries {
		oldest := ""
		for candidate, held := range cache.local {
			if oldest == "" || held.ComputedAt.Before(cache.local[oldest].ComputedAt) {
				oldest = candidate
			}
		}
		delete(cache.local, oldest)
	}
	cache.local[key] = entry
}

func (cache *readCache) load(ctx context.Context, key string) (cacheEntry, bool) {
	if cache.client == nil {
		return cacheEntry{}, false
	}
	ctx, cancel := context.WithTimeout(ctx, redisCommandBudget)
	defer cancel()
	raw, err := cache.client.Get(ctx, key).Bytes()
	if errors.Is(err, redis.Nil) {
		return cacheEntry{}, false
	}
	var entry cacheEntry
	if err == nil {
		err = json.Unmarshal(raw, &entry)
	}
	if err == nil && !json.Valid(entry.Value) {
		err = errCacheValueInvalid
	}
	if err != nil {
		cache.stats.redisErrors.Add(1)
		cache.logger.Warn("admin read cache unavailable; reading PostgreSQL", "key", key, "error", err)
		return cacheEntry{}, false
	}
	return entry, true
}

// start joins or begins the single computation for key. It runs with its own
// deadline so callers that give up do not cancel it for the others.
func (cache *readCache) start(policy cachePolicy, key, revision string,
	compute func(context.Context) (json.RawMessage, error),
) <-chan singleflight.Result {
	flightKey := key
	if policy.StrictRevision {
		flightKey = key + "\x00" + revision
	}
	return cache.flight.DoChan(flightKey, func() (any, error) {
		ctx, cancel := context.WithTimeout(context.Background(), policy.Timeout)
		defer cancel()
		started := time.Now()
		value, err := compute(ctx)
		cache.stats.computations.Add(1)
		cache.stats.computeNanos.Add(int64(time.Since(started)))
		if err != nil {
			cache.stats.computeErrors.Add(1)
			return nil, err
		}
		entry := cacheEntry{Revision: revision, ComputedAt: started.UTC(), Value: value}
		cache.remember(policy, key, entry)
		cache.store(policy, key, entry)
		return entry, nil
	})
}

func (cache *readCache) wait(ctx context.Context, results <-chan singleflight.Result) (cacheResult, error) {
	select {
	case <-ctx.Done():
		return cacheResult{}, ctx.Err()
	case result := <-results:
		if result.Err != nil {
			return cacheResult{}, result.Err
		}
		entry, _ := result.Val.(cacheEntry)
		return cacheResult{Value: entry.Value, ComputedAt: entry.ComputedAt}, nil
	}
}

func (cache *readCache) store(policy cachePolicy, key string, entry cacheEntry) {
	if cache.client == nil {
		return
	}
	if policy.StrictRevision {
		cache.mu.Lock()
		existing, found := cache.local[key]
		cache.mu.Unlock()
		if found && existing.ComputedAt.After(entry.ComputedAt) {
			return
		}
	}
	raw, err := json.Marshal(entry)
	if err != nil {
		return
	}
	if len(raw) > policy.MaxBytes {
		cache.stats.oversized.Add(1)
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), redisWriteBudget)
	defer cancel()
	if err := cache.client.Set(ctx, key, raw, policy.MaxAge).Err(); err != nil {
		cache.stats.redisErrors.Add(1)
		cache.logger.Warn("admin read cache write failed", "key", key, "error", err)
	}
}

// readCacheReport is the operator view of the cache: process counters since
// the API started and Redis's own memory and eviction figures.
type readCacheReport struct {
	Enabled          bool    `json:"enabled"`
	RedisReachable   bool    `json:"redis_reachable"`
	Hits             int64   `json:"hits"`
	StaleServed      int64   `json:"stale_served"`
	Misses           int64   `json:"misses"`
	Computations     int64   `json:"computations"`
	ComputeErrors    int64   `json:"compute_errors"`
	RedisErrors      int64   `json:"redis_errors"`
	Oversized        int64   `json:"oversized"`
	MeanComputeMs    float64 `json:"mean_compute_ms"`
	UsedMemoryBytes  *int64  `json:"used_memory_bytes"`
	MaxMemoryBytes   *int64  `json:"max_memory_bytes"`
	MaxMemoryPolicy  *string `json:"max_memory_policy"`
	EvictedKeys      *int64  `json:"evicted_keys"`
	CachedEntryCount *int64  `json:"cached_entry_count"`
}

func (cache *readCache) report(ctx context.Context) readCacheReport {
	stats := &cache.stats
	report := readCacheReport{
		Enabled: cache.client != nil, Hits: stats.hits.Load(), StaleServed: stats.stale.Load(),
		Misses: stats.misses.Load(), Computations: stats.computations.Load(),
		ComputeErrors: stats.computeErrors.Load(), RedisErrors: stats.redisErrors.Load(),
		Oversized: stats.oversized.Load(),
	}
	if report.Computations > 0 {
		report.MeanComputeMs = float64(stats.computeNanos.Load()) / float64(report.Computations) / 1e6
	}
	if cache.client != nil {
		cache.addRedisFigures(ctx, &report)
	}
	return report
}

func (cache *readCache) addRedisFigures(ctx context.Context, report *readCacheReport) {
	ctx, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	info, err := cache.client.Info(ctx, "memory", "stats").Result()
	if err != nil {
		return
	}
	report.RedisReachable = true
	fields := map[string]string{}
	for _, line := range strings.Split(info, "\r\n") {
		if name, value, found := strings.Cut(line, ":"); found {
			fields[name] = value
		}
	}
	report.UsedMemoryBytes = parseInfoInt(fields["used_memory"])
	report.MaxMemoryBytes = parseInfoInt(fields["maxmemory"])
	report.EvictedKeys = parseInfoInt(fields["evicted_keys"])
	if policy, ok := fields["maxmemory_policy"]; ok {
		report.MaxMemoryPolicy = &policy
	}
	var count int64
	iterator := cache.client.Scan(ctx, 0, cache.prefix+cacheKeyPrefix+"*", 100).Iterator()
	for iterator.Next(ctx) {
		count++
	}
	if iterator.Err() == nil {
		report.CachedEntryCount = &count
	}
}

func (application *App) readCacheStatus(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	application.writeJSON(response, http.StatusOK, application.cache.report(request.Context()))
}

func parseInfoInt(value string) *int64 {
	parsed, err := strconv.ParseInt(strings.TrimSpace(value), 10, 64)
	if err != nil {
		return nil
	}
	return &parsed
}
