package app

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"regexp"
	"time"
)

const (
	backupFullRecovery    = "FULL_RECOVERY"
	backupRecoverableOnly = "RECOVERABLE_ONLY"
	// Every original restored and verified; only owner-approved exclusions of missing
	// synthetic registrations are absent. Never reported as full recovery.
	backupGovernedScope = "GOVERNED_SCOPE"
	// Digest of an empty dependency list: a governed scope has no unexplained gap.
	backupNoUnavailableSHA256 = "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
)

var backupRequestID = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
var backupSnapshotID = regexp.MustCompile(`^[0-9a-f]{64}$`)

type BackupDrive struct {
	VolumeName     string `json:"volume_name,omitempty"`
	MountPoint     string `json:"mount_point,omitempty"`
	RepositoryPath string `json:"repository_path,omitempty"`
	VolumeUUID     string `json:"volume_uuid"`
	Filesystem     string `json:"filesystem"`
	Encrypted      bool   `json:"filesystem_encrypted"`
	Writable       bool   `json:"writable,omitempty"`
	FreeBytes      int64  `json:"free_bytes"`
	CapacityBytes  int64  `json:"capacity_bytes"`
	Bus            string `json:"bus,omitempty"`
	Storage        string `json:"storage,omitempty"`
	Enrolled       bool   `json:"enrolled,omitempty"`
}

// BackupPreflight says whether a backup can start now and what it would contain. The
// scope and digests are confirmed by the administrator and checked again by the worker.
type BackupPreflight struct {
	Scope                string         `json:"scope,omitempty"`
	KnownUnavailable     *int           `json:"known_unavailable_dependencies"`
	UnavailableSHA256    *string        `json:"unavailable_sha256"`
	GovernedSHA256       *string        `json:"governed_sha256"`
	ExcludedDependencies *int           `json:"excluded_dependencies"`
	State                string         `json:"state"`
	Message              string         `json:"message"`
	Destination          map[string]any `json:"destination,omitempty"`
	Drive                *BackupDrive   `json:"drive,omitempty"`
	DetectedDrives       []BackupDrive  `json:"detected_drives,omitempty"`
	ReferencedFiles      int64          `json:"referenced_files"`
	ReferencedBytes      int64          `json:"referenced_bytes"`
	CaptureBytes         int64          `json:"capture_bytes"`
	WorkingBytes         int64          `json:"working_bytes"`
}

func (preflight BackupPreflight) request(id string) backupRequest {
	input := backupRequest{RequestID: id, Confirmed: true, Scope: preflight.Scope}
	if preflight.UnavailableSHA256 != nil && input.Scope != backupFullRecovery {
		input.UnavailableSHA256 = *preflight.UnavailableSHA256
	}
	if preflight.GovernedSHA256 != nil && input.Scope == backupGovernedScope {
		input.GovernedSHA256 = *preflight.GovernedSHA256
	}
	return input
}

// BackupPreflight runs the worker's own checks: destination, files, scope and disk space.
func (runner *CommandSyncRunner) BackupPreflight(ctx context.Context) (BackupPreflight, error) {
	var preflight BackupPreflight
	if ready, err := runner.backupReady(ctx); err != nil || !ready {
		return BackupPreflight{State: "MIGRATION_PENDING", Message: "Backups start after the pending database migration."}, err
	}
	result, err := runner.backupCommand(ctx, "preview")
	if err != nil {
		return preflight, err
	}
	encoded, err := json.Marshal(result)
	if err != nil {
		return preflight, err
	}
	return preflight, json.Unmarshal(encoded, &preflight)
}

func hideBackupDiagnostics(run *SyncRun) {
	if run.Type != SyncManualBackup {
		return
	}
	run.LogPath = nil
	delete(run.Summary, "errors")
	delete(run.Summary, "capture_evidence")
	if run.Status == string(SyncRunFailed) && run.ErrorMessage != nil {
		message := "This backup attempt did not finish. See Backup & Recovery for the cause."
		run.ErrorMessage = &message
	}
}

func verificationTimes(verifiedAt, capturedAt string) (time.Time, time.Time, error) {
	verified, err := time.Parse(time.RFC3339Nano, verifiedAt)
	if err != nil {
		return time.Time{}, time.Time{}, err
	}
	captured, err := time.Parse(time.RFC3339Nano, capturedAt)
	if err != nil || captured.After(verified) {
		return time.Time{}, time.Time{}, errWorkControlConflict
	}
	return captured, verified, nil
}

type backupRequest struct {
	RequestID         string `json:"request_id"`
	Confirmed         bool   `json:"confirmed"`
	Scope             string `json:"scope"`
	UnavailableSHA256 string `json:"unavailable_sha256"`
	GovernedSHA256    string `json:"governed_sha256,omitempty"`
}

func decodeBackupRequest(response http.ResponseWriter, request *http.Request) (backupRequest, error) {
	var input backupRequest
	decoder := json.NewDecoder(http.MaxBytesReader(response, request.Body, 4096))
	decoder.DisallowUnknownFields()
	var trailing any
	if decoder.Decode(&input) != nil || decoder.Decode(&trailing) != io.EOF ||
		!input.Confirmed || !backupRequestID.MatchString(input.RequestID) ||
		!validBackupScope(input.Scope, input.UnavailableSHA256, input.GovernedSHA256) {
		return backupRequest{}, errWorkControlConflict
	}
	return input, nil
}

func validBackupScope(scope, digest, governed string) bool {
	switch scope {
	case backupFullRecovery:
		return digest == "" && governed == ""
	case backupRecoverableOnly:
		return backupSnapshotID.MatchString(digest) && governed == ""
	case backupGovernedScope:
		return digest == backupNoUnavailableSHA256 && backupSnapshotID.MatchString(governed)
	default:
		return false
	}
}

type backupVerification struct {
	Scope                   string `json:"scope"`
	Status                  string `json:"status"`
	Verified                bool   `json:"verified"`
	SnapshotID              string `json:"snapshot_id"`
	VerifiedAt              string `json:"verified_at"`
	CapturedAt              string `json:"captured_at"`
	UnavailableSHA256       string `json:"unavailable_sha256"`
	GovernedSHA256          string `json:"governed_sha256,omitempty"`
	UnavailableDependencies *int   `json:"unavailable_dependencies"`
	ExcludedDependencies    *int   `json:"excluded_dependencies,omitempty"`
	FullRecovery            *bool  `json:"full_recovery"`
	Restore                 struct {
		Status                  string          `json:"status"`
		Isolated                bool            `json:"database_isolated"`
		FullRecovery            *bool           `json:"full_recovery"`
		UnavailableDependencies *int            `json:"unavailable_dependencies"`
		ExcludedDependencies    *int            `json:"excluded_dependencies,omitempty"`
		GovernedSHA256          string          `json:"governed_sha256,omitempty"`
		Globals                 json.RawMessage `json:"global_role_restore"`
	} `json:"full_operating_restore_drill"`
}

// Inspect JSON only; backup success requires completed verification, not an exit code.
func validBackupSummary(payload []byte, scope, digest, governed string) bool {
	var summary backupVerification
	decoder := json.NewDecoder(bytes.NewReader(payload))
	if decoder.Decode(&summary) != nil || summary.Scope != scope || summary.UnavailableSHA256 != digest ||
		summary.GovernedSHA256 != governed || !validBackupScope(scope, digest, governed) ||
		!summary.Verified || !backupSnapshotID.MatchString(summary.SnapshotID) {
		return false
	}
	_, _, err := verificationTimes(summary.VerifiedAt, summary.CapturedAt)
	return err == nil && summary.validRestore()
}

func (summary backupVerification) validRestore() bool {
	restore := summary.Restore
	if !summary.hasMatchingDrill() {
		return false
	}
	switch summary.Scope {
	case backupRecoverableOnly:
		return summary.Status == "VERIFIED_RECOVERABLE" && restore.Status == "PASS_RECOVERABLE" &&
			!*summary.FullRecovery && *summary.UnavailableDependencies >= 0
	case backupGovernedScope:
		return summary.validGovernedRestore()
	}
	return summary.validFullRestore()
}

func (summary backupVerification) validFullRestore() bool {
	restore := summary.Restore
	return summary.Status == "VERIFIED" && restore.Status == "PASS" &&
		*summary.FullRecovery && *summary.UnavailableDependencies == 0 &&
		summary.GovernedSHA256 == "" && validGlobalRestore(restore.Globals)
}

// A governed scope is restored as strictly as full recovery (globals, ownership, every
// original), with the same approved exclusions on both sides, and never claims full recovery.
func (summary backupVerification) validGovernedRestore() bool {
	restore := summary.Restore
	return summary.Status == "VERIFIED_GOVERNED_SCOPE" && restore.Status == "PASS_GOVERNED_SCOPE" &&
		!*summary.FullRecovery && *summary.UnavailableDependencies == 0 &&
		summary.ExcludedDependencies != nil && restore.ExcludedDependencies != nil &&
		*summary.ExcludedDependencies > 0 && *summary.ExcludedDependencies == *restore.ExcludedDependencies &&
		restore.GovernedSHA256 == summary.GovernedSHA256 && validGlobalRestore(restore.Globals)
}

func (summary backupVerification) hasMatchingDrill() bool {
	restore := summary.Restore
	return restore.Isolated && restore.FullRecovery != nil && summary.FullRecovery != nil &&
		restore.UnavailableDependencies != nil && summary.UnavailableDependencies != nil &&
		*restore.FullRecovery == *summary.FullRecovery &&
		*restore.UnavailableDependencies == *summary.UnavailableDependencies
}

func validGlobalRestore(payload []byte) bool {
	var proof struct {
		Status            string `json:"status"`
		Network           string `json:"network"`
		GlobalsApplied    bool   `json:"globals_applied"`
		OwnershipRestored bool   `json:"original_ownership_restored"`
	}
	// Docker Desktop cannot share a socket folder, so on macOS the restore container has no
	// "none" network: its port is published on loopback only.
	if json.Unmarshal(payload, &proof) != nil {
		return false
	}
	isolated := proof.Network == "none" || proof.Network == "127.0.0.1"
	return proof.Status == "PASS" && isolated &&
		proof.GlobalsApplied && proof.OwnershipRestored
}
