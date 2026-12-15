package app

import (
	"context"
	"errors"
	"net/http"
	"slices"
	"time"
	// The Lagos schedule must not depend on the host's zone files.
	_ "time/tzdata"
)

// The daily Full Sync is the only scheduled bulk acquisition. It starts the same
// ALL_DATA run as the dashboard's Run Full Sync button.
const (
	fullSyncScheduleInitiator = "FULL_SYNC_SCHEDULE"
	fullSyncScheduleTimezone  = "Africa/Lagos"
	fullSyncScheduleHour      = 1
	// Waiting in short steps notices a wake from sleep or a changed clock, and
	// retries a start the lanes refused.
	fullSyncScheduleCheck = time.Minute
	// fullSyncCatchUp bounds how late a missed start is made up: a start missed while
	// the API was down runs until 06:00 Lagos. A deployment or restart later in the day
	// starts no bulk run; the next one is the following night's. An interrupted run is
	// resumed separately (shutdown_resume.go), whatever the time.
	fullSyncCatchUp = 5 * time.Hour
)

var fullSyncScheduleLocation = func() *time.Location {
	location, err := time.LoadLocation(fullSyncScheduleTimezone)
	if err != nil {
		panic(err) // the zone database is compiled in
	}
	return location
}()

// fullSyncSlot is the moment the daily Full Sync of now's Lagos day is due.
func fullSyncSlot(now time.Time) time.Time {
	local := now.In(fullSyncScheduleLocation)
	return time.Date(local.Year(), local.Month(), local.Day(), fullSyncScheduleHour, 0, 0, 0, fullSyncScheduleLocation)
}

func nextFullSync(now time.Time) time.Time {
	slot := fullSyncSlot(now)
	if now.Before(slot) {
		return slot
	}
	return slot.AddDate(0, 0, 1)
}

// fullSyncRunID is the one run a day's schedule may start. The primary key makes a
// second start of the same day impossible, whichever API process or restart tries it.
func fullSyncRunID(day string) string {
	return storageScheduleID(SyncAllData, day)
}

func (application *App) runFullSyncSchedule(ctx context.Context) {
	for ctx.Err() == nil {
		now := time.Now()
		application.startDailyFullSync(ctx, now)
		select {
		case <-ctx.Done():
		case <-time.After(min(time.Until(nextFullSync(now)), fullSyncScheduleCheck)):
		}
	}
}

// startDailyFullSync starts today's run once it is due. A start missed while the API or
// the host was down is made up within fullSyncCatchUp of the slot. While another bulk
// run holds the lanes the start is refused and tried again at the next check.
func (application *App) startDailyFullSync(ctx context.Context, now time.Time) {
	slot := fullSyncSlot(now)
	if now.Before(slot) || now.Sub(slot) > fullSyncCatchUp {
		return
	}
	day := slot.Format(time.DateOnly)
	_, err := application.syncRunner.Get(ctx, fullSyncRunID(day))
	if errors.Is(err, errSyncRunNotFound) {
		_, err = application.syncRunner.Start(ctx, SyncRequest{Type: SyncAllData, Date: day, Initiator: fullSyncScheduleInitiator})
		if err == nil {
			application.logger.Info("daily Full Sync started", "day", day, "due", slot, "late", now.Sub(slot).Round(time.Second))
		}
	}
	if err != nil && !routineStartRefusal(err) && ctx.Err() == nil {
		application.logger.Warn("daily Full Sync failed to start", "day", day, "error", err)
	}
}

// fullSyncScheduleView tells Admin when the daily Full Sync runs next.
func (application *App) fullSyncScheduleView(now time.Time) map[string]interface{} {
	view := map[string]interface{}{
		"enabled": application.config.FullSyncScheduleEnabled, "timezone": fullSyncScheduleTimezone, "next_run_at": nil,
	}
	if application.config.FullSyncScheduleEnabled {
		view["next_run_at"] = nextFullSync(now)
	}
	return view
}

var errFullSyncStepNotRetryable = errors.New("only a Full Sync step that did not succeed can be retried on its own")

// retryFullSyncStep runs one provider of a Full Sync again as that provider's own
// manual operation, for the days the Full Sync read. Nothing else is repeated.
func (application *App) retryFullSyncStep(response http.ResponseWriter, request *http.Request) {
	run, err := application.syncRunner.Get(request.Context(), request.PathValue("run_id"))
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	retry, err := fullSyncStepRequest(run, request.PathValue("step"))
	if err != nil {
		application.publicError(response, http.StatusConflict, err.Error())
		return
	}
	retry.Initiator = adminInitiator(request)
	started, err := application.syncRunner.Start(request.Context(), retry)
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, started)
}

// fullSyncStepTypes are the retryable steps that are not one provider's own sync.
var fullSyncStepTypes = []SyncType{SyncMVP, SyncExternalPredictions, SyncForecastRefresh}

// fullSyncStepRequest builds the manual operation that repeats one step of run. The step
// names its own sync type, so a new provider is retryable without a change here.
func fullSyncStepRequest(run SyncRun, name string) (SyncRequest, error) {
	pipeline, _ := run.Summary["pipeline"].(map[string]interface{})
	step := fullSyncStep(pipeline, name)
	if run.Type != SyncAllData || step == nil {
		return SyncRequest{}, errSyncRunNotFound
	}
	request := SyncRequest{Type: SyncType(stringParameter(step, "sync_type")), RetryOf: run.ID}
	ownSync := syncProvider(request) != "" || slices.Contains(fullSyncStepTypes, request.Type)
	if !ownSync || !fullSyncStepUnsuccessful(run, stringParameter(step, "status")) {
		return SyncRequest{}, errFullSyncStepNotRetryable
	}
	if window, ok := pipeline["window"].(map[string]interface{}); ok && syncDateRangeTypes[request.Type] {
		request.Date, request.FromDate = stringParameter(window, "date"), stringParameter(window, "from_date")
	}
	request.SoccerwayManual = isSoccerwaySync(request.Type)
	return request, nil
}

func fullSyncStepUnsuccessful(run SyncRun, status string) bool {
	switch status {
	case "FAILED", "TIMED_OUT", "DEFERRED", "PARTIAL":
		return true
	case "PENDING", "RUNNING", "WAITING", "RETRYING":
		return !SyncRunStatus(run.Status).IsActive() // cut off with its run
	default:
		return false
	}
}

func fullSyncStep(pipeline map[string]interface{}, name string) map[string]interface{} {
	stages, _ := pipeline["stages"].([]interface{})
	for _, entry := range stages {
		stage, _ := entry.(map[string]interface{})
		steps, _ := stage["steps"].([]interface{})
		for _, item := range steps {
			if step, ok := item.(map[string]interface{}); ok && step["name"] == name {
				return step
			}
		}
	}
	return nil
}
