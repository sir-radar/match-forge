package app

import (
	"encoding/json"
	"reflect"
	"testing"
	"time"
)

func TestFormMissingnessReportsDefaultWindowState(t *testing.T) {
	if got := formMissingness(nil); !reflect.DeepEqual(got, []string{"RECENT_FORM_POLICY_UNKNOWN"}) {
		t.Fatalf("legacy report: %v", got)
	}
	form := &FormContext{
		DefaultWindow: "OFFICIAL_ALL_5",
		Home: TeamForm{Windows: map[string]FormWindow{
			"OFFICIAL_ALL_5": {Coverage: "COMPLETE", Flags: []string{"STALE", "AWARDED_INCLUDED"}},
			"PLAYED_ALL_5":   {Coverage: "EMPTY", Flags: []string{"RESULT_PENDING"}},
		}},
		Away: TeamForm{Windows: map[string]FormWindow{
			"OFFICIAL_ALL_5": {Coverage: "PARTIAL", Flags: []string{"STALE", "UNQUALIFIED_RESULT"}},
		}},
	}
	want := []string{"RECENT_FORM_INCOMPLETE", "RECENT_FORM_STALE", "RECENT_FORM_UNVERIFIED"}
	if got := formMissingness(form); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v want %v", got, want)
	}
}

func TestLegacyContextReportDecodesWithoutFormMetadata(t *testing.T) {
	var item MatchContext
	payload := []byte(`{"fixture_id":"f","home_form":[{"kickoff_at":"2026-11-01T12:00:00Z","opponent":"A","venue":"HOME","goals_for":1,"goals_against":0,"result":"W"}],"away_form":[]}`)
	if err := json.Unmarshal(payload, &item); err != nil || item.Form != nil || item.HomeForm[0].FixtureID != "" {
		t.Fatalf("%+v %v", item, err)
	}
	encoded, err := json.Marshal(item.HomeForm[0])
	if err != nil {
		t.Fatal(err)
	}
	var fields map[string]any
	if err := json.Unmarshal(encoded, &fields); err != nil || len(fields) != 6 {
		t.Fatalf("legacy form match changed shape: %s", encoded)
	}
}

func TestLifecycleStateNeverShowsAPastFixtureAsUpcoming(t *testing.T) {
	kickoff := time.Date(2026, 11, 8, 18, 0, 0, 0, time.UTC)
	checking := &RecoverySignal{Verified: true, Routed: true, Checks: 1, Active: 1}
	window := &RecoverySignal{Verified: true, Routed: true, Checks: 1, Window: true}
	cases := []struct {
		status   string
		after    time.Duration
		recovery *RecoverySignal
		state    string
		blocker  string
	}{
		{"SCHEDULED", -time.Hour, nil, "UPCOMING", ""},
		// Past kickoff with no newer status: never upcoming, never a result.
		{"SCHEDULED", time.Hour, nil, "AWAITING_RESULT", ""},
		{"LIVE", time.Hour, nil, "LIVE", ""},
		{"HALF_TIME", time.Hour, nil, "LIVE", ""},
		{"SUSPENDED", time.Hour, nil, "AWAITING_RESULT", ""},
		{"INTERRUPTED", time.Hour, nil, "AWAITING_RESULT", ""},
		{"SCHEDULED", 5 * time.Hour, nil, "AWAITING_RESULT", ""},
		{"SCHEDULED", 30 * time.Hour, &RecoverySignal{Verified: true, Routed: true}, "AWAITING_RESULT", ""},
		{"LIVE", 30 * time.Hour, checking, "RECOVERY_IN_PROGRESS", ""},
		{"SCHEDULED", 30 * time.Hour, window, "RECOVERY_BLOCKED", "PROVIDER_RESTRICTED"},
		// One provider still checking outranks another that is blocked.
		{"SCHEDULED", 30 * time.Hour, &RecoverySignal{Verified: true, Routed: true, Checks: 2, Active: 1, Window: true}, "RECOVERY_IN_PROGRESS", ""},
		{"SCHEDULED", 30 * time.Hour, &RecoverySignal{Routed: true}, "RECOVERY_BLOCKED", "IDENTITY_BLOCKED"},
		{"SCHEDULED", 30 * time.Hour, &RecoverySignal{Verified: true}, "RECOVERY_BLOCKED", "SOURCE_UNAVAILABLE"},
		{"SCHEDULED", 30 * time.Hour, &RecoverySignal{Verified: true, Routed: true, Checks: 1, Identity: true}, "RECOVERY_BLOCKED", "IDENTITY_BLOCKED"},
		{"SCHEDULED", 30 * time.Hour, &RecoverySignal{Verified: true, Routed: true, Checks: 1, Conflict: true}, "RECOVERY_BLOCKED", "CONFLICTING_EVIDENCE"},
		{"SCHEDULED", 30 * time.Hour, &RecoverySignal{Verified: true, Routed: true, Checks: 1}, "RECOVERY_BLOCKED", "EVIDENCE_UNQUALIFIED"},
		// Past the recovery horizon with no final from any provider: unavailable, never a score.
		{"LIVE", 15 * 24 * time.Hour, &RecoverySignal{Verified: true, Routed: true, Checks: 2, Exhausted: true}, "RECOVERY_BLOCKED", "RESULT_UNAVAILABLE"},
		// A conflict stays visible as a conflict, and a provider still checking outranks both.
		{"LIVE", 15 * 24 * time.Hour, &RecoverySignal{Verified: true, Routed: true, Checks: 2, Conflict: true, Exhausted: true}, "RECOVERY_BLOCKED", "CONFLICTING_EVIDENCE"},
		{"LIVE", 15 * 24 * time.Hour, &RecoverySignal{Verified: true, Routed: true, Checks: 2, Active: 1, Exhausted: true}, "RECOVERY_IN_PROGRESS", ""},
		{"POSTPONED", 30 * time.Hour, nil, "NOT_PLAYED", ""},
		{"CANCELLED", -time.Hour, nil, "NOT_PLAYED", ""},
		{"ABANDONED", time.Hour, nil, "NOT_PLAYED", ""},
		{"FINISHED", time.Hour, nil, "FINISHED", ""},
		{"AWARDED", 30 * time.Hour, nil, "FINISHED", ""},
	}
	for _, item := range cases {
		state, blocker := lifecycleState(item.status, kickoff, kickoff.Add(item.after), item.recovery)
		if state != item.state || blocker != item.blocker {
			t.Errorf("%s +%s: got %q/%q want %q/%q", item.status, item.after, state, blocker, item.state, item.blocker)
		}
	}
}
