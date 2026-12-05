package app

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
)

// An owner confirmation records the owner's yes on one exact change: a deletion
// manifest or a reinstatement decision (provider-integrity-center.md, Owner
// confirmations). Unlike ownerApproved it never accepts the bearer credential that
// automation holds: only an owner session from the Admin origin confirms.

type ownerConfirmationInput struct {
	SubjectKind string          `json:"subject_kind"`
	Subject     json.RawMessage `json:"subject"`
	Shown       json.RawMessage `json:"shown"`
}

type ownerConfirmation struct {
	ConfirmationID string    `json:"confirmation_id"`
	SubjectKind    string    `json:"subject_kind"`
	SubjectSHA256  string    `json:"subject_sha256"`
	ControlSeq     *int64    `json:"control_seq"`
	ConfirmedAt    time.Time `json:"confirmed_at"`
}

// ownerSessionExpiry returns the expiry of a valid owner session.
func ownerSessionExpiry(secret, token string, now time.Time) (time.Time, bool) {
	if !validOwnerSession(secret, token, now) {
		return time.Time{}, false
	}
	expiry, _, _ := strings.Cut(token, ".")
	seconds, err := strconv.ParseInt(expiry, 10, 64)
	return time.Unix(seconds, 0).UTC(), err == nil
}

// ownerConfirmationSession accepts only an owner session sent from the Admin
// origin, and refuses any request that also carries the bearer credential.
func (application *App) ownerConfirmationSession(request *http.Request) (time.Time, bool) {
	origin := request.Header.Get("Origin")
	if request.Header.Get("Authorization") != "" || origin == "" || origin != application.config.AllowedOrigin {
		return time.Time{}, false
	}
	return ownerSessionExpiry(application.config.AdminCLIToken, request.Header.Get(ownerSessionHeader), time.Now())
}

func readOwnerConfirmation(response http.ResponseWriter, request *http.Request) (ownerConfirmationInput, error) {
	var input ownerConfirmationInput
	decoder := json.NewDecoder(http.MaxBytesReader(response, request.Body, 256<<10))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&input); err != nil {
		return input, err
	}
	if input.SubjectKind != "DELETION_MANIFEST" && input.SubjectKind != "REINSTATEMENT" {
		return input, errors.New("subject_kind must be DELETION_MANIFEST or REINSTATEMENT")
	}
	for _, part := range []json.RawMessage{input.Subject, input.Shown} {
		if !bytes.HasPrefix(bytes.TrimSpace(part), []byte("{")) {
			return input, errors.New("subject and shown must be JSON objects")
		}
	}
	return input, nil
}

func (application *App) recordOwnerConfirmation(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	expires, ok := application.ownerConfirmationSession(request)
	if !ok {
		application.resolutionError(response, http.StatusForbidden, "owner_session_required",
			"Confirm from the Admin with owner actions unlocked; the owner credential alone cannot confirm", false, "")
		return
	}
	input, err := readOwnerConfirmation(response, request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	store, isPostgres := application.product.(*PostgresProductStore)
	if !isPostgres {
		application.publicError(response, http.StatusServiceUnavailable, "owner confirmations are unavailable")
		return
	}
	confirmation, err := store.recordOwnerConfirmation(request.Context(), input, expires)
	if err != nil {
		application.writeOwnerConfirmationError(response, err)
		return
	}
	application.logger.Info("owner confirmation recorded", "confirmation_id", confirmation.ConfirmationID,
		"subject_kind", confirmation.SubjectKind, "subject_sha256", confirmation.SubjectSHA256)
	application.writeJSON(response, http.StatusCreated, confirmation)
}

func (application *App) writeOwnerConfirmationError(response http.ResponseWriter, err error) {
	var pgError *pgconn.PgError
	switch {
	case errors.As(err, &pgError) && pgError.Code == "MFP09":
		application.resolutionError(response, http.StatusConflict, "stale_decision",
			"The provider changed since this was shown. Review the current decision and confirm again.", false, "")
	case errors.As(err, &pgError) && (pgError.Code == "22023" || pgError.Code == "23503" || pgError.Code == "MFP03"):
		application.publicError(response, http.StatusBadRequest, pgError.Message)
	default:
		application.respondProduct(response, nil, err)
	}
}

func (store *PostgresProductStore) recordOwnerConfirmation(
	ctx context.Context, input ownerConfirmationInput, sessionExpires time.Time,
) (ownerConfirmation, error) {
	confirmation := ownerConfirmation{SubjectKind: input.SubjectKind}
	err := store.pool.QueryRow(ctx, `SELECT confirmation_id::text, subject_sha256, control_seq, confirmed_at
		FROM football.record_owner_confirmation($1, $2::jsonb, $3::jsonb, $4)`,
		input.SubjectKind, string(input.Subject), string(input.Shown), sessionExpires,
	).Scan(&confirmation.ConfirmationID, &confirmation.SubjectSHA256, &confirmation.ControlSeq, &confirmation.ConfirmedAt)
	return confirmation, err
}
