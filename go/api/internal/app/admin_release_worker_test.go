package app

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func writeOperationFile(t *testing.T, path, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestOperationStatusShowsTheWorkerInsteadOfASilentPending(t *testing.T) {
	now := time.Date(2026, 11, 22, 7, 0, 0, 0, time.UTC)
	body := []byte(`{"running": {"sha": "a", "release_id": "r1", "verified": true}, "releases": [],
	  "operations": {"cases": {"id": "cases", "source_pr": 395}, "later": {"id": "later", "source_pr": 400}},
	  "operation_activation": {"cases": {"serving_sha": "a", "cutoff": "2026-11-22T06:21:37Z"}}}`)
	status := func(root string) map[string]ReleaseOperation {
		view := projectReleases(body, "", now)
		view.overlayOperationWorker(root, now)
		byID := map[string]ReleaseOperation{}
		for _, op := range view.ActiveOperations {
			byID[op.ID] = op
		}
		return byID
	}
	root := t.TempDir()
	// No worker has ever reported: activated work is visibly unattended.
	if got := status(root); got["cases"].Status != awaitingWorkerStatus || got["later"].Status != "PENDING" {
		t.Fatalf("without a worker: %+v", got)
	}
	heartbeat := filepath.Join(root, operationWorkerPath)
	writeOperationFile(t, heartbeat, `{"checked_at": "2026-11-22T06:59:30Z", "worker": "RUNNING", "consecutive_failures": 0, "reason": "Running one bounded operation step."}`)
	if got := status(root); got["cases"].Status != "PENDING" {
		t.Fatalf("with a live worker: %+v", got)
	}
	writeOperationFile(t, heartbeat, `{"checked_at": "2026-11-22T06:40:00Z", "worker": "RUNNING", "consecutive_failures": 0, "reason": ""}`)
	if got := status(root); got["cases"].Status != awaitingWorkerStatus {
		t.Fatalf("with a stale worker: %+v", got)
	}
	// A live checkpoint wins over the copy in the release state.
	writeOperationFile(t, filepath.Join(root, operationStatusDir, "cases.json"), `{"status": "WAITING_FOR_CUTOVER", "reason": "cutover"}`)
	if got := status(root); got["cases"].Status != "WAITING_FOR_CUTOVER" || got["cases"].Reason != "cutover" {
		t.Fatalf("with a checkpoint: %+v", got)
	}
	assertWorkerFileTrust(t, body, root, heartbeat, now)
}

// assertWorkerFileTrust: a stale heartbeat is projected; a world-readable one is ignored.
func assertWorkerFileTrust(t *testing.T, body []byte, root, heartbeat string, now time.Time) {
	t.Helper()
	view := projectReleases(body, "", now)
	view.overlayOperationWorker(root, now)
	if view.OperationWorker == nil || !view.OperationWorker.Stale {
		t.Fatalf("worker not projected: %+v", view.OperationWorker)
	}
	// Files other users can read are ignored, as for the release state.
	if err := os.Chmod(heartbeat, 0o644); err != nil {
		t.Fatal(err)
	}
	view = projectReleases(body, "", now)
	view.overlayOperationWorker(root, now)
	if view.OperationWorker != nil {
		t.Fatal("a world-readable worker file was trusted")
	}
}
