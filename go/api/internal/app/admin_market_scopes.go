package app

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
)

// marketScopesSQL lists canonical competitions with their seasons for the Market
// Readiness selector, so an operator picks names instead of typing UUIDs. Every
// search word must appear in the competition name or country.
const marketScopesSQL = `
SELECT COALESCE(jsonb_agg(item ORDER BY item->>'name', item->>'country'), '[]'::jsonb) FROM (
  SELECT jsonb_build_object('competition_id', pc.competition_id, 'name', pc.name,
    'country', COALESCE(pc.geographic_scope, pc.country),
    'seasons', (SELECT COALESCE(jsonb_agg(jsonb_build_object('season_id', s.id,
            'start_date', s.start_date, 'end_date', s.end_date)
        ORDER BY s.start_date DESC NULLS LAST, s.id), '[]'::jsonb)
      FROM football.seasons s WHERE s.competition_id = pc.competition_id)) AS item
  FROM football.product_competitions pc
  WHERE EXISTS (SELECT 1 FROM football.seasons s WHERE s.competition_id = pc.competition_id)
    AND NOT EXISTS (SELECT 1 FROM unnest(string_to_array(lower($1), ' ')) word
        WHERE word <> '' AND strpos(lower(concat_ws(' ', pc.name, pc.country, pc.geographic_scope)), word) = 0)
  ORDER BY pc.forecast_available DESC, pc.name, pc.competition_id LIMIT 25) rows`

type marketScopeReader interface {
	MarketScopes(context.Context, string) (json.RawMessage, error)
}

func (runner *CommandSyncRunner) MarketScopes(ctx context.Context, search string) (json.RawMessage, error) {
	var scopes json.RawMessage
	err := runner.pool.QueryRow(ctx, marketScopesSQL, search).Scan(&scopes)
	return scopes, err
}

func (application *App) marketScopes(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	search := strings.TrimSpace(request.URL.Query().Get("q"))
	if len(search) > 100 {
		application.publicError(response, http.StatusBadRequest, "search must be at most 100 characters")
		return
	}
	reader, ok := application.syncRunner.(marketScopeReader)
	if !ok {
		application.writeSyncError(response, errProductUnavailable)
		return
	}
	scopes, err := reader.MarketScopes(request.Context(), search)
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]json.RawMessage{"competitions": scopes})
}
