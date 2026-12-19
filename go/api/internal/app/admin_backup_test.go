package app

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

type backupServiceStub struct {
	syncRunnerStub
	backupService
	preflight BackupPreflight
	active    *backupJob
	created   []backupRequest
	actions   []string
	retention *BackupRetention
}

func (stub *backupServiceStub) BackupPreflight(context.Context) (BackupPreflight, error) {
	return stub.preflight, nil
}

func (stub *backupServiceStub) BackupView(context.Context) (BackupView, error) {
	return BackupView{}, nil
}

func (stub *backupServiceStub) unfinishedBackup(context.Context) (*backupJob, error) {
	return stub.active, nil
}

func (stub *backupServiceStub) backupDetail(_ context.Context, id string) (BackupDetail, error) {
	for _, created := range stub.created {
		if created.RequestID == id {
			return BackupDetail{}, nil
		}
	}
	return BackupDetail{}, errBackupNotFound
}

func (stub *backupServiceStub) createBackup(_ context.Context, input backupRequest, _, _ string) error {
	stub.created = append(stub.created, input)
	return nil
}

func (stub *backupServiceStub) controlBackup(_ context.Context, _, action, _ string) error {
	stub.actions = append(stub.actions, action)
	return nil
}

func (stub *backupServiceStub) saveBackupRetention(_ context.Context, retention BackupRetention, _ string) error {
	stub.retention = &retention
	return nil
}

const backupTestID = "10000000-0000-4000-8000-000000000001"

func postBackup(application *App, path, origin, body string, headers ...string) *httptest.ResponseRecorder {
	request := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080/v1/admin/backup"+path, strings.NewReader(body))
	request.RemoteAddr = "127.0.0.1:12345"
	request.Header.Set("Origin", origin)
	request.Header.Set("Content-Type", "application/json")
	for index := 0; index+1 < len(headers); index += 2 {
		request.Header.Set(headers[index], headers[index+1])
	}
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	return response
}

const backupTestOrigin = "http://127.0.0.1:3000"

func TestBackupRequiresConfirmationOriginAndSuccessfulPreflight(t *testing.T) {
	const body = `{"request_id":"` + backupTestID + `","confirmed":true,"scope":"FULL_RECOVERY"}`
	for _, item := range []struct {
		origin, body, state string
		active              *backupJob
		status              int
	}{
		{"http://evil.invalid", body, "READY", nil, 403},
		{backupTestOrigin, `{"confirmed":false}`, "READY", nil, 400},
		{backupTestOrigin, body, "DISCONNECTED", nil, 409},
		{backupTestOrigin, body, "READY", &backupJob{State: backupPaused}, 409},
		{backupTestOrigin, body, "READY", nil, 202},
	} {
		stub := &backupServiceStub{active: item.active, preflight: BackupPreflight{Scope: backupFullRecovery, State: item.state, Message: "Connect enrolled drive"}}
		application := newAdminTestApp(stub)
		response := postBackup(application, "", item.origin, item.body)
		if response.Code != item.status {
			t.Fatalf("state %s: %d: %s", item.state, response.Code, response.Body.String())
		}
		if len(stub.created) != map[bool]int{true: 1}[item.status == 202] {
			t.Fatal("only a confirmed, possible backup may start")
		}
		if item.status == 202 {
			if response = postBackup(application, "", item.origin, item.body); response.Code != 202 || len(stub.created) != 1 {
				t.Fatal("repeating a request started a second backup")
			}
		}
	}
}

func TestBackupControlsCheckTheActionAndTheOwner(t *testing.T) {
	stub := &backupServiceStub{created: []backupRequest{{RequestID: backupTestID}}}
	application := newAdminTestApp(stub)
	application.config.AdminCLIToken = "approved-secret"
	owner := []string{"Authorization", "Bearer " + application.config.AdminCLIToken}
	policy := `{"enabled":true,"keep_last":7,"keep_daily":7,"keep_weekly":4,"keep_monthly":6}`
	job := "/jobs/" + backupTestID
	for _, item := range []struct {
		path, body string
		headers    []string
		status     int
	}{
		{job + "/pause", "", nil, 200},
		{job + "/cancel", "", nil, 200},
		{job + "/unprotect", "", nil, 404},
		{job + "/delete", "", nil, 404},
		{"/jobs/not-an-id/pause", "", nil, 404},
		{job + "/protection", `{"protected":true}`, nil, 200},
		{job + "/protection", `{"protected":false}`, nil, 403},
		{job + "/protection", `{"protected":false}`, owner, 200},
		{job + "/protection", `{}`, owner, 400},
		{"/retention", policy, nil, 403},
		{"/retention", `{"enabled":true,"keep_last":0}`, owner, 400},
		{"/retention", policy, owner, 200},
		{"/schedule", `{"enabled":true,"frequency":"DAILY","time":"25:00","timezone":"UTC"}`, nil, 400},
	} {
		if response := postBackup(application, item.path, backupTestOrigin, item.body, item.headers...); response.Code != item.status {
			t.Fatalf("%s %s: got %d want %d: %s", item.path, item.body, response.Code, item.status, response.Body)
		}
	}
	if want := []string{"pause", "cancel", "protect", "unprotect"}; !reflect.DeepEqual(stub.actions, want) {
		t.Fatalf("applied %v, want %v", stub.actions, want)
	}
	if stub.retention == nil || stub.retention.KeepLast != 7 {
		t.Fatal("the approved retention policy was not saved")
	}
}

func TestBackupLogKeepsPrivateDetailOut(t *testing.T) {
	path := filepath.Join(t.TempDir(), "run.log")
	if err := os.WriteFile(path, []byte(`{"status":"RECOVERY_DIAGNOSTIC","private_failure":"secret path"}
{"status":"FAILED","message":"The drive is full.","errors":{"x":"secret path"}}
password=secret opening /home/owner/repository
`), 0o600); err != nil {
		t.Fatal(err)
	}
	lines := publicLogLines(path)
	text := strings.Join(lines, "\n")
	if strings.Contains(text, "secret") || !strings.Contains(text, "FAILED · The drive is full.") {
		t.Fatalf("log: %s", text)
	}
	if publicLogLine("open /home/owner/file", "/home/owner") != "open ~/file" {
		t.Fatal("the home directory was shown")
	}
}

func verifiedBackupSummary(scope string, verifiedAt time.Time) map[string]any {
	full := scope == backupFullRecovery
	status, restoreStatus, unavailable := "VERIFIED", "PASS", 0
	var digest any
	var globals any = map[string]any{
		"status": "PASS", "network": "none", "globals_applied": true, "original_ownership_restored": true,
	}
	if !full {
		status, restoreStatus, unavailable = "VERIFIED_RECOVERABLE", "PASS_RECOVERABLE", 159
		digest, globals = strings.Repeat("b", 64), "NOT_RUN"
	}
	return map[string]any{
		"scope": scope, "status": status, "verified": true, "full_recovery": full,
		"snapshot_id": strings.Repeat("a", 64), "verified_at": verifiedAt.Format(time.RFC3339Nano),
		"captured_at":        verifiedAt.Add(-time.Minute).Format(time.RFC3339Nano),
		"unavailable_sha256": digest, "unavailable_dependencies": unavailable,
		"full_operating_restore_drill": map[string]any{
			"status": restoreStatus, "database_isolated": true, "full_recovery": full,
			"unavailable_dependencies": unavailable, "global_role_restore": globals,
		},
	}
}

func TestBackupSummaryRequiresIndependentVerificationFields(t *testing.T) {
	for _, scope := range []string{backupFullRecovery, backupRecoverableOnly} {
		t.Run(scope, func(t *testing.T) {
			good := verifiedBackupSummary(scope, time.Now())
			digest := stringParameter(good, "unavailable_sha256")
			payload, _ := json.Marshal(good)
			if !validBackupSummary(payload, scope, digest, "") {
				t.Fatal("valid verified summary rejected")
			}
			for _, field := range []string{"verified", "snapshot_id", "verified_at", "captured_at", "full_operating_restore_drill", "full_recovery", "unavailable_dependencies", "scope"} {
				changed := map[string]any{}
				for key, value := range good {
					if key != field {
						changed[key] = value
					}
				}
				payload, _ = json.Marshal(changed)
				if validBackupSummary(payload, scope, digest, "") {
					t.Fatalf("missing %s accepted", field)
				}
			}
		})
	}
}

func TestBackupReceiptCannotCrossScopesOrOmitGlobals(t *testing.T) {
	good := verifiedBackupSummary(backupRecoverableOnly, time.Now())
	payload, _ := json.Marshal(good)
	if validBackupSummary(payload, backupFullRecovery, "", "") || validBackupSummary(payload, backupRecoverableOnly, strings.Repeat("c", 64), "") {
		t.Fatal("receipt accepted for another policy or inventory")
	}
	good = verifiedBackupSummary(backupFullRecovery, time.Now())
	good["full_operating_restore_drill"].(map[string]any)["global_role_restore"] = "NOT_RUN"
	payload, _ = json.Marshal(good)
	if validBackupSummary(payload, backupFullRecovery, "", "") {
		t.Fatal("full recovery accepted without globals and ownership verification")
	}
}

// The network values are the ones scripts/backup_recovery.py reports for Linux and macOS.
func TestBackupRestoreMustStayOffTheNetwork(t *testing.T) {
	for network, want := range map[string]bool{"none": true, "127.0.0.1": true, "0.0.0.0": false, "bridge": false, "": false} {
		summary := verifiedBackupSummary(backupFullRecovery, time.Now())
		drill := summary["full_operating_restore_drill"].(map[string]any)
		drill["global_role_restore"].(map[string]any)["network"] = network
		payload, _ := json.Marshal(summary)
		if got := validBackupSummary(payload, backupFullRecovery, "", ""); got != want {
			t.Errorf("restore network %q accepted = %v, want %v", network, got, want)
		}
	}
}

func TestBackupSharedFixtureMatchesGoTransport(t *testing.T) {
	payload, err := os.ReadFile("../../../../web/test-fixtures/backup-status.json")
	if err != nil {
		t.Fatal(err)
	}
	var view BackupView
	if err = json.Unmarshal(payload, &view); err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(view)
	if err != nil {
		t.Fatal(err)
	}
	var before, after any
	if err = json.Unmarshal(payload, &before); err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(encoded, &after); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(before, after) {
		t.Fatal("Go backup response drifted from shared transport fixture")
	}
}

func TestManualBackupCompletionRequiresEvidenceWithoutChildMarker(t *testing.T) {
	for _, summary := range []map[string]interface{}{
		{"status": "COMPLETED"},
		{"backup": false, "status": "VERIFIED"},
		{"status": "VERIFIED", "verified": true},
	} {
		status, message := syncCompletion(summary, SyncRequest{Type: SyncManualBackup, BackupScope: backupFullRecovery})
		if status != "FAILED" || message == nil {
			t.Fatal("manual backup completed without verified recovery evidence")
		}
	}
	verified := verifiedBackupSummary(backupFullRecovery, time.Now())
	if status, message := syncCompletion(verified, SyncRequest{Type: SyncManualBackup, BackupScope: backupFullRecovery}); status != "SUCCEEDED" || message != nil {
		t.Fatal("valid manual backup evidence rejected")
	}
}

func TestBackupPrivateDiagnosticsStayInProtectedLog(t *testing.T) {
	logFile, err := os.CreateTemp(t.TempDir(), "backup-log-")
	if err != nil {
		t.Fatal(err)
	}
	defer logFile.Close()
	if _, err = logFile.WriteString(`{"status":"RECOVERY_DIAGNOSTIC","private_dependency_detail":"/private/owner/source.json"}` + "\n"); err != nil {
		t.Fatal(err)
	}
	summary, err := syncCommandSummary(`{"backup":true,"status":"FAILED","message":"Registered file dependencies are incomplete"}`, errors.New("process failed"), logFile)
	if err != nil {
		t.Fatal(err)
	}
	payload, err := json.Marshal(summary)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(payload), "/private/") {
		t.Fatal("protected dependency path leaked in API summary")
	}
}

func governedBackupSummary(verifiedAt time.Time) map[string]any {
	summary := verifiedBackupSummary(backupFullRecovery, verifiedAt)
	governed := strings.Repeat("d", 64)
	summary["scope"], summary["status"], summary["full_recovery"] = backupGovernedScope, "VERIFIED_GOVERNED_SCOPE", false
	summary["unavailable_sha256"], summary["governed_sha256"], summary["excluded_dependencies"] = backupNoUnavailableSHA256, governed, 159
	drill := summary["full_operating_restore_drill"].(map[string]any)
	drill["status"], drill["full_recovery"], drill["excluded_dependencies"], drill["governed_sha256"] = "PASS_GOVERNED_SCOPE", false, 159, governed
	return summary
}

func TestGovernedBackupSummaryIsStrictAndNeverFullRecovery(t *testing.T) {
	governed := strings.Repeat("d", 64)
	payload, _ := json.Marshal(governedBackupSummary(time.Now()))
	if !validBackupSummary(payload, backupGovernedScope, backupNoUnavailableSHA256, governed) {
		t.Fatal("valid governed summary rejected")
	}
	if validBackupSummary(payload, backupFullRecovery, "", "") ||
		validBackupSummary(payload, backupRecoverableOnly, backupNoUnavailableSHA256, "") ||
		validBackupSummary(payload, backupGovernedScope, backupNoUnavailableSHA256, strings.Repeat("e", 64)) {
		t.Fatal("governed receipt accepted for another policy or approval binding")
	}
	for name, change := range map[string]func(map[string]any, map[string]any){
		"claims full recovery":    func(s, d map[string]any) { s["full_recovery"], d["full_recovery"] = true, true },
		"has an unexplained gap":  func(s, d map[string]any) { s["unavailable_dependencies"], d["unavailable_dependencies"] = 1, 1 },
		"has no exclusion":        func(s, d map[string]any) { s["excluded_dependencies"], d["excluded_dependencies"] = 0, 0 },
		"restored other excluded": func(_, d map[string]any) { d["excluded_dependencies"] = 158 },
		"restored other approval": func(_, d map[string]any) { d["governed_sha256"] = strings.Repeat("e", 64) },
		"skipped globals":         func(_, d map[string]any) { d["global_role_restore"] = "NOT_RUN" },
		"recoverable status":      func(s, _ map[string]any) { s["status"] = "VERIFIED_RECOVERABLE" },
		"recoverable restore":     func(_, d map[string]any) { d["status"] = "PASS_RECOVERABLE" },
		"no exclusion count":      func(s, _ map[string]any) { delete(s, "excluded_dependencies") },
	} {
		summary := governedBackupSummary(time.Now())
		change(summary, summary["full_operating_restore_drill"].(map[string]any))
		payload, _ := json.Marshal(summary)
		if validBackupSummary(payload, backupGovernedScope, backupNoUnavailableSHA256, governed) {
			t.Fatalf("governed summary that %s accepted", name)
		}
	}
	// A FULL_RECOVERY receipt never carries a governed binding.
	full := verifiedBackupSummary(backupFullRecovery, time.Now())
	full["governed_sha256"] = governed
	payload, _ = json.Marshal(full)
	if validBackupSummary(payload, backupFullRecovery, "", "") {
		t.Fatal("full recovery accepted with a governed binding")
	}
}

func TestBackupConfirmationBindsTheReviewedScope(t *testing.T) {
	gap, governed, empty := strings.Repeat("b", 64), strings.Repeat("d", 64), backupNoUnavailableSHA256
	recoverable := BackupPreflight{State: "READY", Scope: backupRecoverableOnly, UnavailableSHA256: &gap}
	approved := BackupPreflight{State: "READY", Scope: backupGovernedScope, UnavailableSHA256: &empty, GovernedSHA256: &governed}
	for _, item := range []struct {
		preflight        BackupPreflight
		digest, approval string
		status           int
	}{
		{recoverable, "", "", 400},
		{recoverable, strings.Repeat("a", 64), "", 409},
		{recoverable, gap, "", 202},
		{approved, empty, "", 400},
		{approved, gap, governed, 400},
		{approved, empty, strings.Repeat("e", 64), 409},
		{approved, empty, governed, 202},
	} {
		stub := &backupServiceStub{preflight: item.preflight}
		body, _ := json.Marshal(backupRequest{
			RequestID: backupTestID, Confirmed: true, Scope: item.preflight.Scope,
			UnavailableSHA256: item.digest, GovernedSHA256: item.approval,
		})
		if response := postBackup(newAdminTestApp(stub), "", backupTestOrigin, string(body)); response.Code != item.status {
			t.Fatalf("%s: got %d want %d: %s", item.preflight.Scope, response.Code, item.status, response.Body)
		}
	}
}
