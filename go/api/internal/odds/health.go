package odds

import "time"

// SyncLifecycle classifies whether a synchronization operation is permanent or temporary.
type SyncLifecycle string

const (
	SyncLifecyclePermanent SyncLifecycle = "PERMANENT"
	SyncLifecycleTemporary SyncLifecycle = "TEMPORARY"
	SyncLifecycleIdle      SyncLifecycle = "IDLE"
)

// ProviderHealth exposes evidence-backed availability, latency, coverage, and data-quality
// metrics for an odds provider. Healthy is only true when a recent successful retrieval
// occurred within the configured staleness threshold (never merely because a worker is running).
type ProviderHealth struct {
	Provider                string        `json:"provider"`
	Healthy                 bool          `json:"healthy"`
	Status                  string        `json:"status"`
	LastSuccessUTC          *time.Time    `json:"last_success_utc,omitempty"`
	LastAttemptUTC          *time.Time    `json:"last_attempt_utc,omitempty"`
	LastError               string        `json:"last_error,omitempty"`
	TotalRequests           int64         `json:"total_requests"`
	SuccessfulRequests      int64         `json:"successful_requests"`
	FailedRequests          int64         `json:"failed_requests"`
	RateLimitHits           int64         `json:"rate_limit_hits"`
	LastLatencyMS           int64         `json:"last_latency_ms"`
	UpcomingFixturesCovered int           `json:"upcoming_fixtures_covered"`
	LiveFixturesCovered     int           `json:"live_fixtures_covered"`
	ExcludedGoalsCovered    int           `json:"excluded_goals_covered"`
	PriceChangesDetected    int64         `json:"price_changes_detected"`
	InvalidOddsSkipped      int64         `json:"invalid_odds_skipped"`
	DuplicateEventsSkipped  int64         `json:"duplicate_events_skipped"`
	StaleSelections         int           `json:"stale_selections"`
	FreshnessAgeSeconds     *float64      `json:"freshness_age_seconds,omitempty"`
	SyncMode                SyncLifecycle `json:"sync_mode,omitempty"`
	SyncStage               string        `json:"sync_stage,omitempty"`
}
