package app

import (
	"context"
	"fmt"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/jackc/pgx/v5"
)

type ExternalSourceRuntime struct {
	Engine             string     `json:"engine"`
	Lifecycle          string     `json:"lifecycle"`
	Version            *int       `json:"version"`
	Candidate          *int       `json:"candidate_version"`
	ActivationReady    bool       `json:"activation_ready"`
	Removable          bool       `json:"removable"`
	LastSuccess        *time.Time `json:"last_success"`
	Associated         int        `json:"associated"`
	SettlementEligible int        `json:"settlement_eligible"`
}

type ExternalSourceRegistry struct {
	Sources    []ExternalPredictionSource       `json:"sources"`
	Pagination Pagination                       `json:"pagination"`
	Runtime    map[string]ExternalSourceRuntime `json:"runtime"`
	Registered int                              `json:"registered"`
	Active     int                              `json:"active"`
	Paused     int                              `json:"paused"`
	Retired    int                              `json:"retired"`
	Pending    int                              `json:"pending"`
	Attention  int                              `json:"attention"`
	Enabled    int                              `json:"enabled"`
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
	registry, err := store.readExternalSourceRegistry(ctx, tx, search, filters)
	if err != nil {
		return registry, err
	}
	return registry, tx.Commit(ctx)
}

func (store *PostgresProductStore) readExternalSourceRegistry(ctx context.Context, tx pgx.Tx, search string, filters ExternalPredictionFilters) (ExternalSourceRegistry, error) {
	registry := ExternalSourceRegistry{Sources: []ExternalPredictionSource{}, Runtime: map[string]ExternalSourceRuntime{}}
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
	registry.Sources, err = store.readExternalSourceMetrics(ctx, tx, filters, codes)
	if err != nil {
		return registry, err
	}
	registry.Runtime, err = sourceRuntime(ctx, tx, codes, filters.Date)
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

func sourceRuntime(ctx context.Context, tx pgx.Tx, codes []string, day time.Time) (map[string]ExternalSourceRuntime, error) {
	rows, err := tx.Query(ctx, `
	    WITH assessment AS (
	        SELECT prediction.source_code,
	            count(*) FILTER (WHERE fixture.identity_status='VERIFIED'
	                OR result.evidence->>'fixture_association'='VERIFIED_PROVIDER_ONLY') AS associated,
	            count(*) FILTER (WHERE result.evidence->>'fixture_association' IN
	                ('VERIFIED_CANONICAL','VERIFIED_PROVIDER_ONLY','CONTEXTUAL_MATCH')
	                AND prediction.market<>'UNMAPPED'
	                AND result.evidence->>'blocker' IS DISTINCT FROM 'UNSUPPORTED_MARKET') AS eligible
	        FROM football.external_prediction_current prediction
	        LEFT JOIN football.product_fixtures fixture ON fixture.fixture_id=prediction.effective_fixture_id
	        LEFT JOIN football.external_prediction_current_results result USING(prediction_id)
	        WHERE prediction.source_code=ANY($1)
	          AND ($2::date IS NULL OR prediction.prediction_date=$2)
	        GROUP BY prediction.source_code
	    )
	    SELECT source.source_code,coalesce(settings.engine,'UNKNOWN'),
	    coalesce(settings.lifecycle,'UNKNOWN'),settings.approved_version,settings.candidate_version,
	    coalesce(settings.reviewed_at IS NOT NULL
	        AND (settings.engine='CUSTOM' OR (settings.engine='DECLARATIVE' AND settings.candidate_version IS NOT NULL))
	        AND (settings.lifecycle<>'ACTIVE' OR settings.approved_version IS DISTINCT FROM settings.candidate_version)
	        AND (`+qualifiedExternalTests("settings.source_code", "settings.candidate_version", "settings.reviewed_at")+`),false),
	    settings.lifecycle='DRAFT' AND settings.candidate_version IS NULL
	        AND NOT EXISTS (SELECT 1 FROM football.external_source_reviews WHERE source_code=source.source_code)
	        AND NOT EXISTS (SELECT 1 FROM football.external_source_lifecycle_events WHERE source_code=source.source_code)
	        AND NOT EXISTS (SELECT 1 FROM football.external_prediction_collection_attempts WHERE source_code=source.source_code),
	    latest.collected_at,coalesce(assessment.associated,0),coalesce(assessment.eligible,0)
		FROM football.external_prediction_sources source
		LEFT JOIN football.external_source_settings settings USING(source_code)
		LEFT JOIN LATERAL (
		    SELECT collected_at FROM football.external_prediction_collection_attempts
		    WHERE source_code=source.source_code AND attempted AND status IN ('ENABLED','NO_PREDICTIONS')
		    ORDER BY collected_at DESC,attempt_id DESC LIMIT 1
		) latest ON true
		LEFT JOIN assessment ON assessment.source_code=source.source_code
		WHERE source.source_code=ANY($1)`, codes, nullableExternalDay(day))
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make(map[string]ExternalSourceRuntime, len(codes))
	for rows.Next() {
		var code string
		var item ExternalSourceRuntime
		if err := rows.Scan(&code, &item.Engine, &item.Lifecycle, &item.Version, &item.Candidate,
			&item.ActivationReady, &item.Removable, &item.LastSuccess, &item.Associated, &item.SettlementEligible); err != nil {
			return nil, err
		}
		result[code] = item
	}
	return result, rows.Err()
}

func nullableExternalDay(day time.Time) *time.Time {
	if day.IsZero() {
		return nil
	}
	return &day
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
