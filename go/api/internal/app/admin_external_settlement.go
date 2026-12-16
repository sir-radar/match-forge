package app

import (
	"context"
	"net/http"
)

// SettlementPreview counts the stored settlement state of a manual settlement
// scope before an operator starts it. It reads the accepted settlement revision
// per prediction; the Python evaluator still decides each outcome when the job runs.
type SettlementPreview struct {
	FromDate string `json:"from_date,omitempty"`
	Date     string `json:"date,omitempty"`
	Source   string `json:"source,omitempty"`
	Total    int    `json:"total"`
	Settled  int    `json:"settled"`
	Voided   int    `json:"voided"`
	// Eligible predictions are pending but their fixture now has a final result, or
	// they wait in the automatic settlement queue: a settlement run can decide them.
	Eligible int `json:"eligible"`
	Pending  int `json:"pending"`
	// Blocked counts pending predictions by the evaluator's last recorded blocker.
	Blocked map[string]int `json:"blocked"`
}

const settlementPreviewSQL = `
WITH scoped AS (
    SELECT ep.prediction_id, result.settlement_state,
           COALESCE(NULLIF(result.evidence->>'blocker',''),'NOT_EVALUATED') AS blocker,
           work.generation > work.completed_generation AS queued,
           fixture.status = 'FINISHED' AS fixture_finished
    FROM football.external_prediction_effective ep
    LEFT JOIN football.external_prediction_current_results result USING (prediction_id)
    LEFT JOIN football.external_prediction_refresh_work work USING (prediction_id)
    LEFT JOIN football.product_fixtures fixture ON fixture.fixture_id = ep.effective_fixture_id
    WHERE ($1::date IS NULL OR ep.prediction_date >= $1::date)
      AND ($2::date IS NULL OR ep.prediction_date <= $2::date)
      AND ($3::text = '' OR ep.source_code = $3::text)
), pending AS (
    SELECT * FROM scoped WHERE COALESCE(settlement_state,'PENDING') = 'PENDING'
)
SELECT (SELECT count(*) FROM scoped)::int,
       (SELECT count(*) FROM scoped WHERE settlement_state IN ('WON','LOST'))::int,
       (SELECT count(*) FROM scoped WHERE settlement_state = 'VOID')::int,
       (SELECT count(*) FROM pending WHERE COALESCE(queued,false)
           OR (fixture_finished AND blocker IN ('MATCH_NOT_FINISHED','NOT_EVALUATED','NO_FIXTURE_MATCH','AWAITING_FIXTURE_REVIEW','RESULT_NOT_AVAILABLE','UNSUPPORTED_MARKET')))::int,
       (SELECT count(*) FROM pending)::int,
       COALESCE((SELECT jsonb_object_agg(blocker, n) FROM
           (SELECT blocker, count(*)::int AS n FROM pending GROUP BY blocker) counts), '{}'::jsonb)`

func (store *PostgresProductStore) settlementPreview(ctx context.Context, scope settlementScope) (SettlementPreview, error) {
	preview := SettlementPreview{FromDate: scope.FromDate, Date: scope.Date, Source: scope.Source}
	var from, to *string
	if scope.FromDate != "" {
		from = &scope.FromDate
	}
	if scope.Date != "" {
		to = &scope.Date
	}
	err := store.pool.QueryRow(ctx, settlementPreviewSQL, from, to, scope.Source).Scan(
		&preview.Total, &preview.Settled, &preview.Voided, &preview.Eligible, &preview.Pending, &preview.Blocked)
	return preview, err
}

func (application *App) externalSettlementPreview(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	query := request.URL.Query()
	scope := settlementScope{FromDate: query.Get("from_date"), Date: query.Get("date"), Source: query.Get("source")}
	if _, err := validateSyncDateRange(scope.Date, scope.FromDate); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	if scope.Source != "" && !externalSourceCode.MatchString(scope.Source) {
		application.publicError(response, http.StatusBadRequest, "source must be an external source code")
		return
	}
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	preview, err := store.settlementPreview(request.Context(), scope)
	application.respondProduct(response, preview, err)
}
