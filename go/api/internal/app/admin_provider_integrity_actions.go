package app

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"strings"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

type providerActionRequest struct {
	Kind               string          `json:"kind"`
	Channel            string          `json:"channel"`
	ScopeKind          string          `json:"scope_kind"`
	ScopeValue         string          `json:"scope_value"`
	State              string          `json:"state"`
	CanonicalLevel     *string         `json:"canonical_level"`
	ModelInputLevel    *string         `json:"model_input_level"`
	ApprovedRevision   *string         `json:"approved_revision"`
	Cause              string          `json:"cause"`
	Reason             string          `json:"reason"`
	Evidence           json.RawMessage `json:"evidence"`
	ExpectedControlSeq int64           `json:"expected_control_seq"`
	IncidentID         *string         `json:"incident_id"`
	OwnerConfirmation  *string         `json:"owner_confirmation_id"`
}

type incidentActionRequest struct {
	Kind         string          `json:"kind"`
	Reason       string          `json:"reason"`
	Evidence     json.RawMessage `json:"evidence"`
	AssessmentID *string         `json:"assessment_id"`
}

func (application *App) requireProviderOwnerMutation(
	response http.ResponseWriter, request *http.Request,
) (*PostgresProductStore, bool) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required",
			"Owner approval is required for provider control actions.", false, "")
		return nil, false
	}
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.publicError(response, http.StatusServiceUnavailable, "provider store unavailable")
		return nil, false
	}
	return store, true
}

func decodeProviderAction(response http.ResponseWriter, request *http.Request) (providerActionRequest, bool) {
	var input providerActionRequest
	decoder := json.NewDecoder(http.MaxBytesReader(response, request.Body, 64<<10))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&input); err != nil {
		return input, false
	}
	if strings.TrimSpace(input.Reason) == "" || input.Kind == "" || input.State == "" || input.Cause == "" {
		return input, false
	}
	if input.Channel == "" {
		input.Channel = "ALL"
	}
	if input.ScopeKind == "" {
		input.ScopeKind = "PROVIDER"
	}
	if input.ScopeValue == "" {
		input.ScopeValue = "*"
	}
	if len(input.Evidence) == 0 {
		input.Evidence = json.RawMessage(`{}`)
	}
	return input, true
}

func (application *App) previewAdminProviderAction(response http.ResponseWriter, request *http.Request) {
	store, ok := application.requireProviderOwnerMutation(response, request)
	if !ok {
		return
	}
	code := request.PathValue("code")
	input, valid := decodeProviderAction(response, request)
	if !valid {
		application.publicError(response, http.StatusBadRequest, "invalid provider action payload")
		return
	}
	candidate, _ := json.Marshal(map[string]any{
		"provider_code":     code,
		"kind":              input.Kind,
		"channel":           input.Channel,
		"scope_kind":        input.ScopeKind,
		"scope_value":       input.ScopeValue,
		"state":             input.State,
		"canonical_level":   input.CanonicalLevel,
		"model_input_level": input.ModelInputLevel,
		"approved_revision": input.ApprovedRevision,
		"cause":             input.Cause,
	})
	var before, after json.RawMessage
	err := store.pool.QueryRow(request.Context(), `
		SELECT football.provider_permission_summary($1),
		       football.provider_permission_summary($1, $2::jsonb)`,
		code, string(candidate),
	).Scan(&before, &after)
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]any{
		"provider": code, "before": before, "after": after,
	})
}

func (application *App) applyAdminProviderAction(response http.ResponseWriter, request *http.Request) {
	store, ok := application.requireProviderOwnerMutation(response, request)
	if !ok {
		return
	}
	code := request.PathValue("code")
	input, valid := decodeProviderAction(response, request)
	if !valid {
		application.publicError(response, http.StatusBadRequest, "invalid provider action payload")
		return
	}
	payload, _ := json.Marshal(map[string]any{
		"provider_code":         code,
		"kind":                  input.Kind,
		"channel":               input.Channel,
		"scope_kind":            input.ScopeKind,
		"scope_value":           input.ScopeValue,
		"state":                 input.State,
		"canonical_level":       input.CanonicalLevel,
		"model_input_level":     input.ModelInputLevel,
		"approved_revision":     input.ApprovedRevision,
		"cause":                 input.Cause,
		"origin":                "MANUAL",
		"actor":                 "owner",
		"reason":                input.Reason,
		"evidence":              json.RawMessage(input.Evidence),
		"expected_control_seq":  input.ExpectedControlSeq,
		"incident_id":           input.IncidentID,
		"owner_confirmation_id": input.OwnerConfirmation,
	})
	var decisionID string
	var controlSeq int64
	var effectiveAfter json.RawMessage
	err := store.pool.QueryRow(request.Context(), `
		SELECT decision_id::text, control_seq, effective_after
		FROM football.record_provider_decision($1::jsonb)`,
		string(payload),
	).Scan(&decisionID, &controlSeq, &effectiveAfter)
	if err != nil {
		var pgError *pgconn.PgError
		switch {
		case errors.As(err, &pgError) && pgError.Code == "MFP09":
			application.resolutionError(response, http.StatusConflict, "stale_decision",
				pgError.Message, false, "")
		case errors.As(err, &pgError) && pgError.Code == "MFP03":
			application.publicError(response, http.StatusBadRequest, pgError.Message)
		default:
			application.respondProduct(response, nil, err)
		}
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]any{
		"decision_id": decisionID, "control_seq": controlSeq, "effective_after": effectiveAfter,
	})
}

func (application *App) applyAdminIncidentAction(response http.ResponseWriter, request *http.Request) {
	store, ok := application.requireProviderOwnerMutation(response, request)
	if !ok {
		return
	}
	id := request.PathValue("id")
	var input incidentActionRequest
	decoder := json.NewDecoder(http.MaxBytesReader(response, request.Body, 64<<10))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&input); err != nil || input.Kind == "" || strings.TrimSpace(input.Reason) == "" {
		application.publicError(response, http.StatusBadRequest, "invalid incident action payload")
		return
	}
	if len(input.Evidence) == 0 {
		input.Evidence = json.RawMessage(`{}`)
	}
	sum := sha256.Sum256(input.Evidence)
	digest := hex.EncodeToString(sum[:])

	tx, err := store.pool.Begin(request.Context())
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	defer func() { _ = tx.Rollback(request.Context()) }()

	var prevID *string
	err = tx.QueryRow(request.Context(), `
		SELECT e.event_id::text
		FROM football.provider_integrity_incidents i
		LEFT JOIN LATERAL (
			SELECT event_id FROM football.provider_integrity_incident_events
			WHERE incident_id = i.incident_id
			ORDER BY created_at DESC, event_id DESC LIMIT 1
		) e ON true
		WHERE i.incident_id = $1::uuid
		FOR UPDATE OF i`, id).Scan(&prevID)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			application.publicError(response, http.StatusNotFound, "incident not found")
			return
		}
		application.respondProduct(response, nil, err)
		return
	}

	var eventID string
	err = tx.QueryRow(request.Context(), `
		INSERT INTO football.provider_integrity_incident_events
			(incident_id, previous_event_id, kind, actor, reason,
			 evidence, evidence_sha256, assessment_id)
		VALUES ($1::uuid, $2::uuid, $3, 'owner', $4, $5::jsonb, $6, $7::uuid)
		RETURNING event_id::text`,
		id, prevID, input.Kind, input.Reason, string(input.Evidence), digest, input.AssessmentID,
	).Scan(&eventID)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	if err := tx.Commit(request.Context()); err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]any{
		"incident_id": id, "event_id": eventID, "kind": input.Kind,
	})
}
