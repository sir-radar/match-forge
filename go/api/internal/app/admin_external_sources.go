package app

import (
	"context"
	"fmt"
	"net/http"
	"strings"
	"unicode/utf8"

	"github.com/jackc/pgx/v5"
)

type ExternalSourceRegistry struct {
	Sources    []ExternalPredictionSource `json:"sources"`
	Pagination Pagination                 `json:"pagination"`
	Registered int                        `json:"registered"`
	Active     int                        `json:"active"`
	Paused     int                        `json:"paused"`
	Retired    int                        `json:"retired"`
	Pending    int                        `json:"pending"`
	Attention  int                        `json:"attention"`
	Enabled    int                        `json:"enabled"`
}

type externalSourceReader interface {
	Query(context.Context, string, ...any) (pgx.Rows, error)
}

const externalSourceRegistryMatches = `strpos(lower(concat_ws(' ',name,base_url,source_code)), lower($1))>0 OR $1=''`

func addExternalSourceScope(query string, args *[]any, alias string, codes []string) string {
	*args = append(*args, codes)
	return query + fmt.Sprintf(" AND %s.source_code=ANY($%d)", alias, len(*args))
}

func (store *PostgresProductStore) ExternalSourceRegistry(ctx context.Context, search string, filters ExternalPredictionFilters) (ExternalSourceRegistry, error) {
	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		return ExternalSourceRegistry{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	registry, err := readExternalSourceRegistry(ctx, tx, search, filters)
	if err != nil {
		return registry, err
	}
	return registry, tx.Commit(ctx)
}

func readExternalSourceRegistry(ctx context.Context, tx pgx.Tx, search string, filters ExternalPredictionFilters) (ExternalSourceRegistry, error) {
	registry := ExternalSourceRegistry{Sources: []ExternalPredictionSource{}}
	var total int
	err := tx.QueryRow(ctx, `SELECT count(*),count(*) FILTER (WHERE adapter_status='ENABLED'),
		count(*) FILTER (WHERE `+externalSourceRegistryMatches+`),
		count(*) FILTER (WHERE lifecycle='ACTIVE'),
		count(*) FILTER (WHERE lifecycle='PAUSED'),
		count(*) FILTER (WHERE lifecycle='RETIRED'),
		count(*) FILTER (WHERE lifecycle IN ('DRAFT','CONFIGURING')),
		count(*) FILTER (WHERE lifecycle='CUSTOM_ADAPTER_REQUIRED'
		  OR automated_access_status IN ('TECHNICALLY_UNAVAILABLE','AUTH_REQUIRED','PAID_ONLY','PARSER_BROKEN'))
		FROM football.external_prediction_sources
		LEFT JOIN football.external_source_settings USING(source_code)`, search).
		Scan(&registry.Registered, &registry.Enabled, &total, &registry.Active,
			&registry.Paused, &registry.Retired, &registry.Pending, &registry.Attention)
	if err != nil {
		return registry, err
	}
	registry.Pagination = externalPagination(total, filters.Page, filters.PageSize)
	if total == 0 {
		return registry, nil
	}
	codes, err := externalSourceCodes(ctx, tx, search, registry.Pagination)
	if err != nil {
		return registry, err
	}
	registry.Sources, err = readExternalSourceMetrics(ctx, tx, filters, codes)
	return registry, err
}

func externalSourceCodes(ctx context.Context, tx pgx.Tx, search string, pagination Pagination) ([]string, error) {
	rows, err := tx.Query(ctx, `SELECT source_code FROM football.external_prediction_sources
		WHERE `+externalSourceRegistryMatches+` ORDER BY name,source_code LIMIT $2 OFFSET $3`,
		search, pagination.PageSize, (pagination.Page-1)*pagination.PageSize)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, pgx.RowTo[string])
}

func (application *App) externalSourceRegistry(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	filters, err := externalFilters(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	search := strings.TrimSpace(request.URL.Query().Get("q"))
	if utf8.RuneCountInString(search) > 120 {
		application.publicError(response, http.StatusBadRequest, "source search must be at most 120 characters")
		return
	}
	registry, err := application.product.ExternalSourceRegistry(request.Context(), search, ExternalPredictionFilters{
		Date: filters.Date, Page: filters.Page, PageSize: filters.PageSize,
	})
	application.respondProduct(response, registry, err)
}
