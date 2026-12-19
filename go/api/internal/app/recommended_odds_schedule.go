package app

import (
	"context"
	"net/http"
	"time"

	"football-forecasting/go/api/internal/odds"
	"football-forecasting/go/api/internal/sportybetdirect"
)

const defaultSportyBetDirectLookahead = 48 * time.Hour

// SportyBetDirectSyncProgress exposes operational progress and lifecycle classification
// for MatchForge's single central SportyBet Direct synchronization worker.
type SportyBetDirectSyncProgress struct {
	Provider           string             `json:"provider"`
	Lifecycle          odds.SyncLifecycle `json:"lifecycle"`
	Stage              string             `json:"stage"`
	Activity           string             `json:"activity"`
	FixturesDiscovered int                `json:"fixtures_discovered"`
	FixturesProcessed  int                `json:"fixtures_processed"`
	MarketsRetrieved   int                `json:"markets_retrieved"`
	QuotesStored       int                `json:"quotes_stored"`
	FailedRequests     int                `json:"failed_requests"`
	SkippedFixtures    int                `json:"skipped_fixtures"`
	LastSuccessUTC     *time.Time         `json:"last_success_utc,omitempty"`
	FreshnessStatus    string             `json:"freshness_status"`
	LastError          string             `json:"last_error,omitempty"`
}

// SportyBetDirectCollectionResult summarizes one pre-match collection pass.
type SportyBetDirectCollectionResult struct {
	SkippedReason      string `json:"skipped_reason,omitempty"`
	FixturesDiscovered int    `json:"fixtures_discovered"`
	QuotesBuilt        int    `json:"quotes_built"`
	QuotesPersisted    int    `json:"quotes_persisted"`
}

type sportyBetQuoteStore interface {
	RecommendedDayData(ctx context.Context, filters FixtureFilters) (RecommendedDayInput, error)
	RecordRecommendationOddsQuotes(ctx context.Context, quotes []RecommendationOddsQuote) (int, error)
}

func (application *App) updateOddsSyncProgress(fn func(*SportyBetDirectSyncProgress)) {
	application.oddsSyncMu.Lock()
	defer application.oddsSyncMu.Unlock()
	fn(&application.oddsSyncProgress)
}

func (application *App) oddsSyncProgressSnapshot() SportyBetDirectSyncProgress {
	application.oddsSyncMu.RLock()
	defer application.oddsSyncMu.RUnlock()
	return application.oddsSyncProgress
}

// oddsHealth handles GET /v1/admin/odds/health, returning evidence-backed health
// telemetry and sync progress for the central SportyBet Direct odds provider.
func (application *App) oddsHealth(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Cache-Control", "private, no-store")
	var h odds.ProviderHealth
	if application.sportyBetClient != nil {
		h = application.sportyBetClient.Health()
	} else {
		h = odds.ProviderHealth{
			Provider: sportybetdirect.ProviderName,
			Status:   odds.StatusUnconfigured,
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"provider": h,
		"sync":     application.oddsSyncProgressSnapshot(),
	})
}

// runSportyBetDirectSyncSchedule periodically refreshes pre-match SportyBet Direct
// quotes when SPORTYBET_DIRECT_SYNC_ENABLED=true. It declares PERMANENT lifecycle.
func (application *App) runSportyBetDirectSyncSchedule(ctx context.Context) {
	interval := application.config.SportyBetDirectPreMatchInterval
	if !application.config.SportyBetDirectSyncEnabled || interval <= 0 {
		return
	}
	if application.sportyBetClient != nil {
		application.sportyBetClient.SetSyncState(odds.SyncLifecyclePermanent, "STARTING")
	}
	application.updateOddsSyncProgress(func(p *SportyBetDirectSyncProgress) {
		p.Provider = sportybetdirect.ProviderName
		p.Lifecycle = odds.SyncLifecyclePermanent
		p.Stage = "RUNNING"
		p.Activity = "Scheduled pre-match SportyBet Direct synchronization"
		p.FreshnessStatus = "PENDING"
	})

	ticker := time.NewTicker(interval)
	defer ticker.Stop()

	for {
		if _, err := application.CollectSportyBetDirectPreMatchQuotes(ctx, time.Now().UTC()); err != nil && ctx.Err() == nil && application.logger != nil {
			application.logger.Warn("SportyBet Direct pre-match collection failed", "error", err)
		}
		select {
		case <-ctx.Done():
			application.updateOddsSyncProgress(func(p *SportyBetDirectSyncProgress) {
				p.Stage = "STOPPED"
				p.Activity = "Context canceled"
			})
			return
		case <-ticker.C:
		}
	}
}

// CollectSportyBetDirectPreMatchQuotes runs one pre-match collection pass and persists
// timestamped observations to football.recommendation_odds_quotes with provider='sportybet_direct'.
func (application *App) CollectSportyBetDirectPreMatchQuotes(ctx context.Context, now time.Time) (SportyBetDirectCollectionResult, error) {
	if !application.config.SportyBetDirectSyncEnabled {
		return SportyBetDirectCollectionResult{SkippedReason: "SPORTYBET_DIRECT_SYNC_DISABLED"}, nil
	}
	if application.oddsProvider == nil {
		return SportyBetDirectCollectionResult{SkippedReason: "PROVIDER_UNCONFIGURED"}, nil
	}
	store, ok := application.product.(sportyBetQuoteStore)
	if !ok {
		return SportyBetDirectCollectionResult{SkippedReason: "STORE_UNAVAILABLE"}, nil
	}

	nowUTC := now.UTC()
	endUTC := nowUTC.Add(defaultSportyBetDirectLookahead)
	application.updateOddsSyncProgress(func(p *SportyBetDirectSyncProgress) {
		p.Stage = "FETCHING"
		p.Activity = "Fetching upcoming SportyBet NG fixtures and markets"
	})

	snap, err := application.oddsProvider.FetchSoccerDayOdds(ctx, nowUTC, endUTC, true)
	if err == nil && snap.RefreshError != nil {
		// An earlier snapshot is fine for display but is not a new observation.
		err = snap.RefreshError
	}
	if err != nil {
		application.updateOddsSyncProgress(func(p *SportyBetDirectSyncProgress) {
			p.FailedRequests++
			p.Stage = "DEGRADED"
			p.FreshnessStatus = "STALE"
			p.LastError = err.Error()
		})
		return SportyBetDirectCollectionResult{}, err
	}

	marketsRetrieved := 0
	for _, ev := range snap.Events {
		marketsRetrieved += len(ev.Markets)
	}

	dayInput, err := store.RecommendedDayData(ctx, FixtureFilters{
		Start: nowUTC,
		End:   endUTC,
	})
	if err != nil {
		application.updateOddsSyncProgress(func(p *SportyBetDirectSyncProgress) {
			p.Stage = "DEGRADED"
			p.LastError = err.Error()
		})
		return SportyBetDirectCollectionResult{FixturesDiscovered: len(snap.Events)}, err
	}

	maxStaleness := application.config.SportyBetDirectMaxStaleness
	if maxStaleness <= 0 {
		maxStaleness = 6 * time.Hour
	}
	quotes := BuildRecommendationOddsQuotes(dayInput, snap, nil, nowUTC, maxStaleness)
	persisted := 0
	if len(quotes) > 0 {
		persisted, err = store.RecordRecommendationOddsQuotes(ctx, quotes)
		if err != nil {
			application.updateOddsSyncProgress(func(p *SportyBetDirectSyncProgress) {
				p.Stage = "DEGRADED"
				p.LastError = err.Error()
			})
			return SportyBetDirectCollectionResult{
				FixturesDiscovered: len(snap.Events),
				QuotesBuilt:        len(quotes),
			}, err
		}
	}

	application.updateOddsSyncProgress(func(p *SportyBetDirectSyncProgress) {
		p.Stage = "IDLE_BETWEEN_RUNS"
		p.Activity = "Pre-match SportyBet Direct snapshot persisted"
		p.FixturesDiscovered = len(snap.Events)
		p.FixturesProcessed = len(dayInput.Fixtures)
		p.MarketsRetrieved = marketsRetrieved
		p.QuotesStored += persisted
		t := nowUTC
		p.LastSuccessUTC = &t
		p.FreshnessStatus = "FRESH"
		p.LastError = ""
	})
	if application.sportyBetClient != nil {
		application.sportyBetClient.SetSyncState(odds.SyncLifecyclePermanent, "HEALTHY")
	}

	return SportyBetDirectCollectionResult{
		FixturesDiscovered: len(snap.Events),
		QuotesBuilt:        len(quotes),
		QuotesPersisted:    persisted,
	}, nil
}

func mustLoadLagosLocation() *time.Location {
	loc, err := time.LoadLocation("Africa/Lagos")
	if err != nil {
		return time.FixedZone("WAT", 3600)
	}
	return loc
}
