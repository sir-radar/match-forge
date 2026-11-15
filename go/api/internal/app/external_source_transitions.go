package app

import (
	"context"
	"encoding/json"
	"net/http"
	"regexp"
	"strings"

	"github.com/jackc/pgx/v5"
)

var externalTimezone = regexp.MustCompile(`^[A-Za-z0-9_+/-]{1,100}$`)

func changeExternalSettings(ctx context.Context, tx pgx.Tx, code string, input externalSourceInput) error {
	state, err := loadExternalSettings(ctx, tx, code)
	if err != nil {
		return err
	}
	switch input.Action {
	case "configure":
		return saveExternalConfiguration(ctx, tx, code, state, input)
	case "review_access":
		return reviewExternalAccess(ctx, tx, code, state, input)
	case "activate":
		return approveExternalSource(ctx, tx, code, state, input)
	default:
		return errSourceRequest
	}
}

func saveExternalConfiguration(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if state.Engine != "DECLARATIVE" || state.Lifecycle == "RETIRED" || !sameExternalVersion(state.Candidate, input.Version) {
		return errSourceTransition
	}
	var definition map[string]json.RawMessage
	if err := json.Unmarshal(input.Configuration, &definition); err != nil || len(definition) == 0 || len(input.Configuration) > 16000 {
		return errSourceRequest
	}
	var version int
	err := tx.QueryRow(ctx, `INSERT INTO football.external_source_versions(source_code,version,configuration,origin)
		SELECT $1,coalesce(max(version),0)+1,$2,'OWNER' FROM football.external_source_versions WHERE source_code=$1
		RETURNING version`, code, input.Configuration).Scan(&version)
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `UPDATE football.external_source_settings SET candidate_version=$2,
		lifecycle=CASE WHEN lifecycle IN ('DRAFT','CUSTOM_ADAPTER_REQUIRED') THEN 'CONFIGURING' ELSE lifecycle END
		WHERE source_code=$1`, code, version)
	return err
}

func sameExternalVersion(left, right *int) bool {
	return left == right || (left != nil && right != nil && *left == *right)
}

func reviewExternalAccess(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if state.Lifecycle == "RETIRED" || (state.Engine != "DECLARATIVE" && state.Engine != "CUSTOM") {
		return errSourceTransition
	}
	_, err := tx.Exec(ctx, `UPDATE football.external_source_settings
		SET rights_review=$2,reviewed_at=clock_timestamp() WHERE source_code=$1`, code, strings.TrimSpace(input.Reason))
	if err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, `UPDATE football.external_prediction_sources
		SET automated_access_status='ALLOWED',checked_at=clock_timestamp() WHERE source_code=$1`, code); err != nil {
		return err
	}
	return recordExternalAction(ctx, tx, code, input)
}

func approveExternalSource(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if !sameExternalVersion(input.Version, state.Candidate) || state.ReviewedAt == nil ||
		(state.Engine != "CUSTOM" && (state.Engine != "DECLARATIVE" || input.Version == nil)) {
		return errSourceTransition
	}
	ready, err := externalTestsPass(ctx, tx, code, state)
	if err != nil {
		return err
	}
	if !ready {
		return errSourceTransition
	}
	_, err = tx.Exec(ctx, `UPDATE football.external_source_settings SET approved_version=$2,lifecycle='ACTIVE'
		WHERE source_code=$1`, code, input.Version)
	if err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, `UPDATE football.external_prediction_sources SET
		adapter_status='ENABLED', public_predictions=true, prediction_date_available=true WHERE source_code=$1`, code); err != nil {
		return err
	}
	return recordExternalAction(ctx, tx, code, input)
}

func externalTestsPass(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings) (bool, error) {
	var ready bool
	err := tx.QueryRow(ctx, `SELECT count(*)>=2 AND bool_and(status='PASSED')
		AND bool_or((evidence->>'accepted')::integer>0) FROM (
		    SELECT DISTINCT ON (prediction_date) status,evidence FROM football.external_source_reviews
		    WHERE source_code=$1 AND configuration_version IS NOT DISTINCT FROM $2::integer
		      AND recorded_at >= $3 AND operation='TEST'
		    ORDER BY prediction_date,recorded_at DESC,review_id DESC
		) current_tests`, code, state.Candidate, state.ReviewedAt).Scan(&ready)
	return ready, err
}

func recordExternalAction(ctx context.Context, tx pgx.Tx, code string, input externalSourceInput) error {
	_, err := tx.Exec(ctx, `INSERT INTO football.external_source_lifecycle_events
		(source_code,action,configuration_version,reason) VALUES ($1,$2,$3,$4)`,
		code, input.Action, input.Version, strings.TrimSpace(input.Reason))
	return err
}

func (application *App) startExternalSourceJob(
	response http.ResponseWriter, request *http.Request, store *PostgresProductStore, code string, input externalSourceInput,
) {
	details, err := store.externalSourceDetails(request.Context(), code)
	if err != nil {
		application.writeExternalSourceError(response, err)
		return
	}
	var state struct {
		Lifecycle string `json:"lifecycle"`
	}
	if json.Unmarshal(details, &state) != nil || state.Lifecycle == "RETIRED" {
		application.writeExternalSourceError(response, errSourceTransition)
		return
	}
	timezone := input.Timezone
	if timezone == "" {
		timezone = "UTC"
	}
	if !externalTimezone.MatchString(timezone) {
		application.writeExternalSourceError(response, errSourceRequest)
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncExternalPredictions, Date: input.Date, ExternalSource: code,
		ExternalOperation: input.Action, ExternalTimezone: timezone,
	})
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, run)
}
