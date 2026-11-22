package app

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
)

type resolutionDecision struct {
	CaseKey         string            `json:"case_key"`
	Action          string            `json:"action"`
	Reason          string            `json:"reason"`
	Candidate       map[string]string `json:"candidate,omitempty"`
	EvidenceVersion string            `json:"evidence_version,omitempty"`
	RequestID       string            `json:"request_id,omitempty"`
	Approved        bool              `json:"approved,omitempty"`
}

func (application *App) resolutionPreview(response http.ResponseWriter, request *http.Request) {
	var decision resolutionDecision
	if !application.decodeResolution(response, request, &decision) {
		return
	}
	application.runResolution(response, request, resolutionRequest{Operation: "preview", Request: &decision})
}

func (application *App) resolutionApply(response http.ResponseWriter, request *http.Request) {
	if !validAdminToken(application.config.AdminCLIToken, request.Header.Get("Authorization")) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "authenticated owner approval required", false, "")
		return
	}
	var decision resolutionDecision
	if !application.decodeResolution(response, request, &decision) {
		return
	}
	if !validResolutionApproval(decision) {
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", "explicit approval and preview version required", false, "")
		return
	}
	identity := sha256.Sum256([]byte(application.config.AdminCLIToken))
	application.runResolution(response, request, resolutionRequest{Operation: "apply", Request: &decision, Actor: "owner:" + hex.EncodeToString(identity[:8])})
}

func resolutionDigest(value string) bool {
	decoded, err := hex.DecodeString(value)
	return err == nil && len(decoded) == sha256.Size && hex.EncodeToString(decoded) == value
}

// Single decisions stay within 128 KiB; a batch of up to 100 external approvals,
// each with its own reason, may need more.
const (
	resolutionBodyLimit      = 128 * 1024
	resolutionBatchBodyLimit = 512 * 1024
	// Python bounds each batch by kind: 20 cases, or 100 external association approvals.
	resolutionBatchLimit = 100
)

func (application *App) decodeResolution(response http.ResponseWriter, request *http.Request, body any) bool {
	return application.decodeResolutionWithin(response, request, body, resolutionBodyLimit)
}

func (application *App) decodeResolutionWithin(response http.ResponseWriter, request *http.Request, body any, limit int64) bool {
	decoder := json.NewDecoder(http.MaxBytesReader(response, request.Body, limit))
	decoder.DisallowUnknownFields()
	if decoder.Decode(body) != nil {
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", "invalid resolution request", false, "")
		return false
	}
	if decoder.Decode(&struct{}{}) != io.EOF {
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", "one JSON request required", false, "")
		return false
	}
	return true
}

func (application *App) resolutionBatch(response http.ResponseWriter, request *http.Request) {
	operationName := map[string]string{"batch-preview": "batch_preview", "batch-apply": "batch_apply"}[request.PathValue("operation")]
	if operationName == "" {
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", "unsupported batch operation", false, "")
		return
	}
	applying := operationName == "batch_apply"
	if applying && !validAdminToken(application.config.AdminCLIToken, request.Header.Get("Authorization")) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "authenticated owner approval required", false, "")
		return
	}
	var body struct {
		Requests []resolutionDecision `json:"requests"`
	}
	if !application.decodeResolutionWithin(response, request, &body, resolutionBatchBodyLimit) {
		return
	}
	if len(body.Requests) < 1 || len(body.Requests) > resolutionBatchLimit {
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", "review between 1 and 100 cases", false, "")
		return
	}
	operation, actor := "batch_preview", ""
	if applying {
		operation = "batch_apply"
		for _, decision := range body.Requests {
			if !validResolutionApproval(decision) {
				application.resolutionError(response, http.StatusBadRequest, "invalid_request", "explicit per-case approval and preview version required", false, "")
				return
			}
		}
		identity := sha256.Sum256([]byte(application.config.AdminCLIToken))
		actor = "owner:" + hex.EncodeToString(identity[:8])
	}
	application.runResolution(response, request, resolutionRequest{Operation: operation, Requests: body.Requests, Actor: actor})
}

func validResolutionApproval(decision resolutionDecision) bool {
	return decision.Approved && canonicalIDPattern.MatchString(decision.RequestID) && resolutionDigest(decision.EvidenceVersion)
}
