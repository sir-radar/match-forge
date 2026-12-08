package app

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"unicode/utf8"
)

// Mark as Duplicate (V3 F10/F11). All endpoints sit behind the authenticated
// Admin surface. Submissions and reversals accept either an authenticated Admin
// session or an explicit owner credential/session (rejecting invalid explicit
// credentials). When canonical identity locks are held by a background worker,
// submit/reverse enqueues a tracked operation on the DUPLICATE_RESOLUTION lane
// instead of hanging until the HTTP deadline.

const (
	duplicateBodyLimit       = 16 * 1024
	duplicateSubmitInitiator = "fixtures-duplicate-submit"
)

func (application *App) duplicateSearch(response http.ResponseWriter, request *http.Request) {
	body := map[string]string{}
	for _, key := range []string{"q", "competition", "from", "to"} {
		value := request.URL.Query().Get(key)
		if utf8.RuneCountInString(value) > 120 {
			application.resolutionError(response, http.StatusBadRequest, "invalid_request", "search text is limited to 120 characters", false, "")
			return
		}
		if value != "" {
			body[key] = value
		}
	}
	application.runDuplicate(response, request, "duplicate_search", body, "")
}

func (application *App) duplicateSubmissions(response http.ResponseWriter, request *http.Request) {
	body := map[string]string{}
	for _, key := range []string{"request_id", "fixture_id"} {
		if value := request.URL.Query().Get(key); value != "" {
			if !canonicalIDPattern.MatchString(value) {
				application.resolutionError(response, http.StatusBadRequest, "invalid_request", key+" must be a UUID", false, "")
				return
			}
			body[key] = value
		}
	}
	application.runDuplicate(response, request, "duplicate_status", body, "")
}

// duplicateActor resolves the audit actor for Mark as Duplicate writes.
// Explicit invalid Authorization or owner session headers are rejected; otherwise
// authenticated Admin sessions proceed without manual CLI credential prompts.
func (application *App) duplicateActor(request *http.Request) (string, bool) {
	hasExplicit := strings.TrimSpace(request.Header.Get("Authorization")) != "" ||
		strings.TrimSpace(request.Header.Get(ownerSessionHeader)) != ""
	if hasExplicit {
		if !application.ownerApproved(request) {
			return "", false
		}
		identity := sha256.Sum256([]byte(application.config.AdminCLIToken))
		return "owner:" + hex.EncodeToString(identity[:8]), true
	}
	return "admin:session", true
}

// duplicateWrite serves preview and Admin-authenticated submit/reverse.
func (application *App) duplicateWrite(operation string, write bool) http.HandlerFunc {
	return func(response http.ResponseWriter, request *http.Request) {
		actor := ""
		if write {
			resolved, ok := application.duplicateActor(request)
			if !ok {
				application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "Invalid administrator credential. Re-authenticate and try again.", false, "")
				return
			}
			actor = resolved
		}
		raw, err := io.ReadAll(http.MaxBytesReader(response, request.Body, duplicateBodyLimit))
		raw = bytes.TrimSpace(raw)
		if err != nil || !json.Valid(raw) || len(raw) == 0 || raw[0] != '{' {
			application.resolutionError(response, http.StatusBadRequest, "invalid_request", "one JSON object is required", false, "")
			return
		}
		if write {
			application.runDuplicateWrite(response, request, operation, raw, actor)
			return
		}
		application.runDuplicate(response, request, operation, json.RawMessage(raw), actor)
	}
}

func (application *App) runDuplicate(response http.ResponseWriter, request *http.Request, operation string, body any, actor string) {
	encoded, err := json.Marshal(body)
	if err != nil {
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", "invalid request", false, "")
		return
	}
	application.runResolution(response, request, resolutionRequest{Operation: operation, Body: encoded, Actor: actor})
}

func (application *App) runDuplicateWrite(response http.ResponseWriter, request *http.Request, operation string, raw []byte, actor string) {
	response.Header().Set("Cache-Control", "no-store")
	runner, ok := application.syncRunner.(resolutionRunner)
	if !ok {
		application.resolutionError(response, http.StatusServiceUnavailable, "service_unavailable", "Resolution Center is not available in this API release", true, "")
		return
	}
	input := resolutionRequest{Operation: operation, Body: json.RawMessage(raw), Actor: actor}
	ctx, cancel := context.WithTimeout(request.Context(), resolutionDeadline)
	defer cancel()
	result, err := application.executeResolution(ctx, runner, input)
	if err != nil {
		application.resolutionBridgeFailure(response, input, err)
		return
	}
	if result.StatusCode == http.StatusOK && json.Valid(result.Data) {
		application.writeJSON(response, http.StatusOK, result.Data)
		return
	}
	if result.StatusCode == http.StatusServiceUnavailable && result.Code == "lock_busy" {
		application.enqueueDuplicateWrite(response, request, operation, string(raw), actor, result.Error)
		return
	}
	application.resolutionDomainFailure(response, input, result)
}

func (application *App) enqueueDuplicateWrite(response http.ResponseWriter, request *http.Request, operation, payload, actor, blocker string) {
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type:                     SyncResultRecovery,
		Initiator:                duplicateSubmitInitiator,
		DuplicateSubmitOperation: operation,
		DuplicateSubmitActor:     actor,
		DuplicateSubmitPayload:   payload,
	})
	if err != nil {
		application.writeJSON(response, http.StatusServiceUnavailable, map[string]any{
			"error":           blocker,
			"code":            "lock_busy",
			"operation_state": "READY_BUT_BLOCKED",
			"blocking_reason": blocker,
			"retryable":       true,
		})
		return
	}
	application.writeJSON(response, http.StatusAccepted, map[string]any{
		"status":          "QUEUED",
		"operation_state": "QUEUED",
		"run_id":          run.ID,
		"blocking_reason": blocker,
		"retryable":       true,
	})
}
