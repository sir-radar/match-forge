package app

import (
	"os"
	"strings"
)

// workerDatabaseURLEnv names the Python workers' own database URL (V3 R02 role
// split, ADR 0006). When it is unset, workers keep receiving the API's URL.
const workerDatabaseURLEnv = "MATCHFORGE_WORKER_DATABASE_URL"

// workerEnvironment returns the environment for a Python worker process. It
// replaces DATABASE_URL with the worker role's URL when one is configured, so a
// worker never inherits the API role's credentials, and it does not pass the
// worker URL variable on.
func workerEnvironment(fallbackDatabaseURL string) []string {
	databaseURL := fallbackDatabaseURL
	if worker := os.Getenv(workerDatabaseURLEnv); worker != "" {
		databaseURL = worker
	}
	inherited := os.Environ()
	env := make([]string, 0, len(inherited)+1)
	for _, entry := range inherited {
		if !strings.HasPrefix(entry, "DATABASE_URL=") && !strings.HasPrefix(entry, workerDatabaseURLEnv+"=") {
			env = append(env, entry)
		}
	}
	return append(env, "DATABASE_URL="+databaseURL)
}
