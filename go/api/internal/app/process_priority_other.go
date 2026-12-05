//go:build !darwin

package app

import "os/exec"

// LeaveBackgroundPriority is a no-op where launchd's background band does not exist.
func LeaveBackgroundPriority() error { return nil }

func runInBackgroundBand(*exec.Cmd) {}

func stayAwake() func() { return func() {} }
