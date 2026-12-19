package app

import (
	"context"
	"encoding/json"
	"strconv"
	"time"
)

// The slowest reads are computed in the background and kept warm, so no viewer
// waits for a cold computation (V3 R12): once shortly after start (Redis may
// hold nothing after a restart) and then well within their stale limit. Each
// refresh is one bounded read, a few seconds every few minutes.
var (
	adminReadWarmDelay    = 20 * time.Second
	fixtureDayWarmDelay   = 2 * time.Second
	adminReadWarmInterval = resolutionOverviewStaleLimit / 3
	// After a restart a slow overview section has no last good value yet, so the
	// first overview is incomplete and not cached. The section keeps running and
	// records its late result; the retry then completes from it.
	adminReadWarmRetry = resolutionOverviewRefresh
	// Refreshing at half of MaxAge keeps a warmed day servable at all times.
	fixtureDayWarmInterval = fixtureDayCachePolicy.MaxAge / 2
)

// External source aggregates scan every prediction and compute its current
// comparison. Source attributes, lifecycle and runtime are read live beside them.
// The computation runs detached, so it may outlast the viewer's deadline: cut off
// there on a loaded database, it never filled the cache and every viewer timed out.
var externalSourceAggregatePolicy = cachePolicy{
	Name: "external-source-aggregates", Version: 1, MinAge: resolutionOverviewRefresh,
	MaxAge: resolutionOverviewStaleLimit, MaxBytes: 256 << 10, Timeout: resolutionOverviewComputeDeadline,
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

// keepFixtureDaysWarm keeps the days people open first, today and its neighbours,
// ready to serve. The cache skips the computation when nothing changed.
func (application *App) keepFixtureDaysWarm(ctx context.Context) {
	if application.cache == nil {
		return
	}
	timer := time.NewTimer(fixtureDayWarmDelay)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
		}
		application.warmFixtureDays(ctx)
		timer.Reset(fixtureDayWarmInterval)
	}
}

func (application *App) warmFixtureDays(ctx context.Context) {
	location := mustLoadLagosLocation()
	today := application.utcNow().In(location)
	for _, offset := range []int{0, 1, -1} {
		date := today.AddDate(0, 0, offset).Format("2006-01-02")
		day, err := time.Parse("2006-01-02", date)
		if err != nil {
			return
		}
		var filters FixtureFilters
		filters.setMatchday(day, location)
		readCtx, cancel := context.WithTimeout(ctx, fixtureDayCachePolicy.Timeout)
		// Fresh waits for the computation, so the days are built one at a time.
		if _, _, err := application.cachedFixtureDay(readCtx, date, filters, true); err != nil && ctx.Err() == nil {
			application.logger.Warn("warm fixture day", "date", date, "error", err)
		}
		cancel()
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
		// The External Predictions page lists the public sources, which have their own aggregates.
		readCtx, cancel = context.WithTimeout(ctx, resolutionDeadline)
		if _, err := application.product.ExternalPredictionSources(readCtx, ExternalPredictionFilters{PublicRegistry: true}); err != nil && ctx.Err() == nil {
			application.logger.Warn("warm public prediction sources", "error", err)
		}
		cancel()
	}
	return complete
}
