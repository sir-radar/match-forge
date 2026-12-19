package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

var (
	errProductUnavailable = errors.New("product data unavailable")
	errProductNotFound    = errors.New("product record not found")
)

type CompetitionFilters struct {
	Continent         string
	Country           string
	Division          int
	ForecastAvailable *bool
}

type FixtureFilters struct {
	Start                time.Time
	End                  time.Time
	CompetitionID        string
	Country              string
	Continent            string
	ForecastAvailability string
	Rivalry              string
	// FixtureIDs narrows a day to the fixtures a change named.
	FixtureIDs []string
	dayWindows []fixtureDayWindow
	// dateOnly is the stored stamp of a fixture known only by its date on the
	// requested day (end of that UTC day): served on that day in every time zone.
	dateOnly time.Time
}

type fixtureDayWindow struct{ start, end time.Time }

// setMatchday intersects each timezone offset period with the requested civil day.
// A shift at midnight can skip all or part of a day, or split it in two.
func (filters *FixtureFilters) setMatchday(day time.Time, location *time.Location) {
	next := day.AddDate(0, 0, 1)
	// IANA UTC offsets are less than 24 hours in either direction.
	first, last := day.Add(-24*time.Hour), next.Add(24*time.Hour)
	var windows []fixtureDayWindow
	for cursor := first; cursor.Before(last); {
		local := cursor.In(location)
		_, offsetSeconds := local.Zone()
		boundary := fixtureZoneEnd(local, last)
		offset := time.Duration(offsetSeconds) * time.Second
		start, end := day.Add(-offset), next.Add(-offset)
		if start.Before(cursor) {
			start = cursor
		}
		if end.After(boundary) {
			end = boundary
		}
		if start.Before(end) {
			if tail := len(windows) - 1; tail >= 0 && windows[tail].end.Equal(start) {
				windows[tail].end = end
			} else {
				windows = append(windows, fixtureDayWindow{start, end})
			}
		}
		cursor = boundary
	}
	filters.Start, filters.End = day, day
	if len(windows) > 0 {
		filters.Start, filters.End = windows[0].start, windows[len(windows)-1].end
	}
	filters.dayWindows = windows
	filters.dateOnly = time.Date(day.Year(), day.Month(), day.Day(), 23, 59, 59, 999999000, time.UTC)
}

func fixtureZoneEnd(local, last time.Time) time.Time {
	_, end := local.ZoneBounds()
	if end.IsZero() || end.After(last) {
		return last
	}
	if !end.After(local) {
		// Go's extrapolated timezone rules can report a 365-day year end
		// on December 31 of a leap year. Look up the next UTC day instead.
		return local.UTC().Truncate(24 * time.Hour).Add(24 * time.Hour)
	}
	return end.UTC()
}

const maxFixtureRefetch = 100

// fixtureSnapshotStore returns fixtures with the event checkpoint read in the same snapshot.
type fixtureSnapshotStore interface {
	FixtureSnapshot(context.Context, FixtureFilters, []string) ([]FixtureGroup, string, error)
}

type fixtureDayRevisionStore interface {
	FixtureDayRevision(context.Context, []string) (fixtureDayRevision, error)
}

// A cached day behind the latest data is served at once while it refreshes: its body carries the
// event checkpoint it was built at, and the page replays every later change from there.
var fixtureDayCachePolicy = cachePolicy{
	Name:     "fixture-day",
	Version:  2,
	MaxAge:   10 * time.Minute,
	MaxBytes: 8 << 20,
	Timeout:  45 * time.Second,
}

type ExternalPredictionFilters struct {
	PublicRegistry bool
	Archive        bool
	IncludeSources bool
	SkipConsensus  bool
	Search         string
	Settlement     string
	Page           int
	PageSize       int
	Date           time.Time
	DateFrom       time.Time
	DateTo         time.Time
	Source         string
	ExcludeSources []string
	Continent      string
	Country        string
	Competition    string
	Market         string
	Agreement      string
	MinProbability *float64
	FixtureID      string
	Rivalry        string
	// Chunk reads the archive in bounded keyset chunks; nil reads it whole.
	Chunk *ExternalPredictionChunk
}

type PerformanceFilters struct {
	Continent        string
	Country          string
	CompetitionID    string
	Rating           string
	MinimumForecasts int
	Horizon          string
	Page             int
	PageSize         int
}

type ProductStore interface {
	Competitions(context.Context, CompetitionFilters) ([]Competition, error)
	Fixtures(context.Context, FixtureFilters) ([]FixtureGroup, error)
	LiveFixture(context.Context, string) (LiveMatch, error)
	FixtureContext(context.Context, string) (MatchContext, error)
	ForecastHistory(context.Context, string) ([]ForecastRevision, error)
	Forecast(context.Context, string, string) (Forecast, error)
	ForecastInterpretation(context.Context, string, string) (ForecastInterpretation, error)
	MarketReliability(context.Context, string) (MarketReliability, error)
	Standings(context.Context, string) ([]StandingRow, error)
	Performance(context.Context, string, string) (Performance, error)
	Performances(context.Context, PerformanceFilters) (PerformancePage, error)
	LeagueIntelligence(context.Context, string) (LeagueIntelligenceResponse, error)
	CompetitionIntelligence(context.Context, string, string) (CompetitionIntelligenceResponse, error)
	ExternalPredictions(context.Context, ExternalPredictionFilters) (ExternalPredictionPage, error)
	ExternalPredictionSources(context.Context, ExternalPredictionFilters) ([]ExternalPredictionSource, error)
	ExternalSourceRegistry(context.Context, string, ExternalPredictionFilters) (ExternalSourceRegistry, error)
	ExternalCollectionActivity(context.Context, string, int, int, time.Time) (ExternalCollectionActivity, error)
	FixtureHighProbabilityMarkets(context.Context, string) (FixtureHighProbabilityMarkets, error)
	RecommendedDayData(context.Context, FixtureFilters) (RecommendedDayInput, error)
	MarketThresholds(context.Context) (MarketThresholdsView, error)
	MarketThresholdHistory(context.Context, string, int) ([]MarketThresholdAuditEvent, error)
	UpdateGlobalMarketThreshold(context.Context, UpdateGlobalThresholdRequest, string) (MarketThresholdsView, error)
	UpdateRecommendedMinOdds(context.Context, UpdateRecommendedMinOddsRequest, string) (MarketThresholdsView, error)
	SetMarketThresholdOverride(context.Context, string, SetMarketThresholdRequest, string) (MarketThresholdsView, error)
	ResetMarketThresholdOverride(context.Context, string, ResetMarketThresholdRequest, string) (MarketThresholdsView, error)
	BulkResetMarketThresholdOverrides(context.Context, BulkResetThresholdsRequest, string) (MarketThresholdsView, error)
	RestoreMarketThreshold(context.Context, RestoreThresholdRequest, string) (MarketThresholdsView, error)
}

type unavailableProductStore struct{}

func (unavailableProductStore) Competitions(context.Context, CompetitionFilters) ([]Competition, error) {
	return nil, errProductUnavailable
}
func (unavailableProductStore) Fixtures(context.Context, FixtureFilters) ([]FixtureGroup, error) {
	return nil, errProductUnavailable
}
func (unavailableProductStore) LiveFixture(context.Context, string) (LiveMatch, error) {
	return LiveMatch{}, errProductUnavailable
}
func (unavailableProductStore) FixtureContext(context.Context, string) (MatchContext, error) {
	return MatchContext{}, errProductUnavailable
}
func (unavailableProductStore) ForecastHistory(context.Context, string) ([]ForecastRevision, error) {
	return nil, errProductUnavailable
}
func (unavailableProductStore) Forecast(context.Context, string, string) (Forecast, error) {
	return Forecast{}, errProductUnavailable
}
func (unavailableProductStore) ForecastInterpretation(context.Context, string, string) (ForecastInterpretation, error) {
	return ForecastInterpretation{}, errProductUnavailable
}
func (unavailableProductStore) MarketReliability(context.Context, string) (MarketReliability, error) {
	return MarketReliability{}, errProductUnavailable
}
func (unavailableProductStore) Standings(context.Context, string) ([]StandingRow, error) {
	return nil, errProductUnavailable
}
func (unavailableProductStore) Performance(context.Context, string, string) (Performance, error) {
	return Performance{}, errProductUnavailable
}
func (unavailableProductStore) Performances(context.Context, PerformanceFilters) (PerformancePage, error) {
	return PerformancePage{}, errProductUnavailable
}
func (unavailableProductStore) LeagueIntelligence(context.Context, string) (LeagueIntelligenceResponse, error) {
	return LeagueIntelligenceResponse{}, errProductUnavailable
}
func (unavailableProductStore) CompetitionIntelligence(context.Context, string, string) (CompetitionIntelligenceResponse, error) {
	return CompetitionIntelligenceResponse{}, errProductUnavailable
}
func (unavailableProductStore) ExternalPredictions(context.Context, ExternalPredictionFilters) (ExternalPredictionPage, error) {
	return ExternalPredictionPage{}, errProductUnavailable
}
func (unavailableProductStore) ExternalPredictionSources(context.Context, ExternalPredictionFilters) ([]ExternalPredictionSource, error) {
	return nil, errProductUnavailable
}

func (unavailableProductStore) ExternalSourceRegistry(context.Context, string, ExternalPredictionFilters) (ExternalSourceRegistry, error) {
	return ExternalSourceRegistry{}, errProductUnavailable
}

func (unavailableProductStore) ExternalCollectionActivity(context.Context, string, int, int, time.Time) (ExternalCollectionActivity, error) {
	return ExternalCollectionActivity{}, errProductUnavailable
}

func (unavailableProductStore) FixtureHighProbabilityMarkets(context.Context, string) (FixtureHighProbabilityMarkets, error) {
	return FixtureHighProbabilityMarkets{}, errProductUnavailable
}

func (unavailableProductStore) RecommendedDayData(context.Context, FixtureFilters) (RecommendedDayInput, error) {
	return RecommendedDayInput{}, errProductUnavailable
}

func (unavailableProductStore) MarketThresholds(context.Context) (MarketThresholdsView, error) {
	return MarketThresholdsView{}, errProductUnavailable
}

func (unavailableProductStore) MarketThresholdHistory(context.Context, string, int) ([]MarketThresholdAuditEvent, error) {
	return nil, errProductUnavailable
}

func (unavailableProductStore) UpdateGlobalMarketThreshold(context.Context, UpdateGlobalThresholdRequest, string) (MarketThresholdsView, error) {
	return MarketThresholdsView{}, errProductUnavailable
}

func (unavailableProductStore) UpdateRecommendedMinOdds(context.Context, UpdateRecommendedMinOddsRequest, string) (MarketThresholdsView, error) {
	return MarketThresholdsView{}, errProductUnavailable
}

func (unavailableProductStore) SetMarketThresholdOverride(context.Context, string, SetMarketThresholdRequest, string) (MarketThresholdsView, error) {
	return MarketThresholdsView{}, errProductUnavailable
}

func (unavailableProductStore) ResetMarketThresholdOverride(context.Context, string, ResetMarketThresholdRequest, string) (MarketThresholdsView, error) {
	return MarketThresholdsView{}, errProductUnavailable
}

func (unavailableProductStore) BulkResetMarketThresholdOverrides(context.Context, BulkResetThresholdsRequest, string) (MarketThresholdsView, error) {
	return MarketThresholdsView{}, errProductUnavailable
}

func (unavailableProductStore) RestoreMarketThreshold(context.Context, RestoreThresholdRequest, string) (MarketThresholdsView, error) {
	return MarketThresholdsView{}, errProductUnavailable
}

type Competition struct {
	ID                 string              `json:"id"`
	Name               string              `json:"name"`
	Country            string              `json:"country"`
	Continent          string              `json:"continent"`
	Division           *int                `json:"division"`
	Type               string              `json:"type"`
	Season             string              `json:"season"`
	Availability       Availability        `json:"availability"`
	AvailabilityStatus string              `json:"availability_status"`
	Sources            map[string][]string `json:"sources"`
}

type Availability struct {
	Fixtures  bool `json:"fixtures"`
	Results   bool `json:"results"`
	Standings bool `json:"standings"`
	H2H       bool `json:"h2h"`
	Forecast  bool `json:"forecast"`
	XG        bool `json:"xg"`
	TeamStats bool `json:"team_stats"`
}

type FixtureGroup struct {
	Competition Competition `json:"competition"`
	Fixtures    []Fixture   `json:"fixtures"`
}

type Fixture struct {
	Freshness            string           `json:"freshness,omitempty"`
	ID                   string           `json:"id"`
	KickoffAt            time.Time        `json:"kickoff_at"`
	Status               string           `json:"status"`
	Home                 Team             `json:"home"`
	Away                 Team             `json:"away"`
	HomeScore            *int             `json:"home_score"`
	ResultScoreBasis     string           `json:"result_score_basis"`
	AwayScore            *int             `json:"away_score"`
	Venue                *string          `json:"venue"`
	Round                *string          `json:"round"`
	ForecastAvailability string           `json:"forecast_availability"`
	Forecast             *ForecastSummary `json:"forecast"`
	Provider             *string          `json:"provider"`
	ProviderStatus       *string          `json:"provider_status"`
	MatchMinute          *int             `json:"match_minute"`
	AddedTime            *int             `json:"added_time"`
	Period               *string          `json:"period"`
	LastSuccessfulUpdate *time.Time       `json:"last_successful_update"`
	Stale                bool             `json:"stale"`
	LifecycleState       string           `json:"lifecycle_state,omitempty"`
	RecoveryBlocker      string           `json:"recovery_blocker,omitempty"`
	// ScoreAvailability says why an in-play fixture has, or lacks, a score.
	ScoreAvailability      string                         `json:"score_availability,omitempty"`
	GoalScorers            []LiveEvent                    `json:"goal_scorers"`
	Rivalry                *FixtureRivalry                `json:"rivalry"`
	HighProbabilityMarkets *FixtureHighProbabilitySummary `json:"high_probability_markets,omitempty"`
	GoalScoringOutlook     *FixtureGoalScoringOutlook     `json:"goal_scoring_outlook,omitempty"`
	// Version is the committed event version of this fixture; 0 before any event.
	Version int64 `json:"version"`
	// StaleAfter is the served observation's freshness deadline, when known.
	StaleAfter *time.Time `json:"stale_after"`
	// Visibility names why a record the serving view hides is listed:
	// DUPLICATE_UNCONSOLIDATED or PROVISIONAL_UNMAPPED. Omitted for served fixtures.
	Visibility string `json:"visibility,omitempty"`
}

// FixtureRivalry is display-only registry membership. It is never read by
// forecasting and never changes a forecast, its hashes or its availability.
type FixtureRivalry struct {
	ID      string   `json:"id"`
	Name    string   `json:"name"`
	Kind    string   `json:"kind"`
	Types   []string `json:"types"`
	Summary string   `json:"summary"`
}

// rivalryFilterSQL maps the public rivalry filter to a condition on the
// LEFT JOIN LATERAL football.fixture_rivalry(...) alias "rivalry".
func rivalryFilterSQL(value string) (string, error) {
	switch value {
	case "":
		return "", nil
	case "exclude":
		return " AND rivalry.rivalry_id IS NULL", nil
	case "only":
		return " AND rivalry.rivalry_id IS NOT NULL", nil
	default:
		return "", errors.New("rivalry must be exclude or only")
	}
}

// Score availability codes for in-play fixtures. They describe evidence held
// by MatchForge, never a guessed score.
const (
	ScoreAvailable              = "AVAILABLE"
	ScoreAwaitingProviderUpdate = "AWAITING_PROVIDER_UPDATE"
	ScoreSourceNotCovered       = "SOURCE_NOT_COVERED"
	ScoreIdentityReviewRequired = "IDENTITY_REVIEW_REQUIRED"
	ScoreSourceFreshnessUnknown = "SOURCE_FRESHNESS_UNKNOWN"
)

// scoreAvailability classifies an in-play fixture between kickoff and the overdue
// threshold, the window in which lifecycle_state is LIVE or, for a paused match,
// AWAITING_RESULT. Before kickoff it is absent (the fixture is UPCOMING), and after
// the window lifecycle_state and recovery_blocker explain a missing result instead.
func scoreAvailability(fixture Fixture, now time.Time, identityStatus *string, liveProviderBound *bool) string {
	if !scoreDiagnosed(fixture, now) {
		return ""
	}
	if fixture.HomeScore != nil && fixture.AwayScore != nil {
		return ScoreAvailable
	}
	switch {
	case identityStatus != nil && *identityStatus != "VERIFIED":
		return ScoreIdentityReviewRequired
	case liveProviderBound == nil || !*liveProviderBound:
		return ScoreSourceNotCovered
	case fixture.Freshness == "FRESH":
		return ScoreAwaitingProviderUpdate
	default:
		return ScoreSourceFreshnessUnknown
	}
}

// scoreDiagnosed is true for an in-play status inside the in-play window.
func scoreDiagnosed(fixture Fixture, now time.Time) bool {
	switch fixture.Status {
	case "LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED":
		return withinPlayWindow(fixture.KickoffAt, now)
	}
	return false
}

// resultOverdueAfter covers regulation, extra time, a shootout and normal delays.
const resultOverdueAfter = 4 * time.Hour

// withinPlayWindow is the span from kickoff to the overdue threshold in which an
// unresolved status is current rather than a missing result. lifecycleState and
// scoreAvailability share it so a row never carries both explanations.
func withinPlayWindow(kickoff, now time.Time) bool {
	elapsed := now.Sub(kickoff)
	return elapsed >= 0 && elapsed <= resultOverdueAfter
}

// Presentation states of a fixture's lifecycle, for display and filtering only. The
// stored football status stays authoritative, and elapsed time never produces a result.
const (
	lifecycleUpcoming           = "UPCOMING"
	lifecycleLive               = "LIVE"
	lifecycleAwaitingResult     = "AWAITING_RESULT"
	lifecycleRecoveryInProgress = "RECOVERY_IN_PROGRESS"
	lifecycleRecoveryBlocked    = "RECOVERY_BLOCKED"
	lifecycleFinished           = "FINISHED"
	lifecycleNotPlayed          = "NOT_PLAYED"
)

// RecoverySignal summarizes result recovery for an overdue fixture: whether a
// recovery provider can be asked at all, and the per-provider outcomes so far.
// Active counts providers still checking; Conflict, Identity and Window record the
// blocking outcomes (a conflicting result, an identity refusal, a date outside the
// provider's plan window).
type RecoverySignal struct {
	Verified bool
	Routed   bool
	Checks   int
	Active   int
	Conflict bool
	Identity bool
	Window   bool
	// Exhausted is true when every checked provider reached the recovery horizon
	// without a final (RESULT_UNAVAILABLE). Elapsed time still never produces a result.
	Exhausted bool
}

// lifecycleState derives the presentation state and, for a blocked recovery, why.
func lifecycleState(status string, kickoff, now time.Time, recovery *RecoverySignal) (string, string) {
	switch status {
	case "FINISHED", "AWARDED":
		return lifecycleFinished, ""
	case "POSTPONED", "CANCELLED", "ABANDONED":
		return lifecycleNotPlayed, ""
	}
	if now.Before(kickoff) {
		return lifecycleUpcoming, ""
	}
	if withinPlayWindow(kickoff, now) {
		// A suspended or interrupted match is not in play, and a past kickoff still
		// stored as SCHEDULED has no newer status yet.
		if status == "LIVE" || status == "HALF_TIME" {
			return lifecycleLive, ""
		}
		return lifecycleAwaitingResult, ""
	}
	return overdueState(recovery)
}

// overdueState names what recovery is doing for a fixture with no result long after
// kickoff. A provider still checking outranks a blocked one.
func overdueState(recovery *RecoverySignal) (string, string) {
	switch {
	case recovery == nil:
		return lifecycleAwaitingResult, ""
	case !recovery.Verified:
		return lifecycleRecoveryBlocked, "IDENTITY_BLOCKED"
	case !recovery.Routed:
		return lifecycleRecoveryBlocked, "SOURCE_UNAVAILABLE"
	case recovery.Active > 0:
		return lifecycleRecoveryInProgress, ""
	case recovery.Identity:
		return lifecycleRecoveryBlocked, "IDENTITY_BLOCKED"
	case recovery.Conflict:
		return lifecycleRecoveryBlocked, "CONFLICTING_EVIDENCE"
	case recovery.Window:
		return lifecycleRecoveryBlocked, "PROVIDER_RESTRICTED"
	case recovery.Exhausted:
		return lifecycleRecoveryBlocked, "RESULT_UNAVAILABLE"
	case recovery.Checks > 0:
		return lifecycleRecoveryBlocked, "EVIDENCE_UNQUALIFIED"
	}
	return lifecycleAwaitingResult, ""
}

type LiveEvent struct {
	ID         string  `json:"id"`
	Type       string  `json:"type"`
	TeamID     *string `json:"team_id"`
	TeamSide   *string `json:"team_side"`
	PlayerID   *string `json:"player_id"`
	PlayerName *string `json:"player_name"`
	Minute     *int    `json:"minute"`
	AddedTime  *int    `json:"added_time"`
	Period     *string `json:"period"`
	OwnGoal    bool    `json:"own_goal"`
	Penalty    bool    `json:"penalty"`
	Disallowed bool    `json:"disallowed"`
	Provider   string  `json:"provider"`
}

type LiveStatistic struct {
	Metric        string   `json:"metric"`
	Label         string   `json:"label"`
	Period        string   `json:"period"`
	Home          *float64 `json:"home"`
	Away          *float64 `json:"away"`
	Unit          string   `json:"unit"`
	OriginalField string   `json:"original_field"`
	Available     bool     `json:"available"`
}

type LiveSource struct {
	SourceUpdatedAt *time.Time `json:"source_updated_at,omitempty"`
	OrderingBasis   string     `json:"ordering_basis,omitempty"`
	Freshness       string     `json:"freshness,omitempty"`
	Provider        string     `json:"provider"`
	ProviderMatchID string     `json:"provider_match_id"`
	ObservedAt      time.Time  `json:"observed_at"`
	LastFetchedAt   time.Time  `json:"last_fetched_at"`
	Stale           bool       `json:"stale"`
}

type LiveMatch struct {
	ScoreConflict            bool            `json:"score_conflict,omitempty"`
	FixtureID                string          `json:"fixture_id"`
	Status                   string          `json:"status"`
	Home                     Team            `json:"home"`
	Away                     Team            `json:"away"`
	HomeScore                *int            `json:"home_score"`
	AwayScore                *int            `json:"away_score"`
	MatchMinute              *int            `json:"match_minute"`
	AddedTime                *int            `json:"added_time"`
	Period                   *string         `json:"period"`
	Events                   []LiveEvent     `json:"events"`
	Statistics               []LiveStatistic `json:"statistics"`
	ScoreSource              *LiveSource     `json:"score_source"`
	EventSource              *LiveSource     `json:"event_source"`
	StatsSource              *LiveSource     `json:"statistics_source"`
	Availability             map[string]bool `json:"availability"`
	Partial                  bool            `json:"partial"`
	ResourceIdentityConflict bool            `json:"resource_identity_conflict,omitempty"`
}

type TeamStanding struct {
	Position int    `json:"position"`
	Label    string `json:"label"`
	Scope    string `json:"scope"`
	Group    string `json:"group,omitempty"`
}

type Team struct {
	ID       string        `json:"id"`
	Name     string        `json:"name"`
	CrestURL *string       `json:"crest_url"`
	Standing *TeamStanding `json:"standing,omitempty"`
}

type ForecastSummary struct {
	ID                string             `json:"id"`
	ExpectedHomeGoals float64            `json:"expected_home_goals"`
	ExpectedAwayGoals float64            `json:"expected_away_goals"`
	Probabilities     map[string]float64 `json:"probabilities"`
}

type Forecast struct {
	ForecastSummary
	FixtureID          string                   `json:"fixture_id"`
	ModelLabel         string                   `json:"model_label"`
	ModelAlgorithm     string                   `json:"model_algorithm_version"`
	CreatedAt          time.Time                `json:"created_at"`
	FootballCutoff     time.Time                `json:"football_cutoff"`
	KnowledgeCutoff    time.Time                `json:"knowledge_cutoff"`
	KnowledgeMode      string                   `json:"knowledge_mode"`
	PublicationMode    string                   `json:"publication_mode"`
	ScoreMatrix        []map[string]interface{} `json:"score_matrix"`
	ScoreMatrixVersion string                   `json:"score_matrix_version"`
}

// ForecastInterpretation carries the Python-built interpretation report as
// stored. The API checks its checksum and identity but never recomputes it.
type ForecastInterpretation struct {
	FixtureID      string          `json:"fixture_id"`
	ForecastID     string          `json:"forecast_id"`
	Status         string          `json:"status"`
	Interpretation json.RawMessage `json:"interpretation"`
}

// MarketReliability carries the Python-built history of headline market
// selections for one competition, unchanged.
type MarketReliability struct {
	CompetitionID string          `json:"competition_id"`
	Status        string          `json:"status"`
	Reliability   json.RawMessage `json:"reliability"`
}

type FormMatch struct {
	KickoffAt        time.Time `json:"kickoff_at"`
	Opponent         string    `json:"opponent"`
	Venue            string    `json:"venue"`
	GoalsFor         int       `json:"goals_for"`
	GoalsAgainst     int       `json:"goals_against"`
	Result           string    `json:"result"`
	FixtureID        string    `json:"fixture_id,omitempty"`
	ResultClass      string    `json:"result_class,omitempty"`
	ScoreBasis       string    `json:"score_basis,omitempty"`
	CompetitionScope string    `json:"competition_scope,omitempty"`
	Verification     string    `json:"verification,omitempty"`
	HTHomeGoals      *int      `json:"ht_home_goals,omitempty"`
	HTAwayGoals      *int      `json:"ht_away_goals,omitempty"`
	HTHomeCorners    *int      `json:"ht_home_corners,omitempty"`
	HTAwayCorners    *int      `json:"ht_away_corners,omitempty"`
	FTHomeCorners    *int      `json:"ft_home_corners,omitempty"`
	FTAwayCorners    *int      `json:"ft_away_corners,omitempty"`
	HomeYellowCards  *int      `json:"home_yellow_cards,omitempty"`
	AwayYellowCards  *int      `json:"away_yellow_cards,omitempty"`
	HomeRedCards     *int      `json:"home_red_cards,omitempty"`
	AwayRedCards     *int      `json:"away_red_cards,omitempty"`
}

// FormWindow is one policy-governed selection; FixtureIDs trace every symbol.
type FormWindow struct {
	Basis           string   `json:"basis"`
	Scope           string   `json:"scope"`
	Venue           string   `json:"venue"`
	Requested       int      `json:"requested"`
	Actual          int      `json:"actual"`
	Coverage        string   `json:"coverage"`
	Flags           []string `json:"flags"`
	Results         string   `json:"results"`
	FixtureIDs      []string `json:"fixture_ids"`
	OldestKickoffAt *string  `json:"oldest_kickoff_at"`
	Fingerprint     string   `json:"fingerprint"`
}

type TeamForm struct {
	TeamID            string                `json:"team_id"`
	Windows           map[string]FormWindow `json:"windows"`
	PendingFixtureIDs []string              `json:"pending_fixture_ids"`
}

type FormContext struct {
	PolicyVersion string   `json:"policy_version"`
	Order         string   `json:"order"`
	DefaultWindow string   `json:"default_window"`
	Home          TeamForm `json:"home"`
	Away          TeamForm `json:"away"`
}

type H2HMatch struct {
	KickoffAt time.Time `json:"kickoff_at"`
	HomeTeam  string    `json:"home_team"`
	AwayTeam  string    `json:"away_team"`
	HomeGoals int       `json:"home_goals"`
	AwayGoals int       `json:"away_goals"`
	HomeXG    *float64  `json:"home_xg"`
	AwayXG    *float64  `json:"away_xg"`
}

type H2HSummary struct {
	Meetings  int `json:"meetings"`
	HomeWins  int `json:"home_wins"`
	Draws     int `json:"draws"`
	AwayWins  int `json:"away_wins"`
	HomeGoals int `json:"home_goals"`
	AwayGoals int `json:"away_goals"`
}

type TeamStatistics struct {
	RecentMatches       int     `json:"recent_matches"`
	GoalsFor            int     `json:"goals_for"`
	GoalsAgainst        int     `json:"goals_against"`
	AverageGoalsFor     float64 `json:"average_goals_for"`
	AverageGoalsAgainst float64 `json:"average_goals_against"`
}

type MatchContext struct {
	FixtureID          string                 `json:"fixture_id"`
	HomeForm           []FormMatch            `json:"home_form"`
	AwayForm           []FormMatch            `json:"away_form"`
	Form               *FormContext           `json:"form"`
	H2H                []H2HMatch             `json:"h2h"`
	H2HSummary         H2HSummary             `json:"h2h_summary"`
	HomeStats          *TeamStatistics        `json:"home_team_statistics"`
	AwayStats          *TeamStatistics        `json:"away_team_statistics"`
	Standings          []StandingRow          `json:"standings"`
	DataStatus         map[string]bool        `json:"data_availability"`
	Availability       []AvailabilityContext  `json:"availability"`
	PredictedLineups   []LineupContext        `json:"predicted_lineups"`
	ConfirmedLineups   []LineupContext        `json:"confirmed_lineups"`
	CoachContext       []CoachContext         `json:"coach_context"`
	RestContext        map[string]RestContext `json:"rest_context"`
	ContextProvenance  []ContextProvenance    `json:"context_provenance"`
	ContextMissingness []string               `json:"context_missingness"`
}

type AvailabilityContext struct {
	TeamID           string    `json:"team_id"`
	PlayerID         *string   `json:"player_id"`
	ProviderPlayerID string    `json:"provider_player_id"`
	Type             string    `json:"availability_type"`
	State            string    `json:"availability_state"`
	Reason           *string   `json:"reason"`
	ObservedAt       time.Time `json:"observed_at"`
	KnownAt          time.Time `json:"known_at"`
	Provider         string    `json:"provider"`
}

type LineupPlayerContext struct {
	PlayerID             *string  `json:"player_id"`
	ProviderPlayerID     string   `json:"provider_player_id"`
	Role                 string   `json:"role"`
	Position             string   `json:"position"`
	NormalizedPosition   string   `json:"normalized_position"`
	GridPosition         *string  `json:"grid_position"`
	AvailabilityState    string   `json:"availability_state"`
	SelectionReason      *string  `json:"selection_reason"`
	ReplacedPlayerID     *string  `json:"replaced_player_id"`
	ReplacementReason    *string  `json:"replacement_reason"`
	PreferenceScore      *float64 `json:"preference_score"`
	HistoricalStartCount *int     `json:"historical_start_count"`
	SlotStatus           string   `json:"slot_status"`
}

type LineupContext struct {
	ID                    string                `json:"lineup_observation_id"`
	TeamID                string                `json:"team_id"`
	Mode                  string                `json:"lineup_mode"`
	Formation             *string               `json:"formation"`
	CoachID               *string               `json:"coach_id"`
	PredictionConfidence  *string               `json:"prediction_confidence"`
	CoachContext          *string               `json:"coach_context"`
	SupersedesPredictedID *string               `json:"supersedes_predicted_lineup_id"`
	ObservedAt            time.Time             `json:"observed_at"`
	KnownAt               time.Time             `json:"known_at"`
	Players               []LineupPlayerContext `json:"players"`
}

type CoachContext struct {
	TeamID               string `json:"team_id"`
	CoachID              string `json:"coach_id"`
	CoachTenureDays      int    `json:"coach_tenure_days"`
	MatchesUnderCoach    int    `json:"matches_under_coach"`
	CoachChangedRecently bool   `json:"coach_changed_recently"`
}

type RestContext struct {
	DaysSinceLastMatch *float64 `json:"days_since_last_match"`
	MatchesLast3Days   int      `json:"matches_last_3_days"`
	MatchesLast7Days   int      `json:"matches_last_7_days"`
	MatchesLast14Days  int      `json:"matches_last_14_days"`
	MatchesLast30Days  int      `json:"matches_last_30_days"`
	DaysToNextMatch    *float64 `json:"days_to_next_match"`
}

type ContextProvenance struct {
	Provider         string    `json:"provider"`
	SourceSnapshotID string    `json:"source_snapshot_id"`
	SourceChecksum   string    `json:"source_checksum"`
	KnownAt          time.Time `json:"known_at"`
}

type ForecastRevision struct {
	ForecastID                    string         `json:"forecast_id"`
	FixtureID                     string         `json:"fixture_id"`
	IssuedAt                      time.Time      `json:"issued_at"`
	FootballCutoff                time.Time      `json:"football_cutoff"`
	KnowledgeCutoff               time.Time      `json:"knowledge_cutoff"`
	ForecastHorizon               string         `json:"forecast_horizon"`
	SupersedesForecastID          *string        `json:"supersedes_forecast_id"`
	ModelID                       string         `json:"model_id"`
	ArtifactSHA256                string         `json:"artifact_sha256"`
	PredictiveInputSnapshotSHA256 string         `json:"predictive_input_snapshot_sha256"`
	ContextSnapshotSHA256         string         `json:"context_snapshot_sha256"`
	RevisionReasonCodes           []string       `json:"revision_reason_codes"`
	NewInformationIDs             []string       `json:"new_information_ids"`
	ProbabilityPayload            map[string]any `json:"probability_payload"`
	PayloadSHA256                 string         `json:"payload_sha256"`
}

type StandingRow struct {
	Position       int    `json:"position"`
	TeamID         string `json:"team_id"`
	Team           string `json:"team"`
	Played         int    `json:"played"`
	Won            int    `json:"won"`
	Drawn          int    `json:"drawn"`
	Lost           int    `json:"lost"`
	GoalsFor       int    `json:"goals_for"`
	GoalsAgainst   int    `json:"goals_against"`
	GoalDifference int    `json:"goal_difference"`
	Points         int    `json:"points"`
	// SourceProvider stored the row; Basis and Rules say what the table means.
	SourceProvider string `json:"source_provider"`
	Basis          string `json:"basis"`
	Rules          string `json:"rules"`
}

type Performance struct {
	ReportStatus           string                   `json:"report_status,omitempty"`
	CompetitionID          string                   `json:"competition_id"`
	AnalyticsPolicyVersion string                   `json:"analytics_policy_version"`
	AnalyticsHorizon       string                   `json:"analytics_horizon"`
	League                 string                   `json:"league"`
	Country                string                   `json:"country"`
	Continent              string                   `json:"continent"`
	Rating                 string                   `json:"rating"`
	Forecasts              int                      `json:"forecasts"`
	OutcomeHitRate         *float64                 `json:"outcome_hit_rate"`
	Brier                  *float64                 `json:"brier"`
	LogLoss                *float64                 `json:"log_loss"`
	BaselineBrier          *float64                 `json:"baseline_brier"`
	BaselineLogLoss        *float64                 `json:"baseline_log_loss"`
	ExactScoreRate         *float64                 `json:"exact_score_rate"`
	TopThreeRate           *float64                 `json:"top_three_score_rate"`
	TopFiveRate            *float64                 `json:"top_five_score_rate"`
	TotalsHitRate          *float64                 `json:"total_goals_hit_rate"`
	BTTSHitRate            *float64                 `json:"btts_hit_rate"`
	LatestFiftyBrier       *float64                 `json:"latest_fifty_brier"`
	LatestFiftyLog         *float64                 `json:"latest_fifty_log_loss"`
	LatestBaseBrier        *float64                 `json:"latest_fifty_baseline_brier"`
	LatestBaseLog          *float64                 `json:"latest_fifty_baseline_log_loss"`
	MonthlySeries          []PerformancePeriod      `json:"monthly_series,omitempty"`
	Distribution           *PerformanceDistribution `json:"distribution,omitempty"`
	SeasonBreakdown        []PerformanceSeason      `json:"season_breakdown,omitempty"`
	Trend                  *PerformanceTrend        `json:"trend,omitempty"`
}

type Pagination struct {
	Page       int `json:"page"`
	PageSize   int `json:"page_size"`
	TotalItems int `json:"total_items"`
	TotalPages int `json:"total_pages"`
}

type PerformancePage struct {
	Performance []Performance `json:"performance"`
	Pagination  Pagination    `json:"pagination"`
	Checkpoint  string        `json:"checkpoint,omitempty"`
}

type ExternalSourceSummary struct {
	Code              string `json:"code"`
	Name              string `json:"name"`
	TrackedSelections int    `json:"tracked_selections"`
}

type ExternalPredictionPage struct {
	Predictions []ExternalPrediction     `json:"predictions"`
	Pagination  Pagination               `json:"pagination"`
	Consensus   []ExternalConsensus      `json:"consensus"`
	Sources     []ExternalSourceSummary  `json:"sources,omitempty"`
	Chunk       *ExternalPredictionChunk `json:"-"`
	// ConsensusUnavailable reports that the consensus passed its time limit; the
	// predictions are complete.
	ConsensusUnavailable bool `json:"-"`
}

type ExternalConsensus struct {
	ID        string    `json:"id"`
	Fixture   string    `json:"fixture"`
	Market    string    `json:"market"`
	Kickoff   time.Time `json:"kickoff"`
	Selection string    `json:"selection"`
	Count     int       `json:"count"`
	Total     int       `json:"total"`
	Agreement string    `json:"agreement"`
	// Sources excluded from Total because they published contradictory picks.
	Conflicting int `json:"conflicting_sources"`
}

type ExternalPrediction struct {
	SourceCode                   string              `json:"source_code"`
	FixtureIdentityStatus        *string             `json:"fixture_identity_status"`
	SourceDateStatus             string              `json:"source_date_status"`
	SourceRevisionConflict       bool                `json:"source_revision_conflict"`
	ComparisonStatus             string              `json:"comparison_status,omitempty"`
	ComparisonReason             *string             `json:"comparison_reason,omitempty"`
	ID                           string              `json:"id"`
	Source                       string              `json:"source"`
	SourcePage                   string              `json:"source_page"`
	PredictionDate               string              `json:"prediction_date"`
	OriginalDateText             string              `json:"original_date_text"`
	CollectedAt                  time.Time           `json:"collected_at"`
	FixtureID                    *string             `json:"fixture_id"`
	KickoffAt                    *time.Time          `json:"kickoff_at"`
	Competition                  string              `json:"competition"`
	HomeTeam                     string              `json:"home_team"`
	AwayTeam                     string              `json:"away_team"`
	Market                       string              `json:"market"`
	Selection                    string              `json:"selection"`
	MatchStatus                  string              `json:"match_status"`
	FixtureAssociation           *string             `json:"fixture_association,omitempty"`
	Association                  ExternalAssociation `json:"association"`
	MatchForgeProbability        *float64            `json:"matchforge_probability"`
	Agreement                    string              `json:"agreement"`
	SettlementState              string              `json:"settlement_state"`
	SettlementRevisionID         *string             `json:"settlement_revision_id,omitempty"`
	SettlementRecordedAt         *time.Time          `json:"settlement_recorded_at,omitempty"`
	SettlementVerificationReason *string             `json:"settlement_verification_reason,omitempty"`
	ActualHomeScore              *int                `json:"actual_home_score"`
	ActualAwayScore              *int                `json:"actual_away_score"`
	ResultScoreBasis             *string             `json:"result_score_basis"`
	ResultProvider               *string             `json:"result_provider"`
	ResultUpdatedAt              *time.Time          `json:"result_updated_at"`
	Rivalry                      *FixtureRivalry     `json:"rivalry"`
	SourceOdds                   *float64            `json:"source_odds,omitempty"`
	SourceBookmaker              *string             `json:"source_bookmaker,omitempty"`
	SourcePublishedAt            *time.Time          `json:"source_published_at,omitempty"`
	ProviderMetadata             json.RawMessage     `json:"provider_metadata,omitempty"`
}

// ExternalAssociation explains how a pick was linked to a MatchForge fixture.
// Contextual links are external-only and never change canonical identity.
type ExternalAssociation struct {
	Classification     string                         `json:"classification"`
	Reason             string                         `json:"reason"`
	Basis              *string                        `json:"basis"`
	PolicyVersion      *string                        `json:"policy_version"`
	DecidedAt          *time.Time                     `json:"decided_at"`
	CandidateCount     int                            `json:"candidate_count"`
	Candidates         []ExternalAssociationCandidate `json:"candidates,omitempty"`
	RefreshPending     bool                           `json:"refresh_pending"`
	FixtureHomeTeam    *string                        `json:"fixture_home_team"`
	FixtureAwayTeam    *string                        `json:"fixture_away_team"`
	FixtureCompetition *string                        `json:"fixture_competition"`
	SettlementEligible bool                           `json:"settlement_eligible"`
	SettlementBlocker  *string                        `json:"settlement_blocker"`
	Evaluation         *string                        `json:"evaluation"`
}

type ExternalAssociationCandidate struct {
	FixtureID           string    `json:"fixture_id"`
	EffectiveFixtureID  string    `json:"effective_fixture_id"`
	HomeTeam            string    `json:"home_team"`
	AwayTeam            string    `json:"away_team"`
	KickoffAt           time.Time `json:"kickoff_at"`
	Competition         string    `json:"competition"`
	HomeRule            *string   `json:"home_rule"`
	AwayRule            *string   `json:"away_rule"`
	Orientation         string    `json:"orientation"`
	CompetitionRelation string    `json:"competition_relation"`
	DateRelation        *string   `json:"date_relation"`
	IdentityStatus      string    `json:"identity_status"`
	ResolutionStatus    *string   `json:"resolution_status"`
	CategoryUnconfirmed bool      `json:"category_unconfirmed"`
	SeasonRelation      *string   `json:"season_relation"`
}

type ExternalPredictionSource struct {
	ProspectiveSelections   int        `json:"prospectively_captured_selections"`
	RetrospectiveSelections int        `json:"retrospectively_captured_selections"`
	LastCollectionAt        *time.Time `json:"last_collection_at"`
	LastCollectionStatus    *string    `json:"last_collection_status"`
	CollectionError         *string    `json:"collection_error"`
	Code                    string     `json:"code"`
	Name                    string     `json:"name"`
	URL                     string     `json:"url"`
	PublicPredictions       bool       `json:"public_predictions"`
	PredictionDate          bool       `json:"prediction_date_available"`
	LoginRequired           bool       `json:"login_required"`
	PaidContent             bool       `json:"paid_content"`
	AutomatedAccessStatus   string     `json:"automated_access_status"`
	AdapterStatus           string     `json:"adapter_status"`
	KnownIssues             string     `json:"known_issues"`
	CheckedAt               time.Time  `json:"checked_at"`
	TrackedSelections       int        `json:"tracked_selections"`
	SettledSelections       int        `json:"settled_selections"`
	CorrectSelections       int        `json:"correct_selections"`
	SettledHitRate          *float64   `json:"settled_hit_rate"`
	AgreementRate           *float64   `json:"matchforge_agreement_rate"`
}

func (application *App) listCompetitions(response http.ResponseWriter, request *http.Request) {
	filters := CompetitionFilters{
		Continent: request.URL.Query().Get("continent"),
		Country:   request.URL.Query().Get("country"),
	}
	if value := request.URL.Query().Get("division"); value != "" {
		parsed, err := strconv.Atoi(value)
		if err != nil || parsed <= 0 {
			application.publicError(response, http.StatusBadRequest, "invalid division")
			return
		}
		filters.Division = parsed
	}
	if value := request.URL.Query().Get("forecast_available"); value != "" {
		parsed, err := strconv.ParseBool(value)
		if err != nil {
			application.publicError(response, http.StatusBadRequest, "invalid forecast_available")
			return
		}
		filters.ForecastAvailable = &parsed
	}
	items, err := application.product.Competitions(request.Context(), filters)
	application.respondProduct(response, map[string]any{"competitions": items}, err)
}

func parseRequestLocation(timezone string) (*time.Location, error) {
	if timezone == "" {
		return time.UTC, nil
	}
	if timezone == "Local" {
		return nil, errors.New("invalid timezone")
	}
	return time.LoadLocation(timezone)
}

func (application *App) listFixtures(response http.ResponseWriter, request *http.Request) {
	started := time.Now()
	requestID := strings.TrimSpace(request.Header.Get("X-Request-Id"))
	if requestID == "" {
		requestID = fmt.Sprintf("fx-%d", started.UnixNano())
	}
	response.Header().Set("X-Request-Id", requestID)

	value := request.URL.Query().Get("date")
	requestedDate, err := time.Parse("2006-01-02", value)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "date must use YYYY-MM-DD")
		return
	}
	location, err := parseRequestLocation(request.URL.Query().Get("timezone"))
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "invalid timezone")
		return
	}
	filters := FixtureFilters{
		CompetitionID: request.URL.Query().Get("competition"),
		Country:       request.URL.Query().Get("country"), Continent: request.URL.Query().Get("continent"),
		ForecastAvailability: request.URL.Query().Get("forecast_availability"),
		Rivalry:              request.URL.Query().Get("rivalry"),
	}
	filters.setMatchday(requestedDate, location)
	if _, err := rivalryFilterSQL(filters.Rivalry); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	if ids := request.URL.Query().Get("fixtures"); ids != "" {
		filters.FixtureIDs = strings.Split(ids, ",")
		if len(filters.FixtureIDs) > maxFixtureRefetch || slices.ContainsFunc(filters.FixtureIDs, func(id string) bool {
			return !canonicalIDPattern.MatchString(id)
		}) {
			application.publicError(response, http.StatusBadRequest, "fixtures must list at most 100 fixture ids")
			return
		}
	}
	store, ok := application.product.(fixtureSnapshotStore)
	// Event day scopes follow the product's Africa/Lagos day only.
	if !ok || location.String() != "Africa/Lagos" {
		items, err := application.product.Fixtures(request.Context(), filters)
		application.logFixtureDayRequest(requestID, value, location.String(), "bypass", len(items), countGroupFixtures(items), 0, time.Since(started), err)
		application.respondProduct(response, map[string]any{"date": value, "groups": items}, err)
		return
	}
	scopes := []string{"fixtures:" + value}
	if len(filters.FixtureIDs) == 0 {
		fresh := request.URL.Query().Get("fresh") == "true"
		if cached, supported, cacheErr := application.cachedFixtureDay(request.Context(), value, filters, fresh); supported {
			if cacheErr != nil {
				application.logFixtureDayRequest(requestID, value, location.String(), "miss", 0, 0, 0, time.Since(started), cacheErr)
				application.respondProduct(response, nil, cacheErr)
				return
			}
			status := "miss"
			if cached.Refreshing {
				status = "stale"
			} else if cached.Cached {
				status = "hit"
			}
			response.Header().Set("X-Cache", strings.ToUpper(status))
			application.logFixtureDayRequest(requestID, value, location.String(), status, 0, 0, len(cached.Value), time.Since(started), nil)
			response.Header().Set("Content-Type", "application/json; charset=utf-8")
			response.WriteHeader(http.StatusOK)
			_, _ = response.Write(cached.Value)
			return
		}
	}
	items, checkpoint, err := store.FixtureSnapshot(request.Context(), filters, scopes)
	application.logFixtureDayRequest(requestID, value, location.String(), "bypass", len(items), countGroupFixtures(items), 0, time.Since(started), err)
	application.respondProduct(response, map[string]any{"date": value, "groups": items, "checkpoint": checkpoint}, err)
}

// cachedFixtureDay reads one Africa/Lagos fixture day through the cache. fresh asks for the latest
// committed data, for a page whose event stream can no longer fill the gap. It reports false when
// this API has no cache or the store has no revision to key it by.
func (application *App) cachedFixtureDay(
	ctx context.Context, date string, filters FixtureFilters, fresh bool,
) (cacheResult, bool, error) {
	store, hasSnapshot := application.product.(fixtureSnapshotStore)
	revisions, hasRevision := application.product.(fixtureDayRevisionStore)
	if !hasSnapshot || !hasRevision || application.cache == nil {
		return cacheResult{}, false, nil
	}
	scopes := []string{"fixtures:" + date}
	revision, err := revisions.FixtureDayRevision(ctx, scopes)
	if err != nil {
		return cacheResult{}, false, nil
	}
	policy := fixtureDayCachePolicy
	policy.StrictRevision = fresh
	parts := []string{
		date, revision.Rules, filters.CompetitionID, filters.Country, filters.Continent,
		filters.ForecastAvailability, filters.Rivalry,
	}
	result, err := application.cache.Read(ctx, policy, revision.Data, parts, func(ctx context.Context) (json.RawMessage, error) {
		items, checkpoint, err := store.FixtureSnapshot(ctx, filters, scopes)
		if err != nil {
			return nil, err
		}
		return json.Marshal(map[string]any{"date": date, "groups": items, "checkpoint": checkpoint})
	})
	return result, true, err
}

func countGroupFixtures(groups []FixtureGroup) int {
	total := 0
	for _, group := range groups {
		total += len(group.Fixtures)
	}
	return total
}

func (application *App) logFixtureDayRequest(
	requestID, date, timezone, cacheStatus string,
	groupCount, fixtureCount, payloadBytes int,
	elapsed time.Duration,
	err error,
) {
	if application.logger == nil {
		return
	}
	elapsedMS := elapsed.Milliseconds()
	attrs := []any{
		"request_id", requestID,
		"date", date,
		"timezone", timezone,
		"cache_status", cacheStatus,
		"group_count", groupCount,
		"fixture_count", fixtureCount,
		"payload_bytes", payloadBytes,
		"elapsed_ms", elapsedMS,
	}
	if err != nil {
		attrs = append(attrs, "error", err)
		application.logger.Warn("fixture day request failed", attrs...)
		return
	}
	if elapsedMS >= 2000 || payloadBytes >= 2<<20 {
		application.logger.Warn("slow or large fixture day response", attrs...)
		return
	}
	application.logger.Info("fixture day request", attrs...)
}

var canonicalIDPattern = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)

func (application *App) liveFixture(response http.ResponseWriter, request *http.Request) {
	fixtureID := request.PathValue("fixture_id")
	if !canonicalIDPattern.MatchString(fixtureID) {
		application.publicError(response, http.StatusBadRequest, "invalid fixture_id")
		return
	}
	item, err := application.product.LiveFixture(request.Context(), fixtureID)
	application.respondProduct(response, item, err)
}

func (application *App) fixtureContext(response http.ResponseWriter, request *http.Request) {
	if !canonicalIDPattern.MatchString(request.PathValue("fixture_id")) {
		application.publicError(response, http.StatusBadRequest, "invalid fixture_id")
		return
	}
	item, err := application.product.FixtureContext(request.Context(), request.PathValue("fixture_id"))
	application.respondProduct(response, item, err)
}

func (application *App) forecastHistory(response http.ResponseWriter, request *http.Request) {
	items, err := application.product.ForecastHistory(
		request.Context(), request.PathValue("fixture_id"),
	)
	application.respondProduct(response, map[string]any{"forecasts": items}, err)
}

func (application *App) forecast(response http.ResponseWriter, request *http.Request) {
	item, err := application.product.Forecast(
		request.Context(), request.PathValue("fixture_id"), request.PathValue("forecast_id"),
	)
	application.respondProduct(response, item, err)
}

func (application *App) forecastInterpretation(response http.ResponseWriter, request *http.Request) {
	fixtureID, forecastID := request.PathValue("fixture_id"), request.PathValue("forecast_id")
	if !canonicalIDPattern.MatchString(fixtureID) || !canonicalIDPattern.MatchString(forecastID) {
		application.publicError(response, http.StatusBadRequest, "invalid fixture_id or forecast_id")
		return
	}
	item, err := application.product.ForecastInterpretation(request.Context(), fixtureID, forecastID)
	if errors.Is(err, errProductNotFound) {
		application.publicError(response, http.StatusNotFound, "forecast not found")
		return
	}
	application.respondProduct(response, item, err)
}

func (application *App) marketReliability(response http.ResponseWriter, request *http.Request) {
	competitionID := request.PathValue("competition_id")
	if !canonicalIDPattern.MatchString(competitionID) {
		application.publicError(response, http.StatusBadRequest, "invalid competition_id")
		return
	}
	item, err := application.product.MarketReliability(request.Context(), competitionID)
	application.respondProduct(response, item, err)
}

func (application *App) standings(response http.ResponseWriter, request *http.Request) {
	items, err := application.product.Standings(request.Context(), request.PathValue("competition_id"))
	application.respondProduct(response, map[string]any{"standings": items}, err)
}

func (application *App) performance(response http.ResponseWriter, request *http.Request) {
	competitionID := request.PathValue("competition_id")
	horizon := request.URL.Query().Get("horizon")
	if !canonicalIDPattern.MatchString(competitionID) {
		application.publicError(response, http.StatusBadRequest, "invalid competition_id")
		return
	}
	if _, err := performanceHorizonSeconds(horizon); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	item, err := application.product.Performance(request.Context(), competitionID, horizon)
	application.respondProduct(response, item, err)
}

func (application *App) listPerformance(response http.ResponseWriter, request *http.Request) {
	horizon := request.URL.Query().Get("horizon")
	if _, err := performanceHorizonSeconds(horizon); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	competitionID := request.URL.Query().Get("competition")
	if competitionID != "" && !canonicalIDPattern.MatchString(competitionID) {
		application.publicError(response, http.StatusBadRequest, "invalid competition")
		return
	}
	minimum := 0
	if value := request.URL.Query().Get("minimum_forecasts"); value != "" {
		parsed, err := strconv.Atoi(value)
		if err != nil || parsed < 0 {
			application.publicError(response, http.StatusBadRequest, "invalid minimum_forecasts")
			return
		}
		minimum = parsed
	}
	page, pageSize, err := performancePagination(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	checkpoint := application.eventCheckpoint(request.Context(), "reports")
	items, err := application.product.Performances(request.Context(), PerformanceFilters{
		Continent:     request.URL.Query().Get("continent"),
		Country:       request.URL.Query().Get("country"),
		CompetitionID: competitionID, Horizon: horizon,
		Rating: request.URL.Query().Get("rating"), MinimumForecasts: minimum,
		Page: page, PageSize: pageSize,
	})
	items.Checkpoint = checkpoint
	application.respondProduct(response, items, err)
}

func performancePagination(request *http.Request) (int, int, error) {
	page, err := positiveQueryInteger(request, "page", 1)
	if err != nil {
		return 0, 0, err
	}
	pageSize, err := positiveQueryInteger(request, "page_size", 20)
	if err != nil {
		return 0, 0, err
	}
	if pageSize != 20 && pageSize != 50 && pageSize != 100 {
		return 0, 0, errors.New("page_size must be one of 20, 50, or 100")
	}
	return page, pageSize, nil
}

func positiveQueryInteger(request *http.Request, name string, fallback int) (int, error) {
	value := request.URL.Query().Get(name)
	if value == "" {
		return fallback, nil
	}
	parsed, err := strconv.Atoi(value)
	if err != nil || parsed < 1 {
		return 0, fmt.Errorf("invalid %s", name)
	}
	return parsed, nil
}

func (application *App) externalPredictions(response http.ResponseWriter, request *http.Request) {
	filters, err := externalFilters(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	items, err := application.product.ExternalPredictions(request.Context(), filters)
	application.respondProduct(response, items, err)
}

func (application *App) externalPredictionArchive(response http.ResponseWriter, request *http.Request) {
	filters, err := externalFilters(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	if err := applyExternalArchiveFilters(request, &filters); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	if filters.Chunk, err = parseExternalChunk(request); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	filters.Archive = true
	application.serveExternalArchive(response, request, filters)
}

func (application *App) externalPredictionOverview(response http.ResponseWriter, request *http.Request) {
	filters, err := parseDedicatedExternalFilters(request, true)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	if slices.Contains(overviewExcludedSources, filters.Source) {
		application.publicError(response, http.StatusBadRequest, "source is not part of the overview")
		return
	}
	filters.ExcludeSources = mergeExcludedSources(filters.ExcludeSources, overviewExcludedSources)
	filters.PublicRegistry = true
	filters.IncludeSources = true
	application.serveExternalArchive(response, request, filters)
}

func (application *App) externalPredictionProvider(providerCode string) http.HandlerFunc {
	return func(response http.ResponseWriter, request *http.Request) {
		filters, err := parseDedicatedExternalFilters(request, true)
		if err != nil {
			application.publicError(response, http.StatusBadRequest, err.Error())
			return
		}
		if filters.Source != "" && filters.Source != providerCode {
			application.publicError(response, http.StatusBadRequest, "source does not match endpoint")
			return
		}
		if slices.Contains(filters.ExcludeSources, providerCode) {
			application.publicError(response, http.StatusBadRequest, "cannot exclude endpoint source")
			return
		}
		filters.Source = providerCode
		filters.ExcludeSources = nil
		filters.IncludeSources = true
		filters.SkipConsensus = true
		application.serveExternalArchive(response, request, filters)
	}
}

func parseDedicatedExternalFilters(request *http.Request, defaultBounded bool) (ExternalPredictionFilters, error) {
	filters, err := externalFilters(request)
	if err != nil {
		return ExternalPredictionFilters{}, err
	}
	if err := applyExternalArchiveFilters(request, &filters); err != nil {
		return ExternalPredictionFilters{}, err
	}
	if filters.Chunk, err = parseExternalChunk(request); err != nil {
		return ExternalPredictionFilters{}, err
	}
	if defaultBounded && filters.Chunk == nil {
		filters.Chunk = &ExternalPredictionChunk{Size: defaultDedicatedChunkSize}
	}
	filters.Archive = true
	return filters, nil
}

func (application *App) serveExternalArchive(response http.ResponseWriter, request *http.Request, filters ExternalPredictionFilters) {
	checkpoint := application.eventCheckpoint(request.Context(), "predictions")
	page, err := application.product.ExternalPredictions(request.Context(), filters)
	response.Header().Set("Cache-Control", "no-store")
	body := map[string]any{"predictions": page.Predictions, "consensus": page.Consensus, "checkpoint": checkpoint}
	if page.ConsensusUnavailable {
		body["consensus_unavailable"] = true
	}
	if page.Sources != nil {
		body["sources"] = page.Sources
	}
	if page.Chunk != nil {
		body["total"], body["next_cursor"], body["as_of"] = page.Chunk.Total, page.Chunk.Next, page.Chunk.AsOf
		if page.Chunk.After != nil {
			delete(body, "consensus")
			delete(body, "sources")
		}
	}
	application.respondProduct(response, body, err)
}

func (application *App) fixtureExternalPredictions(response http.ResponseWriter, request *http.Request) {
	filters, err := externalFilters(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	filters.FixtureID = request.PathValue("fixture_id")
	items, err := application.product.ExternalPredictions(request.Context(), filters)
	application.respondProduct(response, items, err)
}

func (application *App) externalPredictionSources(response http.ResponseWriter, request *http.Request) {
	filters, filterErr := externalFilters(request)
	if filterErr != nil {
		application.publicError(response, http.StatusBadRequest, filterErr.Error())
		return
	}
	if err := applyExternalArchiveFilters(request, &filters); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	filters.PublicRegistry = request.URL.Path == "/v1/external-prediction-sources"
	items, err := application.product.ExternalPredictionSources(request.Context(), filters)
	response.Header().Set("Cache-Control", "private, no-store")
	application.respondProduct(response, map[string]any{"sources": items}, err)
}

func parseExternalDateParams(request *http.Request, filters *ExternalPredictionFilters) error {
	for name, target := range map[string]*time.Time{
		"date_from": &filters.DateFrom, "date_to": &filters.DateTo, "date": &filters.Date,
	} {
		if value := request.URL.Query().Get(name); value != "" {
			parsed, err := time.Parse("2006-01-02", value)
			if err != nil {
				return fmt.Errorf("%s must use YYYY-MM-DD", name)
			}
			*target = parsed
		}
	}
	if !filters.DateFrom.IsZero() && !filters.DateTo.IsZero() && filters.DateFrom.After(filters.DateTo) {
		return errors.New("date_from must not follow date_to")
	}
	return nil
}

func parseExternalMinProbability(request *http.Request) (*float64, error) {
	value := request.URL.Query().Get("min_probability")
	if value == "" {
		return nil, nil
	}
	parsed, err := strconv.ParseFloat(value, 64)
	if err != nil || math.IsNaN(parsed) || math.IsInf(parsed, 0) || parsed < 0 || parsed > 1 {
		return nil, errors.New("min_probability must be between 0 and 1")
	}
	return &parsed, nil
}

func parseExcludeSources(raw string) []string {
	if raw == "" {
		return nil
	}
	seen := map[string]struct{}{}
	var out []string
	for _, part := range strings.Split(raw, ",") {
		code := strings.TrimSpace(part)
		if code == "" {
			continue
		}
		if _, exists := seen[code]; exists {
			continue
		}
		seen[code] = struct{}{}
		out = append(out, code)
	}
	if len(out) == 0 {
		return nil
	}
	slices.Sort(out)
	return out
}

func externalFilters(request *http.Request) (ExternalPredictionFilters, error) {
	filters := ExternalPredictionFilters{
		Source:         request.URL.Query().Get("source"),
		ExcludeSources: parseExcludeSources(request.URL.Query().Get("exclude_sources")),
		Competition:    request.URL.Query().Get("competition"),
		Continent:      request.URL.Query().Get("continent"), Country: request.URL.Query().Get("country"),
		Market: request.URL.Query().Get("market"), Agreement: request.URL.Query().Get("agreement"),
		FixtureID: request.URL.Query().Get("fixture_id"), Rivalry: request.URL.Query().Get("rivalry"),
	}
	if err := parseExternalDateParams(request, &filters); err != nil {
		return ExternalPredictionFilters{}, err
	}
	page, size, err := performancePagination(request)
	if err != nil {
		return ExternalPredictionFilters{}, err
	}
	filters.Page, filters.PageSize = page, size
	minProb, err := parseExternalMinProbability(request)
	if err != nil {
		return ExternalPredictionFilters{}, err
	}
	filters.MinProbability = minProb
	_, err = rivalryFilterSQL(filters.Rivalry)
	return filters, err
}

func applyExternalArchiveFilters(request *http.Request, filters *ExternalPredictionFilters) error {
	filters.Search = strings.TrimSpace(request.URL.Query().Get("search"))
	filters.Settlement = request.URL.Query().Get("settlement")
	if len(filters.Search) > 256 {
		return errors.New("search exceeds 256 bytes")
	}
	switch filters.Settlement {
	case "", "PENDING", "WON", "LOST", "VOID":
	default:
		return errors.New("invalid settlement filter")
	}
	return nil
}

func (application *App) respondProduct(response http.ResponseWriter, value any, err error) {
	if err == nil {
		application.writeJSON(response, http.StatusOK, value)
		return
	}
	if errors.Is(err, context.Canceled) {
		application.publicError(response, http.StatusRequestTimeout, "request cancelled")
		return
	}
	if errors.Is(err, context.DeadlineExceeded) {
		application.publicError(response, http.StatusGatewayTimeout, "request timed out")
		return
	}
	if errors.Is(err, errProductUnavailable) {
		application.publicError(response, http.StatusServiceUnavailable, "product data unavailable")
		return
	}
	if errors.Is(err, errProductNotFound) {
		application.publicError(response, http.StatusNotFound, "fixture not found")
		return
	}
	application.logger.Error("product API", "error", err)
	application.publicError(response, http.StatusInternalServerError, "internal error")
}

func (application *App) publicError(response http.ResponseWriter, status int, message string) {
	application.writeJSON(response, status, map[string]string{"error": message})
}
