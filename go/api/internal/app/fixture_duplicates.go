package app

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"unicode/utf8"
)

// Owner Mark as Duplicate (V3 F10/F11). Reads and previews need Admin access;
// submissions and reversals also need the owner credential or a current owner
// session. The Resolution Center worker owns every rule and write.

const duplicateBodyLimit = 16 * 1024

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

// duplicateWrite serves preview (no owner needed) and the owner-only submit and reverse.
func (application *App) duplicateWrite(operation string, owner bool) http.HandlerFunc {
	return func(response http.ResponseWriter, request *http.Request) {
		actor := ""
		if owner {
			if !application.ownerApproved(request) {
				application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "Only the owner can mark fixtures as duplicates. Unlock owner actions and try again.", false, "")
				return
			}
			identity := sha256.Sum256([]byte(application.config.AdminCLIToken))
			actor = "owner:" + hex.EncodeToString(identity[:8])
		}
		raw, err := io.ReadAll(http.MaxBytesReader(response, request.Body, duplicateBodyLimit))
		raw = bytes.TrimSpace(raw)
		if err != nil || !json.Valid(raw) || len(raw) == 0 || raw[0] != '{' {
			application.resolutionError(response, http.StatusBadRequest, "invalid_request", "one JSON object is required", false, "")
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
