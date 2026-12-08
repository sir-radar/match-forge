package app

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

const (
	resolutionWorkerCount = 3
	// Recycling bounds memory growth and picks up changed Python code.
	resolutionWorkerLifetime = 10 * time.Minute
	resolutionWorkerRequests = 500
	resolutionResponseLimit  = 2 * 1024 * 1024
)

var errResolutionResponseTooLarge = errors.New("command response too large")

// resolutionWorker is one long-lived Python process answering one JSON
// request per line. Reusing it avoids ~3.5s of interpreter and import start-up
// that a process per request paid.
type resolutionWorker struct {
	command  *exec.Cmd
	input    io.WriteCloser
	output   *bufio.Reader
	started  time.Time
	served   int
	stopOnce sync.Once
}

type resolutionWorkers struct {
	slots  chan struct{}
	idle   chan *resolutionWorker
	start  func() (*resolutionWorker, error)
	closed atomic.Bool
}

func newResolutionWorkers(size int, start func() (*resolutionWorker, error)) *resolutionWorkers {
	return &resolutionWorkers{slots: make(chan struct{}, size), idle: make(chan *resolutionWorker, size), start: start}
}

func startResolutionWorker(repoRoot, databaseURL string) (*resolutionWorker, error) {
	command := exec.Command(filepath.Join(repoRoot, ".tools/bin/uv"),
		"run", "--locked", "python", "-m", "football.product.resolution_center", "--repo-root", repoRoot, "--serve")
	command.Dir = repoRoot
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	command.Env = workerEnvironment(databaseURL)
	command.Stderr = os.Stderr
	input, err := command.StdinPipe()
	if err != nil {
		return nil, err
	}
	output, err := command.StdoutPipe()
	if err != nil {
		return nil, err
	}
	if err := command.Start(); err != nil {
		return nil, err
	}
	return &resolutionWorker{command: command, input: input, output: bufio.NewReaderSize(output, 64*1024), started: time.Now()}, nil
}

func (worker *resolutionWorker) stop() {
	worker.stopOnce.Do(func() {
		if worker.input != nil {
			_ = worker.input.Close()
		}
		if worker.command != nil && worker.command.Process != nil {
			_ = syscall.Kill(-worker.command.Process.Pid, syscall.SIGKILL)
			_ = worker.command.Wait()
		}
	})
}

func (worker *resolutionWorker) expired() bool {
	return worker.served >= resolutionWorkerRequests || time.Since(worker.started) > resolutionWorkerLifetime
}

// run sends one request. A cancelled request kills its worker so no
// abandoned query keeps running; the next request starts a fresh worker.
func (workers *resolutionWorkers) run(ctx context.Context, payload []byte) (resolutionResult, error) {
	select {
	case workers.slots <- struct{}{}:
	case <-ctx.Done():
		return resolutionResult{}, ctx.Err()
	}
	defer func() { <-workers.slots }()
	worker, err := workers.take()
	if err != nil {
		return resolutionResult{}, err
	}
	result, err := worker.exchange(ctx, payload)
	if err != nil {
		worker.stop()
		return resolutionResult{}, err
	}
	worker.served++
	if worker.expired() || workers.closed.Load() {
		worker.stop()
	} else {
		workers.idle <- worker
		if workers.closed.Load() {
			workers.drainIdle()
		}
	}
	return result, nil
}

func (workers *resolutionWorkers) take() (*resolutionWorker, error) {
	for {
		select {
		case worker := <-workers.idle:
			if worker.expired() {
				worker.stop()
				continue
			}
			return worker, nil
		default:
			return workers.start()
		}
	}
}

// Close stops all idle workers and prevents finished workers from re-entering the idle pool.
func (workers *resolutionWorkers) Close() {
	if workers == nil {
		return
	}
	workers.closed.Store(true)
	workers.drainIdle()
}

func (workers *resolutionWorkers) drainIdle() {
	for {
		select {
		case worker := <-workers.idle:
			worker.stop()
		default:
			return
		}
	}
}

func (worker *resolutionWorker) exchange(ctx context.Context, payload []byte) (resolutionResult, error) {
	type answer struct {
		line []byte
		err  error
	}
	done := make(chan answer, 1)
	go func() {
		if _, err := worker.input.Write(append(bytes.Clone(payload), '\n')); err != nil {
			done <- answer{err: err}
			return
		}
		line, err := readBoundedLine(worker.output, resolutionResponseLimit)
		done <- answer{line, err}
	}()
	select {
	case <-ctx.Done():
		worker.stop() // Unblocks the reader before waiting for it.
		<-done
		return resolutionResult{}, ctx.Err()
	case reply := <-done:
		if reply.err != nil {
			return resolutionResult{}, reply.err
		}
		var result resolutionResult
		err := json.Unmarshal(reply.line, &result)
		return result, err
	}
}

func readBoundedLine(reader *bufio.Reader, limit int) ([]byte, error) {
	var line []byte
	for {
		chunk, err := reader.ReadSlice('\n')
		if len(line)+len(chunk) > limit {
			return nil, errResolutionResponseTooLarge
		}
		line = append(line, chunk...)
		if err == nil {
			return line, nil
		}
		if !errors.Is(err, bufio.ErrBufferFull) {
			return nil, err
		}
	}
}
