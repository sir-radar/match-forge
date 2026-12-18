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
	defaultRefreshCooldown = 60 * time.Second
	redisCachePrefix       = "matchforge:odds:v2:"
	redisOpTimeout         = 400 * time.Millisecond
)

// CachedProvider wraps any Provider with singleflight deduplication, in-memory TTL cache,
// and optional Redis sharing so concurrent reads do not overload upstream bookmaker endpoints.
type CachedProvider struct {
	upstream        Provider
	redis           *redis.Client
	redisPrefix     string
	ttl             time.Duration
	refreshCooldown time.Duration
	logger          *slog.Logger
	now             func() time.Time

	flight singleflight.Group
	mu     sync.Mutex
	local  map[string]cachedSnapshot
}

type cachedSnapshot struct {
	snapshot    DayOddsSnapshot
	expiresAt   time.Time
	lastRefresh time.Time
}

// NewCachedProvider constructs a cache wrapper for provider-neutral day odds snapshots.
func NewCachedProvider(
	upstream Provider,
	redisClient *redis.Client,
	redisKeyPrefix string,
	ttl time.Duration,
	logger *slog.Logger,
) *CachedProvider {
	if ttl <= 0 {
		ttl = defaultCacheTTL
	}
	return &CachedProvider{
		upstream:        upstream,
		redis:           redisClient,
		redisPrefix:     redisKeyPrefix,
		ttl:             ttl,
		refreshCooldown: defaultRefreshCooldown,
		logger:          logger,
		now:             func() time.Time { return time.Now().UTC() },
		local:           make(map[string]cachedSnapshot),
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

// FetchSoccerDayOdds returns a cached snapshot when fresh, or fetches from upstream once via singleflight.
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

	if entry, ok := p.readLocal(key, now); ok {
		if !forceRefresh || now.Sub(entry.lastRefresh) < p.refreshCooldown {
			snap := entry.snapshot
			snap.Cached = true
			return snap, nil
		}
	}

	if !forceRefresh {
		if snap, ok := p.readRedis(ctx, key); ok {
			p.writeLocal(key, snap, now)
			snap.Cached = true
			return snap, nil
		}
	}

	val, err, _ := p.flight.Do(key, func() (any, error) {
		fetchCtx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		snap, fetchErr := p.upstream.FetchSoccerDayOdds(fetchCtx, startUTC, endUTC, forceRefresh)
		if fetchErr != nil {
			return DayOddsSnapshot{}, fetchErr
		}
		p.writeLocal(key, snap, p.now().UTC())
		p.writeRedis(fetchCtx, key, snap)
		return snap, nil
	})
	if err != nil {
		return DayOddsSnapshot{}, err
	}
	return val.(DayOddsSnapshot), nil
}

func (p *CachedProvider) readLocal(key string, now time.Time) (cachedSnapshot, bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	entry, ok := p.local[key]
	if !ok || now.After(entry.expiresAt) {
		if ok {
			delete(p.local, key)
		}
		return cachedSnapshot{}, false
	}
	return entry, true
}

func (p *CachedProvider) writeLocal(key string, snap DayOddsSnapshot, now time.Time) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if len(p.local) >= 32 {
		for k, v := range p.local {
			if now.After(v.expiresAt) {
				delete(p.local, k)
			}
		}
	}
	p.local[key] = cachedSnapshot{
		snapshot:    snap,
		expiresAt:   now.Add(p.ttl),
		lastRefresh: now,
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
	if err := p.redis.Set(rctx, p.redisPrefix+redisCachePrefix+key, payload, p.ttl).Err(); err != nil && p.logger != nil {
		p.logger.Debug("odds redis cache write skipped", "error", err)
	}
}
