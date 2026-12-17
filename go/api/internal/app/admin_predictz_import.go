package app

import (
	"context"
	"encoding/json"
	"errors"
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

// stagePredictZHTML writes the upload to a temporary file the caller removes. It
// returns the public failure message when it cannot, leaving no file behind.
func stagePredictZHTML(html string) (path, failure string) {
	tmp, err := os.CreateTemp("", "predictz-import-*.html")
	if err != nil {
		return "", "Failed to stage PredictZ HTML file"
	}
	if _, err := tmp.WriteString(html); err != nil {
		_ = tmp.Close()
		_ = os.Remove(tmp.Name())
		return "", "Failed to write staged PredictZ HTML file"
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(tmp.Name())
		return "", "Failed to finalize staged PredictZ HTML file"
	}
	return tmp.Name(), ""
}

func predictZImportCommand(ctx context.Context, repoRoot, stagedPath string) *exec.Cmd {
	venvPython := filepath.Join(repoRoot, ".venv", "bin", "python")
	if info, err := os.Stat(venvPython); err == nil && !info.IsDir() && info.Mode()&0o111 != 0 {
		return exec.CommandContext(
			ctx,
			venvPython,
			"-m", "football.product.cli",
			"external-predictions", "--source", "predictz", "--import-html-file", stagedPath,
		)
	}
	return exec.CommandContext(
		ctx,
		filepath.Join(repoRoot, ".tools/bin/uv"),
		"run", "--locked", "python", "-m", "football.product.cli",
		"external-predictions", "--source", "predictz", "--import-html-file", stagedPath,
	)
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
	staged, failure := stagePredictZHTML(input.HTML)
	if failure != "" {
		application.publicError(response, http.StatusInternalServerError, failure)
		return
	}
	defer func() { _ = os.Remove(staged) }()

	ctx, cancel := context.WithTimeout(request.Context(), 30*time.Second)
	defer cancel()
	command := predictZImportCommand(ctx, runner.repoRoot, staged)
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
		if errors.Is(ctx.Err(), context.DeadlineExceeded) {
			application.publicError(response, http.StatusGatewayTimeout, "PredictZ HTML import timed out")
			return
		}
		message := strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(stderr.buffer.String()), "error:"))
		if message == "" {
			message = "Could not import PredictZ HTML file"
		}
		application.publicError(response, http.StatusBadRequest, message)
		return
	}
	payload := stdout.buffer.Bytes()
	application.schedulePredictZImportSettlement(request, payload)
	response.Header().Set("Content-Type", "application/json")
	response.WriteHeader(http.StatusOK)
	_, _ = response.Write(payload)
}

func (application *App) schedulePredictZImportSettlement(request *http.Request, payload []byte) {
	if application.syncRunner == nil {
		return
	}
	var imported struct {
		PredictionDate string `json:"prediction_date"`
	}
	if err := json.Unmarshal(payload, &imported); err != nil || strings.TrimSpace(imported.PredictionDate) == "" {
		return
	}
	bgCtx, bgCancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer bgCancel()
	_, err := application.syncRunner.Start(bgCtx, SyncRequest{
		Type:           SyncExternalSettlement,
		FromDate:       imported.PredictionDate,
		Date:           imported.PredictionDate,
		ExternalSource: "predictz",
		Initiator:      adminInitiator(request),
	})
	if err != nil && !errors.Is(err, errSyncAlreadyRunning) && application.logger != nil {
		application.logger.Warn("schedule predictz import settlement failed", "prediction_date", imported.PredictionDate, "error", err)
	}
}
