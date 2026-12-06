package app

import (
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"testing"
)

// Every state-changing administrative route must be classified in
// config/admin-action-registry.json before it ships: its owning Admin domain, risk
// class, automation eligibility and the evidence it records.
func TestAdminActionRegistryCoversEveryMutatingRoute(t *testing.T) {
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

	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "..", "config", "admin-action-registry.json"))
	if err != nil {
		t.Fatal(err)
	}
	var registry struct {
		Domains    map[string]string `json:"domains"`
		Classes    map[string]string `json:"classes"`
		Automation map[string]string `json:"automation"`
		Evidence   map[string]string `json:"evidence"`
		Routes     map[string]struct {
			Domain     string `json:"domain"`
			Class      string `json:"class"`
			Automation string `json:"automation"`
			Evidence   string `json:"evidence"`
		} `json:"routes"`
	}
	if err := json.Unmarshal(raw, &registry); err != nil {
		t.Fatal(err)
	}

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
		if registry.Domains[entry.Domain] == "" || registry.Classes[entry.Class] == "" ||
			registry.Automation[entry.Automation] == "" || registry.Evidence[entry.Evidence] == "" {
			t.Errorf("%s: unknown domain, class, automation or evidence %+v", route, entry)
		}
		// Protected actions are never automated, and an automatic route is never protected.
		if entry.Class == "PROTECTED" && entry.Automation == "AUTOMATIC" {
			t.Errorf("%s: a PROTECTED action cannot be AUTOMATIC", route)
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
