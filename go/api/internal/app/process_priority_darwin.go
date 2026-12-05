//go:build darwin

package app

import (
	"os"
	"os/exec"
	"syscall"
)

const (
	prioDarwinProcess = 4 // PRIO_DARWIN_PROCESS in <sys/resource.h>
	workerPolicyTool  = "/usr/sbin/taskpolicy"
)

// LeaveBackgroundPriority moves the API out of the darwin background band that
// launchd's ProcessType=Background puts it in (CPU and disk throttled, PRI 4).
// Under host memory pressure that band starved request handling and the durable
// run lease heartbeat until every active run lost its lease (#812).
func LeaveBackgroundPriority() error {
	return syscall.Setpriority(prioDarwinProcess, 0, 0)
}

// runInBackgroundBand starts a worker command in the background band before it
// executes, so heavy data work yields to the API that supervises it. Children
// the worker starts inherit the band.
func runInBackgroundBand(command *exec.Cmd) {
	if _, err := os.Stat(workerPolicyTool); err != nil {
		return
	}
	command.Args = append([]string{workerPolicyTool, "-b"}, command.Args...)
	command.Path = workerPolicyTool
}
