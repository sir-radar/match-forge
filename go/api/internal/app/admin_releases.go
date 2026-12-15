package app

import (
	"encoding/json"
	"io"
	"math"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

// The release agent owns this state; the API only projects it for Admin.
// Nothing here authorizes or starts a release: merges do that automatically.
const (
	releaseStatePath       = ".local/release-agent/state.json"
	releaseStreamPath      = "/v1/admin/releases/events"
	releaseStateLimit      = 4 << 20
	releaseHistoryLimit    = 50
	releaseHistoryPageSize = 20
	releaseAgentStaleAfter = 15 * time.Minute
)

var (
	releaseStreamCheck    = 2 * time.Second
	releaseStreamLifetime = 10 * time.Minute
)

type ReleaseGates struct {
	CI        string `json:"ci"`
	Backup    string `json:"backup"`
	Migration string `json:"migration"`
	Service   string `json:"service"`
	Recovery  string `json:"recovery"`
}

type ReleaseEvent struct {
	At     string `json:"at"`
	Event  string `json:"event"`
	Detail string `json:"detail"`
}

type ReleasePullRequest struct {
	Number int    `json:"number"`
	URL    string `json:"url"`
}

// ReleaseRestorePlan records why a rehearsal staged the archive for a parallel
// restore or kept the verified serial stream.
type ReleaseRestorePlan struct {
	Mode          string  `json:"mode"`
	Jobs          int     `json:"jobs"`
	Reason        *string `json:"reason"`
	ArchiveBytes  int64   `json:"archive_bytes"`
	FreeBytes     int64   `json:"free_bytes"`
	RequiredBytes int64   `json:"required_bytes"`
}

// ReleaseBackupTimings are per-stage seconds for one release point.
type ReleaseBackupTimings struct {
	DumpAndUploadSeconds    *float64            `json:"dump_and_upload_seconds,omitempty"`
	ChecksumReadSeconds     *float64            `json:"checksum_read_seconds,omitempty"`
	StageAndChecksumSeconds *float64            `json:"stage_and_checksum_seconds,omitempty"`
	ArchiveListSeconds      *float64            `json:"archive_list_seconds,omitempty"`
	RestoreSeconds          *float64            `json:"restore_seconds,omitempty"`
	CleanupSeconds          *float64            `json:"cleanup_seconds,omitempty"`
	RetentionSeconds        *float64            `json:"retention_seconds,omitempty"`
	RetentionAndCopySeconds *float64            `json:"retention_and_copy_seconds,omitempty"`
	RestorePlan             *ReleaseRestorePlan `json:"restore_plan,omitempty"`
	// A targeted point's rehearsal: rows restored into the operating schema.
	RehearsalSchemaSeconds  *float64 `json:"rehearsal_schema_seconds,omitempty"`
	RehearsalRestoreSeconds *float64 `json:"rehearsal_restore_seconds,omitempty"`
	RehearsalVerifySeconds  *float64 `json:"rehearsal_verify_seconds,omitempty"`
}

// ReleaseRestoreSample describes a completed restore of a verified backup point.
type ReleaseRestoreSample struct {
	SHA     string  `json:"sha"`
	Bytes   int64   `json:"bytes"`
	Seconds float64 `json:"seconds"`
	Mode    string  `json:"mode,omitempty"`
}

type ReleaseRestoreComparison struct {
	Status             string                `json:"status"`
	Current            *ReleaseRestoreSample `json:"current,omitempty"`
	Previous           *ReleaseRestoreSample `json:"previous,omitempty"`
	ImprovementPercent *float64              `json:"improvement_percent,omitempty"`
}

type ReleaseBackupPoint struct {
	Destination      string   `json:"destination"`
	SnapshotID       string   `json:"snapshot_id"`
	SHA256           string   `json:"sha256"`
	Bytes            int64    `json:"bytes"`
	Scope            string   `json:"scope"`
	ScopeNote        string   `json:"scope_note"`
	CapturedAt       string   `json:"captured_at"`
	VerifiedAt       string   `json:"verified_at"`
	TOCEntries       *int     `json:"toc_entries,omitempty"`
	TargetTables     []string `json:"target_tables,omitempty"`
	RestoreRehearsal *struct {
		Status             string  `json:"status"`
		DurationSeconds    float64 `json:"duration_seconds"`
		Mode               string  `json:"mode,omitempty"`
		Jobs               int     `json:"jobs,omitempty"`
		Fallback           *string `json:"fallback,omitempty"`
		ServerSettings     string  `json:"server_settings,omitempty"`
		SequencesChecked   *int    `json:"sequences_checked,omitempty"`
		ForeignKeysChecked *int    `json:"foreign_keys_checked,omitempty"`
		ViewsChecked       *int    `json:"views_checked,omitempty"`
	} `json:"restore_rehearsal"`
	Timings *ReleaseBackupTimings `json:"timings,omitempty"`
}

// ReleaseEnvironmentProblem names a variable and what is wrong. The agent never
// records values, so nothing here can expose a credential.
type ReleaseEnvironmentProblem struct {
	Name        string   `json:"name"`
	Scope       string   `json:"scope"`
	Problem     string   `json:"problem"`
	Services    []string `json:"services"`
	Instruction string   `json:"instruction"`
}

type ReleaseEnvironment struct {
	Status         string                      `json:"status"`
	CheckedAt      string                      `json:"checked_at"`
	Scopes         []string                    `json:"scopes,omitempty"`
	Problems       []ReleaseEnvironmentProblem `json:"problems,omitempty"`
	BuildVariables []string                    `json:"build_variables,omitempty"`
	Retry          *string                     `json:"retry,omitempty"`
}

type ReleaseMigrationEffect struct {
	Effect                  string `json:"effect"`
	PreviousBuildCompatible bool   `json:"previous_build_compatible"`
	Reason                  string `json:"reason"`
	Irreversible            bool   `json:"irreversible,omitempty"`
}

type ReleaseMigrationFinding struct {
	Line      int    `json:"line"`
	Effect    string `json:"effect"`
	Timing    string `json:"timing"`
	Statement string `json:"statement"`
	Reason    string `json:"reason"`
}

type ReleaseMigrationAnalysis struct {
	DetectedEffect        string                    `json:"detected_effect"`
	ImmediateDataChange   bool                      `json:"immediate_data_change"`
	RuntimeBehaviorChange bool                      `json:"runtime_behavior_change"`
	Findings              []ReleaseMigrationFinding `json:"findings"`
}

// releaseFindingLimit bounds the statements shown per migration.
const releaseFindingLimit = 20

type ReleaseCIWorkflow struct {
	RunID     *int64 `json:"run_id"`
	Attempt   *int   `json:"attempt"`
	CheckedAt string `json:"checked_at"`
}

type ReleaseRetryAction struct {
	Token  string `json:"token,omitempty"`
	Reason string `json:"reason,omitempty"`
}

type ReleaseRetry struct {
	Trigger     string `json:"trigger"`
	RequestedAt string `json:"requested_at"`
	RequestID   string `json:"request_id,omitempty"`
}

type ReleaseIncludedMerge struct {
	SHA         string             `json:"sha"`
	PullRequest ReleasePullRequest `json:"pull_request"`
	CIWorkflow  ReleaseCIWorkflow  `json:"ci_workflow"`
}

type ReleaseExemptionSkippedOperation struct {
	ID       string `json:"id"`
	Handler  string `json:"handler"`
	Reason   string `json:"reason"`
	Detail   string `json:"detail"`
	Manifest string `json:"manifest"`
}

type ReleaseExemptionDeferredOperation struct {
	ID             string `json:"id"`
	Handler        string `json:"handler"`
	Classification string `json:"classification"`
	Purpose        string `json:"purpose"`
	Manifest       string `json:"manifest"`
}

type ReleaseExemptionBlocker struct {
	Code     string `json:"code"`
	Detail   string `json:"detail"`
	Manifest string `json:"manifest"`
}

type ReleaseMotherPRExemption struct {
	Applied              bool                                `json:"applied"`
	PRNumber             *int                                `json:"pr_number,omitempty"`
	HeadRef              string                              `json:"head_ref,omitempty"`
	TaskIssue            *int                                `json:"task_issue,omitempty"`
	DetectionSignals     []string                            `json:"detection_signals,omitempty"`
	Reason               string                              `json:"reason,omitempty"`
	ManifestsInspected   int                                 `json:"manifests_inspected"`
	IgnoredNoneManifests int                                 `json:"ignored_none_manifests"`
	SkippedOperations    []ReleaseExemptionSkippedOperation  `json:"skipped_operations,omitempty"`
	DeferredOperations   []ReleaseExemptionDeferredOperation `json:"deferred_operations,omitempty"`
	Blockers             []ReleaseExemptionBlocker           `json:"blockers,omitempty"`
	EvaluatedAt          string                              `json:"evaluated_at,omitempty"`
}

type ReleaseDeploymentImpact struct {
	DocsOnly             bool     `json:"docs_only"`
	AffectedComponents   []string `json:"affected_components"`
	UnaffectedComponents []string `json:"unaffected_components"`
	ReusableArtifacts    []string `json:"reusable_artifacts"`
	ServicesToRestart    []string `json:"services_to_restart"`
	FallbackFullBuild    bool     `json:"fallback_full_build"`
	FallbackReason       *string  `json:"fallback_reason,omitempty"`
}

type ReleaseBackupDecision struct {
	RiskLevel         string   `json:"risk_level"`
	BackupRequirement string   `json:"backup_requirement"`
	Method            string   `json:"method"`
	Reason            string   `json:"reason"`
	TargetTables      []string `json:"target_tables,omitempty"`
	ReusedSnapshotID  string   `json:"reused_snapshot_id,omitempty"`
	ReusedCapturedAt  string   `json:"reused_captured_at,omitempty"`
	Escalated         bool     `json:"escalated"`
	EscalationReason  string   `json:"escalation_reason,omitempty"`
}

type ReleaseBudgetBreach struct {
	Stage         string  `json:"stage"`
	Seconds       float64 `json:"seconds"`
	BudgetSeconds int     `json:"budget_seconds"`
}

type ReleasePerformanceSummary struct {
	QueueWaitSeconds       float64               `json:"queue_wait_seconds"`
	ActiveExecutionSeconds float64               `json:"active_execution_seconds"`
	BackupWaitSeconds      float64               `json:"backup_wait_seconds"`
	SlowestStage           *string               `json:"slowest_stage,omitempty"`
	SlowestStageSeconds    *float64              `json:"slowest_stage_seconds,omitempty"`
	BudgetBreaches         []ReleaseBudgetBreach `json:"budget_breaches,omitempty"`
	Bottlenecks            []string              `json:"bottlenecks,omitempty"`
	RecoveredStages        []string              `json:"recovered_stages,omitempty"`
}

type ReleaseLockContention struct {
	LockName      string `json:"lock_name"`
	HolderPID     int    `json:"holder_pid"`
	HolderAlive   bool   `json:"holder_alive"`
	AcquiredAt    string `json:"acquired_at,omitempty"`
	WaitedSeconds *int   `json:"waited_seconds,omitempty"`
}

type ReleasePerformanceComparison struct {
	BaselineAverageSeconds   *float64 `json:"baseline_average_seconds,omitempty"`
	RecentAverageSeconds     *float64 `json:"recent_average_seconds,omitempty"`
	DurationImprovementPct   *float64 `json:"duration_improvement_percent,omitempty"`
	BaselineBackupWaitAvgSec *float64 `json:"baseline_backup_wait_avg_seconds,omitempty"`
	RecentBackupWaitAvgSec   *float64 `json:"recent_backup_wait_avg_seconds,omitempty"`
	BackupWaitReductionPct   *float64 `json:"backup_wait_reduction_percent,omitempty"`
	BaselineSampleCount      int      `json:"baseline_sample_count"`
	RecentSampleCount        int      `json:"recent_sample_count"`
}

type ReleaseExemptionAction struct {
	Token       string `json:"token"`
	Code        string `json:"code"`
	MergeSHA    string `json:"merge_sha"`
	PullRequest int    `json:"pull_request"`
	Detail      string `json:"detail"`
}

type ReleaseManualExemption struct {
	SHA         string `json:"sha"`
	PullRequest int    `json:"pull_request"`
	Code        string `json:"code"`
	Reason      string `json:"reason"`
	ExemptedBy  string `json:"exempted_by"`
	ExemptedAt  string `json:"exempted_at"`
}

type ReleaseRecord struct {
	OperationsState           string   `json:"operations_state,omitempty"`
	DeploymentDurationSeconds *float64 `json:"deployment_duration_seconds,omitempty"`

	ServiceDeployedAt     string                    `json:"service_deployed_at,omitempty"`
	OperationsCompletedAt string                    `json:"operations_completed_at,omitempty"`
	RolloutState          string                    `json:"rollout_state,omitempty"`
	OperationIDs          []string                  `json:"operation_ids,omitempty"`
	Operations            []ReleaseOperation        `json:"operations,omitempty"`
	MotherPRExemption     *ReleaseMotherPRExemption `json:"mother_pr_exemption,omitempty"`
	ExemptionAction       *ReleaseExemptionAction   `json:"exemption_action,omitempty"`
	UndeclaredExemptions  []ReleaseManualExemption  `json:"undeclared_exemptions,omitempty"`

	ReleaseID         string                               `json:"release_id"`
	SHA               string                               `json:"sha"`
	Kind              string                               `json:"kind"`
	State             string                               `json:"state"`
	Step              string                               `json:"step"`
	Attempts          int                                  `json:"attempts"`
	StepStartedAt     string                               `json:"step_started_at,omitempty"`
	SupersededBy      string                               `json:"superseded_by,omitempty"`
	IncludedMerges    []ReleaseIncludedMerge               `json:"included_merges,omitempty"`
	DiscoveredAt      string                               `json:"discovered_at"`
	FinishedAt        string                               `json:"finished_at,omitempty"`
	NextAttemptAt     *string                              `json:"next_attempt_at,omitempty"`
	Gates             ReleaseGates                         `json:"gates"`
	Risk              string                               `json:"risk,omitempty"`
	AddedMigrations   []int                                `json:"added_migrations,omitempty"`
	MigrationEffects  map[string]*ReleaseMigrationEffect   `json:"migration_effects,omitempty"`
	MigrationAnalysis map[string]*ReleaseMigrationAnalysis `json:"migration_analysis,omitempty"`
	BackupRequirement string                               `json:"backup_requirement,omitempty"`
	BackupPoint       *ReleaseBackupPoint                  `json:"backup_point,omitempty"`
	BackupProgress    *ReleaseBackupProgress               `json:"backup_progress,omitempty"`
	// BackupProgressInterrupted is the last attempt's gate when it did not finish.
	BackupProgressInterrupted *ReleaseBackupProgress     `json:"backup_progress_interrupted,omitempty"`
	RestoreComparison         *ReleaseRestoreComparison  `json:"restore_comparison,omitempty"`
	WritersFenced             bool                       `json:"writers_fenced,omitempty"`
	Rollback                  string                     `json:"rollback,omitempty"`
	Outcome                   string                     `json:"outcome,omitempty"`
	BlockedReason             *string                    `json:"blocked_reason,omitempty"`
	Environment               *ReleaseEnvironment        `json:"environment,omitempty"`
	Timings                   map[string]float64         `json:"timings,omitempty"`
	BuildPreparation          *ReleaseBuildPreparation   `json:"build_preparation,omitempty"`
	DeploymentImpact          *ReleaseDeploymentImpact   `json:"deployment_impact,omitempty"`
	BackupDecision            *ReleaseBackupDecision     `json:"backup_decision,omitempty"`
	PerformanceSummary        *ReleasePerformanceSummary `json:"performance_summary,omitempty"`
	LockContention            *ReleaseLockContention     `json:"lock_contention,omitempty"`
	RestartedServices         []string                   `json:"restarted_services,omitempty"`
	KeptServices              []string                   `json:"kept_services,omitempty"`
	FenceWaitedSeconds        *float64                   `json:"fence_waited_seconds,omitempty"`
	DurationSeconds           *float64                   `json:"duration_seconds,omitempty"`
	CIDetail                  string                     `json:"ci_detail,omitempty"`
	PullRequest               *ReleasePullRequest        `json:"pull_request,omitempty"`
	MigrationVersion          *int64                     `json:"migration_version,omitempty"`
	CIWorkflow                *ReleaseCIWorkflow         `json:"ci_workflow,omitempty"`
	RetryAction               *ReleaseRetryAction        `json:"retry_action,omitempty"`
	Retry                     *ReleaseRetry              `json:"retry,omitempty"`
	Events                    []ReleaseEvent             `json:"events,omitempty"`
}

type ReleaseBuildPreparation struct {
	Reused        bool               `json:"reused"`
	StagesSeconds map[string]float64 `json:"stages_seconds"`
	// WebBuildCache is WARM, COLD or RESET (a warm build failed and was redone cold).
	WebBuildCache *string `json:"web_build_cache,omitempty"`
	// StageMode is PARALLEL, or SERIAL when the host was short of memory.
	StageMode         string            `json:"stage_mode,omitempty"`
	AvailableMemoryMB *int              `json:"available_memory_mb,omitempty"`
	ReusedArtifacts   map[string]string `json:"reused_artifacts,omitempty"`
}

// ReleaseBackupPhase is one finished phase of the backup gate.
type ReleaseBackupPhase struct {
	Phase   string  `json:"phase"`
	Seconds float64 `json:"seconds"`
}

// ReleaseBackupProgress is the backup gate's current phase and measured phase
// times (issue #465). It never carries an estimate of what remains.
type ReleaseBackupProgress struct {
	StartedAt      string               `json:"started_at"`
	Phase          *string              `json:"phase"`
	PhaseStartedAt *string              `json:"phase_started_at"`
	Completed      []ReleaseBackupPhase `json:"completed"`
	FinishedAt     string               `json:"finished_at,omitempty"`
}

type ReleaseRunning struct {
	SHA              string  `json:"sha"`
	ReleaseID        string  `json:"release_id"`
	Verified         bool    `json:"verified"`
	MigrationVersion *int64  `json:"migration_version"`
	DeployedAt       *string `json:"deployed_at"`
}

type ReleaseRecovery struct {
	PITR               string `json:"pitr"`
	WALRateBytesPerDay *int64 `json:"wal_rate_bytes_per_day"`
	Archive            *struct {
		ArchiveMode   string  `json:"archive_mode"`
		ArchivedCount int64   `json:"archived_count"`
		FailedCount   int64   `json:"failed_count"`
		LastFailedAt  *string `json:"last_failed_at"`
	} `json:"archive,omitempty"`
	GovernedPoint *struct {
		SnapshotID           string `json:"snapshot_id"`
		Scope                string `json:"scope"`
		CapturedAt           string `json:"captured_at"`
		VerifiedAt           string `json:"verified_at"`
		ExcludedDependencies int    `json:"excluded_dependencies"`
	} `json:"governed_point,omitempty"`
}

// ReleaseBackupDestination reports one backup repository the agent writes to.
type ReleaseBackupDestination struct {
	Name        string  `json:"name"`
	Kind        string  `json:"kind"`
	Role        string  `json:"role"`
	Available   bool    `json:"available"`
	Reason      *string `json:"reason"`
	Points      int     `json:"points"`
	LatestPoint *struct {
		SnapshotID       string  `json:"snapshot_id"`
		Kind             string  `json:"kind"`
		CapturedAt       string  `json:"captured_at"`
		VerifiedAt       string  `json:"verified_at"`
		Bytes            int64   `json:"bytes"`
		RestoreRehearsal *string `json:"restore_rehearsal"`
	} `json:"latest_point,omitempty"`
	LastIntegrityCheckAt  *string  `json:"last_integrity_check_at,omitempty"`
	RepositoryBytes       *int64   `json:"repository_bytes,omitempty"`
	FreeBytes             *int64   `json:"free_bytes,omitempty"`
	MaxRepositoryBytes    *int64   `json:"max_repository_bytes,omitempty"`
	MinFreeBytes          *int64   `json:"min_free_bytes,omitempty"`
	KeepLast              *int     `json:"keep_last,omitempty"`
	KeepDaily             *int     `json:"keep_daily,omitempty"`
	KeepWeekly            *int     `json:"keep_weekly,omitempty"`
	ProtectsAgainst       []string `json:"protects_against,omitempty"`
	DoesNotProtectAgainst []string `json:"does_not_protect_against,omitempty"`
	// Location is where the destination physically writes, as macOS reports it.
	Location *ReleaseBackupLocation `json:"location,omitempty"`
}

// ReleaseBackupLocation names the volume a destination writes to. Storage is
// INTERNAL or EXTERNAL only when diskutil says so, otherwise UNKNOWN.
type ReleaseBackupLocation struct {
	Path               *string `json:"path"`
	Mounted            bool    `json:"mounted"`
	Storage            string  `json:"storage"`
	MountPoint         *string `json:"mount_point,omitempty"`
	VolumeName         *string `json:"volume_name,omitempty"`
	VolumeUUID         *string `json:"volume_uuid,omitempty"`
	Filesystem         *string `json:"filesystem,omitempty"`
	Bus                *string `json:"bus,omitempty"`
	FreeBytes          *int64  `json:"free_bytes,omitempty"`
	CapacityBytes      *int64  `json:"capacity_bytes,omitempty"`
	ExpectedVolumeUUID *string `json:"expected_volume_uuid,omitempty"`
	IdentityVerified   *bool   `json:"identity_verified,omitempty"`
}

// ReleaseBackupCopyStatus says why verified points are or are not on a copy
// destination and what happens next; State is COMPLETED, WAITING_FOR_DESTINATION,
// WAITING_FOR_IDLE, DUE or RETRY_SCHEDULED.
type ReleaseBackupCopyStatus struct {
	State               string  `json:"state"`
	Detail              string  `json:"detail"`
	PendingPoints       int     `json:"pending_points"`
	PendingLogicalBytes int64   `json:"pending_logical_bytes"`
	PendingSince        *string `json:"pending_since"`
	NewestCopiedPoint   *string `json:"newest_copied_point"`
	NewestPointCopied   bool    `json:"newest_point_copied"`
	Failures            *int    `json:"failures,omitempty"`
	Error               *string `json:"error,omitempty"`
	FailedAt            *string `json:"failed_at,omitempty"`
	NextAttemptAt       *string `json:"next_attempt_at,omitempty"`
	LastAttemptAt       *string `json:"last_attempt_at,omitempty"`
	LastSuccessAt       *string `json:"last_success_at,omitempty"`
}

// ReleaseBackupPhysicalPoint summarizes one standby physical point: State is
// VERIFIED, FAILED or a stage name while it runs.
type ReleaseBackupPhysicalPoint struct {
	PointID    string  `json:"point_id"`
	State      string  `json:"state"`
	Reason     *string `json:"reason,omitempty"`
	StartedAt  *string `json:"started_at,omitempty"`
	FinishedAt *string `json:"finished_at,omitempty"`
	StopLSN    *string `json:"stop_lsn,omitempty"`
	Amcheck    *string `json:"amcheck,omitempty"`
}

// ReleaseBackupPhysical is the standby physical-point mechanism: its mode (OFF,
// STANDBY or GATE), the standby's health, the newest verified point, the newest
// point of the operating cluster that passed an isolated restore, and whether a
// release may use a physical point now.
type ReleaseBackupPhysical struct {
	Mode    string `json:"mode"`
	Standby struct {
		State            string   `json:"state"`
		LagBytes         *int64   `json:"lag_bytes,omitempty"`
		ReplayAgeSeconds *float64 `json:"replay_age_seconds,omitempty"`
		ObservedAt       *string  `json:"observed_at,omitempty"`
	} `json:"standby"`
	NewestVerified   *ReleaseBackupPhysicalPoint `json:"newest_verified"`
	LastAttempt      *ReleaseBackupPhysicalPoint `json:"last_attempt"`
	RealDataEvidence *ReleaseBackupPhysicalPoint `json:"real_data_evidence"`
	Gate             struct {
		Open   bool   `json:"open"`
		Reason string `json:"reason"`
	} `json:"gate"`
	Error *string `json:"error,omitempty"`
}

// ReleaseBackups is the agent's latest view of its backup storage.
type ReleaseBackups struct {
	ObservedAt   string                             `json:"observed_at"`
	Activity     string                             `json:"activity"`
	Message      string                             `json:"message"`
	Destinations []ReleaseBackupDestination         `json:"destinations"`
	Copies       map[string]string                  `json:"copies,omitempty"`
	CopyStatus   map[string]ReleaseBackupCopyStatus `json:"copy_status,omitempty"`
	Physical     *ReleaseBackupPhysical             `json:"physical,omitempty"`
}

type ReleaseQueue struct {
	Target           *ReleaseRecord `json:"target"`
	BlockedOn        *ReleaseRecord `json:"blocked_on"`
	Pending          int            `json:"pending"`
	OldestDetectedAt string         `json:"oldest_detected_at,omitempty"`
	LastFailure      *ReleaseRecord `json:"last_failure"`
}

type ReleaseAgentStatus struct {
	DeploymentPauseSupported bool   `json:"deployment_pause_supported,omitempty"`
	Activity                 string `json:"activity,omitempty"`
	TargetSHA                string `json:"target_sha,omitempty"`
	BlockedOnSHA             string `json:"blocked_on_sha,omitempty"`
	LastCycleAt              string `json:"last_cycle_at"`
	Remote                   string `json:"remote"`
	Message                  string `json:"message"`
	Health                   string `json:"health"`
}

type releaseState struct {
	Operations          map[string]ReleaseOperationDefinition `json:"operations"`
	OperationProgress   map[string]ReleaseOperationProgress   `json:"operation_progress"`
	OperationActivation map[string]json.RawMessage            `json:"operation_activation"`

	UpdatedAt  string             `json:"updated_at"`
	Running    *ReleaseRunning    `json:"running"`
	Previous   *ReleaseRunning    `json:"previous"`
	Releases   []ReleaseRecord    `json:"releases"`
	Agent      ReleaseAgentStatus `json:"agent"`
	Recovery   ReleaseRecovery    `json:"recovery"`
	Backups    *ReleaseBackups    `json:"backups"`
	BuildCache *ReleaseBuildCache `json:"build_cache"`
}

// ReleaseView is the Admin projection of release state plus the serving build.
type ReleaseView struct {
	DeploymentPause  *deploymentPause        `json:"deployment_pause,omitempty"`
	ActiveOperations []ReleaseOperation      `json:"active_operations,omitempty"`
	OperationWorker  *ReleaseOperationWorker `json:"operation_worker,omitempty"`
	// activated holds operations whose release has deployed; they await the worker.
	activated map[string]bool

	Installed             bool                          `json:"installed"`
	Message               string                        `json:"message,omitempty"`
	UpdatedAt             string                        `json:"updated_at,omitempty"`
	ServingCommit         string                        `json:"serving_commit"`
	ServingMatches        bool                          `json:"serving_matches"`
	Running               *ReleaseRunning               `json:"running"`
	Previous              *ReleaseRunning               `json:"previous"`
	Queue                 *ReleaseQueue                 `json:"queue,omitempty"`
	LatestMerged          *ReleaseRecord                `json:"latest_merged"`
	Releases              []ReleaseRecord               `json:"releases"`
	Pagination            *Pagination                   `json:"pagination,omitempty"`
	Agent                 ReleaseAgentStatus            `json:"agent"`
	Recovery              ReleaseRecovery               `json:"recovery"`
	Backups               *ReleaseBackups               `json:"backups"`
	BuildCache            *ReleaseBuildCache            `json:"build_cache"`
	PerformanceComparison *ReleasePerformanceComparison `json:"performance_comparison,omitempty"`
}

func readReleaseState(root string) ([]byte, os.FileInfo, bool) {
	path := filepath.Join(root, releaseStatePath)
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o077 != 0 || info.Size() > releaseStateLimit {
		return nil, nil, false
	}
	file, err := os.Open(path)
	if err != nil {
		return nil, nil, false
	}
	defer file.Close()
	if opened, statErr := file.Stat(); statErr != nil || !os.SameFile(info, opened) {
		return nil, nil, false
	}
	body, err := io.ReadAll(io.LimitReader(file, releaseStateLimit))
	return body, info, err == nil
}

func projectReleases(body []byte, servingCommit string, now time.Time) ReleaseView {
	view := ReleaseView{ServingCommit: servingCommit, Releases: []ReleaseRecord{}}
	var state releaseState
	if body == nil {
		view.Message = "The release agent is not installed for this API. Releases are not automated yet."
		return view
	}
	if json.Unmarshal(body, &state) != nil {
		view.Message = "The recorded release state could not be read."
		return view
	}
	view.Installed = state.Running != nil
	view.UpdatedAt, view.Running, view.Previous = state.UpdatedAt, state.Running, state.Previous
	view.Agent, view.Recovery, view.Backups = state.Agent, state.Recovery, state.Backups
	view.BuildCache = state.BuildCache
	view.ServingMatches = state.Running != nil && state.Running.SHA == servingCommit
	view.Agent.Health = "CURRENT"
	// The agent saves state at every step, so a long build still shows activity.
	if !recentRelease(now, state.Agent.LastCycleAt) && !recentRelease(now, state.UpdatedAt) {
		view.Agent.Health = "STALE"
	}

	view.ActiveOperations = state.projectOperations()
	view.activated = make(map[string]bool, len(state.OperationActivation))
	for id := range state.OperationActivation {
		view.activated[id] = true
	}
	compareReleaseRestores(state.Releases)
	view.PerformanceComparison = compareReleasePerformance(state.Releases)
	view.Queue = projectReleaseQueue(state.Releases, state.Running, state.Agent)
	view.projectHistory(state.Releases)
	return view
}

// projectHistory lists the newest releases first and remembers the latest merge.
func (view *ReleaseView) projectHistory(records []ReleaseRecord) {
	for index := len(records) - 1; index >= 0 && len(view.Releases) < releaseHistoryLimit; index-- {
		record := records[index]
		boundFindings(record.MigrationAnalysis)
		view.Releases = append(view.Releases, record)
		if view.LatestMerged == nil && record.Kind == "MERGE" {
			latest := record
			view.LatestMerged = &latest
		}
	}
}

func projectReleaseQueue(records []ReleaseRecord, running *ReleaseRunning, agent ReleaseAgentStatus) *ReleaseQueue {
	if running == nil {
		return nil
	}
	queue := &ReleaseQueue{}
	pending := true
	for index := len(records) - 1; index >= 0; index-- {
		record := &records[index]
		boundFindings(record.MigrationAnalysis)
		if record.SHA == running.SHA {
			pending = false
		}
		if pending && record.Kind == "MERGE" {
			queue.Pending++
			queue.OldestDetectedAt = record.DiscoveredAt
			if record.SHA == agent.TargetSHA {
				queue.Target = record
			}
			if record.SHA == agent.BlockedOnSHA {
				queue.BlockedOn = record
			}
		}
		if releaseFailed(record) && completedLater(record, queue.LastFailure) {
			queue.LastFailure = record
		}
	}
	return queue
}

func releaseFailed(record *ReleaseRecord) bool {
	return record.State == "FAILED" || record.State == "ROLLED_BACK" || record.State == "CI_FAILED"
}

func completedLater(record, previous *ReleaseRecord) bool {
	if previous == nil {
		return true
	}
	return releaseFailureTime(record) > releaseFailureTime(previous)
}

func releaseFailureTime(record *ReleaseRecord) string {
	if record.FinishedAt != "" {
		return record.FinishedAt
	}
	if record.CIWorkflow != nil {
		return record.CIWorkflow.CheckedAt
	}
	return record.DiscoveredAt
}

func recentReleaseAgentHeartbeat(root string, now time.Time) bool {
	info, err := os.Stat(filepath.Join(root, ".local/release-agent/agent.lock"))
	return err == nil && now.Sub(info.ModTime()) <= releaseAgentStaleAfter
}

// Use the agent's full retained history, ordered oldest first, before trimming
// or paginating it. A change in restore mode is the reason to compare; a change
// in what the backup covers is not.
func compareReleaseRestores(records []ReleaseRecord) {
	previousByScope := make(map[string]*ReleaseRestoreSample)
	for index := range records {
		record := &records[index]
		record.RestoreComparison = nil
		point := record.BackupPoint
		if point == nil {
			continue
		}
		comparison := &ReleaseRestoreComparison{Status: "CURRENT_UNAVAILABLE"}
		record.RestoreComparison = comparison
		current := releaseRestoreSample(record.SHA, point)
		if current == nil {
			continue
		}
		comparison.Status = "NO_COMPARABLE_BASELINE"
		comparison.Current = current
		if previous := previousByScope[point.Scope]; previous != nil {
			improvement := (1 - current.Seconds/previous.Seconds) * 100
			if !math.IsInf(improvement, 0) {
				comparison.Status = "COMPARABLE"
				comparison.Previous = previous
				comparison.ImprovementPercent = &improvement
			}
		}
		previousByScope[point.Scope] = current
	}
}

func collectReleasePerformanceSamples(records []ReleaseRecord) (baselineDur, recentDur, baselineBackup, recentBackup []float64) {
	for _, record := range records {
		if record.Kind != "MERGE" || record.State != "SUCCEEDED" || record.DurationSeconds == nil {
			continue
		}
		backupSec := record.Timings["BACKUP"]
		if record.DeploymentImpact != nil || record.PerformanceSummary != nil {
			recentDur = append(recentDur, *record.DurationSeconds)
			recentBackup = append(recentBackup, backupSec)
		} else {
			baselineDur = append(baselineDur, *record.DurationSeconds)
			baselineBackup = append(baselineBackup, backupSec)
		}
	}
	return baselineDur, recentDur, baselineBackup, recentBackup
}

func percentImprovement(baseline, recent *float64) *float64 {
	if baseline == nil || recent == nil || *baseline <= 0 {
		return nil
	}
	pct := (1 - *recent / *baseline) * 100
	return &pct
}

func compareReleasePerformance(records []ReleaseRecord) *ReleasePerformanceComparison {
	baselineDurations, recentDurations, baselineBackups, recentBackups := collectReleasePerformanceSamples(records)
	if len(baselineDurations) == 0 && len(recentDurations) == 0 {
		return nil
	}
	comp := &ReleasePerformanceComparison{
		BaselineSampleCount: len(baselineDurations),
		RecentSampleCount:   len(recentDurations),
	}
	if len(baselineDurations) > 0 {
		avg, bAvg := meanFloat64(baselineDurations), meanFloat64(baselineBackups)
		comp.BaselineAverageSeconds = &avg
		comp.BaselineBackupWaitAvgSec = &bAvg
	}
	if len(recentDurations) > 0 {
		avg, bAvg := meanFloat64(recentDurations), meanFloat64(recentBackups)
		comp.RecentAverageSeconds = &avg
		comp.RecentBackupWaitAvgSec = &bAvg
	}
	comp.DurationImprovementPct = percentImprovement(comp.BaselineAverageSeconds, comp.RecentAverageSeconds)
	comp.BackupWaitReductionPct = percentImprovement(comp.BaselineBackupWaitAvgSec, comp.RecentBackupWaitAvgSec)
	return comp
}

func meanFloat64(values []float64) float64 {
	var sum float64
	for _, value := range values {
		sum += value
	}
	return math.Round((sum/float64(len(values)))*10) / 10
}

func releaseRestoreSample(sha string, point *ReleaseBackupPoint) *ReleaseRestoreSample {
	rehearsal := point.RestoreRehearsal
	if rehearsal == nil || rehearsal.Status != "PASS" || rehearsal.DurationSeconds <= 0 ||
		point.Scope == "" || point.VerifiedAt == "" || point.Bytes <= 0 || sha == "" {
		return nil
	}
	return &ReleaseRestoreSample{
		SHA: sha, Bytes: point.Bytes, Seconds: rehearsal.DurationSeconds, Mode: rehearsal.Mode,
	}
}

// boundFindings keeps the first statements of each migration's analysis.
func boundFindings(analyses map[string]*ReleaseMigrationAnalysis) {
	for _, analysis := range analyses {
		if analysis != nil && len(analysis.Findings) > releaseFindingLimit {
			analysis.Findings = analysis.Findings[:releaseFindingLimit]
		}
	}
}

func recentRelease(now time.Time, at string) bool {
	parsed, err := time.Parse(time.RFC3339, at)
	return err == nil && now.Sub(parsed) <= releaseAgentStaleAfter
}

func (view *ReleaseView) paginateHistory(page int) {
	if page == 0 {
		return
	}
	pagination := externalPagination(len(view.Releases), page, releaseHistoryPageSize)
	first := (pagination.Page - 1) * pagination.PageSize
	last := min(first+pagination.PageSize, pagination.TotalItems)
	view.Releases = view.Releases[first:last]
	view.Pagination = &pagination
}

func (application *App) releaseView(page int) ReleaseView {
	body, _, _ := readReleaseState(application.config.RepoRoot)
	serving := ""
	if buildWorktreeState == "clean" {
		serving = buildCommitSHA
	}
	now := time.Now()
	view := projectReleases(body, serving, now)
	view.overlayDeploymentPause(application.config.RepoRoot)
	if view.Installed && view.Agent.Health == "STALE" && recentReleaseAgentHeartbeat(application.config.RepoRoot, now) {
		view.Agent.Health = "CURRENT"
	}
	view.paginateHistory(page)
	view.overlayOperationWorker(application.config.RepoRoot, now)
	// A request recorded since the agent's last cycle shows as pending at once.
	if pending := readBuildCacheRequest(application.config.RepoRoot); pending != nil && view.Installed {
		if view.BuildCache == nil {
			view.BuildCache = &ReleaseBuildCache{Entries: []BuildCacheEntry{}}
		}
		if view.BuildCache.Pending == nil {
			view.BuildCache.Pending = pending
		}
	}
	return view
}

func (application *App) releases(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	page, err := positiveQueryInteger(request, "page", 0)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	application.writeJSON(response, http.StatusOK, application.releaseView(page))
}

// releaseEvents pushes the release view whenever the agent rewrites its state,
// so Admin follows a deployment without polling. Checking the file's metadata
// here is a per-connection server check, not a background schedule.
func (application *App) releaseEvents(response http.ResponseWriter, request *http.Request) {
	page, err := positiveQueryInteger(request, "page", 0)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	header := response.Header()
	header.Set("Content-Type", "text/event-stream")
	header.Set("Cache-Control", "private, no-store")
	header.Set("X-Accel-Buffering", "no")
	response.WriteHeader(http.StatusOK)
	stream := releaseStream{
		measurementStream: measurementStream{response: response, controller: http.NewResponseController(response)},
		application:       application, page: page, size: -1,
	}
	if !stream.write("retry: 5000\n\n") {
		return
	}
	lifetime := time.NewTimer(releaseStreamLifetime)
	defer lifetime.Stop()
	for stream.tick() && stream.wait(request, lifetime.C) {
	}
}

// wait pauses one check interval with a per-wait timer (a response check, not
// a background schedule); false ends the stream.
func (stream *releaseStream) wait(request *http.Request, lifetime <-chan time.Time) bool {
	check := time.NewTimer(releaseStreamCheck)
	defer check.Stop()
	select {
	case <-check.C:
		return true
	case <-lifetime:
		return false
	case <-stream.application.shutdownChannel():
		return false
	case <-request.Context().Done():
		return false
	}
}

type releaseStream struct {
	measurementStream
	application *App
	page        int
	size        int64
	changed     time.Time
	quiet       time.Duration
	stale       bool
	pause       *deploymentPause
}

func equalDeploymentPause(first, second *deploymentPause) bool {
	if first == nil || second == nil {
		return first == second
	}
	return *first == *second
}

// tick sends the view when the state file changed, or a keep-alive when quiet.
func (stream *releaseStream) tick() bool {
	size, changed := int64(0), time.Time{}
	if _, info, _ := readReleaseState(stream.application.config.RepoRoot); info != nil {
		size, changed = info.Size(), info.ModTime()
	}
	now := time.Now()
	stale := !changed.IsZero() && now.Sub(changed) > releaseAgentStaleAfter &&
		!recentReleaseAgentHeartbeat(stream.application.config.RepoRoot, now)
	pause := readDeploymentPause(stream.application.config.RepoRoot)
	if size != stream.size || !changed.Equal(stream.changed) || stale != stream.stale || !equalDeploymentPause(pause, stream.pause) {
		stream.pause = pause
		stream.size, stream.changed, stream.quiet, stream.stale = size, changed, 0, stale
		data, _ := json.Marshal(stream.application.releaseView(stream.page))
		return stream.write("event: release\ndata: " + string(data) + "\n\n")
	}
	if stream.quiet += releaseStreamCheck; stream.quiet < storageMeasurementHeartbeat {
		return true
	}
	stream.quiet = 0
	return stream.write(": keep-alive\n\n")
}
