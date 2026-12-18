package odds

import (
	"context"
	"fmt"
	"time"
)

const (
	// BookmakerSportyBetNG is the canonical bookmaker key for SportyBet Nigeria.
	BookmakerSportyBetNG = "sportybet_ng"
	// BookmakerTitleSportyBetNG is the human-readable display title for SportyBet Nigeria.
	BookmakerTitleSportyBetNG = "SportyBet NG"
	// DefaultRegion is the default sportsbook region code.
	DefaultRegion = "ng"
)

// Provider status codes for odds availability and degradation reporting.
const (
	StatusOK           = "OK"
	StatusUnconfigured = "UNCONFIGURED"
	StatusAuthFailed   = "AUTH_FAILED"
	StatusExpired      = "EXPIRED"
	StatusRateLimited  = "RATE_LIMITED"
	StatusUnavailable  = "UNAVAILABLE"
)

// Provider is the provider-neutral server-side boundary for retrieving soccer odds snapshots.
type Provider interface {
	FetchSoccerDayOdds(ctx context.Context, startUTC, endUTC time.Time, forceRefresh bool) (DayOddsSnapshot, error)
}

// LiveProvider extends Provider with in-play odds retrieval and health reporting.
type LiveProvider interface {
	Provider
	FetchLiveSoccerOdds(ctx context.Context) (DayOddsSnapshot, error)
	Health() ProviderHealth
}

// FixtureOddsReader supports targeted single-fixture odds retrieval.
type FixtureOddsReader interface {
	FetchEventOdds(ctx context.Context, providerEventID string, live bool) (EventOdds, error)
}

// ProviderError represents a sanitized odds-provider failure that never exposes credentials.
type ProviderError struct {
	Provider string
	Status   string
	Code     string
	Message  string
	Err      error
}

func (e *ProviderError) Error() string {
	prefix := e.Provider
	if prefix == "" {
		prefix = "odds"
	}
	if e.Message != "" {
		return fmt.Sprintf("%s (%s): %s", prefix, e.Status, e.Message)
	}
	return fmt.Sprintf("%s (%s)", prefix, e.Status)
}

func (e *ProviderError) Unwrap() error {
	return e.Err
}

// OutcomeOdds is one priced selection returned by a bookmaker.
type OutcomeOdds struct {
	Name    string   `json:"name"`
	Price   float64  `json:"price"`
	Side    string   `json:"side,omitempty"`
	Point   *float64 `json:"point,omitempty"`
	Team    string   `json:"team,omitempty"`
	Unit    string   `json:"unit,omitempty"`
	QuoteID string   `json:"quote_id,omitempty"`
	Period  string   `json:"period,omitempty"`
}

// MarketOdds is one market block for a bookmaker on an event.
type MarketOdds struct {
	Key        string        `json:"key"`
	LastUpdate time.Time     `json:"last_update"`
	Outcomes   []OutcomeOdds `json:"outcomes"`
}

// EventOdds holds normalized bookmaker odds for one soccer fixture.
type EventOdds struct {
	EventID        string       `json:"event_id"`
	SportKey       string       `json:"sport_key"`
	SportTitle     string       `json:"sport_title"`
	CompetitionKey string       `json:"competition_key"`
	CommenceTime   time.Time    `json:"commence_time"`
	HomeTeam       string       `json:"home_team"`
	AwayTeam       string       `json:"away_team"`
	BookmakerKey   string       `json:"bookmaker_key"`
	BookmakerName  string       `json:"bookmaker_name"`
	LastUpdate     time.Time    `json:"last_update"`
	LastRead       time.Time    `json:"last_read"`
	Markets        []MarketOdds `json:"markets"`
}

// DayOddsSnapshot is the normalized, cacheable odds payload for a match-day window.
type DayOddsSnapshot struct {
	Provider    string      `json:"provider"`
	Bookmaker   string      `json:"bookmaker"`
	Region      string      `json:"region"`
	FetchedAt   time.Time   `json:"fetched_at"`
	ProcessedAt time.Time   `json:"processed_at"`
	Cached      bool        `json:"cached"`
	Events      []EventOdds `json:"events"`
}
