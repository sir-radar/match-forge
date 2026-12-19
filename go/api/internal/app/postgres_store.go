package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Match clocks order football observations; HTTP acquisition only breaks otherwise
// equivalent ties. Provider timestamps are compared after the provider priority.
// servedResourceJoin joins, as alias, the provider resource a served fixture shows for
// one resource type: its own newest non-empty uncontested resource; else one from a
// copy a governed duplicate decision hides behind it (product_fixture_successors),
// used only while no exact mapping routes that native to another served fixture (the
// contest rule of product_uncontested_provider_resources); else its own empty one.
// COALESCE evaluates lazily, so hidden copies are read only when the fixture has no
// content of its own.
func servedResourceJoin(alias, resourceType, key string) string {
	order := `ORDER BY (resource.provider_code='btfscores'), (resource.provider_code='soccervital'), (resource.provider_code='soccerway'), resource.observed_at DESC,
	             resource.resource_observation_id DESC LIMIT 1`
	content := `resource.payload->'` + key + `' <> '[]'::jsonb`
	ownFrom := `FROM football.product_uncontested_provider_resources resource
	        WHERE resource.canonical_fixture_id = pf.fixture_id
	          AND resource.resource_type = '` + resourceType + `'`
	hidden := `SELECT resource.resource_observation_id
	        FROM football.product_fixture_successors successor
	        JOIN football.product_provider_resource_observations resource
	          ON resource.canonical_fixture_id = successor.member_fixture_id
	        WHERE successor.successor_fixture_id = pf.fixture_id
	          AND resource.resource_type = '` + resourceType + `' AND ` + content + `
	          AND NOT EXISTS (
	              SELECT 1 FROM football.match_provider_mappings mapping
	              JOIN football.providers provider ON provider.id = mapping.provider_id
	              LEFT JOIN football.product_fixture_successors routed
	                ON routed.member_fixture_id = mapping.match_id
	              WHERE provider.code = resource.provider_code
	                AND mapping.provider_match_id = resource.provider_match_id
	                AND mapping.valid_to IS NULL AND mapping.mapping_confidence = 1
	                AND mapping.mapping_method IN ('explicit_crosswalk','manual','deterministic')
	                AND coalesce(routed.successor_fixture_id, mapping.match_id) <> pf.fixture_id)`
	return `LEFT JOIN LATERAL (
	            SELECT resource.resource_observation_id AS id, (` + content + `) AS has_content
	            ` + ownFrom + `
	            ORDER BY (` + content + `) DESC, (resource.provider_code='btfscores'), (resource.provider_code='soccervital'), (resource.provider_code='soccerway'), resource.observed_at DESC,
	                     resource.resource_observation_id DESC
	            LIMIT 1
	        ) ` + alias + `_own ON true
	        LEFT JOIN LATERAL (
	            SELECT CASE WHEN ` + alias + `_own.has_content THEN ` + alias + `_own.id
	                        ELSE COALESCE((` + hidden + ` ` + order + `), ` + alias + `_own.id)
	                   END AS id
	        ) ` + alias + `_pick ON true
	        LEFT JOIN football.product_provider_resource_observations ` + alias + `
	          ON ` + alias + `.resource_observation_id = ` + alias + `_pick.id`
}

const liveObservationOrder = `live.match_minute DESC NULLS LAST,
    live.added_time DESC NULLS LAST,
    (live.stale_after >= clock_timestamp()) DESC NULLS LAST,
    CASE live.provider_code WHEN 'pitchapi' THEN 0 WHEN 'fotmob' THEN 1 ELSE 2 END,
    live.provider_code,
    CASE WHEN live.source_updated_at <= live.observed_at THEN live.source_updated_at END DESC NULLS LAST,
    live.observed_at DESC, live.observation_id DESC`

// recoverySignalSQL reads the result-recovery owner for one overdue fixture `pf`:
// whether an exact mapping exists for a recovery provider (the Python
// RECOVERY_PROVIDERS and _EXACT_MAPPING), and the per-provider outcomes in
// football.product_result_recovery_state. A date outside a provider's plan window
// is recorded as PROVIDER_UNAVAILABLE with an OUTSIDE_PROVIDER_DATE_WINDOW detail.
// At the recovery horizon, RESULT_UNAVAILABLE keeps the provider's refusal in detail.
const recoverySignalSQL = `
	SELECT pf.fixture_id,
	       EXISTS (SELECT 1 FROM football.match_provider_mappings m
	               JOIN football.providers p ON p.id = m.provider_id
	               WHERE m.match_id = pf.fixture_id AND p.code IN ('fotmob','pitchapi','soccerway','api_football','soccervital','btfscores')
	                 AND m.valid_to IS NULL AND m.mapping_confidence = 1
	                 AND (m.valid_from IS NULL OR m.valid_from <= statement_timestamp())
	                 AND m.mapping_method IN ('deterministic','explicit_crosswalk','manual')) AS routed,
	       count(s.fixture_id)::int AS checks,
	       count(*) FILTER (WHERE s.outcome IN ('NOT_RETURNED','NOT_YET_PUBLISHED','PROVIDER_RATE_LIMITED')
	           OR (s.outcome = 'PROVIDER_UNAVAILABLE'
	               AND COALESCE(s.detail, '') NOT LIKE 'OUTSIDE_PROVIDER_DATE_WINDOW%'))::int AS active,
	       COALESCE(bool_or(s.outcome = 'RESULT_CONFLICT'), false) AS conflict,
	       COALESCE(bool_or(s.outcome = 'IDENTITY_UNRESOLVED'), false) AS identity,
	       COALESCE(bool_and(s.outcome IN ('PROVIDER_UNAVAILABLE', 'RESULT_UNAVAILABLE')
	           AND (starts_with(COALESCE(s.detail, ''), 'OUTSIDE_PROVIDER_DATE_WINDOW')
	                OR starts_with(COALESCE(s.detail, ''), 'PROVIDER_UNAVAILABLE: OUTSIDE_PROVIDER_DATE_WINDOW'))), false) AS window_expired,
	       COALESCE(bool_and(s.outcome = 'RESULT_UNAVAILABLE'), false) AS exhausted
	FROM football.product_result_recovery_state s WHERE s.fixture_id = pf.fixture_id`

type PostgresProductStore struct {
	pool        *pgxpool.Pool
	aggregates  sourceAggregateCache
	interpCache *interpretationReportCache
}

func NewPostgresProductStore(pool *pgxpool.Pool) *PostgresProductStore {
	return &PostgresProductStore{
		pool:        pool,
		interpCache: newInterpretationReportCache(defaultInterpretationCacheMaxEntries),
	}
}

func (store *PostgresProductStore) Competitions(ctx context.Context, filters CompetitionFilters) ([]Competition, error) {
	query := `
		SELECT competition_id::text, name, COALESCE(geographic_scope, country), continent, division,
		       competition_type, season_label, fixtures_available, results_available,
		       standings_available, h2h_available, forecast_available, xg_available,
		       team_stats_available, availability_status, source_roles
		FROM football.product_competitions
		WHERE NULLIF(lower(btrim(season_label)), '') <> 'unknown'
		  AND NOT football.product_competition_retired(competition_id)`
	args := []any{}
	query = addFilter(query, &args, "continent", filters.Continent)
	query = addFilter(query, &args, "COALESCE(geographic_scope, country)", filters.Country)
	if filters.Division > 0 {
		args = append(args, filters.Division)
		query += fmt.Sprintf(" AND division = $%d", len(args))
	}
	if filters.ForecastAvailable != nil {
		args = append(args, *filters.ForecastAvailable)
		query += fmt.Sprintf(" AND forecast_available = $%d", len(args))
	}
	query += " ORDER BY continent, COALESCE(geographic_scope, country), division NULLS LAST, name"
	rows, err := store.pool.Query(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return pgx.CollectRows(rows, scanCompetition)
}

func (store *PostgresProductStore) Fixtures(ctx context.Context, filters FixtureFilters) ([]FixtureGroup, error) {
	groups, _, err := store.FixtureSnapshot(ctx, filters, nil)
	return groups, err
}

// fixtureDayRevision identifies what a cached fixture day was built from. Rules (serving route and
// threshold policy) are part of the cache key: a page is never served under old rules. Data (event
// checkpoint, standings, team merges) decides when the cached day is refreshed.
type fixtureDayRevision struct {
	Rules string
	Data  string
}

// FixtureDayRevision reads the lightweight revision of a fixture day without building it.
func (store *PostgresProductStore) FixtureDayRevision(ctx context.Context, scopes []string) (fixtureDayRevision, error) {
	checkpoint := ""
	if len(scopes) > 0 {
		var err error
		if checkpoint, err = readEventCheckpoint(ctx, store.pool, scopes); err != nil {
			return fixtureDayRevision{}, err
		}
	}
	relation, err := fixtureServingRelation(ctx, store.pool)
	if err != nil {
		return fixtureDayRevision{}, err
	}
	policyVersion := 1
	auditEventID := ""
	standingsAt := ""
	standingsUpdatedAt := ""
	mergeAt := ""
	err = store.pool.QueryRow(ctx, `
		SELECT
			COALESCE((SELECT version FROM football.market_threshold_global_settings WHERE singleton = true), 1),
			COALESCE((SELECT event_id::text FROM football.market_threshold_audit_events ORDER BY created_at DESC, event_id DESC LIMIT 1), ''),
			COALESCE((SELECT MAX(captured_at)::text FROM football.product_standings_snapshots WHERE validation_status = 'COMPLETE'), ''),
			COALESCE((SELECT MAX(updated_at)::text FROM football.product_standings), ''),
			COALESCE((SELECT MAX(decided_at)::text FROM football.product_team_merge_decisions), '')
	`).Scan(&policyVersion, &auditEventID, &standingsAt, &standingsUpdatedAt, &mergeAt)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return fixtureDayRevision{}, err
	}
	return fixtureDayRevision{
		Rules: relation + "|" + strconv.Itoa(policyVersion) + "|" + auditEventID,
		Data:  checkpoint + "|" + standingsAt + "|" + standingsUpdatedAt + "|" + mergeAt,
	}, nil
}

// FixtureSnapshot reads fixtures and the committed event checkpoint for scopes
// in one repeatable-read snapshot. A client that subscribes from the checkpoint
// receives every change committed after the data it was given.
func (store *PostgresProductStore) FixtureSnapshot(ctx context.Context, filters FixtureFilters, scopes []string) ([]FixtureGroup, string, error) {
	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		return nil, "", err
	}
	defer func() { _ = tx.Rollback(context.Background()) }()
	// Avoid ~240ms LLVM JIT compilation overhead on high-volume fixture-day queries.
	if _, err := tx.Exec(ctx, "SET LOCAL jit = off"); err != nil {
		return nil, "", err
	}
	checkpoint := ""
	if len(scopes) > 0 {
		if checkpoint, err = readEventCheckpoint(ctx, tx, scopes); err != nil {
			return nil, "", err
		}
	}
	groups, err := store.fixturesOn(ctx, tx, filters)
	if err != nil {
		return nil, "", err
	}
	return groups, checkpoint, tx.Commit(ctx)
}

// fixtureDayArgs binds the day bounds, the date-only stamp and, across a
// local-day boundary, the windows that exclude intervening prior-day times.
func fixtureDayArgs(filters FixtureFilters) ([]any, string) {
	var dateOnly any
	if !filters.dateOnly.IsZero() {
		dateOnly = filters.dateOnly
	}
	args := []any{filters.Start, filters.End, dateOnly}
	if len(filters.dayWindows) <= 1 {
		return args, ""
	}
	// Keep the indexed outer bound and exclude any intervening prior-day times.
	windows := make(pgtype.Multirange[pgtype.Range[time.Time]], 0, len(filters.dayWindows))
	for _, window := range filters.dayWindows {
		windows = append(windows, pgtype.Range[time.Time]{
			Lower: window.start, Upper: window.end,
			LowerType: pgtype.Inclusive, UpperType: pgtype.Exclusive, Valid: true,
		})
	}
	args = append(args, windows)
	return args, fmt.Sprintf(" AND pf.kickoff_at <@ $%d::tstzmultirange", len(args))
}

func (store *PostgresProductStore) fixturesOn(ctx context.Context, querier productQuerier, filters FixtureFilters) ([]FixtureGroup, error) {
	relation, err := fixtureServingRelation(ctx, querier)
	if err != nil {
		return nil, err
	}
	query := `
		SELECT pc.competition_id::text, pc.name, COALESCE(pc.geographic_scope, pc.country), pc.continent, pc.division,
		       pc.competition_type, pc.season_label, pc.fixtures_available,
		       pc.results_available, pc.standings_available, pc.h2h_available,
		       pc.forecast_available, pc.xg_available, pc.team_stats_available,
		       pc.availability_status, pc.source_roles,
		       pf.fixture_id::text, pf.kickoff_at,
		       COALESCE(observation.canonical_status, pf.status),
		       ht.team_id::text, ht.name, ht.crest_url,
		       at.team_id::text, at.name, at.crest_url,
		       COALESCE(observation.home_score, pf.home_score),
		       COALESCE(observation.away_score, pf.away_score), pf.result_score_basis, pf.venue, pf.round_name,
		       availability.forecast_availability,
		       forecast.forecast_id::text, forecast.expected_home_goals,
		       forecast.expected_away_goals, forecast.probabilities,
		       observation.provider_code, NULLIF(observation.provider_status, ''),
		       observation.match_minute, observation.added_time, observation.period,
		       observation.observed_at, COALESCE(observation.stale_after < clock_timestamp(), false),
               CASE WHEN observation.stale_after IS NULL THEN 'UNKNOWN'
                 WHEN observation.stale_after < clock_timestamp() THEN 'STALE' ELSE 'FRESH' END,
		       COALESCE(event_resource.payload->'events', '[]'::jsonb), event_resource.provider_code,
		       ` + rivalryColumns + `,
		       recovery.fixture_id IS NOT NULL, pf.identity_status = 'VERIFIED',
		       COALESCE(recovery.routed, false), COALESCE(recovery.checks, 0),
		       COALESCE(recovery.active, 0), COALESCE(recovery.conflict, false),
		       COALESCE(recovery.identity, false), COALESCE(recovery.window_expired, false),
		       COALESCE(recovery.exhausted, false),
		       coverage.identity_status, coverage.live_provider_bound,
		       COALESCE(event_version.version, 0), observation.stale_after,
		       pf.visibility_status
		FROM football.product_serving_fixtures pf
		JOIN football.product_competitions pc ON pc.competition_id = pf.competition_id
		JOIN football.product_teams ht ON ht.team_id = pf.home_team_id
		JOIN football.product_teams at ON at.team_id = pf.away_team_id
		LEFT JOIN LATERAL (
			SELECT f.forecast_id, f.expected_home_goals, f.expected_away_goals, f.probabilities
			FROM football.product_prematch_forecasts f WHERE f.fixture_id = pf.fixture_id
			ORDER BY f.created_at DESC,f.forecast_id DESC LIMIT 1
		) forecast ON true
        CROSS JOIN LATERAL (
            SELECT CASE WHEN forecast.forecast_id IS NULL AND pf.forecast_availability='FORECAST_AVAILABLE'
                THEN 'SOURCE_DATA_INCOMPLETE' ELSE pf.forecast_availability END AS forecast_availability
        ) availability
		LEFT JOIN LATERAL (
			SELECT live.provider_code, live.provider_status, live.canonical_status,
			       live.home_score, live.away_score, live.match_minute, live.added_time,
			       live.period, live.last_fetched_at AS observed_at, live.stale_after
			FROM football.product_provider_fixture_observations live
			WHERE live.canonical_fixture_id = pf.fixture_id
			  AND live.canonical_status = pf.status
			  AND live.home_score IS NOT DISTINCT FROM pf.home_score
			  AND live.away_score IS NOT DISTINCT FROM pf.away_score
			ORDER BY ` + liveObservationOrder + `
			LIMIT 1
		) observation ON true
		` + servedResourceJoin("event_resource", "NORMALIZED_EVENTS", "events") + `
		` + rivalryJoin + `
		LEFT JOIN LATERAL (
			SELECT r.*
			FROM (SELECT 1 WHERE pf.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
			                AND pf.kickoff_at < clock_timestamp() - interval '4 hours') overdue
			JOIN LATERAL (` + recoverySignalSQL + `) r ON true
		) recovery ON true
		LEFT JOIN LATERAL (
			-- Score diagnostics only for in-play fixtures still missing a score.
			SELECT pf.identity_status, EXISTS (
				SELECT 1 FROM football.product_provider_fixture_observations bound
				WHERE bound.canonical_fixture_id = pf.fixture_id
				  AND bound.provider_code IN ('fotmob','pitchapi')
			) AS live_provider_bound
			WHERE COALESCE(observation.home_score, pf.home_score) IS NULL
			  AND COALESCE(observation.canonical_status, pf.status) IN ('LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
			LIMIT 1
		) coverage ON true
		LEFT JOIN football.product_event_entities event_version
		  ON event_version.entity_type = 'fixture' AND event_version.entity_id = pf.fixture_id
		WHERE ((pf.kickoff_at >= $1 AND pf.kickoff_at < $2
		        AND to_char(pf.kickoff_at AT TIME ZONE 'UTC','HH24:MI:SS.US') <> '23:59:59.999999'
		        /*DAY_WINDOWS*/)
		       OR pf.kickoff_at = $3::timestamptz)
		  AND NULLIF(lower(btrim(pc.season_label)), '') <> 'unknown'
`
	query = strings.Replace(query, "FROM football.product_serving_fixtures pf", "FROM "+relation+" pf", 1)
	// A date-only stamp is not an instant: it belongs to its calendar date in every
	// zone, never to the next local day (#910).
	args, windowClause := fixtureDayArgs(filters)
	query = strings.Replace(query, "/*DAY_WINDOWS*/", windowClause, 1)
	if filters.CompetitionID != "" {
		var compID pgtype.UUID
		if err := compID.Scan(filters.CompetitionID); err == nil {
			args = append(args, compID)
			query += fmt.Sprintf(" AND pc.competition_id = football.product_competition_root($%d)", len(args))
		} else {
			query = addFilter(query, &args, "pc.competition_id::text", filters.CompetitionID)
		}
	}
	query = addFilter(query, &args, "COALESCE(pc.geographic_scope, pc.country)", filters.Country)
	query = addFilter(query, &args, "pc.continent", filters.Continent)
	query = addFilter(query, &args, "availability.forecast_availability", filters.ForecastAvailability)
	if len(filters.FixtureIDs) > 0 {
		args = append(args, filters.FixtureIDs)
		query += fmt.Sprintf(" AND pf.fixture_id = ANY($%d::uuid[])", len(args))
	}
	rivalryFilter, err := rivalryFilterSQL(filters.Rivalry)
	if err != nil {
		return nil, err
	}
	query += rivalryFilter
	query += " ORDER BY pc.continent, COALESCE(pc.geographic_scope, pc.country), pc.name, pf.kickoff_at, pf.fixture_id"
	rows, err := querier.Query(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	groups := []FixtureGroup{}
	indexes := map[string]int{}
	now := time.Now()
	for rows.Next() {
		competition, fixture, signals, err := scanFixture(rows)
		if err != nil {
			return nil, err
		}
		fixture.LifecycleState, fixture.RecoveryBlocker = lifecycleState(fixture.Status, fixture.KickoffAt, now, signals.recovery)
		fixture.ScoreAvailability = scoreAvailability(fixture, now, signals.identityStatus, signals.liveProviderBound)
		index, exists := indexes[competition.ID]
		if !exists {
			index = len(groups)
			indexes[competition.ID] = index
			groups = append(groups, FixtureGroup{Competition: competition, Fixtures: []Fixture{}})
		}
		groups[index].Fixtures = append(groups[index].Fixtures, fixture)
	}
	if err := validateFixtureRoute(ctx, querier, relation, rows.Err()); err != nil {
		return nil, err
	}
	if err := store.attachFixtureHighProbabilitySummaries(ctx, querier, groups); err != nil {
		return nil, err
	}
	if err := store.attachFixtureStandings(ctx, querier, groups); err != nil {
		return nil, err
	}
	return groups, nil
}

func (store *PostgresProductStore) LiveFixture(ctx context.Context, fixtureID string) (LiveMatch, error) {
	var item LiveMatch
	var comp Competition
	var kickoffAt time.Time
	var roundName *string
	var eventsJSON, statisticsJSON []byte
	var scoreProvider, scoreMatchID, eventProvider, eventMatchID, statsProvider, statsMatchID *string
	var scoreObserved, scoreFetched, eventObserved, eventFetched, statsObserved, statsFetched *time.Time
	var scoreStale, eventStale, statsStale *bool
	var scoreUpdated *time.Time
	err := store.pool.QueryRow(ctx, `
		SELECT pf.fixture_id::text, pf.status,
		       pc.competition_id::text, pc.name, pc.competition_type, pc.season_label,
		       pf.kickoff_at, pf.round_name,
		       home.team_id::text, home.name, home.crest_url,
		       away.team_id::text, away.name, away.crest_url,
		       COALESCE(score.home_score, pf.home_score), COALESCE(score.away_score, pf.away_score),
		       score.match_minute, score.added_time, score.period,
		       score.provider_code, score.provider_match_id, score.observed_at, score.last_fetched_at,
		       CASE WHEN score.stale_after IS NULL THEN NULL ELSE score.stale_after < clock_timestamp() END,
		       COALESCE(events.payload->'events', '[]'::jsonb),
		       events.provider_code, events.provider_match_id, events.observed_at, events.last_fetched_at,
		       CASE WHEN events.last_fetched_at IS NULL THEN NULL ELSE events.last_fetched_at < clock_timestamp() - interval '3 minutes' END,
		       COALESCE(stats.payload->'statistics', '[]'::jsonb),
		       stats.provider_code, stats.provider_match_id, stats.observed_at, stats.last_fetched_at,
		       CASE WHEN stats.last_fetched_at IS NULL THEN NULL ELSE stats.last_fetched_at < clock_timestamp() - interval '3 minutes' END,
            EXISTS (SELECT 1 FROM football.product_provider_resource_observations held
                WHERE held.canonical_fixture_id=pf.fixture_id
                AND held.resource_type IN ('NORMALIZED_EVENTS','NORMALIZED_STATISTICS')
                AND NOT EXISTS (SELECT 1 FROM football.product_uncontested_provider_resources eligible
                    WHERE eligible.resource_observation_id=held.resource_observation_id)),
            score.source_updated_at,
            EXISTS (SELECT 1 FROM football.product_provider_fixture_observations held
                WHERE held.canonical_fixture_id=pf.fixture_id
                  AND held.canonical_status=pf.status
                  AND (held.home_score,held.away_score) IS DISTINCT FROM (pf.home_score,pf.away_score)
                  AND held.home_score IS NOT NULL AND held.away_score IS NOT NULL
                  AND (held.match_minute IS NULL OR score.match_minute IS NULL
                       OR held.match_minute > score.match_minute
                       OR (held.match_minute=score.match_minute AND
                           (held.added_time IS NULL OR score.added_time IS NULL OR held.added_time>=score.added_time)))
                  AND NOT COALESCE((held.provider_code=score.provider_code
                      AND held.source_updated_at<=held.observed_at
                      AND score.source_updated_at<=score.observed_at
                      AND held.source_updated_at<score.source_updated_at), false)
            )
		FROM football.product_effective_fixtures pf
		JOIN football.product_competitions pc ON pc.competition_id = pf.competition_id
		JOIN football.product_teams home ON home.team_id = pf.home_team_id
		JOIN football.product_teams away ON away.team_id = pf.away_team_id
		LEFT JOIN LATERAL (
			SELECT live.* FROM football.product_provider_fixture_observations live
			WHERE live.canonical_fixture_id = pf.fixture_id
			  AND live.canonical_status = pf.status
			  AND live.home_score IS NOT DISTINCT FROM pf.home_score
			  AND live.away_score IS NOT DISTINCT FROM pf.away_score
			ORDER BY `+liveObservationOrder+` LIMIT 1
		) score ON true
		`+servedResourceJoin("events", "NORMALIZED_EVENTS", "events")+`
		`+servedResourceJoin("stats", "NORMALIZED_STATISTICS", "statistics")+`
		WHERE pf.fixture_id::text = $1`, fixtureID,
	).Scan(
		&item.FixtureID, &item.Status,
		&comp.ID, &comp.Name, &comp.Type, &comp.Season,
		&kickoffAt, &roundName,
		&item.Home.ID, &item.Home.Name, &item.Home.CrestURL,
		&item.Away.ID, &item.Away.Name, &item.Away.CrestURL,
		&item.HomeScore, &item.AwayScore, &item.MatchMinute, &item.AddedTime, &item.Period,
		&scoreProvider, &scoreMatchID, &scoreObserved, &scoreFetched, &scoreStale,
		&eventsJSON, &eventProvider, &eventMatchID, &eventObserved, &eventFetched, &eventStale,
		&statisticsJSON, &statsProvider, &statsMatchID, &statsObserved, &statsFetched, &statsStale,
		&item.ResourceIdentityConflict, &scoreUpdated, &item.ScoreConflict,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return LiveMatch{}, errProductNotFound
	}
	if err != nil {
		return LiveMatch{}, err
	}
	if err := json.Unmarshal(eventsJSON, &item.Events); err != nil {
		return LiveMatch{}, err
	}
	if err := json.Unmarshal(statisticsJSON, &item.Statistics); err != nil {
		return LiveMatch{}, err
	}
	attachEventTeams(item.Events, item.Home.ID, item.Away.ID, valueOrEmpty(eventProvider))
	item.ScoreSource = liveScoreSource(scoreProvider, scoreMatchID, scoreObserved, scoreFetched, scoreStale, scoreUpdated, item.MatchMinute)
	item.EventSource = liveSource(eventProvider, eventMatchID, eventObserved, eventFetched, eventStale)
	item.StatsSource = liveSource(statsProvider, statsMatchID, statsObserved, statsFetched, statsStale)
	item.Availability = map[string]bool{
		"score":      item.HomeScore != nil && item.AwayScore != nil,
		"events":     len(item.Events) > 0,
		"statistics": len(item.Statistics) > 0,
	}
	item.Partial = item.ScoreConflict || item.ResourceIdentityConflict || !item.Availability["score"] || !item.Availability["events"] || !item.Availability["statistics"]
	singleGroup := []FixtureGroup{{
		Competition: comp,
		Fixtures: []Fixture{{
			ID:        item.FixtureID,
			KickoffAt: kickoffAt,
			Status:    item.Status,
			Home:      item.Home,
			Away:      item.Away,
			Round:     roundName,
		}},
	}}
	if err := store.attachFixtureStandings(ctx, store.pool, singleGroup); err != nil {
		return LiveMatch{}, err
	}
	item.Home = singleGroup[0].Fixtures[0].Home
	item.Away = singleGroup[0].Fixtures[0].Away
	return item, nil
}

func liveScoreSource(provider, matchID *string, observed, fetched *time.Time, stale *bool, updated *time.Time, minute *int) *LiveSource {
	source := liveSource(provider, matchID, observed, fetched, stale)
	if source == nil {
		return nil
	}
	source.SourceUpdatedAt = updated
	source.OrderingBasis = "UNKNOWN"
	if minute != nil {
		source.OrderingBasis = "MATCH_CLOCK"
	} else if updated != nil && !updated.After(*observed) {
		source.OrderingBasis = "PROVIDER_TIMESTAMP"
	}
	return source
}

func liveSource(provider, matchID *string, observed, fetched *time.Time, stale *bool) *LiveSource {
	if provider == nil || matchID == nil || observed == nil || fetched == nil {
		return nil
	}
	freshness := "UNKNOWN"
	if stale != nil {
		freshness = "FRESH"
		if *stale {
			freshness = "STALE"
		}
	}
	return &LiveSource{Freshness: freshness, Provider: *provider, ProviderMatchID: *matchID, ObservedAt: *observed, LastFetchedAt: *fetched, Stale: stale != nil && *stale}
}

func valueOrEmpty(value *string) string {
	if value == nil {
		return ""
	}
	return *value
}

func attachEventTeams(events []LiveEvent, homeID, awayID, provider string) {
	for index := range events {
		events[index].Provider = provider
		if events[index].TeamSide == nil {
			continue
		}
		var teamID string
		switch *events[index].TeamSide {
		case "HOME":
			teamID = homeID
		case "AWAY":
			teamID = awayID
		default:
			continue
		}
		events[index].TeamID = &teamID
	}
}

func (store *PostgresProductStore) FixtureContext(ctx context.Context, fixtureID string) (MatchContext, error) {
	var resolvedFixtureID, competitionID string
	var kickoffAt, knowledgeCutoff time.Time
	var payload []byte
	var digest *string
	err := store.pool.QueryRow(ctx, `
        WITH resolved AS (
            SELECT COALESCE(
                (SELECT s.successor_fixture_id FROM football.product_fixture_successors s WHERE s.member_fixture_id = $1::uuid),
                (SELECT d.successor_fixture_id FROM football.deleted_fixtures d WHERE d.fixture_id = $1::uuid),
                $1::uuid
            ) AS fixture_id
        )
        SELECT f.fixture_id::text,
               football.product_competition_root(f.competition_id)::text,
               f.kickoff_at,
               LEAST(f.kickoff_at,statement_timestamp()),report.record_bytes,report.record_sha256
        FROM resolved res
        JOIN football.product_fixtures f ON f.fixture_id = res.fixture_id
        CROSS JOIN LATERAL (SELECT football.public_context_source_v2(f.fixture_id) AS value) source
        LEFT JOIN LATERAL (
            -- A form-policy-v1 report for the current source wins. Until one is
            -- rebuilt, the report for the current pre-policy source is served;
            -- it has no form object and reports RECENT_FORM_POLICY_UNKNOWN.
            SELECT r.record_bytes,r.record_sha256 FROM football.product_read_reports r
            WHERE r.report_kind='CONTEXT' AND r.scope_id=f.fixture_id AND r.horizon='LATEST'
              AND r.source_fingerprint IN (
                  encode(sha256(convert_to(source.value::text,'UTF8')),'hex'),
                  encode(sha256(convert_to(football.public_context_source(f.fixture_id)::text,'UTF8')),'hex'))
            ORDER BY r.source_fingerprint=encode(sha256(convert_to(source.value::text,'UTF8')),'hex') DESC,
                     r.source_observed_at DESC,r.registered_at DESC,r.input_sha256 LIMIT 1
        ) report ON true`, fixtureID).Scan(
		&resolvedFixtureID, &competitionID, &kickoffAt, &knowledgeCutoff, &payload, &digest)
	if err != nil {
		return MatchContext{}, productQueryError(err)
	}
	var item MatchContext
	if err := decodeReadReport(payload, digest, &item); err != nil {
		return item, err
	}
	if item.FixtureID != resolvedFixtureID {
		return MatchContext{}, errors.New("stored context report identity mismatch")
	}
	standings, err := store.standingsAt(ctx, competitionID, kickoffAt)
	if err != nil {
		return MatchContext{}, err
	}
	item.Standings = standings
	item.DataStatus = map[string]bool{
		"recent_form": len(item.HomeForm) > 0 && len(item.AwayForm) > 0,
		"h2h":         len(item.H2H) > 0, "standings": len(standings) > 0,
		"team_stats": len(item.HomeForm) > 0 && len(item.AwayForm) > 0,
	}
	if err := store.addLiveContext(ctx, &item, kickoffAt, knowledgeCutoff); err != nil {
		return MatchContext{}, err
	}
	if err := store.enrichFormMatchStats(ctx, &item, knowledgeCutoff); err != nil {
		return MatchContext{}, err
	}
	return item, nil
}

type formMatchStats struct {
	htHomeGoals     *int
	htAwayGoals     *int
	htHomeCorners   *int
	htAwayCorners   *int
	ftHomeCorners   *int
	ftAwayCorners   *int
	ftCornersPeriod string
	homeYellowCards *int
	awayYellowCards *int
	yellowPeriod    string
	homeRedCards    *int
	awayRedCards    *int
	redPeriod       string
}

func (store *PostgresProductStore) enrichFormMatchStats(ctx context.Context, item *MatchContext, cutoff time.Time) error {
	seen := make(map[string]struct{})
	var ids []string
	for _, list := range [][]FormMatch{item.HomeForm, item.AwayForm} {
		for _, match := range list {
			if match.FixtureID == "" {
				continue
			}
			if _, ok := seen[match.FixtureID]; !ok {
				seen[match.FixtureID] = struct{}{}
				ids = append(ids, match.FixtureID)
			}
		}
	}
	if len(ids) == 0 {
		return nil
	}

	byFixture := make(map[string]*formMatchStats, len(ids))
	ensure := func(id string) *formMatchStats {
		s, ok := byFixture[id]
		if !ok {
			s = &formMatchStats{}
			byFixture[id] = s
		}
		return s
	}

	htRows, err := store.pool.Query(ctx, `
		SELECT DISTINCT ON (o.canonical_fixture_id)
			o.canonical_fixture_id::text, o.home_score, o.away_score
		FROM football.product_provider_fixture_observations o
		JOIN football.source_snapshots snap ON snap.id = o.source_snapshot_id
		WHERE o.canonical_fixture_id = ANY($1::uuid[])
		  AND o.period = 'HT'
		  AND o.home_score IS NOT NULL
		  AND o.away_score IS NOT NULL
		  AND o.observed_at <= $2
		  AND snap.status = 'validated'
		  AND NOT EXISTS (
			SELECT 1
			FROM football.product_provider_fixture_observations other
			JOIN football.source_snapshots osnap ON osnap.id = other.source_snapshot_id
			WHERE other.canonical_fixture_id = o.canonical_fixture_id
			  AND other.period = 'HT'
			  AND other.home_score IS NOT NULL
			  AND other.away_score IS NOT NULL
			  AND other.observed_at <= $2
			  AND osnap.status = 'validated'
			  AND (other.home_score, other.away_score) IS DISTINCT FROM (o.home_score, o.away_score)
		  )
		ORDER BY o.canonical_fixture_id, coalesce(o.source_updated_at, o.observed_at) DESC, o.observed_at DESC, o.observation_id DESC`,
		ids, cutoff)
	if err != nil {
		return err
	}
	defer htRows.Close()
	for htRows.Next() {
		var fid string
		var homeScore, awayScore int
		if err := htRows.Scan(&fid, &homeScore, &awayScore); err != nil {
			return err
		}
		s := ensure(fid)
		s.htHomeGoals = &homeScore
		s.htAwayGoals = &awayScore
	}
	if err := htRows.Err(); err != nil {
		return err
	}

	statRows, err := store.pool.Query(ctx, `
		SELECT latest.fixture_id, latest.metric, latest.period, latest.home_value, latest.away_value
		FROM (
			SELECT DISTINCT ON (d.fixture_id, d.metric, d.period)
				d.fixture_id::text AS fixture_id, d.metric, d.period, d.disposition,
				d.home_value::int AS home_value, d.away_value::int AS away_value
			FROM football.fixture_statistic_decisions d
			WHERE d.fixture_id = ANY($1::uuid[])
			  AND d.metric IN ('corners', 'yellow_cards', 'red_cards')
			  AND d.period IN ('FIRST_HALF', 'FULL_MATCH', 'REGULATION_90')
			  AND d.decided_at <= $2
			  AND d.known_at <= $2
			ORDER BY d.fixture_id, d.metric, d.period, d.decided_at DESC, d.decision_id DESC
		) latest
		WHERE latest.disposition IN ('ACCEPTED', 'SINGLE_SOURCE')
		  AND latest.home_value IS NOT NULL
		  AND latest.away_value IS NOT NULL`,
		ids, cutoff)
	if err != nil {
		return err
	}
	defer statRows.Close()
	for statRows.Next() {
		var fid, metric, period string
		var homeVal, awayVal int
		if err := statRows.Scan(&fid, &metric, &period, &homeVal, &awayVal); err != nil {
			return err
		}
		s := ensure(fid)
		h, a := homeVal, awayVal
		switch metric {
		case "corners":
			if period == "FIRST_HALF" {
				s.htHomeCorners = &h
				s.htAwayCorners = &a
			} else if period == "FULL_MATCH" || s.ftCornersPeriod != "FULL_MATCH" {
				s.ftHomeCorners = &h
				s.ftAwayCorners = &a
				s.ftCornersPeriod = period
			}
		case "yellow_cards":
			if period == "FULL_MATCH" || (period == "REGULATION_90" && s.yellowPeriod != "FULL_MATCH") {
				s.homeYellowCards = &h
				s.awayYellowCards = &a
				s.yellowPeriod = period
			}
		case "red_cards":
			if period == "FULL_MATCH" || (period == "REGULATION_90" && s.redPeriod != "FULL_MATCH") {
				s.homeRedCards = &h
				s.awayRedCards = &a
				s.redPeriod = period
			}
		}
	}
	if err := statRows.Err(); err != nil {
		return err
	}

	applyStats := func(list []FormMatch) {
		for idx := range list {
			s := byFixture[list[idx].FixtureID]
			if s == nil {
				continue
			}
			list[idx].HTHomeGoals = s.htHomeGoals
			list[idx].HTAwayGoals = s.htAwayGoals
			list[idx].HTHomeCorners = s.htHomeCorners
			list[idx].HTAwayCorners = s.htAwayCorners
			list[idx].FTHomeCorners = s.ftHomeCorners
			list[idx].FTAwayCorners = s.ftAwayCorners
			list[idx].HomeYellowCards = s.homeYellowCards
			list[idx].AwayYellowCards = s.awayYellowCards
			list[idx].HomeRedCards = s.homeRedCards
			list[idx].AwayRedCards = s.awayRedCards
		}
	}
	applyStats(item.HomeForm)
	applyStats(item.AwayForm)
	return nil
}

func (store *PostgresProductStore) ForecastHistory(ctx context.Context, fixtureID string) ([]ForecastRevision, error) {
	rows, err := store.pool.Query(ctx, `
		SELECT f.forecast_id::text, lineage.fixture_id::text, f.created_at, f.football_cutoff,
		       f.knowledge_cutoff, f.forecast_horizon, f.supersedes_forecast_id::text,
		       f.model_algorithm_version, f.model_artifact_sha256,
		       f.predictive_input_snapshot_sha256, f.context_snapshot_sha256,
		       f.revision_reason_codes, f.new_information_ids, f.expected_home_goals,
		       f.expected_away_goals, f.probabilities, f.score_matrix,
		       COALESCE(f.score_matrix_version, 'legacy-compact-index-v1'), f.payload_sha256
		FROM football.product_forecast_lineage lineage
		JOIN football.product_forecasts f ON f.forecast_id = lineage.forecast_id
		WHERE lineage.fixture_id::text = $1 AND f.model_label = 'MVP_FORECAST'
		ORDER BY f.created_at, f.forecast_id`, fixtureID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []ForecastRevision{}
	for rows.Next() {
		var item ForecastRevision
		var reasons, information, probabilities, scoreMatrix []byte
		var expectedHomeGoals, expectedAwayGoals float64
		var scoreMatrixVersion string
		if err := rows.Scan(
			&item.ForecastID, &item.FixtureID, &item.IssuedAt, &item.FootballCutoff,
			&item.KnowledgeCutoff, &item.ForecastHorizon, &item.SupersedesForecastID,
			&item.ModelID, &item.ArtifactSHA256, &item.PredictiveInputSnapshotSHA256,
			&item.ContextSnapshotSHA256, &reasons, &information, &expectedHomeGoals,
			&expectedAwayGoals, &probabilities, &scoreMatrix, &scoreMatrixVersion, &item.PayloadSHA256,
		); err != nil {
			return nil, err
		}
		if err := json.Unmarshal(reasons, &item.RevisionReasonCodes); err != nil {
			return nil, err
		}
		if err := json.Unmarshal(information, &item.NewInformationIDs); err != nil {
			return nil, err
		}
		var probabilityValues map[string]float64
		var scoreValues []map[string]any
		if err := json.Unmarshal(probabilities, &probabilityValues); err != nil {
			return nil, err
		}
		if err := json.Unmarshal(scoreMatrix, &scoreValues); err != nil {
			return nil, err
		}
		item.ProbabilityPayload = map[string]any{
			"expected_home_goals":  expectedHomeGoals,
			"expected_away_goals":  expectedAwayGoals,
			"probabilities":        probabilityValues,
			"score_matrix":         scoreValues,
			"score_matrix_version": scoreMatrixVersion,
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

func (store *PostgresProductStore) Forecast(ctx context.Context, fixtureID, forecastID string) (Forecast, error) {
	var item Forecast
	var probabilities, matrix []byte
	err := store.pool.QueryRow(ctx, `
		SELECT f.forecast_id::text, lineage.fixture_id::text, f.model_label,
		       f.model_algorithm_version, f.created_at, f.football_cutoff, f.knowledge_cutoff,
		       f.knowledge_mode, f.expected_home_goals, f.expected_away_goals, f.probabilities,
		       f.score_matrix, f.publication_mode,
		       COALESCE(f.score_matrix_version, 'legacy-compact-index-v1')
		FROM football.product_forecast_lineage lineage
		JOIN football.product_forecasts f ON f.forecast_id = lineage.forecast_id
		WHERE $1 IN (lineage.fixture_id::text, lineage.origin_fixture_id::text)
		  AND lineage.forecast_id::text = $2`, fixtureID, forecastID,
	).Scan(
		&item.ID, &item.FixtureID, &item.ModelLabel, &item.ModelAlgorithm,
		&item.CreatedAt, &item.FootballCutoff, &item.KnowledgeCutoff, &item.KnowledgeMode,
		&item.ExpectedHomeGoals, &item.ExpectedAwayGoals, &probabilities, &matrix,
		&item.PublicationMode, &item.ScoreMatrixVersion,
	)
	if err != nil {
		return Forecast{}, productQueryError(err)
	}
	if err := json.Unmarshal(probabilities, &item.Probabilities); err != nil {
		return Forecast{}, err
	}
	if err := json.Unmarshal(matrix, &item.ScoreMatrix); err != nil {
		return Forecast{}, err
	}
	return item, nil
}

func (store *PostgresProductStore) Standings(ctx context.Context, competitionID string) ([]StandingRow, error) {
	return store.standingsAt(ctx, competitionID, time.Date(9999, 1, 1, 0, 0, 0, 0, time.UTC))
}

func (store *PostgresProductStore) standingsAt(
	ctx context.Context, competitionID string, cutoff time.Time,
) ([]StandingRow, error) {
	rows, err := store.pool.Query(ctx, `
		WITH dedup AS (
			SELECT DISTINCT ON (s.stage, s.group_name, football.product_team_merge_at(s.team_id, statement_timestamp()))
			       s.position,
			       t.team_id::text AS team_id,
			       t.name,
			       s.played, s.won, s.drawn, s.lost,
			       s.goals_for, s.goals_against, s.goal_difference, s.points,
			       s.source_provider_code,
			       s.stage, s.group_name
			FROM football.product_standings s
			-- A provider table names the team its mapping held; serve the team it is now,
			-- so a merge shows the club once and a reversal restores the team it named.
			JOIN football.product_teams t
			  ON t.team_id = football.product_team_merge_at(s.team_id, statement_timestamp())
			WHERE s.competition_id = football.product_competition_root($1::uuid) AND s.updated_at < $2
			ORDER BY s.stage,
			         s.group_name,
			         football.product_team_merge_at(s.team_id, statement_timestamp()),
			         (s.source_provider_code <> 'matchforge_results') DESC,
			         s.updated_at DESC,
			         s.position ASC
		)
		SELECT position, team_id, name, played, won, drawn, lost,
		       goals_for, goals_against, goal_difference, points, source_provider_code
		FROM dedup
		ORDER BY stage, group_name, position`, competitionID, cutoff)
	if err != nil {
		return nil, err
	}
	items, err := scanStandingRows(rows)
	if err != nil || len(items) > 0 {
		return items, err
	}
	// When product_standings has been refreshed past cutoff (e.g. a FINISHED fixture),
	// fall back to the latest COMPLETE snapshot captured at or before cutoff.
	snapRows, err := store.pool.Query(ctx, `
		WITH latest_snaps AS (
			SELECT DISTINCT ON (sn.stage, sn.group_name)
			       sn.snapshot_id, sn.stage, sn.group_name, sn.source_provider_code
			FROM football.product_standings_snapshots sn
			WHERE sn.competition_id = football.product_competition_root($1::uuid)
			  AND sn.validation_status = 'COMPLETE'
			  AND sn.captured_at <= $2
			ORDER BY sn.stage,
			         sn.group_name,
			         (sn.source_provider_code <> 'matchforge_results') DESC,
			         sn.captured_at DESC,
			         sn.snapshot_id DESC
		),
		dedup AS (
			SELECT DISTINCT ON (ls.stage, ls.group_name, football.product_team_merge_at(e.team_id, statement_timestamp()))
			       e.position,
			       t.team_id::text AS team_id,
			       t.name,
			       e.played, e.won, e.drawn, e.lost,
			       e.goals_for, e.goals_against, e.goal_difference, e.points,
			       ls.source_provider_code,
			       ls.stage, ls.group_name
			FROM latest_snaps ls
			JOIN football.product_standings_snapshot_entries e ON e.snapshot_id = ls.snapshot_id
			JOIN football.product_teams t
			  ON t.team_id = football.product_team_merge_at(e.team_id, statement_timestamp())
			ORDER BY ls.stage,
			         ls.group_name,
			         football.product_team_merge_at(e.team_id, statement_timestamp()),
			         e.position ASC
		)
		SELECT position, team_id, name, played, won, drawn, lost,
		       goals_for, goals_against, goal_difference, points, source_provider_code
		FROM dedup
		ORDER BY stage, group_name, position`, competitionID, cutoff)
	if err != nil {
		return nil, err
	}
	return scanStandingRows(snapRows)
}

func scanStandingRows(rows pgx.Rows) ([]StandingRow, error) {
	defer rows.Close()
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (StandingRow, error) {
		var item StandingRow
		err := row.Scan(
			&item.Position, &item.TeamID, &item.Team, &item.Played, &item.Won,
			&item.Drawn, &item.Lost, &item.GoalsFor, &item.GoalsAgainst,
			&item.GoalDifference, &item.Points, &item.SourceProvider,
		)
		item.Basis, item.Rules = standingMeaning(item.SourceProvider)
		return item, err
	})
}

func filterSortAndPaginatePerformances(items []Performance, filters PerformanceFilters) PerformancePage {
	filtered := make([]Performance, 0, len(items))
	for _, item := range items {
		if performanceMatchesFilter(item, filters) {
			filtered = append(filtered, item)
		}
	}
	sort.Slice(filtered, func(i, j int) bool { return performanceLess(filtered[i], filtered[j]) })
	return paginatePerformances(filtered, filters.Page, filters.PageSize)
}

func paginatePerformances(items []Performance, page, pageSize int) PerformancePage {
	totalItems := len(items)
	totalPages := 0
	if totalItems > 0 {
		totalPages = (totalItems + pageSize - 1) / pageSize
		if page > totalPages {
			page = totalPages
		}
	} else {
		page = 1
	}
	start := (page - 1) * pageSize
	end := min(start+pageSize, totalItems)
	pageItems := items[start:end]
	if pageItems == nil {
		pageItems = []Performance{}
	}
	return PerformancePage{
		Performance: pageItems,
		Pagination: Pagination{
			Page: page, PageSize: pageSize, TotalItems: totalItems, TotalPages: totalPages,
		},
	}
}

func (store *PostgresProductStore) addLiveContext(
	ctx context.Context,
	item *MatchContext,
	kickoffAt, knowledgeCutoff time.Time,
) error {
	availability, provenance, err := store.availabilityContext(
		ctx, item.FixtureID, kickoffAt, knowledgeCutoff,
	)
	if err != nil {
		return err
	}
	lineups, lineupProvenance, err := store.lineupContext(
		ctx, item.FixtureID, kickoffAt, knowledgeCutoff,
	)
	if err != nil {
		return err
	}
	item.Availability = availability
	item.ContextProvenance = append(provenance, lineupProvenance...)
	assignLineups(item, lineups)
	item.ContextMissingness = contextMissingness(item, len(availability), len(item.CoachContext))
	item.DataStatus["availability"] = len(availability) > 0
	item.DataStatus["predicted_lineup"] = len(item.PredictedLineups) > 0
	item.DataStatus["confirmed_lineup"] = len(item.ConfirmedLineups) > 0
	item.DataStatus["coach_context"] = len(item.CoachContext) == 2
	item.DataStatus["rest_context"] = len(item.RestContext) == 2
	return nil
}

func assignLineups(item *MatchContext, lineups []LineupContext) {
	item.PredictedLineups = []LineupContext{}
	item.ConfirmedLineups = []LineupContext{}
	for _, lineup := range lineups {
		if lineup.Mode == "CONFIRMED" {
			item.ConfirmedLineups = append(item.ConfirmedLineups, lineup)
		} else if lineup.Mode == "PREDICTED_REPEAT_XI" {
			item.PredictedLineups = append(item.PredictedLineups, lineup)
		}
	}
}

func contextMissingness(item *MatchContext, availabilityCount, coachCount int) []string {
	missingness := []string{}
	if availabilityCount == 0 {
		missingness = append(missingness, "AVAILABILITY_UNVERIFIED")
	}
	if len(item.PredictedLineups) == 0 {
		missingness = append(missingness, "PREDICTED_LINEUP_UNAVAILABLE")
	}
	if len(item.ConfirmedLineups) == 0 {
		missingness = append(missingness, "CONFIRMED_LINEUP_UNAVAILABLE")
	}
	if coachCount < 2 {
		missingness = append(missingness, "COACH_CONTEXT_INCOMPLETE")
	}
	return append(missingness, formMissingness(item.Form)...)
}

// formMissingness reports why served form may not be current or verified. Five
// entries alone never prove the form is correct.
func formMissingness(form *FormContext) []string {
	if form == nil {
		return []string{"RECENT_FORM_POLICY_UNKNOWN"}
	}
	codes := map[string]string{
		"STALE":              "RECENT_FORM_STALE",
		"RESULT_PENDING":     "RECENT_FORM_RESULT_PENDING",
		"UNQUALIFIED_RESULT": "RECENT_FORM_UNVERIFIED",
		"ORDER_AMBIGUOUS":    "RECENT_FORM_ORDER_AMBIGUOUS",
		"SCORE_CONFLICT":     "RECENT_FORM_SCORE_CONFLICT",
	}
	seen := map[string]bool{}
	result := []string{}
	for _, team := range []TeamForm{form.Home, form.Away} {
		window, ok := team.Windows[form.DefaultWindow]
		if !ok {
			continue
		}
		if window.Coverage != "COMPLETE" && !seen["RECENT_FORM_INCOMPLETE"] {
			seen["RECENT_FORM_INCOMPLETE"] = true
			result = append(result, "RECENT_FORM_INCOMPLETE")
		}
		for _, flag := range window.Flags {
			if code, ok := codes[flag]; ok && !seen[code] {
				seen[code] = true
				result = append(result, code)
			}
		}
	}
	sort.Strings(result)
	return result
}

func (store *PostgresProductStore) availabilityContext(
	ctx context.Context, fixtureID string, kickoffAt, knowledgeCutoff time.Time,
) ([]AvailabilityContext, []ContextProvenance, error) {
	rows, err := store.pool.Query(ctx, `
		SELECT DISTINCT ON (team_id, provider_player_id, availability_type)
		       team_id::text, canonical_player_id::text, provider_player_id,
		       availability_type, availability_state, reason, observed_at, known_at,
		       provider, source_snapshot_id::text, source_checksum
		FROM football.product_availability_observations
		WHERE fixture_id::text = $1 AND observed_at < $2 AND known_at <= $3
		ORDER BY team_id, provider_player_id, availability_type,
		         known_at DESC, observed_at DESC, observation_id DESC`,
		fixtureID, kickoffAt, knowledgeCutoff)
	if err != nil {
		return nil, nil, err
	}
	defer rows.Close()
	items := []AvailabilityContext{}
	provenance := []ContextProvenance{}
	for rows.Next() {
		var item AvailabilityContext
		var sourceID, checksum string
		if err := rows.Scan(
			&item.TeamID, &item.PlayerID, &item.ProviderPlayerID, &item.Type, &item.State,
			&item.Reason, &item.ObservedAt, &item.KnownAt, &item.Provider, &sourceID, &checksum,
		); err != nil {
			return nil, nil, err
		}
		if knowledgeCutoff.Sub(item.ObservedAt) > 4*time.Hour {
			item.State = "AVAILABILITY_UNVERIFIED"
		}
		items = append(items, item)
		provenance = append(provenance, ContextProvenance{
			Provider: item.Provider, SourceSnapshotID: sourceID,
			SourceChecksum: checksum, KnownAt: item.KnownAt,
		})
	}
	return items, provenance, rows.Err()
}

func (store *PostgresProductStore) lineupContext(
	ctx context.Context, fixtureID string, kickoffAt, knowledgeCutoff time.Time,
) ([]LineupContext, []ContextProvenance, error) {
	rows, err := store.pool.Query(ctx, `
		SELECT lineup_observation_id::text, team_id::text, lineup_mode, formation,
		       coach_id::text, prediction_confidence, coach_context,
		       supersedes_predicted_lineup_id::text, observed_at, known_at,
		       provider, source_snapshot_id::text, source_checksum
		FROM (
			SELECT observation.*, row_number() OVER (
				PARTITION BY team_id, lineup_mode
				ORDER BY known_at DESC, observed_at DESC, lineup_observation_id DESC
			) AS position
			FROM football.product_lineup_observations observation
			WHERE fixture_id::text = $1 AND observed_at < $2 AND known_at <= $3
		) latest WHERE position = 1
		ORDER BY team_id, lineup_mode`, fixtureID, kickoffAt, knowledgeCutoff)
	if err != nil {
		return nil, nil, err
	}
	defer rows.Close()
	items := []LineupContext{}
	provenance := []ContextProvenance{}
	for rows.Next() {
		var item LineupContext
		var provider, sourceID, checksum string
		if err := rows.Scan(
			&item.ID, &item.TeamID, &item.Mode, &item.Formation, &item.CoachID,
			&item.PredictionConfidence, &item.CoachContext, &item.SupersedesPredictedID,
			&item.ObservedAt, &item.KnownAt, &provider, &sourceID, &checksum,
		); err != nil {
			return nil, nil, err
		}
		players, err := store.lineupPlayers(ctx, item.ID)
		if err != nil {
			return nil, nil, err
		}
		item.Players = players
		items = append(items, item)
		provenance = append(provenance, ContextProvenance{
			Provider: provider, SourceSnapshotID: sourceID,
			SourceChecksum: checksum, KnownAt: item.KnownAt,
		})
	}
	return items, provenance, rows.Err()
}

func (store *PostgresProductStore) lineupPlayers(
	ctx context.Context, lineupID string,
) ([]LineupPlayerContext, error) {
	rows, err := store.pool.Query(ctx, `
		SELECT canonical_player_id::text, provider_player_id, role, position,
		       normalized_position, grid_position, availability_state,
		       selection_reason, replaced_player_id::text, replacement_reason,
		       preference_score, historical_start_count, slot_status
		FROM football.product_lineup_players
		WHERE lineup_observation_id::text = $1 ORDER BY slot_order`, lineupID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (LineupPlayerContext, error) {
		var item LineupPlayerContext
		err := row.Scan(
			&item.PlayerID, &item.ProviderPlayerID, &item.Role, &item.Position,
			&item.NormalizedPosition, &item.GridPosition, &item.AvailabilityState,
			&item.SelectionReason, &item.ReplacedPlayerID, &item.ReplacementReason,
			&item.PreferenceScore, &item.HistoricalStartCount, &item.SlotStatus,
		)
		return item, err
	})
}

func scanCompetition(row pgx.CollectableRow) (Competition, error) {
	var item Competition
	var sourceJSON []byte
	err := row.Scan(
		&item.ID, &item.Name, &item.Country, &item.Continent, &item.Division,
		&item.Type, &item.Season, &item.Availability.Fixtures,
		&item.Availability.Results, &item.Availability.Standings, &item.Availability.H2H,
		&item.Availability.Forecast, &item.Availability.XG, &item.Availability.TeamStats,
		&item.AvailabilityStatus, &sourceJSON,
	)
	if err == nil {
		err = json.Unmarshal(sourceJSON, &item.Sources)
	}
	return item, err
}

// fixtureSignals carries the evidence the Fixtures loop needs to derive the
// presentation fields with one clock: result recovery for an overdue fixture and
// live-score coverage for an in-play one without a score.
type fixtureSignals struct {
	recovery          *RecoverySignal
	identityStatus    *string
	liveProviderBound *bool
}

func scanFixture(row pgx.Row) (Competition, Fixture, fixtureSignals, error) {
	var competition Competition
	var fixture Fixture
	var sourceJSON, probabilities, eventJSON []byte
	var eventProvider *string
	var forecastID *string
	var homeMean, awayMean *float64
	var overdue bool
	var recovery RecoverySignal
	var signals fixtureSignals
	var rivalry rivalryRow
	var visibility string
	err := row.Scan(
		&competition.ID, &competition.Name, &competition.Country, &competition.Continent,
		&competition.Division, &competition.Type, &competition.Season,
		&competition.Availability.Fixtures, &competition.Availability.Results,
		&competition.Availability.Standings, &competition.Availability.H2H,
		&competition.Availability.Forecast, &competition.Availability.XG,
		&competition.Availability.TeamStats, &competition.AvailabilityStatus, &sourceJSON,
		&fixture.ID, &fixture.KickoffAt, &fixture.Status,
		&fixture.Home.ID, &fixture.Home.Name, &fixture.Home.CrestURL,
		&fixture.Away.ID, &fixture.Away.Name, &fixture.Away.CrestURL,
		&fixture.HomeScore, &fixture.AwayScore, &fixture.ResultScoreBasis, &fixture.Venue, &fixture.Round,
		&fixture.ForecastAvailability, &forecastID, &homeMean, &awayMean, &probabilities,
		&fixture.Provider, &fixture.ProviderStatus, &fixture.MatchMinute, &fixture.AddedTime,
		&fixture.Period, &fixture.LastSuccessfulUpdate, &fixture.Stale, &fixture.Freshness,
		&eventJSON, &eventProvider,
		&rivalry.ID, &rivalry.Name, &rivalry.Kind, &rivalry.Types, &rivalry.Summary,
		&overdue, &recovery.Verified, &recovery.Routed, &recovery.Checks, &recovery.Active,
		&recovery.Conflict, &recovery.Identity, &recovery.Window, &recovery.Exhausted,
		&signals.identityStatus, &signals.liveProviderBound,
		&fixture.Version, &fixture.StaleAfter, &visibility,
	)
	if err == nil {
		err = decodeFixture(&competition, &fixture, sourceJSON, forecastID, homeMean, awayMean, probabilities, eventJSON, eventProvider)
	}
	if err != nil {
		return Competition{}, Fixture{}, fixtureSignals{}, err
	}
	fixture.Rivalry = rivalry.value()
	if visibility != "SERVED" {
		fixture.Visibility = visibility
	}
	fixture.GoalScoringOutlook = deriveFixtureGoalScoringOutlook(fixture)
	if overdue {
		signals.recovery = &recovery
	}
	return competition, fixture, signals, nil
}

func decodeFixture(competition *Competition, fixture *Fixture, sourceJSON []byte, forecastID *string,
	homeMean, awayMean *float64, probabilities, eventJSON []byte, eventProvider *string) error {
	if err := json.Unmarshal(sourceJSON, &competition.Sources); err != nil {
		return err
	}
	if forecastID != nil && homeMean != nil && awayMean != nil {
		forecast := &ForecastSummary{ID: *forecastID, ExpectedHomeGoals: *homeMean, ExpectedAwayGoals: *awayMean}
		if err := json.Unmarshal(probabilities, &forecast.Probabilities); err != nil {
			return err
		}
		fixture.Forecast = forecast
	}
	var events []LiveEvent
	if err := json.Unmarshal(eventJSON, &events); err != nil {
		return err
	}
	attachEventTeams(events, fixture.Home.ID, fixture.Away.ID, valueOrEmpty(eventProvider))
	fixture.GoalScorers = verifiedGoals(events)
	return nil
}

func verifiedGoals(events []LiveEvent) []LiveEvent {
	goals := []LiveEvent{}
	for _, event := range events {
		if event.Type == "GOAL" && !event.Disallowed {
			goals = append(goals, event)
		}
	}
	return goals
}

func addFilter(query string, args *[]any, column, value string) string {
	if value == "" {
		return query
	}
	*args = append(*args, value)
	return query + fmt.Sprintf(" AND %s = $%d", column, len(*args))
}

func addPredictionDateRange(query string, args *[]any, filters ExternalPredictionFilters) string {
	if !filters.DateFrom.IsZero() {
		*args = append(*args, filters.DateFrom)
		query += fmt.Sprintf(" AND ep.prediction_date >= $%d", len(*args))
	}
	if !filters.DateTo.IsZero() {
		*args = append(*args, filters.DateTo)
		query += fmt.Sprintf(" AND ep.prediction_date <= $%d", len(*args))
	}
	return query
}

func performanceMatchesFilter(item Performance, filters PerformanceFilters) bool {
	return item.Forecasts >= filters.MinimumForecasts &&
		(filters.Rating == "" || item.Rating == filters.Rating)
}

func performanceLess(left, right Performance) bool {
	if left.Continent != right.Continent {
		return left.Continent < right.Continent
	}
	if left.Country != right.Country {
		return left.Country < right.Country
	}
	if left.League != right.League {
		return left.League < right.League
	}
	return left.CompetitionID < right.CompetitionID
}

func productQueryError(err error) error {
	if errors.Is(err, pgx.ErrNoRows) {
		return errProductNotFound
	}
	return err
}

func floatPointer(value float64) *float64 { return &value }

// rivalryJoin attaches display-only registry membership through canonical team
// ids. It needs the aliases pf (fixture) and pc (competition).
const rivalryJoin = `LEFT JOIN LATERAL football.fixture_rivalry(
		pf.home_team_id, pf.away_team_id, pf.kickoff_at, pc.competition_type, pc.name) rivalry ON true`

const rivalryColumns = `rivalry.rivalry_id, rivalry.name, rivalry.display_kind, rivalry.rivalry_types, rivalry.summary`

type rivalryRow struct {
	ID, Name, Kind, Summary *string
	Types                   []string
}

func (row rivalryRow) value() *FixtureRivalry {
	if row.ID == nil || row.Name == nil || row.Kind == nil || row.Summary == nil {
		return nil
	}
	return &FixtureRivalry{ID: *row.ID, Name: *row.Name, Kind: *row.Kind, Types: row.Types, Summary: *row.Summary}
}

// calculatedStandingsProvider marks tables MatchForge built from its own
// eligible results when no provider table was available.
const calculatedStandingsProvider = "matchforge_results"

// standingMeaning says what a stored table can be trusted for. A calculated
// table assumes three points for a win and one for a draw and orders ties by
// goal difference and goals scored; it knows no deductions, head-to-head or
// competition-specific tie breaks, splits or play-offs, so its rules are
// unverified. A provider table is reported as the provider published it.
func standingMeaning(provider string) (basis, rules string) {
	if provider == calculatedStandingsProvider {
		return "CALCULATED_FROM_RESULTS", "DEFAULT_POINTS_UNVERIFIED_RULES"
	}
	return "PROVIDER_TABLE", "PROVIDER_REPORTED"
}
