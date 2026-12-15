package app

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

const releaseTestState = `{
  "updated_at": "2026-11-17T10:00:00Z",
  "running": {"sha": "%[1]s", "release_id": "r1", "verified": true, "migration_version": 202611190400, "deployed_at": "2026-11-17T09:59:00Z"},
  "previous": null,
  "agent": {"last_cycle_at": "%[2]s", "remote": "AVAILABLE", "message": ""},
  "recovery": {"pitr": "DISABLED", "wal_rate_bytes_per_day": 3790000000,
    "governed_point": {"snapshot_id": "abc", "scope": "GOVERNED_SCOPE", "captured_at": "2026-11-12T19:18:53Z", "verified_at": "2026-11-12T20:23:16Z", "excluded_dependencies": 159}},
  "backups": {"observed_at": "2026-11-17T10:00:30Z", "activity": "IDLE", "message": "",
    "destinations": [
      {"name": "internal-ssd", "kind": "LOCAL_REPOSITORY", "role": "PRIMARY", "available": true, "reason": null, "points": 2,
       "latest_point": {"snapshot_id": "def", "kind": "SCHEDULED", "captured_at": "2026-11-17T09:00:00Z", "verified_at": "2026-11-17T09:10:00Z", "bytes": 1000, "restore_rehearsal": "PASS"},
       "repository_bytes": 5000, "free_bytes": 90000, "max_repository_bytes": 60000, "min_free_bytes": 40000, "keep_last": 7, "keep_daily": 14, "keep_weekly": 8,
       "protects_against": ["DATABASE_CORRUPTION", "OPERATIONAL_MISTAKE"], "does_not_protect_against": ["DISK_FAILURE", "DEVICE_LOSS"]},
      {"name": "ntc", "kind": "ENROLLED_DRIVE", "role": "COPY", "available": false, "reason": "ntc: DISCONNECTED", "points": 0,
       "location": {"path": "/Volumes/NTC/MatchForgeBackup", "mounted": false, "storage": "UNKNOWN", "expected_volume_uuid": "988F", "identity_verified": false}}],
    "copies": {"ntc": "WAITING_FOR_DESTINATION"},
    "copy_status": {"ntc": {"state": "WAITING_FOR_DESTINATION", "detail": "2 verified point(s) exist only on the primary repository.",
      "pending_points": 2, "pending_logical_bytes": 2000, "pending_since": "2026-11-17T08:00:00Z", "newest_copied_point": null,
      "newest_point_copied": false, "failures": 1, "error": "ntc: Restic exited 1: Fatal: no space left on device"}},
    "physical": {"mode": "GATE", "standby": {"state": "HEALTHY", "lag_bytes": 0, "replay_age_seconds": 0.4},
      "newest_verified": {"point_id": "p1", "state": "VERIFIED", "finished_at": "2026-11-17T09:00:00Z", "amcheck": "PASS"},
      "last_attempt": {"point_id": "p1", "state": "VERIFIED"}, "real_data_evidence": {"point_id": "p1", "state": "VERIFIED"},
      "gate": {"open": true, "reason": "Standby healthy; a physical point of this cluster passed restore."}}},
  "releases": [
    {"release_id": "base", "sha": "%[1]s", "kind": "BASELINE", "state": "SUCCEEDED", "step": "VERIFY", "gates": {"ci": "PASS"}},
    {"release_id": "r2", "sha": "%[3]s", "kind": "MERGE", "state": "BLOCKED", "step": "BACKUP",
     "gates": {"ci": "PASS", "backup": "BLOCKED", "migration": "PENDING", "service": "PENDING", "recovery": "PENDING"},
     "blocked_reason": "No independent backup destination is available.", "unknown_field": "ignored",
     "events": [{"at": "2026-11-17T10:00:00Z", "event": "BLOCKED", "detail": "No independent backup destination is available."}]}
  ]
}`

func writeReleaseState(t *testing.T, root, serving, lastCycle string) {
	t.Helper()
	dir := filepath.Join(root, ".local", "release-agent")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	body := strings.NewReplacer("%[1]s", serving, "%[2]s", lastCycle, "%[3]s", strings.Repeat("b", 40)).Replace(releaseTestState)
	if err := os.WriteFile(filepath.Join(dir, "state.json"), []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

func projectedTestReleases(t *testing.T, serving string) ([]byte, time.Time) {
	t.Helper()
	root := t.TempDir()
	writeReleaseState(t, root, serving, "2026-11-17T10:00:30Z")
	body, _, ok := readReleaseState(root)
	if !ok {
		t.Fatal("state not readable")
	}
	return body, time.Date(2026, 11, 17, 10, 1, 0, 0, time.UTC)
}

func TestReleaseProjectionReportsServingBuildAndHistory(t *testing.T) {
	serving := strings.Repeat("a", 40)
	body, now := projectedTestReleases(t, serving)
	view := projectReleases(body, serving, now)
	if !view.Installed || !view.ServingMatches || view.Agent.Health != "CURRENT" {
		t.Fatalf("view: %+v", view)
	}
	if len(view.Releases) != 2 || view.Releases[0].ReleaseID != "r2" || view.LatestMerged == nil || view.LatestMerged.State != "BLOCKED" {
		t.Fatalf("history newest first with latest merge: %+v", view.Releases)
	}
	if view.Recovery.GovernedPoint == nil || view.Recovery.GovernedPoint.ExcludedDependencies != 159 {
		t.Fatalf("recovery: %+v", view.Recovery)
	}
}

func TestReleaseProjectionReportsBackupStorage(t *testing.T) {
	serving := strings.Repeat("a", 40)
	body, now := projectedTestReleases(t, serving)
	backups := projectReleases(body, serving, now).Backups
	if backups == nil || len(backups.Destinations) != 2 || backups.Copies["ntc"] != "WAITING_FOR_DESTINATION" {
		t.Fatalf("backup storage not projected: %+v", backups)
	}
	primary, copyTarget := backups.Destinations[0], backups.Destinations[1]
	if !primary.Available || *primary.MaxRepositoryBytes != 60000 || copyTarget.Available || copyTarget.Role != "COPY" {
		t.Fatalf("backup destinations not projected: %+v", backups.Destinations)
	}
	location := copyTarget.Location
	if location == nil || location.Mounted || location.Storage != "UNKNOWN" || location.IdentityVerified == nil || *location.IdentityVerified {
		t.Fatalf("an unmounted drive must not look verified: %+v", location)
	}
	status := backups.CopyStatus["ntc"]
	if status.State != "WAITING_FOR_DESTINATION" || status.PendingPoints != 2 || status.NewestPointCopied || status.Error == nil || status.Failures == nil || *status.Failures != 1 {
		t.Fatalf("copy status not projected: %+v", status)
	}
}

func TestReleaseProjectionReportsPhysicalPoints(t *testing.T) {
	serving := strings.Repeat("a", 40)
	body, now := projectedTestReleases(t, serving)
	backups := projectReleases(body, serving, now).Backups
	if backups == nil {
		t.Fatal("backup storage not projected")
	}
	physical := backups.Physical
	if physical == nil || physical.Mode != "GATE" || physical.Standby.State != "HEALTHY" || !physical.Gate.Open ||
		physical.NewestVerified == nil || physical.NewestVerified.Amcheck == nil || *physical.NewestVerified.Amcheck != "PASS" {
		t.Fatalf("physical points not projected: %+v", physical)
	}
}

func TestReleaseProjectionFlagsMismatchedBuildAndStaleAgent(t *testing.T) {
	body, now := projectedTestReleases(t, strings.Repeat("a", 40))
	if stale := projectReleases(body, strings.Repeat("c", 40), now.Add(time.Hour)); stale.ServingMatches || stale.Agent.Health != "STALE" {
		t.Fatalf("stale: %+v", stale)
	}
}

func TestReleaseStateRejectsUnsafeFilesAndExplainsAbsence(t *testing.T) {
	root := t.TempDir()
	if view := projectReleases(nil, "", time.Now()); view.Installed || view.Message == "" {
		t.Fatalf("absent: %+v", view)
	}
	writeReleaseState(t, root, strings.Repeat("a", 40), "2026-11-17T10:00:00Z")
	path := filepath.Join(root, releaseStatePath)
	if err := os.Chmod(path, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, _, ok := readReleaseState(root); ok {
		t.Fatal("group-readable state accepted")
	}
	if view := projectReleases([]byte("{"), "", time.Now()); view.Installed || view.Message == "" {
		t.Fatalf("corrupt: %+v", view)
	}
}

func TestReleaseHistoryPages(t *testing.T) {
	state := releaseState{Releases: make([]ReleaseRecord, 51)}
	for i := range state.Releases {
		state.Releases[i] = ReleaseRecord{ReleaseID: fmt.Sprintf("r%d", i+1), Kind: "MERGE"}
	}
	body, err := json.Marshal(state)
	if err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct {
		page, wantPage, count, first int
	}{
		{0, 0, 50, 51},
		{1, 1, 20, 51},
		{2, 2, 20, 31},
		{3, 3, 10, 11},
		{99, 3, 10, 11},
	} {
		t.Run(fmt.Sprint(test.page), func(t *testing.T) {
			view := projectReleases(body, "", time.Time{})
			view.paginateHistory(test.page)
			wantRows := make([]ReleaseRecord, test.count)
			for i := range wantRows {
				wantRows[i] = state.Releases[test.first-1-i]
			}
			if !reflect.DeepEqual(view.Releases, wantRows) {
				t.Fatalf("unexpected history for page %d: %+v", test.page, view.Releases)
			}
			if view.LatestMerged == nil || view.LatestMerged.ReleaseID != "r51" {
				t.Fatalf("unexpected latest merge: %+v", view.LatestMerged)
			}
			var wantPage *Pagination
			if test.wantPage > 0 {
				wantPage = &Pagination{Page: test.wantPage, PageSize: 20, TotalItems: 50, TotalPages: 3}
			}
			if !reflect.DeepEqual(view.Pagination, wantPage) {
				t.Fatalf("pagination = %+v, want %+v", view.Pagination, wantPage)
			}
		})
	}
}

func TestRestoreComparisonUsesFullRetainedHistory(t *testing.T) {
	state := releaseState{Releases: make([]ReleaseRecord, 54)}
	for i := range state.Releases {
		id := fmt.Sprintf("r%d", i+1)
		state.Releases[i] = ReleaseRecord{ReleaseID: id, Kind: "MERGE", SHA: id}
	}
	setRestoreTestPoint(t, &state.Releases[1], "DATABASE_ONLY", "PASS", 100)
	setRestoreTestPoint(t, &state.Releases[7], "DATABASE_ONLY", "PASS", 80)
	setRestoreTestPoint(t, &state.Releases[38], "GOVERNED_SCOPE", "PASS", 120)
	setRestoreTestPoint(t, &state.Releases[39], "DATABASE_ONLY", "FAIL", 40)
	setRestoreTestPoint(t, &state.Releases[40], "DATABASE_ONLY", "PASS", 0)
	setRestoreTestPoint(t, &state.Releases[41], "DATABASE_ONLY", "PASS", 40)
	setRestoreTestPoint(t, &state.Releases[53], "DATABASE_ONLY", "PASS", 50)
	body, err := json.Marshal(state)
	if err != nil {
		t.Fatal(err)
	}
	for page := 1; page <= 3; page++ {
		view := projectReleases(body, "", time.Time{})
		view.paginateHistory(page)
		assertRestoreComparison(t, *view.LatestMerged, "r42", 50, 40, -25)
		switch page {
		case 1:
			assertRestoreComparison(t, view.Releases[12], "r8", 40, 80, 50)
			for _, index := range []int{13, 14} {
				if got := view.Releases[index].RestoreComparison.Status; got != "CURRENT_UNAVAILABLE" {
					t.Errorf("page %d index %d status = %q", page, index, got)
				}
			}
			if got := view.Releases[15].RestoreComparison.Status; got != "NO_COMPARABLE_BASELINE" {
				t.Errorf("different scope status = %q", got)
			}
		case 3:
			assertRestoreComparison(t, view.Releases[6], "r2", 80, 100, 20)
		}
	}
}

func setRestoreTestPoint(t *testing.T, record *ReleaseRecord, scope, status string, seconds int) {
	t.Helper()
	body := fmt.Sprintf(`{"scope":%q,"bytes":1000,"verified_at":"2026-11-17T10:00:00Z",
		"restore_rehearsal":{"status":%q,"duration_seconds":%d}}`, scope, status, seconds)
	if err := json.Unmarshal([]byte(body), &record.BackupPoint); err != nil {
		t.Fatal(err)
	}
}

func assertRestoreComparison(t *testing.T, record ReleaseRecord, sha string, current, previous, improvement float64) {
	t.Helper()
	got := record.RestoreComparison
	if got == nil || got.Status != "COMPARABLE" || got.Previous.SHA != sha ||
		got.Current.Seconds != current || got.Previous.Seconds != previous ||
		got.ImprovementPercent == nil || *got.ImprovementPercent < improvement-1e-9 ||
		*got.ImprovementPercent > improvement+1e-9 {
		t.Fatalf("restore comparison for %s: %+v", record.ReleaseID, got)
	}
}

func TestReleaseRoutesAreAdminOnlyAndStreamChanges(t *testing.T) {
	root, serving := t.TempDir(), strings.Repeat("a", 40)
	writeReleaseState(t, root, serving, time.Now().UTC().Format(time.RFC3339))
	application := NewWithSyncRunner(
		Config{AllowedOrigin: "http://127.0.0.1:3000", RepoRoot: root},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, unavailableProductStore{}, &storageStub{},
	)
	forbidden := httptest.NewRequest(http.MethodGet, "http://127.0.0.1:8080/v1/admin/releases", nil)
	forbidden.RemoteAddr = "127.0.0.1:12345"
	forbidden.Header.Set("Origin", "http://evil.invalid")
	recorder := httptest.NewRecorder()
	application.Handler().ServeHTTP(recorder, forbidden)
	if recorder.Code != http.StatusForbidden {
		t.Fatalf("foreign origin: %d", recorder.Code)
	}
	allowed := httptest.NewRequest(http.MethodGet, "http://127.0.0.1:8080/v1/admin/releases?page=1", nil)
	allowed.RemoteAddr = "127.0.0.1:12345"
	allowed.Header.Set("Origin", "http://127.0.0.1:3000")
	recorder = httptest.NewRecorder()
	application.Handler().ServeHTTP(recorder, allowed)
	var view ReleaseView
	if recorder.Code != http.StatusOK || json.Unmarshal(recorder.Body.Bytes(), &view) != nil || !view.Installed || view.Pagination == nil || view.Pagination.PageSize != 20 {
		t.Fatalf("releases: %d %s", recorder.Code, recorder.Body.String())
	}

	previousCheck := releaseStreamCheck
	releaseStreamCheck = 10 * time.Millisecond
	t.Cleanup(func() { releaseStreamCheck = previousCheck })
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	stream := httptest.NewRequest(http.MethodGet, "http://127.0.0.1:8080"+releaseStreamPath+"?page=2", nil).WithContext(ctx)
	recorder = httptest.NewRecorder()
	go func() {
		time.Sleep(60 * time.Millisecond)
		writeReleaseState(t, root, strings.Repeat("d", 40), time.Now().UTC().Format(time.RFC3339))
		later := time.Now().Add(time.Second)
		_ = os.Chtimes(filepath.Join(root, releaseStatePath), later, later)
	}()
	application.releaseEvents(recorder, stream)
	if recorder.Header().Get("Content-Type") != "text/event-stream" || strings.Count(recorder.Body.String(), `"pagination":{"page":1,"page_size":20,"total_items":2,"total_pages":1}`) != 2 {
		t.Fatalf("stream: %q", recorder.Body.String())
	}
}

const releaseObservabilityState = `{
  "updated_at": "2026-11-17T10:00:00Z",
  "running": {"sha": "%[1]s", "release_id": "r1", "verified": true},
  "agent": {"last_cycle_at": "2026-11-17T10:00:30Z"},
  "releases": [
    {"release_id": "r3", "sha": "%[1]s", "kind": "MERGE", "state": "BLOCKED_ENVIRONMENT", "step": "ASSESS",
     "gates": {"ci": "PASS"}, "blocked_reason": "Configuration needed before release: DATABASE_URL.",
     "environment": {"status": "BLOCKED", "checked_at": "2026-11-17T10:00:30Z", "scopes": ["build", "runtime"],
       "problems": [{"name": "DATABASE_URL", "scope": "runtime", "problem": "MISSING", "services": ["api"], "instruction": "Set DATABASE_URL."}],
       "build_variables": ["NEXT_PUBLIC_API_BASE_URL"], "build_fingerprint": "f00d", "retry": "Checked again every release cycle (about 60 s)."},
     "migration_effects": {"202611200300": {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Trigger guards."}},
     "migration_analysis": {"202611200300": {"detected_effect": "BEHAVIOR_CHANGE", "immediate_data_change": false, "runtime_behavior_change": true,
       "findings": [%[2]s]}},
     "timings": {"PREPARE": 312.4, "ASSESS": 2.1},
     "build_preparation": {"reused": true, "stages_seconds": {"next_build": 42, "artifact_checks": 0}, "web_build_cache": "WARM"},
     "backup_progress": {"started_at": "2026-11-17T10:01:00Z", "phase": "RESTORE_REHEARSAL", "phase_started_at": "2026-11-17T10:11:00Z",
       "completed": [{"phase": "DUMP_AND_UPLOAD", "seconds": 300.1}]},
     "backup_point": {"snapshot_id": "s", "bytes": 30341515266, "restore_rehearsal": {"status": "PASS", "duration_seconds": 400.5, "mode": "STAGED_PARALLEL", "jobs": 4, "fallback": null},
       "timings": {"dump_and_upload_seconds": 300.1, "stage_and_checksum_seconds": 250.2, "archive_list_seconds": 0.4, "restore_seconds": 400.5, "cleanup_seconds": 0, "retention_seconds": 9.2,
         "restore_plan": {"mode": "STAGED_PARALLEL", "jobs": 4, "reason": null, "archive_bytes": 30341515266, "free_bytes": 257000000000, "required_bytes": 121000000000}}},
     "duration_seconds": 1500.2}
  ]
}`

func TestReleaseProjectionReportsEnvironmentMigrationAnalysisAndTimings(t *testing.T) {
	serving := strings.Repeat("a", 40)
	finding := `{"line": 1, "effect": "BEHAVIOR_CHANGE", "timing": "RUNTIME", "statement": "CREATE TRIGGER", "reason": "Trigger."}`
	findings := strings.TrimSuffix(strings.Repeat(finding+",", releaseFindingLimit+5), ",")
	body := strings.NewReplacer("%[1]s", serving, "%[2]s", findings).Replace(releaseObservabilityState)
	view := projectReleases([]byte(body), serving, time.Date(2026, 11, 17, 10, 1, 0, 0, time.UTC))
	record := view.Releases[0]
	assertEnvironmentProjection(t, record)
	assertMigrationProjection(t, record)
	assertTimingProjection(t, record)
	encoded, _ := json.Marshal(view)
	if strings.Contains(string(encoded), "build_fingerprint") {
		t.Fatal("the build fingerprint is agent-internal and must not be projected")
	}
}

func assertEnvironmentProjection(t *testing.T, record ReleaseRecord) {
	t.Helper()
	if record.State != "BLOCKED_ENVIRONMENT" || record.Environment == nil || record.Environment.Problems[0].Name != "DATABASE_URL" {
		t.Fatalf("environment block not projected: %+v", record.Environment)
	}
}

func assertMigrationProjection(t *testing.T, record ReleaseRecord) {
	t.Helper()
	analysis := record.MigrationAnalysis["202611200300"]
	if analysis == nil || analysis.ImmediateDataChange || len(analysis.Findings) != releaseFindingLimit {
		t.Fatalf("migration analysis not projected or bounded: %+v", analysis)
	}
	if record.MigrationEffects["202611200300"].Effect != "BEHAVIOR_CHANGE" {
		t.Fatalf("declared effect not projected: %+v", record.MigrationEffects)
	}
}

func assertBuildPreparation(t *testing.T, preparation *ReleaseBuildPreparation) {
	t.Helper()
	if preparation == nil || !preparation.Reused || preparation.StagesSeconds["next_build"] != 42 ||
		preparation.WebBuildCache == nil || *preparation.WebBuildCache != "WARM" {
		t.Fatalf("build preparation not projected: %+v", preparation)
	}
}

func assertTimingProjection(t *testing.T, record ReleaseRecord) {
	t.Helper()
	if record.Timings["PREPARE"] != 312.4 || *record.DurationSeconds != 1500.2 {
		t.Fatalf("step timings not projected: %+v", record.Timings)
	}
	assertBuildPreparation(t, record.BuildPreparation)
	if progress := record.BackupProgress; progress == nil || progress.Phase == nil || *progress.Phase != "RESTORE_REHEARSAL" ||
		len(progress.Completed) != 1 || progress.Completed[0] != (ReleaseBackupPhase{Phase: "DUMP_AND_UPLOAD", Seconds: 300.1}) {
		t.Fatalf("backup progress not projected: %+v", record.BackupProgress)
	}
	assertBackupTimings(t, record.BackupPoint)
}

func assertBackupTimings(t *testing.T, point *ReleaseBackupPoint) {
	t.Helper()
	want := &ReleaseBackupTimings{
		DumpAndUploadSeconds:    new(300.1),
		StageAndChecksumSeconds: new(250.2),
		ArchiveListSeconds:      new(0.4),
		RestoreSeconds:          new(400.5),
		CleanupSeconds:          new(0.0),
		RetentionSeconds:        new(9.2),
		RestorePlan: &ReleaseRestorePlan{
			Mode:          "STAGED_PARALLEL",
			Jobs:          4,
			ArchiveBytes:  30341515266,
			FreeBytes:     257000000000,
			RequiredBytes: 121000000000,
		},
	}
	if !reflect.DeepEqual(point.Timings, want) || point.RestoreRehearsal.Mode != "STAGED_PARALLEL" {
		t.Fatalf("backup timings not projected: %+v", point)
	}
}

func TestReleaseQueueReportsActualTargetAndFailureOutsideHistoryPage(t *testing.T) {
	running := &ReleaseRunning{SHA: "running"}
	records := []ReleaseRecord{
		{SHA: "old", Kind: "MERGE", State: "FAILED", FinishedAt: "2026-11-18T12:00:00Z"},
		{SHA: "running", Kind: "MERGE", State: "SUCCEEDED"},
		{SHA: "target", Kind: "MERGE", State: "BACKING_UP", DiscoveredAt: "2026-11-18T13:01:00Z"},
		{SHA: "blocker", Kind: "MERGE", State: "CI_PENDING", DiscoveredAt: "2026-11-18T13:02:00Z"},
		{SHA: "latest", Kind: "MERGE", State: "PENDING", DiscoveredAt: "2026-11-18T13:05:00Z"},
	}
	queue := projectReleaseQueue(records, running, ReleaseAgentStatus{TargetSHA: "target", BlockedOnSHA: "blocker"})
	if queue.Pending != 3 || queue.Target == nil || queue.Target.SHA != "target" ||
		queue.BlockedOn == nil || queue.BlockedOn.SHA != "blocker" || queue.LastFailure == nil ||
		queue.LastFailure.SHA != "old" || queue.OldestDetectedAt != records[2].DiscoveredAt {
		t.Fatalf("unexpected queue: %+v", queue)
	}
}

func TestReleaseAgentHeartbeatExpiresAfterInterruptedCycle(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, ".local", "release-agent")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "agent.lock")
	if err := os.WriteFile(path, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	heartbeat := time.Date(2026, time.November, 18, 14, 30, 0, 0, time.UTC)
	if err := os.Chtimes(path, heartbeat, heartbeat); err != nil {
		t.Fatal(err)
	}
	if !recentReleaseAgentHeartbeat(root, heartbeat.Add(time.Minute)) {
		t.Fatal("recent heartbeat was ignored")
	}
	if recentReleaseAgentHeartbeat(root, heartbeat.Add(time.Hour)) {
		t.Fatal("stale heartbeat was treated as active")
	}
}

func TestReleaseStreamWaitExitsOnAppShutdown(t *testing.T) {
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{})
	application.closeShutdown()
	stream := releaseStream{application: application}
	request := httptest.NewRequest(http.MethodGet, releaseStreamPath, nil)
	if stream.wait(request, make(chan time.Time)) {
		t.Fatal("release stream wait did not end on shutdown")
	}
}

func TestReleaseProjectionIncludesMotherPRExemption(t *testing.T) {
	serving := strings.Repeat("a", 40)
	raw := fmt.Sprintf(`{
  "updated_at": "2026-12-09T20:00:00Z",
  "running": {"sha": "%[1]s", "release_id": "r1", "verified": true, "migration_version": 20261207183414, "deployed_at": "2026-12-09T19:59:00Z"},
  "agent": {"last_cycle_at": "2026-12-09T20:00:00Z", "remote": "AVAILABLE", "message": ""},
  "recovery": {"pitr": "DISABLED"},
  "releases": [
    {
      "release_id": "r1",
      "sha": "%[1]s",
      "kind": "MERGE",
      "state": "SUCCEEDED",
      "step": "VERIFY",
      "gates": {"ci": "PASS", "backup": "PASS", "migration": "NOT_REQUIRED", "service": "PASS", "recovery": "PASS"},
      "mother_pr_exemption": {
        "applied": true,
        "pr_number": 1019,
        "head_ref": "integration/1018-soccerway-integrity-perf-coverage",
        "task_issue": 1018,
        "detection_signals": ["programme_registration", "mother_pr_label"],
        "manifests_inspected": 10,
        "ignored_none_manifests": 9,
        "skipped_operations": [{"id": "old-op", "handler": "verify-migration-ledger@1", "reason": "ALREADY_COMPLETED", "detail": "Preserved COMPLETED operation old-op.", "manifest": "infrastructure/release/operations/old.json"}],
        "deferred_operations": [{"id": "soccerway-remediation-drain-1018", "handler": "result-recovery-drain@1", "classification": "AUTOMATIC", "purpose": "Drain recovery", "manifest": "infrastructure/release/operations/drain.json"}],
        "evaluated_at": "2026-12-09T19:58:00Z"
      }
    }
  ]
}`, serving)
	view := projectReleases([]byte(raw), serving, time.Date(2026, 12, 9, 20, 0, 30, 0, time.UTC))
	if view.LatestMerged == nil || view.LatestMerged.MotherPRExemption == nil {
		t.Fatalf("expected mother_pr_exemption on latest merged release: %+v", view.LatestMerged)
	}
	exemption := view.LatestMerged.MotherPRExemption
	if !exemption.Applied || *exemption.PRNumber != 1019 || exemption.IgnoredNoneManifests != 9 ||
		len(exemption.SkippedOperations) != 1 || len(exemption.DeferredOperations) != 1 {
		t.Fatalf("unexpected mother_pr_exemption: %+v", exemption)
	}
}

func TestReleaseProjectionIncludesAccelerationAndBackupDecision(t *testing.T) {
	serving := strings.Repeat("b", 40)
	baseline := strings.Repeat("a", 40)
	raw := fmt.Sprintf(`{
  "updated_at": "2026-12-10T08:00:00Z",
  "running": {"sha": "%[1]s", "release_id": "r2", "verified": true},
  "agent": {"last_cycle_at": "2026-12-10T08:00:00Z", "remote": "AVAILABLE", "message": ""},
  "recovery": {"pitr": "DISABLED"},
  "releases": [
    {
      "release_id": "r1",
      "sha": "%[2]s",
      "kind": "MERGE",
      "state": "SUCCEEDED",
      "step": "VERIFY",
      "duration_seconds": 1200.0,
      "timings": {"PREPARE": 900.0, "BACKUP": 200.0},
      "gates": {"ci": "PASS", "backup": "PASS", "migration": "NOT_REQUIRED", "service": "PASS", "recovery": "PENDING"}
    },
    {
      "release_id": "r2",
      "sha": "%[1]s",
      "kind": "MERGE",
      "state": "SUCCEEDED",
      "step": "VERIFY",
      "duration_seconds": 120.0,
      "timings": {"PREPARE": 80.0, "BACKUP": 0.0, "DEPLOY": 10.0},
      "gates": {"ci": "PASS", "backup": "PASS", "migration": "PASS", "service": "PASS", "recovery": "PENDING"},
      "deployment_impact": {
        "docs_only": false,
        "affected_components": ["python_code"],
        "unaffected_components": ["go", "web"],
        "reusable_artifacts": ["go_bins", "web_build"],
        "services_to_restart": ["api"],
        "fallback_full_build": false
      },
      "backup_decision": {
        "risk_level": "LOW",
        "backup_requirement": "ROUTINE_PROTECTION",
        "method": "ROUTINE_PROTECTION_VERIFIED",
        "reason": "Routine recovery protection is fresh.",
        "reused_snapshot_id": "cccccccccccccccc",
        "escalated": false
      },
      "performance_summary": {
        "queue_wait_seconds": 30.0,
        "active_execution_seconds": 90.0,
        "backup_wait_seconds": 0.0,
        "recovered_stages": ["DEPLOY"]
      },
      "lock_contention": {
        "lock_name": "release-backups",
        "holder_pid": 12345,
        "holder_alive": true
      }
    }
  ]
}`, serving, baseline)
	view := projectReleases([]byte(raw), serving, time.Date(2026, 12, 10, 8, 0, 30, 0, time.UTC))
	if view.LatestMerged == nil || view.LatestMerged.DeploymentImpact == nil || view.LatestMerged.BackupDecision == nil || view.LatestMerged.PerformanceSummary == nil {
		t.Fatalf("expected acceleration fields on latest merged release: %+v", view.LatestMerged)
	}
	if view.PerformanceComparison == nil || view.PerformanceComparison.BaselineSampleCount != 1 || view.PerformanceComparison.RecentSampleCount != 1 {
		t.Fatalf("expected performance comparison: %+v", view.PerformanceComparison)
	}
	if view.PerformanceComparison.DurationImprovementPct == nil || *view.PerformanceComparison.DurationImprovementPct <= 80 {
		t.Fatalf("expected >80%% improvement: %+v", view.PerformanceComparison.DurationImprovementPct)
	}
}

func TestReleaseProjectionCarriesTargetedScopeAndRehearsalChecks(t *testing.T) {
	serving := strings.Repeat("b", 40)
	raw := fmt.Sprintf(`{
  "updated_at": "2026-12-15T08:00:00Z",
  "running": {"sha": "%[1]s", "release_id": "r1", "verified": true},
  "agent": {"last_cycle_at": "2026-12-15T08:00:00Z", "remote": "AVAILABLE", "message": ""},
  "releases": [{
    "release_id": "r1", "sha": "%[1]s", "kind": "MERGE", "state": "SUCCEEDED", "step": "VERIFY",
    "gates": {"ci": "PASS", "backup": "PASS", "migration": "PASS", "service": "PASS"},
    "backup_point": {"destination": "internal-ssd", "snapshot_id": "s", "bytes": 52000000,
      "scope": "TARGETED_TABLES", "target_tables": ["football.fixtures", "public.goose_db_version"],
      "captured_at": "2026-12-15T07:58:00Z", "verified_at": "2026-12-15T07:59:00Z",
      "restore_rehearsal": {"status": "PASS", "duration_seconds": 41.0, "mode": "TARGETED_DATA_INTO_SCHEMA",
        "sequences_checked": 2, "foreign_keys_checked": 1, "views_checked": 3, "rows": {"football.fixtures": 20000}},
      "timings": {"rehearsal_restore_seconds": 20.5}}
  }]
}`, serving)
	view := projectReleases([]byte(raw), serving, time.Date(2026, 12, 15, 8, 0, 30, 0, time.UTC))
	point := view.LatestMerged.BackupPoint
	if point == nil || point.Scope != "TARGETED_TABLES" || len(point.TargetTables) != 2 {
		t.Fatalf("targeted scope not projected: %+v", point)
	}
	rehearsal := point.RestoreRehearsal
	if rehearsal == nil {
		t.Fatal("rehearsal not projected")
	}
	checks := map[string]*int{
		"sequences": rehearsal.SequencesChecked, "foreign keys": rehearsal.ForeignKeysChecked, "views": rehearsal.ViewsChecked,
	}
	for name, want := range map[string]int{"sequences": 2, "foreign keys": 1, "views": 3} {
		if got := checks[name]; got == nil || *got != want {
			t.Fatalf("%s checked not projected: %v", name, got)
		}
	}
	assertRehearsalRestoreSeconds(t, point.Timings, 20.5)
}

func assertRehearsalRestoreSeconds(t *testing.T, timings *ReleaseBackupTimings, want float64) {
	t.Helper()
	if timings == nil || timings.RehearsalRestoreSeconds == nil || *timings.RehearsalRestoreSeconds != want {
		t.Fatalf("rehearsal timing not projected: %+v", timings)
	}
}
