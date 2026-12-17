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
	Body      json.RawMessage      `json:"body,omitempty"`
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
	case "identity", "fixtures", "external", "missing", "results", "parity", "cutover", "history", "detail", "overview", "deletions":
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
	result, err := application.executeResolution(ctx, runner, input)
	if err != nil {
		application.resolutionBridgeFailure(response, input, err)
		return
	}
	if result.StatusCode == http.StatusOK && json.Valid(result.Data) {
		if input.Operation == "apply" || input.Operation == "batch_apply" {
			if notifier, ok := application.syncRunner.(interface{ WakeResolutionRecovery() }); ok {
				notifier.WakeResolutionRecovery()
			}
		}
		data := result.Data
		if input.Operation == "read" && input.View == "overview" {
			data = application.attachWorkerHealth(data)
		}
		application.writeJSON(response, http.StatusOK, data)
		return
	}
	application.resolutionDomainFailure(response, input, result)
}

func (application *App) attachWorkerHealth(data json.RawMessage) json.RawMessage {
	var body map[string]any
	if json.Unmarshal(data, &body) != nil || body == nil {
		return data
	}
	body["worker_health"] = application.backlogHealthSnapshot()
	encoded, err := json.Marshal(body)
	if err != nil {
		return data
	}
	return encoded
}

var resolutionStatusCodes = map[int]string{
	http.StatusBadRequest: "invalid_request", http.StatusNotFound: "case_not_found",
	http.StatusConflict: "decision_blocked", http.StatusUnprocessableEntity: "unsupported_scope",
	http.StatusInternalServerError: "server_error", http.StatusServiceUnavailable: "service_busy",
	http.StatusGatewayTimeout: "timeout",
}

// resolutionDomainFailure passes a classified Python outcome through unchanged.
func (application *App) resolutionDomainFailure(response http.ResponseWriter, input resolutionRequest, result resolutionResult) {
	fallback, known := resolutionStatusCodes[result.StatusCode]
	if !known {
		application.resolutionBridgeFailure(response, input, errors.New("unknown bridge status"))
		return
	}
	code := result.Code
	if code == "" {
		code = fallback
	}
	if result.StatusCode == http.StatusInternalServerError && result.Reference != "" {
		application.logger.Error("resolution request failed", "reference", result.Reference, "operation", input.Operation)
	}
	application.resolutionError(response, result.StatusCode, code, result.Error, result.Retryable, result.Reference)
}

// resolutionBridgeFailure classifies a failure to reach or read a worker.
func (application *App) resolutionBridgeFailure(response http.ResponseWriter, input resolutionRequest, err error) {
	switch {
	case errors.Is(err, context.DeadlineExceeded):
		application.logger.Warn("resolution bridge timed out", "operation", input.Operation, "error", err)
		application.resolutionError(response, http.StatusGatewayTimeout, "timeout", "The request took too long. Narrow the filters or retry.", true, "")
	case errors.Is(err, context.Canceled):
		application.logger.Warn("resolution bridge cancelled", "operation", input.Operation, "error", err)
		application.resolutionError(response, http.StatusServiceUnavailable, "cancelled", "The request was cancelled", true, "")
	default:
		reference := resolutionReference()
		application.logger.Error("resolution bridge failed", "reference", reference, "operation", input.Operation, "error", err)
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
	runner.mu.Lock()
	defer runner.mu.Unlock()
	if runner.resolutionWorkers == nil {
		runner.resolutionWorkers = newResolutionWorkers(resolutionWorkerCount, func() (*resolutionWorker, error) {
			return startResolutionWorker(runner.repoRoot, runner.pool.Config().ConnConfig.ConnString())
		})
	}
	return runner.resolutionWorkers
}
