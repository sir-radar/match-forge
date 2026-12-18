package app

import (
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

// operationPauseDir holds one owner-only <operation id>.json per operation the
// owner paused in Admin. The file's presence is the desired state, so the last
// pause or resume wins; the operation worker applies it on its next cycle.
const operationPauseDir = ".local/release-agent/operation-pauses"
const operationWakePath = ".local/release-agent/operation-wake"

const (
	operationPausedStatus  = "PAUSED"
	operationPauseAction   = "PAUSE"
	operationResumeAction  = "RESUME"
	operationPauseRequest  = "PAUSE_REQUESTED"
	operationResumeRequest = "RESUME_REQUESTED"
)

type operationPauseRecord struct {
	OperationID string `json:"operation_id"`
	RequestedAt string `json:"requested_at"`
}

type operationPauseForm struct {
	OperationID string `json:"operation_id"`
	Paused      *bool  `json:"paused"`
}

type operationPauseResult struct {
	OperationID  string `json:"operation_id"`
	Paused       bool   `json:"paused"`
	Status       string `json:"status"`
	PauseRequest string `json:"pause_request,omitempty"`
}

func operationPausePath(root, id string) string {
	return filepath.Join(root, operationPauseDir, id+".json")
}

// operationPauseRequested matches the worker: only a valid owner-only record
// naming its own operation counts as a request.
func operationPauseRequested(root, id string) bool {
	var record operationPauseRecord
	return readOperationFile(operationPausePath(root, id), &record) && record.OperationID == id
}

// operationSettled operations have finished for good and offer no pause control.
func operationSettled(status string) bool {
	return ReleaseOpStatus(status).IsSettled()
}

// projectOperationPause sets the control Admin offers and any choice the worker
// has not applied yet. A paused operation always offers Resume.
func projectOperationPause(root string, operation *ReleaseOperation) {
	operation.PauseAction, operation.PauseRequest = "", ""
	if !ReleaseOpStatus(operation.Status).CanPause() || operation.InvalidCheckpoint ||
		!releaseOperationID.MatchString(operation.ID) {
		return
	}
	requested := operationPauseRequested(root, operation.ID)
	paused := ReleaseOpStatus(operation.Status) == ReleaseOpPaused
	switch {
	case requested:
		operation.PauseAction = operationResumeAction
		if !paused {
			operation.PauseRequest = operationPauseRequest
		}
	default:
		operation.PauseAction = operationPauseAction
		if paused {
			operation.PauseRequest = operationResumeRequest
		}
	}
}

// liveOperation is the operation as Admin shows it: its definition, then the
// worker's newest checkpoint when one is readable.
func liveOperation(root string, state *releaseState, id string) ReleaseOperation {
	operation := state.operation(id)
	var live ReleaseOperationProgress
	if ReleaseOpStatus(operation.Status) != ReleaseOpCompleted &&
		readOperationFile(filepath.Join(root, operationStatusDir, id+".json"), &live) && live.Status != "" {
		operation.ReleaseOperationProgress = live
	}
	return operation
}

func (application *App) pauseReleaseOperation(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	var form operationPauseForm
	if !decodeStorage(response, request, &form) || form.Paused == nil || !releaseOperationID.MatchString(form.OperationID) {
		application.publicError(response, http.StatusBadRequest, "Supply the operation and the desired pause state.")
		return
	}
	root := application.config.RepoRoot
	body, _, _ := readReleaseState(root)
	var state releaseState
	if json.Unmarshal(body, &state) != nil {
		application.publicError(response, http.StatusConflict, "Release state is unavailable. Refresh Releases and try again.")
		return
	}
	if _, known := state.Operations[form.OperationID]; !known {
		application.publicError(response, http.StatusNotFound, "This post-deployment operation is not registered.")
		return
	}
	operation := liveOperation(root, &state, form.OperationID)
	if *form.Paused {
		if !ReleaseOpStatus(operation.Status).CanPause() {
			application.publicError(response, http.StatusConflict, "This operation has already finished and cannot be paused.")
			return
		}
		if operation.InvalidCheckpoint {
			application.publicError(response, http.StatusConflict, "This operation's checkpoint needs owner review before it can be paused.")
			return
		}
	}
	if err := writeOperationPause(root, form.OperationID, *form.Paused); err != nil {
		application.publicError(response, http.StatusInternalServerError, "Could not save the pause choice. Try again.")
		return
	}
	projectOperationPause(root, &operation)
	application.writeJSON(response, http.StatusOK, operationPauseResult{
		OperationID:  form.OperationID,
		Paused:       operationPauseRequested(root, form.OperationID),
		Status:       operation.Status,
		PauseRequest: operation.PauseRequest,
	})
}

// writeOperationPause is idempotent: an existing request keeps its first time,
// and resuming an operation that has no request succeeds.
func writeOperationPause(root, id string, paused bool) error {
	path := operationPausePath(root, id)
	if paused {
		record := operationPauseRecord{OperationID: id, RequestedAt: time.Now().UTC().Format(time.RFC3339)}
		err := writeReleaseRequest(path, record)
		if !errors.Is(err, os.ErrExist) {
			if err == nil {
				wakeOperationWorker(root)
			}
			return err
		}
		if operationPauseRequested(root, id) {
			wakeOperationWorker(root)
			return nil
		}
		// A file the worker would not accept (wrong mode or content) is replaced.
		if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
		if err := writeReleaseRequest(path, record); err != nil && !errors.Is(err, os.ErrExist) {
			return err
		}
		wakeOperationWorker(root)
		return nil
	}
	if err := os.Remove(path); err != nil {
		if errors.Is(err, os.ErrNotExist) {
			wakeOperationWorker(root)
			return nil
		}
		return err
	}
	if err := syncReleaseRequestDirectory(path); err != nil {
		return err
	}
	wakeOperationWorker(root)
	return nil
}

// wakeOperationWorker nudges an idle operations supervisor to apply a pause or
// resume choice on its next check instead of waiting for the routine interval.
func wakeOperationWorker(root string) {
	path := filepath.Join(root, operationWakePath)
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return
	}
	file, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return
	}
	_ = file.Close()
	now := time.Now().UTC()
	_ = os.Chtimes(path, now, now)
}
