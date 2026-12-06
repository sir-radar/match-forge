//go:build darwin

package app

import (
	"os/exec"
	"strings"
	"testing"
)

func TestWorkersRunInTheBackgroundBandAndTheAPILeavesIt(t *testing.T) {
	command := exec.Command("/bin/sh", "-c", "ps -o pri= -p $$")
	runInBackgroundBand(command)
	output, err := command.Output()
	if err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(string(output)) != "4" {
		t.Fatalf("worker priority %q, want the background band (4)", output)
	}
	if err := LeaveBackgroundPriority(); err != nil {
		t.Fatal(err)
	}
}

func TestMissingWorkerExecutableFailsUnderItsOwnName(t *testing.T) {
	missing := t.TempDir() + "/uv"
	command := exec.Command(missing, "run")
	runInBackgroundBand(command)
	err := command.Run()
	if err == nil || !strings.Contains(err.Error(), missing) {
		t.Fatalf("error %v, want one naming %s", err, missing)
	}
}

func TestRelativeWorkerPathIsCheckedInItsOwnDirectory(t *testing.T) {
	// The API's directory has the worker; the command's directory does not.
	command := exec.Command("./process_priority_darwin.go", "run")
	command.Dir = t.TempDir()
	runInBackgroundBand(command)
	if command.Path != "./process_priority_darwin.go" {
		t.Fatalf("wrapped a worker missing from its directory: %v", command.Args)
	}
}

func TestDurableRunsHoldOneIdleSleepAssertion(t *testing.T) {
	first, second := stayAwake(), stayAwake()
	awake.Lock()
	held := awake.assertion
	awake.Unlock()
	if held == nil {
		t.Fatal("no power assertion while runs are active")
	}
	first()
	first()
	awake.Lock()
	if awake.assertion != held {
		t.Fatal("the assertion ended while a run was still active")
	}
	awake.Unlock()
	second()
	awake.Lock()
	defer awake.Unlock()
	if awake.assertion != nil || awake.runs != 0 {
		t.Fatal("the assertion outlived the last run")
	}
	if held.ProcessState == nil || !strings.Contains(strings.Join(held.Args, " "), "-i -w") {
		t.Fatalf("assertion %v did not end or is not an idle-sleep assertion bound to the API", held.Args)
	}
}
