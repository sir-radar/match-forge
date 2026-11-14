package app

import (
	"context"
	"net/http"
	"time"

	"github.com/jackc/pgx/v5"
)

type ExternalCollectionAttempt struct {
	ID             string    `json:"id"`
	Source         string    `json:"source"`
	PredictionDate string    `json:"prediction_date"`
	RecordedAt     time.Time `json:"recorded_at"`
	Status         string    `json:"status"`
	Attempted      bool      `json:"attempted"`
	Parsed         int       `json:"parsed"`
	Error          *string   `json:"error"`
}

type ExternalCollectionActivity struct {
	Attempts    []ExternalCollectionAttempt `json:"attempts"`
	Pagination  Pagination                  `json:"pagination"`
	ReadAt      time.Time                   `json:"read_at"`
	Since       time.Time                   `json:"since"`
	Successful  int                         `json:"successful"`
	Partial     int                         `json:"partial"`
	Failed      int                         `json:"failed"`
	Skipped     int                         `json:"skipped"`
	LastSuccess *time.Time                  `json:"last_success"`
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
		max(attempt.collected_at) FILTER (WHERE `+success+`)`+externalActivityFrom, source).
		Scan(&total, &activity.ReadAt, &activity.Since, &activity.Successful, &activity.Partial, &activity.Failed, &activity.Skipped, &activity.LastSuccess)
	activity.Pagination = externalPagination(total, page, size)
	return activity, err
}

func readExternalCollectionAttempts(ctx context.Context, tx pgx.Tx, source string, pagination Pagination) ([]ExternalCollectionAttempt, error) {
	rows, err := tx.Query(ctx, `SELECT attempt.attempt_id::text,source.name, to_char(attempt.prediction_date,'YYYY-MM-DD'),
		attempt.collected_at,attempt.status,attempt.attempted,attempt.parsed,attempt.error_message`+
		externalActivityFrom+` ORDER BY attempt.collected_at DESC,attempt.attempt_id DESC LIMIT $2 OFFSET $3`,
		source, pagination.PageSize, (pagination.Page-1)*pagination.PageSize)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (ExternalCollectionAttempt, error) {
		var item ExternalCollectionAttempt
		err := row.Scan(&item.ID, &item.Source, &item.PredictionDate, &item.RecordedAt, &item.Status, &item.Attempted, &item.Parsed, &item.Error)
		return item, err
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
