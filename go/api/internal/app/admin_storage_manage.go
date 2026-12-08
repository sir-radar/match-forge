package app

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"regexp"
	"strings"
	"time"

	"football-forecasting/go/api/internal/storage"
	"github.com/jackc/pgx/v5/pgxpool"
)

var storageResourceID = regexp.MustCompile(`^[0-9a-f]{64}$`)

// storageManagerFor builds the single resource manager for the operating runner.
// Without a valid policy it still manages databases and worktrees.
func storageManagerFor(runner SyncRunner, logger interface {
	Error(string, ...any)
}) (*storage.Manager, *pgxpool.Pool) {
	command, ok := runner.(*CommandSyncRunner)
	if !ok || command.pool == nil {
		return nil, nil
	}
	pool := command.pool
	var ownedPool *pgxpool.Pool
	// Database lifecycle management needs CREATEDB, pg_monitor and file reads that
	// the scoped API role does not hold; it gets its own small pool when configured.
	if url := os.Getenv(adminDatabaseURLEnv); url != "" {
		config, err := pgxpool.ParseConfig(url)
		if err != nil {
			logger.Error("admin database URL invalid; storage management disabled", "error", err)
			return nil, nil
		}
		config.MaxConns = 4
		config.ConnConfig.RuntimeParams["application_name"] = "matchforge-storage"
		if pool, err = pgxpool.NewWithConfig(context.Background(), config); err != nil {
			logger.Error("admin database pool unavailable; storage management disabled", "error", err)
			return nil, nil
		}
		ownedPool = pool
	}
	manager := &storage.Manager{Pool: pool, Repository: command.storageWorkspace(), Logger: command.logger}
	if path := os.Getenv("MATCHFORGE_STORAGE_POLICY"); path != "" {
		policy, err := storage.LoadPolicy(path)
		if err != nil {
			logger.Error("storage policy invalid; filesystem management disabled", "error", err)
		} else {
			manager.Policy = &policy
		}
	}
	return manager, ownedPool
}

func (application *App) storageReady(ctx context.Context) bool {
	if application.storage == nil {
		return false
	}
	var ready bool
	err := application.storage.Pool.QueryRow(ctx, `SELECT to_regclass('football.storage_operations') IS NOT NULL`).Scan(&ready)
	return err == nil && ready
}

func (application *App) requireStorage(response http.ResponseWriter, request *http.Request) bool {
	if application.storageReady(request.Context()) {
		return true
	}
	application.publicError(response, http.StatusConflict, "Storage management migration has not been deployed.")
	return false
}

// ownerActor authenticates the owner credential for actions that change what may
// be deleted. The browser Origin check alone is not sufficient for these.
func (application *App) ownerActor(response http.ResponseWriter, request *http.Request) (string, bool) {
	if !validAdminToken(application.config.AdminCLIToken, request.Header.Get("Authorization")) {
		application.publicError(response, http.StatusForbidden, "Owner credential required for this storage action.")
		return "", false
	}
	identity := sha256.Sum256([]byte(application.config.AdminCLIToken))
	return "owner:" + hex.EncodeToString(identity[:8]), true
}

func decodeStorage(response http.ResponseWriter, request *http.Request, body any) bool {
	decoder := json.NewDecoder(http.MaxBytesReader(response, request.Body, 64<<10))
	decoder.DisallowUnknownFields()
	return decoder.Decode(body) == nil && decoder.Decode(new(any)) == io.EOF
}

func validResourceIDs(ids []string) bool {
	if len(ids) == 0 || len(ids) > storage.MaxBatch {
		return false
	}
	for _, id := range ids {
		if !storageResourceID.MatchString(id) {
			return false
		}
	}
	return true
}

// storageInventoryWait keeps the inventory response inside the handler deadline.
const storageInventoryWait = 25 * time.Second

func (application *App) storageResources(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	if request.URL.Query().Get("refresh") == "1" {
		storage.InvalidateMeasurements()
	}
	// Read the queue first: a comparison reported finished is then already in the inventory.
	comparisons := storage.CompareQueue()
	// Answer before the handler deadline: the shared observation keeps running,
	// and the next load returns it.
	ctx, cancel := context.WithTimeout(request.Context(), storageInventoryWait)
	defer cancel()
	inventory, err := application.storage.DisplayInventory(ctx)
	if errors.Is(err, storage.ErrInventoryPending) {
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusServiceUnavailable, "Storage inventory is still being observed. Reload in a few seconds.")
		return
	}
	if err != nil {
		application.respondOperation(response, nil, err)
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]any{"inventory": inventory, "comparisons": comparisons})
}

type storageActionBody struct {
	Action      string   `json:"action"`
	ResourceIDs []string `json:"resource_ids"`
}

func (application *App) previewStorageAction(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	var body storageActionBody
	if !decodeStorage(response, request, &body) || !validResourceIDs(body.ResourceIDs) {
		application.publicError(response, http.StatusBadRequest, "Select between 1 and 50 managed resources.")
		return
	}
	plan, _, err := application.storage.Preview(storage.DeferMeasurements(request.Context()), body.Action, body.ResourceIDs)
	if err != nil {
		if errors.Is(err, storage.ErrInvalidAction) || errors.Is(err, storage.ErrInvalidSelection) {
			application.publicError(response, http.StatusBadRequest, err.Error())
			return
		}
		application.respondOperation(response, nil, err)
		return
	}
	application.writeJSON(response, http.StatusOK, plan)
}

func (application *App) executeStorageAction(response http.ResponseWriter, request *http.Request) {
	// Authenticate before revealing anything about storage readiness.
	actor, ok := application.ownerActor(response, request)
	if !ok {
		return
	}
	if !application.requireStorage(response, request) {
		return
	}
	var body storage.SubmitRequest
	if !decodeStorage(response, request, &body) || !validResourceIDs(body.ResourceIDs) || !storageResourceID.MatchString(body.PlanSHA256) {
		application.publicError(response, http.StatusBadRequest, "Invalid storage action request.")
		return
	}
	batch, err := application.storage.Submit(storage.DeferMeasurements(request.Context()), body, actor)
	if err != nil {
		application.writeStorageError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, batch)
}

func (application *App) writeStorageError(response http.ResponseWriter, err error) {
	switch {
	case errors.Is(err, storage.ErrStalePlan), errors.Is(err, storage.ErrBusy):
		application.publicError(response, http.StatusConflict, err.Error())
	case errors.Is(err, storage.ErrConfirmation):
		application.publicError(response, http.StatusBadRequest, err.Error())
	case strings.Contains(err.Error(), "protected"):
		application.publicError(response, http.StatusForbidden, "A selected resource is protected; nothing was changed.")
	default:
		application.respondOperation(response, nil, err)
	}
}

func (application *App) storageOperations(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	operations, err := application.storage.Operations(request.Context(), 200)
	if operations == nil {
		operations = []storage.OperationRecord{}
	}
	application.respondOperation(response, map[string]any{"operations": operations}, err)
}

// storageLifecycle reports the five-hour cleanup policy, tracked resources with
// their eligibility, the audit trail and unregistered test databases.
func (application *App) storageLifecycle(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	status, err := application.storage.LifecycleStatus(request.Context())
	application.respondOperation(response, status, err)
}

// storageLifecycleDryRun evaluates the five-hour policy without changing or
// deleting anything and returns the plan. The run is detached from the request:
// if it outlasts the response deadline it still finishes and its report appears
// in the lifecycle history.
func (application *App) storageLifecycleDryRun(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	type result struct {
		plan storage.LifecyclePlan
		err  error
	}
	done := make(chan result, 1)
	go func() {
		plan, err := application.storage.DryRunLifecycle(context.WithoutCancel(request.Context()))
		done <- result{plan, err}
	}()
	timer := time.NewTimer(storageInventoryWait)
	defer timer.Stop()
	select {
	case r := <-done:
		switch {
		case errors.Is(r.err, storage.ErrDryRunRunning):
			application.writeJSON(response, http.StatusAccepted, map[string]any{"state": "RUNNING"})
		case errors.Is(r.err, storage.ErrLifecycleDisabled):
			application.publicError(response, http.StatusConflict, "The storage policy does not enable lifecycle cleanup.")
		case r.err != nil:
			application.respondOperation(response, nil, r.err)
		default:
			application.writeJSON(response, http.StatusOK, map[string]any{"state": "COMPLETE", "plan": r.plan})
		}
	case <-timer.C:
		application.writeJSON(response, http.StatusAccepted, map[string]any{"state": "RUNNING"})
	case <-request.Context().Done():
		return
	}
}

// storageMaintenance returns the latest daily, weekly and monthly reports.
func (application *App) storageMaintenance(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	reports, err := application.storage.MaintenanceHistory(request.Context(), 60)
	var policy *storage.MaintenancePolicy
	if application.storage.Policy != nil {
		policy = application.storage.Policy.Maintenance
	}
	application.respondOperation(response, map[string]any{"policy": policy, "reports": reports}, err)
}

func (application *App) cancelStorageBatch(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	id := request.PathValue("batch_id")
	if !backupRequestID.MatchString(id) {
		application.publicError(response, http.StatusBadRequest, "Invalid batch identity.")
		return
	}
	cancelled, err := application.storage.Cancel(request.Context(), id)
	application.respondOperation(response, map[string]any{"cancelled": cancelled}, err)
}

func (application *App) compareStorageDatabases(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	var body struct {
		ResourceIDs []string `json:"resource_ids"`
	}
	if !decodeStorage(response, request, &body) || !validResourceIDs(body.ResourceIDs) {
		application.publicError(response, http.StatusBadRequest, "Select between 1 and 50 databases.")
		return
	}
	queued, err := application.storage.StartCompare(storage.DeferMeasurements(request.Context()), body.ResourceIDs)
	if err != nil {
		switch {
		case errors.Is(err, storage.ErrInvalidSelection):
			application.publicError(response, http.StatusBadRequest, err.Error())
		case errors.Is(err, storage.ErrAuthorityUnverified):
			application.publicError(response, http.StatusConflict, err.Error())
		default:
			application.respondOperation(response, nil, err)
		}
		return
	}
	application.writeJSON(response, http.StatusAccepted, map[string]any{"queued": queued})
}

func (application *App) recordStorageDisposition(response http.ResponseWriter, request *http.Request) {
	// Authenticate before revealing anything about storage readiness.
	actor, ok := application.ownerActor(response, request)
	if !ok {
		return
	}
	if !application.requireStorage(response, request) {
		return
	}
	var body dispositionBody
	if !decodeStorage(response, request, &body) || !body.valid() {
		application.publicError(response, http.StatusBadRequest, "Only UNIQUE_DATA_NOT_REQUIRED is accepted. Explain the decision in 20 to 4000 characters.")
		return
	}
	rationale := strings.TrimSpace(body.Rationale)
	err := application.storage.Dispose(storage.DeferMeasurements(request.Context()), body.ResourceID, body.Evidence, rationale, actor)
	if errors.Is(err, storage.ErrStalePlan) {
		application.publicError(response, http.StatusConflict, "Evidence changed since you reviewed it; refresh first.")
		return
	}
	if errors.Is(err, storage.ErrMeasurementPending) {
		application.publicError(response, http.StatusConflict, err.Error())
		return
	}
	application.respondOperation(response, map[string]any{"recorded": err == nil}, err)
}

type dispositionBody struct {
	ResourceID  string `json:"resource_id"`
	Evidence    string `json:"evidence_sha256"`
	Disposition string `json:"disposition"`
	Rationale   string `json:"rationale"`
}

func (b dispositionBody) valid() bool {
	rationale := strings.TrimSpace(b.Rationale)
	return storageResourceID.MatchString(b.ResourceID) && storageResourceID.MatchString(b.Evidence) &&
		b.Disposition == "UNIQUE_DATA_NOT_REQUIRED" &&
		len(rationale) >= 20 && len(rationale) <= 4000
}

// recoverStorage resolves operations interrupted by a previous shutdown.
func (application *App) recoverStorage(ctx context.Context) {
	if !application.storageReady(ctx) {
		return
	}
	if err := application.storage.Recover(ctx); err != nil {
		application.logger.Error("storage operation recovery failed", "error", err)
	}
}
