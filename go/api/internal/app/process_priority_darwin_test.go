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
