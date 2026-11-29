package app

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"strconv"
	"time"
)

// The overview is advisory and shows its snapshot time. Case pages, details,
// previews and approvals continue to read the owners directly.
const resolutionOverviewRefresh = 30 * time.Second

// A cold overview takes about 13 s to compute. Between visits a viewer gets the
// last complete overview (with its snapshot time) while it refreshes in the
// background, instead of waiting whenever no one looked in the last minute (V3 R12).
const resolutionOverviewStaleLimit = 15 * time.Minute

// The computation runs detached from the viewer, who still waits at most
// resolutionDeadline. A fresh Python worker after a restart needs its start-up
// plus the 15 s section limit; at the viewer's 25 s deadline the bridge killed
// it, and with it the late sections' last good values, so every warm-up after
// a restart was incomplete again (V3 R12, release 4d652538).
const resolutionOverviewComputeDeadline = 60 * time.Second

var resolutionOverviewPolicy = cachePolicy{
	Name: "resolution-overview", Version: 1, MinAge: resolutionOverviewRefresh, MaxAge: resolutionOverviewStaleLimit,
	MaxBytes: 64 << 10, Timeout: resolutionOverviewComputeDeadline,
}

type uncachedResolutionOverview struct{ resolutionResult }

func (uncachedResolutionOverview) Error() string { return "incomplete resolution overview" }

func (application *App) executeResolution(ctx context.Context, runner resolutionRunner, input resolutionRequest) (resolutionResult, error) {
	if input.Operation != "read" || input.View != "overview" || application.cache == nil {
		return runner.Resolution(ctx, input)
	}
	revision := strconv.FormatInt(time.Now().Unix()/int64(resolutionOverviewRefresh/time.Second), 10)
	cached, err := application.cache.Read(ctx, resolutionOverviewPolicy, revision, application.resolutionOverviewScope(),
		func(computeCtx context.Context) (json.RawMessage, error) {
			result, failure := runner.Resolution(computeCtx, resolutionRequest{Operation: "read", View: "overview"})
			if failure != nil {
				return nil, failure
			}
			if !completeResolutionOverview(result) {
				return nil, uncachedResolutionOverview{result}
			}
			return result.Data, nil
		})
	var uncached uncachedResolutionOverview
	if errors.As(err, &uncached) {
		return uncached.resolutionResult, nil
	}
	return resolutionResult{StatusCode: http.StatusOK, Data: cached.Value}, err
}

// readCache hashes the scope before using it in Redis. The database and retained
// files can differ between app instances even when they share a Redis server.
func (application *App) resolutionOverviewScope() []string {
	return []string{application.config.DatabaseURL, application.config.RepoRoot, os.Getenv("FOOTBALL_DATA_ROOT")}
}

func completeResolutionOverview(result resolutionResult) bool {
	var overview struct {
		GeneratedAt time.Time                  `json:"generated_at"`
		Errors      map[string]json.RawMessage `json:"errors"`
	}
	return result.StatusCode == http.StatusOK && json.Unmarshal(result.Data, &overview) == nil &&
		!overview.GeneratedAt.IsZero() && overview.Errors != nil && len(overview.Errors) == 0
}
