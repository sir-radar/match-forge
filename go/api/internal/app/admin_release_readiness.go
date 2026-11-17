package app

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"time"
)

// ReleaseReadiness shows a recorded preflight observation, never permission to operate.
type ReleaseReadiness struct {
	Decision   string    `json:"decision"`
	Risk       string    `json:"risk"`
	ObservedAt time.Time `json:"observed_at"`
	Reason     string    `json:"reason"`
	PITR       string    `json:"pitr"`
}

var releaseCommit = regexp.MustCompile("^[0-9a-f]{40}$")

func readReleaseReadiness(root, runningCommit string, now time.Time) *ReleaseReadiness {
	path := filepath.Join(root, ".local", "release-readiness.json")
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o077 != 0 || info.Size() > 1<<20 {
		return nil
	}
	file, err := os.Open(path)
	if err != nil {
		return nil
	}
	defer file.Close()
	if opened, statErr := file.Stat(); statErr != nil || !os.SameFile(info, opened) {
		return nil
	}
	body, err := io.ReadAll(io.LimitReader(file, 1<<20))
	if err != nil {
		return nil
	}
	return projectReleaseReadiness(body, runningCommit, now)
}

type recordedRelease struct {
	Decision       string    `json:"decision"`
	ObservedAt     time.Time `json:"observed_at"`
	PITR           string    `json:"pitr"`
	Reasons        []string  `json:"reasons"`
	Classification struct {
		Risk     string `json:"risk"`
		Deployed string `json:"deployed_sha"`
	} `json:"classification"`
}

func (r recordedRelease) valid(now time.Time) bool {
	decisions := []string{"READY_NO_NEW_BACKUP", "READY_WITH_WARNINGS",
		"VERIFIED_PRECHANGE_BACKUP_REQUIRED", "OWNER_APPROVAL_REQUIRED", "BLOCKED"}
	return slices.Contains(decisions, r.Decision) &&
		!r.ObservedAt.IsZero() && !r.ObservedAt.After(now) &&
		len(r.Reasons) == 1 && r.Reasons[0] != "" && len(r.Reasons[0]) <= 180
}

func projectReleaseReadiness(body []byte, runningCommit string, now time.Time) *ReleaseReadiness {
	var record recordedRelease
	if json.Unmarshal(body, &record) != nil || !record.valid(now) {
		return nil
	}
	result := ReleaseReadiness{
		Decision: record.Decision, ObservedAt: record.ObservedAt, Reason: record.Reasons[0],
		Risk: "UNKNOWN", PITR: "UNVERIFIED",
	}
	if risk := record.Classification.Risk; slices.Contains([]string{"LOW", "MODERATE", "HIGH"}, risk) {
		result.Risk = risk
	}
	if record.PITR == "DISABLED" {
		result.PITR = "DISABLED"
	}
	if result.Decision != "BLOCKED" &&
		(!releaseCommit.MatchString(runningCommit) || record.Classification.Deployed != runningCommit || result.Risk == "UNKNOWN") {
		result.Decision = "BLOCKED"
		result.Reason = "Recorded preflight does not match the running build. Run preflight again."
	}
	return &result
}
