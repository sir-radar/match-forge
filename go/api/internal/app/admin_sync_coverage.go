package app

import (
	"context"
	"encoding/json"
	"errors"
	"strconv"
	"time"
)

// Coverage counts history, fixtures, mappings and quota in one statement whose
// history part scans every match-history decision; on the operating database
// it took 6-9 seconds and then more than the 30-second request deadline. It
// changes only when syncs commit, so it is cached and recomputed at most once a
// minute, and only after a new admin:sync event. The response says when it was
// computed. Quota and live-score counts inside it can therefore be up to a
// minute plus one computation old.
var syncCoveragePolicy = cachePolicy{
	Name: "sync-coverage", Version: 1, MinAge: time.Minute, MaxAge: 15 * time.Minute,
	MaxBytes: 64 << 10, Timeout: 3 * time.Minute,
}

// Coverage states reported beside the runs.
const (
	coverageCurrent    = "CURRENT"
	coverageRefreshing = "REFRESHING"
	coverageComputing  = "COMPUTING"
)

type syncCoverageResult struct {
	Coverage   *Coverage
	Status     string
	ComputedAt *time.Time
}

func (application *App) syncCoverage(ctx context.Context, checkpoint string) (syncCoverageResult, error) {
	revision := checkpoint
	if revision == "" {
		// Without committed events a minute bucket stands in for the revision.
		revision = "minute:" + strconv.FormatInt(time.Now().Unix()/60, 10)
	}
	// A page waits a third of the request deadline (10 s by default) for a
	// coverage it cannot serve from the cache; the computation continues for
	// the next request and the page shows the runs meanwhile.
	waitCtx, cancel := context.WithTimeout(ctx, application.config.HandlerTimeout/3)
	defer cancel()
	result, err := application.cache.Read(waitCtx, syncCoveragePolicy, revision, []string{"admin"},
		func(ctx context.Context) (json.RawMessage, error) {
			coverage, err := application.syncRunner.Coverage(ctx)
			if err != nil {
				return nil, err
			}
			return json.Marshal(coverage)
		})
	if errors.Is(err, context.DeadlineExceeded) && ctx.Err() == nil {
		return syncCoverageResult{Status: coverageComputing}, nil
	}
	if err != nil {
		return syncCoverageResult{}, err
	}
	var coverage Coverage
	if err = json.Unmarshal(result.Value, &coverage); err != nil {
		return syncCoverageResult{}, err
	}
	calculateHistoryThroughput(coverage.ProviderHistory, application.config.HistorySyncInterval)
	status := coverageCurrent
	if result.Refreshing {
		status = coverageRefreshing
	}
	return syncCoverageResult{Coverage: &coverage, Status: status, ComputedAt: &result.ComputedAt}, nil
}
