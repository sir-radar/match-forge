package app

import (
	"context"
	"net/http"
	"time"

	"github.com/jackc/pgx/v5"
)

type ExternalCollectionAttempt struct {
	ID             string         `json:"id"`
	Source         string         `json:"source"`
	SourceCode     string         `json:"source_code"`
	Lifecycle      string         `json:"lifecycle"`
	PredictionDate string         `json:"prediction_date"`
	RecordedAt     time.Time      `json:"recorded_at"`
	Status         string         `json:"status"`
	Attempted      bool           `json:"attempted"`
	Parsed         int            `json:"parsed"`
	Version        *int           `json:"configuration_version"`
	Elapsed        *int           `json:"elapsed_ms"`
	Requests       *int           `json:"requests"`
	ResponseBytes  *int64         `json:"response_bytes"`
	Pages          *int           `json:"pages"`
	Detected       *int           `json:"detected"`
	Accepted       *int           `json:"accepted"`
	Duplicates     *int           `json:"duplicates"`
	Conflicts      *int           `json:"conflicts"`
	Rejected       map[string]int `json:"rejected"`
	Error          *string        `json:"error"`
}

type ExternalCollectionDay struct {
	Day       string `json:"day"`
	Attempted int    `json:"attempted"`
	Succeeded int    `json:"succeeded"`
	Partial   int    `json:"partial"`
	Failed    int    `json:"failed"`
	Skipped   int    `json:"skipped"`
}
type ExternalCollectionActivity struct {
	Daily           []ExternalCollectionDay     `json:"daily"`
	Attempts        []ExternalCollectionAttempt `json:"attempts"`
	Pagination      Pagination                  `json:"pagination"`
	ReadAt          time.Time                   `json:"read_at"`
	Since           time.Time                   `json:"since"`
	Successful      int                         `json:"successful"`
	Partial         int                         `json:"partial"`
	Failed          int                         `json:"failed"`
	Skipped         int                         `json:"skipped"`
	MedianElapsed   *float64                    `json:"median_elapsed_ms"`
	MeasuredElapsed int                         `json:"measured_elapsed"`
	LastSuccess     *time.Time                  `json:"last_success"`
	ActiveRuns      []ExternalActiveRun         `json:"active_runs"`
}

// ExternalActiveRun is a queued or running source job, shown with live
// progress above the history.
type ExternalActiveRun struct {
	ID          string    `json:"run_id"`
	Status      string    `json:"status"`
	Source      string    `json:"source_code"`
	Operation   string    `json:"operation"`
	Date        *string   `json:"prediction_date"`
	RequestedAt time.Time `json:"requested_at"`
}

const externalActivityFrom = ` FROM football.external_prediction_collection_attempts attempt
	JOIN football.external_prediction_sources source USING(source_code)
	WHERE ($1='' OR source_code=$1)`

func (store *PostgresProductStore) ExternalCollectionActivity(ctx context.Context, source string, page, size int) (ExternalCollectionActivity, error) {
	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		return ExternalCollectionActivity{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	activity, err := readExternalCollectionSummary(ctx, tx, source, page, size)
	if err != nil {
		return activity, err
	}
	activity.Attempts, err = readExternalCollectionAttempts(ctx, tx, source, activity.Pagination)
	if err != nil {
		return activity, err
	}
	activity.Daily, err = readExternalCollectionDays(ctx, tx, source, activity.Since, activity.ReadAt)
	if err != nil {
		return activity, err
	}
	activity.ActiveRuns, err = readExternalActiveRuns(ctx, tx, source)
	if err != nil {
		return activity, err
	}
	return activity, tx.Commit(ctx)
}

func readExternalCollectionSummary(ctx context.Context, tx pgx.Tx, source string, page, size int) (ExternalCollectionActivity, error) {
	var activity ExternalCollectionActivity
	var total int
	const recent = `attempt.collected_at BETWEEN transaction_timestamp() - interval '168 hours' AND transaction_timestamp()`
	const success = `attempt.attempted AND attempt.status IN ('ENABLED','NO_PREDICTIONS')`
	err := tx.QueryRow(ctx, `SELECT count(*), transaction_timestamp(), transaction_timestamp() - interval '168 hours',
		count(*) FILTER (WHERE `+recent+` AND `+success+`),
		count(*) FILTER (WHERE `+recent+` AND attempt.attempted AND attempt.status='PARTIAL'),
		count(*) FILTER (WHERE `+recent+` AND attempt.attempted AND attempt.status NOT IN ('ENABLED','NO_PREDICTIONS','PARTIAL')),
		count(*) FILTER (WHERE `+recent+` AND NOT attempt.attempted),
		max(attempt.collected_at) FILTER (WHERE `+success+`),
		percentile_cont(0.5) WITHIN GROUP (ORDER BY elapsed_ms) FILTER (WHERE `+recent+` AND attempt.attempted),
		count(elapsed_ms) FILTER (WHERE `+recent+` AND attempt.attempted)`+externalActivityFrom, source).
		Scan(&total, &activity.ReadAt, &activity.Since, &activity.Successful, &activity.Partial, &activity.Failed, &activity.Skipped, &activity.LastSuccess, &activity.MedianElapsed, &activity.MeasuredElapsed)
	activity.Pagination = externalPagination(total, page, size)
	return activity, err
}

func readExternalCollectionAttempts(ctx context.Context, tx pgx.Tx, source string, pagination Pagination) ([]ExternalCollectionAttempt, error) {
	rows, err := tx.Query(ctx, `SELECT attempt.attempt_id::text,source.name,source_code,
		coalesce((SELECT lifecycle FROM football.external_source_settings WHERE source_code=attempt.source_code),'UNKNOWN'), to_char(attempt.prediction_date,'YYYY-MM-DD'),
		attempt.collected_at,attempt.status,attempt.attempted,attempt.parsed,nullif(attempt.error_message,''),
		attempt.configuration_version,attempt.elapsed_ms,attempt.requests,attempt.response_bytes,
		attempt.pages,attempt.detected,attempt.accepted,attempt.duplicates,attempt.conflicts,attempt.rejected`+
		externalActivityFrom+` ORDER BY attempt.collected_at DESC,attempt.attempt_id DESC LIMIT $2 OFFSET $3`,
		source, pagination.PageSize, (pagination.Page-1)*pagination.PageSize)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (ExternalCollectionAttempt, error) {
		var item ExternalCollectionAttempt
		err := row.Scan(&item.ID, &item.Source, &item.SourceCode, &item.Lifecycle, &item.PredictionDate, &item.RecordedAt, &item.Status, &item.Attempted, &item.Parsed, &item.Error, &item.Version, &item.Elapsed, &item.Requests,
			&item.ResponseBytes, &item.Pages, &item.Detected, &item.Accepted, &item.Duplicates, &item.Conflicts, &item.Rejected)
		return item, err
	})
}

func readExternalCollectionDays(ctx context.Context, tx pgx.Tx, source string, since, end time.Time) ([]ExternalCollectionDay, error) {
	rows, err := tx.Query(ctx, `SELECT to_char(collected_at AT TIME ZONE 'UTC','YYYY-MM-DD') AS day,
	    count(*) FILTER (WHERE attempted),
	    count(*) FILTER (WHERE attempted AND status IN ('ENABLED','NO_PREDICTIONS')),
	    count(*) FILTER (WHERE attempted AND status='PARTIAL'),
	    count(*) FILTER (WHERE attempted AND status NOT IN ('ENABLED','NO_PREDICTIONS','PARTIAL')),
	    count(*) FILTER (WHERE NOT attempted)`+externalActivityFrom+
		` AND collected_at BETWEEN $2 AND $3 GROUP BY day ORDER BY day`, source, since, end)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (ExternalCollectionDay, error) {
		var day ExternalCollectionDay
		err := row.Scan(&day.Day, &day.Attempted, &day.Succeeded, &day.Partial, &day.Failed, &day.Skipped)
		return day, err
	})
}

func (application *App) externalCollectionActivity(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	page, size, err := performancePagination(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	activity, err := application.product.ExternalCollectionActivity(request.Context(), request.URL.Query().Get("source"), page, size)
	application.respondProduct(response, activity, err)
}

func readExternalActiveRuns(ctx context.Context, tx pgx.Tx, source string) ([]ExternalActiveRun, error) {
	rows, err := tx.Query(ctx, `SELECT run_id::text,status,coalesce(parameters->>'source',''),
		coalesce(parameters->>'source_operation','collect'),to_char(requested_date,'YYYY-MM-DD'),requested_at
		FROM football.product_sync_runs
		WHERE sync_type='EXTERNAL_PREDICTIONS' AND status IN ('QUEUED','RUNNING')
		  AND ($1='' OR parameters->>'source'=$1)
		ORDER BY requested_at DESC LIMIT 10`, source)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (ExternalActiveRun, error) {
		var item ExternalActiveRun
		err := row.Scan(&item.ID, &item.Status, &item.Source, &item.Operation, &item.Date, &item.RequestedAt)
		return item, err
	})
}
