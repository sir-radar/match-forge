package app

import (
	"cmp"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"time"
)

// ReleaseOpStatus names the lifecycle states of a post-deployment release operation.
type ReleaseOpStatus string

const (
	ReleaseOpPending             ReleaseOpStatus = "PENDING"
	ReleaseOpWaitingForResources ReleaseOpStatus = "WAITING_FOR_RESOURCES"
	ReleaseOpRunning             ReleaseOpStatus = "RUNNING"
	ReleaseOpPaused              ReleaseOpStatus = "PAUSED"
	ReleaseOpBlocked             ReleaseOpStatus = "BLOCKED"
	ReleaseOpFailed              ReleaseOpStatus = "FAILED"
	ReleaseOpCompleted           ReleaseOpStatus = "COMPLETED"
	ReleaseOpCancelled           ReleaseOpStatus = "CANCELLED"
	ReleaseOpSuperseded          ReleaseOpStatus = "SUPERSEDED"
	ReleaseOpAwaitingWorker      ReleaseOpStatus = "AWAITING_WORKER"
)

const (
	releaseOpPermanent    = "PERMANENT"
	releaseOpUnclassified = "UNCLASSIFIED"
)

func (status ReleaseOpStatus) IsSettled() bool {
	return status == ReleaseOpCompleted || status == ReleaseOpCancelled || status == ReleaseOpSuperseded
}

func (status ReleaseOpStatus) CanPause() bool {
	return !status.IsSettled()
}

func (status ReleaseOpStatus) CanRetry() bool {
	return status == ReleaseOpFailed
}

type ReleaseOperationResources struct {
	Read  []string `json:"read"`
	Write []string `json:"write"`
}

type ReleaseOperationStageDetail struct {
	Status         string `json:"status"`
	Description    string `json:"description,omitempty"`
	CompletedUnits int    `json:"completed_units"`
	TotalUnits     *int   `json:"total_units,omitempty"`
	RemainingUnits *int   `json:"remaining_units,omitempty"`
	FailedUnits    int    `json:"failed_units"`
	SkippedUnits   int    `json:"skipped_units"`
	Verified       bool   `json:"verified"`
	StartedAt      string `json:"started_at,omitempty"`
	CompletedAt    string `json:"completed_at,omitempty"`
	Error          string `json:"error,omitempty"`
}

type ReleaseOperationProgressEvent struct {
	At      string `json:"at"`
	Kind    string `json:"kind"`
	Stage   string `json:"stage,omitempty"`
	Message string `json:"message"`
	Count   *int   `json:"count,omitempty"`
}

type ReleaseOperationUniversalProgress struct {
	CurrentStage         string                                 `json:"current_stage,omitempty"`
	CurrentActivity      string                                 `json:"current_activity,omitempty"`
	CompletedUnits       int                                    `json:"completed_units"`
	TotalUnits           *int                                   `json:"total_units,omitempty"`
	RemainingUnits       *int                                   `json:"remaining_units,omitempty"`
	ProgressPercent      *float64                               `json:"progress_percent,omitempty"`
	IndeterminateReason  string                                 `json:"indeterminate_reason,omitempty"`
	ScopeExpanded        bool                                   `json:"scope_expanded,omitempty"`
	SuccessfulUnits      int                                    `json:"successful_units"`
	FailedUnits          int                                    `json:"failed_units"`
	SkippedUnits         int                                    `json:"skipped_units"`
	SkippedReasons       map[string]int                         `json:"skipped_reasons,omitempty"`
	StartedAt            string                                 `json:"started_at,omitempty"`
	LastProgressAt       string                                 `json:"last_progress_at,omitempty"`
	EstimatedCompletion  string                                 `json:"estimated_completion,omitempty"`
	NextStage            string                                 `json:"next_stage,omitempty"`
	LastError            string                                 `json:"last_error,omitempty"`
	Blocker              string                                 `json:"blocker,omitempty"`
	CycleNumber          *int                                   `json:"cycle_number,omitempty"`
	LastCompletedCycleAt string                                 `json:"last_completed_cycle_at,omitempty"`
	NextScheduledAt      string                                 `json:"next_scheduled_at,omitempty"`
	StageDetails         map[string]ReleaseOperationStageDetail `json:"stage_details,omitempty"`
	RecentEvents         []ReleaseOperationProgressEvent        `json:"recent_events,omitempty"`
}

type ReleaseOperationScheduling struct {
	ExecutionToken            string                     `json:"execution_token,omitempty"`
	HeldResources             *ReleaseOperationResources `json:"held_resources,omitempty"`
	BlockingOperations        []string                   `json:"blocking_operations,omitempty"`
	ConflictingResources      []string                   `json:"conflicting_resources,omitempty"`
	WaitingSince              string                     `json:"waiting_since,omitempty"`
	QueuePosition             *int                       `json:"queue_position,omitempty"`
	LastSchedulerEvaluationAt string                     `json:"last_scheduler_evaluation_at,omitempty"`
	LeaseExpiresAt            string                     `json:"lease_expires_at,omitempty"`
}

type ReleaseOperationStallAssessment struct {
	State    string         `json:"state"`
	Reason   string         `json:"reason,omitempty"`
	Evidence map[string]any `json:"evidence,omitempty"`
}

// Operation definitions and progress are written by the release agent. The
// Admin API projects bounded evidence and can request a retry of an issued token.
type ReleaseOperationDefinition struct {
	ID                      string                     `json:"id"`
	Handler                 string                     `json:"handler"`
	Classification          string                     `json:"classification"`
	Lifecycle               string                     `json:"lifecycle,omitempty"`
	Purpose                 string                     `json:"purpose"`
	CompletionCondition     string                     `json:"completion_condition,omitempty"`
	Environment             string                     `json:"environment"`
	Database                string                     `json:"database"`
	Resources               *ReleaseOperationResources `json:"resources,omitempty"`
	SourcePR                int                        `json:"source_pr"`
	MergeSHA                string                     `json:"merge_sha"`
	VerificationRequirement string                     `json:"verification_requirement,omitempty"`
	RecoveryInstructions    string                     `json:"recovery_instructions,omitempty"`
	DependsOn               []string                   `json:"depends_on"`
	// Issues receive the operation's evidence as one comment per outcome.
	Issues []int `json:"issues,omitempty"`
}

// ReleaseOperationJob is a detached command job a command handler started.
type ReleaseOperationJob struct {
	JobID      string `json:"job_id"`
	PID        int    `json:"pid"`
	StartedAt  string `json:"started_at"`
	ReleaseSHA string `json:"release_sha"`
	Log        string `json:"log,omitempty"`
	ExitCode   *int   `json:"exit_code,omitempty"`
	FinishedAt string `json:"finished_at,omitempty"`
	// StoppedForPause marks a job the worker stopped for an Admin pause.
	StoppedForPause bool `json:"stopped_for_pause,omitempty"`
	// StoppedForCutover marks a job the worker suspended to prioritize release cutover.
	StoppedForCutover bool `json:"stopped_for_cutover,omitempty"`
}

// ReleaseOperationFailure is the worker's last recorded problem: when, a plain
// summary, the raw reason and the failed ledger stage, if any.
type ReleaseOperationFailure struct {
	At      string `json:"at"`
	Summary string `json:"summary"`
	Error   string `json:"error,omitempty"`
	Stage   string `json:"stage,omitempty"`
}

// ReleaseOperationStage is one run-ledger stage; summaries stay in the evidence file.
type ReleaseOperationStage struct {
	Status     string `json:"status"`
	StartedAt  string `json:"started_at,omitempty"`
	FinishedAt string `json:"finished_at,omitempty"`
	Error      string `json:"error,omitempty"`
}

type ReleaseOperationMeasurement struct {
	Before *int `json:"before"`
	After  *int `json:"after"`
}

type releaseOperationMeasurements map[string]ReleaseOperationMeasurement

// External fixture resolution records flat counts in the ledger. Project its
// baseline and final counts through the same API fields as recovery gap counts.
func (m *releaseOperationMeasurements) UnmarshalJSON(data []byte) error {
	var paired map[string]ReleaseOperationMeasurement
	if err := json.Unmarshal(data, &paired); err == nil {
		*m = paired
		return nil
	}
	var counts map[string]*int
	if err := json.Unmarshal(data, &counts); err != nil {
		return err
	}
	measurements := make(releaseOperationMeasurements, len(counts))
	for name, count := range counts {
		if name == "before" {
			measurements[name] = ReleaseOperationMeasurement{Before: count}
		} else {
			measurements[name] = ReleaseOperationMeasurement{After: count}
		}
	}
	*m = measurements
	return nil
}

// ReleaseDuplicateSweep projects only the report of the duplicate-history-sweep
// operation: its counts and reasons, never fixture IDs or failure messages.
type ReleaseDuplicateSweep struct {
	Summary *ReleaseDuplicateSweepSummary `json:"summary,omitempty"`
}

// ReleaseDuplicateSweepSummary is one sweep's numbers, never added up across
// sweeps: days and resolutions of this sweep, and the register as it stands.
type ReleaseDuplicateSweepSummary struct {
	StartedAt   *string `json:"started_at"`
	CompletedAt *string `json:"completed_at"`
	NextSweepAt *string `json:"next_sweep_at"`
	Days        struct {
		Discovered int `json:"discovered"`
		Scheduled  int `json:"scheduled"`
		Done       int `json:"done"`
		Left       int `json:"left"`
		Failed     int `json:"failed"`
	} `json:"days"`
	Pairs struct {
		Resolved          int  `json:"resolved"`
		Dismissed         int  `json:"dismissed"`
		AwaitingEvidence  int  `json:"awaiting_evidence"`
		OwnerDecision     int  `json:"owner_decision"`
		Failed            int  `json:"failed"`
		PermissionRefused int  `json:"permission_refused"`
		Unconfirmed       int  `json:"unconfirmed"`
		Recurring         int  `json:"recurring"`
		Recreated         *int `json:"recreated"`
	} `json:"pairs"`
	Reasons            map[string]int `json:"reasons"`
	PermissionRefusals map[string]int `json:"permission_refusals"`
	FailureClasses     map[string]int `json:"failure_classes"`
}

type ReleaseOperationExecutor struct {
	BackendPID  int    `json:"backend_pid"`
	Application string `json:"application"`
	Since       string `json:"since"`
}

type ReleaseOperationIssueReport struct {
	Report string `json:"report"`
	URL    string `json:"url,omitempty"`
}

type ReleaseOperationProgress struct {
	Status            string `json:"status"`
	StartedAt         string `json:"started_at,omitempty"`
	CompletedAt       string `json:"completed_at,omitempty"`
	ExecutingSHA      string `json:"executing_sha,omitempty"`
	VerifiedSHA       string `json:"verified_sha,omitempty"`
	Cutoff            string `json:"cutoff,omitempty"`
	Checkpoint        string `json:"checkpoint,omitempty"`
	VerifiedDecisions *int   `json:"verified_decisions,omitempty"`
	SupersededBy      string `json:"superseded_by,omitempty"`
	Processed         *int   `json:"processed,omitempty"`
	Changed           *int   `json:"changed,omitempty"`
	Remaining         *int   `json:"remaining,omitempty"`
	Reason            string `json:"reason,omitempty"`
	RetryAttempts     *int   `json:"retry_attempts,omitempty"`
	MaxAttempts       *int   `json:"max_attempts,omitempty"`
	RetryToken        string `json:"retry_token,omitempty"`
	LastRetry         string `json:"last_retry,omitempty"`
	NextAttemptAt     string `json:"next_attempt_at,omitempty"`
	Approval          string `json:"approval_reference,omitempty"`
	DeclarationHash   string `json:"declaration_sha256,omitempty"`
	Verification      string `json:"verification,omitempty"`
	UpdatedAt         string `json:"updated_at,omitempty"`
	// Admin pause: the status the operation resumes to and whether a stopped
	// command job is still exiting.
	PausedAt          string                        `json:"paused_at,omitempty"`
	PausedStatus      string                        `json:"paused_status,omitempty"`
	ResumedAt         string                        `json:"resumed_at,omitempty"`
	JobStopping       bool                          `json:"job_stopping,omitempty"`
	Failure           *ReleaseOperationFailure      `json:"failure,omitempty"`
	ResumeReviewID    string                        `json:"resume_review_id,omitempty"`
	ResumeReview      *releaseOperationResumeReview `json:"resume_review,omitempty"`
	InvalidCheckpoint bool                          `json:"invalid_checkpoint,omitempty"`
	// Command handlers: the ledger run they complete and the job that drives it.
	LedgerKind       string                                 `json:"ledger_kind,omitempty"`
	Job              *ReleaseOperationJob                   `json:"job,omitempty"`
	LastJob          *ReleaseOperationJob                   `json:"last_job,omitempty"`
	Launches         *int                                   `json:"launches,omitempty"`
	Executor         *ReleaseOperationExecutor              `json:"executor,omitempty"`
	Stages           map[string]ReleaseOperationStage       `json:"stages,omitempty"`
	Measurements     releaseOperationMeasurements           `json:"measurements,omitempty"`
	IssueReports     map[string]ReleaseOperationIssueReport `json:"issue_reports,omitempty"`
	IssueReportError string                                 `json:"issue_report_error,omitempty"`
	// ObservationError is the last failed read while following a live job.
	ObservationError string `json:"observation_error,omitempty"`
	// DuplicateSweep carries the duplicate history sweep's latest report (#1197).
	DuplicateSweep *ReleaseDuplicateSweep `json:"duplicate_sweep,omitempty"`
	// Universal progress, resource scheduling, and stall assessment.
	Progress        *ReleaseOperationUniversalProgress `json:"progress,omitempty"`
	Scheduling      *ReleaseOperationScheduling        `json:"scheduling,omitempty"`
	StallAssessment *ReleaseOperationStallAssessment   `json:"stall_assessment,omitempty"`
	Backup          *struct {
		SnapshotID string `json:"snapshot_id"`
		SHA256     string `json:"sha256"`
		VerifiedAt string `json:"verified_at"`
		Restore    string `json:"restore"`
	} `json:"backup_evidence,omitempty"`
}

type ReleaseOperation struct {
	ReleaseOperationDefinition
	ReleaseOperationProgress
	// PauseAction is the Admin control offered now (PAUSE or RESUME), and
	// PauseRequest a choice the worker has not applied yet.
	PauseAction  string `json:"pause_action,omitempty"`
	PauseRequest string `json:"pause_request,omitempty"`
}

// releaseOperationRecord is the worker's saved progress with its copy of the lifecycle and
// resources. ReleaseOperation never embeds it: encoding/json drops a name that two embedded
// structs share, which hid both fields from the response.
type releaseOperationRecord struct {
	ReleaseOperationProgress
	Lifecycle string                     `json:"lifecycle,omitempty"`
	Resources *ReleaseOperationResources `json:"resources,omitempty"`
}

func (state *releaseState) operation(id string) ReleaseOperation {
	record, ok := state.OperationProgress[id]
	if !ok {
		record.Status = string(ReleaseOpPending)
	}
	op := ReleaseOperation{ReleaseOperationDefinition: state.Operations[id]}
	op.observe(record)
	return op
}

// observe takes the worker's progress. The declared lifecycle and resources win over the
// recorded ones, and a lifecycle nobody recorded is UNCLASSIFIED, never guessed.
func (operation *ReleaseOperation) observe(record releaseOperationRecord) {
	operation.ReleaseOperationProgress = record.ReleaseOperationProgress
	if operation.Lifecycle == "" || operation.Lifecycle == releaseOpUnclassified {
		operation.Lifecycle = cmp.Or(record.Lifecycle, releaseOpUnclassified)
	}
	operation.Resources = cmp.Or(operation.Resources, record.Resources)
}

func (state *releaseState) projectOperations() []ReleaseOperation {
	var active []ReleaseOperation

	for id := range state.Operations {
		op := state.operation(id)
		// A permanent operation stays listed: a finished cycle never retires it.
		if ReleaseOpStatus(op.Status) != ReleaseOpCompleted || op.Lifecycle == releaseOpPermanent {
			active = append(active, op)
		}
	}
	slices.SortFunc(active, func(a, b ReleaseOperation) int {
		if a.SourcePR != b.SourcePR {
			return a.SourcePR - b.SourcePR
		}
		return cmp.Compare(a.ID, b.ID)
	})
	for index := range state.Releases {
		record := &state.Releases[index]
		for _, id := range record.OperationIDs {
			record.Operations = append(record.Operations, state.operation(id))
		}
		record.OperationIDs = nil
	}
	return active
}

var releaseOperationID = regexp.MustCompile("^[a-z][a-z0-9-]{0,79}$")

type operationRetryRequest struct {
	OperationID string `json:"operation_id"`
	RequestID   string `json:"request_id"`
	RequestedAt string `json:"requested_at,omitempty"`
}

func (application *App) retryReleaseOperation(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	var form operationRetryRequest
	if !decodeStorage(response, request, &form) || !releaseOperationID.MatchString(form.OperationID) ||
		!releaseRetryToken.MatchString(form.RequestID) || form.RequestedAt != "" {
		application.publicError(response, http.StatusBadRequest, "Invalid operation retry request.")
		return
	}
	root := application.config.RepoRoot
	acknowledged, allowed := operationRetryTarget(root, form)
	if !allowed {
		application.publicError(response, http.StatusConflict, "Retry eligibility changed. Refresh the release and try again.")
		return
	}
	if !acknowledged {
		form.RequestedAt = time.Now().UTC().Format(time.RFC3339)
		path := filepath.Join(root, releaseRequestsPath, "operation-retry-"+form.RequestID+".json")
		if err := writeReleaseRequest(path, form); err != nil && !errors.Is(err, os.ErrExist) {
			application.publicError(response, http.StatusInternalServerError, "Could not queue the operation retry.")
			return
		}
	}
	response.WriteHeader(http.StatusAccepted)
}

func operationRetryTarget(root string, form operationRetryRequest) (acknowledged, allowed bool) {
	body, _, _ := readReleaseState(root)
	var state releaseState
	if json.Unmarshal(body, &state) != nil {
		return false, false
	}
	op := state.operation(form.OperationID)
	if op.ID == "" {
		return false, false
	}
	if op.LastRetry == form.RequestID {
		return true, true
	}
	return false, ReleaseOpStatus(op.Status).CanRetry() && op.RetryToken == form.RequestID
}
