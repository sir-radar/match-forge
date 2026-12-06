package app

import (
	"context"
	"encoding/json"
	"errors"
)

// ForecastInterpretation serves the newest stored interpretation of one
// immutable forecast. Forecasts never change, so any registered report for the
// forecast describes it; a newer interpretation version supersedes an older one.
func (store *PostgresProductStore) ForecastInterpretation(
	ctx context.Context, fixtureID, forecastID string,
) (ForecastInterpretation, error) {
	item := ForecastInterpretation{FixtureID: fixtureID, ForecastID: forecastID}
	var payload []byte
	var digest *string
	var pending bool
	err := store.pool.QueryRow(ctx, `
		SELECT report.record_bytes, report.record_sha256,
		       EXISTS (SELECT 1 FROM football.product_report_refresh_work work
		               WHERE work.report_kind='INTERPRETATION' AND work.scope_id=f.forecast_id
		                 AND work.horizon='LATEST' AND work.generation>work.completed_generation)
		FROM football.product_forecast_lineage f
		LEFT JOIN LATERAL (
		    SELECT r.record_bytes, r.record_sha256 FROM football.product_read_reports r
		    WHERE r.report_kind='INTERPRETATION' AND r.scope_id=f.forecast_id AND r.horizon='LATEST'
		    ORDER BY r.registered_at DESC, r.input_sha256 LIMIT 1
		) report ON true
		WHERE $1::uuid IN (f.fixture_id, f.origin_fixture_id) AND f.forecast_id=$2::uuid`, fixtureID, forecastID,
	).Scan(&payload, &digest, &pending)
	if err != nil {
		return ForecastInterpretation{}, productQueryError(err)
	}
	if payload == nil {
		item.Status = "NOT_GENERATED"
		if pending {
			item.Status = "PENDING"
		}
		return item, nil
	}
	var identity struct {
		FixtureID  string `json:"fixture_id"`
		ForecastID string `json:"forecast_id"`
	}
	if err := decodeReadReport(payload, digest, &identity); err != nil {
		return ForecastInterpretation{}, err
	}
	if identity.FixtureID != fixtureID || identity.ForecastID != forecastID {
		return ForecastInterpretation{}, errors.New("stored interpretation identity mismatch")
	}
	item.Status = "AVAILABLE"
	item.Interpretation = json.RawMessage(payload)
	return item, nil
}

// MarketReliability serves the newest market-reliability report for a
// competition. It is descriptive history, refreshed with the performance report.
func (store *PostgresProductStore) MarketReliability(ctx context.Context, competitionID string) (MarketReliability, error) {
	item := MarketReliability{CompetitionID: competitionID}
	var payload []byte
	var digest *string
	var pending, known bool
	err := store.pool.QueryRow(ctx, `
		SELECT EXISTS (SELECT 1 FROM football.product_competitions WHERE competition_id=$1::uuid),
		       report.record_bytes, report.record_sha256,
		       EXISTS (SELECT 1 FROM football.product_report_refresh_work work
		               WHERE work.report_kind='MARKET_RELIABILITY' AND work.scope_id=$1::uuid
		                 AND work.horizon='LATEST' AND work.generation>work.completed_generation)
		FROM (SELECT 1) one
		LEFT JOIN LATERAL (
		    SELECT r.record_bytes, r.record_sha256 FROM football.product_read_reports r
		    WHERE r.report_kind='MARKET_RELIABILITY' AND r.scope_id=$1::uuid AND r.horizon='LATEST'
		    ORDER BY r.source_observed_at DESC, r.registered_at DESC, r.input_sha256 LIMIT 1
		) report ON true`, competitionID,
	).Scan(&known, &payload, &digest, &pending)
	if err != nil {
		return MarketReliability{}, productQueryError(err)
	}
	if !known {
		return MarketReliability{}, errProductNotFound
	}
	item.Status = "NOT_GENERATED"
	if pending {
		item.Status = "PENDING"
	}
	if payload == nil {
		return item, nil
	}
	var identity struct {
		CompetitionID string `json:"competition_id"`
	}
	if err := decodeReadReport(payload, digest, &identity); err != nil {
		return MarketReliability{}, err
	}
	if identity.CompetitionID != competitionID {
		return MarketReliability{}, errors.New("stored market reliability identity mismatch")
	}
	// A newer report may be queued; the stored one is still the latest finished history.
	item.Status = "AVAILABLE"
	item.Reliability = json.RawMessage(payload)
	return item, nil
}
