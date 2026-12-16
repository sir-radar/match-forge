package app

import (
	"context"
	"encoding/json"
	"net/http"
	"strconv"
	"time"
)

func (application *App) externalSourcePerformance(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	filters, err := externalFilters(request)
	if err != nil || (!filters.DateFrom.IsZero() && !filters.DateTo.IsZero() && filters.DateFrom.After(filters.DateTo)) {
		application.publicError(response, http.StatusBadRequest, "Enter a valid prediction-date range")
		return
	}
	data, err := store.externalSourcePerformance(request.Context(), filters)
	application.respondProduct(response, data, err)
}

func externalPerformanceBucket(filters ExternalPredictionFilters) string {
	if filters.DateFrom.IsZero() || filters.DateTo.IsZero() {
		return "month"
	}
	if days := filters.DateTo.Sub(filters.DateFrom); days > 90*24*time.Hour {
		return "month"
	} else if days > 30*24*time.Hour {
		return "week"
	}
	return "day"
}

func (store *PostgresProductStore) externalSourcePerformance(ctx context.Context, filters ExternalPredictionFilters) (json.RawMessage, error) {
	query, args := filteredExternalPredictions(filters)
	args = append(args, externalPerformanceBucket(filters))
	// The grain is a current selection. Never count every revision or combine
	// different markets into a source ranking.
	stmt := `WITH evidence AS (
		SELECT eps.name,ep.source_code,ep.market,ep.prediction_date,
			` + externalEligibleSQL + ` AS prospective,
			` + externalAgreementSQL + ` AS comparison,
			CASE WHEN ` + externalResultFixtureSQL + ` THEN result.settlement_state END AS settlement_state,
			COALESCE(result.evidence->>'blocker','') AS blocker,
			COALESCE(pf.identity_status='VERIFIED' AND ep.effective_match_status IN ('MATCHED','CONTEXTUAL'),false) AS associated,
			COALESCE(result.evidence->>'fixture_association' IN ('VERIFIED_CANONICAL','VERIFIED_PROVIDER_ONLY','CONTEXTUAL_MATCH')
				AND ep.market<>'UNMAPPED' AND result.evidence->>'blocker' IS DISTINCT FROM 'UNSUPPORTED_MARKET',false) AS eligible,
			COALESCE(result.evidence->>'evaluation'='RETROSPECTIVE'
				OR ep.collected_at>=pf.kickoff_at OR ep.revision_started_at>=pf.kickoff_at,false) AS retrospective
		` + query + ` AND ` + externalNativeOnlySQL + `
	), buckets AS (
		SELECT *,date_trunc($` + strconv.Itoa(len(args)) + `,prediction_date::timestamp)::date AS bucket FROM evidence
	), metrics AS (
		SELECT name,source_code,market,bucket,
		    count(*) AS tracked,
		    count(*) FILTER (WHERE prospective) AS prospective,
		    count(*) FILTER (WHERE retrospective AND prospective IS NOT TRUE) AS retrospective,
		    count(*) FILTER (WHERE associated OR eligible) AS associated,
		    count(*) FILTER (WHERE eligible) AS eligible,
		    count(*) FILTER (WHERE settlement_state IN ('WON','LOST','VOID')) AS settled,
		    count(*) FILTER (WHERE prospective AND settlement_state='WON') AS won,
		    count(*) FILTER (WHERE prospective AND settlement_state='LOST') AS lost,
		    count(*) FILTER (WHERE settlement_state='VOID') AS void,
		    count(*) FILTER (WHERE market='UNMAPPED' OR blocker='UNSUPPORTED_MARKET') AS unsupported,
		    count(*) FILTER (WHERE coalesce(settlement_state,'PENDING')='PENDING') AS pending,
		    count(*) FILTER (WHERE prospective AND comparison='AGREES') AS agrees,
		    count(*) FILTER (WHERE prospective AND comparison IN ('AGREES','WEAK_SUPPORT','DISAGREES')) AS comparable
		FROM buckets GROUP BY GROUPING SETS ((name,source_code,market),(name,source_code,market,bucket))
	)
	SELECT jsonb_build_object('bucket',$` + strconv.Itoa(len(args)) + `::text,
	    'read_at',statement_timestamp(),'cohorts',COALESCE(jsonb_agg(metrics ORDER BY name,source_code,market,bucket NULLS FIRST),'[]'))
	FROM metrics`
	var result json.RawMessage
	err := store.pool.QueryRow(ctx, stmt, args...).Scan(&result)
	return result, err
}
