package app

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const (
	backupStreamPath     = "/v1/admin/backup/events"
	backupStreamLifetime = 10 * time.Minute
	backupStreamCatchUp  = 5 * time.Second
	backupHeartbeat      = 15 * time.Second
	backupLogLines       = 300
	backupLogBytes       = 256 << 10
)

// backupService is the part of the sync runner the backup endpoints use.
type backupService interface {
	BackupView(context.Context) (BackupView, error)
	BackupPreflight(context.Context) (BackupPreflight, error)
	createBackup(ctx context.Context, input backupRequest, trigger, actor string) error
	controlBackup(ctx context.Context, id, action, actor string) error
	checkBackupDestination(ctx context.Context) (map[string]any, error)
	unfinishedBackup(context.Context) (*backupJob, error)
	backupHistory(ctx context.Context, filter, search string, page int) (BackupHistoryPage, error)
	backupDetail(ctx context.Context, id string) (BackupDetail, error)
	backupLog(ctx context.Context, id string) ([]BackupLogLine, error)
	backupRetentionPlan(context.Context, BackupRetention) ([]BackupRetentionItem, error)
	saveBackupSchedule(ctx context.Context, schedule BackupSchedule, actor string) error
	saveBackupRetention(ctx context.Context, retention BackupRetention, actor string) error
	backupSignature(context.Context) (string, error)
}

type backupHandler func(service backupService, response http.ResponseWriter, request *http.Request) error

// backup adapts a handler: it checks the job ID and turns an error into a response.
func (application *App) backup(handler backupHandler) http.HandlerFunc {
	return func(response http.ResponseWriter, request *http.Request) {
		response.Header().Set("Cache-Control", "no-store")
		service, ok := application.syncRunner.(backupService)
		if !ok {
			application.publicError(response, http.StatusServiceUnavailable, "backup controls are unavailable")
			return
		}
		if id := request.PathValue("job_id"); id != "" && !backupJobID.MatchString(id) {
			application.publicError(response, http.StatusNotFound, errBackupNotFound.Error())
			return
		}
		if err := handler(service, response, request); err != nil {
			application.backupError(response, err)
		}
	}
}

// Backups made before jobs existed can have an ID that is not a version 4 UUID.
var backupJobID = regexp.MustCompile(`^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$`)

var (
	errBackupInvalid  = errors.New("the request is not valid")
	errBackupApproval = errors.New("owner approval is required")
)

// backupBlocked carries the preflight's own words, which are written for the operator.
type backupBlocked struct{ message string }

func (blocked backupBlocked) Error() string { return blocked.message }

func (application *App) backupError(response http.ResponseWriter, err error) {
	var blocked backupBlocked
	status, message := http.StatusServiceUnavailable, "the backup service is unavailable"
	switch {
	case errors.Is(err, errBackupNotFound):
		status, message = http.StatusNotFound, errBackupNotFound.Error()
	case errors.Is(err, errBackupInvalid), errors.Is(err, errBackupSchedule):
		status, message = http.StatusBadRequest, err.Error()
	case errors.Is(err, errBackupApproval):
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "Owner approval is required", false, "")
		return
	case errors.Is(err, errBackupState), errors.Is(err, errBackupInProgress), errors.As(err, &blocked):
		status, message = http.StatusConflict, err.Error()
	default:
		application.logger.Error("backup request", "error", err)
	}
	application.publicError(response, status, message)
}

func decodeBackupInput(response http.ResponseWriter, request *http.Request, target any) error {
	decoder := json.NewDecoder(http.MaxBytesReader(response, request.Body, 4096))
	decoder.DisallowUnknownFields()
	var trailing any
	if decoder.Decode(target) != nil || decoder.Decode(&trailing) != io.EOF {
		return errBackupInvalid
	}
	return nil
}

func (application *App) backupOverview(service backupService, response http.ResponseWriter, request *http.Request) error {
	view, err := service.BackupView(request.Context())
	if err == nil {
		application.writeJSON(response, http.StatusOK, view)
	}
	return err
}

func (application *App) previewBackup(service backupService, response http.ResponseWriter, request *http.Request) error {
	preflight, err := application.preflightBackup(request.Context(), service)
	if err == nil {
		application.writeJSON(response, http.StatusOK, preflight)
	}
	return err
}

func (application *App) preflightBackup(ctx context.Context, service backupService) (BackupPreflight, error) {
	job, err := service.unfinishedBackup(ctx)
	if err != nil {
		return BackupPreflight{}, err
	}
	if job != nil {
		return BackupPreflight{State: "IN_PROGRESS", Message: "Finish or cancel the current backup first."}, nil
	}
	return service.BackupPreflight(ctx)
}

// startBackup queues a backup of exactly the scope the administrator confirmed. Sending
// the same request again returns the backup it created.
func (application *App) startBackup(service backupService, response http.ResponseWriter, request *http.Request) error {
	input, err := decodeBackupRequest(response, request)
	if err != nil {
		return errBackupInvalid
	}
	if _, err = service.backupDetail(request.Context(), input.RequestID); errors.Is(err, errBackupNotFound) {
		err = application.createConfirmedBackup(request, service, input)
	}
	if err == nil {
		application.writeJSON(response, http.StatusAccepted, map[string]string{"id": input.RequestID})
	}
	return err
}

func (application *App) createConfirmedBackup(request *http.Request, service backupService, input backupRequest) error {
	// The administrator has confirmed: leaving or refreshing the page must not undo that.
	ctx, stop := context.WithTimeout(context.WithoutCancel(request.Context()), time.Minute)
	defer stop()
	preflight, err := application.preflightBackup(ctx, service)
	if err != nil {
		return err
	}
	if preflight.State != "READY" {
		return backupBlocked{preflight.Message}
	}
	if preflight.request(input.RequestID) != input {
		return backupBlocked{"The files to back up changed since you reviewed them. Review the backup again."}
	}
	return service.createBackup(ctx, input, "MANUAL", adminInitiator(request))
}

func (application *App) listBackups(service backupService, response http.ResponseWriter, request *http.Request) error {
	query := request.URL.Query()
	page, err := positiveQueryInteger(request, "page", 1)
	filter, search := query.Get("filter"), strings.TrimSpace(query.Get("search"))
	if _, known := backupHistoryFilters[filter]; err != nil || page > 10_000 || !known || len(search) > 64 || strings.ContainsAny(search, `%_\`) {
		return errBackupInvalid
	}
	result, err := service.backupHistory(request.Context(), filter, search, page)
	if err == nil {
		application.writeJSON(response, http.StatusOK, result)
	}
	return err
}

func (application *App) showBackup(service backupService, response http.ResponseWriter, request *http.Request) error {
	detail, err := service.backupDetail(request.Context(), request.PathValue("job_id"))
	if err == nil {
		application.writeJSON(response, http.StatusOK, detail)
	}
	return err
}

func (application *App) showBackupLog(service backupService, response http.ResponseWriter, request *http.Request) error {
	lines, err := service.backupLog(request.Context(), request.PathValue("job_id"))
	if err == nil {
		application.writeJSON(response, http.StatusOK, map[string]any{"lines": lines})
	}
	return err
}

func (application *App) changeBackupJob(service backupService, response http.ResponseWriter, request *http.Request) error {
	if !knownBackupAction(request.PathValue("action")) {
		return errBackupNotFound
	}
	return application.applyBackupAction(service, response, request, request.PathValue("action"))
}

// changeBackupProtection keeps a backup from retention. Removing that protection can lead
// to a deletion, so it needs the owner.
func (application *App) changeBackupProtection(service backupService, response http.ResponseWriter, request *http.Request) error {
	var input struct {
		Protected *bool `json:"protected"`
	}
	if err := decodeBackupInput(response, request, &input); err != nil || input.Protected == nil {
		return errBackupInvalid
	}
	if *input.Protected {
		return application.applyBackupAction(service, response, request, "protect")
	}
	if !application.ownerApproved(request) {
		return errBackupApproval
	}
	return application.applyBackupAction(service, response, request, "unprotect")
}

func (application *App) applyBackupAction(service backupService, response http.ResponseWriter, request *http.Request, action string) error {
	id := request.PathValue("job_id")
	if err := service.controlBackup(request.Context(), id, action, adminInitiator(request)); err != nil {
		return err
	}
	return application.showBackup(service, response, request)
}

func (application *App) testBackupDestination(service backupService, response http.ResponseWriter, request *http.Request) error {
	result, err := service.checkBackupDestination(request.Context())
	if err == nil {
		application.writeJSON(response, http.StatusOK, result)
	}
	return err
}

func (application *App) changeBackupSchedule(service backupService, response http.ResponseWriter, request *http.Request) error {
	var schedule BackupSchedule
	if err := decodeBackupInput(response, request, &schedule); err != nil {
		return err
	}
	if zone, err := time.LoadLocation(schedule.Timezone); err == nil && schedule.Frequency == backupCustom && schedule.Anchor == "" {
		schedule.Anchor = time.Now().In(zone).Format(time.DateOnly)
	}
	if err := schedule.validate(); err != nil {
		return err
	}
	if err := service.saveBackupSchedule(request.Context(), schedule, adminInitiator(request)); err != nil {
		return err
	}
	return application.backupOverview(service, response, request)
}

func (application *App) decodeBackupRetention(response http.ResponseWriter, request *http.Request) (BackupRetention, error) {
	var retention BackupRetention
	if err := decodeBackupInput(response, request, &retention); err != nil {
		return retention, err
	}
	if err := retention.validate(); err != nil {
		return retention, errors.Join(errBackupInvalid, err)
	}
	return retention, nil
}

func (application *App) previewBackupRetention(service backupService, response http.ResponseWriter, request *http.Request) error {
	retention, err := application.decodeBackupRetention(response, request)
	if err != nil {
		return err
	}
	plan, err := service.backupRetentionPlan(request.Context(), retention)
	if err == nil {
		application.writeJSON(response, http.StatusOK, map[string]any{"backups": plan})
	}
	return err
}

// changeBackupRetention saves a policy that later deletes backups, so it needs the owner.
func (application *App) changeBackupRetention(service backupService, response http.ResponseWriter, request *http.Request) error {
	retention, err := application.decodeBackupRetention(response, request)
	if err != nil {
		return err
	}
	if !application.ownerApproved(request) {
		return errBackupApproval
	}
	if err = service.saveBackupRetention(request.Context(), retention, adminInitiator(request)); err != nil {
		return err
	}
	return application.backupOverview(service, response, request)
}

// Live updates ------------------------------------------------------------------------

// backupSignature changes whenever something other than progress changed.
func (runner *CommandSyncRunner) backupSignature(ctx context.Context) (string, error) {
	var signature string
	ready, err := runner.backupReady(ctx)
	if err != nil || !ready {
		return "", err
	}
	err = runner.pool.QueryRow(ctx, `SELECT concat_ws('|', (SELECT max(event_id) FROM football.backup_events),
		(SELECT md5(s::text) FROM football.backup_settings s), (SELECT concat_ws('|', job_id, state, current_run_id, waiting_reason)
		 FROM football.backup_jobs WHERE state NOT IN ('CANCELLED', 'FAILED', 'COMPLETED')))`).Scan(&signature)
	return signature, err
}

type backupStream struct {
	measurementStream
	service   backupService
	signature string
	connected bool
	sequence  int64
	stale     bool
	lastWrite time.Time
}

// streamBackups sends the whole view when a state, setting or event changed, and only the
// job when its progress did. A client that reconnects gets the whole view first, so it
// needs no replay. The job's sequence number lets it drop an older update.
func (application *App) streamBackups(service backupService, response http.ResponseWriter, request *http.Request) error {
	release, ok := application.acquireExternalStreamSlot(response)
	if !ok {
		return nil
	}
	defer release()
	header := response.Header()
	header.Set("Content-Type", "text/event-stream")
	header.Set("Cache-Control", "private, no-store")
	header.Set("X-Accel-Buffering", "no")
	response.WriteHeader(http.StatusOK)
	wake, unsubscribe := application.backupHub.subscribe()
	defer unsubscribe()
	stream := &backupStream{
		measurementStream: measurementStream{response: response, controller: http.NewResponseController(response)}, service: service,
	}
	ctx, cancel := context.WithTimeout(request.Context(), backupStreamLifetime)
	defer cancel()
	if !stream.write("retry: 2000\n\n") {
		return nil
	}
	for stream.tick(ctx) && application.waitForBackup(ctx, wake) {
	}
	return nil
}

func (application *App) waitForBackup(ctx context.Context, wake <-chan struct{}) bool {
	timer := time.NewTimer(backupStreamCatchUp)
	defer timer.Stop()
	select {
	case <-wake:
		return true
	case <-timer.C:
		return true
	case <-ctx.Done():
		return false
	case <-application.shutdownChannel():
		return false
	}
}

// tick sends what changed. A failed read keeps the connection; the next one repeats it.
func (stream *backupStream) tick(ctx context.Context) bool {
	bounded, cancel := context.WithTimeout(ctx, eventQueryTimeout)
	defer cancel()
	signature, err := stream.service.backupSignature(bounded)
	if err != nil {
		return stream.keepAlive(ctx)
	}
	if !stream.connected || signature != stream.signature {
		return stream.sendView(ctx, bounded, signature)
	}
	job, err := stream.service.unfinishedBackup(bounded)
	if err != nil || job == nil {
		return stream.keepAlive(ctx)
	}
	view := job.view(time.Now())
	if view.Sequence == stream.sequence && view.Stale == stream.stale {
		return stream.keepAlive(ctx)
	}
	stream.sequence, stream.stale = view.Sequence, view.Stale
	return stream.emit("progress", view)
}

func (stream *backupStream) sendView(ctx, bounded context.Context, signature string) bool {
	view, err := stream.service.BackupView(bounded)
	if err != nil {
		return stream.keepAlive(ctx)
	}
	stream.connected, stream.signature = true, signature
	if view.Active != nil {
		stream.sequence, stream.stale = view.Active.Sequence, view.Active.Stale
	}
	return stream.emit("view", view)
}

func (stream *backupStream) keepAlive(ctx context.Context) bool {
	if ctx.Err() != nil {
		return false
	}
	if time.Since(stream.lastWrite) < backupHeartbeat {
		return true
	}
	return stream.emit("heartbeat", map[string]any{"at": time.Now().UTC()})
}

func (stream *backupStream) emit(event string, value any) bool {
	data, err := json.Marshal(value)
	if err != nil {
		return false
	}
	stream.lastWrite = time.Now()
	return stream.write("event: " + event + "\ndata: " + string(data) + "\n\n")
}

// Logs --------------------------------------------------------------------------------

type BackupLogLine struct {
	Attempt int    `json:"attempt"`
	Text    string `json:"text"`
}

// backupLog returns the end of each attempt's log without credentials, private
// diagnostics or the operator's home directory.
func (runner *CommandSyncRunner) backupLog(ctx context.Context, id string) ([]BackupLogLine, error) {
	record, err := runner.backupRecord(ctx, "WHERE job_id = $1", id)
	if err != nil {
		return nil, err
	}
	if record == nil {
		return nil, errBackupNotFound
	}
	attempts := []BackupAttempt{{RunID: id, Attempt: 1}}
	if record.Source == "JOB" {
		if attempts, err = runner.backupAttempts(ctx, id); err != nil {
			return nil, err
		}
	}
	lines := []BackupLogLine{}
	for _, attempt := range attempts {
		for _, text := range publicLogLines(filepath.Join(runner.repoRoot, ".local", "sync-runs", attempt.RunID+".log")) {
			lines = append(lines, BackupLogLine{Attempt: attempt.Attempt, Text: text})
		}
	}
	return lines[max(0, len(lines)-backupLogLines):], nil
}

func publicLogLines(path string) []string {
	file, err := os.Open(path)
	if err != nil {
		return nil // Old logs are removed by storage maintenance.
	}
	defer file.Close()
	if info, statErr := file.Stat(); statErr == nil && info.Size() > backupLogBytes {
		_, _ = file.Seek(-backupLogBytes, io.SeekEnd)
	}
	home, _ := os.UserHomeDir()
	var lines []string
	scanner := bufio.NewScanner(io.LimitReader(file, backupLogBytes))
	scanner.Buffer(nil, backupLogBytes)
	for scanner.Scan() {
		if text := publicLogLine(scanner.Text(), home); text != "" {
			lines = append(lines, text)
		}
	}
	return lines
}

func publicLogLine(line, home string) string {
	var entry map[string]any
	if json.Unmarshal([]byte(line), &entry) == nil {
		line = publicLogEntry(entry)
	}
	if home != "" {
		line = strings.ReplaceAll(line, home, "~")
	}
	line = strings.TrimSpace(sanitizeSyncError(line))
	return line[:min(len(line), 500)]
}

// publicLogEntry keeps a structured line's state and message. Everything else stays in
// the protected file.
func publicLogEntry(entry map[string]any) string {
	if entry["state"] != nil {
		delete(entry, "status") // A paused worker reports FAILED to its runner; the state says why.
	}
	var parts []string
	for _, key := range []string{"status", "state", "stage", "message"} {
		if value, ok := entry[key].(string); ok && value != "" {
			parts = append(parts, value)
		}
	}
	return strings.Join(parts, " · ")
}
