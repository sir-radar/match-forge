package app

import (
	"context"
	"errors"
	"os"

	"github.com/jackc/pgx/v5"
)

func (application *App) enqueueExternalSourceSchedule(ctx context.Context) {
	if mode := os.Getenv("EXTERNAL_PREDICTION_USAGE_MODE"); mode != "" && mode != "PRIVATE_LOCAL" {
		return
	}
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok {
		return
	}
	request, err := runner.dueExternalSource(ctx)
	if err != nil {
		if !errors.Is(err, pgx.ErrNoRows) && ctx.Err() == nil {
			application.logger.Warn("read external source schedule", "error", err)
		}
		return
	}
	_, err = runner.Start(ctx, request)
	if err != nil && !errors.Is(err, errSyncAlreadyRunning) && ctx.Err() == nil {
		application.logger.Warn("enqueue external source collection", "source", request.ExternalSource, "error", err)
	}
}

func (runner *CommandSyncRunner) dueExternalSource(ctx context.Context) (SyncRequest, error) {
	request := SyncRequest{Type: SyncExternalPredictions, Initiator: "EXTERNAL_SOURCE_SCHEDULE"}
	err := runner.pool.QueryRow(ctx, `WITH scheduled AS (
		SELECT settings.source_code,settings.schedule_hour,settings.reviewed_at,
		    timezone(COALESCE(version.configuration->>'timezone',
		        CASE WHEN settings.source_code='tips1960' THEN 'UTC' ELSE 'Africa/Lagos' END),statement_timestamp()) AS local_now
		FROM football.external_source_settings settings
		LEFT JOIN football.external_source_versions version ON version.source_code=settings.source_code
			AND version.version=settings.approved_version
		WHERE settings.lifecycle='ACTIVE' AND settings.engine IN ('DECLARATIVE','CUSTOM')
		  AND settings.schedule_hour IS NOT NULL
	)
	SELECT scheduled.source_code,scheduled.local_now::date::text
	FROM scheduled
	LEFT JOIN LATERAL (
		SELECT count(*) AS attempts,bool_or(status IN ('ENABLED','NO_PREDICTIONS')) AS completed,
		       max(collected_at) AS last_attempt,
		       max(collected_at) FILTER (WHERE status IN ('ACCESS_DENIED','ROBOTS_DENIED','AUTH_REQUIRED','PAID_ONLY')) AS refused_at
		FROM football.external_prediction_collection_attempts
		WHERE source_code=scheduled.source_code AND prediction_date=scheduled.local_now::date
		  AND (attempted OR status='NOT_YET_PUBLISHED')
	) record ON true
	WHERE extract(hour from scheduled.local_now)>=scheduled.schedule_hour
	  AND NOT EXISTS (
	      SELECT 1 FROM football.product_sync_run_lane_claims claim
	      JOIN football.product_sync_runs run USING (run_id)
	      WHERE claim.lane='EXTERNAL_SOURCE:' || scheduled.source_code
	        AND coalesce(run.heartbeat_at,run.requested_at)>=statement_timestamp()-interval '2 minutes'
	  )
	  AND NOT coalesce(record.completed,false) AND record.attempts<3
	  AND (record.refused_at IS NULL OR scheduled.reviewed_at > record.refused_at)
	  AND (record.last_attempt IS NULL OR record.last_attempt<=statement_timestamp()-interval '30 minutes')
	ORDER BY scheduled.local_now::date,record.last_attempt NULLS FIRST,scheduled.source_code LIMIT 1`).
		Scan(&request.ExternalSource, &request.Date)
	return request, err
}
