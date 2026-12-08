package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"time"

	"github.com/jackc/pgx/v5"
)

// Score refresh: the Fixtures page asks result recovery to recover missing scores
// of one local matchday now. It is an ordinary RESULT_RECOVERY run scoped by
// score_refresh_matchday, which claims its own SCORE_REFRESH lane, so it neither
// waits behind nor blocks scheduled recovery. Recovered scores reach the page
// through the existing fixture events as each provider date is committed.

const (
	scoreRefreshInitiator = "fixtures-score-refresh"
	// A refresh that finished this recently is returned instead of starting another:
	// repeated clicks and concurrent readers share one provider pass.
	scoreRefreshReuseWindow = 30 * time.Second
)

var errScoreRefreshBusy = errors.New("another matchday's score refresh is running; try again shortly")

// scoreRefreshCooldown limits how rapidly one API instance starts distinct matchday refreshes.
var scoreRefreshCooldown = 5 * time.Second

type scoreRefreshInput struct {
	Date     string `json:"date"`
	Timezone string `json:"timezone"`
}

type scoreRefreshStatus struct {
	RunID         string            `json:"run_id"`
	Status        string            `json:"status"`
	Date          string            `json:"date"`
	Timezone      string            `json:"timezone"`
	Reused        bool              `json:"reused"`
	RequestedAt   time.Time         `json:"requested_at"`
	FinishedAt    *time.Time        `json:"finished_at"`
	Recovered     *int              `json:"recovered,omitempty"`
	States        map[string]int    `json:"states,omitempty"`
	FixtureStates map[string]string `json:"fixture_states,omitempty"`
}

// recentScoreRefreshRunner finds a refresh of the same matchday that just finished.
type recentScoreRefreshRunner interface {
	RecentScoreRefresh(ctx context.Context, day, timezone string, within time.Duration) (SyncRun, bool, error)
}

func (runner *CommandSyncRunner) RecentScoreRefresh(ctx context.Context, day, timezone string, within time.Duration) (SyncRun, bool, error) {
	run, err := scanSyncRun(runner.pool.QueryRow(ctx, syncRunSelect+`
		WHERE sync_type = 'RESULT_RECOVERY' AND status = 'SUCCEEDED'
		  AND parameters->>'score_refresh_matchday' = $1
		  AND parameters->>'score_refresh_timezone' = $2
		  AND finished_at > clock_timestamp() - $3::interval
		ORDER BY finished_at DESC LIMIT 1`, day, timezone, within.String()))
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return SyncRun{}, false, nil
		}
		return SyncRun{}, false, err
	}
	return run, true, nil
}

func readScoreRefreshInput(request *http.Request, now time.Time) (scoreRefreshInput, error) {
	var input scoreRefreshInput
	decoder := json.NewDecoder(http.MaxBytesReader(nil, request.Body, 4*1024))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&input); err != nil {
		return input, errors.New("invalid JSON request")
	}
	if err := decoder.Decode(&struct{}{}); err != io.EOF {
		return input, errors.New("invalid JSON request")
	}
	if input.Timezone == "" {
		input.Timezone = "UTC"
	}
	if len(input.Timezone) > 64 || input.Timezone == "Local" {
		return input, errors.New("timezone must be an IANA time zone")
	}
	location, err := time.LoadLocation(input.Timezone)
	if err != nil {
		return input, errors.New("timezone must be an IANA time zone")
	}
	day, err := time.ParseInLocation("2006-01-02", input.Date, location)
	if err != nil {
		return input, errors.New("date must be YYYY-MM-DD")
	}
	if day.After(now) {
		return input, errors.New("this matchday has not started; there are no scores to refresh")
	}
	return input, nil
}

func (application *App) validateScoreRefreshHeaders(response http.ResponseWriter, request *http.Request) bool {
	if origin := request.Header.Get("Origin"); origin != "" && origin != application.config.AllowedOrigin {
		application.publicError(response, http.StatusForbidden, "origin not allowed")
		return false
	}
	if contentType := request.Header.Get("Content-Type"); contentType != "" {
		mediaType, _, err := mime.ParseMediaType(contentType)
		if err != nil || mediaType != "application/json" {
			application.publicError(response, http.StatusUnsupportedMediaType, "Content-Type must be application/json")
			return false
		}
	}
	return true
}

func (application *App) startScoreRefresh(response http.ResponseWriter, request *http.Request) {
	if !application.validateScoreRefreshHeaders(response, request) {
		return
	}
	input, err := readScoreRefreshInput(request, time.Now())
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	if recent, ok := application.syncRunner.(recentScoreRefreshRunner); ok {
		run, found, err := recent.RecentScoreRefresh(request.Context(), input.Date, input.Timezone, scoreRefreshReuseWindow)
		if err != nil {
			application.writeSyncError(response, err)
			return
		}
		if found {
			application.writeJSON(response, http.StatusOK, scoreRefreshView(run, true))
			return
		}
	}
	now := time.Now()
	if !application.allowScoreRefreshStart(input, now) {
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusTooManyRequests, "score refresh is cooling down; try again shortly")
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncResultRecovery, Initiator: scoreRefreshInitiator,
		ScoreRefreshMatchday: input.Date, ScoreRefreshTimezone: input.Timezone,
	})
	var conflict syncConflictError
	if errors.As(err, &conflict) {
		if isScoreRefreshOf(conflict.ActiveRun, input) {
			// The same matchday is already being refreshed: join it.
			application.writeJSON(response, http.StatusAccepted, scoreRefreshView(conflict.ActiveRun, true))
			return
		}
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusConflict, errScoreRefreshBusy.Error())
		return
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.recordScoreRefreshStart(input, now)
	application.writeJSON(response, http.StatusAccepted, scoreRefreshView(run, false))
}

func (application *App) allowScoreRefreshStart(input scoreRefreshInput, now time.Time) bool {
	if scoreRefreshCooldown <= 0 {
		return true
	}
	application.scoreRefreshMu.Lock()
	defer application.scoreRefreshMu.Unlock()
	if application.scoreRefreshAt.IsZero() || now.Sub(application.scoreRefreshAt) >= scoreRefreshCooldown {
		return true
	}
	// Requests for the same matchday still fall through to join the active run.
	return application.scoreRefreshDay == input.Date && application.scoreRefreshTZ == input.Timezone
}

func (application *App) recordScoreRefreshStart(input scoreRefreshInput, now time.Time) {
	application.scoreRefreshMu.Lock()
	application.scoreRefreshAt = now
	application.scoreRefreshDay = input.Date
	application.scoreRefreshTZ = input.Timezone
	application.scoreRefreshMu.Unlock()
}

func (application *App) scoreRefreshStatus(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	run, err := application.syncRunner.Get(request.Context(), request.PathValue("run_id"))
	if err == nil && (run.Type != SyncResultRecovery || parameterString(run.Parameters, "score_refresh_matchday") == "") {
		err = errSyncRunNotFound
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, scoreRefreshView(run, false))
}

func isScoreRefreshOf(run SyncRun, input scoreRefreshInput) bool {
	return run.Type == SyncResultRecovery &&
		parameterString(run.Parameters, "score_refresh_matchday") == input.Date &&
		parameterString(run.Parameters, "score_refresh_timezone") == input.Timezone
}

func parameterString(parameters map[string]interface{}, key string) string {
	value, _ := parameters[key].(string)
	return value
}

// scoreRefreshView exposes only the outcome a reader needs, never logs or
// provider diagnostics.
func scoreRefreshView(run SyncRun, reused bool) scoreRefreshStatus {
	view := scoreRefreshStatus{
		RunID: run.ID, Status: run.Status, Reused: reused,
		Date:        parameterString(run.Parameters, "score_refresh_matchday"),
		Timezone:    parameterString(run.Parameters, "score_refresh_timezone"),
		RequestedAt: run.RequestedAt, FinishedAt: run.FinishedAt,
	}
	if recovered, ok := run.Summary["recovered"].(float64); ok {
		count := int(recovered)
		view.Recovered = &count
	}
	if states, ok := run.Summary["matchday"].(map[string]interface{}); ok {
		view.States = map[string]int{}
		for state, count := range states {
			if number, ok := count.(float64); ok {
				view.States[state] = int(number)
			}
		}
	}
	if fixtures, ok := run.Summary["fixture_states"].(map[string]interface{}); ok {
		view.FixtureStates = map[string]string{}
		for fixture, state := range fixtures {
			if text, ok := state.(string); ok {
				view.FixtureStates[fixture] = text
			}
		}
	}
	return view
}
