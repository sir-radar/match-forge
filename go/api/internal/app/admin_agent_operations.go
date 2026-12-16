package app

import (
	"crypto/sha256"
	"crypto/subtle"
	"net/http"
	"path"
	"strings"
)

// agentOperationsHeader carries the agent's stated reason into the audit log.
const agentOperationsHeader = "X-MatchForge-Agent-Reason"

// agentOperationRoutes are the Admin mutations the agent operations credential
// may call: retries, recovery sweeps and previews that the scheduled services
// already run on their own. Every one is idempotent or guarded by the run
// ledger (errSyncAlreadyRunning, lane claims, operation checkpoints). Owner
// approvals, resolution apply, duplicate submit/reverse, storage and backup
// changes, release controls, source activation and provider-quota syncs are
// absent on purpose; their handlers also check the owner credential itself.
var agentOperationRoutes = []string{
	"/v1/admin/work/*/retry",
	"/v1/admin/sync-runs/*/retry",
	"/v1/admin/releases/operations/retry",
	"/v1/admin/sync/result-recovery",
	"/v1/admin/sync/forecast-refresh",
	"/v1/admin/sync/settle-external-predictions",
	"/v1/admin/sync/recover-external-fixture-reviews",
	"/v1/admin/sync/retry-recoverable-mappings",
	"/v1/admin/sync/coverage-audit",
	"/v1/admin/sync/rivalry-maintenance",
	"/v1/admin/duplicate-resolution",
	"/v1/admin/resolution/preview",
	"/v1/admin/fixture-duplicates/preview",
	"/v1/admin/storage/lifecycle/dry-run",
	"/v1/admin/backup/preview",
}

func agentOperationAllowed(method, requestPath string) bool {
	if method == http.MethodGet || method == http.MethodHead {
		// Reads only; owner-session state stays owner-only.
		return !strings.HasPrefix(requestPath, "/v1/admin/owner-")
	}
	if method != http.MethodPost {
		return false
	}
	for _, pattern := range agentOperationRoutes {
		if matched, err := path.Match(pattern, requestPath); err == nil && matched {
			return true
		}
	}
	return false
}

// agentOperationRequest accepts the separate, route-scoped agent credential.
// It never stands in for the owner credential: a configuration that sets both
// to the same value accepts neither as the agent's.
func (application *App) agentOperationRequest(request *http.Request) bool {
	secret := application.config.AgentOperationsToken
	if secret == "" || len(secret) < 32 {
		return false
	}
	if owner := application.config.AdminCLIToken; owner != "" {
		a, b := sha256.Sum256([]byte(secret)), sha256.Sum256([]byte(owner))
		if subtle.ConstantTimeCompare(a[:], b[:]) == 1 {
			return false
		}
	}
	if !validAdminToken(secret, request.Header.Get("Authorization")) {
		return false
	}
	allowed := agentOperationAllowed(request.Method, request.URL.Path)
	if request.Method != http.MethodGet && request.Method != http.MethodHead {
		reason := request.Header.Get(agentOperationsHeader)
		if len(reason) > 500 {
			reason = reason[:500]
		}
		application.logger.Info("agent operation", "method", request.Method, "path", request.URL.Path,
			"allowed", allowed, "reason", reason, "remote", request.RemoteAddr)
	}
	return allowed
}
