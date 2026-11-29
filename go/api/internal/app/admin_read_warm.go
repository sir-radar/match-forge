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
	// After a restart a slow overview section has no last good value yet, so the
	// first overview is incomplete and not cached. The section keeps running and
	// records its late result; the retry then completes from it.
	adminReadWarmRetry = resolutionOverviewRefresh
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
		if application.warmAdminReads(ctx) {
			timer.Reset(adminReadWarmInterval)
		} else {
			timer.Reset(adminReadWarmRetry)
		}
	}
}

// warmAdminReads reports whether the overview is now cached complete.
func (application *App) warmAdminReads(ctx context.Context) bool {
	complete := true
	// Each read has its own deadline: a slow overview must not use up the registry's.
	if runner, ok := application.syncRunner.(resolutionRunner); ok {
		readCtx, cancel := context.WithTimeout(ctx, resolutionDeadline)
		result, err := application.executeResolution(readCtx, runner, resolutionRequest{Operation: "read", View: "overview"})
		complete = err == nil && completeResolutionOverview(result)
		if err != nil && ctx.Err() == nil {
			application.logger.Warn("warm resolution overview", "error", err)
		}
		cancel()
	}
	if _, ok := application.product.(*PostgresProductStore); ok {
		readCtx, cancel := context.WithTimeout(ctx, resolutionDeadline)
		// The registry's default page: no date, every source on one page.
		if _, err := application.product.ExternalSourceRegistry(readCtx, "", ExternalPredictionFilters{}); err != nil && ctx.Err() == nil {
			application.logger.Warn("warm external source registry", "error", err)
		}
		cancel()
	}
	return complete
}
