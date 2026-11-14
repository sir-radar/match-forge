package app

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"time"
	"unicode/utf8"
)

type resolutionRequest struct {
	Operation string               `json:"operation"`
	View      string               `json:"view"`
	Query     map[string]any       `json:"query,omitempty"`
	Request   *resolutionDecision  `json:"request,omitempty"`
	Requests  []resolutionDecision `json:"requests,omitempty"`
	Actor     string               `json:"actor,omitempty"`
}

type resolutionResult struct {
	StatusCode int             `json:"status_code"`
	Data       json.RawMessage `json:"data"`
	Error      string          `json:"error,omitempty"`
	Code       string          `json:"code,omitempty"`
	Retryable  bool            `json:"retryable,omitempty"`
	Reference  string          `json:"reference,omitempty"`
}

type resolutionRunner interface {
	Resolution(context.Context, resolutionRequest) (resolutionResult, error)
}

func (application *App) resolutionRead(response http.ResponseWriter, request *http.Request) {
	view := request.PathValue("view")
	switch view {
	case "identity", "fixtures", "external", "missing", "results", "parity", "cutover", "history", "detail", "overview":
	default:
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", "unsupported resolution view", false, "")
		return
	}
	page, err := operationPagination(request)
	if err != nil {
		application.resolutionError(response, http.StatusBadRequest, "invalid_request", "invalid pagination", false, "")
		return
	}
	query := map[string]any{"page": page.Page, "page_size": page.PageSize}
	for _, key := range []string{"provider", "status", "kind", "q", "case_key"} {
		if utf8.RuneCountInString(request.URL.Query().Get(key)) > 256 {
			application.resolutionError(response, http.StatusBadRequest, "invalid_request", "filter is too long", false, "")
			return
		}
		query[key] = request.URL.Query().Get(key)
	}
	application.runResolution(response, request, resolutionRequest{Operation: "read", View: view, Query: query})
}

// resolutionDeadline stays below the HTTP handler timeout so a slow read
// answers with a classified timeout instead of the generic handler response.
const resolutionDeadline = 25 * time.Second

func (application *App) runResolution(response http.ResponseWriter, request *http.Request, input resolutionRequest) {
	response.Header().Set("Cache-Control", "no-store")
	runner, ok := application.syncRunner.(resolutionRunner)
	if !ok {
		application.resolutionError(response, http.StatusServiceUnavailable, "service_unavailable", "Resolution Center is not available in this API release", true, "")
		return
	}
	ctx, cancel := context.WithTimeout(request.Context(), resolutionDeadline)
	defer cancel()
	result, err := runner.Resolution(ctx, input)
	if err != nil {
		switch {
		case errors.Is(err, context.DeadlineExceeded):
			application.resolutionError(response, http.StatusGatewayTimeout, "timeout", "The request took too long. Narrow the filters or retry.", true, "")
		case errors.Is(err, context.Canceled):
			application.resolutionError(response, http.StatusServiceUnavailable, "cancelled", "The request was cancelled", true, "")
		default:
			reference := resolutionReference()
			application.logger.Error("resolution bridge failed", "reference", reference, "operation", input.Operation, "error", err)
			application.resolutionError(response, http.StatusInternalServerError, "server_error", "The Resolution Center failed unexpectedly. Reference "+reference+".", true, reference)
		}
		return
	}
	if result.StatusCode == http.StatusOK && json.Valid(result.Data) {
		if input.Operation == "apply" || input.Operation == "batch_apply" {
			if notifier, ok := application.syncRunner.(interface{ WakeResolutionRecovery() }); ok {
				notifier.WakeResolutionRecovery()
			}
		}
		application.writeJSON(response, http.StatusOK, result.Data)
		return
	}
	switch result.StatusCode {
	case http.StatusBadRequest, http.StatusNotFound, http.StatusConflict, http.StatusUnprocessableEntity,
		http.StatusInternalServerError, http.StatusServiceUnavailable, http.StatusGatewayTimeout:
		code := result.Code
		if code == "" {
			code = map[int]string{400: "invalid_request", 404: "case_not_found", 409: "decision_blocked", 422: "unsupported_scope", 500: "server_error", 503: "service_busy", 504: "timeout"}[result.StatusCode]
		}
		if result.StatusCode == http.StatusInternalServerError && result.Reference != "" {
			application.logger.Error("resolution request failed", "reference", result.Reference, "operation", input.Operation)
		}
		application.resolutionError(response, result.StatusCode, code, result.Error, result.Retryable, result.Reference)
	default:
		reference := resolutionReference()
		application.logger.Error("resolution bridge returned an unknown status", "reference", reference, "status", result.StatusCode)
		application.resolutionError(response, http.StatusInternalServerError, "server_error", "The Resolution Center failed unexpectedly. Reference "+reference+".", true, reference)
	}
}

func (application *App) resolutionError(response http.ResponseWriter, status int, code, message string, retryable bool, reference string) {
	body := map[string]any{"error": message, "code": code, "retryable": retryable}
	if reference != "" {
		body["reference"] = reference
	}
	application.writeJSON(response, status, body)
}

func resolutionReference() string {
	var value [6]byte
	_, _ = rand.Read(value[:])
	return hex.EncodeToString(value[:])
}

func (runner *CommandSyncRunner) Resolution(ctx context.Context, input resolutionRequest) (resolutionResult, error) {
	payload, err := json.Marshal(input)
	if err != nil {
		return resolutionResult{}, err
	}
	return runner.resolutionPool().run(ctx, payload)
}

func (runner *CommandSyncRunner) resolutionPool() *resolutionWorkers {
	runner.resolutionOnce.Do(func() {
		runner.resolutionWorkers = newResolutionWorkers(resolutionWorkerCount, func() (*resolutionWorker, error) {
			return startResolutionWorker(runner.repoRoot, runner.pool.Config().ConnConfig.ConnString())
		})
	})
	return runner.resolutionWorkers
}
