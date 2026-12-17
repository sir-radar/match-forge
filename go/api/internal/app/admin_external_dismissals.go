package app

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

const (
	externalDismissalActor          = "operator:external-predictions-ui"
	defaultDismissReason            = "Removed from selected day view"
	defaultRestoreReason            = "Restored to selected day view"
	maxExternalDismissalReasonChars = 300
)

var (
	errExternalPredictionNotFound = errors.New("external prediction not found")
	errExternalDismissalPool      = errors.New("external prediction dismissal store unavailable")
)

type externalDismissalRequest struct {
	Date   string `json:"date"`
	Reason string `json:"reason"`
}

type externalDismissalResult struct {
	PredictionID   string `json:"prediction_id"`
	Date           string `json:"date"`
	Status         string `json:"status"`
	AlreadyApplied bool   `json:"already_applied"`
}

type dismissedExternalPrediction struct {
	PredictionID  string `json:"prediction_id"`
	SourceCode    string `json:"source_code"`
	SourceName    string `json:"source_name"`
	Competition   string `json:"competition"`
	HomeTeam      string `json:"home_team"`
	AwayTeam      string `json:"away_team"`
	Market        string `json:"market"`
	Selection     string `json:"selection"`
	DismissedDate string `json:"dismissed_date"`
	Reason        string `json:"reason"`
	DismissedAt   string `json:"dismissed_at"`
}

type dismissedExternalPredictionsResponse struct {
	Date  string                        `json:"date"`
	Items []dismissedExternalPrediction `json:"items"`
}

type externalDismissalStore interface {
	applyDayAction(ctx context.Context, predictionID string, day time.Time, action, reason string) (externalDismissalResult, error)
	listDismissed(ctx context.Context, day time.Time, source string, excludeSources []string) ([]dismissedExternalPrediction, error)
}

type pgExternalDismissalStore struct {
	pool *pgxpool.Pool
}

func (application *App) dismissalStore() (externalDismissalStore, error) {
	if application.externalDismissals != nil {
		return application.externalDismissals, nil
	}
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok || runner.pool == nil {
		return nil, errExternalDismissalPool
	}
	return &pgExternalDismissalStore{pool: runner.pool}, nil
}

func (store *pgExternalDismissalStore) applyDayAction(
	ctx context.Context,
	predictionID string,
	day time.Time,
	action, reason string,
) (externalDismissalResult, error) {
	dayText := day.Format("2006-01-02")
	statusText := "dismissed"
	if action == "RESTORE" {
		statusText = "restored"
	}

	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{})
	if err != nil {
		return externalDismissalResult{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var sourceCode string
	err = tx.QueryRow(ctx,
		`SELECT source_code FROM football.external_predictions WHERE prediction_id = $1`,
		predictionID,
	).Scan(&sourceCode)
	if errors.Is(err, pgx.ErrNoRows) {
		return externalDismissalResult{}, errExternalPredictionNotFound
	}
	if err != nil {
		return externalDismissalResult{}, err
	}

	var latestAction string
	err = tx.QueryRow(ctx, `
		SELECT action
		FROM football.external_prediction_day_dismissals
		WHERE prediction_id = $1 AND dismissed_date = $2::date
		ORDER BY acted_at DESC, event_id DESC
		LIMIT 1`,
		predictionID, dayText,
	).Scan(&latestAction)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return externalDismissalResult{}, err
	}

	if (action == "DISMISS" && latestAction == "DISMISS") || (action == "RESTORE" && latestAction != "DISMISS") {
		if err := tx.Commit(ctx); err != nil {
			return externalDismissalResult{}, err
		}
		return externalDismissalResult{
			PredictionID:   predictionID,
			Date:           dayText,
			Status:         statusText,
			AlreadyApplied: true,
		}, nil
	}

	evidence, err := json.Marshal(map[string]string{
		"selected_date": dayText,
		"source_code":   sourceCode,
	})
	if err != nil {
		return externalDismissalResult{}, err
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO football.external_prediction_day_dismissals (
			prediction_id, dismissed_date, action, reason, evidence, acted_by
		) VALUES ($1, $2::date, $3, $4, $5::jsonb, $6)`,
		predictionID, dayText, action, reason, string(evidence), externalDismissalActor,
	); err != nil {
		return externalDismissalResult{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return externalDismissalResult{}, err
	}
	return externalDismissalResult{
		PredictionID:   predictionID,
		Date:           dayText,
		Status:         statusText,
		AlreadyApplied: false,
	}, nil
}

func (store *pgExternalDismissalStore) listDismissed(
	ctx context.Context,
	day time.Time,
	source string,
	excludeSources []string,
) ([]dismissedExternalPrediction, error) {
	dayText := day.Format("2006-01-02")
	rows, err := store.pool.Query(ctx, `
		SELECT ep.prediction_id::text,
		       ep.source_code,
		       eps.name,
		       ep.competition_text,
		       ep.home_team_text,
		       ep.away_team_text,
		       COALESCE(market_res.canonical_market_id, ep.market),
		       COALESCE(market_res.canonical_selection, ep.selection),
		       latest.dismissed_date::text,
		       latest.reason,
		       latest.acted_at
		FROM (
			SELECT DISTINCT ON (dm.prediction_id)
			       dm.prediction_id, dm.dismissed_date, dm.action, dm.reason, dm.acted_at
			FROM football.external_prediction_day_dismissals dm
			WHERE dm.dismissed_date = $1::date
			ORDER BY dm.prediction_id, dm.acted_at DESC, dm.event_id DESC
		) latest
		JOIN football.external_predictions ep ON ep.prediction_id = latest.prediction_id
		JOIN football.external_prediction_sources eps ON eps.source_code = ep.source_code
		LEFT JOIN LATERAL (
			SELECT r.canonical_market_id, r.canonical_selection
			FROM football.external_prediction_market_resolutions r
			WHERE r.prediction_id = ep.prediction_id
			ORDER BY r.decided_at DESC, r.resolution_id DESC
			LIMIT 1
		) market_res ON true
		WHERE latest.action = 'DISMISS'
		  AND NOT EXISTS (
			SELECT 1 FROM football.external_prediction_deletions d
			WHERE d.prediction_id = ep.prediction_id
		  )
		  AND ($2 = '' OR ep.source_code = $2)
		  AND (cardinality($3::text[]) = 0 OR NOT (ep.source_code = ANY($3::text[])))
		ORDER BY latest.acted_at DESC, ep.home_team_text`,
		dayText, source, excludeSources,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	items := make([]dismissedExternalPrediction, 0)
	for rows.Next() {
		var item dismissedExternalPrediction
		var actedAt time.Time
		if err := rows.Scan(
			&item.PredictionID,
			&item.SourceCode,
			&item.SourceName,
			&item.Competition,
			&item.HomeTeam,
			&item.AwayTeam,
			&item.Market,
			&item.Selection,
			&item.DismissedDate,
			&item.Reason,
			&actedAt,
		); err != nil {
			return nil, err
		}
		item.DismissedAt = actedAt.UTC().Format(time.RFC3339)
		items = append(items, item)
	}
	return items, rows.Err()
}

func (application *App) dismissExternalPredictionForDay(response http.ResponseWriter, request *http.Request) {
	application.handleExternalPredictionDayAction(response, request, "DISMISS", defaultDismissReason)
}

func (application *App) restoreExternalPredictionForDay(response http.ResponseWriter, request *http.Request) {
	application.handleExternalPredictionDayAction(response, request, "RESTORE", defaultRestoreReason)
}

func (application *App) handleExternalPredictionDayAction(
	response http.ResponseWriter,
	request *http.Request,
	action, fallbackReason string,
) {
	response.Header().Set("Cache-Control", "private, no-store")
	predictionID := strings.TrimSpace(request.PathValue("prediction_id"))
	if !canonicalIDPattern.MatchString(predictionID) {
		application.publicError(response, http.StatusBadRequest, "Invalid prediction_id")
		return
	}
	var input externalDismissalRequest
	if !application.decodeResolution(response, request, &input) {
		return
	}
	day, err := time.Parse("2006-01-02", strings.TrimSpace(input.Date))
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "date must use YYYY-MM-DD")
		return
	}
	reason := strings.TrimSpace(input.Reason)
	if reason == "" {
		reason = fallbackReason
	}
	if len(reason) > maxExternalDismissalReasonChars {
		application.publicError(response, http.StatusBadRequest, "reason is too long")
		return
	}
	store, err := application.dismissalStore()
	if err != nil {
		application.publicError(response, http.StatusServiceUnavailable, "External prediction removal is unavailable")
		return
	}
	result, err := store.applyDayAction(request.Context(), predictionID, day, action, reason)
	if errors.Is(err, errExternalPredictionNotFound) {
		application.publicError(response, http.StatusNotFound, "External prediction not found")
		return
	}
	if err != nil {
		application.publicError(response, http.StatusInternalServerError, "Failed to update external prediction day visibility")
		return
	}
	writeJSON(response, http.StatusOK, result)
}

func (application *App) listDismissedExternalPredictions(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	dayText := strings.TrimSpace(request.URL.Query().Get("date"))
	day, err := time.Parse("2006-01-02", dayText)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "date must use YYYY-MM-DD")
		return
	}
	source := strings.TrimSpace(request.URL.Query().Get("source"))
	if source != "" && !externalSourceCode.MatchString(source) {
		application.publicError(response, http.StatusBadRequest, "Invalid source filter")
		return
	}
	var excludeSources []string
	if rawExclude := strings.TrimSpace(request.URL.Query().Get("exclude_sources")); rawExclude != "" {
		for _, part := range strings.Split(rawExclude, ",") {
			code := strings.TrimSpace(part)
			if code == "" {
				continue
			}
			if !externalSourceCode.MatchString(code) {
				application.publicError(response, http.StatusBadRequest, "Invalid exclude_sources filter")
				return
			}
			excludeSources = append(excludeSources, code)
		}
	}
	store, err := application.dismissalStore()
	if err != nil {
		application.publicError(response, http.StatusServiceUnavailable, "External prediction removal is unavailable")
		return
	}
	items, err := store.listDismissed(request.Context(), day, source, excludeSources)
	if err != nil {
		application.publicError(response, http.StatusInternalServerError, "Failed to load removed external predictions")
		return
	}
	writeJSON(response, http.StatusOK, dismissedExternalPredictionsResponse{
		Date:  day.Format("2006-01-02"),
		Items: items,
	})
}
