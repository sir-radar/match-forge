package app

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"
	"time"
)

const highProbSettlementInitiator = "fixtures-high-probability-settlement"

type highProbSettlementInput struct {
	Date     string `json:"date,omitempty"`
	Timezone string `json:"timezone,omitempty"`
}

type highProbSettlementFailedFixture struct {
	FixtureID string `json:"fixture_id"`
	Label     string `json:"label"`
	Reason    string `json:"reason"`
}

type highProbSettlementSummary struct {
	Enqueued           int                               `json:"enqueued"`
	FixturesScanned    int                               `json:"fixtures_scanned"`
	FixturesSettled    int                               `json:"fixtures_settled"`
	FixturesPending    int                               `json:"fixtures_pending"`
	FixturesFailed     int                               `json:"fixtures_failed"`
	PredictionsSettled int                               `json:"predictions_settled"`
	PredictionsWon     int                               `json:"predictions_won"`
	PredictionsLost    int                               `json:"predictions_lost"`
	PredictionsVoid    int                               `json:"predictions_void"`
	PredictionsPending int                               `json:"predictions_pending"`
	FailedFixtures     []highProbSettlementFailedFixture `json:"failed_fixtures,omitempty"`
}

type highProbSettlementStatus struct {
	RunID       string                     `json:"run_id"`
	Status      string                     `json:"status"`
	Date        string                     `json:"date,omitempty"`
	Joined      bool                       `json:"joined,omitempty"`
	RequestedAt time.Time                  `json:"requested_at"`
	StartedAt   *time.Time                 `json:"started_at,omitempty"`
	FinishedAt  *time.Time                 `json:"finished_at,omitempty"`
	Summary     *highProbSettlementSummary `json:"summary,omitempty"`
	Error       *string                    `json:"error,omitempty"`
}

func readHighProbSettlementInput(request *http.Request) (highProbSettlementInput, error) {
	var input highProbSettlementInput
	if request.Body == nil {
		return input, nil
	}
	decoder := json.NewDecoder(io.LimitReader(request.Body, 4096))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&input); err != nil && !errors.Is(err, io.EOF) {
		return input, errors.New("invalid settlement request body")
	}
	input.Date = strings.TrimSpace(input.Date)
	input.Timezone = strings.TrimSpace(input.Timezone)
	if input.Date != "" {
		if _, err := time.Parse("2006-01-02", input.Date); err != nil {
			return input, errors.New("date must be YYYY-MM-DD")
		}
	}
	return input, nil
}

func highProbSettlementView(run SyncRun, joined bool) highProbSettlementStatus {
	view := highProbSettlementStatus{
		RunID:       run.ID,
		Status:      run.Status,
		Joined:      joined,
		RequestedAt: run.RequestedAt,
		StartedAt:   run.StartedAt,
		FinishedAt:  run.FinishedAt,
		Error:       run.ErrorMessage,
	}
	if run.RequestedDate != nil {
		view.Date = *run.RequestedDate
	}
	if len(run.Summary) > 0 {
		if raw, err := json.Marshal(run.Summary); err == nil {
			var parsed highProbSettlementSummary
			if err := json.Unmarshal(raw, &parsed); err == nil {
				view.Summary = &parsed
			}
		}
	}
	return view
}

func (application *App) startHighProbabilitySettlement(response http.ResponseWriter, request *http.Request) {
	if !application.validateScoreRefreshHeaders(response, request) {
		return
	}
	input, err := readHighProbSettlementInput(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type:        SyncHighProbabilitySettlement,
		Initiator:   highProbSettlementInitiator,
		Date:        input.Date,
		PendingOnly: false,
	})
	var conflict syncConflictError
	if errors.As(err, &conflict) {
		if conflict.ActiveRun.Type == SyncHighProbabilitySettlement {
			application.writeJSON(response, http.StatusAccepted, highProbSettlementView(conflict.ActiveRun, true))
			return
		}
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusConflict, "another high-probability settlement run is already active")
		return
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, highProbSettlementView(run, false))
}

func (application *App) findHighProbabilitySettlement(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	runs, err := application.syncRunner.List(request.Context())
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	for _, run := range runs {
		if run.Type == SyncHighProbabilitySettlement && (run.Status == "QUEUED" || run.Status == "RUNNING") {
			application.writeJSON(response, http.StatusOK, highProbSettlementView(run, true))
			return
		}
	}
	response.WriteHeader(http.StatusNoContent)
}

func (application *App) highProbabilitySettlementStatus(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	run, err := application.syncRunner.Get(request.Context(), request.PathValue("run_id"))
	if err == nil && run.Type != SyncHighProbabilitySettlement {
		err = errSyncRunNotFound
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, highProbSettlementView(run, false))
}
