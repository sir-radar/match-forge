package app

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"regexp"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

const (
	sourceSyncRunPredicate   = `sync_type='EXTERNAL_PREDICTIONS' AND nullif(parameters->>'source','') IS NOT NULL`
	maxExternalSourceStreams = 16
)

var externalSourceStreamPath = regexp.MustCompile(`^/v1/admin/external-sources/runs/[0-9a-f-]{36}/events$`)

func (application *App) acquireExternalStreamSlot(response http.ResponseWriter) (func(), bool) {
	if application.externalStreams == nil {
		return func() {}, true
	}
	select {
	case application.externalStreams <- struct{}{}:
		return func() { <-application.externalStreams }, true
	default:
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusServiceUnavailable, "too many live update connections")
		return nil, false
	}
}

func (application *App) externalStreamContext(parent context.Context) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithTimeout(parent, 15*time.Second)
	shutdown := application.shutdownChannel()
	if shutdown == nil {
		return ctx, cancel
	}
	done := make(chan struct{})
	go func() {
		select {
		case <-shutdown:
			cancel()
		case <-done:
		}
	}()
	return ctx, func() {
		close(done)
		cancel()
	}
}

func (application *App) externalSourceRunEvents(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	releaseSlot, acquired := application.acquireExternalStreamSlot(response)
	if !acquired {
		return
	}
	defer releaseSlot()
	ctx, cancel := application.externalStreamContext(request.Context())
	defer cancel()
	connection, err := runner.pool.Acquire(ctx)
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	defer releaseSourceSubscription(connection)
	if _, err = connection.Exec(ctx, "LISTEN matchforge_external_source_sync"); err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	id := request.PathValue("run_id")
	run, err := readExternalRun(ctx, connection, id)
	if err != nil {
		application.publicError(response, http.StatusNotFound, "External source job not found")
		return
	}
	response.Header().Set("Content-Type", "text/event-stream")
	response.Header().Set("X-Accel-Buffering", "no")
	streamExternalRun(ctx, connection, response, run)
}

func (application *App) controlExternalSourceRun(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required",
			"Unlock owner actions to continue", false, "")
		return
	}
	id, action := request.PathValue("run_id"), request.PathValue("action")
	run, err := application.syncRunner.Get(request.Context(), id)
	if err != nil || run.Type != SyncExternalPredictions || stringParameter(run.Parameters, "source") == "" {
		application.publicError(response, http.StatusNotFound, "External source job not found")
		return
	}
	switch action {
	case "stop":
		run, err = application.syncRunner.Stop(request.Context(), id)
	case "retry":
		run, err = application.syncRunner.Retry(request.Context(), id)
	default:
		application.publicError(response, http.StatusBadRequest, "Invalid external source job action")
		return
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, run)
}

func releaseSourceSubscription(connection *pgxpool.Conn) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if _, err := connection.Exec(ctx, "UNLISTEN matchforge_external_source_sync"); err != nil {
		_ = connection.Hijack().Close(ctx)
		return
	}
	connection.Release()
}

func readExternalRun(ctx context.Context, connection *pgxpool.Conn, id string) (SyncRun, error) {
	return scanSyncRun(connection.QueryRow(ctx, syncRunSelect+
		" WHERE run_id=$1 AND "+sourceSyncRunPredicate, id))
}

func streamExternalRun(ctx context.Context, connection *pgxpool.Conn, response http.ResponseWriter, run SyncRun) {
	for {
		if !writeSourceEvent(response, run) || !SyncRunStatus(run.Status).IsActive() {
			return
		}
		if !waitSourceEvent(ctx, connection, run.ID) {
			return
		}
		next, err := readExternalRun(ctx, connection, run.ID)
		if err != nil {
			return
		}
		run = next
	}
}

func writeSourceEvent(response http.ResponseWriter, run SyncRun) bool {
	event := map[string]string{"status": run.Status}
	if run.ErrorMessage != nil {
		event["error"] = *run.ErrorMessage
	}
	value, err := json.Marshal(event)
	if err != nil {
		return false
	}
	if _, err = fmt.Fprintf(response, "data: %s\n\n", value); err != nil {
		return false
	}
	return http.NewResponseController(response).Flush() == nil
}

func waitSourceEvent(ctx context.Context, connection *pgxpool.Conn, id string) bool {
	for {
		event, err := connection.Conn().WaitForNotification(ctx)
		if err != nil {
			return false
		}
		if event.Payload == id {
			return true
		}
	}
}
