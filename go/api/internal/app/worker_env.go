package app

import (
	"os"
	"strings"
)

// Purpose-specific database URLs for the V3 role split (ADR 0006). When one is
// unset, its consumer keeps the API's DATABASE_URL.
const (
	workerDatabaseURLEnv = "MATCHFORGE_WORKER_DATABASE_URL"
	adminDatabaseURLEnv  = "MATCHFORGE_ADMIN_DATABASE_URL"
)

// workerEnvironment returns the environment for a Python worker process.
func workerEnvironment(fallbackDatabaseURL string) []string {
	return roleEnvironment(workerDatabaseURLEnv, fallbackDatabaseURL)
}

// adminEnvironment returns the environment for privileged maintenance children
// (manual backup), which need more than the API role may hold.
func adminEnvironment(fallbackDatabaseURL string) []string {
	return roleEnvironment(adminDatabaseURLEnv, fallbackDatabaseURL)
}

// roleEnvironment passes exactly one DATABASE_URL: the one configured for this
// purpose, else the fallback. No MATCHFORGE_*_DATABASE_URL is passed on, so a
// child never inherits credentials meant for another role.
func roleEnvironment(purposeEnv, fallbackDatabaseURL string) []string {
	databaseURL := fallbackDatabaseURL
	if configured := os.Getenv(purposeEnv); configured != "" {
		databaseURL = configured
	}
	inherited := os.Environ()
	env := make([]string, 0, len(inherited)+1)
	for _, entry := range inherited {
		name, _, _ := strings.Cut(entry, "=")
		if name == "DATABASE_URL" || (strings.HasPrefix(name, "MATCHFORGE_") && strings.HasSuffix(name, "_DATABASE_URL")) {
			continue
		}
		env = append(env, entry)
	}
	return append(env, "DATABASE_URL="+databaseURL)
}
