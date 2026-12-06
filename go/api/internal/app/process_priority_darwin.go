//go:build darwin

package app

import (
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"sync"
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

// runInBackgroundBand starts a durable worker (sync, backup) in the background
// band before it executes, so heavy data work yields to request handling and the
// lease heartbeat. Children the worker starts inherit the band. Work that answers
// a request (market capabilities, Resolution Center) stays at the API's priority.
func runInBackgroundBand(command *exec.Cmd) {
	if _, err := os.Stat(workerPolicyTool); err != nil {
		return
	}
	// A missing worker executable must fail under its own name, not as a
	// taskpolicy spawn error that hides which program is absent.
	if command.Err != nil {
		return
	}
	// A relative worker path (.tools/bin/uv) resolves against the command's
	// directory, not the API's working directory.
	path := command.Path
	if !filepath.IsAbs(path) && command.Dir != "" {
		path = filepath.Join(command.Dir, path)
	}
	if _, err := os.Stat(path); err != nil {
		return
	}
	command.Args = append([]string{workerPolicyTool, "-b"}, command.Args...)
	command.Path = workerPolicyTool
}

const awakeTool = "/usr/bin/caffeinate"

// awake holds one idle-sleep power assertion while any durable run is active.
// Six of the eight production episodes in which every run lost its lease at
// once were idle or lid-closed sleep (#812); this prevents the idle ones. The
// assertion process exits with the API (-w), so it cannot outlive it.
var awake struct {
	sync.Mutex
	runs      int
	assertion *exec.Cmd
}

// stayAwake keeps the host from idle sleep until the returned release is called.
func stayAwake() (release func()) {
	awake.Lock()
	defer awake.Unlock()
	awake.runs++
	if awake.assertion == nil {
		command := exec.Command(awakeTool, "-i", "-w", strconv.Itoa(os.Getpid()))
		if command.Start() == nil {
			awake.assertion = command
		}
	}
	var once sync.Once
	return func() {
		once.Do(func() {
			awake.Lock()
			defer awake.Unlock()
			awake.runs--
			if awake.runs == 0 && awake.assertion != nil {
				_ = awake.assertion.Process.Kill()
				_ = awake.assertion.Wait()
				awake.assertion = nil
			}
		})
	}
}
