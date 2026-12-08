package app

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

// ExternalLifecycle names the persisted lifecycle states of an external source.
type ExternalLifecycle string

const (
	ExternalLifecycleDraft                 ExternalLifecycle = "DRAFT"
	ExternalLifecycleConfiguring           ExternalLifecycle = "CONFIGURING"
	ExternalLifecycleActive                ExternalLifecycle = "ACTIVE"
	ExternalLifecyclePaused                ExternalLifecycle = "PAUSED"
	ExternalLifecycleRetired               ExternalLifecycle = "RETIRED"
	ExternalLifecycleCustomAdapterRequired ExternalLifecycle = "CUSTOM_ADAPTER_REQUIRED"
)

func (lifecycle ExternalLifecycle) IsRetired() bool {
	return lifecycle == ExternalLifecycleRetired
}

func externalActivationReadySQL(alias string) string {
	return alias + `.reviewed_at IS NOT NULL
		AND ` + alias + `.lifecycle<>'RETIRED'
		AND (` + alias + `.engine='CUSTOM' OR (` + alias + `.engine='DECLARATIVE' AND ` + alias + `.candidate_version IS NOT NULL))
		AND (` + alias + `.lifecycle<>'ACTIVE' OR ` + alias + `.approved_version IS DISTINCT FROM ` + alias + `.candidate_version)
		AND (` + qualifiedExternalTests(alias+".source_code", alias+".candidate_version", alias+".reviewed_at") + `)`
}

var externalTimezone = regexp.MustCompile(`^[A-Za-z0-9_+/-]{1,100}$`)

type externalTransition func(context.Context, pgx.Tx, string, externalSourceSettings, externalSourceInput) error

var externalTransitions = map[string]externalTransition{
	"configure": saveExternalConfiguration, "review_access": reviewExternalAccess,
	"activate": approveExternalSource, "pause": changeExternalLifecycle,
	"resume": changeExternalLifecycle, "retire": changeExternalLifecycle,
	"restore": restoreExternalConfiguration, "schedule": scheduleExternalSource,
	"save": saveExternalSettings,
	"remove_draft": func(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, _ externalSourceInput) error {
		return removeExternalDraft(ctx, tx, code, state)
	},
}

func changeExternalSettings(ctx context.Context, tx pgx.Tx, code string, input externalSourceInput) error {
	transition, ok := externalTransitions[input.Action]
	if !ok {
		return errSourceRequest
	}
	state, err := loadExternalSettings(ctx, tx, code)
	if err != nil {
		return err
	}
	return transition(ctx, tx, code, state, input)
}

func saveExternalConfiguration(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if ExternalLifecycle(state.Lifecycle).IsRetired() || state.Engine != "DECLARATIVE" || !sameExternalVersion(state.Candidate, input.Version) {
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
	if ExternalLifecycle(state.Lifecycle).IsRetired() || (state.Engine != "DECLARATIVE" && state.Engine != "CUSTOM") {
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

func canApproveExternalSource(state externalSourceSettings, input externalSourceInput) bool {
	if ExternalLifecycle(state.Lifecycle).IsRetired() || !sameExternalVersion(input.Version, state.Candidate) || state.ReviewedAt == nil {
		return false
	}
	return state.Engine == "CUSTOM" || (state.Engine == "DECLARATIVE" && input.Version != nil)
}

func approveExternalSource(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if !canApproveExternalSource(state, input) {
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

func qualifiedExternalTests(source, version, review string) string {
	return fmt.Sprintf(`SELECT count(*)>=2 AND bool_and(status='PASSED')
		AND bool_or((evidence->>'accepted')::integer>0) FROM (
		    SELECT DISTINCT ON (prediction_date) status,evidence FROM football.external_source_reviews
		    WHERE source_code=%s AND configuration_version IS NOT DISTINCT FROM %s::integer
		      AND (evidence->>'access_reviewed_at')::timestamptz=%s AND operation='TEST'
		    ORDER BY prediction_date,recorded_at DESC,review_id DESC
		) current_tests`, source, version, review)
}

func externalTestsPass(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings) (bool, error) {
	var ready bool
	err := tx.QueryRow(ctx, qualifiedExternalTests("$1", "$2", "$3"),
		code, state.Candidate, state.ReviewedAt).Scan(&ready)
	return ready, err
}

func recordExternalAction(ctx context.Context, tx pgx.Tx, code string, input externalSourceInput) error {
	_, err := tx.Exec(ctx, `INSERT INTO football.external_source_lifecycle_events
		(source_code,action,configuration_version,reason) VALUES ($1,$2,$3,$4)`,
		code, input.Action, input.Version, strings.TrimSpace(input.Reason))
	return err
}

func changeExternalLifecycle(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if state.Engine == "MANUAL" || state.Engine == "UNAVAILABLE" && input.Action != "retire" {
		return errSourceTransition
	}
	next, adapter, err := externalLifecycleTransition(state, input.Action)
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `UPDATE football.external_source_settings SET lifecycle=$2,
		reviewed_at=CASE WHEN $2='RETIRED' THEN NULL ELSE reviewed_at END WHERE source_code=$1`, code, next)
	if err != nil {
		return err
	}
	if _, err = tx.Exec(ctx, `UPDATE football.external_prediction_sources SET adapter_status=$2
		WHERE source_code=$1`, code, adapter); err != nil {
		return err
	}
	input.Version = state.Approved
	return recordExternalAction(ctx, tx, code, input)
}

func externalLifecycleTransition(state externalSourceSettings, action string) (string, string, error) {
	lifecycle := ExternalLifecycle(state.Lifecycle)
	switch {
	case action == "pause" && lifecycle == ExternalLifecycleActive:
		return string(ExternalLifecyclePaused), "DISABLED", nil
	case action == "resume" && lifecycle == ExternalLifecyclePaused &&
		(state.Engine == "CUSTOM" || state.Approved != nil):
		return string(ExternalLifecycleActive), "ENABLED", nil
	case action == "retire" && !lifecycle.IsRetired():
		return string(ExternalLifecycleRetired), "DISABLED", nil
	default:
		return "", "", errSourceTransition
	}
}

func restoreExternalConfiguration(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if ExternalLifecycle(state.Lifecycle).IsRetired() || state.Engine != "DECLARATIVE" || input.Version == nil {
		return errSourceTransition
	}
	result, err := tx.Exec(ctx, `UPDATE football.external_source_settings SET candidate_version=$2
		WHERE source_code=$1 AND EXISTS (SELECT 1 FROM football.external_source_lifecycle_events
		  WHERE source_code=$1 AND action='activate' AND configuration_version=$2)`, code, input.Version)
	if err != nil {
		return err
	}
	if result.RowsAffected() != 1 {
		return errSourceTransition
	}
	return recordExternalAction(ctx, tx, code, input)
}

func removeExternalDraft(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings) error {
	if ExternalLifecycle(state.Lifecycle) != ExternalLifecycleDraft || state.Candidate != nil || state.Approved != nil {
		return errSourceTransition
	}
	// The foreign keys block removal when any version, review, event,
	// prediction or collection attempt depends on the source.
	if _, err := tx.Exec(ctx, `DELETE FROM football.external_source_settings WHERE source_code=$1`, code); err != nil {
		return err
	}
	_, err := tx.Exec(ctx, `DELETE FROM football.external_prediction_sources WHERE source_code=$1`, code)
	return err
}

func scheduleExternalSource(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if ExternalLifecycle(state.Lifecycle).IsRetired() || state.Engine != "DECLARATIVE" && state.Engine != "CUSTOM" {
		return errSourceTransition
	}
	if input.ScheduleHour != nil && (*input.ScheduleHour < 0 || *input.ScheduleHour > 23) {
		return errSourceRequest
	}
	_, err := tx.Exec(ctx, `UPDATE football.external_source_settings SET schedule_hour=$2 WHERE source_code=$1`, code, input.ScheduleHour)
	if err != nil {
		return err
	}
	return recordExternalAction(ctx, tx, code, input)
}

func (application *App) startExternalSourceJob(
	response http.ResponseWriter, request *http.Request, store *PostgresProductStore, code string, input externalSourceInput,
) {
	var lifecycle string
	err := store.pool.QueryRow(request.Context(), `SELECT lifecycle FROM football.external_source_settings
		WHERE source_code=$1 AND ($2='test' OR lifecycle<>'RETIRED')
		AND ($2<>'collect' OR lifecycle='ACTIVE')`, code, input.Action).Scan(&lifecycle)
	if err != nil {
		if err == pgx.ErrNoRows {
			err = errSourceTransition
		}
		application.writeExternalSourceError(response, err)
		return
	}
	timezone := externalTimezoneOrDefault(input.Timezone)
	if !externalTimezone.MatchString(timezone) {
		application.writeExternalSourceError(response, errSourceRequest)
		return
	}
	if input.Action == "collect" && !application.externalCollectAllowed(response, request, store, code) {
		return
	}
	operation := input.Action
	if operation == "collect" {
		operation = ""
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncExternalPredictions, Date: input.Date, ExternalSource: code,
		ExternalOperation: operation, ExternalTimezone: timezone,
	})
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, run)
}

// externalCollectAllowed keeps owner retries inside the source's cooldown so a
// rate-limited website is not requested again immediately.
func (application *App) externalCollectAllowed(
	response http.ResponseWriter, request *http.Request, store *PostgresProductStore, code string,
) bool {
	until, err := externalRetryBlockedUntil(request.Context(), store, code)
	if err != nil {
		application.writeExternalSourceError(response, err)
		return false
	}
	if until == nil {
		return true
	}
	application.writeJSON(response, http.StatusConflict, map[string]string{
		"error":    "The source is cooling down after a failed request.",
		"retry_at": until.UTC().Format(time.RFC3339),
	})
	return false
}
