package app

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

var (
	externalSourceCode  = regexp.MustCompile(`^[a-z][a-z0-9_]{0,62}$`)
	errSourceRequest    = errors.New("invalid source request")
	errSourceTransition = errors.New("source state or configuration changed, or the action is unavailable")
)

type externalSourceInput struct {
	Name          string          `json:"name"`
	URL           string          `json:"url"`
	ScheduleHour  *int            `json:"schedule_hour"`
	Action        string          `json:"action"`
	Version       *int            `json:"version"`
	Configuration json.RawMessage `json:"configuration"`
	Reason        string          `json:"reason"`
	Confirmed     bool            `json:"confirmed"`
	Date          string          `json:"date"`
	Timezone      string          `json:"timezone"`
	Note          string          `json:"note"`
}

type externalSourceSettings struct {
	Lifecycle  string
	Engine     string
	Candidate  *int
	Approved   *int
	ReviewedAt *time.Time
}

func (application *App) externalSourceDetails(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	code := request.PathValue("code")
	if !externalSourceCode.MatchString(code) {
		application.publicError(response, http.StatusBadRequest, "Invalid source code")
		return
	}
	details, err := store.externalSourceDetails(request.Context(), code)
	application.respondProduct(response, details, err)
}

func (store *PostgresProductStore) externalSourceDetails(ctx context.Context, code string) (json.RawMessage, error) {
	var details json.RawMessage
	err := store.pool.QueryRow(ctx, `SELECT jsonb_build_object(
		'code', s.source_code, 'name', r.name, 'url', r.base_url,
		'lifecycle',s.lifecycle, 'engine',s.engine, 'rights_review',s.rights_review,
		'reviewed_at',s.reviewed_at,'candidate_version',s.candidate_version,
		'approved_version',s.approved_version,'schedule_hour',s.schedule_hour,
		'configuration',v.configuration,
		'activation_ready',s.reviewed_at IS NOT NULL
		    AND (s.engine='CUSTOM' OR (s.engine='DECLARATIVE' AND s.candidate_version IS NOT NULL))
		    AND (`+qualifiedExternalTests("s.source_code", "s.candidate_version", "s.reviewed_at")+`),
		'versions',COALESCE((SELECT jsonb_agg(item ORDER BY version DESC) FROM (
			SELECT version,origin,created_at FROM football.external_source_versions
			WHERE source_code=s.source_code ORDER BY version DESC LIMIT 30) item),'[]'),
		'reviews',COALESCE((SELECT jsonb_agg(item ORDER BY recorded_at DESC,review_id DESC) FROM (
			SELECT review_id,operation,configuration_version,prediction_date,status,evidence,recorded_at
			FROM football.external_source_reviews WHERE source_code=s.source_code
			ORDER BY recorded_at DESC,review_id DESC LIMIT 10) item),'[]'),
		'events',COALESCE((SELECT jsonb_agg(item ORDER BY recorded_at DESC,event_id DESC) FROM (
			SELECT event_id,action,configuration_version,reason,recorded_at
			FROM football.external_source_lifecycle_events WHERE source_code=s.source_code
			ORDER BY recorded_at DESC,event_id DESC LIMIT 30) item),'[]'),
		'version_count',(SELECT count(*) FROM football.external_source_versions WHERE source_code=s.source_code),
		'review_count',(SELECT count(*) FROM football.external_source_reviews WHERE source_code=s.source_code),
		'event_count',(SELECT count(*) FROM football.external_source_lifecycle_events WHERE source_code=s.source_code))
		FROM football.external_source_settings s
		JOIN football.external_prediction_sources r USING(source_code)
		LEFT JOIN football.external_source_versions v
		  ON v.source_code=s.source_code AND v.version=s.candidate_version
		WHERE s.source_code=$1`, code).Scan(&details)
	if errors.Is(err, pgx.ErrNoRows) {
		err = errProductNotFound
	}
	return details, err
}

func (application *App) externalSourceAction(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	var input externalSourceInput
	if !application.decodeResolution(response, request, &input) {
		return
	}
	code := request.PathValue("code")
	registering := input.Action == "create" || input.Action == "onboard"
	if (code == "") != registering {
		application.publicError(response, http.StatusBadRequest, "Source action does not match this route")
		return
	}
	if registering {
		code = externalCodeForURL(input.URL)
	}
	if !externalSourceCode.MatchString(code) {
		application.publicError(response, http.StatusBadRequest, "Enter a public HTTPS website address, for example https://example.com/predictions")
		return
	}
	if input.requiresApproval() && !application.authorizeExternalAction(response, request, &input) {
		return
	}
	application.applyExternalSourceAction(response, request, code, input)
}

func (input externalSourceInput) requiresApproval() bool {
	switch input.Action {
	case "create", "onboard", "configure", "inspect", "test", "preview", "repair":
		return false
	default:
		return true
	}
}

// Destructive or declarative decisions keep an explicit confirmation. Routine
// reversible actions rely on owner approval alone.
func (input externalSourceInput) requiresConfirmation() bool {
	switch input.Action {
	case "retire", "remove_draft", "restore", "review_access", "approve", "activate":
		return true
	default:
		return false
	}
}

func (application *App) authorizeExternalAction(response http.ResponseWriter, request *http.Request, input *externalSourceInput) bool {
	if !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required",
			"Unlock owner actions to continue", false, "")
		return false
	}
	if input.requiresConfirmation() && !input.Confirmed {
		application.publicError(response, http.StatusBadRequest, "Confirm this decision before continuing")
		return false
	}
	input.Reason = externalAuditReason(*input)
	if len(input.Reason) > 1000 {
		application.publicError(response, http.StatusBadRequest, "Keep the note under 1000 bytes")
		return false
	}
	return true
}

var externalActionReasons = map[string]string{
	"pause": "Owner paused collection", "resume": "Owner resumed collection",
	"retire": "Owner retired the source", "remove_draft": "Owner removed an unused draft",
	"restore":  "Owner restored an approved revision as the candidate",
	"schedule": "Owner changed the collection schedule", "save": "Owner saved source settings",
	"collect": "Owner requested a collection", "activate": "Owner approved the qualified revision",
	"review_access": externalAccessDeclaration, "approve": externalAccessDeclaration,
}

const externalAccessDeclaration = "Owner declared that the website publishes these predictions publicly, " +
	"its terms and robots policy permit automated collection, and no login or payment is required"

// externalAuditReason keeps an explicit legacy reason, otherwise records a
// structured reason for the action with the owner's optional note.
func externalAuditReason(input externalSourceInput) string {
	if reason := strings.TrimSpace(input.Reason); reason != "" {
		return reason
	}
	reason := externalActionReasons[input.Action]
	if reason == "" {
		reason = "Owner action " + input.Action
	}
	if note := strings.TrimSpace(input.Note); note != "" {
		reason += ". Note: " + note
	}
	return reason
}

func externalCodeForURL(raw string) string {
	value, err := url.Parse(raw)
	if err != nil || value.Scheme != "https" || value.Hostname() == "" || len(raw) > 1024 ||
		value.User != nil || value.Fragment != "" || (value.Port() != "" && value.Port() != "443") {
		return ""
	}
	host := strings.ToLower(value.Hostname())
	replaced := strings.NewReplacer(".", "_", "-", "_").Replace(strings.TrimPrefix(host, "www."))
	if externalSourceCode.MatchString(replaced) {
		return replaced
	}
	digest := sha256.Sum256([]byte(host))
	return "source_" + hex.EncodeToString(digest[:6])
}

func (application *App) applyExternalSourceAction(response http.ResponseWriter, request *http.Request, code string, input externalSourceInput) {
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	switch input.Action {
	case "inspect", "test", "preview", "repair", "collect":
		application.startExternalSourceJob(response, request, store, code, input)
		return
	case "onboard":
		application.onboardExternalSource(response, request, store, code, input)
		return
	case "approve":
		application.approveAndActivateSource(response, request, store, code, input)
		return
	}
	err := store.changeExternalSource(request.Context(), code, input)
	if err != nil {
		application.writeExternalSourceError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]string{"source": code})
}

func (application *App) writeExternalSourceError(response http.ResponseWriter, err error) {
	var postgres *pgconn.PgError
	switch {
	case errors.Is(err, errSourceRequest):
		application.publicError(response, http.StatusBadRequest, err.Error())
	case errors.Is(err, errProductNotFound):
		application.publicError(response, http.StatusNotFound, "This source no longer exists")
	case errors.Is(err, errSourceTransition), errors.As(err, &postgres) && (postgres.Code == "23503" || postgres.Code == "23505"):
		application.publicError(response, http.StatusConflict, "The source changed since this page loaded, so the action was not applied. The page has been refreshed; try again.")
	default:
		application.respondProduct(response, nil, err)
	}
}

func (store *PostgresProductStore) changeExternalSource(ctx context.Context, code string, input externalSourceInput) error {
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if input.Action == "create" {
		err = createExternalSource(ctx, tx, code, input)
	} else {
		err = changeExternalSettings(ctx, tx, code, input)
	}
	if err != nil {
		return err
	}
	return tx.Commit(ctx)
}

func createExternalSource(ctx context.Context, tx pgx.Tx, code string, input externalSourceInput) error {
	name := strings.TrimSpace(input.Name)
	if name == "" {
		address, _ := url.Parse(input.URL)
		name = address.Hostname()
	}
	if len(name) > 120 {
		return errSourceRequest
	}
	_, err := tx.Exec(ctx, `INSERT INTO football.external_prediction_sources
		(source_code,name,base_url,public_predictions,prediction_date_available,login_required,
		paid_content,automated_access_status,adapter_status,checked_at)
		VALUES ($1,$2,$3,false,false,false,false,'REVIEW_REQUIRED','NOT_IMPLEMENTED',clock_timestamp())`,
		code, name, input.URL)
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `INSERT INTO football.external_source_settings(source_code,lifecycle,engine)
		VALUES ($1,'DRAFT','DECLARATIVE')`, code)
	return err
}

func loadExternalSettings(ctx context.Context, tx pgx.Tx, code string) (externalSourceSettings, error) {
	var state externalSourceSettings
	err := tx.QueryRow(ctx, `SELECT lifecycle,engine,candidate_version,approved_version,reviewed_at
		FROM football.external_source_settings WHERE source_code=$1 FOR UPDATE`, code).
		Scan(&state.Lifecycle, &state.Engine, &state.Candidate, &state.Approved, &state.ReviewedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		err = errProductNotFound
	}
	return state, err
}
