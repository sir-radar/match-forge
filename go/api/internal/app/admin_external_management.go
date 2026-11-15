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
			ORDER BY recorded_at DESC,event_id DESC LIMIT 30) item),'[]'))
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
	if (code == "") != (input.Action == "create") {
		application.publicError(response, http.StatusBadRequest, "Source action does not match this route")
		return
	}
	if input.Action == "create" {
		code = externalCodeForURL(input.URL)
	}
	if !externalSourceCode.MatchString(code) {
		application.publicError(response, http.StatusBadRequest, "Enter a public HTTPS source URL or a valid source code")
		return
	}
	if input.requiresApproval() && !application.authorizeExternalAction(response, request, input) {
		return
	}
	application.applyExternalSourceAction(response, request, code, input)
}

func (input externalSourceInput) requiresApproval() bool {
	switch input.Action {
	case "create", "configure", "inspect", "test":
		return false
	default:
		return true
	}
}

func (application *App) authorizeExternalAction(response http.ResponseWriter, request *http.Request, input externalSourceInput) bool {
	if !validAdminToken(application.config.AdminCLIToken, request.Header.Get("Authorization")) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "Owner approval is required", false, "")
		return false
	}
	if !input.Confirmed || strings.TrimSpace(input.Reason) == "" || len(input.Reason) > 1000 {
		application.publicError(response, http.StatusBadRequest, "Confirm the action and give a reason of at most 1000 bytes")
		return false
	}
	return true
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
	if input.Action == "inspect" || input.Action == "test" || input.Action == "collect" {
		application.startExternalSourceJob(response, request, store, code, input)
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
	case errors.Is(err, errSourceTransition), errors.As(err, &postgres) && (postgres.Code == "23503" || postgres.Code == "23505"):
		application.publicError(response, http.StatusConflict, "Source already exists or action is blocked by current state")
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
