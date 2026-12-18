package app

import (
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const (
	defaultAPIAddress       = "127.0.0.1:8080"
	defaultDependencyWait   = 500 * time.Millisecond
	defaultReadHeaderWait   = 5 * time.Second
	defaultShutdownDeadline = 5 * time.Second
	defaultEventRetention   = 48 * time.Hour
)

// Config contains the operational API settings owned by this process.
type Config struct {
	Address       string
	DatabaseURL   string
	AllowedOrigin string
	AdminCLIToken string
	// AgentOperationsToken admits agents to a fixed list of Admin retries and
	// recovery sweeps only (admin_agent_operations.go). It is never the owner's.
	AgentOperationsToken string
	PostgresAddress      string
	RedisAddress         string
	RedisUsername        string
	RedisPassword        string
	RedisKeyPrefix       string
	Version              string
	DeployedAt           string
	// ReleaseID, MigrationVersion, and CodeCommitSHA identify the release agent's
	// deployment; they are empty outside a controlled release.
	ReleaseID               string
	MigrationVersion        string
	CodeCommitSHA           string
	RepoRoot                string
	DependencyTimeout       time.Duration
	ReadHeaderTimeout       time.Duration
	ReadTimeout             time.Duration
	HandlerTimeout          time.Duration
	WriteTimeout            time.Duration
	IdleTimeout             time.Duration
	ShutdownTimeout         time.Duration
	OperationalSyncInterval time.Duration
	// FullSyncScheduleEnabled starts the daily Full Sync at 01:00 Africa/Lagos.
	FullSyncScheduleEnabled bool
	// ClubStrengthScheduleEnabled starts the daily StatsUltra club-strength sync at 02:30 Africa/Lagos.
	ClubStrengthScheduleEnabled bool
	// OptaPowerRankingsScheduleEnabled starts the daily Opta Power Rankings sync at 07:30 Africa/Lagos (06:30 UTC).
	OptaPowerRankingsScheduleEnabled  bool
	OptaPowerRankingsScheduleHour     int
	OptaPowerRankingsScheduleMinute   int
	OptaPowerRankingsScheduleTimezone string
	HistorySyncEnabled                bool
	HistorySyncInterval               time.Duration
	ResultRecoveryInterval            time.Duration
	// RivalryMaintenanceInterval is zero (off) unless configured.
	RivalryMaintenanceInterval time.Duration
	// StatisticsRecoveryInterval schedules R09_STATS recovery; zero turns it off.
	StatisticsRecoveryInterval time.Duration
	// LiveSyncMaxRuntime bounds one FotMob or PitchAPI run; zero disables it.
	LiveSyncMaxRuntime time.Duration
	FotMobEnabled      bool
	PitchAPIEnabled    bool
	// PitchAPILiveEnabled mirrors MATCHFORGE_PITCHAPI_LIVE_ENABLED, the gate-4
	// switch the Python PitchAPI sync reads; the API only reports it.
	PitchAPILiveEnabled bool
	// SoccerwayEnabled reflects MATCHFORGE_SOCCERWAY_ENABLED (default true).
	// Manual Soccerway backfill is enabled whenever Soccerway is enabled.
	SoccerwayEnabled bool
	// SoccerwayLiveEnabled schedules SOCCERWAY_LIVE, a primary live provider
	// beside FotMob, with PitchAPI as failover (#505). Each run is a supervised
	// session; the operational schedule starts the next one when it ends. It is on
	// unless MATCHFORGE_SOCCERWAY_ENABLED or MATCHFORGE_SOCCERWAY_LIVE_ENABLED is
	// "false".
	SoccerwayLiveEnabled bool
	// SoccerwayBackfillInterval is permanently 0: Soccerway historical backfill is
	// manual-only and never scheduled automatically.
	SoccerwayBackfillInterval time.Duration
	// SoccerwayFixturesInterval schedules SOCCERWAY_FIXTURES (default fifteen
	// minutes; MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL). Zero turns it off, as does
	// disabling Soccerway; Full Sync then acquires no Soccerway fixtures.
	SoccerwayFixturesInterval time.Duration
	// SoccerwayStandingsInterval schedules SOCCERWAY_STANDINGS (default fifteen
	// minutes; MATCHFORGE_SOCCERWAY_STANDINGS_SECONDS). Zero turns it off.
	SoccerwayStandingsInterval time.Duration
	// SoccerVitalEnabled reflects MATCHFORGE_SOCCERVITAL_ENABLED (default true).
	SoccerVitalEnabled bool
	// SoccerVitalLiveEnabled schedules SOCCERVITAL_LIVE (opt-in via MATCHFORGE_SOCCERVITAL_LIVE_ENABLED=true).
	SoccerVitalLiveEnabled bool
	// SoccerVitalSyncInterval schedules SOCCERVITAL_SYNC (default 0 / manual-only; opt-in via MATCHFORGE_SOCCERVITAL_SYNC_INTERVAL).
	SoccerVitalSyncInterval time.Duration
	// SoccerVitalDetailsLimit bounds per-run result/event detail fetches (0..100, default 10).
	SoccerVitalDetailsLimit int
	// BTFScoresEnabled reflects MATCHFORGE_BTFSCORES_ENABLED (default true).
	BTFScoresEnabled bool
	// EventStreamsEnabled serves committed product events over SSE. Turning it
	// off stops browser delivery only; publication and syncs continue.
	EventStreamsEnabled bool
	// EventRetention is the replay window kept in football.product_events.
	EventRetention time.Duration
	// DatabaseMaxConns sizes the API's own connection pool; zero keeps the pgx
	// default. It is separate from DATABASE_URL, which workers also read.
	DatabaseMaxConns int32
	// OddsRelay settings are exclusively for the Recommended feature's SportyBet NG
	// odds lookup. They must never be wired into prediction or learning pipelines.
	OddsRelayAPIKey       string
	OddsRelayBaseURL      string
	OddsRelayCacheTTL     time.Duration
	OddsRelayMaxStaleness time.Duration
	// OddsPrimaryProvider selects which provider supplies active Recommendations
	// ("oddsrelay" default, or "oddfeeds").
	OddsPrimaryProvider string
	// OddFeeds settings control the OddFeeds provider independently of primary selection.
	OddFeedsEnabled                bool
	OddFeedsAPIKey                 string
	OddFeedsBaseURL                string
	OddFeedsMaxRequestUnits        int
	OddFeedsRateLimitPerMin        int
	OddFeedsMonthlyBudgetUnits     int
	OddFeedsCollectionInterval     time.Duration
	OddFeedsBookmakerIDs           []int
	RecommendedOddsRefreshInterval time.Duration
}

// requiredEnvs reads each variable in order and reports the first one missing.
func requiredEnvs(names ...string) ([]string, error) {
	values := make([]string, 0, len(names))
	for _, name := range names {
		value, err := requiredEnv(name)
		if err != nil {
			return nil, err
		}
		values = append(values, value)
	}
	return values, nil
}

// ConfigFromEnv loads and validates process configuration.
func ConfigFromEnv(version string) (Config, error) {
	required, err := requiredEnvs("DATABASE_URL", "POSTGRES_ADDR", "REDIS_ADDR")
	if err != nil {
		return Config{}, err
	}
	databaseURL, postgresAddress, redisAddress := required[0], required[1], required[2]
	dependencyTimeout, readHeaderTimeout, shutdownTimeout, err := runtimeDurationsFromEnv()
	if err != nil {
		return Config{}, err
	}
	operationalSyncInterval, fotMobEnabled, pitchAPIEnabled, err := operationalConfigFromEnv()
	if err != nil {
		return Config{}, err
	}
	historySyncInterval, err := durationFromEnv("MATCHFORGE_HISTORY_SYNC_INTERVAL", time.Hour)
	if err != nil {
		return Config{}, err
	}
	resultRecoveryInterval, rivalryInterval, liveSyncMaxRuntime, err := optionalScheduleIntervals()
	if err != nil {
		return Config{}, err
	}
	soccerwayLive, soccerwayBackfill, soccerwayFixtures, err := soccerwaySchedulesFromEnv()
	if err != nil {
		return Config{}, err
	}
	soccerwayStandings, err := soccerwayStandingsIntervalFromEnv()
	if err != nil {
		return Config{}, err
	}
	soccerVitalEnabled, soccerVitalLive, soccerVitalInterval, soccerVitalLimit, err := soccerVitalConfigFromEnv()
	if err != nil {
		return Config{}, err
	}
	repoRoot, err := resolveRepoRoot(os.Getenv("MATCHFORGE_REPO_ROOT"))
	if err != nil {
		return Config{}, err
	}
	config := Config{
		Address:                           valueFromEnv("API_ADDR", defaultAPIAddress),
		DatabaseURL:                       databaseURL,
		AllowedOrigin:                     valueFromEnv("WEB_ORIGIN", "http://127.0.0.1:3000"),
		AdminCLIToken:                     os.Getenv("MATCHFORGE_ADMIN_CLI_TOKEN"),
		AgentOperationsToken:              os.Getenv("MATCHFORGE_AGENT_OPERATIONS_TOKEN"),
		PostgresAddress:                   postgresAddress,
		RedisAddress:                      redisAddress,
		RedisUsername:                     os.Getenv("REDIS_USERNAME"),
		RedisPassword:                     os.Getenv("REDIS_PASSWORD"),
		RedisKeyPrefix:                    os.Getenv("REDIS_KEY_PREFIX"),
		Version:                           version,
		DeployedAt:                        os.Getenv("MATCHFORGE_DEPLOYED_AT"),
		ReleaseID:                         os.Getenv("MATCHFORGE_RELEASE_ID"),
		MigrationVersion:                  os.Getenv("MATCHFORGE_MIGRATION_VERSION"),
		CodeCommitSHA:                     strings.TrimSpace(os.Getenv("FOOTBALL_CODE_COMMIT_SHA")),
		RepoRoot:                          repoRoot,
		DependencyTimeout:                 dependencyTimeout,
		ReadHeaderTimeout:                 readHeaderTimeout,
		ShutdownTimeout:                   shutdownTimeout,
		OperationalSyncInterval:           operationalSyncInterval,
		FullSyncScheduleEnabled:           operationalSyncInterval > 0 && os.Getenv("MATCHFORGE_FULL_SYNC_SCHEDULE") != "off",
		ClubStrengthScheduleEnabled:       operationalSyncInterval > 0 && os.Getenv("MATCHFORGE_CLUB_STRENGTH_SCHEDULE") != "off",
		OptaPowerRankingsScheduleEnabled:  operationalSyncInterval > 0 && os.Getenv("MATCHFORGE_OPTA_POWER_RANKINGS_SCHEDULE") != "off",
		OptaPowerRankingsScheduleHour:     7,
		OptaPowerRankingsScheduleMinute:   30,
		OptaPowerRankingsScheduleTimezone: "Africa/Lagos",
		HistorySyncEnabled:                os.Getenv("MATCHFORGE_HISTORY_SYNC_ENABLED") == "true",
		HistorySyncInterval:               historySyncInterval,
		ResultRecoveryInterval:            resultRecoveryInterval,
		RivalryMaintenanceInterval:        rivalryInterval,
		LiveSyncMaxRuntime:                liveSyncMaxRuntime,
		FotMobEnabled:                     fotMobEnabled,
		PitchAPIEnabled:                   pitchAPIEnabled,
		PitchAPILiveEnabled:               strings.TrimSpace(os.Getenv("MATCHFORGE_PITCHAPI_LIVE_ENABLED")) == "true",
		SoccerwayEnabled:                  soccerwayEnabledFromEnv(),
		SoccerwayLiveEnabled:              soccerwayLive,
		SoccerwayBackfillInterval:         soccerwayBackfill,
		SoccerwayFixturesInterval:         soccerwayFixtures,
		SoccerwayStandingsInterval:        soccerwayStandings,
		SoccerVitalEnabled:                soccerVitalEnabled,
		SoccerVitalLiveEnabled:            soccerVitalLive,
		SoccerVitalSyncInterval:           soccerVitalInterval,
		SoccerVitalDetailsLimit:           soccerVitalLimit,
		BTFScoresEnabled:                  strings.TrimSpace(os.Getenv("MATCHFORGE_BTFSCORES_ENABLED")) != "false",
		EventStreamsEnabled:               os.Getenv("MATCHFORGE_EVENT_STREAMS") != "off",
		OddsRelayAPIKey:                   strings.TrimSpace(os.Getenv("ODDS_RELAY_API_KEY")),
		OddsRelayBaseURL:                  strings.TrimSpace(os.Getenv("ODDS_RELAY_BASE_URL")),
		OddsRelayCacheTTL:                 10 * time.Minute,
		OddsRelayMaxStaleness:             6 * time.Hour,
		OddsPrimaryProvider:               oddsPrimaryProviderFromEnv(),
		OddFeedsEnabled:                   strings.EqualFold(strings.TrimSpace(os.Getenv("ODDFEEDS_ENABLED")), "true"),
		OddFeedsAPIKey:                    strings.TrimSpace(os.Getenv("ODD_FEEDS_API_KEY")),
		OddFeedsBaseURL:                   strings.TrimSpace(os.Getenv("ODDFEEDS_BASE_URL")),
		OddFeedsMaxRequestUnits:           positiveIntFromEnv("ODDFEEDS_MAX_REQUEST_UNITS", 20),
		OddFeedsRateLimitPerMin:           positiveIntFromEnv("ODDFEEDS_RATE_LIMIT_PER_MIN", 8),
		OddFeedsMonthlyBudgetUnits:        positiveIntFromEnv("ODDFEEDS_MONTHLY_BUDGET_UNITS", 900),
		OddFeedsCollectionInterval:        nonNegativeDurationFromEnv("ODDFEEDS_COLLECTION_INTERVAL", 0),
		OddFeedsBookmakerIDs:              intListFromEnv("ODDFEEDS_BOOKMAKER_IDS"),
		RecommendedOddsRefreshInterval:    nonNegativeDurationFromEnv("RECOMMENDED_ODDS_REFRESH_INTERVAL", 2*time.Minute),
	}
	if err := validateRuntimeConfig(&config); err != nil {
		return Config{}, err
	}
	return config, nil
}

func validateRuntimeConfig(config *Config) error {
	if err := loadServingDurations(config); err != nil {
		return err
	}
	retention, err := eventRetentionFromEnv()
	if err != nil {
		return err
	}
	config.EventRetention = retention
	config.StatisticsRecoveryInterval, err = statisticsRecoveryIntervalFromEnv()
	if err != nil {
		return err
	}
	maxConns, err := databaseMaxConnsFromEnv()
	if err != nil {
		return err
	}
	config.DatabaseMaxConns = maxConns
	addresses := []struct {
		name  string
		value string
	}{
		{name: "API_ADDR", value: config.Address},
		{name: "POSTGRES_ADDR", value: config.PostgresAddress},
		{name: "REDIS_ADDR", value: config.RedisAddress},
	}
	for _, address := range addresses {
		if _, _, err := net.SplitHostPort(address.value); err != nil {
			return fmt.Errorf("%s must be host:port: %w", address.name, err)
		}
	}
	if config.OddsPrimaryProvider != "" &&
		config.OddsPrimaryProvider != "oddsrelay" &&
		config.OddsPrimaryProvider != "oddfeeds" {
		return fmt.Errorf("ODDS_PRIMARY_PROVIDER must be 'oddsrelay' or 'oddfeeds', got %q", config.OddsPrimaryProvider)
	}
	return nil
}

func oddsPrimaryProviderFromEnv() string {
	v := strings.ToLower(strings.TrimSpace(os.Getenv("ODDS_PRIMARY_PROVIDER")))
	if v == "" {
		return "oddsrelay"
	}
	return v
}

func positiveIntFromEnv(name string, fallback int) int {
	raw := strings.TrimSpace(os.Getenv(name))
	if raw == "" {
		return fallback
	}
	n, err := strconv.Atoi(raw)
	if err != nil || n <= 0 {
		return fallback
	}
	return n
}

func nonNegativeDurationFromEnv(name string, fallback time.Duration) time.Duration {
	raw := strings.TrimSpace(os.Getenv(name))
	if raw == "" || raw == "0" {
		return fallback
	}
	d, err := time.ParseDuration(raw)
	if err != nil || d < 0 {
		return fallback
	}
	return d
}

func intListFromEnv(name string) []int {
	raw := strings.TrimSpace(os.Getenv(name))
	if raw == "" {
		return nil
	}
	parts := strings.Split(raw, ",")
	out := make([]int, 0, len(parts))
	for _, p := range parts {
		n, err := strconv.Atoi(strings.TrimSpace(p))
		if err == nil && n > 0 {
			out = append(out, n)
		}
	}
	return out
}

func runtimeDurationsFromEnv() (time.Duration, time.Duration, time.Duration, error) {
	dependency, err := durationFromEnv("DEPENDENCY_TIMEOUT", defaultDependencyWait)
	if err != nil {
		return 0, 0, 0, err
	}
	readHeader, err := durationFromEnv("READ_HEADER_TIMEOUT", defaultReadHeaderWait)
	if err != nil {
		return 0, 0, 0, err
	}
	shutdown, err := durationFromEnv("SHUTDOWN_TIMEOUT", defaultShutdownDeadline)
	return dependency, readHeader, shutdown, err
}

func operationalConfigFromEnv() (time.Duration, bool, bool, error) {
	interval, err := optionalDurationFromEnv("MATCHFORGE_OPERATIONAL_SYNC_INTERVAL")
	return interval,
		os.Getenv("MATCHFORGE_FOTMOB_ENABLED") == "true",
		os.Getenv("MATCHFORGE_PITCHAPI_ENABLED") == "true",
		err
}

// optionalScheduleIntervals reads the schedules that stay off unless configured.
func optionalScheduleIntervals() (time.Duration, time.Duration, time.Duration, error) {
	resultRecovery, err := optionalDurationFromEnv("MATCHFORGE_RESULT_RECOVERY_INTERVAL")
	if err != nil {
		return 0, 0, 0, err
	}
	rivalry, err := optionalDurationFromEnv("MATCHFORGE_RIVALRY_MAINTENANCE_INTERVAL")
	if err != nil {
		return 0, 0, 0, err
	}
	// The live sync run deadline is zero (off) unless configured.
	liveDeadline, err := optionalDurationFromEnv("MATCHFORGE_LIVE_SYNC_MAX_RUNTIME")
	return resultRecovery, rivalry, liveDeadline, err
}

// statisticsRecoveryInterval is the default STATISTICS_RECOVERY schedule (V3 R09_STATS):
// routine recovery runs without Admin approval under the owner decision.
const statisticsRecoveryInterval = 30 * time.Minute

// statisticsRecoveryIntervalFromEnv reads MATCHFORGE_STATISTICS_RECOVERY_INTERVAL;
// "0" turns the schedule off.
func statisticsRecoveryIntervalFromEnv() (time.Duration, error) {
	if strings.TrimSpace(os.Getenv("MATCHFORGE_STATISTICS_RECOVERY_INTERVAL")) == "0" {
		return 0, nil
	}
	return durationFromEnv("MATCHFORGE_STATISTICS_RECOVERY_INTERVAL", statisticsRecoveryInterval)
}

// soccerwayBackfillCooldown bounds the wait after a Soccerway HTTP 403/429 stop.
const soccerwayBackfillCooldown = 10 * time.Minute

func soccerwayEnabledFromEnv() bool {
	return strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERWAY_ENABLED")) != "false"
}

// soccerwayScheduleFromEnv reads Soccerway's live schedule (#492).
// Automatic historical backfill is permanently disabled (manual-only policy);
// MATCHFORGE_SOCCERWAY_BACKFILL_INTERVAL cannot reactivate it.
func soccerwayScheduleFromEnv() (bool, time.Duration, error) {
	if !soccerwayEnabledFromEnv() {
		return false, 0, nil
	}
	live := strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERWAY_LIVE_ENABLED")) != "false"
	return live, 0, nil
}

// soccerwaySchedulesFromEnv reads the live, backfill and fixture-sync schedules.
func soccerwaySchedulesFromEnv() (bool, time.Duration, time.Duration, error) {
	live, backfill, err := soccerwayScheduleFromEnv()
	if err != nil {
		return false, 0, 0, err
	}
	fixtures, err := soccerwayFixturesIntervalFromEnv()
	return live, backfill, fixtures, err
}

// soccerwayFixturesInterval is the default SOCCERWAY_FIXTURES schedule (#910).
const soccerwayFixturesInterval = 15 * time.Minute

// soccerwayFixturesIntervalFromEnv reads MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL;
// "0" or MATCHFORGE_SOCCERWAY_ENABLED=false turns the lane off, and Full Sync and
// SOCCERWAY_BACKFILL then acquire fixtures inline.
func soccerwayFixturesIntervalFromEnv() (time.Duration, error) {
	if strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERWAY_ENABLED")) == "false" ||
		strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL")) == "0" {
		return 0, nil
	}
	return durationFromEnv("MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL", soccerwayFixturesInterval)
}

func soccerwayStandingsIntervalFromEnv() (time.Duration, error) {
	if strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERWAY_ENABLED")) == "false" ||
		strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERWAY_STANDINGS_SECONDS")) == "0" {
		return 0, nil
	}
	raw := strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERWAY_STANDINGS_SECONDS"))
	if raw == "" {
		return soccerwayFixturesInterval, nil
	}
	seconds, err := strconv.Atoi(raw)
	if err != nil || seconds < 0 {
		return 0, fmt.Errorf("invalid MATCHFORGE_SOCCERWAY_STANDINGS_SECONDS %q", raw)
	}
	return time.Duration(seconds) * time.Second, nil
}

const defaultSoccerVitalSyncInterval = 0
const defaultSoccerVitalDetailsLimit = 10

func soccerVitalConfigFromEnv() (bool, bool, time.Duration, int, error) {
	enabled := strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERVITAL_ENABLED")) != "false"
	if !enabled {
		return false, false, 0, defaultSoccerVitalDetailsLimit, nil
	}
	live := strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERVITAL_LIVE_ENABLED")) != "false"
	var interval time.Duration
	rawInterval := strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERVITAL_SYNC_INTERVAL"))
	if rawInterval == "" || rawInterval == "0" {
		interval = defaultSoccerVitalSyncInterval
	} else {
		var err error
		interval, err = durationFromEnv("MATCHFORGE_SOCCERVITAL_SYNC_INTERVAL", defaultSoccerVitalSyncInterval)
		if err != nil {
			return false, false, 0, 0, err
		}
	}
	limit := defaultSoccerVitalDetailsLimit
	if raw := strings.TrimSpace(os.Getenv("MATCHFORGE_SOCCERVITAL_DETAILS_LIMIT")); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed < 0 || parsed > 100 {
			return false, false, 0, 0, fmt.Errorf("MATCHFORGE_SOCCERVITAL_DETAILS_LIMIT must be an integer from 0 to 100")
		}
		limit = parsed
	}
	return true, live, interval, limit, nil
}

// databaseMaxConnsFromEnv reads MATCHFORGE_API_DB_MAX_CONNS, a positive pool size
// for the API process only. libpq rejects pgx's pool_max_conns URL parameter, so
// it cannot be set in DATABASE_URL, which Python workers inherit.
func databaseMaxConnsFromEnv() (int32, error) {
	value := os.Getenv("MATCHFORGE_API_DB_MAX_CONNS")
	if value == "" {
		return 0, nil
	}
	parsed, err := strconv.ParseInt(value, 10, 32)
	if err != nil || parsed < 4 || parsed > 200 {
		return 0, fmt.Errorf("MATCHFORGE_API_DB_MAX_CONNS must be an integer from 4 to 200")
	}
	return int32(parsed), nil
}

func eventRetentionFromEnv() (time.Duration, error) {
	retention, err := durationFromEnv("MATCHFORGE_EVENT_RETENTION", defaultEventRetention)
	if err != nil || retention < time.Hour {
		return 0, fmt.Errorf("MATCHFORGE_EVENT_RETENTION must be at least 1h")
	}
	return retention, nil
}

func optionalDurationFromEnv(name string) (time.Duration, error) {
	value := os.Getenv(name)
	if value == "" || value == "0" {
		return 0, nil
	}
	duration, err := time.ParseDuration(value)
	if err != nil || duration < 30*time.Second {
		return 0, fmt.Errorf("%s must be zero or at least 30s", name)
	}
	return duration, nil
}

func resolveRepoRoot(configured string) (string, error) {
	if configured != "" {
		absolute, err := filepath.Abs(configured)
		if err != nil {
			return "", fmt.Errorf("MATCHFORGE_REPO_ROOT: %w", err)
		}
		if isRepoRoot(absolute) {
			return absolute, nil
		}
		return "", fmt.Errorf("MATCHFORGE_REPO_ROOT does not identify the MatchForge repository")
	}
	current, err := os.Getwd()
	if err != nil {
		return "", fmt.Errorf("resolve repository root: %w", err)
	}
	for {
		if isRepoRoot(current) {
			return current, nil
		}
		parent := filepath.Dir(current)
		if parent == current {
			return "", fmt.Errorf("cannot resolve MatchForge repository root; set MATCHFORGE_REPO_ROOT")
		}
		current = parent
	}
}

func isRepoRoot(path string) bool {
	for _, required := range []string{"Makefile", "python", "go", "web"} {
		if _, err := os.Stat(filepath.Join(path, required)); err != nil {
			return false
		}
	}
	return true
}

func valueFromEnv(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}
	return fallback
}

func requiredEnv(name string) (string, error) {
	value := os.Getenv(name)
	if value == "" {
		return "", fmt.Errorf("%s is required", name)
	}
	return value, nil
}

func durationFromEnv(name string, fallback time.Duration) (time.Duration, error) {
	value := os.Getenv(name)
	if value == "" {
		return fallback, nil
	}
	duration, err := time.ParseDuration(value)
	if err != nil || duration <= 0 {
		return 0, fmt.Errorf("%s must be a positive duration", name)
	}
	return duration, nil
}

func loadServingDurations(config *Config) error {
	settings := []struct {
		name     string
		target   *time.Duration
		fallback time.Duration
	}{
		{"READ_TIMEOUT", &config.ReadTimeout, defaultReadTimeout},
		{"HANDLER_TIMEOUT", &config.HandlerTimeout, defaultHandlerTimeout},
		{"WRITE_TIMEOUT", &config.WriteTimeout, defaultWriteTimeout},
		{"IDLE_TIMEOUT", &config.IdleTimeout, defaultIdleTimeout},
	}
	for _, setting := range settings {
		value, err := durationFromEnv(setting.name, setting.fallback)
		if err != nil {
			return err
		}
		*setting.target = value
	}
	if config.WriteTimeout <= config.HandlerTimeout {
		return fmt.Errorf("WRITE_TIMEOUT must exceed HANDLER_TIMEOUT")
	}
	return nil
}
