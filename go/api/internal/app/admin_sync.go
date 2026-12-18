package app

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgtype"
	"github.com/jackc/pgx/v5/pgxpool"
)

var (
	errSyncAlreadyRunning  = errors.New("a data synchronization is already running")
	errSyncRunNotFound     = errors.New("sync run not found")
	errSyncRunNotActive    = errors.New("sync run is not active")
	errSyncRunNotRetryable = errors.New("only failed or cancelled sync runs can be retried")
	errSyncDateRange       = errors.New("invalid sync date range")
	// errSyncSchemaPending marks a sync type whose database migration is not applied.
	errSyncSchemaPending = fmt.Errorf("%w: database migration required", errProductUnavailable)
)

type syncDateError struct {
	message string
}

func (err syncDateError) Error() string { return err.message }
func (err syncDateError) Unwrap() error { return errSyncDateRange }

type SyncRunStatus string

const (
	SyncRunQueued    SyncRunStatus = "QUEUED"
	SyncRunRunning   SyncRunStatus = "RUNNING"
	SyncRunSucceeded SyncRunStatus = "SUCCEEDED"
	SyncRunFailed    SyncRunStatus = "FAILED"
	SyncRunCancelled SyncRunStatus = "CANCELLED"
)

func (status SyncRunStatus) IsActive() bool {
	return status == SyncRunQueued || status == SyncRunRunning
}

func (status SyncRunStatus) IsTerminal() bool {
	return status == SyncRunSucceeded || status == SyncRunFailed || status == SyncRunCancelled
}

func (status SyncRunStatus) CanRetry() bool {
	return status == SyncRunFailed || status == SyncRunCancelled
}

var syncRunIDPattern = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)

type syncConflictError struct {
	ActiveRun SyncRun
}

func (conflict syncConflictError) Error() string {
	if conflict.ActiveRun.Type == "" {
		return errSyncAlreadyRunning.Error()
	}
	return fmt.Sprintf("%s: %s is %s and uses the same data; wait for it to finish or stop it",
		errSyncAlreadyRunning, conflict.ActiveRun.Type, strings.ToLower(conflict.ActiveRun.Status))
}
func (conflict syncConflictError) Unwrap() error { return errSyncAlreadyRunning }

type SyncType string

const (
	SyncMVP                       SyncType = "MVP_SYNC"
	SyncOpenFootball              SyncType = "OPENFOOTBALL"
	SyncFootballDataUK            SyncType = "FOOTBALL_DATA_UK"
	SyncHistoryBackfill           SyncType = "HISTORY_BACKFILL"
	SyncResultRecovery            SyncType = "RESULT_RECOVERY"
	SyncForecastRefresh           SyncType = "FORECAST_REFRESH"
	SyncContextReports            SyncType = "CONTEXT_REPORTS"
	SyncPublicReports             SyncType = "PUBLIC_REPORTS"
	SyncExternalPredictions       SyncType = "EXTERNAL_PREDICTIONS"
	SyncExternalSettlement        SyncType = "EXTERNAL_PREDICTION_SETTLEMENT"
	SyncExternalMatchRecovery     SyncType = "EXTERNAL_MATCH_RECOVERY"
	SyncHighProbabilitySettlement SyncType = "HIGH_PROBABILITY_SETTLEMENT"
	SyncFotMob                    SyncType = "FOTMOB_SYNC"
	SyncPitchAPI                  SyncType = "PITCHAPI_SYNC"
	SyncAllData                   SyncType = "ALL_DATA"
	SyncManualBackup              SyncType = "MANUAL_BACKUP"
	SyncStorageLifecycle          SyncType = "STORAGE_LIFECYCLE"
	SyncRivalryMaintenance        SyncType = "RIVALRY_MAINTENANCE"
	// SyncStatisticsRecovery runs one bounded R09_STATS step on its own STATISTICS lane.
	SyncStatisticsRecovery SyncType = "STATISTICS_RECOVERY"
	SyncOfficialSources    SyncType = "OFFICIAL_SOURCES"
	// Soccerway's tertiary live polling and its historical backfill (#492) each
	// run on their own lane, independent of RESULT_RECOVERY.
	SyncSoccerwayLive     SyncType = "SOCCERWAY_LIVE"
	SyncSoccerwayBackfill SyncType = "SOCCERWAY_BACKFILL"
	// SyncSoccerwayFixtures acquires current, upcoming and selected-date Soccerway
	// fixtures on its own SOCCERWAY_FIXTURES lane (#910), so historical backfill and
	// identity reconciliation can neither delay nor duplicate it. Full Sync joins a
	// running one, and the schedule waits while Full Sync reads Soccerway itself.
	SyncSoccerwayFixtures  SyncType = "SOCCERWAY_FIXTURES"
	SyncSoccerwayStandings SyncType = "SOCCERWAY_STANDINGS"
	// SyncProviderIntegrity runs one read-only provider integrity assessment on its
	// own PROVIDER_INTEGRITY lane; it writes only assessment rows.
	SyncProviderIntegrity SyncType = "PROVIDER_INTEGRITY"
	// SyncProviderCoverageAudit, SyncCoverageGapRepair, and SyncRetryRecoverableMappings
	// run provider-independent coverage audits and recovery on PROVIDER_COVERAGE.
	SyncProviderCoverageAudit    SyncType = "PROVIDER_COVERAGE_AUDIT"
	SyncCoverageGapRepair        SyncType = "COVERAGE_GAP_REPAIR"
	SyncRetryRecoverableMappings SyncType = "RETRY_RECOVERABLE_MAPPINGS"
	// SyncSoccerVital and SyncSoccerVitalLive run SoccerVital sync and live polling on dedicated lanes.
	SyncSoccerVital     SyncType = "SOCCERVITAL_SYNC"
	SyncSoccerVitalLive SyncType = "SOCCERVITAL_LIVE"
	// SyncBTFScores and SyncBTFScoresLive run BTFScores sync and live polling on dedicated lanes.
	SyncBTFScores     SyncType = "BTFSCORES_SYNC"
	SyncBTFScoresLive SyncType = "BTFSCORES_LIVE"
	// SyncClubStrength runs daily external club-strength synchronisation (e.g. StatsUltra).
	SyncClubStrength SyncType = "CLUB_STRENGTH_SYNC"
	// SyncOptaPowerRankings runs daily Opta Power Rankings synchronisation (men & women clubs/leagues).
	SyncOptaPowerRankings SyncType = "OPTA_POWER_RANKINGS_SYNC"
)

// providerIntegrityKinds are the assessment kinds a PROVIDER_INTEGRITY run may start.
// TRIAL needs an operator-supplied mirror and runs from the CLI only.
var providerIntegrityKinds = map[string]bool{"FULL": true, "VERIFICATION": true}

// providerIntegrityProviders are the providers with integrity checks.
var providerIntegrityProviders = map[string]bool{"openfootball": true}

type SyncRequest struct {
	SoccerwayManual         bool     `json:"-"`
	FullHistory             bool     `json:"full_history,omitempty"`
	Type                    SyncType `json:"sync_type"`
	ExternalSource          string   `json:"source,omitempty"`
	ExternalOperation       string   `json:"source_operation,omitempty"`
	ExternalTimezone        string   `json:"source_timezone,omitempty"`
	ExternalVersion         string   `json:"source_version,omitempty"`
	OfficialScope           string   `json:"official_scope,omitempty"`
	StorageScheduleSlot     string   `json:"-"`
	Date                    string   `json:"date,omitempty"`
	FixtureID               string   `json:"fixture_id,omitempty"`
	FromDate                string   `json:"from_date,omitempty"`
	Season                  string   `json:"season,omitempty"`
	Initiator               string   `json:"-"`
	HistoryProvider         string   `json:"provider,omitempty"`
	AssessmentKind          string   `json:"assessment_kind,omitempty"`
	Competition             string   `json:"competition,omitempty"`
	Country                 string   `json:"country,omitempty"`
	RetryOf                 string   `json:"-"`
	ScheduledHistory        bool     `json:"-"`
	RefreshHistory          bool     `json:"refresh,omitempty"`
	Incremental             bool     `json:"incremental,omitempty"`
	SoccerVitalMode         string   `json:"mode,omitempty"`
	DetailsLimit            int      `json:"details_limit,omitempty"`
	PendingOnly             bool     `json:"-"`
	ResumedAfterShutdown    bool     `json:"-"`
	ManualRequestID         string   `json:"-"`
	BackupScope             string   `json:"-"`
	BackupUnavailableSHA256 string   `json:"-"`
	BackupGovernedSHA256    string   `json:"-"`
	BackupJobID             string   `json:"-"`
	// A Fixtures score refresh: result recovery limited to one local matchday.
	ScoreRefreshMatchday   string `json:"-"`
	ScoreRefreshTimezone   string `json:"-"`
	ScoreRefreshFixtureIDs string `json:"-"`
	// Fixtures Resolve Duplicates: the duplicate rules limited to one local matchday.
	DuplicateResolutionMatchday string `json:"-"`
	DuplicateResolutionTimezone string `json:"-"`
	// The nightly sweep's last run also runs governed duplicate deletion (#883) under
	// the owner's standing authorization, within duplicateResolutionDeletionMinutes.
	DuplicateResolutionDeletion bool `json:"-"`
	// Fixtures Correct Fixture Dates: governed kickoff correction for one local matchday.
	DateCorrectionMatchday string `json:"-"`
	DateCorrectionTimezone string `json:"-"`
	// Optional canonical competition root UUID scoping score refresh, duplicate resolution or date correction.
	IntegrityCompetitionID string `json:"-"`
	// Mark as Duplicate queued submit/reverse fallback when identity locks are busy.
	DuplicateSubmitOperation string `json:"-"`
	DuplicateSubmitActor     string `json:"-"`
	DuplicateSubmitPayload   string `json:"-"`

	externalApproval *externalSourceInput // Only the original approval submission records the decision.
}

type SyncRun struct {
	Lanes                    []string               `json:"lanes,omitempty"`
	QueuePosition            *int                   `json:"queue_position,omitempty"`
	QueueDurationSeconds     *float64               `json:"queue_duration_seconds,omitempty"`
	ExecutionDurationSeconds *float64               `json:"execution_duration_seconds,omitempty"`
	BlockingReason           string                 `json:"blocking_reason,omitempty"`
	BlockingRunID            *string                `json:"blocking_run_id,omitempty"`
	RecoveryState            string                 `json:"recovery_state,omitempty"`
	ID                       string                 `json:"run_id"`
	Type                     SyncType               `json:"sync_type"`
	Status                   string                 `json:"status"`
	RequestedAt              time.Time              `json:"requested_at"`
	StartedAt                *time.Time             `json:"started_at"`
	FinishedAt               *time.Time             `json:"finished_at"`
	RequestedDate            *string                `json:"requested_date"`
	Parameters               map[string]interface{} `json:"parameters"`
	Summary                  map[string]interface{} `json:"summary"`
	ErrorMessage             *string                `json:"error_message"`
	LogPath                  *string                `json:"log_path"`
	HistoryQueue             *HistoryQueueProgress  `json:"history_queue,omitempty"`
}

type HistoryQueueProgress struct {
	Total     int `json:"total"`
	Pending   int `json:"pending"`
	Running   int `json:"running"`
	Succeeded int `json:"succeeded"`
	Failed    int `json:"failed"`
}

type Coverage struct {
	ProviderHistory         []ProviderHistoryProgress  `json:"provider_history"`
	EligibleHistory         int                        `json:"eligible_history"`
	ExcludedHistory         int                        `json:"excluded_history"`
	ProvisionalFixtures     int                        `json:"provisional_fixtures"`
	VerifiedProviderMatches int                        `json:"verified_provider_matches"`
	IdentityConflicts       int                        `json:"identity_conflicts"`
	HistoricalMatches       int                        `json:"historical_matches"`
	CompetitionsWithHistory int                        `json:"competitions_with_history"`
	TeamsWithTenMatches     int                        `json:"teams_with_10_matches"`
	TeamsBelowTenMatches    int                        `json:"teams_below_10_matches"`
	ScheduledFixtures       int                        `json:"scheduled_fixtures"`
	ForecastAvailable       int                        `json:"forecast_available"`
	NotEnoughHistory        int                        `json:"not_enough_history"`
	ForecastRefreshPending  int                        `json:"forecast_refresh_pending"`
	ForecastRefreshComplete int                        `json:"forecast_refresh_complete"`
	MappingFailures         int                        `json:"mapping_failures"`
	SourceConflicts         int                        `json:"source_conflicts"`
	MissingLiveScores       int                        `json:"missing_live_scores"`
	FotMobMapped            int                        `json:"fotmob_mapped"`
	FotMobUnmapped          int                        `json:"fotmob_unmapped"`
	PitchAPIMapped          int                        `json:"pitchapi_mapped"`
	PitchAPIUnmapped        int                        `json:"pitchapi_unmapped"`
	FotMobHistory           int                        `json:"fotmob_history"`
	PitchAPIHistory         int                        `json:"pitchapi_history"`
	APIQuotaRequestsUsed    int                        `json:"api_football_requests_used"`
	APIQuotaRemaining       int                        `json:"api_football_remaining"`
	APIQuotaExhausted       bool                       `json:"api_football_exhausted"`
	APIQuotaDailyLimit      int                        `json:"api_football_daily_limit"`
	APIQuotaDailyReserve    int                        `json:"api_football_daily_reserve"`
	APIQuotaMinuteRemaining *int                       `json:"api_football_minute_remaining,omitempty"`
	APIQuotaDeferredUntil   *time.Time                 `json:"api_football_deferred_until,omitempty"`
	APIFootballTelemetry    json.RawMessage            `json:"api_football_telemetry,omitempty"`
	ProviderMatchdays       []ProviderMatchdayCoverage `json:"provider_matchdays,omitempty"`
	SoccerwayIntegrity      *SoccerwayIntegritySummary `json:"soccerway_integrity,omitempty"`
}

type SoccerwayIntegritySummary struct {
	ActiveHoldsByReason     map[string]int            `json:"active_holds_by_reason"`
	DiscoveryByReason       map[string]int            `json:"discovery_by_reason"`
	EnrichmentByCategory    map[string]int            `json:"enrichment_by_category,omitempty"`
	RichMatchSucceeded      int                       `json:"rich_match_succeeded,omitempty"`
	RichMatchErrored        int                       `json:"rich_match_errored,omitempty"`
	CoachObservations       int                       `json:"coach_observations,omitempty"`
	TeamsWithCoach          int                       `json:"teams_with_coach,omitempty"`
	DistinctCoaches         int                       `json:"distinct_coaches,omitempty"`
	CoachConflicts          int                       `json:"coach_conflicts,omitempty"`
	CoachBacklogLineups     int                       `json:"coach_backlog_lineups,omitempty"`
	TotalActiveFixtures     int                       `json:"total_active_fixtures,omitempty"`
	MappedFixtures          int                       `json:"mapped_fixtures,omitempty"`
	UnmappedFixtures        int                       `json:"unmapped_fixtures,omitempty"`
	DistinctObservedMatches int                       `json:"distinct_observed_matches,omitempty"`
	UnboundObservedMatches  int                       `json:"unbound_observed_matches,omitempty"`
	StaleLiveFixtures       int                       `json:"stale_live_fixtures,omitempty"`
	CohortCoverage          map[string]map[string]int `json:"cohort_coverage,omitempty"`
	LatestTimingSeconds     map[string]float64        `json:"latest_timing_seconds,omitempty"`
	LatestConvergence       map[string]interface{}    `json:"latest_convergence,omitempty"`
	LatestHybridAcquisition map[string]interface{}    `json:"latest_hybrid_acquisition,omitempty"`
}

type ProviderMatchdayCoverage struct {
	Provider                string     `json:"provider"`
	Matchday                string     `json:"matchday"`
	SourceCount             *int       `json:"source_count"`
	AcquiredCount           int        `json:"acquired_count"`
	MappedCount             int        `json:"mapped_count"`
	UniqueContribution      int        `json:"unique_contribution"`
	MissingCount            int        `json:"missing_count"`
	CanonicalMissingCount   int        `json:"canonical_missing_count"`
	RecoverableGaps         int        `json:"recoverable_gaps"`
	CoveragePct             float64    `json:"coverage_pct"`
	AcquisitionPct          *float64   `json:"acquisition_pct"`
	MappingPct              *float64   `json:"mapping_pct"`
	AdmissionBlockers       []string   `json:"admission_blockers"`
	EnumerationStatus       string     `json:"enumeration_status"`
	LastSuccessfulAt        *time.Time `json:"last_successful_at"`
	LastDurationSeconds     *float64   `json:"last_duration_seconds"`
	RequestFailures         int        `json:"request_failures"`
	RecoveryProgress        string     `json:"recovery_progress"`
	EnrichedCount           int        `json:"enriched_count"`
	CoachObservations       int        `json:"coach_observations"`
	StatsCoveragePct        *float64   `json:"stats_coverage_pct"`
	ReferenceCanonicalCount int        `json:"reference_canonical_count,omitempty"`
	ReferenceCoveragePct    *float64   `json:"reference_coverage_pct,omitempty"`
	BlockedCount            int        `json:"blocked_count,omitempty"`
	UnknownCount            int        `json:"unknown_count,omitempty"`
	UnsupportedCount        int        `json:"unsupported_count,omitempty"`
	PermissionLevel         string     `json:"permission_level,omitempty"`
}

type ProviderHistoryProgress struct {
	Provider                string     `json:"provider"`
	Pending                 int        `json:"pending"`
	Running                 int        `json:"running"`
	Completed               int        `json:"completed"`
	Failed                  int        `json:"failed"`
	Deferred                int        `json:"deferred"`
	OldestPendingObservedAt *time.Time `json:"oldest_pending_observed_at"`
	Completions24Hours      int        `json:"completions_24_hours"`
	ObservedSeconds         float64    `json:"observed_seconds"`
	RequestsUsed            int        `json:"requests_used"`
	HistoricalRequestsUsed  int        `json:"historical_requests_used"`
	RemainingRequests       *int       `json:"remaining_requests"`
	Exhausted               bool       `json:"exhausted"`
	DeferredUntil           *time.Time `json:"deferred_until"`
	CompletionsPerHour      *float64   `json:"completions_per_hour"`
	EstimatedDrainHours     *float64   `json:"estimated_drain_hours"`
}

type SyncRunner interface {
	Start(context.Context, SyncRequest) (SyncRun, error)
	Stop(context.Context, string) (SyncRun, error)
	Retry(context.Context, string) (SyncRun, error)
	List(context.Context) ([]SyncRun, error)
	Get(context.Context, string) (SyncRun, error)
	Coverage(context.Context) (Coverage, error)
}

type syncRunnerShutdown interface {
	Shutdown(context.Context)
}

type pendingForecastRefreshRunner interface {
	PendingForecastRefresh(context.Context) (bool, error)
}

type pendingPublicReportsRunner interface {
	PendingPublicReports(context.Context) (bool, error)
}

type pendingExternalSettlementRunner interface {
	PendingExternalSettlement(context.Context) (bool, error)
}

type pendingHighProbabilitySettlementRunner interface {
	PendingHighProbabilitySettlement(context.Context) (bool, error)
}

type unavailableSyncRunner struct{}

func (unavailableSyncRunner) Start(context.Context, SyncRequest) (SyncRun, error) {
	return SyncRun{}, errProductUnavailable
}
func (unavailableSyncRunner) Stop(context.Context, string) (SyncRun, error) {
	return SyncRun{}, errProductUnavailable
}
func (unavailableSyncRunner) Retry(context.Context, string) (SyncRun, error) {
	return SyncRun{}, errProductUnavailable
}
func (unavailableSyncRunner) List(context.Context) ([]SyncRun, error) {
	return nil, errProductUnavailable
}
func (unavailableSyncRunner) Get(context.Context, string) (SyncRun, error) {
	return SyncRun{}, errProductUnavailable
}
func (unavailableSyncRunner) Coverage(context.Context) (Coverage, error) {
	return Coverage{}, errProductUnavailable
}

type CommandSyncRunner struct {
	ctx                   context.Context
	pool                  *pgxpool.Pool
	repoRoot              string
	logger                *slog.Logger
	mu                    sync.Mutex
	active                map[string]*syncRunControl
	resolutionWake        chan struct{}
	resultRecoveryWake    chan struct{}
	soccerwayLiveHandoff  chan struct{}
	soccerwayDispatchWake chan struct{}
	backupWake            chan struct{}
	// Long-lived Python workers answer Resolution Center requests (guarded by mu).
	resolutionWorkers *resolutionWorkers
	// LiveRunDeadline bounds one FotMob or PitchAPI run. Zero disables it.
	// A live run that holds its lane longer is stopped as FAILED so the next
	// scheduled tick can refresh live data instead of waiting behind it.
	LiveRunDeadline time.Duration
	// foreground runs workers at the caller's priority. Only tests that bound a
	// worker's duration set it; the darwin background band has no such bound.
	foreground bool
}

type syncRunControl struct {
	cancel   context.CancelCauseFunc
	done     chan struct{}
	provider string
}

// Causes recorded when a sync run stops before its command finishes. Only an
// operator stop is a cancellation the operator asked for; the others say why
// the backend interrupted the run and that retrying it is safe.
var (
	errRunStoppedByOperator    = errors.New("stopped by operator")
	errRunInterruptedBySystem  = errors.New("interrupted by API shutdown; safe to retry")
	errRunLeaseLost            = errors.New("worker lease lost; safe to retry")
	errRunLiveDeadlineExceeded = errors.New("exceeded the live sync run deadline; safe to retry")
)

// syncRunInterruption names why a run context ended. A context cancelled
// without one of the known causes was cancelled by its parent, which happens
// only when the API process stops.
func syncRunInterruption(ctx context.Context) error {
	cause := context.Cause(ctx)
	for _, known := range []error{errRunStoppedByOperator, errRunLeaseLost, errRunLiveDeadlineExceeded, errProviderNotPermitted} {
		if errors.Is(cause, known) {
			return known
		}
	}
	return errRunInterruptedBySystem
}

// syncRunInterruptionStatus keeps operator stops and API shutdowns as
// CANCELLED and records lease loss and deadline overruns as FAILED.
func syncRunInterruptionStatus(cause error) string {
	if errors.Is(cause, errRunLeaseLost) || errors.Is(cause, errRunLiveDeadlineExceeded) {
		return string(SyncRunFailed)
	}
	return string(SyncRunCancelled)
}

func liveSyncLane(syncType SyncType) bool {
	return syncType == SyncFotMob || syncType == SyncPitchAPI || syncType == SyncSoccerwayLive || syncType == SyncSoccerVitalLive || syncType == SyncBTFScoresLive
}

const (
	syncRunHeartbeatInterval = 15 * time.Second
	syncRunLease             = 2 * time.Minute
)

func NewCommandSyncRunner(
	ctx context.Context,
	pool *pgxpool.Pool,
	repoRoot string,
	logger *slog.Logger,
) *CommandSyncRunner {
	return &CommandSyncRunner{
		ctx: ctx, pool: pool, repoRoot: repoRoot, logger: logger,
		active:                make(map[string]*syncRunControl),
		resolutionWake:        make(chan struct{}, 1),
		resultRecoveryWake:    make(chan struct{}, 1),
		soccerwayLiveHandoff:  make(chan struct{}, 1),
		soccerwayDispatchWake: make(chan struct{}, 1),
		backupWake:            make(chan struct{}, 1),
	}
}

func (request SyncRequest) withExternalCollectionEndDate(now time.Time) SyncRequest {
	if request.Type == SyncExternalPredictions && request.FromDate != "" && request.Date == "" {
		request.Date = now.In(time.FixedZone(externalDefaultTimezone, 60*60)).Format(time.DateOnly)
	}
	return request
}

func (runner *CommandSyncRunner) Start(ctx context.Context, request SyncRequest) (SyncRun, error) {
	if err := validateSoccerwayScope(request, time.Now()); err != nil {
		return SyncRun{}, err
	}
	request = request.withExternalCollectionEndDate(time.Now())
	args, err := syncCommandArgs(request)
	if err != nil {
		return SyncRun{}, err
	}
	if err = runner.requireSyncReady(ctx, request); err != nil {
		return SyncRun{}, err
	}
	encodedParameters, err := json.Marshal(syncParameters(request))
	if err != nil {
		return SyncRun{}, err
	}
	requestedDate, err := validateSyncDateRange(request.Date, request.FromDate)
	if err != nil {
		return SyncRun{}, err
	}
	runID, err := syncRequestID(request)
	if err != nil {
		return SyncRun{}, err
	}
	logPath := filepath.Join(".local", "sync-runs", runID+".log")
	if request.SoccerwayManual {
		return runner.enqueueSoccerwayManual(ctx, request, runID, logPath, requestedDate, encodedParameters)
	}
	if err = runner.enqueueOrExplain(ctx, request, runID, logPath, requestedDate, encodedParameters); err != nil {
		return SyncRun{}, err
	}
	runner.launch(runID, logPath, args, request)
	return runner.Get(ctx, runID)
}

// requireSyncReady refuses a sync whose migration is pending or whose single
// provider may not fetch now.
func (runner *CommandSyncRunner) requireSyncReady(ctx context.Context, request SyncRequest) error {
	if err := requireProviderSyncSchema(ctx, runner.pool, request.Type); err != nil {
		return err
	}
	return requireProviderFetch(ctx, runner.pool, syncProvider(request))
}

func (runner *CommandSyncRunner) launch(runID, logPath string, args []string, request SyncRequest) {
	runContext, cancel := context.WithCancelCause(runner.ctx)
	control := &syncRunControl{cancel: cancel, done: make(chan struct{}), provider: syncProvider(request)}
	runner.mu.Lock()
	runner.active[runID] = control
	runner.mu.Unlock()
	go runner.execute(runContext, runID, logPath, args, control, request)
}

func syncRequestID(request SyncRequest) (string, error) {
	if request.Initiator == fullSyncScheduleInitiator && request.RetryOf == "" {
		return fullSyncRunID(request.Date), nil
	}
	if request.StorageScheduleSlot != "" {
		return storageScheduleID(request.Type, request.StorageScheduleSlot), nil
	}
	if request.Type != SyncManualBackup {
		return newUUID()
	}
	if !backupRequestID.MatchString(request.ManualRequestID) {
		return "", errWorkControlConflict
	}
	return request.ManualRequestID, nil
}

// enqueueOrExplain adds a run, or names the active run that keeps it from starting.
func (runner *CommandSyncRunner) enqueueOrExplain(ctx context.Context, request SyncRequest, runID, logPath string, requestedDate *time.Time, parameters []byte) error {
	err := runner.enqueue(ctx, request, runID, logPath, requestedDate, parameters)
	var postgresError *pgconn.PgError
	if !errors.As(err, &postgresError) || postgresError.Code != "23505" {
		return err
	}
	return runner.activeRunConflict(ctx, request.Type, parameters)
}

func (runner *CommandSyncRunner) PendingForecastRefresh(ctx context.Context) (bool, error) {
	var pending bool
	err := runner.pool.QueryRow(ctx, `SELECT EXISTS (
		SELECT 1 FROM football.product_forecast_refresh_work
		WHERE generation > completed_generation
	)`).Scan(&pending)
	return pending, err
}

func (runner *CommandSyncRunner) PendingPublicReports(ctx context.Context) (bool, error) {
	var pending bool
	err := runner.pool.QueryRow(ctx, `SELECT EXISTS (
		SELECT 1 FROM football.product_context_report_refresh_work
		WHERE generation > completed_generation AND retry_at <= clock_timestamp()
	) OR EXISTS (SELECT 1 FROM football.product_report_refresh_work
		WHERE generation > completed_generation AND retry_at <= clock_timestamp()
	) OR EXISTS (SELECT 1 FROM football.read_report_retirement_state
		WHERE pass_completed_at IS NULL OR pass_completed_at <= clock_timestamp() - interval '1 day'
	)`).Scan(&pending)
	return pending, err
}

func (runner *CommandSyncRunner) PendingExternalSettlement(ctx context.Context) (bool, error) {
	var pending bool
	err := runner.pool.QueryRow(ctx, `SELECT EXISTS (
		SELECT 1 FROM football.external_prediction_refresh_work
		WHERE generation>completed_generation AND retry_at<=statement_timestamp()
	) OR EXISTS (
		SELECT 1 FROM football.external_context_pending_days
	) OR EXISTS (
		SELECT 1 FROM football.external_match_recovery
		WHERE state IN ('PENDING','WAITING','NEEDS_REVIEW') AND next_attempt_at<=statement_timestamp()
	)`).Scan(&pending)
	return pending, err
}

func (runner *CommandSyncRunner) PendingHighProbabilitySettlement(ctx context.Context) (bool, error) {
	var pending bool
	err := runner.pool.QueryRow(ctx, `SELECT EXISTS (
		SELECT 1 FROM football.high_probability_settlement_work
		WHERE generation > completed_generation AND retry_at <= statement_timestamp()
	)`).Scan(&pending)
	return pending, err
}

func (runner *CommandSyncRunner) enqueue(
	ctx context.Context,
	request SyncRequest,
	runID string,
	logPath string,
	requestedDate *time.Time,
	encodedParameters []byte,
) error {
	if err := runner.expireOverlappingRuns(ctx, request.Type, encodedParameters); err != nil {
		return err
	}
	transaction, err := runner.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = transaction.Rollback(ctx) }()
	if isSoccerwaySync(request.Type) {
		if err = allowSoccerwaySchedule(ctx, transaction, request.Type); err != nil {
			return err
		}
	}
	if err = refuseWhileFullSyncReads(ctx, transaction, request.Type); err != nil {
		return err
	}
	_, err = transaction.Exec(ctx, `
		INSERT INTO football.product_sync_runs (
			run_id, sync_type, status, requested_date, parameters, log_path,
			worker_id, heartbeat_at
		) VALUES ($1, $2, 'QUEUED', $3, $4::jsonb, $5, $6, clock_timestamp())
	`, runID, request.Type, requestedDate, encodedParameters, logPath, runID)
	if err != nil {
		return err
	}
	if request.externalApproval != nil {
		if err = recordExternalApproval(ctx, transaction, request.ExternalSource, *request.externalApproval); err != nil {
			return err
		}
	}
	return transaction.Commit(ctx)
}

func (runner *CommandSyncRunner) expireOverlappingRuns(ctx context.Context, kind SyncType, parameters []byte) error {
	if isSoccerwaySync(kind) {
		return runner.expireSoccerwayLease(ctx, kind)
	}
	_, err := runner.pool.Exec(ctx, `
		UPDATE football.product_sync_runs
		SET status = 'FAILED', finished_at = clock_timestamp(),
		    error_message = 'worker lease expired; safe to retry'
		WHERE status IN ('QUEUED', 'RUNNING')
		  AND run_id IN (SELECT run_id FROM football.product_sync_run_lane_claims
		                 WHERE lane = ANY(football.sync_run_lanes($1, $3::jsonb)))
		  AND COALESCE(heartbeat_at, requested_at) <
		      clock_timestamp() - $2 * interval '1 second'
	`, string(kind), int64(syncRunLease/time.Second), parameters)
	return err
}

func syncParameters(request SyncRequest) map[string]interface{} {
	parameters := map[string]interface{}{}
	if isSoccerwaySync(request.Type) && request.Date != "" {
		parameters["date"] = request.Date
	}
	for key, enabled := range map[string]bool{
		"soccerway_manual": request.SoccerwayManual, "full_history": request.FullHistory,
		"scheduled_history": request.ScheduledHistory, "refresh": request.RefreshHistory,
		"pending_only": request.PendingOnly, "resumed_after_shutdown": request.ResumedAfterShutdown,
	} {
		if enabled {
			parameters[key] = true
		}
	}
	for key, value := range map[string]string{
		"from_date": request.FromDate, "season": request.Season,
		"storage_schedule_slot": request.StorageScheduleSlot,
		"fixture_id":            request.FixtureID,
		"competition":           request.Competition, "country": request.Country,
		"mode":            request.SoccerVitalMode,
		"retry_of_run_id": request.RetryOf, "provider": request.HistoryProvider,
		"assessment_kind": request.AssessmentKind,
		"initiator":       request.Initiator,
		"scope":           request.BackupScope, "unavailable_sha256": request.BackupUnavailableSHA256,
		"governed_sha256":           request.BackupGovernedSHA256,
		"backup_job_id":             request.BackupJobID,
		"source":                    request.ExternalSource,
		"source_operation":          request.ExternalOperation,
		"source_timezone":           request.ExternalTimezone,
		"source_version":            request.ExternalVersion,
		"official_scope":            request.OfficialScope,
		"score_refresh_matchday":    request.ScoreRefreshMatchday,
		"score_refresh_timezone":    request.ScoreRefreshTimezone,
		"score_refresh_fixture_ids": request.ScoreRefreshFixtureIDs,
		"duplicate_resolution_matchday": valueOrDefault(request.DuplicateResolutionMatchday, valueOrDefault(request.DateCorrectionMatchday, func() string {
			if request.DuplicateSubmitPayload != "" {
				return "manual-duplicate-submit"
			}
			return ""
		}())),
		"duplicate_resolution_timezone": request.DuplicateResolutionTimezone,
		"duplicate_resolution_deletion": map[bool]string{true: "true"}[request.DuplicateResolutionDeletion],
		"date_correction_matchday":      request.DateCorrectionMatchday,
		"date_correction_timezone":      request.DateCorrectionTimezone,
		"competition_id":                request.IntegrityCompetitionID,
		"duplicate_submit_operation":    request.DuplicateSubmitOperation,
		"duplicate_submit_actor":        request.DuplicateSubmitActor,
		"duplicate_submit_payload":      request.DuplicateSubmitPayload,
	} {
		if value != "" {
			parameters[key] = value
		}
	}
	return parameters
}

func parseSyncDate(value string) (*time.Time, error) {
	if value == "" {
		return nil, nil
	}
	parsed, err := time.Parse("2006-01-02", value)
	if err != nil || parsed.Year() < 1 {
		return nil, syncDateError{message: "date must use YYYY-MM-DD"}
	}
	return &parsed, nil
}

func validateSyncDateRange(dateValue string, fromDateValue string) (*time.Time, error) {
	requestedDate, err := parseSyncDate(dateValue)
	if err != nil {
		return nil, err
	}
	fromDate, err := parseSyncDate(fromDateValue)
	if err != nil {
		return nil, fmt.Errorf("from_date %w", err)
	}
	if requestedDate != nil && fromDate != nil && fromDate.After(*requestedDate) {
		return nil, syncDateError{message: "from_date must not be after date"}
	}
	return requestedDate, nil
}

// activeRunConflict names the active run holding a lane this sync type needs.
// football.sync_run_lanes owns which sync types share data.
func (runner *CommandSyncRunner) activeRunConflict(ctx context.Context, syncType SyncType, parameters []byte) error {
	activeRun, err := scanSyncRun(runner.pool.QueryRow(
		ctx,
		syncRunSelect+` WHERE status IN ('QUEUED', 'RUNNING') AND run_id IN (
			SELECT run_id FROM football.product_sync_run_lane_claims
			WHERE lane = ANY(football.sync_run_lanes($1, $2::jsonb))
		) ORDER BY requested_at DESC LIMIT 1`,
		string(syncType), parameters,
	))
	if err != nil {
		return errSyncAlreadyRunning
	}
	hideBackupDiagnostics(&activeRun)
	return syncConflictError{ActiveRun: activeRun}
}

func (runner *CommandSyncRunner) execute(
	ctx context.Context, runID string, logPath string, args []string, control *syncRunControl, request SyncRequest,
) {
	defer func() {
		control.cancel(nil)
		runner.mu.Lock()
		delete(runner.active, runID)
		close(control.done)
		runner.mu.Unlock()
		if request.Type == SyncManualBackup {
			runner.wakeBackups()
		}
	}()
	leaseStartedAt := time.Now()
	if !runner.markRunning(ctx, runID) {
		return
	}
	defer stayAwake()()
	defer runner.startLiveDeadline(runID, request.Type, control)()
	heartbeatContext, stopHeartbeat := context.WithCancel(ctx)
	defer stopHeartbeat()
	go runner.heartbeat(heartbeatContext, runID, leaseStartedAt, control.cancel, control.provider)
	absoluteLog := filepath.Join(runner.repoRoot, logPath)
	if err := os.MkdirAll(filepath.Dir(absoluteLog), 0o750); err != nil {
		runner.fail(runID, err)
		return
	}
	logFile, err := os.OpenFile(absoluteLog, os.O_CREATE|os.O_RDWR|os.O_EXCL, 0o600)
	if err != nil {
		runner.fail(runID, err)
		return
	}
	defer logFile.Close()
	summary, err := runner.executeAction(ctx, runID, args, logFile, request)
	if err != nil {
		if runner.cancelIfRequested(ctx, runID) {
			return
		}
		runner.fail(runID, err)
		return
	}
	if runner.cancelIfRequested(ctx, runID) {
		return
	}
	runner.finish(ctx, runID, summary, request)
}

// finish records a completed command's outcome. An Approve & Activate job
// activates its source before the run is reported complete, so a client that
// refreshes on completion sees the activated source.
func (runner *CommandSyncRunner) finish(ctx context.Context, runID string, summary map[string]interface{}, request SyncRequest) {
	if request.Type == SyncResultRecovery && request.ScoreRefreshMatchday != "" {
		if dispatches := runner.dispatchScoreRefreshRepairs(context.WithoutCancel(runner.ctx), request, summary); len(dispatches) > 0 {
			summary["repair_dispatches"] = dispatches
		}
	}
	encoded, err := json.Marshal(summary)
	if err != nil {
		runner.fail(runID, err)
		return
	}
	status, errorMessage := syncCompletion(summary, request)
	if runner.cancelIfRequested(ctx, runID) {
		return
	}
	if status == string(SyncRunSucceeded) && request.ExternalOperation == "qualify" {
		if err = runner.finishExternalQualification(context.WithoutCancel(runner.ctx), runID, request, encoded); err != nil &&
			!runner.cancelIfRequested(ctx, runID) {
			runner.fail(runID, err)
		}
		return
	}
	result, err := runner.pool.Exec(context.WithoutCancel(runner.ctx), completeSyncRun, runID, status, encoded, errorMessage)
	if err != nil {
		runner.logger.Error("finish sync run", "run_id", runID, "error", err)
		return
	}
	if result.RowsAffected() == 1 {
		ended, _ := summary["ended"].(string)
		runner.notifySoccerwayLiveHandoff(request, status, ended)
		if isSoccerwaySync(request.Type) {
			runner.wakeSoccerwayDispatch()
		}
		if status == string(SyncRunSucceeded) && (liveSyncLane(request.Type) || request.Type == SyncSoccerVital || request.Type == SyncBTFScores) {
			if runner.hasNewlyEligibleRecoveryFixtures(context.WithoutCancel(runner.ctx)) {
				runner.WakeResultRecovery()
			}
		}
	}
}

// ResultRecoveryWake returns the coalescing channel signalled when a live sync
// finishes with fixtures that newly qualify for result recovery.
func (runner *CommandSyncRunner) ResultRecoveryWake() <-chan struct{} {
	return runner.resultRecoveryWake
}

// WakeResultRecovery requests an immediate result-recovery pass without blocking.
func (runner *CommandSyncRunner) WakeResultRecovery() {
	if runner == nil || runner.resultRecoveryWake == nil {
		return
	}
	select {
	case runner.resultRecoveryWake <- struct{}{}:
	default:
	}
}

func (runner *CommandSyncRunner) hasNewlyEligibleRecoveryFixtures(ctx context.Context) bool {
	if runner.pool == nil {
		return false
	}
	queryCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	var exists bool
	err := runner.pool.QueryRow(queryCtx, `
		SELECT EXISTS (
			SELECT 1
			FROM football.product_result_recovery_candidates c
			WHERE c.identity_status = 'VERIFIED'
			  AND c.recovery_reason <> 'HISTORY_UNQUALIFIED'
			  AND c.kickoff_at >= statement_timestamp() - interval '2 days'
			  AND NOT EXISTS (
				  SELECT 1 FROM football.product_result_recovery_state s
				  WHERE s.fixture_id = c.fixture_id
			  )
		)`).Scan(&exists)
	return err == nil && exists
}

const completeSyncRun = `UPDATE football.product_sync_runs
	SET status = $2, finished_at = clock_timestamp(), summary = $3::jsonb, error_message = $4
	WHERE run_id = $1 AND worker_id = $1::text AND status = 'RUNNING'
	  AND heartbeat_at >= clock_timestamp() - interval '2 minutes'`

// startLiveDeadline stops a FotMob or PitchAPI run that outlives LiveRunDeadline
// and returns the function that disarms the deadline. A Soccerway live run is a
// supervised session that bounds itself (#505), so the deadline does not apply.
func (runner *CommandSyncRunner) startLiveDeadline(runID string, syncType SyncType, control *syncRunControl) func() {
	if runner.LiveRunDeadline <= 0 || !liveSyncLane(syncType) || syncType == SyncSoccerwayLive {
		return func() {}
	}
	deadline := time.AfterFunc(runner.LiveRunDeadline, func() {
		runner.logger.Warn("live sync run exceeded its deadline", "run_id", runID,
			"sync_type", syncType, "deadline", runner.LiveRunDeadline)
		control.cancel(errRunLiveDeadlineExceeded)
	})
	return func() { deadline.Stop() }
}

func (runner *CommandSyncRunner) executeAction(ctx context.Context, runID string, args []string, logFile *os.File, request SyncRequest) (map[string]interface{}, error) {
	if request.Type == SyncStorageLifecycle {
		return runner.storageReview(ctx, runID)
	}
	if request.Type == SyncExternalPredictions {
		bounded, cancel := context.WithTimeout(ctx, externalCollectionTimeout(request))
		defer cancel()
		return runner.runCommand(bounded, runID, args, logFile, false)
	}
	return runner.runCommand(ctx, runID, args, logFile, request.Type == SyncManualBackup)
}

const maxExternalCollectionTimeout = 2 * time.Hour

func externalCollectionTimeout(request SyncRequest) time.Duration {
	const dayBudget = 3 * time.Minute
	from, fromErr := time.Parse(time.DateOnly, request.FromDate)
	to, toErr := time.Parse(time.DateOnly, request.Date)
	if fromErr != nil || toErr != nil || from.After(to) {
		return dayBudget
	}
	days := (to.Unix()-from.Unix())/86400 + 1
	maxDays := int64(maxExternalCollectionTimeout / dayBudget)
	if days >= maxDays {
		return maxExternalCollectionTimeout
	}
	return time.Duration(days) * dayBudget
}

func (runner *CommandSyncRunner) markRunning(ctx context.Context, runID string) bool {
	result, err := runner.pool.Exec(
		ctx,
		`UPDATE football.product_sync_runs
		 SET status = 'RUNNING', started_at = clock_timestamp(), heartbeat_at = clock_timestamp()
		 WHERE run_id = $1 AND worker_id = $1::text AND status = 'QUEUED'
		   AND heartbeat_at >= clock_timestamp() - interval '2 minutes'`,
		runID,
	)
	if err == nil && result.RowsAffected() == 1 {
		return true
	}
	if !runner.cancelIfRequested(ctx, runID) {
		runner.logger.Error("start sync run", "run_id", runID, "error", err)
	}
	return false
}

func (runner *CommandSyncRunner) heartbeat(
	ctx context.Context, runID string, confirmedAt time.Time, cancel context.CancelCauseFunc, provider string,
) {
	logger := runner.logger.With("run_id", runID)
	err := superviseSyncRunLease(ctx, confirmedAt, func(checkContext context.Context) (bool, error) {
		if provider != "" {
			if permErr := requireProviderFetch(checkContext, runner.pool, provider); errors.Is(permErr, errProviderNotPermitted) {
				return false, errProviderNotPermitted
			}
		}
		return runner.renewSyncRunLease(checkContext, runID)
	}, logger)
	if err != nil && ctx.Err() == nil {
		cancel(err)
		logger.Warn("sync worker ownership lost", "error", err)
	}
}

// StopUnpermittedProviderRuns cancels active single-provider syncs whose provider
// has lost FETCH permission (e.g. after a provider control event).
func (runner *CommandSyncRunner) StopUnpermittedProviderRuns(ctx context.Context) {
	runner.mu.Lock()
	type candidate struct {
		runID   string
		control *syncRunControl
	}
	candidates := make([]candidate, 0, len(runner.active))
	for runID, control := range runner.active {
		if control.provider != "" {
			candidates = append(candidates, candidate{runID: runID, control: control})
		}
	}
	runner.mu.Unlock()
	for _, item := range candidates {
		if err := requireProviderFetch(ctx, runner.pool, item.control.provider); errors.Is(err, errProviderNotPermitted) {
			runner.logger.Warn("stopping sync run after provider FETCH revocation",
				"run_id", item.runID, "provider", item.control.provider)
			item.control.cancel(errProviderNotPermitted)
		}
	}
}

func (runner *CommandSyncRunner) renewSyncRunLease(ctx context.Context, runID string) (bool, error) {
	result, err := runner.pool.Exec(ctx,
		`UPDATE football.product_sync_runs SET heartbeat_at = clock_timestamp()
		 WHERE run_id = $1 AND worker_id = $1::text AND status = 'RUNNING'
		   AND heartbeat_at >= clock_timestamp() - interval '2 minutes'`,
		runID,
	)
	return result.RowsAffected() == 1, err
}

// A failed renewal tells us nothing about ownership. Retry within the last
// confirmed lease. A successful UPDATE affecting no rows confirms loss at once.
func superviseSyncRunLease(
	ctx context.Context, confirmedAt time.Time, renew func(context.Context) (bool, error), logger *slog.Logger,
) error {
	ticker := time.NewTicker(syncRunHeartbeatInterval)
	defer ticker.Stop()
	expiry := time.NewTimer(time.Until(confirmedAt.Add(syncRunLease)))
	defer expiry.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-expiry.C:
			return errRunLeaseLost
		case <-ticker.C:
			if ctx.Err() != nil {
				return nil
			}
			attemptedAt := time.Now()
			deadline := confirmedAt.Add(syncRunLease)
			if !attemptedAt.Before(deadline) {
				return errRunLeaseLost
			}
			timeout := min(deadline.Sub(attemptedAt), syncRunHeartbeatInterval)
			checkContext, stopCheck := context.WithDeadline(ctx, attemptedAt.Add(timeout))
			owned, err := renew(checkContext)
			stopCheck()
			if ctx.Err() != nil {
				return nil
			}
			if err != nil {
				logger.Warn("sync worker heartbeat renewal failed", "error", err)
				continue
			}
			if !owned {
				return errRunLeaseLost
			}
			// Start at the local request time to avoid assuming that a slow
			// response moved the database heartbeat as late as its arrival.
			confirmedAt = attemptedAt
			expiry.Reset(time.Until(confirmedAt.Add(syncRunLease)))
		}
	}
}

// cancelIfRequested records why an ended run context stopped the run. An
// operator stop has already revoked the run; other causes are recorded only
// while this worker still owns it.
func (runner *CommandSyncRunner) cancelIfRequested(ctx context.Context, runID string) bool {
	if !errors.Is(ctx.Err(), context.Canceled) {
		return false
	}
	cause := syncRunInterruption(ctx)
	if errors.Is(cause, errRunStoppedByOperator) {
		runner.cancelled(runID)
		return true
	}
	runner.interrupted(runID, cause)
	return true
}

func syncCompletion(summary map[string]interface{}, request SyncRequest) (string, *string) {
	if summary["status"] == "FAILED" && request.Type == SyncManualBackup {
		message, _ := summary["message"].(string)
		switch summary["state"] {
		case backupPaused, backupCancelled, "INTERRUPTED":
			// Stopped on request or by a restart: the backup job decides what follows.
			return string(SyncRunCancelled), &message
		}
		return string(SyncRunFailed), &message
	}
	if request.Type == SyncManualBackup {
		payload, err := json.Marshal(summary)
		if err != nil || !validBackupSummary(payload, request.BackupScope, request.BackupUnavailableSHA256, request.BackupGovernedSHA256) {
			message := "backup verification evidence is incomplete; check the repository and retry manually"
			return string(SyncRunFailed), &message
		}
	}
	if summary["status"] == "COMPLETED_UNRESOLVED" {
		// The run worked, but the result an operator asked for was not recovered.
		// Never report that as success; the summary names the outcome.
		message := "requested result was not recovered"
		if outcome, _ := summary["request_outcome"].(string); outcome != "" {
			message += ": " + outcome
		}
		return string(SyncRunFailed), &message
	}
	if !syncSummaryFailed(summary, request) {
		return string(SyncRunSucceeded), nil
	}
	message := syncFailureMessage(summary, request)
	return string(SyncRunFailed), &message
}

// The recorded status keeps the existing run-state contract. The source summary
// describes extraction warnings and any skipped dates for completed collections.
func syncSummaryFailed(summary map[string]interface{}, request SyncRequest) bool {
	switch summary["status"] {
	case "FAILED":
		return true
	case "COMPLETED_WITH_ERRORS":
		failed, reported := summary["failed_sources"].(float64)
		return request.Type != SyncExternalPredictions || request.ExternalOperation != "" || !reported || failed != 0
	default:
		return false
	}
}

// syncFailureMessage prefers the plain-language issue an external source job
// reports, so Admin can show why a website check or qualification failed.
func syncFailureMessage(summary map[string]interface{}, request SyncRequest) string {
	switch request.Type {
	case SyncOfficialSources, SyncExternalPredictions, SyncSoccerwayLive, SyncSoccerwayBackfill,
		SyncSoccerwayFixtures, SyncSoccerwayStandings, SyncSoccerVital, SyncSoccerVitalLive,
		SyncBTFScores, SyncBTFScoresLive:
		if issue, ok := summary["issue"].(string); ok && issue != "" {
			return issue
		}
	}
	if request.Type == SyncExternalPredictions {
		if source, ok := syncSummarySourceIssue(summary); ok {
			return source
		}
	}
	return "one or more data synchronization operations failed; see the run summary for details"
}

func (runner *CommandSyncRunner) runCommand(
	ctx context.Context, runID string, args []string, logFile *os.File, gracefulCancel bool,
) (map[string]interface{}, error) {
	command := exec.CommandContext(ctx, args[0], args[1:]...)
	command.Dir = runner.repoRoot
	environment := workerEnvironment
	if slices.Contains(args, "scripts.manual_backup") {
		environment = adminEnvironment
	}
	command.Env = append(environment(os.Getenv("DATABASE_URL")), "MATCHFORGE_SYNC_RUN_ID="+runID)
	command.Env = append(command.Env, "PGOPTIONS="+os.Getenv("PGOPTIONS")+
		" -c matchforge.sync_run_id="+runID+" -c matchforge.sync_worker_id="+runID)
	if slices.Contains(args, "sync-all") {
		command.Env = append(command.Env, runner.fullSyncEnvironment(ctx)...)
	}
	if runner.foreground {
		isolateProcessGroup(command)
	} else {
		isolateCommand(command)
	}
	if gracefulCancel {
		command.Cancel = func() error { return syscall.Kill(-command.Process.Pid, syscall.SIGTERM) }
		command.WaitDelay = 2 * time.Minute
	}
	lastLine, jsonDocCount, waitErr, readErr := captureSyncOutput(command, logFile)
	if readErr != nil {
		return nil, readErr
	}
	if waitErr == nil && jsonDocCount > 1 {
		return nil, fmt.Errorf("sync command returned multiple JSON documents on stdout")
	}
	return syncCommandSummary(lastLine, waitErr, logFile)
}

func isolateCommand(command *exec.Cmd) {
	runInBackgroundBand(command)
	isolateProcessGroup(command)
}

func isolateProcessGroup(command *exec.Cmd) {
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	command.Cancel = func() error {
		if command.Process == nil {
			return os.ErrProcessDone
		}
		return syscall.Kill(-command.Process.Pid, syscall.SIGKILL)
	}
}

func syncCommandSummary(lastLine string, waitErr error, logFile *os.File) (map[string]interface{}, error) {
	summary := map[string]interface{}{}
	if waitErr != nil {
		if json.Unmarshal([]byte(lastLine), &summary) == nil &&
			(summary["status"] == "COMPLETED_WITH_ERRORS" || summary["status"] == "FAILED") {
			if !syncSummaryHasCause(summary) {
				summary["errors"] = map[string]interface{}{"process": commandFailure(waitErr, logFile).Error()}
			}
			sanitizeSyncSummary(summary)
			return summary, nil
		}
		return nil, commandFailure(waitErr, logFile)
	}
	if err := json.Unmarshal([]byte(lastLine), &summary); err != nil {
		return nil, fmt.Errorf("sync command did not return structured JSON: %w", err)
	}
	sanitizeSyncSummary(summary)
	return summary, nil
}

func syncSummaryHasCause(summary map[string]interface{}) bool {
	for _, key := range []string{"issue", "errors", "failure_reasons"} {
		switch value := summary[key].(type) {
		case map[string]interface{}:
			if len(value) > 0 {
				return true
			}
		case []interface{}:
			if len(value) > 0 {
				return true
			}
		case string:
			if strings.TrimSpace(value) != "" {
				return true
			}
		}
	}
	_, found := syncSummarySourceIssue(summary)
	return found
}

func syncSummarySourceIssue(summary map[string]interface{}) (string, bool) {
	sources, _ := summary["sources"].([]interface{})
	for _, entry := range sources {
		source, _ := entry.(map[string]interface{})
		issue, _ := source["error"].(string)
		attempted, _ := source["attempted"].(bool)
		if attempted && strings.TrimSpace(issue) != "" {
			return issue, true
		}
	}
	return "", false
}

func (runner *CommandSyncRunner) cancelled(runID string) {
	if _, err := runner.pool.Exec(
		context.WithoutCancel(runner.ctx),
		`UPDATE football.product_sync_runs
		 SET status = 'CANCELLED', finished_at = clock_timestamp(), error_message = $2
		 WHERE run_id = $1 AND status IN ('QUEUED', 'RUNNING')`,
		runID,
		errRunStoppedByOperator.Error(),
	); err != nil {
		runner.logger.Error("cancel sync run", "run_id", runID, "error", err)
	} else {
		runner.wakeSoccerwayDispatch()
	}
}

// interrupted records a backend interruption only while this worker still
// owns the run, so a successor or an operator decision is never overwritten.
func (runner *CommandSyncRunner) interrupted(runID string, cause error) {
	if _, err := runner.pool.Exec(
		context.WithoutCancel(runner.ctx),
		`UPDATE football.product_sync_runs
		 SET status = $2, finished_at = clock_timestamp(), error_message = $3
		 WHERE run_id = $1 AND worker_id = $1::text AND status IN ('QUEUED', 'RUNNING')`,
		runID,
		syncRunInterruptionStatus(cause),
		cause.Error(),
	); err != nil {
		runner.logger.Error("record sync run interruption", "run_id", runID, "error", err)
	} else {
		runner.wakeSoccerwayDispatch()
	}
}

func (runner *CommandSyncRunner) Stop(ctx context.Context, id string) (SyncRun, error) {
	run, err := runner.Get(ctx, id)
	if err != nil {
		return SyncRun{}, err
	}
	if !SyncRunStatus(run.Status).IsActive() {
		return SyncRun{}, errSyncRunNotActive
	}
	// Revoke publication before cancelling local execution. Remote execution
	// observes the same revocation through its heartbeat and database guard.
	runner.cancelled(id)
	runner.mu.Lock()
	control := runner.active[id]
	runner.mu.Unlock()
	if control == nil {
		return runner.Get(ctx, id)
	}
	control.cancel(errRunStoppedByOperator)
	select {
	case <-control.done:
		return runner.Get(ctx, id)
	case <-ctx.Done():
		return SyncRun{}, ctx.Err()
	}
}

func (runner *CommandSyncRunner) Shutdown(ctx context.Context) {
	runner.mu.Lock()
	controls := make([]*syncRunControl, 0, len(runner.active))
	for _, control := range runner.active {
		controls = append(controls, control)
		control.cancel(errRunInterruptedBySystem)
	}
	workers := runner.resolutionWorkers
	runner.mu.Unlock()
	defer workers.Close()
	for _, control := range controls {
		select {
		case <-control.done:
		case <-ctx.Done():
			return
		}
	}
}

func (runner *CommandSyncRunner) Retry(ctx context.Context, id string) (SyncRun, error) {
	run, err := runner.Get(ctx, id)
	if err != nil {
		return SyncRun{}, err
	}
	if !SyncRunStatus(run.Status).CanRetry() {
		return SyncRun{}, errSyncRunNotRetryable
	}
	if run.Type == SyncManualBackup {
		return SyncRun{}, errSyncRunNotRetryable
	}
	if run.Type == SyncSoccerwayBackfill && !isManualSoccerwayRun(run.Parameters) {
		return SyncRun{}, errSoccerwayBackfillManualOnly
	}
	return runner.Start(ctx, retryRequest(run))
}

// retryRequest rebuilds a finished run's request for an operator retry or a
// restart resume.
func retryRequest(run SyncRun) SyncRequest {
	request := syncRequestFromRun(run)
	if isSoccerwaySync(request.Type) {
		request.SoccerwayManual = true
		request.FullHistory = request.Type == SyncSoccerwayBackfill && request.Date == "" && request.FromDate == ""
	}
	if request.Type == SyncExternalSettlement {
		request.Initiator = "ADMIN_RETRY"
	}
	return request
}

func syncRequestFromRun(run SyncRun) SyncRequest {
	request := SyncRequest{Type: run.Type, RetryOf: run.ID}
	if run.RequestedDate != nil {
		request.Date = *run.RequestedDate
	}
	request.FromDate = stringParameter(run.Parameters, "from_date")
	request.SoccerVitalMode = stringParameter(run.Parameters, "mode")
	request.FixtureID = stringParameter(run.Parameters, "fixture_id")
	request.Season = stringParameter(run.Parameters, "season")
	request.HistoryProvider = stringParameter(run.Parameters, "provider")
	request.AssessmentKind = stringParameter(run.Parameters, "assessment_kind")
	request.Competition = stringParameter(run.Parameters, "competition")
	request.Country = stringParameter(run.Parameters, "country")
	request.ScheduledHistory, _ = run.Parameters["scheduled_history"].(bool)
	request.RefreshHistory, _ = run.Parameters["refresh"].(bool)
	request.ExternalSource = stringParameter(run.Parameters, "source")
	request.ExternalOperation = stringParameter(run.Parameters, "source_operation")
	request.ExternalTimezone = stringParameter(run.Parameters, "source_timezone")
	request.ExternalVersion = stringParameter(run.Parameters, "source_version")
	request.OfficialScope = stringParameter(run.Parameters, "official_scope")
	request.PendingOnly, _ = run.Parameters["pending_only"].(bool)
	request.SoccerwayManual, _ = run.Parameters["soccerway_manual"].(bool)
	request.FullHistory, _ = run.Parameters["full_history"].(bool)
	request.ScoreRefreshMatchday = stringParameter(run.Parameters, "score_refresh_matchday")
	request.ScoreRefreshTimezone = stringParameter(run.Parameters, "score_refresh_timezone")
	request.ScoreRefreshFixtureIDs = stringParameter(run.Parameters, "score_refresh_fixture_ids")
	request.DateCorrectionMatchday = stringParameter(run.Parameters, "date_correction_matchday")
	request.DateCorrectionTimezone = stringParameter(run.Parameters, "date_correction_timezone")
	request.IntegrityCompetitionID = stringParameter(run.Parameters, "competition_id")
	request.DuplicateSubmitOperation = stringParameter(run.Parameters, "duplicate_submit_operation")
	request.DuplicateSubmitActor = stringParameter(run.Parameters, "duplicate_submit_actor")
	request.DuplicateSubmitPayload = stringParameter(run.Parameters, "duplicate_submit_payload")
	if request.DateCorrectionMatchday == "" && request.DuplicateSubmitPayload == "" {
		request.DuplicateResolutionMatchday = stringParameter(run.Parameters, "duplicate_resolution_matchday")
		request.DuplicateResolutionTimezone = stringParameter(run.Parameters, "duplicate_resolution_timezone")
		if enabled, ok := run.Parameters["duplicate_resolution_deletion"].(bool); ok {
			request.DuplicateResolutionDeletion = enabled
		} else {
			request.DuplicateResolutionDeletion = stringParameter(run.Parameters, "duplicate_resolution_deletion") == "true"
		}
	}
	return request
}

func stringParameter(parameters map[string]interface{}, key string) string {
	value, _ := parameters[key].(string)
	return value
}

func captureSyncOutput(command *exec.Cmd, logFile *os.File) (string, int, error, error) {
	stdout, err := command.StdoutPipe()
	if err != nil {
		return "", 0, nil, err
	}
	stderr, err := command.StderrPipe()
	if err != nil {
		return "", 0, nil, err
	}
	if err = command.Start(); err != nil {
		return "", 0, nil, err
	}
	stderrDone := make(chan error, 1)
	go func() {
		_, _, readErr := lastOutputLine(stderr, logFile)
		if readErr != nil {
			_ = command.Cancel()
		}
		stderrDone <- readErr
	}()
	lastLine, jsonDocCount, readErr := lastOutputLine(stdout, logFile)
	if readErr != nil {
		_ = command.Cancel()
	}
	stderrErr := <-stderrDone
	waitErr := command.Wait()
	return lastLine, jsonDocCount, waitErr, errors.Join(readErr, stderrErr)
}

func lastOutputLine(reader io.Reader, log io.Writer) (string, int, error) {
	var lastLine string
	jsonDocCount := 0
	scanner := bufio.NewScanner(reader)
	scanner.Buffer(make([]byte, 64*1024), 4*1024*1024)
	for scanner.Scan() {
		if _, err := fmt.Fprintln(log, sanitizeSyncError(scanner.Text())); err != nil {
			return "", 0, err
		}
		trimmed := strings.TrimSpace(scanner.Text())
		if trimmed != "" {
			lastLine = scanner.Text()
			if strings.HasPrefix(trimmed, "{") && json.Valid([]byte(trimmed)) {
				jsonDocCount++
			}
		}
	}
	return lastLine, jsonDocCount, scanner.Err()
}

func commandFailure(cause error, logFile *os.File) error {
	if _, err := logFile.Seek(0, io.SeekStart); err != nil {
		return cause
	}
	line, err := failureLine(logFile)
	if err != nil || line == "" {
		return cause
	}
	return fmt.Errorf("%w: %s", cause, sanitizeSyncError(line))
}

// failureLine returns the last line stating a failure, else the last line
// that is neither a JSON summary nor diagnostic context.
func failureLine(log io.Reader) (string, error) {
	var lastLine, lastErrorLine string
	scanner := bufio.NewScanner(log)
	scanner.Buffer(make([]byte, 64*1024), 4*1024*1024)
	for scanner.Scan() {
		raw := scanner.Text()
		line := strings.TrimSpace(raw)
		if line == "" || failureContextLine(raw) || structuredSummaryLine(line) {
			continue
		}
		lastLine = line
		if failureCauseLine.MatchString(line) {
			lastErrorLine = line
		}
	}
	if lastErrorLine != "" {
		lastLine = lastErrorLine
	}
	return lastLine, scanner.Err()
}

func structuredSummaryLine(line string) bool {
	var summary map[string]interface{}
	return json.Unmarshal([]byte(line), &summary) == nil && summary["status"] != nil
}

// failureCauseLine matches the line that states a failure: a CLI "error:"
// line or the final "module.ExceptionName: message" line of a traceback.
var failureCauseLine = regexp.MustCompile(`^(?:(?:error|fatal|ERROR|FATAL):\s|[\w.\[\]]*(?:Error|Exception|Lost|Exit|Interrupt|Timeout)\w*:\s)`)

// failureContextLine reports diagnostic context that follows a cause:
// PostgreSQL CONTEXT/LINE/HINT/DETAIL lines, caret markers, statement echoes
// and indented traceback frames. Recording them hid the cause before.
func failureContextLine(raw string) bool {
	if raw != strings.TrimLeft(raw, " \t") {
		return true
	}
	line := strings.TrimSpace(raw)
	if strings.Trim(line, "^~ ") == "" {
		return true
	}
	for _, prefix := range []string{"CONTEXT:", "HINT:", "DETAIL:", "LINE ", "SQL statement ", "PL/pgSQL function ", "Traceback "} {
		if strings.HasPrefix(line, prefix) {
			return true
		}
	}
	return false
}

var syncErrorURL = regexp.MustCompile(`(?i)(?:https?|postgres(?:ql)?)://[^\s"'<>]+`)
var syncErrorCredential = regexp.MustCompile(`(?i)([a-z_]*(?:password|secret|token|api[_-]?key|authorization)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|(?:Bearer|Basic)\s+[^\s,;]+|[^\s,;}]+)`)

func sanitizeSyncError(message string) string {
	message = syncErrorURL.ReplaceAllString(message, "[redacted URL]")
	message = syncErrorCredential.ReplaceAllString(message, "${1}[redacted]")
	for _, entry := range os.Environ() {
		key, value, ok := strings.Cut(entry, "=")
		if ok && value != "" && syncErrorCredential.MatchString(key+"=value") {
			message = strings.ReplaceAll(message, value, "[redacted]")
		}
	}
	return message
}

func sanitizeSyncSummary(summary map[string]interface{}) {
	for key, value := range summary {
		if syncErrorCredential.MatchString(key + "=value") {
			summary[key] = "[redacted]"
		} else {
			summary[key] = sanitizeSyncValue(value)
		}
	}
}

func sanitizeSyncValue(value interface{}) interface{} {
	switch item := value.(type) {
	case string:
		return sanitizeSyncError(item)
	case map[string]interface{}:
		sanitizeSyncSummary(item)
	case []interface{}:
		for index, entry := range item {
			item[index] = sanitizeSyncValue(entry)
		}
	}
	return value
}

func (runner *CommandSyncRunner) fail(runID string, cause error) {
	message := sanitizeSyncError(cause.Error())
	if len(message) > 4000 {
		message = message[:4000]
	}
	if _, err := runner.pool.Exec(
		context.WithoutCancel(runner.ctx),
		`UPDATE football.product_sync_runs
		 SET status = 'FAILED', finished_at = clock_timestamp(), error_message = $2
		 WHERE run_id = $1 AND worker_id = $1::text AND status IN ('QUEUED', 'RUNNING')`,
		runID,
		message,
	); err != nil {
		runner.logger.Error("fail sync run", "run_id", runID, "error", err)
	} else {
		runner.wakeSoccerwayDispatch()
	}
}

// syncRunListLimit bounds the finished history in a listing. Active runs are
// always listed on top of it: frequent live-lane runs would otherwise push a
// long bulk run off the page, the console would show the bulk lane as idle,
// and the next bulk start would be rejected as already running.
const syncRunListLimit = 50

func (runner *CommandSyncRunner) List(ctx context.Context) ([]SyncRun, error) {
	rows, err := runner.pool.Query(ctx, syncRunSelect+`
		WHERE sync_type <> 'MANUAL_BACKUP'
		  AND (status IN ('QUEUED', 'RUNNING') OR run_id IN (
		      SELECT run_id FROM football.product_sync_runs
		      WHERE sync_type <> 'MANUAL_BACKUP'
		      ORDER BY requested_at DESC LIMIT $1)
		  OR run_id IN (
		      SELECT DISTINCT ON (sync_type, status='SUCCEEDED') run_id
		      FROM football.product_sync_runs
		      WHERE sync_type IN ('SOCCERWAY_LIVE','SOCCERWAY_BACKFILL','ALL_DATA')
		        AND (status='SUCCEEDED' OR parameters->>'soccerway_manual'='true' OR sync_type='ALL_DATA')
		      ORDER BY sync_type, status='SUCCEEDED', requested_at DESC))
		ORDER BY requested_at DESC, run_id DESC`, syncRunListLimit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	runs := []SyncRun{}
	for rows.Next() {
		run, scanErr := scanSyncRun(rows)
		if scanErr != nil {
			return nil, scanErr
		}
		runs = append(runs, run)
	}
	return runs, rows.Err()
}

func (runner *CommandSyncRunner) Get(ctx context.Context, id string) (SyncRun, error) {
	if !syncRunIDPattern.MatchString(id) {
		return SyncRun{}, errSyncRunNotFound
	}
	run, err := scanSyncRun(runner.pool.QueryRow(ctx, syncRunSelect+" WHERE run_id = $1", id))
	if errors.Is(err, pgx.ErrNoRows) {
		return SyncRun{}, errSyncRunNotFound
	}
	hideBackupDiagnostics(&run)
	return run, err
}

func newUUID() (string, error) {
	value := make([]byte, 16)
	if _, err := rand.Read(value); err != nil {
		return "", err
	}
	value[6] = (value[6] & 0x0f) | 0x40
	value[8] = (value[8] & 0x3f) | 0x80
	return fmt.Sprintf(
		"%08x-%04x-%04x-%04x-%012x",
		value[0:4], value[4:6], value[6:8], value[8:10], value[10:16],
	), nil
}

func envIntOrDefault(name string, fallback int, minimum int) int {
	raw := strings.TrimSpace(os.Getenv(name))
	if raw == "" {
		return fallback
	}
	parsed, err := strconv.Atoi(raw)
	if err != nil || parsed < minimum {
		return fallback
	}
	return parsed
}

func (runner *CommandSyncRunner) Coverage(ctx context.Context) (Coverage, error) {
	var coverage Coverage
	err := runner.pool.QueryRow(ctx, `
		WITH eligible_history AS MATERIALIZED (
            SELECT home_team_id, away_team_id
            FROM football.product_eligible_match_history WHERE known_at <= now()
        ), team_counts AS (
			SELECT team_id, count(*) AS matches
			FROM (
				SELECT home_team_id AS team_id FROM eligible_history
				UNION ALL
				SELECT away_team_id AS team_id FROM eligible_history
			) appearances GROUP BY team_id
		), history_counts AS (
			SELECT count(*) AS historical_matches,
				count(DISTINCT competition_id) AS competitions_with_history,
				count(*) FILTER (WHERE source_provider_code = 'fotmob') AS fotmob_history,
				count(*) FILTER (WHERE source_provider_code = 'pitchapi') AS pitchapi_history
			FROM football.product_team_match_history
		), fixture_counts AS (
			SELECT count(*) FILTER (WHERE identity_status = 'PROVISIONAL') AS provisional,
				count(*) FILTER (WHERE status = 'SCHEDULED') AS scheduled,
				count(*) FILTER (WHERE status = 'SCHEDULED'
					AND forecast_availability = 'FORECAST_AVAILABLE') AS forecast_available,
				count(*) FILTER (WHERE status = 'SCHEDULED'
					AND forecast_availability = 'NOT_ENOUGH_HISTORY') AS not_enough_history,
				count(*) FILTER (WHERE status IN ('LIVE', 'HALF_TIME', 'SUSPENDED', 'INTERRUPTED')
					AND (home_score IS NULL OR away_score IS NULL)) AS missing_live_scores
			FROM football.product_fixtures
		), observation_counts AS (
			SELECT count(*) FILTER (WHERE provider_code = 'fotmob'
					AND canonical_fixture_id IS NOT NULL) AS fotmob_mapped,
				count(*) FILTER (WHERE provider_code = 'fotmob'
					AND canonical_fixture_id IS NULL) AS fotmob_unmapped,
				count(*) FILTER (WHERE provider_code = 'pitchapi'
					AND canonical_fixture_id IS NOT NULL) AS pitchapi_mapped,
				count(*) FILTER (WHERE provider_code = 'pitchapi'
					AND canonical_fixture_id IS NULL) AS pitchapi_unmapped
			FROM football.product_provider_fixture_observations
			WHERE provider_code IN ('fotmob', 'pitchapi')
		), verified_matches AS (
			SELECT count(DISTINCT (m.provider_id, m.provider_match_id)) AS verified_matches
			FROM football.match_provider_mappings m
			JOIN football.product_fixtures fixture ON fixture.fixture_id = m.match_id
			WHERE m.valid_to IS NULL AND fixture.identity_status = 'VERIFIED'
		)
		SELECT
			(SELECT count(*) FROM eligible_history),
			history_counts.historical_matches - (SELECT count(*) FROM eligible_history),
			fixture_counts.provisional,
			verified_matches.verified_matches,
            (SELECT count(*) FROM football.fixture_identity_resolutions
             WHERE active AND resolution_status IN
                 ('AMBIGUOUS_QUARANTINED', 'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')),
			history_counts.historical_matches,
			history_counts.competitions_with_history,
			(SELECT count(*) FROM team_counts WHERE matches >= 10),
			(SELECT count(*) FROM team_counts WHERE matches < 10),
			fixture_counts.scheduled,
			fixture_counts.forecast_available,
			fixture_counts.not_enough_history,
			(SELECT count(*) FROM football.product_forecast_refresh_work
			 WHERE generation > completed_generation),
			(SELECT count(*) FROM football.product_forecast_refresh_work
			 WHERE generation = completed_generation),
			(SELECT COALESCE(sum((latest.summary->>'mapping_failures')::integer), 0)
			 FROM (
				 SELECT DISTINCT ON (sync_type) summary
				 FROM football.product_sync_runs
				 WHERE status = 'SUCCEEDED' AND summary ? 'mapping_failures'
				 ORDER BY sync_type, finished_at DESC
			 ) latest),
			(SELECT count(*) FROM football.product_source_result_conflicts),
			fixture_counts.missing_live_scores,
			observation_counts.fotmob_mapped,
			observation_counts.fotmob_unmapped,
			observation_counts.pitchapi_mapped,
			observation_counts.pitchapi_unmapped,
			history_counts.fotmob_history,
			history_counts.pitchapi_history,
			COALESCE((SELECT requests_used FROM football.provider_request_budgets
			 WHERE provider_code = 'api_football' AND window_date = (clock_timestamp() AT TIME ZONE 'UTC')::date), 0),
			COALESCE((SELECT remaining_requests FROM football.provider_request_budgets
			 WHERE provider_code = 'api_football' AND window_date = (clock_timestamp() AT TIME ZONE 'UTC')::date), -1),
			COALESCE((SELECT exhausted FROM football.provider_request_budgets
			 WHERE provider_code = 'api_football' AND window_date = (clock_timestamp() AT TIME ZONE 'UTC')::date), false),
			(SELECT CASE
			     WHEN minute_window IS NOT NULL AND minute_window > clock_timestamp() - interval '1 minute'
			     THEN minute_remaining
			     ELSE NULL
			 END
			 FROM football.provider_request_budgets
			 WHERE provider_code = 'api_football' AND window_date = (clock_timestamp() AT TIME ZONE 'UTC')::date),
			(SELECT max(deferred_until)
			 FROM football.provider_request_budgets
			 WHERE provider_code = 'api_football' AND deferred_until > clock_timestamp()),
			(SELECT jsonb_build_object(
			     'finished_at', finished_at,
			     'duration_sec', round(extract(epoch FROM (finished_at - started_at))::numeric, 2),
			     'timings_ms', summary->'timings_ms',
			     'telemetry', summary->'telemetry',
			     'budget', summary->'budget'
			 )
			 FROM football.product_sync_runs
			 WHERE sync_type = 'MVP_SYNC' AND status = 'SUCCEEDED'
			 ORDER BY finished_at DESC LIMIT 1)
		FROM history_counts CROSS JOIN fixture_counts CROSS JOIN observation_counts CROSS JOIN verified_matches
	`).Scan(
		&coverage.EligibleHistory,
		&coverage.ExcludedHistory,
		&coverage.ProvisionalFixtures,
		&coverage.VerifiedProviderMatches,
		&coverage.IdentityConflicts,
		&coverage.HistoricalMatches,
		&coverage.CompetitionsWithHistory,
		&coverage.TeamsWithTenMatches,
		&coverage.TeamsBelowTenMatches,
		&coverage.ScheduledFixtures,
		&coverage.ForecastAvailable,
		&coverage.NotEnoughHistory,
		&coverage.ForecastRefreshPending,
		&coverage.ForecastRefreshComplete,
		&coverage.MappingFailures,
		&coverage.SourceConflicts,
		&coverage.MissingLiveScores,
		&coverage.FotMobMapped,
		&coverage.FotMobUnmapped,
		&coverage.PitchAPIMapped,
		&coverage.PitchAPIUnmapped,
		&coverage.FotMobHistory,
		&coverage.PitchAPIHistory,
		&coverage.APIQuotaRequestsUsed,
		&coverage.APIQuotaRemaining,
		&coverage.APIQuotaExhausted,
		&coverage.APIQuotaMinuteRemaining,
		&coverage.APIQuotaDeferredUntil,
		&coverage.APIFootballTelemetry,
	)
	if err != nil {
		return coverage, err
	}
	coverage.APIQuotaDailyLimit = envIntOrDefault("MATCHFORGE_API_FOOTBALL_DAILY_LIMIT", 100, 1)
	coverage.APIQuotaDailyReserve = envIntOrDefault("MATCHFORGE_API_FOOTBALL_DAILY_RESERVE", 10, 0)
	coverage.ProviderHistory, err = runner.historyProgress(ctx)
	if err != nil {
		return coverage, err
	}
	coverage.ProviderMatchdays, err = runner.providerMatchdayCoverage(ctx)
	if err != nil {
		return coverage, err
	}
	coverage.SoccerwayIntegrity, err = runner.soccerwayIntegritySummary(ctx)
	return coverage, err
}

func (runner *CommandSyncRunner) queryCountMap(ctx context.Context, query string) (map[string]int, error) {
	rows, err := runner.pool.Query(ctx, query)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	counts := map[string]int{}
	for rows.Next() {
		var key string
		var count int
		if err := rows.Scan(&key, &count); err != nil {
			return nil, err
		}
		counts[key] = count
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return counts, nil
}

func (runner *CommandSyncRunner) populateSoccerwayCoachSummary(ctx context.Context, summary *SoccerwayIntegritySummary) error {
	if err := runner.pool.QueryRow(ctx, `
		SELECT count(*), count(DISTINCT team_id), count(DISTINCT coach_id)
		FROM football.product_coach_observations
		WHERE provider = 'soccerway'
	`).Scan(&summary.CoachObservations, &summary.TeamsWithCoach, &summary.DistinctCoaches); err != nil {
		return err
	}
	return runner.pool.QueryRow(ctx, `
		SELECT (
		    SELECT count(*) FROM (
		        SELECT team_id, effective_at
		        FROM football.product_coach_observations
		        GROUP BY 1, 2
		        HAVING count(DISTINCT coach_id) > 1
		    ) c
		), (
		    SELECT count(*)
		    FROM football.product_uncontested_provider_resources r
		    WHERE r.provider_code = 'soccerway' AND r.resource_type = 'LINEUPS'
		      AND NOT EXISTS (
		          SELECT 1 FROM football.product_coach_observations c
		          WHERE c.source_checksum = r.source_checksum AND c.provider = 'soccerway'
		      )
		)
	`).Scan(&summary.CoachConflicts, &summary.CoachBacklogLineups)
}

func unmarshalOptionalJSON(raw []byte, dest any) {
	if len(raw) > 0 && string(raw) != "null" {
		_ = json.Unmarshal(raw, dest)
	}
}

func (runner *CommandSyncRunner) populateSoccerwayCoverageSummary(ctx context.Context, summary *SoccerwayIntegritySummary) error {
	var liveTot, liveMap, todayTot, todayMap, upTot, upMap, rec30Tot, rec30Map, yrTot, yrMap, oldTot, oldMap int
	err := runner.pool.QueryRow(ctx, `
		WITH sw_prov AS (SELECT id FROM football.providers WHERE code = 'soccerway'),
		active AS (
			SELECT f.fixture_id, f.kickoff_at, f.status,
			       EXISTS (
			           SELECT 1 FROM football.match_provider_mappings m
			           JOIN sw_prov p ON p.id = m.provider_id
			           WHERE m.match_id = f.fixture_id AND m.valid_to IS NULL
			       ) AS has_sw
			FROM football.product_fixtures f
			WHERE NOT EXISTS (
				SELECT 1 FROM football.fixture_identity_resolutions r
				WHERE r.member_fixture_id = f.fixture_id AND r.active
				  AND r.representative_fixture_id <> r.member_fixture_id
			)
		)
		SELECT
			count(*),
			count(*) FILTER (WHERE has_sw),
			count(*) FILTER (WHERE NOT has_sw),
			count(*) FILTER (WHERE status IN ('LIVE','HALF_TIME','INTERRUPTED') AND kickoff_at < now() - interval '4 hours'),
			count(*) FILTER (WHERE status IN ('LIVE','HALF_TIME','INTERRUPTED')),
			count(*) FILTER (WHERE status IN ('LIVE','HALF_TIME','INTERRUPTED') AND has_sw),
			count(*) FILTER (WHERE (kickoff_at AT TIME ZONE 'UTC')::date = (now() AT TIME ZONE 'UTC')::date),
			count(*) FILTER (WHERE (kickoff_at AT TIME ZONE 'UTC')::date = (now() AT TIME ZONE 'UTC')::date AND has_sw),
			count(*) FILTER (WHERE (kickoff_at AT TIME ZONE 'UTC')::date > (now() AT TIME ZONE 'UTC')::date),
			count(*) FILTER (WHERE (kickoff_at AT TIME ZONE 'UTC')::date > (now() AT TIME ZONE 'UTC')::date AND has_sw),
			count(*) FILTER (WHERE kickoff_at >= now() - interval '30 days' AND (kickoff_at AT TIME ZONE 'UTC')::date < (now() AT TIME ZONE 'UTC')::date),
			count(*) FILTER (WHERE kickoff_at >= now() - interval '30 days' AND (kickoff_at AT TIME ZONE 'UTC')::date < (now() AT TIME ZONE 'UTC')::date AND has_sw),
			count(*) FILTER (WHERE kickoff_at >= now() - interval '365 days' AND kickoff_at < now() - interval '30 days'),
			count(*) FILTER (WHERE kickoff_at >= now() - interval '365 days' AND kickoff_at < now() - interval '30 days' AND has_sw),
			count(*) FILTER (WHERE kickoff_at < now() - interval '365 days'),
			count(*) FILTER (WHERE kickoff_at < now() - interval '365 days' AND has_sw)
		FROM active
	`).Scan(
		&summary.TotalActiveFixtures, &summary.MappedFixtures, &summary.UnmappedFixtures, &summary.StaleLiveFixtures,
		&liveTot, &liveMap, &todayTot, &todayMap, &upTot, &upMap, &rec30Tot, &rec30Map, &yrTot, &yrMap, &oldTot, &oldMap,
	)
	if err != nil {
		return err
	}
	summary.CohortCoverage = map[string]map[string]int{
		"live":       {"total": liveTot, "mapped": liveMap},
		"today":      {"total": todayTot, "mapped": todayMap},
		"upcoming":   {"total": upTot, "mapped": upMap},
		"recent_30d": {"total": rec30Tot, "mapped": rec30Map},
		"last_year":  {"total": yrTot, "mapped": yrMap},
		"older":      {"total": oldTot, "mapped": oldMap},
	}

	return runner.pool.QueryRow(ctx, `
		WITH sw_prov AS (SELECT id FROM football.providers WHERE code = 'soccerway'),
		obs AS (
			SELECT DISTINCT provider_match_id
			FROM football.product_provider_fixture_observations
			WHERE provider_code = 'soccerway'
		),
		mapped AS (
			SELECT m.provider_match_id
			FROM football.match_provider_mappings m
			JOIN sw_prov p ON p.id = m.provider_id
			WHERE m.valid_to IS NULL
		)
		SELECT count(*), count(*) FILTER (WHERE mapped.provider_match_id IS NULL)
		FROM obs
		LEFT JOIN mapped ON mapped.provider_match_id = obs.provider_match_id
	`).Scan(&summary.DistinctObservedMatches, &summary.UnboundObservedMatches)
}

func (runner *CommandSyncRunner) soccerwayIntegritySummary(ctx context.Context) (*SoccerwayIntegritySummary, error) {
	summary := &SoccerwayIntegritySummary{}
	var err error
	summary.ActiveHoldsByReason, err = runner.queryCountMap(ctx, `
		SELECT COALESCE(reason, 'unknown'), count(*)
		FROM football.native_latest_mapping_decisions
		WHERE provider_code = 'soccerway'
		  AND disposition IN ('REVIEW_REQUIRED', 'CONTRADICTORY')
		GROUP BY 1
	`)
	if err != nil {
		return nil, err
	}
	summary.DiscoveryByReason, err = runner.queryCountMap(ctx, `
		SELECT COALESCE(reason, 'unknown'), count(*)
		FROM football.product_soccerway_fixture_discovery
		GROUP BY 1
	`)
	if err != nil {
		return nil, err
	}
	summary.EnrichmentByCategory, err = runner.queryCountMap(ctx, `
		SELECT resource_type, count(DISTINCT canonical_fixture_id)
		FROM football.product_uncontested_provider_resources
		WHERE provider_code = 'soccerway'
		GROUP BY 1
	`)
	if err != nil {
		return nil, err
	}
	err = runner.pool.QueryRow(ctx, `
		SELECT count(*) FILTER (WHERE last_success_at IS NOT NULL),
		       count(*) FILTER (WHERE last_error IS NOT NULL)
		FROM football.product_provider_refresh_state
		WHERE provider_code = 'soccerway' AND resource_name LIKE 'rich-match:%'
	`).Scan(&summary.RichMatchSucceeded, &summary.RichMatchErrored)
	if err != nil {
		return nil, err
	}
	if err := runner.populateSoccerwayCoachSummary(ctx, summary); err != nil {
		return nil, err
	}
	var timingRaw, convRaw, hybridRaw []byte
	err = runner.pool.QueryRow(ctx, `
		SELECT summary->'fixture_acquisition'->'timing_seconds',
		       summary->'fixture_acquisition'->'mapping_convergence'->'providers',
		       summary->'fixture_acquisition'->'hybrid_acquisition'
		FROM football.product_sync_runs
		WHERE sync_type = 'SOCCERWAY_FIXTURES' AND status = 'SUCCEEDED'
		ORDER BY finished_at DESC
		LIMIT 1
	`).Scan(&timingRaw, &convRaw, &hybridRaw)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return nil, err
	}
	unmarshalOptionalJSON(timingRaw, &summary.LatestTimingSeconds)
	unmarshalOptionalJSON(convRaw, &summary.LatestConvergence)
	unmarshalOptionalJSON(hybridRaw, &summary.LatestHybridAcquisition)
	if err := runner.populateSoccerwayCoverageSummary(ctx, summary); err != nil {
		return nil, err
	}
	return summary, nil
}

func (runner *CommandSyncRunner) providerMatchdayCoverage(ctx context.Context) ([]ProviderMatchdayCoverage, error) {
	rows, err := runner.pool.Query(ctx, `
		WITH obs AS (
			SELECT DISTINCT ON (
			           o.provider_code,
			           (o.kickoff_at AT TIME ZONE 'UTC')::date,
			           o.provider_match_id
			       )
			       o.provider_code,
			       (o.kickoff_at AT TIME ZONE 'UTC')::date AS matchday,
			       o.provider_match_id,
			       d.disposition,
			       d.reason,
			       o.canonical_fixture_id
			FROM football.product_provider_fixture_observations o
			LEFT JOIN football.native_latest_mapping_decisions d
			  ON d.provider_code = o.provider_code AND d.provider_match_id = o.provider_match_id
			WHERE o.kickoff_at >= CURRENT_DATE - interval '7 days'
			  AND o.kickoff_at < CURRENT_DATE + interval '8 days'
			  AND o.provider_code IN ('soccerway', 'fotmob', 'pitchapi', 'api_football')
			ORDER BY o.provider_code,
			         (o.kickoff_at AT TIME ZONE 'UTC')::date,
			         o.provider_match_id,
			         o.observed_at DESC,
			         o.observation_id DESC
		),
		fixture_providers AS (
			SELECT m.match_id, count(DISTINCT p.code) AS provider_count
			FROM football.match_provider_mappings m
			JOIN football.providers p ON p.id = m.provider_id
			WHERE m.valid_to IS NULL
			GROUP BY m.match_id
		),
		agg AS (
			SELECT obs.provider_code,
			       obs.matchday::text AS matchday,
			       count(DISTINCT obs.provider_match_id) AS acquired_count,
			       count(DISTINCT obs.provider_match_id) FILTER (
			           WHERE obs.disposition IN ('AUTO_ACCEPTED', 'MANUAL_ACCEPTED')
			       ) AS mapped_count,
			       count(DISTINCT obs.provider_match_id) FILTER (
			           WHERE obs.canonical_fixture_id IS NOT NULL AND fp.provider_count = 1
			       ) AS unique_contribution,
			       count(DISTINCT obs.provider_match_id) FILTER (
			           WHERE obs.disposition IN ('REVIEW_REQUIRED', 'CONTRADICTORY')
			       ) AS missing_count,
			       array_remove(array_agg(DISTINCT obs.reason) FILTER (
			           WHERE obs.disposition IN ('REVIEW_REQUIRED', 'CONTRADICTORY')
			       ), NULL) AS blockers
			FROM obs
			LEFT JOIN fixture_providers fp ON fp.match_id = obs.canonical_fixture_id
			GROUP BY obs.provider_code, obs.matchday
		),
		canonical_missing AS (
			SELECT p.code AS provider_code,
			       (f.kickoff_at AT TIME ZONE 'UTC')::date::text AS matchday,
			       count(*) AS reference_canonical_count,
			       count(*) FILTER (WHERE m.match_id IS NULL) AS canonical_missing_count
			FROM football.product_effective_fixtures f
			CROSS JOIN (
				SELECT code FROM football.providers
				WHERE code !~ '^provider_(sprint2_)?[0-9a-f]{32}$'
			) AS p(code)
			JOIN football.providers prov ON prov.code = p.code
			LEFT JOIN football.match_provider_mappings m
			  ON m.match_id = f.fixture_id AND m.provider_id = prov.id AND m.valid_to IS NULL
			WHERE f.kickoff_at >= CURRENT_DATE - interval '7 days'
			  AND f.kickoff_at < CURRENT_DATE + interval '8 days'
			GROUP BY p.code, (f.kickoff_at AT TIME ZONE 'UTC')::date
		),
		latest_runs AS (
			SELECT DISTINCT ON (sync_type)
			       CASE sync_type
			           WHEN 'SOCCERWAY_FIXTURES' THEN 'soccerway'
			           WHEN 'FOTMOB_SYNC' THEN 'fotmob'
			           WHEN 'PITCHAPI_SYNC' THEN 'pitchapi'
			           WHEN 'SOCCERVITAL_SYNC' THEN 'soccervital'
			           WHEN 'BTFSCORES_SYNC' THEN 'btfscores'
			           ELSE 'api_football'
			       END AS provider_code,
			       finished_at,
			       EXTRACT(EPOCH FROM (finished_at - started_at))::double precision AS duration_sec,
			       COALESCE(
			           (summary->'fixture_acquisition'->'summary'->>'failed')::integer,
			           (summary->>'failed')::integer,
			           0
			       ) AS request_failures,
			       COALESCE(summary->'fixture_acquisition'->'days', summary->'days') AS day_summaries
			FROM football.product_sync_runs
			WHERE status = 'SUCCEEDED'
			  AND sync_type IN ('MVP_SYNC', 'SOCCERWAY_FIXTURES', 'FOTMOB_SYNC', 'PITCHAPI_SYNC', 'SOCCERVITAL_SYNC', 'BTFSCORES_SYNC')
			ORDER BY sync_type, finished_at DESC
		),
		enrichment_agg AS (
			SELECT r.provider_code,
			       (f.kickoff_at AT TIME ZONE 'UTC')::date::text AS matchday,
			       count(DISTINCT r.canonical_fixture_id) FILTER (WHERE r.resource_type = 'STATISTICS') AS enriched_count
			FROM football.product_provider_resource_observations r
			JOIN football.product_effective_fixtures f ON f.fixture_id = r.canonical_fixture_id
			WHERE r.provider_code IN ('soccerway', 'fotmob', 'pitchapi', 'api_football', 'soccervital', 'btfscores')
			  AND f.kickoff_at >= CURRENT_DATE - interval '7 days'
			  AND f.kickoff_at < CURRENT_DATE + interval '8 days'
			GROUP BY r.provider_code, (f.kickoff_at AT TIME ZONE 'UTC')::date
		),
		coach_agg AS (
			SELECT provider AS provider_code,
			       (effective_at AT TIME ZONE 'UTC')::date::text AS matchday,
			       count(*) AS coach_observations
			FROM football.product_coach_observations
			WHERE provider IN ('soccerway', 'fotmob', 'pitchapi', 'api_football')
			  AND effective_at >= CURRENT_DATE - interval '7 days'
			  AND effective_at < CURRENT_DATE + interval '8 days'
			GROUP BY provider, (effective_at AT TIME ZONE 'UTC')::date
		)
		SELECT a.provider_code, a.matchday,
		       CASE
		           WHEN r.day_summaries IS NOT NULL
		            AND (r.day_summaries->a.matchday::text->>'enumeration_complete')::boolean IS TRUE
		            AND COALESCE((r.day_summaries->a.matchday::text->>'failed')::integer, 0) = 0
		            AND (r.day_summaries->a.matchday::text->>'fetched') ~ '^[0-9]+$'
		           THEN (r.day_summaries->a.matchday::text->>'fetched')::integer
		           ELSE NULL::integer
		       END AS source_count,
		       a.acquired_count,
		       a.mapped_count, a.unique_contribution, a.missing_count,
		       COALESCE(cm.canonical_missing_count, 0),
		       COALESCE(a.blockers[1:5], ARRAY[]::text[]),
		       r.finished_at, r.duration_sec,
		       COALESCE((r.day_summaries->a.matchday::text->>'failed')::integer, r.request_failures, 0),
		       COALESCE(ea.enriched_count, 0),
		       COALESCE(ca.coach_observations, 0),
		       COALESCE(cm.reference_canonical_count, 0),
		       COALESCE(perm.level, 'NONE')
		FROM agg a
		LEFT JOIN canonical_missing cm ON cm.provider_code = a.provider_code AND cm.matchday = a.matchday
		LEFT JOIN latest_runs r ON r.provider_code = a.provider_code
		LEFT JOIN enrichment_agg ea ON ea.provider_code = a.provider_code AND ea.matchday = a.matchday
		LEFT JOIN coach_agg ca ON ca.provider_code = a.provider_code AND ca.matchday = a.matchday
		LEFT JOIN LATERAL football.provider_permission(a.provider_code, 'FETCH', NULL, '{}'::jsonb) perm ON true
		ORDER BY a.matchday DESC, a.provider_code
	`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []ProviderMatchdayCoverage{}
	for rows.Next() {
		var item ProviderMatchdayCoverage
		if err := rows.Scan(
			&item.Provider,
			&item.Matchday,
			&item.SourceCount,
			&item.AcquiredCount,
			&item.MappedCount,
			&item.UniqueContribution,
			&item.MissingCount,
			&item.CanonicalMissingCount,
			&item.AdmissionBlockers,
			&item.LastSuccessfulAt,
			&item.LastDurationSeconds,
			&item.RequestFailures,
			&item.EnrichedCount,
			&item.CoachObservations,
			&item.ReferenceCanonicalCount,
			&item.PermissionLevel,
		); err != nil {
			return nil, err
		}
		populateProviderMatchdayDerived(&item)
		items = append(items, item)
	}
	return items, rows.Err()
}

func populateProviderMatchdayDerived(item *ProviderMatchdayCoverage) {
	item.RecoverableGaps = item.MissingCount + item.CanonicalMissingCount
	if item.SourceCount != nil {
		item.AcquisitionPct = percentOf(item.AcquiredCount, *item.SourceCount)
	}
	item.MappingPct = percentOf(item.MappedCount, item.AcquiredCount)
	if item.MappingPct != nil {
		item.CoveragePct = *item.MappingPct
	}
	item.StatsCoveragePct = percentOf(item.EnrichedCount, item.MappedCount)
	item.ReferenceCoveragePct = percentOf(
		max(0, item.ReferenceCanonicalCount-item.CanonicalMissingCount), item.ReferenceCanonicalCount,
	)
	if item.PermissionLevel == "NONE" {
		item.BlockedCount = item.MissingCount + item.CanonicalMissingCount
		item.RecoverableGaps = 0
	}
	if item.SourceCount == nil {
		item.UnknownCount = 1
	}
	if item.RequestFailures > 0 {
		item.EnumerationStatus = "INCOMPLETE_SOURCE_ENUMERATION"
		item.RecoveryProgress = "RETRY_DUE"
		return
	}
	if item.SourceCount == nil {
		item.EnumerationStatus = "UNKNOWN_SOURCE_TOTAL"
	} else {
		item.EnumerationStatus = "VERIFIED_COMPLETE"
	}
	if item.MissingCount == 0 {
		item.RecoveryProgress = "COMPLETE"
		return
	}
	item.RecoveryProgress = "REPLAY_ELIGIBLE"
}

func (runner *CommandSyncRunner) historyProgress(ctx context.Context) ([]ProviderHistoryProgress, error) {
	rows, err := runner.pool.Query(ctx, `
        WITH scope_stats AS (
            SELECT provider_code,
                count(*) FILTER (WHERE status = 'PENDING') AS pending,
                count(*) FILTER (WHERE status = 'RUNNING') AS running,
                count(*) FILTER (WHERE status = 'SUCCEEDED') AS completed,
                count(*) FILTER (WHERE status = 'FAILED') AS failed,
                count(*) FILTER (WHERE status = 'DEFERRED') AS deferred,
                min(first_observed_at) FILTER (WHERE status <> 'SUCCEEDED') AS oldest,
                count(*) FILTER (WHERE completed_at >= now() - interval '24 hours') AS recent,
                extract(epoch FROM LEAST(now() - min(first_observed_at), interval '24 hours')) AS observed
            FROM football.product_provider_history_scopes GROUP BY provider_code
        ) SELECT p.code, COALESCE(s.pending, 0), COALESCE(s.running, 0),
                 COALESCE(s.completed, 0), COALESCE(s.failed, 0), COALESCE(s.deferred, 0),
                 s.oldest, COALESCE(s.recent, 0), COALESCE(s.observed, 0)::double precision,
                 COALESCE(b.requests_used, 0), COALESCE(b.historical_requests_used, 0),
                 b.remaining_requests, COALESCE(b.exhausted, false), b.deferred_until
          FROM (VALUES ('fotmob'), ('pitchapi')) p(code)
          LEFT JOIN scope_stats s ON s.provider_code = p.code
          LEFT JOIN football.provider_request_budgets b ON b.provider_code = p.code
             AND b.window_date = (now() AT TIME ZONE 'UTC')::date
          ORDER BY p.code`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	progress := []ProviderHistoryProgress{}
	for rows.Next() {
		var item ProviderHistoryProgress
		if err = rows.Scan(&item.Provider, &item.Pending, &item.Running, &item.Completed,
			&item.Failed, &item.Deferred, &item.OldestPendingObservedAt, &item.Completions24Hours,
			&item.ObservedSeconds, &item.RequestsUsed, &item.HistoricalRequestsUsed,
			&item.RemainingRequests, &item.Exhausted, &item.DeferredUntil); err != nil {
			return nil, err
		}
		progress = append(progress, item)
	}
	return progress, rows.Err()
}

func calculateHistoryThroughput(progress []ProviderHistoryProgress, interval time.Duration) {
	for index := range progress {
		item := &progress[index]
		if interval <= 0 || item.ObservedSeconds < interval.Seconds() || item.Completions24Hours == 0 {
			continue
		}
		rate := float64(item.Completions24Hours) * 3600 / item.ObservedSeconds
		drain := float64(item.Pending+item.Running+item.Failed+item.Deferred) / rate
		item.CompletionsPerHour, item.EstimatedDrainHours = &rate, &drain
	}
}

const syncRunSelect = `
	SELECT run_id::text, sync_type, status, requested_at, started_at, finished_at,
	       requested_date::text, parameters, COALESCE(summary, '{}'::jsonb),
	       error_message, log_path,
	       CASE WHEN sync_type IN ('MVP_SYNC', 'ALL_DATA') AND EXISTS (
	           SELECT 1 FROM football.product_history_sync_queue
	           WHERE sync_run_id = product_sync_runs.run_id
	       ) THEN (
	           SELECT jsonb_build_object(
	               'total', count(*),
	               'pending', count(*) FILTER (WHERE job_status = 'PENDING'),
	               'running', count(*) FILTER (WHERE job_status = 'RUNNING'),
	               'succeeded', count(*) FILTER (WHERE job_status = 'SUCCEEDED'),
	               'failed', count(*) FILTER (WHERE job_status = 'FAILED')
	           )
	           FROM football.product_history_sync_queue
	           WHERE sync_run_id = product_sync_runs.run_id
	       ) END,
	       football.sync_run_lanes(sync_type,parameters),
	       CASE WHEN status='QUEUED' AND worker_id IS NULL AND parameters->>'soccerway_manual'='true'
	            THEN (SELECT count(*) FROM football.product_sync_runs AS waiting
	                  WHERE waiting.sync_type=product_sync_runs.sync_type
	                    AND waiting.status='QUEUED' AND waiting.worker_id IS NULL
	                    AND waiting.parameters->>'soccerway_manual'='true'
	                    AND (waiting.requested_at,waiting.run_id)
	                         <=(product_sync_runs.requested_at,product_sync_runs.run_id))
	       END
	FROM football.product_sync_runs`

type rowScanner interface {
	Scan(...interface{}) error
}

func scanSyncRun(row rowScanner) (SyncRun, error) {
	var run SyncRun
	var parameters []byte
	var summary []byte
	var historyQueue []byte
	err := row.Scan(
		&run.ID,
		&run.Type,
		&run.Status,
		&run.RequestedAt,
		&run.StartedAt,
		&run.FinishedAt,
		&run.RequestedDate,
		&parameters,
		&summary,
		&run.ErrorMessage,
		&run.LogPath,
		&historyQueue,
		&run.Lanes,
		&run.QueuePosition,
	)
	if err != nil {
		return SyncRun{}, err
	}
	if err = json.Unmarshal(parameters, &run.Parameters); err != nil {
		return SyncRun{}, err
	}
	if err = json.Unmarshal(summary, &run.Summary); err != nil {
		return SyncRun{}, err
	}
	if len(historyQueue) > 0 {
		run.HistoryQueue = &HistoryQueueProgress{}
		if err = json.Unmarshal(historyQueue, run.HistoryQueue); err != nil {
			return SyncRun{}, err
		}
	}
	return run, nil
}

func syncCommandArgs(request SyncRequest) ([]string, error) {
	if args, ok := duplicateSubmitArgs(request); ok {
		return args, nil
	}
	if args, ok := dateCorrectionArgs(request); ok {
		return args, nil
	}
	if args, ok := duplicateResolutionArgs(request); ok {
		return args, nil
	}
	switch request.Type {
	case SyncStorageLifecycle:
		return nil, nil
	case SyncManualBackup:
		return backupCommandArgs(request)
	case SyncProviderIntegrity:
		return providerIntegrityCommandArgs(request)
	default:
		return providerSyncCommandArgs(request)
	}
}

// providerIntegrityCommandArgs runs one assessment of a provider with checks.
func providerIntegrityCommandArgs(request SyncRequest) ([]string, error) {
	if !providerIntegrityProviders[request.HistoryProvider] || !providerIntegrityKinds[request.AssessmentKind] {
		return nil, fmt.Errorf("unsupported provider integrity assessment %q %q",
			request.HistoryProvider, request.AssessmentKind)
	}
	return []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli",
		"provider-integrity", "assess", "--provider", request.HistoryProvider,
		"--kind", request.AssessmentKind, "--actor", "sync:provider-integrity"}, nil
}

func backupCommandArgs(request SyncRequest) ([]string, error) {
	if !validBackupScope(request.BackupScope, request.BackupUnavailableSHA256, request.BackupGovernedSHA256) {
		return nil, errWorkControlConflict
	}
	args := []string{".tools/bin/uv", "run", "--locked", "python", "-m", "scripts.manual_backup", "run", "--admin", "--scope", request.BackupScope}
	if request.BackupUnavailableSHA256 != "" {
		args = append(args, "--unavailable-sha256", request.BackupUnavailableSHA256)
	}
	if request.BackupGovernedSHA256 != "" {
		args = append(args, "--governed-sha256", request.BackupGovernedSHA256)
	}
	return args, nil
}
func providerSyncCommandArgs(request SyncRequest) ([]string, error) {
	command := map[SyncType]string{
		SyncMVP:                       "sync",
		SyncOpenFootball:              "backfill-openfootball",
		SyncFootballDataUK:            "backfill-football-data-uk",
		SyncHistoryBackfill:           "backfill-history",
		SyncResultRecovery:            "recover-results",
		SyncRivalryMaintenance:        "rivalry-maintenance",
		SyncStatisticsRecovery:        "recover-statistics",
		SyncForecastRefresh:           "refresh-forecasts",
		SyncContextReports:            "refresh-context-reports",
		SyncPublicReports:             "refresh-public-reports",
		SyncExternalPredictions:       "external-predictions",
		SyncExternalSettlement:        "settle-external-predictions",
		SyncExternalMatchRecovery:     "recover-awaiting-fixture-reviews",
		SyncHighProbabilitySettlement: "settle-high-probability-predictions",
		SyncFotMob:                    "fotmob-sync",
		SyncPitchAPI:                  "pitchapi-sync",
		SyncAllData:                   "sync-all",
		SyncOfficialSources:           "official-sources",
		SyncSoccerwayLive:             "soccerway-live",
		SyncSoccerwayBackfill:         "soccerway-backfill",
		SyncSoccerwayFixtures:         "soccerway-fixtures",
		SyncSoccerwayStandings:        "soccerway-standings",
		SyncProviderCoverageAudit:     "coverage-audit",
		SyncCoverageGapRepair:         "repair-coverage-gaps",
		SyncRetryRecoverableMappings:  "retry-recoverable-mappings",
		SyncSoccerVital:               "soccervital-sync",
		SyncSoccerVitalLive:           "soccervital-live",
		SyncBTFScores:                 "btfscores-sync",
		SyncBTFScoresLive:             "btfscores-live",
		SyncClubStrength:              "club-strength-sync",
		SyncOptaPowerRankings:         "opta-power-rankings-sync",
	}[request.Type]
	if command == "" {
		return nil, fmt.Errorf("unsupported sync type %q", request.Type)
	}
	args := []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli", command}
	args = appendSyncDateArgs(args, request)
	args = appendSyncSelectorArgs(args, request)
	args = appendExternalSyncArgs(args, request)
	return appendSyncTypeArgs(args, request), nil
}

func appendResultRecoveryArgs(args []string, request SyncRequest) []string {
	if request.FixtureID != "" {
		args = append(args, "--fixture-id", request.FixtureID)
	}
	if request.ScoreRefreshMatchday != "" {
		args = append(args, "--matchday", request.ScoreRefreshMatchday,
			"--timezone", request.ScoreRefreshTimezone)
		if request.IntegrityCompetitionID != "" {
			args = append(args, "--competition-id", request.IntegrityCompetitionID)
		}
		if request.ScoreRefreshFixtureIDs != "" {
			args = append(args, "--fixture-ids", request.ScoreRefreshFixtureIDs)
		}
	}
	return args
}

func appendSoccerwayFixturesArgs(args []string, request SyncRequest) []string {
	if request.Incremental && request.Date == "" && request.FromDate == "" {
		return append(args, "--incremental")
	}
	return args
}

func appendSoccerwayStandingsArgs(args []string, _ SyncRequest) []string {
	return append(args, "--limit", "40")
}

func appendPendingOnlyArgs(args []string, request SyncRequest) []string {
	if request.PendingOnly {
		return append(args, "--pending-only")
	}
	return args
}

func appendSoccerVitalArgs(args []string, request SyncRequest) []string {
	if request.SoccerVitalMode != "" {
		args = append(args, "--mode", request.SoccerVitalMode)
	}
	if request.DetailsLimit > 0 {
		if request.Type == SyncSoccerVitalLive {
			args = append(args, "--live-details-limit", strconv.Itoa(request.DetailsLimit))
		} else {
			args = append(args, "--details-limit", strconv.Itoa(request.DetailsLimit))
		}
	}
	return args
}

func appendClubStrengthArgs(args []string, _ SyncRequest) []string {
	return append(args, "--provider", "statsultra")
}

func appendOptaPowerRankingsArgs(args []string, request SyncRequest) []string {
	if strings.TrimSpace(request.Date) != "" {
		return append(args, "--scheduled-for", request.Date+"T06:30:00+00:00")
	}
	return args
}

var syncTypeArgBuilders = map[SyncType]func([]string, SyncRequest) []string{
	SyncClubStrength:              appendClubStrengthArgs,
	SyncOptaPowerRankings:         appendOptaPowerRankingsArgs,
	SyncOfficialSources:           appendOfficialSourceArgs,
	SyncSoccerwayBackfill:         appendSoccerwayBackfillArgs,
	SyncSoccerwayFixtures:         appendSoccerwayFixturesArgs,
	SyncSoccerwayStandings:        appendSoccerwayStandingsArgs,
	SyncSoccerVital:               appendSoccerVitalArgs,
	SyncSoccerVitalLive:           appendSoccerVitalArgs,
	SyncHistoryBackfill:           appendHistorySyncArgs,
	SyncResultRecovery:            appendResultRecoveryArgs,
	SyncForecastRefresh:           appendPendingOnlyArgs,
	SyncExternalSettlement:        appendPendingOnlyArgs,
	SyncHighProbabilitySettlement: appendPendingOnlyArgs,
	SyncProviderCoverageAudit:     appendProviderCoverageArgs,
	SyncCoverageGapRepair:         appendProviderCoverageArgs,
	SyncRetryRecoverableMappings:  appendProviderCoverageArgs,
}

func appendSyncTypeArgs(args []string, request SyncRequest) []string {
	if builder := syncTypeArgBuilders[request.Type]; builder != nil {
		return builder(args, request)
	}
	return args
}

// duplicateSubmitArgs runs a queued Mark as Duplicate submit/reverse on the
// DUPLICATE_RESOLUTION lane when the synchronous attempt saw busy identity locks.
func duplicateSubmitArgs(request SyncRequest) ([]string, bool) {
	if request.Type != SyncResultRecovery || request.DuplicateSubmitPayload == "" {
		return nil, false
	}
	operation := valueOrDefault(request.DuplicateSubmitOperation, "duplicate_submit")
	actor := valueOrDefault(request.DuplicateSubmitActor, "admin:session")
	return []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli", "duplicate-submit",
		"--operation", operation, "--actor", actor, "--payload", request.DuplicateSubmitPayload}, true
}

// dateCorrectionArgs runs Correct Fixture Dates for a result recovery run that
// carries date_correction_matchday on the DUPLICATE_RESOLUTION lane.
func dateCorrectionArgs(request SyncRequest) ([]string, bool) {
	if request.Type != SyncResultRecovery || request.DateCorrectionMatchday == "" {
		return nil, false
	}
	tz := valueOrDefault(request.DateCorrectionTimezone, "UTC")
	args := []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli", "correct-fixture-dates",
		"--matchday", request.DateCorrectionMatchday, "--timezone", tz}
	if request.IntegrityCompetitionID != "" {
		args = append(args, "--competition-id", request.IntegrityCompetitionID)
	}
	return args, true
}

// duplicateResolutionArgs runs Resolve Duplicates for a result recovery run that
// carries duplicate_resolution_matchday instead of recovering results.
func duplicateResolutionArgs(request SyncRequest) ([]string, bool) {
	if request.Type != SyncResultRecovery || request.DuplicateResolutionMatchday == "" {
		return nil, false
	}
	args := []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli", "resolve-duplicates",
		"--matchday", request.DuplicateResolutionMatchday, "--timezone", request.DuplicateResolutionTimezone}
	if request.IntegrityCompetitionID != "" {
		args = append(args, "--competition-id", request.IntegrityCompetitionID)
	}
	if request.DuplicateResolutionDeletion {
		args = append(args, "--governed-deletion-minutes", strconv.Itoa(duplicateResolutionDeletionMinutes))
	}
	return args, true
}

func appendSoccerwayBackfillArgs(args []string, request SyncRequest) []string {
	if request.SoccerwayManual {
		args = append(args, "--manual")
	}
	if request.FullHistory {
		args = append(args, "--full-history")
	}
	return args
}

func appendHistorySyncArgs(args []string, request SyncRequest) []string {
	if request.HistoryProvider != "" {
		args = append(args, "--provider-only", request.HistoryProvider)
	}
	if request.ScheduledHistory {
		args = append(args, "--scheduled")
	}
	if request.RefreshHistory {
		args = append(args, "--refresh")
	}
	return args
}

func appendExternalSyncArgs(args []string, request SyncRequest) []string {
	if (request.Type == SyncExternalSettlement || request.Type == SyncExternalMatchRecovery) && request.ExternalSource != "" {
		return append(args, "--source", request.ExternalSource)
	}
	if request.Type == SyncExternalPredictions && request.ExternalSource != "" {
		args = append(args, "--source", request.ExternalSource)
		if request.ExternalOperation != "" {
			args = append(args, "--source-operation", request.ExternalOperation, "--source-timezone", request.ExternalTimezone)
		}
	}
	return args
}

// appendOfficialSourceArgs passes the operation, publisher and scope. Only the
// official schedule asks for --scheduled, which limits acquisition to ENABLED scopes.
func appendOfficialSourceArgs(args []string, request SyncRequest) []string {
	args = append(args, "--source-operation", request.ExternalOperation)
	if request.ExternalSource != "" {
		args = append(args, "--source", request.ExternalSource)
	}
	if request.OfficialScope != "" {
		args = append(args, "--scope", request.OfficialScope)
	}
	if request.Initiator == officialSourceScheduleInitiator {
		args = append(args, "--scheduled")
	}
	return args
}

// syncDateRangeTypes are the syncs that read an inclusive range of days.
var syncDateRangeTypes = map[SyncType]bool{
	SyncMVP: true, SyncFotMob: true, SyncPitchAPI: true, SyncAllData: true,
	SyncExternalPredictions: true, SyncExternalSettlement: true, SyncExternalMatchRecovery: true,
	SyncOfficialSources: true,
	SyncSoccerwayLive:   true, SyncSoccerwayBackfill: true, SyncSoccerwayFixtures: true,
	SyncSoccerVital: true, SyncBTFScores: true,
}

func appendSyncDateArgs(args []string, request SyncRequest) []string {
	dateTypes := map[SyncType]bool{
		SyncMVP: true, SyncExternalPredictions: true, SyncResultRecovery: true, SyncFotMob: true,
		SyncPitchAPI: true, SyncAllData: true, SyncExternalSettlement: true, SyncExternalMatchRecovery: true,
		SyncHighProbabilitySettlement: true, SyncOfficialSources: true,
		SyncSoccerwayLive: true, SyncSoccerwayBackfill: true, SyncSoccerwayFixtures: true,
		SyncSoccerVital: true, SyncBTFScores: true,
	}
	if request.Date != "" && dateTypes[request.Type] {
		args = append(args, "--date", request.Date)
	}
	if request.FromDate != "" && syncDateRangeTypes[request.Type] {
		args = append(args, "--from-date", request.FromDate)
	}
	return args
}

func appendSyncSelectorArgs(args []string, request SyncRequest) []string {
	if request.Competition != "" && (request.Type == SyncFotMob || request.Type == SyncPitchAPI) {
		args = append(args, "--competition", request.Competition)
	}
	selectorTypes := map[SyncType]bool{
		SyncOpenFootball: true, SyncFootballDataUK: true, SyncHistoryBackfill: true,
	}
	if selectorTypes[request.Type] {
		for _, selector := range []struct{ name, value string }{
			{name: "--season", value: request.Season},
			{name: "--competition", value: request.Competition},
			{name: "--country", value: request.Country},
		} {
			if selector.value != "" {
				args = append(args, selector.name, selector.value)
			}
		}
	}
	return args
}

func (application *App) listSyncRuns(response http.ResponseWriter, request *http.Request) {
	checkpoint := application.eventCheckpoint(request.Context(), adminSyncScope)
	runs, err := application.syncRunner.List(request.Context())
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	var coverage syncCoverageResult
	if request.URL.Query().Get("include_coverage") != "false" {
		coverage, err = application.syncCoverage(request.Context(), checkpoint)
		if err != nil {
			application.writeSyncError(response, err)
			return
		}
	}
	body := map[string]interface{}{
		"runs": runs, "coverage": coverage.Coverage, "checkpoint": checkpoint,
		"provider_configuration": map[string]interface{}{
			"fotmob_enabled":                       application.config.FotMobEnabled,
			"pitchapi_enabled":                     application.config.PitchAPIEnabled,
			"operational_sync_interval":            application.config.OperationalSyncInterval.String(),
			"history_sync_enabled":                 application.config.HistorySyncEnabled,
			"history_sync_interval":                application.config.HistorySyncInterval.String(),
			"soccerway_enabled":                    application.config.SoccerwayEnabled,
			"soccerway_live_enabled":               application.config.SoccerwayLiveEnabled,
			"soccerway_automatic_backfill_enabled": false,
			"soccerway_manual_backfill_enabled":    application.config.SoccerwayEnabled,
			"soccerway_fixtures_enabled":           application.config.SoccerwayFixturesInterval > 0,
			"soccerway_standings_enabled":          application.config.SoccerwayStandingsInterval > 0,
			"btfscores_enabled":                    application.config.BTFScoresEnabled,
		},
		"full_sync_schedule":     application.fullSyncScheduleView(time.Now()),
		"club_strength_schedule": application.clubStrengthScheduleView(time.Now()),
	}
	if coverage.Status != "" {
		body["coverage_status"], body["coverage_computed_at"] = coverage.Status, coverage.ComputedAt
	}
	if counter, ok := application.syncRunner.(syncOperationCounter); ok {
		counts, err := counter.RecentOperations(request.Context())
		if err != nil {
			application.writeSyncError(response, err)
			return
		}
		body["operations_24h"] = counts
	}
	var eligibilityPtr *syncEligibility
	if reader, ok := application.syncRunner.(syncEligibilityReader); ok {
		eligibility, err := reader.Eligibility(request.Context())
		if err != nil {
			application.writeSyncError(response, err)
			return
		}
		eligibilityPtr = &eligibility
		body["eligibility"] = eligibility
	}
	annotateSyncRuns(runs, eligibilityPtr, time.Now().UTC())
	body["runs"] = runs
	application.writeJSON(response, http.StatusOK, body)
}

func (application *App) getSyncRun(response http.ResponseWriter, request *http.Request) {
	run, err := application.syncRunner.Get(request.Context(), request.PathValue("run_id"))
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	var eligibilityPtr *syncEligibility
	if run.Status == string(SyncRunQueued) && isSoccerwaySync(run.Type) {
		if reader, ok := application.syncRunner.(syncEligibilityReader); ok {
			if eligibility, eligErr := reader.Eligibility(request.Context()); eligErr == nil {
				eligibilityPtr = &eligibility
			}
		}
	}
	annotateSyncRun(&run, eligibilityPtr, time.Now().UTC())
	application.writeJSON(response, http.StatusOK, run)
}

func (application *App) stopSyncRun(response http.ResponseWriter, request *http.Request) {
	run, err := application.syncRunner.Stop(request.Context(), request.PathValue("run_id"))
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, run)
}

func (application *App) retrySyncRun(response http.ResponseWriter, request *http.Request) {
	run, err := application.syncRunner.Retry(request.Context(), request.PathValue("run_id"))
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, run)
}

type syncInput struct {
	FullHistory  bool   `json:"full_history"`
	Date         string `json:"date"`
	FixtureID    string `json:"fixture_id"`
	FromDate     string `json:"from_date"`
	Season       string `json:"season"`
	Competition  string `json:"competition"`
	Country      string `json:"country"`
	Provider     string `json:"provider"`
	Refresh      bool   `json:"refresh"`
	Mode         string `json:"mode"`
	DetailsLimit int    `json:"details_limit"`
}

func readSyncInput(request *http.Request) (syncInput, error) {
	var input syncInput
	decoder := json.NewDecoder(http.MaxBytesReader(nil, request.Body, 64*1024))
	decoder.DisallowUnknownFields()
	if request.ContentLength != 0 {
		if err := decoder.Decode(&input); err != nil {
			return syncInput{}, errors.New("invalid JSON request")
		}
	}
	var trailing any
	if err := decoder.Decode(&trailing); err != io.EOF {
		return syncInput{}, errors.New("invalid JSON request")
	}
	return input, nil
}

func (input *syncInput) validate(syncType SyncType) error {
	if err := input.validateSoccerway(syncType); err != nil {
		return err
	}
	if _, err := validateSyncDateRange(input.Date, input.FromDate); err != nil {
		return err
	}
	if input.Refresh && syncType != SyncHistoryBackfill {
		return errors.New("refresh is only supported for historical backfill")
	}
	if err := input.validateFixtureID(syncType); err != nil {
		return err
	}
	if input.Provider != "" && !supportsHistoryProvider(syncType, input.Provider) {
		return errors.New("provider must be fotmob or pitchapi and is only supported for historical backfill")
	}
	if err := input.validateSoccerVital(syncType); err != nil {
		return err
	}
	return nil
}

func (input *syncInput) validateSoccerVital(syncType SyncType) error {
	if input.Mode != "" {
		if syncType != SyncSoccerVital {
			return errors.New("mode is only supported for SoccerVital sync")
		}
		if !slices.Contains([]string{"all", "fixtures", "results", "events", soccerVitalPostMatchMode}, input.Mode) {
			return errors.New("mode must be all, fixtures, results, events, or post_match")
		}
	}
	if input.DetailsLimit != 0 {
		if syncType != SyncSoccerVital && syncType != SyncSoccerVitalLive {
			return errors.New("details_limit is only supported for SoccerVital operations")
		}
		if input.DetailsLimit < 0 || input.DetailsLimit > 100 {
			return errors.New("details_limit must be between 0 and 100")
		}
	}
	return nil
}

func (input *syncInput) validateFixtureID(syncType SyncType) error {
	if input.FixtureID == "" {
		return nil
	}
	var fixture pgtype.UUID
	if syncType != SyncResultRecovery || fixture.Scan(input.FixtureID) != nil || !fixture.Valid {
		return errors.New("fixture_id must be a UUID and is only supported for result recovery")
	}
	input.FixtureID = fixture.String()
	return nil
}

func (input *syncInput) validateSoccerway(syncType SyncType) error {
	if input.FullHistory && syncType != SyncSoccerwayBackfill {
		return errors.New("full_history is only supported for Soccerway historical backfill")
	}
	if !isSoccerwaySync(syncType) {
		return nil
	}
	if input.Season != "" || input.Competition != "" || input.Country != "" {
		return errors.New("Soccerway operations accept a date range across competitions")
	}
	return validateSoccerwayScope(SyncRequest{Type: syncType, Date: input.Date,
		FromDate: input.FromDate, FullHistory: input.FullHistory, SoccerwayManual: true}, time.Now())
}

func supportsHistoryProvider(syncType SyncType, provider string) bool {
	return syncType == SyncHistoryBackfill && (provider == "fotmob" || provider == "pitchapi")
}

func (application *App) startSync(syncType SyncType) http.HandlerFunc {
	return func(response http.ResponseWriter, request *http.Request) {
		input, err := readSyncInput(request)
		if err == nil {
			err = input.validate(syncType)
		}
		if err != nil {
			application.publicError(response, http.StatusBadRequest, err.Error())
			return
		}
		run, err := application.syncRunner.Start(request.Context(), SyncRequest{
			Type: syncType, Date: input.Date, FixtureID: input.FixtureID, FromDate: input.FromDate,
			Season: input.Season, Competition: input.Competition, Country: input.Country,
			HistoryProvider: input.Provider, RefreshHistory: input.Refresh,
			FullHistory: input.FullHistory, SoccerwayManual: isSoccerwaySync(syncType),
			SoccerVitalMode: input.Mode, DetailsLimit: input.DetailsLimit,
		})
		if err != nil {
			application.writeSyncError(response, err)
			return
		}
		application.writeJSON(response, http.StatusAccepted, run)
	}
}

// settlementScope is the optional prediction-date range (from_date..date) and
// source of a manual settlement. Settlement uses the same evaluator either way.
type settlementScope struct {
	FromDate string `json:"from_date"`
	Date     string `json:"date"`
	Source   string `json:"source"`
}

func readSettlementScope(response http.ResponseWriter, request *http.Request) (settlementScope, error) {
	decoder := json.NewDecoder(http.MaxBytesReader(response, request.Body, 1024))
	var scope settlementScope
	decoder.DisallowUnknownFields()
	if request.ContentLength != 0 && decoder.Decode(&scope) != nil {
		return scope, errors.New("settlement accepts only from_date, date and source")
	}
	var trailing any
	if decoder.Decode(&trailing) != io.EOF {
		return scope, errors.New("invalid JSON request")
	}
	if _, err := validateSyncDateRange(scope.Date, scope.FromDate); err != nil {
		return scope, err
	}
	if scope.Source != "" && !externalSourceCode.MatchString(scope.Source) {
		return scope, errors.New("source must be an external source code")
	}
	return scope, nil
}

func (application *App) startExternalSettlement(response http.ResponseWriter, request *http.Request) {
	scope, err := readSettlementScope(response, request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncExternalSettlement, Initiator: adminInitiator(request),
		Date: scope.Date, FromDate: scope.FromDate, ExternalSource: scope.Source,
	})
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, run)
}

func (application *App) startExternalMatchRecovery(response http.ResponseWriter, request *http.Request) {
	scope, err := readSettlementScope(response, request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncExternalMatchRecovery, Initiator: adminInitiator(request),
		Date: scope.Date, FromDate: scope.FromDate, ExternalSource: scope.Source,
	})
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, run)
}

func adminInitiator(request *http.Request) string {
	if request.Header.Get("Origin") != "" {
		return "LOCAL_ADMIN_BROWSER"
	}
	return "ADMIN_CLI"
}

// unavailableSyncMessage tells an operator whether a pending migration, rather
// than a transient failure, keeps a sync type from starting.
func unavailableSyncMessage(err error) string {
	if errors.Is(err, errSyncSchemaPending) {
		return "this sync needs a database migration that is not applied; run make migrate"
	}
	return "data synchronization is unavailable"
}

func syncErrorResponse(err error) (int, string) {
	switch {
	case errors.Is(err, errSyncAlreadyRunning),
		errors.Is(err, errProviderNotPermitted),
		errors.Is(err, errSoccerwayBackfillManualOnly),
		errors.Is(err, errSyncRunNotActive),
		errors.Is(err, errSyncRunNotRetryable):
		return http.StatusConflict, err.Error()
	case errors.Is(err, errSoccerwayScope), errors.Is(err, errSyncDateRange):
		return http.StatusBadRequest, err.Error()
	case errors.Is(err, errSyncRunNotFound):
		return http.StatusNotFound, err.Error()
	case errors.Is(err, errProductUnavailable):
		return http.StatusServiceUnavailable, unavailableSyncMessage(err)
	default:
		return http.StatusInternalServerError, "data synchronization failed"
	}
}

func (application *App) writeSyncError(response http.ResponseWriter, err error) {
	if errors.Is(err, context.DeadlineExceeded) {
		application.publicError(response, http.StatusGatewayTimeout, "request timed out")
		return
	}
	var conflict syncConflictError
	if errors.Is(err, errSyncAlreadyRunning) && errors.As(err, &conflict) {
		application.writeJSON(response, http.StatusConflict, map[string]interface{}{
			"error": err.Error(), "active_run": conflict.ActiveRun,
		})
		return
	}
	status, message := syncErrorResponse(err)
	if status >= http.StatusInternalServerError && application.logger != nil {
		application.logger.Error("sync request failed", "error", err)
	}
	application.writeJSON(response, status, map[string]string{"error": message})
}
