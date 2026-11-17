package app

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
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

func projectReleaseReadiness(body []byte, runningCommit string, now time.Time) *ReleaseReadiness {
	var record struct {
		ReleaseReadiness
		Reasons        []string `json:"reasons"`
		Classification struct {
			Risk     string `json:"risk"`
			Deployed string `json:"deployed_sha"`
		} `json:"classification"`
	}
	if json.Unmarshal(body, &record) != nil || record.ObservedAt.IsZero() ||
		record.ObservedAt.After(now) || len(record.Reasons) != 1 || record.Reasons[0] == "" || len(record.Reasons[0]) > 180 {
		return nil
	}
	result := record.ReleaseReadiness
	switch result.Decision {
	case "READY_NO_NEW_BACKUP", "READY_WITH_WARNINGS",
		"VERIFIED_PRECHANGE_BACKUP_REQUIRED", "OWNER_APPROVAL_REQUIRED", "BLOCKED":
	default:
		return nil
	}
	switch risk := record.Classification.Risk; risk {
	case "LOW", "MODERATE", "HIGH":
		result.Risk = risk
	default:
		result.Risk = "UNKNOWN"
	}
	result.Reason = record.Reasons[0]
	if result.PITR != "DISABLED" {
		result.PITR = "UNVERIFIED"
	}
	if result.Decision != "BLOCKED" &&
		(!releaseCommit.MatchString(runningCommit) || record.Classification.Deployed != runningCommit) {
		result.Decision = "BLOCKED"
		result.Reason = "Recorded preflight does not match the running build. Run preflight again."
	}
	return &result
}
