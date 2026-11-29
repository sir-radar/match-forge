package app

import (
	"context"
	"encoding/json"
	"strconv"
	"time"
)

// The two slowest Admin reads are computed in the background and kept warm, so
// no viewer waits for a cold computation (V3 R12): once shortly after start
// (Redis may hold nothing after a restart) and then well within their stale
// limit. Each refresh is one bounded read, a few seconds every few minutes.
var (
	adminReadWarmDelay    = 20 * time.Second
	adminReadWarmInterval = resolutionOverviewStaleLimit / 3
)

// External source aggregates scan every prediction and compute its current
// comparison. Source attributes, lifecycle and runtime are read live beside them.
var externalSourceAggregatePolicy = cachePolicy{
	Name: "external-source-aggregates", Version: 1, MinAge: resolutionOverviewRefresh,
	MaxAge: resolutionOverviewStaleLimit, MaxBytes: 256 << 10, Timeout: resolutionDeadline,
}

func (application *App) externalSourceAggregates(ctx context.Context, key []string,
	compute func(context.Context) (json.RawMessage, error),
) (json.RawMessage, error) {
	if application.cache == nil {
		return compute(ctx)
	}
	revision := strconv.FormatInt(time.Now().Unix()/int64(resolutionOverviewRefresh/time.Second), 10)
	result, err := application.cache.Read(ctx, externalSourceAggregatePolicy, revision,
		append([]string{application.config.DatabaseURL}, key...), compute)
	return result.Value, err
}

func (application *App) keepAdminReadsWarm(ctx context.Context) {
	if application.cache == nil {
		return
	}
	timer := time.NewTimer(adminReadWarmDelay)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
		}
		application.warmAdminReads(ctx)
		timer.Reset(adminReadWarmInterval)
	}
}

func (application *App) warmAdminReads(ctx context.Context) {
	readCtx, cancel := context.WithTimeout(ctx, resolutionDeadline)
	defer cancel()
	if runner, ok := application.syncRunner.(resolutionRunner); ok {
		if _, err := application.executeResolution(readCtx, runner, resolutionRequest{Operation: "read", View: "overview"}); err != nil && ctx.Err() == nil {
			application.logger.Warn("warm resolution overview", "error", err)
		}
	}
	if _, ok := application.product.(*PostgresProductStore); ok {
		// The registry's default page: no date, every source on one page.
		if _, err := application.product.ExternalSourceRegistry(readCtx, "", ExternalPredictionFilters{}); err != nil && ctx.Err() == nil {
			application.logger.Warn("warm external source registry", "error", err)
		}
	}
}
