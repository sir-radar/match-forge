package app

import (
	"context"
	"encoding/json"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

const predictZHTMLMaxBytes = 4 << 20

type predictZHTMLImportRequest struct {
	HTML string `json:"html"`
}

func (application *App) importPredictZHTML(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	request.Body = http.MaxBytesReader(response, request.Body, predictZHTMLMaxBytes)
	var input predictZHTMLImportRequest
	if err := json.NewDecoder(request.Body).Decode(&input); err != nil {
		application.publicError(response, http.StatusBadRequest, "Invalid PredictZ HTML import request")
		return
	}
	if strings.TrimSpace(input.HTML) == "" {
		application.publicError(response, http.StatusBadRequest, "Select a non-empty PredictZ HTML file")
		return
	}
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok || runner.pool == nil {
		application.publicError(response, http.StatusServiceUnavailable, "PredictZ HTML importer is unavailable")
		return
	}
	tmp, err := os.CreateTemp("", "predictz-import-*.html")
	if err != nil {
		application.publicError(response, http.StatusInternalServerError, "Failed to stage PredictZ HTML file")
		return
	}
	defer func() { _ = os.Remove(tmp.Name()) }()
	if _, err := tmp.WriteString(input.HTML); err != nil {
		_ = tmp.Close()
		application.publicError(response, http.StatusInternalServerError, "Failed to write staged PredictZ HTML file")
		return
	}
	if err := tmp.Close(); err != nil {
		application.publicError(response, http.StatusInternalServerError, "Failed to finalize staged PredictZ HTML file")
		return
	}

	ctx, cancel := context.WithTimeout(request.Context(), 30*time.Second)
	defer cancel()
	command := exec.CommandContext(
		ctx,
		filepath.Join(runner.repoRoot, ".tools/bin/uv"),
		"run", "--locked", "python", "-m", "football.product.cli",
		"external-predictions", "--source", "predictz", "--import-html-file", tmp.Name(),
	)
	command.Dir = runner.repoRoot
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	command.Cancel = func() error {
		if command.Process == nil {
			return os.ErrProcessDone
		}
		return syscall.Kill(-command.Process.Pid, syscall.SIGKILL)
	}
	command.Env = workerEnvironment(runner.pool.Config().ConnConfig.ConnString())
	var stdout, stderr boundedCommandOutput
	command.Stdout = &stdout
	command.Stderr = &stderr
	if err := command.Run(); err != nil {
		message := strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(stderr.buffer.String()), "error:"))
		if message == "" {
			message = "Could not import PredictZ HTML file"
		}
		application.publicError(response, http.StatusBadRequest, message)
		return
	}
	response.Header().Set("Content-Type", "application/json")
	response.WriteHeader(http.StatusOK)
	_, _ = response.Write(stdout.buffer.Bytes())
}
