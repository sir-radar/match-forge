package app

import (
	"slices"
	"strings"
	"testing"
)

func TestWorkerEnvironmentUsesWorkerRoleWhenConfigured(t *testing.T) {
	t.Setenv("DATABASE_URL", "postgres://api@db/football")
	t.Setenv(workerDatabaseURLEnv, "")
	if env := workerEnvironment("postgres://api@db/football"); !slices.Contains(env, "DATABASE_URL=postgres://api@db/football") {
		t.Fatalf("unset worker URL must keep the API URL: %v", env)
	}
	t.Setenv(workerDatabaseURLEnv, "postgres://worker@db/football")
	env := workerEnvironment("postgres://api@db/football")
	var urls []string
	for _, entry := range env {
		if len(entry) >= 13 && entry[:13] == "DATABASE_URL=" {
			urls = append(urls, entry)
		}
		if len(entry) > len(workerDatabaseURLEnv) && entry[:len(workerDatabaseURLEnv)+1] == workerDatabaseURLEnv+"=" {
			t.Fatalf("worker URL variable must not be passed on")
		}
	}
	if !slices.Equal(urls, []string{"DATABASE_URL=postgres://worker@db/football"}) {
		t.Fatalf("worker must receive exactly the worker URL: %v", urls)
	}
}

func TestChildEnvironmentsNeverCarryAnotherRolesURL(t *testing.T) {
	t.Setenv("DATABASE_URL", "postgres://api@db/football")
	t.Setenv(workerDatabaseURLEnv, "postgres://worker@db/football")
	t.Setenv(adminDatabaseURLEnv, "postgres://admin@db/football")
	t.Setenv("MATCHFORGE_MIGRATION_DATABASE_URL", "postgres://migrate@db/football")
	for name, env := range map[string][]string{
		"postgres://worker@db/football": workerEnvironment("postgres://api@db/football"),
		"postgres://admin@db/football":  adminEnvironment("postgres://api@db/football"),
	} {
		var urls []string
		for _, entry := range env {
			if strings.Contains(entry, "postgres://") {
				urls = append(urls, entry)
			}
		}
		if !slices.Equal(urls, []string{"DATABASE_URL=" + name}) {
			t.Fatalf("child must receive only %s: %v", name, urls)
		}
	}
}
