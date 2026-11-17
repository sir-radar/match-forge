package app

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func TestReleaseReadinessProjectsRecordedAssessment(t *testing.T) {
	now := time.Date(2026, 11, 17, 0, 0, 0, 0, time.UTC)
	sha := strings.Repeat("a", 40)
	report, err := json.Marshal(map[string]any{
		"decision": "READY_WITH_WARNINGS", "observed_at": now,
		"reasons": []string{"The enrolled backup drive is disconnected."}, "pitr": "DISABLED",
		"classification": map[string]string{"risk": "LOW", "deployed_sha": sha},
		"database":       map[string]string{"path": "/private/internal-db"},
	})
	if err != nil {
		t.Fatal(err)
	}
	view := projectReleaseReadiness(report, sha, now)
	if view == nil || view.Decision != "READY_WITH_WARNINGS" || view.PITR != "DISABLED" {
		t.Fatalf("invalid projected assessment: %+v", view)
	}
	data, err := json.Marshal(view)
	if err != nil || strings.Contains(string(data), "/private") || strings.Contains(string(data), sha) {
		t.Fatalf("private metadata reached Admin: %s", data)
	}
	mismatch := projectReleaseReadiness(report, strings.Repeat("b", 40), now)
	if mismatch == nil || mismatch.Decision != "BLOCKED" {
		t.Fatalf("assessment for another deployment was accepted: %+v", mismatch)
	}
	if projectReleaseReadiness(report, sha, now.Add(-time.Second)) != nil {
		t.Fatal("future assessment accepted")
	}
}
