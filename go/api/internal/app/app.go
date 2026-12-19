package app

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net"
	"net/http"
	"sync"
	"sync/atomic"
	"time"

	"football-forecasting/go/api/internal/odds"
	"football-forecasting/go/api/internal/sportybetdirect"
	"football-forecasting/go/api/internal/storage"
	"github.com/jackc/pgx/v5/pgxpool"
)

// App owns the operational HTTP surface and lifecycle.
type App struct {
	config             Config
	logger             *slog.Logger
	readiness          ReadinessChecker
	product            ProductStore
	syncRunner         SyncRunner
	handler            http.Handler
	storage            *storage.Manager
	storagePool        *pgxpool.Pool
	events             *eventHub
	eventPool          *pgxpool.Pool
	backupHub          *eventHub
	cache              *readCache
	oddsProvider       odds.Provider
	sportyBetClient    *sportybetdirect.Client
	oddsSyncMu         sync.RWMutex
	oddsSyncProgress   SportyBetDirectSyncProgress
	shutdown           chan struct{}
	shutdownOnce       sync.Once
	externalStreams    chan struct{}
	scoreRefreshMu     sync.Mutex
	scoreRefreshStarts map[string]time.Time
	scoreRefreshDay    string
	scoreRefreshTZ     string
	externalDismissals externalDismissalStore
	snapshotWriterMu   sync.Mutex
	snapshotWriter     *DecisionSnapshotWriter
	oddsCaptureMu      sync.Mutex
	oddsCaptureWriter  *OddsQuoteCaptureWriter
	backlogMu          sync.Mutex
	backlogRunning     atomic.Bool
	backlogHealth      backlogRemediationHealth
	now                func() time.Time
}

// New constructs the operational API without starting network listeners.
func New(config Config, logger *slog.Logger, readiness ReadinessChecker, stores ...ProductStore) *App {
	var product ProductStore = unavailableProductStore{}
	if len(stores) > 0 && stores[0] != nil {
		product = stores[0]
	}
	return NewWithSyncRunner(config, logger, readiness, product, unavailableSyncRunner{})
}

// NewWithSyncRunner constructs the API with an injected fixed-action synchronization runner.
func NewWithSyncRunner(
	config Config,
	logger *slog.Logger,
	readiness ReadinessChecker,
	product ProductStore,
	syncRunner SyncRunner,
) *App {
	config = config.servingDefaults()
	cache := newReadCache(config, logger)
	sbClient := sportybetdirect.NewClient(config.SportyBetDirectBaseURL, config.SportyBetDirectRegion)
	if config.SportyBetDirectMaxStaleness > 0 {
		sbClient.StaleThreshold = config.SportyBetDirectMaxStaleness
	}
	application := &App{
		config: config, logger: logger, readiness: readiness,
		product: product, syncRunner: syncRunner,
		cache:           cache,
		sportyBetClient: sbClient,
		oddsProvider:    odds.NewCachedProvider(sbClient, cache.client, config.RedisKeyPrefix, config.SportyBetDirectCacheTTL, config.SportyBetDirectMaxStaleness, logger),
		oddsSyncProgress: SportyBetDirectSyncProgress{
			Provider:  sportybetdirect.ProviderName,
			Lifecycle: odds.SyncLifecycleIdle,
			Stage:     "IDLE",
			Activity:  "Waiting for SPORTYBET_DIRECT_SYNC_ENABLED=true",
		},
		shutdown:        make(chan struct{}),
		externalStreams: make(chan struct{}, maxExternalSourceStreams),
		backupHub:       newEventHub(nil),
	}
	application.storage, application.storagePool = storageManagerFor(syncRunner, logger)
	if store, ok := product.(*PostgresProductStore); ok {
		store.aggregates = application.externalSourceAggregates
	}
	if store, ok := product.(*PostgresProductStore); ok && config.EventStreamsEnabled {
		application.eventPool = store.pool
		application.events = newEventHub(postgresEventLog{pool: store.pool})
		application.events.retention = config.EventRetention
		application.events.backups = application.backupHub
		if runner, ok := syncRunner.(*CommandSyncRunner); ok {
			application.events.providerControl = func() {
				go func() {
					checkCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
					defer cancel()
					runner.StopUnpermittedProviderRuns(checkCtx)
				}()
			}
		}
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /v1/events", application.productEvents(false))
	mux.HandleFunc("GET /v1/admin/events", application.productEvents(true))
	mux.HandleFunc("GET /healthz", application.health)
	mux.HandleFunc("GET /readyz", application.ready)
	mux.HandleFunc("GET /version", application.version)
	mux.HandleFunc("GET /v1/competitions", application.listCompetitions)
	mux.HandleFunc("GET /v1/fixtures", application.listFixtures)
	mux.HandleFunc("POST /v1/score-refresh", application.startScoreRefresh)
	mux.HandleFunc("GET /v1/score-refresh", application.findScoreRefresh)
	mux.HandleFunc("GET /v1/score-refresh/{run_id}", application.scoreRefreshStatus)
	mux.HandleFunc("POST /v1/high-probability-settlement", application.startHighProbabilitySettlement)
	mux.HandleFunc("GET /v1/high-probability-settlement", application.findHighProbabilitySettlement)
	mux.HandleFunc("GET /v1/high-probability-settlement/{run_id}", application.highProbabilitySettlementStatus)
	mux.HandleFunc("GET /v1/international-break", application.internationalBreak)
	mux.HandleFunc("GET /v1/fixtures/{fixture_id}/live", application.liveFixture)
	mux.HandleFunc("GET /v1/fixtures/{fixture_id}/context", application.fixtureContext)
	mux.HandleFunc("GET /v1/fixtures/{fixture_id}/forecasts", application.forecastHistory)
	mux.HandleFunc("GET /v1/fixtures/{fixture_id}/forecasts/{forecast_id}", application.forecast)
	mux.HandleFunc("GET /v1/fixtures/{fixture_id}/forecasts/{forecast_id}/interpretation", application.forecastInterpretation)
	mux.HandleFunc("GET /v1/fixtures/{fixture_id}/high-probability-markets", application.fixtureHighProbabilityMarkets)
	mux.HandleFunc("GET /v1/recommended", application.recommendedDay)
	mux.HandleFunc("POST /v1/recommended/evaluate", application.evaluateRecommendedDay)
	mux.HandleFunc("GET /v1/competitions/{competition_id}/market-reliability", application.marketReliability)
	mux.HandleFunc("GET /v1/competitions/{competition_id}/standings", application.standings)
	mux.HandleFunc("GET /v1/competitions/{competition_id}/performance", application.performance)
	mux.HandleFunc("GET /v1/competitions/{competition_id}/intelligence", application.competitionIntelligence)
	mux.HandleFunc("GET /v1/performance", application.listPerformance)
	mux.HandleFunc("GET /v1/performance/intelligence", application.leagueIntelligence)
	mux.HandleFunc("GET /v1/club-strength", application.clubStrengthRankings)
	mux.HandleFunc("GET /v1/league-strength", application.leagueStrengthRankings)
	mux.HandleFunc("GET /v1/external-predictions", application.externalPredictions)
	mux.HandleFunc("GET /v1/external-predictions/archive", application.externalPredictionArchive)
	mux.HandleFunc("GET /v1/external-predictions/overview", application.externalPredictionOverview)
	for _, sourceCode := range dedicatedExternalSources {
		mux.HandleFunc("GET /v1/external-predictions/"+sourceCode, application.externalPredictionProvider(sourceCode))
	}
	mux.HandleFunc("GET /v1/fixtures/{fixture_id}/external-predictions", application.fixtureExternalPredictions)
	mux.HandleFunc("GET /v1/external-prediction-sources", application.externalPredictionSources)
	mux.HandleFunc("GET /v1/admin/market-capabilities", application.marketCapabilities)
	mux.HandleFunc("GET /v1/admin/market-readiness/scopes", application.marketScopes)
	mux.HandleFunc("GET /v1/admin/odds/health", application.oddsHealth)
	mux.HandleFunc("GET /v1/admin/market-thresholds", application.marketThresholds)
	mux.HandleFunc("GET /v1/admin/market-thresholds/history", application.marketThresholdHistory)
	mux.HandleFunc("POST /v1/admin/market-thresholds/global", application.updateGlobalMarketThreshold)
	mux.HandleFunc("POST /v1/admin/market-thresholds/recommended-min-odds", application.updateRecommendedMinOdds)
	mux.HandleFunc("POST /v1/admin/market-thresholds/markets/{market_id}", application.setMarketThresholdOverride)
	mux.HandleFunc("POST /v1/admin/market-thresholds/markets/{market_id}/reset", application.resetMarketThresholdOverride)
	mux.HandleFunc("POST /v1/admin/market-thresholds/reset-all", application.bulkResetMarketThresholdOverrides)
	mux.HandleFunc("POST /v1/admin/market-thresholds/restore", application.restoreMarketThreshold)
	mux.HandleFunc("GET /v1/admin/operations/{domain}", application.operations)
	mux.HandleFunc("GET /v1/admin/resolution/{view}", application.resolutionRead)
	mux.HandleFunc("POST /v1/admin/resolution/preview", application.resolutionPreview)
	mux.HandleFunc("POST /v1/admin/resolution/apply", application.resolutionApply)
	mux.HandleFunc("POST /v1/admin/resolution/{operation}", application.resolutionBatch)
	mux.HandleFunc("GET /v1/admin/fixture-duplicates/search", application.duplicateSearch)
	mux.HandleFunc("GET /v1/admin/fixture-duplicates/submissions", application.duplicateSubmissions)
	mux.HandleFunc("POST /v1/admin/fixture-duplicates/preview", application.duplicateWrite("duplicate_preview", false))
	mux.HandleFunc("POST /v1/admin/fixture-duplicates/submit", application.duplicateWrite("duplicate_submit", true))
	mux.HandleFunc("POST /v1/admin/fixture-duplicates/reverse", application.duplicateWrite("duplicate_reverse", true))
	mux.HandleFunc("POST /v1/admin/duplicate-resolution", application.startDuplicateResolution)
	mux.HandleFunc("GET /v1/admin/duplicate-resolution/{run_id}", application.duplicateResolutionStatus)
	mux.HandleFunc("POST /v1/admin/fixture-date-correction", application.startFixtureDateCorrection)
	mux.HandleFunc("GET /v1/admin/fixture-date-correction/{run_id}", application.fixtureDateCorrectionStatus)
	mux.HandleFunc("GET /v1/admin/work", application.listWork)
	mux.HandleFunc("GET /v1/admin/work/{work_id}", application.getWork)
	mux.HandleFunc("POST /v1/admin/work/{work_id}/cancel", application.controlWork("cancel"))
	mux.HandleFunc("POST /v1/admin/work/{work_id}/retry", application.controlWork("retry"))
	mux.HandleFunc("GET /v1/admin/sync-runs", application.listSyncRuns)
	mux.HandleFunc("GET /v1/admin/sync-runs/history", application.syncRunHistory)
	mux.HandleFunc("GET /v1/admin/read-cache", application.readCacheStatus)
	mux.HandleFunc("GET /v1/admin/live-sync/providers", application.liveSyncProviders)
	mux.HandleFunc("GET /v1/admin/storage", application.storageView)
	mux.HandleFunc("POST /v1/admin/storage/reviews", application.startStorageReview)
	mux.HandleFunc("POST /v1/admin/storage/approvals", application.reviewStorageApproval)
	mux.HandleFunc("GET /v1/admin/storage/resources", application.storageResources)
	mux.HandleFunc("GET "+storageMeasurementStreamPath, application.storageMeasurementEvents)
	mux.HandleFunc("POST /v1/admin/storage/actions/preview", application.previewStorageAction)
	mux.HandleFunc("POST /v1/admin/storage/actions", application.executeStorageAction)
	mux.HandleFunc("GET /v1/admin/storage/operations", application.storageOperations)
	mux.HandleFunc("GET /v1/admin/storage/lifecycle", application.storageLifecycle)
	mux.HandleFunc("POST /v1/admin/storage/lifecycle/dry-run", application.storageLifecycleDryRun)
	mux.HandleFunc("GET /v1/admin/storage/maintenance", application.storageMaintenance)
	mux.HandleFunc("POST /v1/admin/storage/operations/{batch_id}/cancel", application.cancelStorageBatch)
	mux.HandleFunc("POST /v1/admin/storage/compare", application.compareStorageDatabases)
	mux.HandleFunc("POST /v1/admin/storage/dispositions", application.recordStorageDisposition)
	mux.HandleFunc("GET /v1/admin/backup", application.backup(application.backupOverview))
	mux.HandleFunc("POST /v1/admin/backup", application.backup(application.startBackup))
	mux.HandleFunc("POST /v1/admin/backup/preview", application.backup(application.previewBackup))
	mux.HandleFunc("GET "+backupStreamPath, application.backup(application.streamBackups))
	mux.HandleFunc("GET /v1/admin/backup/jobs", application.backup(application.listBackups))
	mux.HandleFunc("GET /v1/admin/backup/jobs/{job_id}", application.backup(application.showBackup))
	mux.HandleFunc("GET /v1/admin/backup/jobs/{job_id}/log", application.backup(application.showBackupLog))
	mux.HandleFunc("POST /v1/admin/backup/jobs/{job_id}/{action}", application.backup(application.changeBackupJob))
	mux.HandleFunc("POST /v1/admin/backup/jobs/{job_id}/protection", application.backup(application.changeBackupProtection))
	mux.HandleFunc("POST /v1/admin/backup/destination/check", application.backup(application.testBackupDestination))
	mux.HandleFunc("POST /v1/admin/backup/schedule", application.backup(application.changeBackupSchedule))
	mux.HandleFunc("POST /v1/admin/backup/retention/preview", application.backup(application.previewBackupRetention))
	mux.HandleFunc("POST /v1/admin/backup/retention", application.backup(application.changeBackupRetention))
	mux.HandleFunc("GET /v1/admin/releases", application.releases)
	mux.HandleFunc("GET "+releaseStreamPath, application.releaseEvents)
	mux.HandleFunc("POST /v1/admin/releases/deployment-pause", application.setDeploymentPause)
	mux.HandleFunc("POST /v1/admin/releases/retry", application.retryRelease)
	mux.HandleFunc("POST /v1/admin/releases/exemptions", application.exemptRelease)
	mux.HandleFunc("POST /v1/admin/releases/operations/retry", application.retryReleaseOperation)
	mux.HandleFunc("POST /v1/admin/releases/operations/resume-review", application.approveReleaseOperationResume)
	mux.HandleFunc("POST /v1/admin/releases/operations/pause", application.pauseReleaseOperation)
	mux.HandleFunc("POST /v1/admin/releases/build-cache/prune", application.pruneBuildCaches)
	mux.HandleFunc("GET /v1/admin/sync-runs/{run_id}", application.getSyncRun)
	mux.HandleFunc("POST /v1/admin/sync-runs/{run_id}/stop", application.stopSyncRun)
	mux.HandleFunc("POST /v1/admin/sync-runs/{run_id}/retry", application.retrySyncRun)
	mux.HandleFunc("POST /v1/admin/sync-runs/{run_id}/steps/{step}/retry", application.retryFullSyncStep)
	mux.HandleFunc("POST /v1/admin/sync/mvp", application.startSync(SyncMVP))
	mux.HandleFunc("POST /v1/admin/sync/openfootball", application.startSync(SyncOpenFootball))
	mux.HandleFunc("POST /v1/admin/sync/football-data-uk", application.startSync(SyncFootballDataUK))
	mux.HandleFunc("POST /v1/admin/sync/history", application.startSync(SyncHistoryBackfill))
	mux.HandleFunc("POST /v1/admin/sync/result-recovery", application.startSync(SyncResultRecovery))
	mux.HandleFunc("POST /v1/admin/sync/forecast-refresh", application.startSync(SyncForecastRefresh))
	mux.HandleFunc("POST /v1/admin/sync/rivalry-maintenance", application.startSync(SyncRivalryMaintenance))
	mux.HandleFunc("GET /v1/admin/official-sources", application.officialSources)
	mux.HandleFunc("GET /v1/admin/official-sources/competitions", application.officialCompetitions)
	mux.HandleFunc("POST /v1/admin/official-sources/proposals", application.officialSourceProposal)
	mux.HandleFunc("POST /v1/admin/official-sources/discovery", application.officialSourceDiscovery)
	mux.HandleFunc("GET /v1/admin/official-sources/{publisher}/{scope}", application.officialSourceDetail)
	mux.HandleFunc("POST /v1/admin/official-sources/{publisher}/{scope}/actions", application.officialSourceAction)
	mux.HandleFunc("POST /v1/admin/official-sources/{publisher}/{scope}/edit", application.officialSourceEdit)
	mux.HandleFunc("GET /v1/admin/rivalries", application.listRivalries)
	mux.HandleFunc("GET /v1/admin/rivalry-overview", application.rivalryOverview)
	mux.HandleFunc("GET /v1/admin/rivalry-links", application.rivalryLinkQueue)
	mux.HandleFunc("POST /v1/admin/rivalries/bulk", application.rivalryBulkAction)
	mux.HandleFunc("GET /v1/admin/rivalries/{rivalry_id}", application.rivalryDetail)
	mux.HandleFunc("POST /v1/admin/rivalries/{rivalry_id}/actions", application.rivalryAction)
	mux.HandleFunc("POST /v1/admin/rivalry-bindings", application.rivalryBindingAction)
	mux.HandleFunc("GET /v1/admin/external-sources", application.externalPredictionSources)
	mux.HandleFunc("GET /v1/admin/external-sources/registry", application.externalSourceRegistry)
	mux.HandleFunc("GET /v1/admin/external-sources/performance", application.externalSourcePerformance)
	mux.HandleFunc("GET /v1/admin/external-sources/market-coverage", application.externalMarketCoverage)
	mux.HandleFunc("POST /v1/admin/external-sources/market-rectification", application.rectifyExternalMarketAlias)
	mux.HandleFunc("GET /v1/admin/external-sources/activity", application.externalCollectionActivity)
	mux.HandleFunc("GET /v1/admin/external-sources/{code}/management", application.externalSourceDetails)
	mux.HandleFunc("GET /v1/admin/external-sources/runs/{run_id}/events", application.externalSourceRunEvents)
	mux.HandleFunc("POST /v1/admin/external-sources/runs/{run_id}/{action}", application.controlExternalSourceRun)
	mux.HandleFunc("POST /v1/admin/external-sources/actions", application.externalSourceAction)
	mux.HandleFunc("POST /v1/admin/external-sources/predictz/import-html", application.importPredictZHTML)
	mux.HandleFunc("POST /v1/admin/external-predictions/{prediction_id}/dismiss", application.dismissExternalPredictionForDay)
	mux.HandleFunc("POST /v1/admin/external-predictions/{prediction_id}/restore", application.restoreExternalPredictionForDay)
	mux.HandleFunc("GET /v1/admin/external-predictions/dismissed", application.listDismissedExternalPredictions)
	mux.HandleFunc("POST /v1/admin/external-sources/retry-failed", application.retryFailedExternalSources)
	mux.HandleFunc("POST /v1/admin/owner-session", application.startOwnerSession)
	mux.HandleFunc("GET /v1/admin/owner-session", application.checkOwnerSession)
	mux.HandleFunc("POST /v1/admin/owner-confirmations", application.recordOwnerConfirmation)
	mux.HandleFunc("POST /v1/admin/external-sources/{code}/actions", application.externalSourceAction)
	mux.HandleFunc("POST /v1/admin/sync/external-predictions", application.startSync(SyncExternalPredictions))
	mux.HandleFunc("POST /v1/admin/sync/settle-external-predictions", application.startExternalSettlement)
	mux.HandleFunc("POST /v1/admin/sync/recover-external-fixture-reviews", application.startExternalMatchRecovery)
	mux.HandleFunc("GET /v1/admin/external-settlement/preview", application.externalSettlementPreview)
	mux.HandleFunc("POST /v1/admin/sync/fotmob", application.startSync(SyncFotMob))
	mux.HandleFunc("POST /v1/admin/sync/pitchapi", application.startSync(SyncPitchAPI))
	mux.HandleFunc("POST /v1/admin/sync/soccerway-live", application.startSync(SyncSoccerwayLive))
	mux.HandleFunc("POST /v1/admin/sync/soccerway-backfill", application.startSync(SyncSoccerwayBackfill))
	mux.HandleFunc("POST /v1/admin/sync/soccerway-fixtures", application.startSync(SyncSoccerwayFixtures))
	mux.HandleFunc("POST /v1/admin/sync/soccerway-standings", application.startSync(SyncSoccerwayStandings))
	mux.HandleFunc("POST /v1/admin/sync/soccervital", application.startSync(SyncSoccerVital))
	mux.HandleFunc("POST /v1/admin/sync/soccervital-live", application.startSync(SyncSoccerVitalLive))
	mux.HandleFunc("POST /v1/admin/sync/btfscores", application.startSync(SyncBTFScores))
	mux.HandleFunc("POST /v1/admin/sync/btfscores-live", application.startSync(SyncBTFScoresLive))
	mux.HandleFunc("POST /v1/admin/sync/club-strength", application.startSync(SyncClubStrength))
	mux.HandleFunc("POST /v1/admin/sync/opta-power-rankings", application.startSync(SyncOptaPowerRankings))
	mux.HandleFunc("GET /v1/admin/provider-coverage", application.getProviderCoverage)
	mux.Handle("GET /v1/admin/providers", application.adminAccess(http.HandlerFunc(application.getAdminProviders)))
	mux.Handle("GET /v1/admin/providers/{code}", application.adminAccess(http.HandlerFunc(application.getAdminProviderDetail)))
	mux.Handle("GET /v1/admin/providers/{code}/metrics", application.adminAccess(http.HandlerFunc(application.getAdminProviderMetrics)))
	mux.Handle("GET /v1/admin/providers/{code}/findings", application.adminAccess(http.HandlerFunc(application.getAdminProviderFindings)))
	mux.Handle("GET /v1/admin/providers/{code}/history", application.adminAccess(http.HandlerFunc(application.getAdminProviderHistory)))
	mux.Handle("GET /v1/admin/providers/{code}/reinstatement", application.adminAccess(http.HandlerFunc(application.getAdminProviderReinstatement)))
	mux.Handle("GET /v1/admin/provider-conflicts", application.adminAccess(http.HandlerFunc(application.getAdminProviderConflicts)))
	mux.Handle("GET /v1/admin/provider-incidents", application.adminAccess(http.HandlerFunc(application.getAdminProviderIncidents)))
	mux.Handle("GET /v1/admin/provider-incidents/{id}", application.adminAccess(http.HandlerFunc(application.getAdminProviderIncidentDetail)))
	mux.Handle("GET /v1/admin/provider-incidents/{id}/impact", application.adminAccess(http.HandlerFunc(application.getAdminProviderIncidentImpact)))
	mux.Handle("GET /v1/admin/provider-remediation", application.adminAccess(http.HandlerFunc(application.getAdminProviderRemediation)))
	mux.Handle("GET /v1/admin/provider-integrity/alerts", application.adminAccess(http.HandlerFunc(application.getAdminProviderIntegrityAlerts)))
	mux.Handle("POST /v1/admin/providers/{code}/actions/preview", application.adminAccess(http.HandlerFunc(application.previewAdminProviderAction)))
	mux.Handle("POST /v1/admin/providers/{code}/actions", application.adminAccess(http.HandlerFunc(application.applyAdminProviderAction)))
	mux.Handle("POST /v1/admin/provider-incidents/{id}/actions", application.adminAccess(http.HandlerFunc(application.applyAdminIncidentAction)))
	mux.HandleFunc("POST /v1/admin/sync/coverage-audit", application.startSync(SyncProviderCoverageAudit))
	mux.HandleFunc("POST /v1/admin/sync/repair-coverage-gaps", application.startSync(SyncCoverageGapRepair))
	mux.HandleFunc("POST /v1/admin/sync/retry-recoverable-mappings", application.startSync(SyncRetryRecoverableMappings))
	mux.HandleFunc("POST /v1/admin/sync/all", application.startSync(SyncAllData))
	// CORS wraps the deadline so a timed-out response stays readable by the browser;
	// otherwise the timeout body lacks CORS headers and fetch reports "Failed to fetch".
	application.handler = application.cors(application.requestDeadline(application.adminAccess(mux)))
	return application
}

// Handler exposes the HTTP contract for tests and servers.
func (application *App) Handler() http.Handler {
	return application.handler
}

// Run serves until the context is cancelled, then performs bounded graceful shutdown.
func (application *App) Run(ctx context.Context) error {
	server := application.httpServer()
	var listenConfig net.ListenConfig
	listener, err := listenConfig.Listen(ctx, "tcp", server.Addr)
	if err != nil {
		return err
	}
	defer listener.Close()
	defer application.closeResources()
	if _, port, _ := net.SplitHostPort(server.Addr); port == "0" {
		application.config.Address = listener.Addr().String()
	}

	liveWake, resultWake := application.startLiveRecoveryWatch(ctx)
	application.startSyncSchedules(ctx, liveWake, resultWake)
	application.startReadModelSchedules(ctx)
	go application.runSyncRunReaper(ctx)
	go application.resumeInterruptedRuns(ctx)
	application.recoverStorage(ctx)
	go application.runStorageSchedule(ctx)
	go application.runBackupReconciler(ctx)
	server.RegisterOnShutdown(application.closeShutdown)
	if application.events != nil {
		go application.events.listen(ctx, application.eventPool, application.logger)
		// Open streams never go idle; end them so Shutdown can finish.
		server.RegisterOnShutdown(application.events.close)
	}
	go application.keepAdminReadsWarm(ctx)
	go application.keepFixtureDaysWarm(ctx)
	stopRecovery := application.startResolutionRecovery(ctx)
	defer stopRecovery()
	stopBacklog := application.startBacklogRemediation(ctx)
	defer stopBacklog()

	return application.serve(ctx, server, listener)
}

// startSyncSchedules starts each provider and recovery schedule the configuration turns on.
func (application *App) startSyncSchedules(ctx context.Context, liveWake, resultWake <-chan struct{}) {
	if application.config.OperationalSyncInterval > 0 {
		go application.runOperationalSyncSchedule(ctx, liveWake)
	}
	// The daily Full Sync runs every provider once, API-Football first. The schedules
	// below keep their own cadence: each provider's lane and Full Sync's lane gate let
	// neither read the same listing twice at once.
	if application.config.FullSyncScheduleEnabled {
		go application.runFullSyncSchedule(ctx)
	}
	if application.config.ClubStrengthScheduleEnabled {
		go application.runClubStrengthSchedule(ctx)
	}
	if application.config.OptaPowerRankingsScheduleEnabled {
		go application.runOptaPowerRankingsSchedule(ctx)
	}
	if application.config.HistorySyncEnabled {
		go application.runHistorySyncSchedule(ctx)
	}
	if application.config.ResultRecoveryInterval > 0 {
		go application.runResultRecoverySchedule(ctx, resultWake)
		go application.runDuplicateResolutionSchedule(ctx)
	}
	if application.config.RivalryMaintenanceInterval > 0 {
		go application.runRivalryMaintenanceSchedule(ctx)
	}
	if application.config.StatisticsRecoveryInterval > 0 {
		go application.runStatisticsRecoverySchedule(ctx)
	}
	application.startSoccerwaySchedule(ctx)
	if application.config.SoccerwayFixturesInterval > 0 {
		go application.runSoccerwayFixtureSchedule(ctx)
	}
	if application.config.SoccerwayStandingsInterval > 0 {
		go application.runSoccerwayStandingsSchedule(ctx)
	}
	if application.config.SoccerVitalEnabled && application.config.SoccerVitalSyncInterval > 0 {
		go application.runSoccerVitalSyncSchedule(ctx)
	}
	if application.config.SoccerVitalLiveEnabled {
		go application.runSoccerVitalPostMatchSchedule(ctx)
	}
	if application.config.SportyBetDirectSyncEnabled && application.config.SportyBetDirectPreMatchInterval > 0 {
		go application.runSportyBetDirectSyncSchedule(ctx)
	}
	if application.config.RecommendedOddsRefreshInterval > 0 {
		go application.runRecommendedOddsLifecycleSchedule(ctx)
	}
}

func (application *App) serve(ctx context.Context, server *http.Server, listener net.Listener) error {
	errorsChannel := make(chan error, 1)
	go func() {
		application.logger.Info("api listening", "address", listener.Addr().String())
		errorsChannel <- server.Serve(listener)
	}()

	select {
	case err := <-errorsChannel:
		if errors.Is(err, http.ErrServerClosed) {
			return nil
		}
		return err
	case <-ctx.Done():
		shutdownContext, cancel := context.WithTimeout(context.Background(), application.config.ShutdownTimeout)
		defer cancel()
		if runner, ok := application.syncRunner.(syncRunnerShutdown); ok {
			runner.Shutdown(shutdownContext)
		}
		return server.Shutdown(shutdownContext)
	}
}

func (application *App) shutdownChannel() <-chan struct{} {
	if application == nil {
		return nil
	}
	return application.shutdown
}

func (application *App) closeShutdown() {
	application.shutdownOnce.Do(func() {
		if application.shutdown != nil {
			close(application.shutdown)
		}
	})
}

func (application *App) closeResources() {
	application.closeShutdown()
	application.flushSnapshotWriter()
	application.flushOddsCaptureWriter()
	if application.storagePool != nil {
		application.storagePool.Close()
	}
	application.cache.Close()
}

func operationalProviderTypes(config Config) []SyncType {
	var types []SyncType
	if config.SoccerwayLiveEnabled {
		types = append(types, SyncSoccerwayLive)
	}
	if config.FotMobEnabled {
		types = append(types, SyncFotMob)
	}
	if config.PitchAPIEnabled {
		types = append(types, SyncPitchAPI)
	}
	if config.SoccerVitalLiveEnabled {
		types = append(types, SyncSoccerVitalLive)
	}
	if config.BTFScoresEnabled {
		types = append(types, SyncBTFScoresLive)
	}
	return types
}

func (application *App) runOperationalSyncSchedule(ctx context.Context, wake <-chan struct{}) {
	ticker := time.NewTicker(application.config.OperationalSyncInterval)
	defer ticker.Stop()
	types := operationalProviderTypes(application.config)
	if _, hasRegistry := application.syncRunner.(*CommandSyncRunner); len(types) == 0 && !hasRegistry {
		return
	}
	regular := true
	for ctx.Err() == nil {
		for _, syncType := range types {
			application.enqueueOperationalProvider(ctx, syncType)
		}
		if regular {
			application.enqueueExternalSourceSchedule(ctx)
			application.enqueueOfficialSourceSchedule(ctx)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			regular = true
		case <-wake:
			regular = false
		}
	}
}

func (application *App) enqueueOperationalProvider(ctx context.Context, syncType SyncType) {
	if runner, ok := application.syncRunner.(*CommandSyncRunner); ok && syncType != SyncSoccerwayLive {
		until, err := providerAccessCoolingUntil(ctx, runner.pool, syncType, time.Now())
		if err == nil && !until.IsZero() {
			return // the provider refused access; Data Sync shows the failed runs
		}
		if err != nil && ctx.Err() == nil {
			application.logger.Warn("provider access cooldown check failed", "sync_type", syncType, "error", err)
		}
	}
	_, err := application.syncRunner.Start(ctx, scheduledOperationalSyncRequest(syncType, time.Now()))
	if err != nil && !routineStartRefusal(err) {
		application.logger.Warn("scheduled provider sync failed to start", "sync_type", syncType, "error", err)
	}
}

// operationalSyncLookaheadDays is how many Lagos days after today a scheduled
// FotMob or PitchAPI sync fetches, so tomorrow's fixtures are available today.
const operationalSyncLookaheadDays = 1

// scheduledOperationalSyncRequest covers yesterday (late results) through the
// lookahead day (upcoming fixtures) in the Africa/Lagos product day.
func scheduledOperationalSyncRequest(syncType SyncType, now time.Time) SyncRequest {
	if syncType == SyncSoccerwayLive || syncType == SyncSoccerVitalLive || syncType == SyncBTFScoresLive {
		return SyncRequest{Type: syncType}
	}
	lagosNow := now.In(time.FixedZone("Africa/Lagos", 60*60))
	return SyncRequest{
		Type:     syncType,
		Date:     lagosNow.AddDate(0, 0, operationalSyncLookaheadDays).Format("2006-01-02"),
		FromDate: lagosNow.AddDate(0, 0, -1).Format("2006-01-02"),
	}
}

func (application *App) runHistorySyncSchedule(ctx context.Context) {
	if !application.config.HistorySyncEnabled ||
		(!application.config.PitchAPIEnabled && !application.config.FotMobEnabled) {
		return
	}
	ticker := time.NewTicker(application.config.HistorySyncInterval)
	defer ticker.Stop()
	for {
		_, err := application.syncRunner.Start(ctx, SyncRequest{
			Type: SyncHistoryBackfill, ScheduledHistory: true,
		})
		if err != nil && !errors.Is(err, errSyncAlreadyRunning) {
			application.logger.Warn("scheduled history failed to start", "error", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// resultRecoveryRetryDelay spaces retries of a scheduled recovery whose start
// found the bulk lane busy.
var resultRecoveryRetryDelay = time.Minute

// runResultRecoverySchedule starts recovery at startup, on interval ticks and
// on a catch-up signal. The result recovery lane can be held by a running
// recovery job or by protected storage work. A busy lane is retried on the
// existing timer, and wake signals coalesce.
func (application *App) runResultRecoverySchedule(ctx context.Context, wake <-chan struct{}) {
	var runnerWake <-chan struct{}
	if waker, ok := application.syncRunner.(interface{ ResultRecoveryWake() <-chan struct{} }); ok {
		runnerWake = waker.ResultRecoveryWake()
	}
	ticker := time.NewTicker(application.config.ResultRecoveryInterval)
	defer ticker.Stop()
	for ctx.Err() == nil {
		var retry <-chan time.Time
		_, err := application.syncRunner.Start(ctx, SyncRequest{Type: SyncResultRecovery})
		switch {
		case errors.Is(err, errSyncAlreadyRunning):
			retry = time.After(resultRecoveryRetryDelay)
		case err != nil && ctx.Err() == nil:
			application.logger.Warn("scheduled result recovery failed to start", "error", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		case <-retry:
		case <-wake:
		case <-runnerWake:
		}
	}
}

func (application *App) runSoccerVitalSyncSchedule(ctx context.Context) {
	ticker := time.NewTicker(application.config.SoccerVitalSyncInterval)
	defer ticker.Stop()
	for {
		_, err := application.syncRunner.Start(ctx, SyncRequest{
			Type:            SyncSoccerVital,
			Initiator:       "scheduled-soccervital",
			SoccerVitalMode: "all",
			DetailsLimit:    application.config.SoccerVitalDetailsLimit,
		})
		var conflict syncConflictError
		if err != nil && !errors.Is(err, errSyncAlreadyRunning) && !errors.As(err, &conflict) &&
			!routineStartRefusal(err) && ctx.Err() == nil {
			application.logger.Warn("scheduled SoccerVital sync failed to start", "error", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (application *App) startSoccerwaySchedule(ctx context.Context) {
	if _, durable := application.syncRunner.(*CommandSyncRunner); durable {
		go application.runSoccerwayBackfillSchedule(ctx)
	}
}

// runSoccerwayBackfillSchedule cancels any legacy automatic backfills at startup,
// dispatches durable manual Soccerway requests immediately on wake or tick, and
// drives scheduled SOCCERWAY_LIVE handoffs. Automatic historical backfill is
// permanently disabled (manual-only policy).
func (application *App) runSoccerwayBackfillSchedule(ctx context.Context) {
	runner, durable := application.syncRunner.(*CommandSyncRunner)
	if !durable {
		return
	}
	application.cancelLegacySoccerwayBackfills(ctx, runner)
	liveHandoff := application.soccerwayLiveHandoff(runner, durable)
	dispatch := time.NewTicker(2 * time.Second)
	defer dispatch.Stop()
	for {
		application.dispatchSoccerway(ctx, runner)
		select {
		case <-ctx.Done():
			return
		case <-runner.soccerwayDispatchWake:
		case <-dispatch.C:
		case <-liveHandoff:
			application.enqueueOperationalProvider(ctx, SyncSoccerwayLive)
		}
	}
}

func (application *App) cancelLegacySoccerwayBackfills(ctx context.Context, runner *CommandSyncRunner) {
	cancelled, err := runner.cancelAutomaticSoccerwayBackfills(ctx)
	if err != nil && !errors.Is(err, errSyncSchemaPending) && ctx.Err() == nil {
		application.logger.Warn("cancel legacy automatic Soccerway backfills", "error", err)
		return
	}
	if cancelled > 0 {
		application.logger.Info("cancelled automatic Soccerway historical backfills under manual-only policy", "count", cancelled)
	}
}

// soccerwayLiveHandoff signals scheduled live turns; nil (never ready) when live sync is off.
func (application *App) soccerwayLiveHandoff(runner *CommandSyncRunner, durable bool) <-chan struct{} {
	if durable && application.config.SoccerwayLiveEnabled && application.config.OperationalSyncInterval > 0 {
		return runner.soccerwayLiveHandoff
	}
	return nil
}

func (application *App) dispatchSoccerway(ctx context.Context, runner *CommandSyncRunner) {
	for _, kind := range []SyncType{SyncSoccerwayLive, SyncSoccerwayBackfill} {
		if err := runner.dispatchSoccerwayManual(ctx, kind); err != nil &&
			!errors.Is(err, errSyncSchemaPending) && ctx.Err() == nil {
			application.logger.Warn("dispatch manual Soccerway sync", "sync_type", kind, "error", err)
		}
	}
}

// runRivalryMaintenanceSchedule imports the registry, refreshes team bindings
// and, weekly, discovers candidates. A busy RIVALRIES lane waits for the next tick.
func (application *App) runRivalryMaintenanceSchedule(ctx context.Context) {
	ticker := time.NewTicker(application.config.RivalryMaintenanceInterval)
	defer ticker.Stop()
	for {
		_, err := application.syncRunner.Start(ctx, SyncRequest{Type: SyncRivalryMaintenance})
		if err != nil && !errors.Is(err, errSyncAlreadyRunning) && ctx.Err() == nil {
			application.logger.Warn("scheduled rivalry maintenance failed to start", "error", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// runStatisticsRecoverySchedule runs one bounded R09_STATS recovery step per tick on
// the STATISTICS lane; a busy lane waits for the next tick, and no other lane waits for it.
func (application *App) runStatisticsRecoverySchedule(ctx context.Context) {
	ticker := time.NewTicker(application.config.StatisticsRecoveryInterval)
	defer ticker.Stop()
	for {
		_, err := application.syncRunner.Start(ctx, SyncRequest{Type: SyncStatisticsRecovery})
		if err != nil && !errors.Is(err, errSyncAlreadyRunning) && ctx.Err() == nil {
			application.logger.Warn("scheduled statistics recovery failed to start", "error", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (application *App) runForecastRefreshSchedule(ctx context.Context) {
	runner := application.syncRunner.(pendingForecastRefreshRunner)
	ticker := time.NewTicker(time.Minute)
	defer ticker.Stop()
	for {
		pending, err := runner.PendingForecastRefresh(ctx)
		if err != nil {
			if ctx.Err() == nil {
				application.logger.Warn("check pending forecast refresh", "error", err)
			}
		} else if pending {
			_, err = application.syncRunner.Start(ctx, SyncRequest{
				Type: SyncForecastRefresh, PendingOnly: true,
			})
			if err != nil && !errors.Is(err, errSyncAlreadyRunning) {
				application.logger.Warn("scheduled forecast refresh failed to start", "error", err)
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (application *App) startReadModelSchedules(ctx context.Context) {
	if _, ok := application.syncRunner.(pendingForecastRefreshRunner); ok {
		go application.runForecastRefreshSchedule(ctx)
	}
	if _, ok := application.syncRunner.(pendingPublicReportsRunner); ok {
		go application.runPublicReportSchedule(ctx)
	}
	if runner, ok := application.syncRunner.(pendingExternalSettlementRunner); ok {
		var wake <-chan struct{}
		if application.events != nil {
			wake = application.events.settlementWake
		}
		go application.runPendingSyncSchedule(ctx, SyncExternalSettlement, runner.PendingExternalSettlement, wake)
	}
	if runner, ok := application.syncRunner.(pendingHighProbabilitySettlementRunner); ok {
		var wake <-chan struct{}
		if application.events != nil {
			wake = application.events.highProbSettlementWake
		}
		go application.runPendingSyncSchedule(ctx, SyncHighProbabilitySettlement, runner.PendingHighProbabilitySettlement, wake)
	}
}

func (application *App) runPublicReportSchedule(ctx context.Context) {
	runner := application.syncRunner.(pendingPublicReportsRunner)
	application.runPendingSyncSchedule(ctx, SyncPublicReports, runner.PendingPublicReports, nil)
}

func (application *App) runPendingSyncSchedule(ctx context.Context, kind SyncType, check func(context.Context) (bool, error), wake <-chan struct{}) {
	ticker := time.NewTicker(time.Minute)
	defer ticker.Stop()
	for ctx.Err() == nil {
		application.startPendingSync(ctx, kind, check)

		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		case <-wake:
		}
	}
}

func (application *App) startPendingSync(ctx context.Context, kind SyncType, check func(context.Context) (bool, error)) {
	pending, err := check(ctx)
	if err != nil {
		if ctx.Err() == nil {
			application.logger.Warn("check pending sync work", "type", kind, "error", err)
		}
		return
	}
	if !pending {
		return
	}
	request := SyncRequest{Type: kind, PendingOnly: kind == SyncExternalSettlement || kind == SyncHighProbabilitySettlement}
	if _, err = application.syncRunner.Start(ctx, request); err != nil && !errors.Is(err, errSyncAlreadyRunning) {
		application.logger.Warn("scheduled sync failed to start", "type", kind, "error", err)
	}
}

func (application *App) health(response http.ResponseWriter, _ *http.Request) {
	application.writeJSON(response, http.StatusOK, map[string]string{"status": "ok"})
}

func (application *App) ready(response http.ResponseWriter, request *http.Request) {
	if err := application.readiness.Ready(request.Context()); err != nil {
		application.logger.Warn("readiness failed", "error", err)
		application.writeJSON(response, http.StatusServiceUnavailable, map[string]string{"status": "unavailable"})
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]string{"status": "ready"})
}

// Set by the repository build, never inferred from a mutable runtime checkout.
var buildCommitSHA = "unknown"
var buildDependencyLockSHA256 = "unknown"
var buildWorktreeState = "unknown"
var buildTime = "unknown"

func (application *App) version(response http.ResponseWriter, _ *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	commitSHA := application.config.CodeCommitSHA
	if commitSHA == "" {
		commitSHA = buildCommitSHA
	}
	application.writeJSON(response, http.StatusOK, map[string]string{
		"version": application.config.Version, "code_commit_sha": commitSHA,
		"dependency_lock_sha256": buildDependencyLockSHA256, "worktree_state": buildWorktreeState,
		"deployed_at": application.config.DeployedAt, "built_at": buildTime,
		"release_id": application.config.ReleaseID, "migration_version": application.config.MigrationVersion,
	})
}

func (application *App) writeJSON(response http.ResponseWriter, status int, value any) {
	response.Header().Set("Content-Type", "application/json")
	response.WriteHeader(status)
	if err := json.NewEncoder(response).Encode(value); err != nil && !errors.Is(err, context.Canceled) {
		application.logger.Error("write JSON response", "error", err)
	}
}

func (application *App) cors(next http.Handler) http.Handler {
	return http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		if request.Header.Get("Origin") == application.config.AllowedOrigin {
			response.Header().Set("Access-Control-Allow-Origin", application.config.AllowedOrigin)
			response.Header().Set("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
			response.Header().Set("Access-Control-Allow-Headers", "Accept, Content-Type, Authorization")
			response.Header().Set("Vary", "Origin")
		}
		if request.Method == http.MethodOptions {
			response.WriteHeader(http.StatusNoContent)
			return
		}
		next.ServeHTTP(response, request)
	})
}
