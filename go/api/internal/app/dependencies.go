package app

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// ReadinessChecker reports whether required runtime dependencies are usable.
type ReadinessChecker interface{ Ready(context.Context) error }

const operationalProviderSyncMigration int64 = 202610210100

// DependencyReadiness probes the same PostgreSQL pool used by serving, its
// migrated schema, and the Redis protocol required by the local service contract.
type DependencyReadiness struct {
	pool         *pgxpool.Pool
	redisAddress string
	timeout      time.Duration
}

func NewDependencyReadiness(config Config, pool *pgxpool.Pool) DependencyReadiness {
	return DependencyReadiness{pool: pool, redisAddress: config.RedisAddress, timeout: config.DependencyTimeout}
}

func requireOperationalProviderSyncSchema(ctx context.Context, pool *pgxpool.Pool) error {
	var ready bool
	err := pool.QueryRow(ctx, `SELECT
   to_regprocedure('football.reconcile_unknown_season_fixtures()') IS NOT NULL
   AND EXISTS (SELECT 1 FROM (SELECT DISTINCT ON (version_id) version_id,is_applied
               FROM public.goose_db_version ORDER BY version_id,id DESC) migration
               WHERE version_id=$1 AND is_applied)`, operationalProviderSyncMigration).Scan(&ready)
	if err != nil {
		return fmt.Errorf("operational provider sync schema unavailable: %w", err)
	}
	if !ready {
		return errors.New("operational provider sync migration 202610210100 required; run make migrate")
	}
	return nil
}

const (
	soccerwaySyncMigration        int64 = 20261123022000
	statisticsRecoveryMigration   int64 = 20261129072913
	providerIntegrityMigration    int64 = 20261205053409
	soccerwayFixturesMigration    int64 = 20261207043244
	providerCoverageSyncMigration int64 = 20261210150000
	soccerVitalSyncMigration      int64 = 20261211040000
	backupJobsMigration           int64 = 20261212115817
)

func gooseMigrationAppliedProbe(versionID int64) string {
	return fmt.Sprintf(
		`SELECT EXISTS (SELECT 1 FROM (SELECT DISTINCT ON (version_id) version_id, is_applied FROM public.goose_db_version ORDER BY version_id, id DESC) migration WHERE version_id=%d AND is_applied)`,
		versionID,
	)
}

// soccerwaySyncProbe: migration 20261123022000 admits the Soccerway sync types.
var soccerwaySyncProbe = gooseMigrationAppliedProbe(soccerwaySyncMigration)

func requireSoccerwayQueueSchema(ctx context.Context, pool *pgxpool.Pool) error {
	var ready bool
	err := pool.QueryRow(ctx, `SELECT to_regclass('football.product_sync_runs_soccerway_waiting') IS NOT NULL`).Scan(&ready)
	if err == nil && !ready {
		return errSyncSchemaPending
	}
	return err
}

// syncSchemaProbes names the schema object each sync type needs before it can start.
var syncSchemaProbes = map[SyncType]string{
	SyncExternalPredictions:      `SELECT to_regclass('football.external_prediction_capture_evidence') IS NOT NULL`,
	SyncExternalSettlement:       "SELECT to_regprocedure('football.guard_external_settlement_transition()') IS NOT NULL",
	SyncManualBackup:             gooseMigrationAppliedProbe(backupJobsMigration),
	SyncResultRecovery:           "SELECT to_regclass('football.product_result_recovery_candidates') IS NOT NULL",
	SyncRivalryMaintenance:       "SELECT to_regclass('football.rivalry_definitions') IS NOT NULL",
	SyncStatisticsRecovery:       gooseMigrationAppliedProbe(statisticsRecoveryMigration),
	SyncOfficialSources:          "SELECT to_regclass('football.official_source_scopes') IS NOT NULL",
	SyncProviderIntegrity:        gooseMigrationAppliedProbe(providerIntegrityMigration),
	SyncSoccerwayLive:            soccerwaySyncProbe,
	SyncSoccerwayBackfill:        soccerwaySyncProbe,
	SyncSoccerwayFixtures:        gooseMigrationAppliedProbe(soccerwayFixturesMigration),
	SyncProviderCoverageAudit:    gooseMigrationAppliedProbe(providerCoverageSyncMigration),
	SyncCoverageGapRepair:        gooseMigrationAppliedProbe(providerCoverageSyncMigration),
	SyncRetryRecoverableMappings: gooseMigrationAppliedProbe(providerCoverageSyncMigration),
	SyncSoccerVital:              gooseMigrationAppliedProbe(soccerVitalSyncMigration),
	SyncSoccerVitalLive:          gooseMigrationAppliedProbe(soccerVitalSyncMigration),
}

func requireProviderSyncSchema(
	ctx context.Context, pool *pgxpool.Pool, syncType SyncType,
) error {
	if probe, ok := syncSchemaProbes[syncType]; ok {
		var ready bool
		if err := pool.QueryRow(ctx, probe).Scan(&ready); err != nil {
			return err
		}
		if !ready {
			return errSyncSchemaPending
		}
		return nil
	}
	if syncType != SyncFotMob && syncType != SyncPitchAPI {
		return nil
	}
	return requireOperationalProviderSyncSchema(ctx, pool)
}

func (readiness DependencyReadiness) Ready(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, readiness.timeout)
	defer cancel()
	if err := readiness.pool.Ping(ctx); err != nil {
		return fmt.Errorf("PostgreSQL serving pool unavailable: %w", err)
	}
	if err := requireOperationalProviderSyncSchema(ctx, readiness.pool); err != nil {
		return fmt.Errorf("serving schema unavailable: %w", err)
	}
	var ready bool
	err := readiness.pool.QueryRow(ctx, `SELECT
   to_regclass('football.product_forecasts') IS NOT NULL
   AND to_regclass('football.product_serving_fixtures') IS NOT NULL
   AND to_regclass('football.product_visible_fixtures') IS NOT NULL
   AND to_regclass('football.fixture_visible_read_model') IS NOT NULL
   AND to_regclass('football.product_context_report_refresh_work') IS NOT NULL
   AND to_regclass('football.product_report_refresh_work') IS NOT NULL
   AND to_regclass('football.product_sync_runs') IS NOT NULL
   AND to_regprocedure('football.product_performance_forecasts(uuid[],integer)') IS NOT NULL
   AND to_regprocedure('football.product_eligible_team_history_at(timestamptz,uuid[])') IS NOT NULL`).Scan(&ready)
	if err != nil {
		return fmt.Errorf("serving schema unavailable: %w", err)
	}
	if !ready {
		return errors.New("serving schema objects required")
	}
	return redisReady(ctx, readiness.redisAddress)
}

func redisReady(ctx context.Context, address string) error {
	connection, err := (&net.Dialer{}).DialContext(ctx, "tcp", address)
	if err != nil {
		return fmt.Errorf("Redis unavailable: %w", err)
	}
	defer connection.Close()
	stop := context.AfterFunc(ctx, func() { _ = connection.Close() })
	defer stop()
	deadline, _ := ctx.Deadline()
	if err := connection.SetDeadline(deadline); err != nil {
		return err
	}
	if _, err := io.WriteString(connection, "*1\r\n$4\r\nPING\r\n"); err != nil {
		return fmt.Errorf("Redis PING failed: %w", err)
	}
	response := make([]byte, 7)
	if _, err := io.ReadFull(connection, response); err != nil {
		return fmt.Errorf("Redis PING failed: %w", err)
	}
	if string(response) != "+PONG\r\n" {
		return errors.New("Redis did not return protocol PONG")
	}
	return nil
}

// NewDatabasePool opens the API's pool, sized by MATCHFORGE_API_DB_MAX_CONNS when set.
func NewDatabasePool(ctx context.Context, config Config) (*pgxpool.Pool, error) {
	poolConfig, err := pgxpool.ParseConfig(config.DatabaseURL)
	if err != nil {
		return nil, err
	}
	if config.DatabaseMaxConns > 0 {
		poolConfig.MaxConns = config.DatabaseMaxConns
	}
	// Serving queries read few rows through wide plans whose estimated cost triggers
	// JIT; compiling them took longer than running them and timed out fixture days.
	poolConfig.ConnConfig.RuntimeParams["jit"] = "off"
	return pgxpool.NewWithConfig(ctx, poolConfig)
}
