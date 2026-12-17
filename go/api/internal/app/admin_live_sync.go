package app

import (
	"context"
	"encoding/json"
	"net/http"
	"time"
)

// LiveSyncProviders is the P05-02 provider monitoring view. Every metric reads an
// existing owner: refresh state, provider observations, mapping decisions, sync
// runs, request budgets and result recovery. A metric the provider does not
// record is null (unknown), never zero.
type LiveSyncProviders struct {
	Window        string                 `json:"window"`
	ObservedAt    time.Time              `json:"observed_at"`
	Checkpoint    string                 `json:"checkpoint,omitempty"`
	Configuration map[string]interface{} `json:"configuration"`
	Providers     json.RawMessage        `json:"providers"`
	Delivery      json.RawMessage        `json:"delivery"`
}

type liveSyncSnapshot struct {
	providers json.RawMessage
	delivery  json.RawMessage
}

type liveSyncReader interface {
	LiveSyncProviders(context.Context, time.Duration) (liveSyncSnapshot, error)
}

// API-Football writes observations and mapping decisions just like the other operational providers.
const liveDeliverySampleLimit = 5000

const liveSyncProvidersSQL = `
WITH providers(provider_code, sync_type, observes) AS (
    VALUES ('fotmob','FOTMOB_SYNC',true),('pitchapi','PITCHAPI_SYNC',true),
           ('soccerway','SOCCERWAY_LIVE',true),('soccervital','SOCCERVITAL_LIVE',true),
           ('btfscores','BTFSCORES_LIVE',true),('api_football','MVP_SYNC',true)
), since AS (SELECT clock_timestamp() - make_interval(secs => $1) AS at),
soccerway_runs AS (
    SELECT status, finished_at, summary->>'ended' AS ended,
           lead(started_at) OVER (ORDER BY started_at,run_id) AS next_start
    FROM football.product_sync_runs CROSS JOIN since
    WHERE sync_type='SOCCERWAY_LIVE' AND requested_at>=since.at AND started_at IS NOT NULL
), soccerway_handoffs AS (
    SELECT extract(epoch FROM next_start-finished_at) AS seconds FROM soccerway_runs
    WHERE status='SUCCEEDED' AND ended='SESSION_LIMIT' AND next_start>=finished_at
), recent_events AS (
    SELECT entity_type, changes, recorded_at, published_at
    FROM football.product_events ORDER BY event_id DESC LIMIT $2::int
), fixture_publications AS (
    SELECT extract(epoch FROM published_at-recorded_at) AS seconds
    FROM recent_events CROSS JOIN since
    WHERE entity_type='fixture' AND changes && ARRAY['score','status']
      AND recorded_at>=since.at AND published_at IS NOT NULL
), fixture_backlog AS (
    SELECT count(*) AS pending, min(recorded_at) AS oldest
    FROM football.product_events
    WHERE stream_offset IS NULL AND entity_type='fixture' AND changes && ARRAY['score','status']
)
SELECT COALESCE(jsonb_agg(jsonb_build_object(
  'provider', p.provider_code,
  'refresh', (SELECT CASE WHEN count(*) = 0 THEN NULL ELSE jsonb_build_object(
        'tracked_resources', count(*), 'last_attempt_at', max(r.last_attempt_at),
        'last_success_at', max(r.last_success_at),
        'next_attempt_at', min(r.next_attempt_at) FILTER (WHERE r.next_attempt_at > clock_timestamp() AND r.next_attempt_at < 'infinity'),
        'failing_resources', count(*) FILTER (WHERE r.last_error IS NOT NULL),
        'cooling_down', count(*) FILTER (WHERE r.last_error IS NOT NULL AND r.next_attempt_at > clock_timestamp())) END
      FROM football.product_provider_refresh_state r WHERE r.provider_code = p.provider_code),
  'observations', CASE WHEN p.observes THEN (SELECT jsonb_build_object(
        'last_new_observation_at', max(o.observed_at), 'last_fetched_at', max(o.last_fetched_at),
        'new_observations', count(*) FILTER (WHERE o.observed_at >= since.at),
        'fixtures_seen', count(DISTINCT o.provider_match_id) FILTER (WHERE o.last_fetched_at >= since.at),
        'unmatched_fixtures', count(DISTINCT o.provider_match_id) FILTER (WHERE o.last_fetched_at >= since.at AND o.canonical_fixture_id IS NULL),
        'match_state_changes', count(*) FILTER (WHERE o.observed_at >= since.at AND o.canonical_fixture_id IS NOT NULL
            AND o.canonical_status IN ('LIVE','HALF_TIME','FINISHED','SUSPENDED','INTERRUPTED')))
      FROM football.product_provider_fixture_observations o
      WHERE o.provider_code = p.provider_code AND o.last_fetched_at >= least(since.at, clock_timestamp() - interval '30 days')) END,
  'associations', CASE WHEN p.observes THEN COALESCE((SELECT jsonb_object_agg(d.disposition, d.n) FROM (
        SELECT disposition, count(*) AS n FROM football.product_provider_mapping_decisions m
        WHERE m.provider_code = p.provider_code AND m.observed_at >= since.at GROUP BY disposition) d), '{}'::jsonb) END,
  'runs', (SELECT jsonb_build_object('sync_type', p.sync_type,
        'succeeded', count(*) FILTER (WHERE s.status = 'SUCCEEDED'), 'failed', count(*) FILTER (WHERE s.status = 'FAILED'),
        'cancelled', count(*) FILTER (WHERE s.status = 'CANCELLED'), 'active', count(*) FILTER (WHERE s.status IN ('QUEUED','RUNNING')),
        'last_finished_at', max(s.finished_at), 'last_succeeded_at', max(s.finished_at) FILTER (WHERE s.status = 'SUCCEEDED'),
        'last_heartbeat_at', max(s.heartbeat_at) FILTER (WHERE s.status = 'RUNNING'))
      FROM football.product_sync_runs s
      WHERE s.sync_type = p.sync_type AND (s.requested_at >= since.at OR s.status IN ('QUEUED','RUNNING'))),
  'live_snapshots', CASE WHEN p.provider_code = 'pitchapi' THEN (SELECT CASE WHEN count(*) = 0 THEN NULL ELSE jsonb_build_object(
        'runs', count(*), 'requests', sum((l->>'requests')::int), 'successful', sum((l->>'successful')::int),
        'accepted', sum((l->>'accepted')::int), 'refused', sum((l->>'refused')::int),
        'canonical_updates', sum((l->>'canonical_updates')::int), 'rate_limited', sum((l->>'rate_limited')::int),
        'failed', sum((l->>'failed')::int), 'stale_snapshots', sum((l->>'stale_snapshots')::int),
        'max_snapshot_age_seconds', max((l->>'max_snapshot_age_seconds')::int),
        'skipped_fotmob_fresh', sum(COALESCE((l->>'skipped_fotmob_fresh')::int, 0)),
        'fallback_polls', sum(COALESCE((SELECT sum(value::int) FROM jsonb_each_text(COALESCE(l->'fallback_reasons', '{}'::jsonb))), 0))) END
      FROM football.product_sync_runs s CROSS JOIN LATERAL (SELECT s.summary->'live_snapshots' AS l) live
      WHERE s.sync_type = 'PITCHAPI_SYNC' AND s.requested_at >= since.at
        AND jsonb_typeof(live.l) = 'object' AND (live.l->>'enabled')::boolean) END,
  'live_sessions', CASE WHEN p.provider_code = 'soccerway' THEN (SELECT CASE WHEN count(*) = 0 THEN NULL ELSE jsonb_build_object(
        'sessions', count(*), 'session_seconds', round(sum(COALESCE((s.summary->>'session_seconds')::numeric, 0))),
        'change_requests', sum((s.summary->>'change_requests')::int),
        'failed_requests', sum(COALESCE((s.summary->>'failed_requests')::int, 0)),
        'listing_rereads', sum(COALESCE((s.summary->>'listing_rereads')::int, 0)),
        'canonical_updates', sum(COALESCE((s.summary->>'canonical_updates')::int, 0)),
        'max_covered_fixtures', max((s.summary->>'covered_fixtures')::int),
        'max_discovery_candidates', max((s.summary->>'discovery_candidates')::int),
        'newly_mapped', sum((s.summary->>'newly_mapped')::int),
        'change_lag_p50_seconds', percentile_cont(0.5) WITHIN GROUP (ORDER BY (s.summary->>'change_lag_p50_seconds')::numeric),
        'change_lag_p95_seconds', max((s.summary->>'change_lag_p95_seconds')::int),
        'poll_interval_target_seconds', max((s.summary->>'poll_interval_target_seconds')::numeric),
        'poll_interval_p95_seconds', max((s.summary->>'poll_interval_p95_seconds')::int),
        'cadence_breaches', count(*) FILTER (WHERE (s.summary->>'cadence_breach')::boolean),
        'housekeeping_deferred', sum(COALESCE((s.summary->>'housekeeping_deferred')::int, 0))) END
      FROM football.product_sync_runs s
      WHERE s.sync_type = 'SOCCERWAY_LIVE' AND s.requested_at >= since.at
        AND jsonb_typeof(s.summary) = 'object' AND s.summary ? 'change_requests') END,
  'live_reliability', CASE WHEN p.provider_code='soccerway' AND EXISTS (SELECT 1 FROM soccerway_runs) THEN (
      SELECT jsonb_build_object(
          'handoffs', count(*),
          'handoff_p50_seconds', round(percentile_cont(0.5) WITHIN GROUP (ORDER BY seconds)::numeric, 2),
          'handoff_p95_seconds', round(percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds)::numeric, 2),
          'handoff_max_seconds', round(max(seconds), 2),
          'ends', (SELECT coalesce(jsonb_object_agg(ended,n),'{}'::jsonb)
                   FROM (SELECT ended,count(*) AS n FROM soccerway_runs
                         WHERE ended IS NOT NULL GROUP BY ended) outcomes))
      FROM soccerway_handoffs) END,
  'fixture_discovery', CASE WHEN p.provider_code = 'soccerway' THEN (
      SELECT COALESCE(jsonb_object_agg(attempts.reason, attempts.count), '{}'::jsonb) FROM (
        SELECT d.reason, count(*) FROM football.product_soccerway_fixture_discovery d
        WHERE d.last_attempt_at >= since.at GROUP BY d.reason
      ) attempts) END,
  'discrepancies', CASE WHEN p.observes THEN (SELECT jsonb_build_object(
        'open', count(*) FILTER (WHERE d.resolved_at IS NULL),
        'score_conflicts', count(*) FILTER (WHERE d.kind = 'SCORE_CONFLICT' AND d.detected_at >= since.at),
        'contradicted_finals', count(*) FILTER (WHERE d.kind = 'FINAL_CONTRADICTED' AND d.detected_at >= since.at),
        'last_detected_at', max(d.detected_at))
      FROM football.product_live_score_discrepancies d
      WHERE d.incoming_provider_code = p.provider_code
        AND (d.resolved_at IS NULL OR d.detected_at >= since.at)) END,
  'post_match', CASE WHEN p.provider_code = 'soccervital' THEN (SELECT jsonb_build_object(
        'last_succeeded_at', max(r.finished_at) FILTER (WHERE r.status = 'SUCCEEDED'),
        'last_matchday', (array_agg(r.summary->>'matchday' ORDER BY r.requested_at DESC)
                          FILTER (WHERE r.status = 'SUCCEEDED'))[1],
        'last_run', (array_agg(jsonb_build_object('status', r.status, 'finished_at', r.finished_at,
            'error_message', r.error_message, 'stopped', r.summary->>'stopped',
            'competitions_examined', (r.summary->>'competitions_examined')::int,
            'matches_discovered', (r.summary->>'matches_discovered')::int,
            'matches_processed', (r.summary->>'matches_processed')::int,
            'matches_incomplete', (r.summary->>'matches_incomplete')::int,
            'matches_failed', (r.summary->>'matches_failed')::int,
            'events_stored', (r.summary->>'events_stored')::int,
            'statistics_stored', (r.summary->>'statistics_stored')::int,
            'backlog', (r.summary->>'backlog')::int,
            'expired_matches', (r.summary->>'expired_matches')::int)
          ORDER BY r.requested_at DESC))[1])
      FROM football.product_sync_runs r
      WHERE r.sync_type = 'SOCCERVITAL_SYNC' AND r.parameters->>'mode' = 'post_match') END,
  'quota', (SELECT jsonb_build_object('window_date', b.window_date, 'requests_used', b.requests_used,
        'remaining_requests', b.remaining_requests, 'exhausted', b.exhausted,
        'deferred_until', CASE WHEN b.deferred_until > clock_timestamp() THEN b.deferred_until END)
      FROM football.provider_request_budgets b WHERE b.provider_code = p.provider_code
      ORDER BY b.window_date DESC LIMIT 1),
  'recovery', COALESCE((SELECT jsonb_object_agg(x.outcome, x.n) FROM (
        SELECT s.outcome, count(*) AS n FROM football.product_result_recovery_state s
        JOIN football.product_fixtures f USING (fixture_id)
        WHERE s.provider_code = p.provider_code
          AND f.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED') GROUP BY s.outcome) x), '{}'::jsonb)
) ORDER BY p.provider_code), '[]'::jsonb),
(SELECT jsonb_build_object(
    'sample_limit', $2::int,
    'publications', count(*) FILTER (WHERE seconds>=0),
    'clock_skew', count(*) FILTER (WHERE seconds<0),
    'p50_seconds', round((percentile_cont(0.5) WITHIN GROUP (ORDER BY seconds)
                            FILTER (WHERE seconds>=0))::numeric, 3),
    'p95_seconds', round((percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds)
                            FILTER (WHERE seconds>=0))::numeric, 3),
    'max_seconds', round(max(seconds) FILTER (WHERE seconds>=0), 3),
    'pending', (SELECT pending FROM fixture_backlog),
    'oldest_pending_seconds', (SELECT round(extract(epoch FROM statement_timestamp()-oldest),3)
                               FROM fixture_backlog))
 FROM fixture_publications)
FROM providers p CROSS JOIN since`

func (runner *CommandSyncRunner) LiveSyncProviders(ctx context.Context, window time.Duration) (liveSyncSnapshot, error) {
	var snapshot liveSyncSnapshot
	err := runner.pool.QueryRow(ctx, liveSyncProvidersSQL, window.Seconds(), liveDeliverySampleLimit).Scan(&snapshot.providers, &snapshot.delivery)
	return snapshot, err
}

func (application *App) liveSyncProviders(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	name := request.URL.Query().Get("window")
	if name == "" {
		name = "24h"
	}
	window, ok := historyWindows[name]
	if !ok {
		application.publicError(response, http.StatusBadRequest, "window must be 1h, 24h, 7d or 30d")
		return
	}
	reader, ok := application.syncRunner.(liveSyncReader)
	if !ok {
		application.writeSyncError(response, errProductUnavailable)
		return
	}
	checkpoint := application.eventCheckpoint(request.Context(), adminSyncScope)
	snapshot, err := reader.LiveSyncProviders(request.Context(), window)
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, LiveSyncProviders{
		Window: name, ObservedAt: time.Now().UTC(), Checkpoint: checkpoint,
		Providers: snapshot.providers, Delivery: snapshot.delivery,
		Configuration: map[string]interface{}{
			"fotmob_enabled":                       application.config.FotMobEnabled,
			"pitchapi_enabled":                     application.config.PitchAPIEnabled,
			"pitchapi_live_enabled":                application.config.PitchAPILiveEnabled,
			"soccerway_enabled":                    application.config.SoccerwayEnabled,
			"soccerway_live_enabled":               application.config.SoccerwayLiveEnabled,
			"soccerway_automatic_backfill_enabled": false,
			"soccervital_enabled":                  application.config.SoccerVitalEnabled,
			"soccervital_live_enabled":             application.config.SoccerVitalLiveEnabled,
			"soccervital_sync_interval_seconds":    int(application.config.SoccerVitalSyncInterval.Seconds()),
			"btfscores_enabled":                    application.config.BTFScoresEnabled,
			"soccerway_manual_backfill_enabled":    application.config.SoccerwayEnabled,
			"soccerway_fixtures_enabled":           application.config.SoccerwayFixturesInterval > 0,
			"soccerway_standings_enabled":          application.config.SoccerwayStandingsInterval > 0,
			"soccerway_backfill_interval":          "0s",
			"operational_sync_interval":            application.config.OperationalSyncInterval.String(),
		},
	})
}
