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
type ExternalCollectionRecovery struct {
	SourceCode string    `json:"source_code"`
	Date       string    `json:"prediction_date"`
	Status     string    `json:"status"`
	RetryCount int       `json:"retry_count"`
	RetryAt    time.Time `json:"retry_at"`
}

type ExternalCollectionActivity struct {
	Recovery        []ExternalCollectionRecovery `json:"recovery"`
	Daily           []ExternalCollectionDay      `json:"daily"`
	Attempts        []ExternalCollectionAttempt  `json:"attempts"`
	Pagination      Pagination                   `json:"pagination"`
	ReadAt          time.Time                    `json:"read_at"`
	Since           time.Time                    `json:"since"`
	Successful      int                          `json:"successful"`
	Partial         int                          `json:"partial"`
	Failed          int                          `json:"failed"`
	Skipped         int                          `json:"skipped"`
	MedianElapsed   *float64                     `json:"median_elapsed_ms"`
	MeasuredElapsed int                          `json:"measured_elapsed"`
	LastSuccess     *time.Time                   `json:"last_success"`
	ActiveRuns      []ExternalSourceRun          `json:"active_runs"`
	LatestRun       *ExternalSourceRun           `json:"latest_run"`
}

// ExternalSourceRun is the job shown above the source's attempt history.
type ExternalSourceRun struct {
	ID          string    `json:"run_id"`
	Status      string    `json:"status"`
	Source      string    `json:"source_code"`
	Operation   string    `json:"operation"`
	Date        *string   `json:"prediction_date"`
	RequestedAt time.Time `json:"requested_at"`
	Error       *string   `json:"error"`
}

// externalActivityFrom limits attempts to the source ($1) and to the snapshot
// time ($2). Attempts are append-only and stamped when inserted, so later pages
// read with the same snapshot neither repeat nor skip rows when new attempts arrive.
const externalActivityFrom = ` FROM football.external_prediction_collection_attempts attempt
	JOIN football.external_prediction_sources source USING(source_code)
	WHERE ($1='' OR source_code=$1) AND attempt.collected_at <= $2`

// ExternalCollectionActivity reads one page of collection attempts as of asOf,
// or as of the read when asOf is zero. The response's read_at is the snapshot
// time to send back as as_of for further pages.
func (store *PostgresProductStore) ExternalCollectionActivity(ctx context.Context, source string, page, size int, asOf time.Time) (ExternalCollectionActivity, error) {
	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		return ExternalCollectionActivity{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	activity, err := readExternalCollectionSummary(ctx, tx, source, page, size, asOf)
	if err != nil {
		return activity, err
	}
	activity.Attempts, err = readExternalCollectionAttempts(ctx, tx, source, activity.ReadAt, activity.Pagination)
	if err != nil {
		return activity, err
	}
	activity.Daily, err = readExternalCollectionDays(ctx, tx, source, activity.Since, activity.ReadAt)
	if err != nil {
		return activity, err
	}
	activity.Recovery = []ExternalCollectionRecovery{}
	// Recovery is current operational state. Historical pagination keeps its
	// original attempt snapshot and does not attach current actions to it.
	if asOf.IsZero() {
		activity.Recovery, err = readExternalCollectionRecovery(ctx, tx, source, activity.ReadAt)
		if err != nil {
			return activity, err
		}
	}
	err = readExternalSourceRuns(ctx, tx, source, &activity)
	if err != nil {
		return activity, err
	}
	return activity, tx.Commit(ctx)
}

func readExternalCollectionSummary(ctx context.Context, tx pgx.Tx, source string, page, size int, asOf time.Time) (ExternalCollectionActivity, error) {
	var activity ExternalCollectionActivity
	var total int
	if err := tx.QueryRow(ctx, `SELECT transaction_timestamp()`).Scan(&activity.ReadAt); err != nil {
		return activity, err
	}
	if !asOf.IsZero() {
		activity.ReadAt = asOf
	}
	const recent = `attempt.collected_at > $2::timestamptz - interval '168 hours'`
	const success = `attempt.attempted AND attempt.status IN ('ENABLED','NO_PREDICTIONS')`
	err := tx.QueryRow(ctx, `SELECT count(*), $2::timestamptz - interval '168 hours',
		count(*) FILTER (WHERE `+recent+` AND `+success+`),
		count(*) FILTER (WHERE `+recent+` AND attempt.attempted AND attempt.status='PARTIAL'),
		count(*) FILTER (WHERE `+recent+` AND attempt.attempted AND attempt.status NOT IN ('ENABLED','NO_PREDICTIONS','PARTIAL')),
		count(*) FILTER (WHERE `+recent+` AND NOT attempt.attempted),
		max(attempt.collected_at) FILTER (WHERE `+success+`),
		percentile_cont(0.5) WITHIN GROUP (ORDER BY elapsed_ms) FILTER (WHERE `+recent+` AND attempt.attempted),
		count(elapsed_ms) FILTER (WHERE `+recent+` AND attempt.attempted)`+externalActivityFrom, source, activity.ReadAt).
		Scan(&total, &activity.Since, &activity.Successful, &activity.Partial, &activity.Failed, &activity.Skipped, &activity.LastSuccess, &activity.MedianElapsed, &activity.MeasuredElapsed)
	activity.Pagination = externalPagination(total, page, size)
	return activity, err
}

func readExternalCollectionAttempts(ctx context.Context, tx pgx.Tx, source string, asOf time.Time, pagination Pagination) ([]ExternalCollectionAttempt, error) {
	rows, err := tx.Query(ctx, `SELECT attempt.attempt_id::text,source.name,source_code,
		coalesce((SELECT lifecycle FROM football.external_source_settings WHERE source_code=attempt.source_code),'UNKNOWN'), to_char(attempt.prediction_date,'YYYY-MM-DD'),
		attempt.collected_at,attempt.status,attempt.attempted,attempt.parsed,nullif(attempt.error_message,''),
		attempt.configuration_version,attempt.elapsed_ms,attempt.requests,attempt.response_bytes,
		attempt.pages,attempt.detected,attempt.accepted,attempt.duplicates,attempt.conflicts,attempt.rejected`+
		externalActivityFrom+` ORDER BY attempt.collected_at DESC,attempt.attempt_id DESC LIMIT $3 OFFSET $4`,
		source, asOf, pagination.PageSize, (pagination.Page-1)*pagination.PageSize)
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
		` AND collected_at > $3 GROUP BY day ORDER BY day`, source, end, since)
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
	var asOf time.Time
	if value := request.URL.Query().Get("as_of"); value != "" {
		if asOf, err = time.Parse(time.RFC3339Nano, value); err != nil || asOf.After(time.Now().Add(time.Minute)) {
			application.publicError(response, http.StatusBadRequest, "as_of must be an RFC 3339 time that is not in the future")
			return
		}
	}
	activity, err := application.product.ExternalCollectionActivity(request.Context(), request.URL.Query().Get("source"), page, size, asOf)
	application.respondProduct(response, activity, err)
}

func readExternalSourceRuns(ctx context.Context, tx pgx.Tx, source string, activity *ExternalCollectionActivity) error {
	rows, err := tx.Query(ctx, `SELECT run_id::text,status,parameters->>'source',
		coalesce(parameters->>'source_operation','collect'),to_char(requested_date,'YYYY-MM-DD'),requested_at,error_message
		FROM football.product_sync_runs
		WHERE `+sourceSyncRunPredicate+`
		  AND (CASE WHEN $1='' THEN status IN ('QUEUED','RUNNING') ELSE parameters->>'source'=$1 END)
		ORDER BY requested_at DESC,run_id DESC LIMIT CASE WHEN $1='' THEN 10 ELSE 1 END`, source)
	if err != nil {
		return err
	}
	runs, err := pgx.CollectRows(rows, func(row pgx.CollectableRow) (ExternalSourceRun, error) {
		var item ExternalSourceRun
		err := row.Scan(&item.ID, &item.Status, &item.Source, &item.Operation, &item.Date, &item.RequestedAt, &item.Error)
		return item, err
	})
	if err != nil {
		return err
	}
	activity.ActiveRuns = runs
	if source != "" && len(runs) != 0 {
		activity.LatestRun = &runs[0]
		if status := runs[0].Status; status != "QUEUED" && status != "RUNNING" {
			activity.ActiveRuns = []ExternalSourceRun{}
		}
	}
	return nil
}

func readExternalCollectionRecovery(ctx context.Context, tx pgx.Tx, source string, now time.Time) ([]ExternalCollectionRecovery, error) {
	rows, err := tx.Query(ctx, externalCollectionRecovery+`
		SELECT source_code,prediction_date::text,latest,greatest(attempts-1,0),retry_at
		FROM recovery WHERE retry_at IS NOT NULL AND ($2='' OR source_code=$2)
		ORDER BY retry_at,source_code,prediction_date LIMIT 100`, now, source)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (ExternalCollectionRecovery, error) {
		var item ExternalCollectionRecovery
		err := row.Scan(&item.SourceCode, &item.Date, &item.Status, &item.RetryCount, &item.RetryAt)
		return item, err
	})
}
