package app

import (
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"testing"
)

type adminActionEntry struct {
	Domain     string `json:"domain"`
	Class      string `json:"class"`
	Automation string `json:"automation"`
	Evidence   string `json:"evidence"`
}

type adminActionRegistry struct {
	Domains    map[string]string           `json:"domains"`
	Classes    map[string]string           `json:"classes"`
	Automation map[string]string           `json:"automation"`
	Evidence   map[string]string           `json:"evidence"`
	Routes     map[string]adminActionEntry `json:"routes"`
}

// Every state-changing administrative route must be classified in
// config/admin-action-registry.json before it ships: its owning Admin domain, risk
// class, automation eligibility and the evidence it records.
func TestAdminActionRegistryCoversEveryMutatingRoute(t *testing.T) {
	routes := mutatingAdminRoutes(t)
	registry := loadAdminActionRegistry(t)
	var missing, stale []string
	for route := range routes {
		if _, ok := registry.Routes[route]; !ok {
			missing = append(missing, route)
		}
	}
	for route, entry := range registry.Routes {
		if !routes[route] {
			stale = append(stale, route)
		}
		if problem := registry.invalid(entry); problem != "" {
			t.Errorf("%s: %s", route, problem)
		}
	}
	sort.Strings(missing)
	sort.Strings(stale)
	if len(missing) > 0 {
		t.Errorf("register these admin routes in config/admin-action-registry.json: %v", missing)
	}
	if len(stale) > 0 {
		t.Errorf("remove registry entries with no route: %v", stale)
	}
}

func mutatingAdminRoutes(t *testing.T) map[string]bool {
	t.Helper()
	source, err := os.ReadFile("app.go")
	if err != nil {
		t.Fatal(err)
	}
	pattern := regexp.MustCompile(`HandleFunc\("((?:POST|PUT|PATCH|DELETE) /v1/admin/[^"]+)"`)
	routes := map[string]bool{}
	for _, match := range pattern.FindAllSubmatch(source, -1) {
		routes[string(match[1])] = true
	}
	if len(routes) == 0 {
		t.Fatal("found no mutating admin routes in app.go")
	}
	return routes
}

func loadAdminActionRegistry(t *testing.T) adminActionRegistry {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "..", "config", "admin-action-registry.json"))
	if err != nil {
		t.Fatal(err)
	}
	var registry adminActionRegistry
	if err := json.Unmarshal(raw, &registry); err != nil {
		t.Fatal(err)
	}
	return registry
}

func (registry adminActionRegistry) invalid(entry adminActionEntry) string {
	if registry.Domains[entry.Domain] == "" || registry.Classes[entry.Class] == "" ||
		registry.Automation[entry.Automation] == "" || registry.Evidence[entry.Evidence] == "" {
		return "unknown domain, class, automation or evidence"
	}
	// Protected actions are never automated.
	if entry.Class == "PROTECTED" && entry.Automation == "AUTOMATIC" {
		return "a PROTECTED action cannot be AUTOMATIC"
	}
	return ""
}
