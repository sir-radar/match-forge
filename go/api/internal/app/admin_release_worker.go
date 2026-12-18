package app

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"time"
)

const (
	operationWorkerPath   = ".local/release-agent/operation-worker.json"
	operationStatusDir    = ".local/release-agent/operation-status"
	operationFileLimit    = 1 << 20
	operationWorkerStale  = 3 * time.Minute
	awaitingWorkerStatus  = "AWAITING_WORKER"
	awaitingWorkerMessage = "Activated, but no operation worker has checked it recently."
)

// ReleaseOperationWorker is the supervisor's record of the operation worker's
// lifecycle (#465). The supervisor writes it beside every release cycle, so it
// stays current while a long build holds the release state still.
type ReleaseOperationWorker struct {
	SupervisorPID       int     `json:"supervisor_pid"`
	CheckedAt           string  `json:"checked_at"`
	Worker              string  `json:"worker"`
	WorkerPID           *int    `json:"worker_pid"`
	StartedAt           *string `json:"started_at"`
	LastExitAt          *string `json:"last_exit_at"`
	LastExitStatus      *int    `json:"last_exit_status"`
	ConsecutiveFailures int     `json:"consecutive_failures"`
	NextStartAt         *string `json:"next_start_at"`
	Reason              string  `json:"reason"`
	Stale               bool    `json:"stale"`
}

func readOperationFile(path string, value any) bool {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o077 != 0 || info.Size() > operationFileLimit {
		return false
	}
	file, err := os.Open(path)
	if err != nil {
		return false
	}
	defer file.Close()
	body, err := io.ReadAll(io.LimitReader(file, operationFileLimit))
	return err == nil && json.Unmarshal(body, value) == nil
}

// overlayOperationWorker shows each operation's live checkpoint and the worker's
// lifecycle. The release state copies checkpoints only when a cycle runs, so a
// long build would otherwise show a stale or silent PENDING.
func (view *ReleaseView) overlayOperationWorker(root string, now time.Time) {
	var worker ReleaseOperationWorker
	if readOperationFile(filepath.Join(root, operationWorkerPath), &worker) {
		checked, err := time.Parse(time.RFC3339, worker.CheckedAt)
		worker.Stale = err != nil || now.Sub(checked) > operationWorkerStale
		view.OperationWorker = &worker
	}
	working := view.OperationWorker != nil && !view.OperationWorker.Stale &&
		view.OperationWorker.Worker != "STOPPED"
	for _, operation := range view.operations() {
		view.overlayOperation(root, operation, working)
	}
}

// operations lists every operation the view shows: active, per release and latest merged.
func (view *ReleaseView) operations() []*ReleaseOperation {
	result := []*ReleaseOperation{}
	for index := range view.ActiveOperations {
		result = append(result, &view.ActiveOperations[index])
	}
	for index := range view.Releases {
		for op := range view.Releases[index].Operations {
			result = append(result, &view.Releases[index].Operations[op])
		}
	}
	if view.LatestMerged != nil {
		for op := range view.LatestMerged.Operations {
			result = append(result, &view.LatestMerged.Operations[op])
		}
	}
	return result
}

func (view *ReleaseView) overlayOperation(root string, operation *ReleaseOperation, working bool) {
	if ReleaseOpStatus(operation.Status) == ReleaseOpCompleted || !releaseOperationID.MatchString(operation.ID) {
		return
	}
	defer projectOperationPause(root, operation)
	var live ReleaseOperationProgress
	path := filepath.Join(root, operationStatusDir, operation.ID+".json")
	if readOperationFile(path, &live) && live.Status != "" {
		if live.Lifecycle == "" {
			live.Lifecycle = operation.ReleaseOperationDefinition.Lifecycle
		}
		if live.Resources == nil {
			live.Resources = operation.ReleaseOperationDefinition.Resources
		}
		operation.ReleaseOperationProgress = live
		return
	}
	if ReleaseOpStatus(operation.Status) == ReleaseOpPending && view.activated[operation.ID] && !working {
		operation.Status, operation.Reason = string(ReleaseOpAwaitingWorker), awaitingWorkerMessage
	}
}
