package odds

import (
	"context"
	"encoding/json"
	"log/slog"
	"sync"
	"time"

	"github.com/redis/go-redis/v9"
	"golang.org/x/sync/singleflight"
)

const (
	defaultCacheTTL        = 10 * time.Minute
	defaultMaxStale        = 6 * time.Hour
	defaultRefreshCooldown = 60 * time.Second
	defaultFailureCooldown = 30 * time.Second
	maxLocalWindows        = 16
	// A full day is several sequential pages at 1-3 s each plus bounded retries.
	refreshBudget = 90 * time.Second
	// A request stops waiting before its own 30 s handler limit; the refresh carries on.
	maxCallerWait    = 20 * time.Second
	redisCachePrefix = "matchforge:odds:v2:"
	redisOpTimeout   = 400 * time.Millisecond
)

// CachedProvider wraps any Provider with singleflight deduplication, in-memory TTL cache,
// and optional Redis sharing so concurrent reads do not overload upstream bookmaker endpoints.
type CachedProvider struct {
	upstream        Provider
	redis           *redis.Client
	redisPrefix     string
	ttl             time.Duration
	maxStale        time.Duration
	refreshCooldown time.Duration
	failureCooldown time.Duration
	logger          *slog.Logger
	now             func() time.Time

	flight   singleflight.Group
	mu       sync.Mutex
	local    map[string]cachedSnapshot
	failures map[string]refreshFailure
}

type cachedSnapshot struct {
	snapshot    DayOddsSnapshot
	refreshedAt time.Time
}

type refreshFailure struct {
	err     *ProviderError
	retryAt time.Time
}

// NewCachedProvider constructs a cache wrapper for provider-neutral day odds snapshots.
func NewCachedProvider(
	upstream Provider,
	redisClient *redis.Client,
	redisKeyPrefix string,
	ttl, maxStale time.Duration,
	logger *slog.Logger,
) *CachedProvider {
	if ttl <= 0 {
		ttl = defaultCacheTTL
	}
	if maxStale <= 0 {
		maxStale = defaultMaxStale
	}
	return &CachedProvider{
		upstream:        upstream,
		redis:           redisClient,
		redisPrefix:     redisKeyPrefix,
		ttl:             ttl,
		maxStale:        maxStale,
		refreshCooldown: defaultRefreshCooldown,
		failureCooldown: defaultFailureCooldown,
		logger:          logger,
		now:             func() time.Time { return time.Now().UTC() },
		local:           make(map[string]cachedSnapshot),
		failures:        make(map[string]refreshFailure),
	}
}

// Health returns upstream health metrics when the underlying provider exposes them.
func (p *CachedProvider) Health() ProviderHealth {
	type healthReporter interface {
		Health() ProviderHealth
	}
	if hr, ok := p.upstream.(healthReporter); ok {
		return hr.Health()
	}
	return ProviderHealth{
		Status: StatusUnconfigured,
	}
}

// FetchSoccerDayOdds returns a cached snapshot when one is usable and refreshes it through a
// single upstream fetch per window. A snapshot past its TTL but within maxStale is returned
// at once while it refreshes, and it also stands in when a refresh fails.
func (p *CachedProvider) FetchSoccerDayOdds(
	ctx context.Context,
	startUTC, endUTC time.Time,
	forceRefresh bool,
) (DayOddsSnapshot, error) {
	if p.upstream == nil {
		return DayOddsSnapshot{}, &ProviderError{
			Status:  StatusUnconfigured,
			Code:    "provider_nil",
			Message: "odds provider is not configured",
		}
	}
	key := startUTC.UTC().Format(time.RFC3339) + "|" + endUTC.UTC().Format(time.RFC3339)
	now := p.now().UTC()
	entry, retained := p.retained(ctx, key, now)

	if failure := p.coolingDown(key, now); failure != nil {
		return p.fallback(entry, retained, failure)
	}
	if retained {
		age := now.Sub(entry.refreshedAt)
		fresh := age < p.ttl && !entry.snapshot.Partial || age < p.refreshCooldown
		if fresh && (!forceRefresh || age < p.refreshCooldown) {
			return cachedCopy(entry.snapshot), nil
		}
	}

	refresh := p.flight.DoChan(key, func() (any, error) {
		return p.refresh(key, startUTC, endUTC, forceRefresh)
	})
	if retained && !forceRefresh {
		return cachedCopy(entry.snapshot), nil
	}
	wait := time.NewTimer(maxCallerWait)
	defer wait.Stop()
	select {
	case result := <-refresh:
		if result.Err != nil {
			return p.fallback(entry, retained, AsProviderError("", result.Err))
		}
		return result.Val.(DayOddsSnapshot), nil
	case <-ctx.Done():
		return p.fallback(entry, retained, AsProviderError("", ctx.Err()))
	case <-wait.C:
		return p.fallback(entry, retained, AsProviderError("", context.DeadlineExceeded))
	}
}

// refresh runs detached from the request that triggered it, so a slow multi-page fetch still
// completes and serves the next reader.
func (p *CachedProvider) refresh(key string, startUTC, endUTC time.Time, force bool) (DayOddsSnapshot, error) {
	ctx, cancel := context.WithTimeout(context.Background(), refreshBudget)
	defer cancel()
	snap, err := p.upstream.FetchSoccerDayOdds(ctx, startUTC, endUTC, force)
	now := p.now().UTC()
	if err != nil {
		failure := AsProviderError("", err)
		p.mu.Lock()
		p.failures[key] = refreshFailure{err: failure, retryAt: now.Add(p.failureCooldown)}
		p.mu.Unlock()
		if p.logger != nil {
			p.logger.Warn("odds refresh failed", "window", key, "status", failure.Status, "code", failure.Code, "error", err)
		}
		return DayOddsSnapshot{}, failure
	}
	if snap.Partial {
		if previous, ok := p.retained(ctx, key, now); ok {
			snap.Events = keepMissingEvents(snap.Events, previous.snapshot.Events, now.Add(-p.maxStale))
		}
		if p.logger != nil {
			p.logger.Warn("odds refresh incomplete", "window", key, "events", len(snap.Events))
		}
	}
	p.writeLocal(key, snap, now)
	p.writeRedis(ctx, key, snap)
	return snap, nil
}

// keepMissingEvents fills the gaps of a partial fetch with earlier events. Each event keeps its
// own read time, so the normal staleness rule still applies to it.
func keepMissingEvents(current, previous []EventOdds, oldest time.Time) []EventOdds {
	present := make(map[string]struct{}, len(current))
	for _, event := range current {
		present[event.EventID] = struct{}{}
	}
	for _, event := range previous {
		if _, ok := present[event.EventID]; !ok && event.LastRead.After(oldest) {
			current = append(current, event)
		}
	}
	return current
}

func cachedCopy(snap DayOddsSnapshot) DayOddsSnapshot {
	snap.Cached = true
	return snap
}

func (p *CachedProvider) fallback(entry cachedSnapshot, retained bool, failure *ProviderError) (DayOddsSnapshot, error) {
	if !retained {
		return DayOddsSnapshot{}, failure
	}
	snap := cachedCopy(entry.snapshot)
	snap.RefreshError = failure
	return snap, nil
}

func (p *CachedProvider) coolingDown(key string, now time.Time) *ProviderError {
	p.mu.Lock()
	defer p.mu.Unlock()
	failure, ok := p.failures[key]
	if !ok {
		return nil
	}
	if !now.Before(failure.retryAt) {
		delete(p.failures, key)
		return nil
	}
	return failure.err
}

// retained returns the last good snapshot for a window while it is within maxStale.
func (p *CachedProvider) retained(ctx context.Context, key string, now time.Time) (cachedSnapshot, bool) {
	p.mu.Lock()
	entry, ok := p.local[key]
	if ok && now.Sub(entry.refreshedAt) > p.maxStale {
		delete(p.local, key)
		ok = false
	}
	p.mu.Unlock()
	if ok {
		return entry, true
	}
	snap, ok := p.readRedis(ctx, key)
	if !ok || now.Sub(snap.FetchedAt) > p.maxStale {
		return cachedSnapshot{}, false
	}
	p.writeLocal(key, snap, snap.FetchedAt)
	return cachedSnapshot{snapshot: snap, refreshedAt: snap.FetchedAt}, true
}

func (p *CachedProvider) writeLocal(key string, snap DayOddsSnapshot, refreshedAt time.Time) {
	p.mu.Lock()
	defer p.mu.Unlock()
	delete(p.failures, key)
	p.local[key] = cachedSnapshot{snapshot: snap, refreshedAt: refreshedAt}
	for len(p.local) > maxLocalWindows {
		oldestKey := ""
		for candidate, entry := range p.local {
			if oldestKey == "" || entry.refreshedAt.Before(p.local[oldestKey].refreshedAt) {
				oldestKey = candidate
			}
		}
		delete(p.local, oldestKey)
	}
}

func (p *CachedProvider) readRedis(ctx context.Context, key string) (DayOddsSnapshot, bool) {
	if p.redis == nil {
		return DayOddsSnapshot{}, false
	}
	rctx, cancel := context.WithTimeout(ctx, redisOpTimeout)
	defer cancel()
	raw, err := p.redis.Get(rctx, p.redisPrefix+redisCachePrefix+key).Bytes()
	if err != nil {
		return DayOddsSnapshot{}, false
	}
	var snap DayOddsSnapshot
	if err := json.Unmarshal(raw, &snap); err != nil {
		return DayOddsSnapshot{}, false
	}
	return snap, true
}

func (p *CachedProvider) writeRedis(ctx context.Context, key string, snap DayOddsSnapshot) {
	if p.redis == nil {
		return
	}
	payload, err := json.Marshal(snap)
	if err != nil {
		return
	}
	rctx, cancel := context.WithTimeout(ctx, redisOpTimeout)
	defer cancel()
	if err := p.redis.Set(rctx, p.redisPrefix+redisCachePrefix+key, payload, p.maxStale).Err(); err != nil && p.logger != nil {
		p.logger.Debug("odds redis cache write skipped", "error", err)
	}
}
