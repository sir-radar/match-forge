package app

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"time"
)

type MarketCatalogueSummary struct {
	MarketID                     string   `json:"market_id"`
	DisplayName                  string   `json:"display_name"`
	Category                     string   `json:"category"`
	Aliases                      []string `json:"aliases"`
	ExternalNormalizationEnabled bool     `json:"external_normalization_supported"`
	SettlementSupported          bool     `json:"settlement_supported"`
}

type ProviderMarketCoverage struct {
	SourceCode          string  `json:"source_code"`
	Total               int     `json:"total"`
	Recognized          int     `json:"recognized"`
	Resolved            int     `json:"resolved"`
	Unsupported         int     `json:"unsupported"`
	AwaitingData        int     `json:"awaiting_data"`
	RecognitionRate     float64 `json:"recognition_rate"`
	ResolutionRate      float64 `json:"resolution_rate"`
	DistinctMarketCount int     `json:"distinct_market_count"`
}

type UnknownAliasEntry struct {
	SourceCode          string   `json:"source_code"`
	RawLabel            string   `json:"raw_label"`
	Occurrences         int      `json:"occurrences"`
	SamplePredictionIDs []string `json:"sample_prediction_ids"`
}

type RecoveryBasisCount struct {
	Basis string `json:"basis"`
	Count int    `json:"count"`
}

type MarketCoverageReport struct {
	GeneratedAt        time.Time                `json:"generated_at"`
	TotalPredictions   int                      `json:"total_predictions"`
	RecognizedCount    int                      `json:"recognized_count"`
	ResolvedCount      int                      `json:"resolved_count"`
	UnsupportedCount   int                      `json:"unsupported_count"`
	UnknownAliasCount  int                      `json:"unknown_alias_count"`
	RecognitionRate    float64                  `json:"recognition_rate"`
	ResolutionRate     float64                  `json:"resolution_rate"`
	SettlementErrorPct float64                  `json:"settlement_error_rate"`
	SupportedMarkets   []MarketCatalogueSummary `json:"supported_markets"`
	Providers          []ProviderMarketCoverage `json:"providers"`
	UnknownAliases     []UnknownAliasEntry      `json:"unknown_aliases"`
	Blockers           map[string]int           `json:"blockers"`
	RecoveryProgress   []RecoveryBasisCount     `json:"recovery_progress"`
}

type MarketRectificationRequest struct {
	RawLabel           string `json:"raw_label"`
	ProviderCode       string `json:"provider_code,omitempty"`
	CanonicalMarketID  string `json:"canonical_market_id"`
	CanonicalSelection string `json:"canonical_selection"`
	Reason             string `json:"reason"`
}

func (store *PostgresProductStore) marketCoverageReport(ctx context.Context, sourceFilter string) (MarketCoverageReport, error) {
	report := MarketCoverageReport{
		GeneratedAt:      time.Now().UTC(),
		SupportedMarkets: []MarketCatalogueSummary{},
		Providers:        []ProviderMarketCoverage{},
		UnknownAliases:   []UnknownAliasEntry{},
		Blockers:         map[string]int{},
		RecoveryProgress: []RecoveryBasisCount{},
	}

	catRows, err := store.pool.Query(ctx, `
		SELECT market_id, display_name, category, aliases,
		       external_normalization_supported, settlement_supported
		FROM football.market_catalogue
		WHERE NOT deprecated
		ORDER BY category, display_name, market_id
	`)
	if err != nil {
		return report, productQueryError(err)
	}
	defer catRows.Close()
	for catRows.Next() {
		var item MarketCatalogueSummary
		var aliasesJSON []byte
		if err := catRows.Scan(
			&item.MarketID, &item.DisplayName, &item.Category, &aliasesJSON,
			&item.ExternalNormalizationEnabled, &item.SettlementSupported,
		); err != nil {
			return report, err
		}
		if err := json.Unmarshal(aliasesJSON, &item.Aliases); err != nil {
			return report, err
		}
		report.SupportedMarkets = append(report.SupportedMarkets, item)
	}
	if err := catRows.Err(); err != nil {
		return report, err
	}

	provRows, err := store.pool.Query(ctx, `
		SELECT ep.source_code,
		       count(*)::int AS total,
		       count(*) FILTER (WHERE ep.market <> 'UNMAPPED')::int AS recognized,
		       count(*) FILTER (WHERE res.settlement_state IN ('WON','LOST','VOID'))::int AS resolved,
		       count(*) FILTER (WHERE ep.market = 'UNMAPPED' OR res.evidence->>'blocker' = 'UNSUPPORTED_MARKET')::int AS unsupported,
		       count(*) FILTER (WHERE COALESCE(res.settlement_state,'PENDING') = 'PENDING'
		           AND COALESCE(res.evidence->>'blocker','') IN (
		               'HALF_TIME_SCORE_UNAVAILABLE','STATISTIC_DATA_UNAVAILABLE',
		               'QUALIFIED_SCORE_UNAVAILABLE','MATCH_NOT_FINISHED','EVENT_DATA_UNAVAILABLE'
		           ))::int AS awaiting_data,
		       count(DISTINCT ep.market) FILTER (WHERE ep.market <> 'UNMAPPED')::int AS distinct_markets
		FROM football.external_prediction_current ep
		LEFT JOIN football.external_prediction_current_results res USING (prediction_id)
		WHERE ($1::text = '' OR ep.source_code = $1::text)
		GROUP BY ep.source_code
		ORDER BY ep.source_code
	`, sourceFilter)
	if err != nil {
		return report, productQueryError(err)
	}
	defer provRows.Close()
	for provRows.Next() {
		var p ProviderMarketCoverage
		if err := provRows.Scan(
			&p.SourceCode, &p.Total, &p.Recognized, &p.Resolved,
			&p.Unsupported, &p.AwaitingData, &p.DistinctMarketCount,
		); err != nil {
			return report, err
		}
		if p.Total > 0 {
			p.RecognitionRate = float64(p.Recognized) / float64(p.Total)
			p.ResolutionRate = float64(p.Resolved) / float64(p.Total)
		}
		report.TotalPredictions += p.Total
		report.RecognizedCount += p.Recognized
		report.ResolvedCount += p.Resolved
		report.UnsupportedCount += p.Unsupported
		report.Providers = append(report.Providers, p)
	}
	if err := provRows.Err(); err != nil {
		return report, err
	}
	if report.TotalPredictions > 0 {
		report.RecognitionRate = float64(report.RecognizedCount) / float64(report.TotalPredictions)
		report.ResolutionRate = float64(report.ResolvedCount) / float64(report.TotalPredictions)
	}

	aliasRows, err := store.pool.Query(ctx, `
		SELECT ep.source_code,
		       ep.selection AS raw_label,
		       count(*)::int AS occurrences,
		       (ARRAY_AGG(ep.prediction_id::text ORDER BY ep.collected_at DESC))[1:5] AS sample_ids
		FROM football.external_prediction_current ep
		WHERE ep.market = 'UNMAPPED'
		  AND ($1::text = '' OR ep.source_code = $1::text)
		GROUP BY ep.source_code, ep.selection
		ORDER BY occurrences DESC, ep.source_code, ep.selection
		LIMIT 100
	`, sourceFilter)
	if err != nil {
		return report, productQueryError(err)
	}
	defer aliasRows.Close()
	for aliasRows.Next() {
		var item UnknownAliasEntry
		if err := aliasRows.Scan(&item.SourceCode, &item.RawLabel, &item.Occurrences, &item.SamplePredictionIDs); err != nil {
			return report, err
		}
		report.UnknownAliases = append(report.UnknownAliases, item)
	}
	if err := aliasRows.Err(); err != nil {
		return report, err
	}
	report.UnknownAliasCount = len(report.UnknownAliases)

	blockerRows, err := store.pool.Query(ctx, `
		SELECT COALESCE(NULLIF(res.evidence->>'blocker',''), 'NONE') AS blocker,
		       count(*)::int AS n
		FROM football.external_prediction_current ep
		LEFT JOIN football.external_prediction_current_results res USING (prediction_id)
		WHERE COALESCE(res.settlement_state, 'PENDING') = 'PENDING'
		  AND ($1::text = '' OR ep.source_code = $1::text)
		GROUP BY 1
	`, sourceFilter)
	if err != nil {
		return report, productQueryError(err)
	}
	defer blockerRows.Close()
	for blockerRows.Next() {
		var blocker string
		var n int
		if err := blockerRows.Scan(&blocker, &n); err != nil {
			return report, err
		}
		report.Blockers[blocker] = n
	}
	if err := blockerRows.Err(); err != nil {
		return report, err
	}

	var errorCount int
	if err := store.pool.QueryRow(ctx, `
		SELECT count(*)::int
		FROM football.external_prediction_current ep
		JOIN football.external_prediction_refresh_work w USING (prediction_id)
		WHERE w.failure_count > 0
		  AND ($1::text = '' OR ep.source_code = $1::text)
	`, sourceFilter).Scan(&errorCount); err != nil {
		return report, productQueryError(err)
	}
	if report.TotalPredictions > 0 {
		report.SettlementErrorPct = float64(errorCount) / float64(report.TotalPredictions)
	}

	recRows, err := store.pool.Query(ctx, `
		SELECT basis, count(*)::int
		FROM football.external_prediction_market_resolutions
		GROUP BY basis
		ORDER BY basis
	`)
	if err != nil {
		return report, productQueryError(err)
	}
	defer recRows.Close()
	for recRows.Next() {
		var item RecoveryBasisCount
		if err := recRows.Scan(&item.Basis, &item.Count); err != nil {
			return report, err
		}
		report.RecoveryProgress = append(report.RecoveryProgress, item)
	}
	return report, recRows.Err()
}

func normalizeMarketAliasKey(raw string) string {
	replacer := strings.NewReplacer(
		"\u2010", "-", "\u2011", "-", "\u2012", "-",
		"\u2013", "-", "\u2014", "-", "\u2015", "-", "\u2212", "-",
	)
	return strings.Join(strings.Fields(strings.ToLower(replacer.Replace(strings.TrimSpace(raw)))), " ")
}

func (store *PostgresProductStore) recordMarketAliasOverride(ctx context.Context, req MarketRectificationRequest) (string, error) {
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return "", err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var marketExists bool
	if err := tx.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM football.market_catalogue WHERE market_id = $1)`, strings.TrimSpace(req.CanonicalMarketID)).Scan(&marketExists); err != nil {
		return "", productQueryError(err)
	}
	if !marketExists {
		return "", errors.New("unknown canonical_market_id")
	}

	normalizedKey := normalizeMarketAliasKey(req.RawLabel)
	var prevID *string
	err = tx.QueryRow(ctx, `
		SELECT override_id::text
		FROM football.market_alias_overrides
		WHERE active AND normalized_key = $1 AND COALESCE(provider_code, '') = COALESCE($2, '')
		LIMIT 1
	`, normalizedKey, nullableText(req.ProviderCode)).Scan(&prevID)
	if err == nil && prevID != nil {
		if _, err := tx.Exec(ctx, `UPDATE football.market_alias_overrides SET active = false WHERE override_id = $1::uuid`, *prevID); err != nil {
			return "", productQueryError(err)
		}
	}

	var overrideID string
	err = tx.QueryRow(ctx, `
		INSERT INTO football.market_alias_overrides (
			raw_label, normalized_key, provider_code,
			canonical_market_id, canonical_selection,
			action, reason, actor, previous_override_id, active
		)
		VALUES ($1, $2, $3, $4, $5, 'MAP', $6, 'admin', $7::uuid, true)
		RETURNING override_id::text
	`, strings.TrimSpace(req.RawLabel), normalizedKey, nullableText(req.ProviderCode),
		strings.TrimSpace(req.CanonicalMarketID), strings.TrimSpace(req.CanonicalSelection),
		strings.TrimSpace(req.Reason), prevID).Scan(&overrideID)
	if err != nil {
		return "", productQueryError(err)
	}

	if _, err := tx.Exec(ctx, `
		SELECT football.enqueue_external_prediction_refresh(ep.prediction_id)
		FROM football.external_prediction_effective ep
		WHERE ep.market = 'UNMAPPED'
		  AND lower(btrim(regexp_replace(ep.selection, '\s+', ' ', 'g'))) = $1
		  AND ($2::text IS NULL OR ep.source_code = $2::text)
	`, normalizedKey, nullableText(req.ProviderCode)); err != nil {
		return "", productQueryError(err)
	}
	return overrideID, tx.Commit(ctx)
}

func nullableText(value string) *string {
	trimmed := strings.TrimSpace(value)
	if trimmed == "" {
		return nil
	}
	return &trimmed
}

func (application *App) externalMarketCoverage(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	source := strings.TrimSpace(request.URL.Query().Get("source"))
	if source != "" && !externalSourceCode.MatchString(source) {
		application.publicError(response, http.StatusBadRequest, "source must be an external source code")
		return
	}
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	report, err := store.marketCoverageReport(request.Context(), source)
	application.respondProduct(response, report, err)
}

func (application *App) rectifyExternalMarketAlias(response http.ResponseWriter, request *http.Request) {
	if !validOwnerSession(application.config.AdminCLIToken, request.Header.Get(ownerSessionHeader), time.Now()) {
		application.publicError(response, http.StatusForbidden, "Valid owner session required")
		return
	}
	var req MarketRectificationRequest
	if err := json.NewDecoder(request.Body).Decode(&req); err != nil {
		application.publicError(response, http.StatusBadRequest, "Invalid JSON payload")
		return
	}
	if strings.TrimSpace(req.RawLabel) == "" || strings.TrimSpace(req.CanonicalMarketID) == "" ||
		strings.TrimSpace(req.CanonicalSelection) == "" || strings.TrimSpace(req.Reason) == "" {
		application.publicError(response, http.StatusBadRequest, "raw_label, canonical_market_id, canonical_selection, and reason are required")
		return
	}
	if prov := strings.TrimSpace(req.ProviderCode); prov != "" && !externalSourceCode.MatchString(prov) {
		application.publicError(response, http.StatusBadRequest, "provider_code must be an external source code")
		return
	}
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	id, err := store.recordMarketAliasOverride(request.Context(), req)
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	application.respondProduct(response, map[string]string{"override_id": id, "status": "ACTIVE"}, nil)
}
