package app

import (
	"context"
	"errors"
	"net/http"
	"os"
	"time"

	"github.com/jackc/pgx/v5"
)

func externalCollectionEnabled() bool {
	mode := os.Getenv("EXTERNAL_PREDICTION_USAGE_MODE")
	return mode == "" || mode == "PRIVATE_LOCAL"
}

func (application *App) enqueueExternalSourceSchedule(ctx context.Context) {
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok || !externalCollectionEnabled() {
		return
	}
	if _, err := runner.startExternalCollections(ctx, ""); err != nil && ctx.Err() == nil {
		application.logger.Warn("enqueue external source collection", "error", err)
	}
}

func (runner *CommandSyncRunner) nextExternalCollection(ctx context.Context, retryDate string) (SyncRequest, error) {
	request := SyncRequest{Type: SyncExternalPredictions, Initiator: "EXTERNAL_SOURCE_SCHEDULE"}
	err := runner.pool.QueryRow(ctx, externalCollectionSchedule, time.Now(), retryDate).
		Scan(&request.ExternalSource, &request.Date)
	return request, err
}

// The attempt ledger is the queue. Successful and terminal dates drop out,
// and a restart observes the same retry times and existing lane claims.
const externalCollectionRecovery = `WITH
clock AS (SELECT $1::timestamptz AS now),
active AS (
	SELECT settings.source_code, settings.schedule_hour, settings.reviewed_at,
		timezone(COALESCE(version.configuration->>'timezone',
			CASE WHEN settings.source_code='tips1960' THEN 'UTC' ELSE 'Africa/Lagos' END),clock.now) AS local_now
	FROM football.external_source_settings settings CROSS JOIN clock
	LEFT JOIN football.external_source_versions version ON version.source_code=settings.source_code
		AND version.version=settings.approved_version
	WHERE settings.lifecycle='ACTIVE' AND settings.engine IN ('DECLARATIVE','CUSTOM')
),
source_state AS (
	SELECT active.*, latest.status AS last_status, latest.collected_at AS last_at, latest.operational_error AS last_operational
	FROM active
	LEFT JOIN LATERAL (
		SELECT status,collected_at,operational_error FROM football.external_prediction_collection_attempts
		WHERE source_code=active.source_code AND attempted
		ORDER BY collected_at DESC,attempt_id DESC LIMIT 1
	) latest ON true
),
interrupted AS (
	SELECT run.parameters->>'source' AS source_code, run.requested_date AS prediction_date,
		max(run.finished_at) AS stopped_at
	FROM football.product_sync_runs run
	WHERE run.sync_type='EXTERNAL_PREDICTIONS' AND run.status='FAILED'
	  AND run.error_message='worker lease expired; safe to retry'
	  AND run.requested_date IS NOT NULL AND run.parameters ? 'source'
	  AND NOT run.parameters ? 'source_operation' AND NOT run.parameters ? 'from_date'
	  AND NOT EXISTS (SELECT 1 FROM football.external_prediction_collection_attempts
		WHERE source_code=run.parameters->>'source' AND prediction_date=run.requested_date
		  AND sync_run_id=run.run_id AND attempted)
	GROUP BY 1,2
),
dates AS (
	SELECT state.*, days.prediction_date
	FROM source_state state
	CROSS JOIN LATERAL (
		SELECT state.local_now::date AS prediction_date
		WHERE extract(hour from state.local_now)>=state.schedule_hour
		UNION
		SELECT prediction_date FROM football.external_prediction_collection_attempts
		WHERE source_code=state.source_code AND (attempted OR status='NOT_YET_PUBLISHED')
		  AND (status IN ('TRANSPORT_FAILED','TECHNICALLY_UNAVAILABLE','HTTP_TRANSIENT',
			'RATE_LIMITED','PERSISTENCE_FAILED','NOT_YET_PUBLISHED') OR (status='PARTIAL' AND operational_error))
		UNION
		SELECT prediction_date FROM interrupted WHERE source_code=state.source_code
	) days
),
recovery AS (
	SELECT dates.source_code, dates.prediction_date, record.attempts,
		coalesce(record.latest, CASE WHEN stopped_at IS NOT NULL THEN 'PERSISTENCE_FAILED' END) AS latest,
		greatest(
			CASE WHEN record.latest='NOT_YET_PUBLISHED' THEN record.last_attempt+interval '30 minutes'
				WHEN record.last_attempt IS NOT NULL THEN record.last_attempt+
					interval '30 minutes' * power(2, least(record.attempts-1, 4)) +
					interval '1 second' * mod(abs(hashtext(concat_ws(':',
						dates.source_code,dates.prediction_date,record.attempts))::bigint), 300)
			END,
			CASE WHEN dates.last_status IN ('TRANSPORT_FAILED','TECHNICALLY_UNAVAILABLE','HTTP_TRANSIENT','RATE_LIMITED')
				OR (dates.last_status='PARTIAL' AND dates.last_operational)
				THEN dates.last_at+interval '30 minutes' END,
			stopped_at
		) AS retry_at
	FROM dates
	LEFT JOIN interrupted USING(source_code,prediction_date)
	LEFT JOIN LATERAL (
		SELECT count(*) AS attempts,max(collected_at) AS last_attempt,
			(array_agg(status ORDER BY collected_at DESC,attempt_id DESC))[1] AS latest,
			(array_agg(operational_error ORDER BY collected_at DESC,attempt_id DESC))[1] AS operational_error,
			bool_or(status IN ('ENABLED','NO_PREDICTIONS')) AS completed
		FROM football.external_prediction_collection_attempts attempt
		WHERE attempt.source_code=dates.source_code AND attempt.prediction_date=dates.prediction_date
		  AND (attempted OR status IN ('NOT_YET_PUBLISHED','NO_DATE_PAGE'))
	) record ON true
	WHERE NOT coalesce(record.completed,false)
	  AND dates.prediction_date<=dates.local_now::date
	  AND (record.latest IS NULL OR record.latest IN ('TRANSPORT_FAILED','TECHNICALLY_UNAVAILABLE',
		'HTTP_TRANSIENT','RATE_LIMITED','PERSISTENCE_FAILED','NOT_YET_PUBLISHED')
		OR (record.latest='PARTIAL' AND record.operational_error))
	  AND (dates.last_status IS NULL OR dates.last_status NOT IN ('ACCESS_DENIED','ROBOTS_DENIED','AUTH_REQUIRED','PAID_ONLY')
		OR dates.reviewed_at > dates.last_at)
),
claims AS (
	SELECT lane FROM football.product_sync_run_lane_claims
	JOIN football.product_sync_runs USING (run_id) CROSS JOIN clock
	WHERE lane LIKE 'EXTERNAL_SOURCE:%'
	  AND coalesce(heartbeat_at,requested_at)>=clock.now-interval '2 minutes'
)`

const externalCollectionSchedule = externalCollectionRecovery + `
SELECT recovery.source_code,recovery.prediction_date::text FROM recovery CROSS JOIN clock
WHERE (retry_at IS NULL OR retry_at<=clock.now)
  AND ($2='' OR (recovery.prediction_date::text=$2 AND recovery.latest IS NOT NULL
    AND recovery.latest<>'NOT_YET_PUBLISHED'))
  AND (SELECT count(*) FROM claims)<3
  AND NOT EXISTS (SELECT 1 FROM claims WHERE lane='EXTERNAL_SOURCE:' || recovery.source_code)
ORDER BY (recovery.latest IS NULL) DESC,retry_at NULLS FIRST,recovery.prediction_date,recovery.source_code
LIMIT 1`

func (application *App) retryFailedExternalSources(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	var input externalSourceInput
	if !application.decodeResolution(response, request, &input) ||
		!application.authorizeExternalAction(response, request, &input) {
		return
	}
	if parsed, err := parseSyncDate(input.Date); err != nil || parsed == nil {
		application.publicError(response, http.StatusBadRequest, "Choose a prediction date")
		return
	}
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok || !externalCollectionEnabled() {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	runs, err := runner.startExternalCollections(request.Context(), input.Date)
	if err != nil && len(runs) == 0 {
		application.writeSyncError(response, err)
		return
	}
	if len(runs) == 0 {
		application.publicError(response, http.StatusConflict, "No failed sources are ready to retry for this date")
		return
	}
	application.writeJSON(response, http.StatusAccepted, map[string]any{"runs": runs})
}

func (runner *CommandSyncRunner) startExternalCollections(ctx context.Context, day string) ([]SyncRun, error) {
	runs := []SyncRun{}
	for range 3 {
		request, err := runner.nextExternalCollection(ctx, day)
		if errors.Is(err, pgx.ErrNoRows) {
			break
		}
		if err != nil {
			return runs, err
		}
		if day != "" {
			request.Initiator = "ADMIN"
		}
		run, err := runner.Start(ctx, request)
		if errors.Is(err, errSyncAlreadyRunning) {
			continue
		}
		if err != nil {
			return runs, err
		}
		runs = append(runs, run)
	}
	return runs, nil
}
