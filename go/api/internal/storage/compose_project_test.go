package storage

import "testing"

// The same vector is checked against scripts/compose-project.sh in
// tests/test_compose_isolation.py.
func TestWorktreeComposeProjectMatchesTheShellResolver(t *testing.T) {
	got := WorktreeComposeProject("/Users/dev/match-forge/.local/worktrees/Release_Cleanup.v2")
	if got != "mf-wt-release-cleanup-v2-0ce60eff3ff1" {
		t.Fatalf("project %q", got)
	}
	if WorktreeComposeProject("/a/x") == WorktreeComposeProject("/b/x") {
		t.Fatal("worktrees with the same folder name share a project")
	}
	if WorktreeComposeProject("/a/football-forecasting") == OperatingComposeProject {
		t.Fatal("a worktree resolves to the operating project")
	}
}
