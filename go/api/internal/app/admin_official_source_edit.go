package app

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"reflect"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgtype"
)

// Editing an existing official source (Admin → Data Sync → Official Sources →
// Edit source). An edit replaces the scope's editable configuration in one
// transaction under the caller's revision and records the complete before and
// after state as an immutable SOURCE_REVISED event, so earlier URLs stay in
// history and any recorded state can be restored. Snapshots, extractions, runs
// and result decisions are never rewritten. A changed resource is re-inspected
// by the existing OFFICIAL_SOURCES job; the edit itself never admits a scope.

// Resource roles. The first five are the catalog's resource kinds.
var officialResourceRoles = map[string]string{
	"FIXTURES_AND_RESULTS": "Fixtures and results",
	"FIXTURE_SCHEDULE":     "Fixture schedule",
	"MATCH_RESULTS":        "Match results",
	"STANDINGS":            "Standings",
	"MATCH_REPORT":         "Match reports",
	"CORRECTION_NOTICES":   "Correction notices",
	"ANNOUNCEMENT":         "Announcement or news page",
	"ARCHIVE":              "Results archive",
	"UNSPECIFIED":          "Not yet classified",
}

// officialFeedRoles are the roles that can carry match-level fixtures or results.
var officialFeedRoles = map[string]bool{"FIXTURES_AND_RESULTS": true, "FIXTURE_SCHEDULE": true, "MATCH_RESULTS": true, "ARCHIVE": true}

var (
	officialGenders          = map[string]bool{"": true, "MEN": true, "WOMEN": true, "MIXED": true}
	officialDescriptive      = regexp.MustCompile(`^[A-Z][A-Z0-9_]{0,39}$`)
	officialWomenToken       = regexp.MustCompile(`(?i)(women|womens|woman|ladies|female|girls|feminin|femenin|frauen|wnl|wfc)`)
	officialMaxResources     = 10
	officialMaxEvidenceLinks = 20
	errOfficialStale         = errors.New("stale revision")
	errOfficialJobActive     = errors.New("job active")
)

// Fields an Admin can never change: they identify the publisher and scope in
// snapshots, runs, lanes and result decisions.
var officialImmutableFields = []string{"publisher_code", "scope_code", "canonical_domain (follows the publisher website)", "origin"}

// officialResolve resolves resource hosts for the preview's network check.
// Tests replace it; the worker's reader re-checks every address at fetch time.
var officialResolve = func(ctx context.Context, host string) ([]netip.Addr, error) {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	return net.DefaultResolver.LookupNetIP(ctx, "ip", host)
}

type officialResourceLink struct {
	URL     string `json:"url"`
	Role    string `json:"role"`
	Primary bool   `json:"primary"`
	Note    string `json:"note,omitempty"`
}

// officialSourceState is everything the editor can change. Publisher fields are
// shared by every scope of the publisher.
type officialSourceState struct {
	PublisherName         string                 `json:"publisher_name"`
	Website               string                 `json:"website"`
	Region                string                 `json:"region"`
	CountryCode           string                 `json:"country_code"`
	TermsURL              string                 `json:"terms_url"`
	OwnershipEvidenceURLs []string               `json:"ownership_evidence_urls"`
	Name                  string                 `json:"name"`
	CompetitionType       string                 `json:"competition_type"`
	Gender                string                 `json:"gender"`
	AgeCategory           string                 `json:"age_category"`
	SeasonLabel           string                 `json:"season_label"`
	ScoreBasis            string                 `json:"score_basis"`
	AcquisitionMethod     string                 `json:"acquisition_method"`
	SourceCompetitionCode string                 `json:"source_competition_code"`
	CompetitionID         string                 `json:"competition_id"`
	Resources             []officialResourceLink `json:"resources"`
	EvidenceURLs          []string               `json:"evidence_urls"`
	KickoffTimezone       string                 `json:"kickoff_timezone"`
	TimezoneAuthority     string                 `json:"timezone_authority"`
	TimezoneEvidenceURL   string                 `json:"timezone_evidence_url"`
	Extraction            json.RawMessage        `json:"extraction"`
}

func (state officialSourceState) primary() officialResourceLink {
	for _, link := range state.Resources {
		if link.Primary {
			return link
		}
	}
	return officialResourceLink{}
}

// officialCanonicalURL lowercases the scheme and host and drops the default
// port, so the same resource is never registered twice under two spellings.
func officialCanonicalURL(raw string) (string, error) {
	value, err := officialHTTPS(strings.TrimSpace(raw))
	if err != nil {
		return "", err
	}
	value.Scheme, value.Host = "https", strings.ToLower(value.Hostname())
	if value.Path == "" {
		value.Path = "/"
	}
	return value.String(), nil
}

func officialCanonicalList(values []string, label string) ([]string, error) {
	result := []string{}
	for _, raw := range values {
		if strings.TrimSpace(raw) == "" {
			continue
		}
		link, err := officialCanonicalURL(raw)
		if err != nil {
			return nil, errors.New(label + " " + raw + ": " + err.Error())
		}
		if !slices.Contains(result, link) {
			result = append(result, link)
		}
	}
	return result, nil
}

// normalize trims and canonicalizes the state and reports the first field that
// can never be saved. Warnings that an Admin may accept come from officialIssues.
func (state *officialSourceState) normalize() error {
	trim := func(values ...*string) {
		for _, value := range values {
			*value = strings.TrimSpace(*value)
		}
	}
	trim(&state.PublisherName, &state.Website, &state.Region, &state.CountryCode, &state.TermsURL, &state.Name,
		&state.CompetitionType, &state.Gender, &state.AgeCategory, &state.SeasonLabel, &state.ScoreBasis,
		&state.AcquisitionMethod, &state.SourceCompetitionCode, &state.CompetitionID, &state.KickoffTimezone,
		&state.TimezoneAuthority, &state.TimezoneEvidenceURL)
	state.CountryCode = strings.ToUpper(state.CountryCode)
	// Each step reports the first field it cannot save, in the editor's order.
	steps := []func() error{state.normalizePublisher, state.normalizeScope, state.normalizeCodes,
		state.normalizeLinks, state.normalizeTimezone, state.normalizeExtraction}
	for _, step := range steps {
		if err := step(); err != nil {
			return err
		}
	}
	if state.OwnershipEvidenceURLs == nil {
		state.OwnershipEvidenceURLs = []string{}
	}
	return nil
}

func (state *officialSourceState) normalizePublisher() error {
	if state.PublisherName == "" || len(state.PublisherName) > 200 {
		return errors.New("Enter the publisher name (up to 200 characters)")
	}
	website, err := officialCanonicalURL(state.Website)
	if err != nil {
		return errors.New("Publisher website: " + err.Error())
	}
	state.Website = website
	if !officialRegions[state.Region] {
		return errors.New("Choose the organizer region")
	}
	if state.CountryCode != "" && !officialCountryCode.MatchString(state.CountryCode) {
		return errors.New("Country code must be two uppercase letters, for example BT")
	}
	if state.TermsURL != "" {
		if state.TermsURL, err = officialCanonicalURL(state.TermsURL); err != nil {
			return errors.New("Terms URL: " + err.Error())
		}
	}
	state.OwnershipEvidenceURLs, err = officialCanonicalList(state.OwnershipEvidenceURLs, "Ownership evidence")
	return err
}

func (state *officialSourceState) normalizeScope() error {
	if state.Name == "" || len(state.Name) > 200 {
		return errors.New("Enter the competition or scope name (up to 200 characters)")
	}
	if !officialGenders[state.Gender] {
		return errors.New("Gender must be MEN, WOMEN, MIXED or empty")
	}
	for label, value := range map[string]string{"Competition type": state.CompetitionType, "Age category": state.AgeCategory} {
		if value != "" && !officialDescriptive.MatchString(value) {
			return errors.New(label + " uses uppercase codes such as LEAGUE or SENIOR")
		}
	}
	if len(state.SeasonLabel) > 40 || len(state.AcquisitionMethod) > 200 {
		return errors.New("Keep the season under 40 and the acquisition route under 200 characters")
	}
	return nil
}

func (state *officialSourceState) normalizeCodes() error {
	if state.ScoreBasis != "" && !officialScoreBases[state.ScoreBasis] {
		return errors.New("Score basis must be REGULATION_90, EXTRA_TIME or PENALTY_SHOOTOUT")
	}
	if state.SourceCompetitionCode != "" && !officialSourceCompCode.MatchString(state.SourceCompetitionCode) {
		return errors.New("Source competition code may use letters, digits, dot, dash and underscore")
	}
	if state.CompetitionID != "" {
		var id pgtype.UUID
		if id.Scan(state.CompetitionID) != nil || !id.Valid {
			return errors.New("Competition ID must be a UUID")
		}
	}
	return nil
}

// normalizeLinks canonicalizes the resources, then the evidence links that are
// not already resources.
func (state *officialSourceState) normalizeLinks() error {
	seen, err := state.normalizeResources()
	if err != nil {
		return err
	}
	if state.EvidenceURLs, err = officialCanonicalList(state.EvidenceURLs, "Evidence link"); err != nil {
		return err
	}
	state.EvidenceURLs = slices.DeleteFunc(state.EvidenceURLs, func(link string) bool { return seen[link] })
	if len(state.EvidenceURLs)+len(state.OwnershipEvidenceURLs) > officialMaxEvidenceLinks {
		return errors.New("Add at most " + strconv.Itoa(officialMaxEvidenceLinks) + " evidence links")
	}
	return nil
}

func (state *officialSourceState) normalizeResources() (map[string]bool, error) {
	if len(state.Resources) == 0 || len(state.Resources) > officialMaxResources {
		return nil, errors.New("Give between 1 and " + strconv.Itoa(officialMaxResources) + " resource URLs")
	}
	primaries, seen := 0, map[string]bool{}
	for index := range state.Resources {
		link := &state.Resources[index]
		if err := link.normalize(index, seen); err != nil {
			return nil, err
		}
		if link.Primary {
			primaries++
		}
	}
	if primaries != 1 {
		return nil, errors.New("Mark exactly one resource as the primary resource that inspection and acquisition read")
	}
	return seen, nil
}

func (link *officialResourceLink) normalize(index int, seen map[string]bool) error {
	var err error
	link.Note = strings.TrimSpace(link.Note)
	if link.URL, err = officialCanonicalURL(link.URL); err != nil {
		return errors.New("Resource " + strconv.Itoa(index+1) + ": " + err.Error())
	}
	if seen[link.URL] {
		return errors.New("Resource " + link.URL + " is listed twice")
	}
	seen[link.URL] = true
	if _, known := officialResourceRoles[link.Role]; !known {
		return errors.New("Choose a purpose for resource " + link.URL)
	}
	if len(link.Note) > 200 {
		return errors.New("Keep resource notes under 200 characters")
	}
	return nil
}

func (state *officialSourceState) normalizeTimezone() error {
	if state.KickoffTimezone == "" {
		state.TimezoneAuthority, state.TimezoneEvidenceURL = "", ""
		return nil
	}
	if !validOfficialTimezone(state.KickoffTimezone) {
		return errors.New("Use an IANA timezone such as Asia/Thimphu")
	}
	if state.TimezoneAuthority == "" || len(state.TimezoneAuthority) > 200 {
		return errors.New("Name the authority that establishes the kickoff timezone")
	}
	var err error
	if state.TimezoneEvidenceURL, err = officialCanonicalURL(state.TimezoneEvidenceURL); err != nil {
		return errors.New("Timezone evidence link: " + err.Error())
	}
	return nil
}

func (state *officialSourceState) normalizeExtraction() error {
	if len(state.Extraction) == 0 || string(state.Extraction) == "null" {
		state.Extraction = nil
		return nil
	}
	if err := validOfficialExtraction(state.Extraction); err != nil {
		return err
	}
	var compact map[string]any
	if json.Unmarshal(state.Extraction, &compact) != nil {
		return errors.New("The extraction mapping must be a JSON object")
	}
	state.Extraction, _ = json.Marshal(compact)
	return nil
}

// --- Reading the current state -------------------------------------------------

type officialQuerier interface {
	QueryRow(ctx context.Context, sql string, args ...any) pgx.Row
}

type officialCurrent struct {
	State           officialSourceState
	Status          string
	Revision        int
	Adapter         *string
	CanonicalDomain string
	Interval        *int
	Active          bool
	ActiveRun       *string
	Snapshots       int
	Decisions       int
	PublisherScopes int
	TimezoneRaw     json.RawMessage
}

// readOfficialCurrent loads the editable state. With lock set it holds the scope
// and publisher rows until the transaction ends.
func readOfficialCurrent(ctx context.Context, db officialQuerier, publisher, scope string, lock bool) (officialCurrent, error) {
	var current officialCurrent
	var kinds, evidence []string
	var recorded, extraction json.RawMessage
	var primaryURL string
	query := `SELECT p.publisher_name, p.website, p.region, coalesce(p.country_code,''), coalesce(p.terms_url,''),
		p.ownership_evidence_urls, s.name, coalesce(s.competition_type,''), coalesce(s.gender,''),
		coalesce(s.age_category,''), coalesce(s.season_label,''), coalesce(s.score_basis,''),
		coalesce(s.acquisition_method,''), coalesce(s.source_competition_code,''), coalesce(s.competition_id::text,''),
		s.url, coalesce(s.resources,'{}'), s.evidence_urls, coalesce(s.kickoff_timezone,''),
		coalesce(s.kickoff_timezone_evidence->>'authority',''), coalesce(s.kickoff_timezone_evidence->>'evidence_url',''),
		s.kickoff_timezone_evidence, s.extraction, s.status, s.revision, s.adapter, p.canonical_domain, s.schedule_interval_hours,
		(SELECT e.details->'after'->'resources' FROM football.official_source_events e
		  WHERE e.publisher_code=s.publisher_code AND e.scope_code=s.scope_code AND e.action='SOURCE_REVISED'
		  ORDER BY e.event_id DESC LIMIT 1),
		(SELECT claim.run_id::text FROM football.product_sync_run_lane_claims claim
		  WHERE claim.lane='OFFICIAL_SOURCE:' || s.publisher_code || '/' || s.scope_code LIMIT 1),
		(SELECT count(*)::int FROM football.official_source_snapshots o WHERE o.publisher_code=s.publisher_code AND o.scope_code=s.scope_code),
		(SELECT count(*)::int FROM football.official_result_decisions d WHERE d.publisher_code=s.publisher_code AND d.scope_code=s.scope_code),
		(SELECT count(*)::int FROM football.official_source_scopes o WHERE o.publisher_code=s.publisher_code)
		FROM football.official_source_scopes s JOIN football.official_source_publishers p USING (publisher_code)
		WHERE s.publisher_code=$1 AND s.scope_code=$2`
	if lock {
		query += ` FOR UPDATE OF s, p`
	}
	state := &current.State
	err := db.QueryRow(ctx, query, publisher, scope).Scan(&state.PublisherName, &state.Website, &state.Region,
		&state.CountryCode, &state.TermsURL, &state.OwnershipEvidenceURLs, &state.Name, &state.CompetitionType,
		&state.Gender, &state.AgeCategory, &state.SeasonLabel, &state.ScoreBasis, &state.AcquisitionMethod,
		&state.SourceCompetitionCode, &state.CompetitionID, &primaryURL, &kinds, &evidence, &state.KickoffTimezone,
		&state.TimezoneAuthority, &state.TimezoneEvidenceURL, &current.TimezoneRaw, &extraction, &current.Status,
		&current.Revision, &current.Adapter, &current.CanonicalDomain, &current.Interval, &recorded, &current.ActiveRun,
		&current.Snapshots, &current.Decisions, &current.PublisherScopes)
	if err != nil {
		return current, err
	}
	current.Active = current.ActiveRun != nil
	if len(extraction) > 0 && string(extraction) != "null" {
		state.Extraction = extraction
	}
	// Stored values are canonicalized as an edit would save them, so an
	// unchanged field never shows up as a change.
	canonical := func(raw string) string {
		if value, err := officialCanonicalURL(raw); err == nil {
			return value
		}
		return raw
	}
	canonicalAll := func(values []string) []string {
		result := []string{}
		for _, value := range values {
			if value = canonical(value); !slices.Contains(result, value) {
				result = append(result, value)
			}
		}
		return result
	}
	state.Website, primaryURL = canonical(state.Website), canonical(primaryURL)
	if state.TermsURL != "" {
		state.TermsURL = canonical(state.TermsURL)
	}
	if state.TimezoneEvidenceURL != "" {
		state.TimezoneEvidenceURL = canonical(state.TimezoneEvidenceURL)
	}
	state.OwnershipEvidenceURLs = canonicalAll(state.OwnershipEvidenceURLs)
	state.Resources, state.EvidenceURLs = officialDeriveResources(primaryURL, kinds, canonicalAll(evidence), recorded)
	return current, nil
}

// officialDeriveResources rebuilds the resource list. The scope URL is always
// the primary resource; roles come from the latest recorded revision, or from
// the catalog's resource kinds for a scope that was never edited.
func officialDeriveResources(primaryURL string, kinds, evidence []string, recorded json.RawMessage) ([]officialResourceLink, []string) {
	var links []officialResourceLink
	if len(recorded) > 0 && string(recorded) != "null" {
		_ = json.Unmarshal(recorded, &links)
	}
	resources := []officialResourceLink{}
	primaryRole := officialKindsRole(kinds)
	for _, link := range links {
		if link.URL == primaryURL {
			primaryRole = link.Role
		}
	}
	resources = append(resources, officialResourceLink{URL: primaryURL, Role: primaryRole, Primary: true})
	for _, link := range links {
		if link.URL != primaryURL && slices.Contains(evidence, link.URL) {
			link.Primary = false
			resources = append(resources, link)
		}
	}
	others := []string{}
	for _, link := range evidence {
		if !slices.ContainsFunc(resources, func(item officialResourceLink) bool { return item.URL == link }) {
			others = append(others, link)
		}
	}
	return resources, others
}

func officialKindsRole(kinds []string) string {
	switch {
	case slices.Contains(kinds, "FIXTURE_SCHEDULE") && slices.Contains(kinds, "MATCH_RESULTS"):
		return "FIXTURES_AND_RESULTS"
	case len(kinds) == 1 && officialResourceRoles[kinds[0]] != "":
		return kinds[0]
	default:
		return "UNSPECIFIED"
	}
}

// --- Preview -------------------------------------------------------------------

type officialChange struct {
	Field  string `json:"field"`
	Label  string `json:"label"`
	Before any    `json:"before"`
	After  any    `json:"after"`
}

type officialIssue struct {
	Kind     string `json:"kind"`
	Severity string `json:"severity"` // BLOCKING or WARNING
	Field    string `json:"field,omitempty"`
	Message  string `json:"message"`
}

type officialImpact struct {
	StatusBefore    string `json:"status_before"`
	StatusAfter     string `json:"status_after"`
	Operation       string `json:"operation"` // inspect, reparse or none
	AdapterReset    bool   `json:"adapter_reset"`
	Schedule        string `json:"schedule"`
	Snapshots       int    `json:"snapshots_retained"`
	Decisions       int    `json:"result_decisions_retained"`
	PublisherScopes int    `json:"publisher_scopes_affected"`
	Summary         string `json:"summary"`
}

type officialEditPlan struct {
	Accepted     bool                `json:"accepted"`
	Revision     int                 `json:"revision"`
	NextRevision int                 `json:"next_revision"`
	Changes      []officialChange    `json:"changes"`
	Issues       []officialIssue     `json:"issues"`
	Impact       officialImpact      `json:"impact"`
	State        officialSourceState `json:"state"`
	RollbackTo   *int                `json:"rollback_to,omitempty"`
}

var officialFieldLabels = []struct{ field, label string }{
	{"publisher_name", "Publisher name"}, {"website", "Publisher website"}, {"region", "Organizer region"},
	{"country_code", "Country"}, {"terms_url", "Terms of use"}, {"ownership_evidence_urls", "Ownership evidence"},
	{"name", "Competition or scope name"}, {"competition_type", "Competition type"}, {"gender", "Gender"},
	{"age_category", "Age category"}, {"season_label", "Season"}, {"score_basis", "Result score basis"},
	{"acquisition_method", "Acquisition route"}, {"source_competition_code", "Source competition code"},
	{"competition_id", "Mapped MatchForge competition"}, {"resources", "Resource URLs"},
	{"evidence_urls", "Evidence links"}, {"kickoff_timezone", "Kickoff timezone"},
	{"timezone_authority", "Timezone authority"}, {"timezone_evidence_url", "Timezone evidence"},
	{"extraction", "Extraction mapping"},
}

var officialPublisherFields = map[string]bool{"publisher_name": true, "website": true, "region": true, "country_code": true, "terms_url": true, "ownership_evidence_urls": true}

// officialVerificationFields need re-inspection: they decide what is read and how it is parsed or mapped.
var officialVerificationFields = map[string]bool{"resources": true, "extraction": true, "source_competition_code": true, "competition_id": true, "score_basis": true, "season_label": true}

func officialStateMap(state officialSourceState) map[string]any {
	encoded, _ := json.Marshal(state)
	var result map[string]any
	_ = json.Unmarshal(encoded, &result)
	return result
}

func officialDiff(before, after officialSourceState) []officialChange {
	left, right := officialStateMap(before), officialStateMap(after)
	changes := []officialChange{}
	for _, item := range officialFieldLabels {
		if !reflect.DeepEqual(left[item.field], right[item.field]) {
			changes = append(changes, officialChange{Field: item.field, Label: item.label, Before: left[item.field], After: right[item.field]})
		}
	}
	return changes
}

func officialChanged(changes []officialChange, fields map[string]bool) bool {
	return slices.ContainsFunc(changes, func(change officialChange) bool { return fields[change.Field] })
}

// officialPlanImpact decides the status, job and schedule effect of a change set.
func officialPlanImpact(current officialCurrent, changes []officialChange) officialImpact {
	impact := officialImpact{StatusBefore: current.Status, StatusAfter: current.Status, Operation: "none",
		Snapshots: current.Snapshots, Decisions: current.Decisions}
	if officialChanged(changes, officialPublisherFields) {
		impact.PublisherScopes = current.PublisherScopes
	}
	impact.plan(current, changes)
	impact.Schedule = officialSchedule(current, impact.StatusAfter)
	return impact
}

// officialResourceChanged: the primary resource or the extraction mapping changed.
func officialResourceChanged(changes []officialChange) bool {
	return slices.ContainsFunc(changes, func(change officialChange) bool {
		if change.Field == "extraction" {
			return true
		}
		return change.Field == "resources" && officialPrimaryOf(change.Before) != officialPrimaryOf(change.After)
	})
}

func officialTimezoneChanged(changes []officialChange) bool {
	return slices.ContainsFunc(changes, func(change officialChange) bool {
		return strings.HasPrefix(change.Field, "kickoff_") || strings.HasPrefix(change.Field, "timezone_")
	})
}

// officialFrozen statuses keep their status through an edit until reopened.
var officialFrozen = map[string]bool{"REJECTED": true, "RETIRED": true, "BLOCKED": true}

func (impact *officialImpact) plan(current officialCurrent, changes []officialChange) {
	frozen := officialFrozen[current.Status]
	verification := officialChanged(changes, officialVerificationFields)
	switch {
	case len(changes) == 0:
		impact.Summary = "Nothing changes."
	case frozen && verification:
		impact.Summary = "The scope stays " + current.Status + ". Reopen it to inspect the revised resource."
	case verification:
		impact.StatusAfter, impact.Operation = "INSPECTION_REQUIRED", "inspect"
		impact.AdapterReset = officialResourceChanged(changes) && current.Adapter != nil
		impact.Summary = "Re-inspection starts after saving. It records an evidence-backed status; the scope is admitted again only if a supported adapter parses fixtures for the mapped competition."
	case officialTimezoneChanged(changes) && !frozen:
		impact.Operation = "reparse"
		impact.Summary = "Retained snapshots are re-extracted under the new kickoff timezone; earlier extractions are kept."
	default:
		impact.Summary = "Descriptive metadata only. Status, schedule and evidence are unchanged; no job runs."
	}
}

func officialSchedule(current officialCurrent, statusAfter string) string {
	switch {
	case officialRunnable[current.Status] && statusAfter != current.Status:
		interval := 24
		if current.Interval != nil {
			interval = *current.Interval
		}
		return "Scheduled acquisition stops until re-inspection admits the scope again; it then resumes every " + strconv.Itoa(interval) + " hours."
	case current.Status == "ENABLED":
		return "Scheduled acquisition continues unchanged."
	default:
		return "Not scheduled."
	}
}

func officialPrimaryOf(value any) string {
	links, _ := value.([]any)
	for _, item := range links {
		link, _ := item.(map[string]any)
		if primary, _ := link["primary"].(bool); primary {
			text, _ := link["url"].(string)
			return text
		}
	}
	return ""
}

func officialHostWithin(host, domain string) bool {
	host = strings.TrimPrefix(strings.ToLower(host), "www.")
	return host == domain || strings.HasSuffix(host, "."+domain)
}

func officialPublicAddress(address netip.Addr) bool {
	address = address.Unmap()
	return address.IsGlobalUnicast() && !address.IsPrivate() && !address.IsLoopback() && !address.IsLinkLocalUnicast() &&
		!netip.MustParsePrefix("100.64.0.0/10").Contains(address) && !netip.MustParsePrefix("192.0.0.0/24").Contains(address) &&
		!netip.MustParsePrefix("198.18.0.0/15").Contains(address) && !netip.MustParsePrefix("fc00::/7").Contains(address)
}

// officialFound runs a single-row lookup: found, not found, or a database error.
func officialFound(row pgx.Row, destination ...any) (bool, error) {
	err := row.Scan(destination...)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	return err == nil, err
}

type officialIssueCheck struct {
	ctx              context.Context
	db               officialQuerier
	publisher, scope string
	current          officialCurrent
	next             officialSourceState
	primary          officialResourceLink
	website          *url.URL
	domain           string
	issues           []officialIssue
}

func (check *officialIssueCheck) add(kind, severity, field, message string) {
	check.issues = append(check.issues, officialIssue{Kind: kind, Severity: severity, Field: field, Message: message})
}

// officialIssues runs the checks a valid state still needs: duplicates,
// ownership, relevance and the network destination of every new resource host.
func officialIssues(ctx context.Context, db officialQuerier, publisher, scope string, current officialCurrent, next officialSourceState) ([]officialIssue, error) {
	website, _ := url.Parse(next.Website)
	check := &officialIssueCheck{ctx: ctx, db: db, publisher: publisher, scope: scope, current: current, next: next,
		primary: next.primary(), website: website, domain: officialDomain(website), issues: []officialIssue{}}
	for _, step := range []func() error{check.duplicates, check.competition, check.publisherDomain} {
		if err := step(); err != nil {
			return nil, err
		}
	}
	check.hosts()
	check.relevance()
	if current.Active {
		check.add("JOB_ACTIVE", "BLOCKING", "", "A job for this scope is queued or running; save after it finishes")
	}
	return check.issues, nil
}

func (check *officialIssueCheck) duplicates() error {
	var duplicate, owner string
	found, err := officialFound(check.db.QueryRow(check.ctx, `SELECT scope_code FROM football.official_source_scopes
		WHERE publisher_code=$1 AND scope_code<>$2 AND lower(name)=lower($3) AND coalesce(season_label,'')=$4 LIMIT 1`,
		check.publisher, check.scope, check.next.Name, check.next.SeasonLabel), &duplicate)
	if err != nil {
		return err
	}
	if found {
		check.add("DUPLICATE_SCOPE", "BLOCKING", "name", check.publisher+"/"+duplicate+" already registers this competition and season; edit that scope instead")
	}
	found, err = officialFound(check.db.QueryRow(check.ctx, `SELECT publisher_code || '/' || scope_code FROM football.official_source_scopes
		WHERE url=$1 AND NOT (publisher_code=$2 AND scope_code=$3) LIMIT 1`, check.primary.URL, check.publisher, check.scope), &owner)
	if found {
		check.add("DUPLICATE_RESOURCE", "WARNING", "resources", "The primary resource is also the primary resource of "+owner+"; confirm it really covers this competition")
	}
	return err
}

func (check *officialIssueCheck) competition() error {
	id := check.next.CompetitionID
	if id == "" || id == check.current.State.CompetitionID {
		return nil
	}
	var owner string
	found, err := officialFound(check.db.QueryRow(check.ctx, `SELECT publisher_code || '/' || scope_code FROM football.official_source_scopes
		WHERE competition_id::text=$1 AND NOT (publisher_code=$2 AND scope_code=$3) LIMIT 1`, id, check.publisher, check.scope), &owner)
	if err != nil {
		return err
	}
	if found {
		check.add("DUPLICATE_COMPETITION", "WARNING", "competition_id", "This competition is already mapped from "+owner)
	}
	var exists bool
	if err = check.db.QueryRow(check.ctx, `SELECT EXISTS (SELECT 1 FROM football.product_competitions WHERE competition_id::text=$1)`, id).Scan(&exists); err != nil {
		return err
	}
	if !exists {
		check.add("UNKNOWN_COMPETITION", "BLOCKING", "competition_id", "No MatchForge competition has this ID")
	}
	return nil
}

func (check *officialIssueCheck) publisherDomain() error {
	domain, previous := check.domain, check.current.CanonicalDomain
	if domain == previous {
		return nil
	}
	var owner string
	found, err := officialFound(check.db.QueryRow(check.ctx, `SELECT publisher_code FROM football.official_source_publishers WHERE canonical_domain=$1 AND publisher_code<>$2`,
		domain, check.publisher), &owner)
	if err != nil {
		return err
	}
	if found {
		check.add("DUPLICATE_PUBLISHER", "BLOCKING", "website", domain+" already belongs to publisher "+owner+"; one publisher per domain")
	}
	check.add("PUBLISHER_DOMAIN", "WARNING", "website", "The publisher's canonical domain changes from "+previous+" to "+domain+" for all its scopes")
	return nil
}

// hosts checks ownership of every resource and the public DNS of each new host.
func (check *officialIssueCheck) hosts() {
	known := map[string]bool{}
	for _, link := range check.current.State.Resources {
		known[link.URL] = true
	}
	hosts := map[string]bool{}
	for _, link := range check.next.Resources {
		parsed, _ := url.Parse(link.URL)
		if !officialHostWithin(parsed.Hostname(), check.domain) {
			check.add("OWNERSHIP", "WARNING", "resources", link.URL+" is not on the publisher's domain "+check.domain+
				". Inspection reads it, but it does not prove the publisher's ownership; add official ownership evidence.")
		}
		if !known[link.URL] {
			hosts[parsed.Hostname()] = true
		}
	}
	if check.next.Website != check.current.State.Website {
		hosts[check.website.Hostname()] = true
	}
	for host := range hosts {
		check.network(host)
	}
}

func (check *officialIssueCheck) network(host string) {
	addresses, err := officialResolve(check.ctx, host)
	switch {
	case err != nil || len(addresses) == 0:
		check.add("NETWORK", "BLOCKING", "resources", host+" does not resolve in public DNS; check the address")
	case !slices.ContainsFunc(addresses, officialPublicAddress):
		check.add("NETWORK", "BLOCKING", "resources", host+" resolves only to private or reserved addresses; official sources must be public")
	case slices.ContainsFunc(addresses, func(address netip.Addr) bool { return !officialPublicAddress(address) }):
		check.add("NETWORK", "WARNING", "resources", host+" also resolves to non-public addresses; the reader refuses those at fetch time")
	}
}

func (check *officialIssueCheck) relevance() {
	next, primary := check.next, check.primary
	if !officialFeedRoles[primary.Role] {
		check.add("RESOURCE_ROLE", "WARNING", "resources", "The primary resource is marked "+officialResourceRoles[primary.Role]+
			". Only fixture, result or archive pages can carry match-level data; inspection will verify, and a page without fixtures stays Adapter required.")
	}
	for _, link := range next.Resources {
		if !officialFeedRoles[link.Role] {
			continue
		}
		women := officialWomenToken.MatchString(link.URL)
		switch {
		case next.Gender == "WOMEN" && !women:
			check.add("RELEVANCE", "WARNING", "resources", link.URL+" does not name a women's competition. Do not use a men's feed as women's evidence; confirm it covers this competition.")
		case next.Gender == "MEN" && women:
			check.add("RELEVANCE", "WARNING", "resources", link.URL+" looks like a women's competition page, but this scope is for men.")
		}
	}
	if check.current.State.Gender != "" && next.Gender != check.current.State.Gender {
		check.add("RELEVANCE", "WARNING", "gender", "Changing the gender relabels this scope; earlier snapshots keep the gender they were acquired under in the revision history.")
	}
}

// --- Saving --------------------------------------------------------------------

type officialEditInput struct {
	Preview    bool                `json:"preview"`
	Revision   int                 `json:"revision"`
	State      officialSourceState `json:"state"`
	RollbackTo *int                `json:"rollback_to"`
	Note       string              `json:"note"`
}

func (application *App) officialSourceEdit(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, runner, ok := application.officialSourceStore()
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	publisher, scope := request.PathValue("publisher"), request.PathValue("scope")
	input, ok := application.officialEditInput(response, request, publisher, scope)
	if !ok {
		return
	}
	actor := "OWNER"
	if input.Preview {
		actor = adminInitiator(request)
	}
	plan, current, err := store.applyOfficialEdit(request.Context(), publisher, scope, input, actor)
	if err != nil {
		application.officialEditError(response, err, current)
		return
	}
	if input.Preview || !plan.Accepted {
		status := http.StatusOK
		if !plan.Accepted && !input.Preview {
			status = http.StatusConflict
		}
		application.writeJSON(response, status, map[string]any{"plan": plan})
		return
	}
	application.writeJSON(response, http.StatusOK, officialSavedBody(request.Context(), runner, plan, publisher, scope, actor))
}

// officialSavedBody starts the re-inspection or reparse a saved edit needs.
func officialSavedBody(ctx context.Context, runner *CommandSyncRunner, plan officialEditPlan, publisher, scope, actor string) map[string]any {
	body := map[string]any{"plan": plan, "status": plan.Impact.StatusAfter, "revision": plan.NextRevision}
	if plan.Impact.Operation != "none" && len(plan.Changes) > 0 {
		run, startErr := runner.Start(ctx, SyncRequest{
			Type: SyncOfficialSources, ExternalOperation: plan.Impact.Operation, ExternalSource: publisher,
			OfficialScope: scope, Initiator: actor,
		})
		if startErr == nil {
			body["run"] = run
		} else {
			body["run_error"] = "Saved, but re-inspection did not start: " + startErr.Error() + ". The scheduler inspects it automatically."
		}
	}
	return body
}

// officialEditInput decodes and validates the request; it has responded when ok is false.
func (application *App) officialEditInput(response http.ResponseWriter, request *http.Request, publisher, scope string) (officialEditInput, bool) {
	var input officialEditInput
	if !officialCode.MatchString(publisher) || !officialCode.MatchString(scope) {
		application.publicError(response, http.StatusBadRequest, "Invalid official source")
		return input, false
	}
	if !application.decodeResolution(response, request, &input) {
		return input, false
	}
	if len(input.Note) > 1000 {
		application.publicError(response, http.StatusBadRequest, "Keep the note under 1000 characters")
		return input, false
	}
	if input.RollbackTo == nil {
		if err := input.State.normalize(); err != nil {
			application.publicError(response, http.StatusBadRequest, err.Error())
			return input, false
		}
	}
	if !input.Preview && !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "Unlock owner actions to continue", false, "")
		return input, false
	}
	return input, true
}

func (application *App) officialEditError(response http.ResponseWriter, err error, current officialCurrent) {
	var pgError *pgconn.PgError
	var invalid officialInvalidState
	switch {
	case errors.Is(err, pgx.ErrNoRows):
		application.publicError(response, http.StatusNotFound, "Official source or revision not found")
	case errors.Is(err, errOfficialStale):
		application.writeJSON(response, http.StatusConflict, map[string]any{"code": "stale_revision", "current_revision": current.Revision,
			"error": "This source changed since you opened it (now revision " + strconv.Itoa(current.Revision) + "). Reload to see the latest values, then edit again."})
	case errors.Is(err, errOfficialJobActive):
		body := map[string]any{"code": "job_active", "error": "A job for this scope is queued or running; save after it finishes"}
		if current.ActiveRun != nil {
			body["active_run"] = map[string]string{"run_id": *current.ActiveRun}
		}
		application.writeJSON(response, http.StatusConflict, body)
	case errors.As(err, &invalid):
		application.publicError(response, http.StatusBadRequest, invalid.Error())
	case errors.As(err, &pgError) && officialRegistryRefusal[pgError.Code]:
		application.publicError(response, http.StatusConflict, "The registry refused this change: "+pgError.Message)
	default:
		application.respondProduct(response, nil, err)
	}
}

// officialRegistryRefusal: check, unique and foreign-key violations the registry reports to the editor.
var officialRegistryRefusal = map[string]bool{"23514": true, "23505": true, "23503": true}

type officialInvalidState struct{ message string }

func (err officialInvalidState) Error() string { return err.message }

// applyOfficialEdit validates the change under row locks, then (unless
// previewing) writes it, bumps the revision and records the full before and
// after state. A rollback restores a recorded state as a new revision.
func (store *PostgresProductStore) applyOfficialEdit(ctx context.Context, publisher, scope string, input officialEditInput, actor string) (officialEditPlan, officialCurrent, error) {
	plan := officialEditPlan{Changes: []officialChange{}, Issues: []officialIssue{}}
	transaction, err := store.pool.Begin(ctx)
	if err != nil {
		return plan, officialCurrent{}, err
	}
	defer func() { _ = transaction.Rollback(ctx) }()
	current, err := readOfficialCurrent(ctx, transaction, publisher, scope, true)
	if err != nil {
		return plan, current, err
	}
	if err = officialEditAllowed(current, input); err != nil {
		return plan, current, err
	}
	next, err := officialEditTarget(ctx, transaction, publisher, scope, input, &plan)
	if err != nil {
		return plan, current, err
	}
	if err = plan.evaluate(ctx, transaction, publisher, scope, current, next); err != nil {
		return plan, current, err
	}
	if input.Preview || !plan.Accepted {
		return plan, current, nil
	}
	if err = writeOfficialEdit(ctx, transaction, publisher, scope, current, next, plan, actor, input.Note); err != nil {
		return plan, current, err
	}
	return plan, current, transaction.Commit(ctx)
}

func officialEditAllowed(current officialCurrent, input officialEditInput) error {
	if input.Revision != current.Revision {
		return errOfficialStale
	}
	if current.Active && !input.Preview {
		return errOfficialJobActive
	}
	return nil
}

// officialEditTarget is the submitted state, or the recorded state a rollback restores.
func officialEditTarget(ctx context.Context, db officialQuerier, publisher, scope string, input officialEditInput, plan *officialEditPlan) (officialSourceState, error) {
	if input.RollbackTo == nil {
		return input.State, nil
	}
	next, err := officialRecordedState(ctx, db, publisher, scope, *input.RollbackTo)
	if err != nil {
		return next, err
	}
	if err = next.normalize(); err != nil {
		return next, officialInvalidState{"Revision " + strconv.Itoa(*input.RollbackTo) + " cannot be restored: " + err.Error()}
	}
	plan.RollbackTo = input.RollbackTo
	return next, nil
}

func (plan *officialEditPlan) evaluate(ctx context.Context, db officialQuerier, publisher, scope string, current officialCurrent, next officialSourceState) error {
	var err error
	plan.Revision, plan.NextRevision, plan.State = current.Revision, current.Revision+1, next
	plan.Changes = officialDiff(current.State, next)
	plan.Impact = officialPlanImpact(current, plan.Changes)
	if plan.Issues, err = officialIssues(ctx, db, publisher, scope, current, next); err != nil {
		return err
	}
	plan.Accepted = len(plan.Changes) > 0 && !slices.ContainsFunc(plan.Issues, func(issue officialIssue) bool { return issue.Severity == "BLOCKING" })
	if len(plan.Changes) == 0 {
		plan.Issues = append(plan.Issues, officialIssue{Kind: "NO_CHANGE", Severity: "BLOCKING", Message: "Nothing to save; the values match the current revision"})
	}
	return nil
}

// officialRecordedState returns the state recorded for a revision: the after
// state of the edit that produced it, or the before state of the edit that left it.
func officialRecordedState(ctx context.Context, db officialQuerier, publisher, scope string, revision int) (officialSourceState, error) {
	var raw json.RawMessage
	err := db.QueryRow(ctx, `SELECT CASE WHEN (details->>'revision_to')::int=$3 THEN details->'after' ELSE details->'before' END
		FROM football.official_source_events
		WHERE publisher_code=$1 AND scope_code=$2 AND action='SOURCE_REVISED'
		  AND ((details->>'revision_to')::int=$3 OR (details->>'revision_from')::int=$3)
		ORDER BY event_id DESC LIMIT 1`, publisher, scope, revision).Scan(&raw)
	if err != nil {
		return officialSourceState{}, err
	}
	var state officialSourceState
	if err = json.Unmarshal(raw, &state); err != nil {
		return state, err
	}
	return state, nil
}

func writeOfficialEdit(ctx context.Context, transaction pgx.Tx, publisher, scope string, current officialCurrent, next officialSourceState, plan officialEditPlan, actor, note string) error {
	if officialChanged(plan.Changes, officialPublisherFields) {
		if err := writeOfficialPublisher(ctx, transaction, publisher, scope, next, plan, actor, note); err != nil {
			return err
		}
	}
	kinds, evidence := officialScopeLinks(next)
	var extraction any
	if next.Extraction != nil {
		extraction = next.Extraction
	}
	status, reasonCode := current.Status, ""
	reason := ""
	if plan.Impact.StatusAfter != current.Status {
		status, reasonCode = plan.Impact.StatusAfter, "SOURCE_REVISED"
		reason = "Revised by Admin (revision " + strconv.Itoa(plan.NextRevision) + "). Re-inspection verifies the resource, format and mapping before acquisition."
	}
	if _, err := transaction.Exec(ctx, `SELECT football.official_source_admin_edit_scope(
		$1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21)`,
		publisher, scope, next.Name, nullable(next.CompetitionType), nullable(next.Gender), nullable(next.AgeCategory),
		nullable(next.SeasonLabel), nullable(next.ScoreBasis), nullable(next.AcquisitionMethod), nullable(next.SourceCompetitionCode),
		nullable(next.CompetitionID), next.primary().URL, kinds, evidence, nullable(next.KickoffTimezone),
		officialTimezoneEvidence(current, next, actor, note), extraction,
		plan.Impact.AdapterReset, status, reasonCode, reason); err != nil {
		return err
	}
	message, details := officialRevisionEvent(current, next, plan)
	return recordOfficialEvent(ctx, transaction, publisher, scope, "SOURCE_REVISED", current.Status, status, actor,
		strings.TrimSpace(message+". "+note), details)
}

func writeOfficialPublisher(ctx context.Context, transaction pgx.Tx, publisher, scope string, next officialSourceState, plan officialEditPlan, actor, note string) error {
	website, _ := url.Parse(next.Website)
	// The worker owns the registry tables (V3 R13); Admin writes through owner routines.
	if _, err := transaction.Exec(ctx, `SELECT football.official_source_admin_edit_publisher($1,$2,$3,$4,$5,$6,$7,$8)`, publisher, next.PublisherName, next.Website, officialDomain(website), next.Region,
		nullable(next.CountryCode), nullable(next.TermsURL), next.OwnershipEvidenceURLs); err != nil {
		return err
	}
	// Catalog reconciliation leaves a publisher alone once this event exists.
	fields := []string{}
	for _, change := range plan.Changes {
		if officialPublisherFields[change.Field] {
			fields = append(fields, change.Field)
		}
	}
	return recordOfficialEvent(ctx, transaction, publisher, "", "PUBLISHER_EDITED", "", "", actor,
		strings.TrimSpace("Admin edited the publisher via "+scope+". "+note), map[string]any{"fields": fields, "scope": scope})
}

// officialScopeLinks returns the sorted resource kinds and every evidence link.
func officialScopeLinks(next officialSourceState) ([]string, []string) {
	kinds := []string{}
	evidence := []string{}
	for _, link := range next.Resources {
		if link.Role != "UNSPECIFIED" && !slices.Contains(kinds, link.Role) {
			kinds = append(kinds, link.Role)
		}
		evidence = append(evidence, link.URL)
	}
	slices.Sort(kinds)
	return kinds, append(evidence, next.EvidenceURLs...)
}

// officialTimezoneEvidence keeps the recorded evidence when nothing about the timezone changed.
func officialTimezoneEvidence(current officialCurrent, next officialSourceState, actor, note string) any {
	switch {
	case next.KickoffTimezone == "":
		return nil
	case next.KickoffTimezone == current.State.KickoffTimezone && next.TimezoneAuthority == current.State.TimezoneAuthority &&
		next.TimezoneEvidenceURL == current.State.TimezoneEvidenceURL:
		return current.TimezoneRaw
	default:
		return map[string]any{"authority": next.TimezoneAuthority, "evidence_url": next.TimezoneEvidenceURL,
			"recorded_by": actor, "note": strings.TrimSpace(note), "recorded_at": time.Now().UTC().Format(time.RFC3339)}
	}
}

func officialRevisionEvent(current officialCurrent, next officialSourceState, plan officialEditPlan) (string, map[string]any) {
	kind := "EDIT"
	message := "Admin edited the source"
	if plan.RollbackTo != nil {
		kind = "ROLLBACK"
		message = "Admin restored revision " + strconv.Itoa(*plan.RollbackTo)
	}
	fields := make([]string, 0, len(plan.Changes))
	for _, change := range plan.Changes {
		fields = append(fields, change.Label)
	}
	details := map[string]any{"kind": kind, "revision_from": current.Revision, "revision_to": plan.NextRevision,
		"before": current.State, "after": next, "changes": plan.Changes, "issues": plan.Issues, "operation": plan.Impact.Operation}
	if plan.RollbackTo != nil {
		details["rolled_back_to"] = *plan.RollbackTo
	}
	return message + " (" + strings.Join(fields, ", ") + ")", details
}

// --- Workspace guidance ------------------------------------------------------------

type officialReadiness struct {
	Key    string `json:"key"`
	Label  string `json:"label"`
	Done   bool   `json:"done"`
	Detail string `json:"detail"`
}

type officialNextStep struct {
	Code   string `json:"code"`
	Title  string `json:"title"`
	Detail string `json:"detail"`
	Action string `json:"action"` // edit, inspect, map, enable, resume, reopen, mapping or none
	Tab    string `json:"tab"`
}

type officialSuggestion struct {
	URL    string `json:"url"`
	Label  string `json:"label"`
	Role   string `json:"role"`
	Reason string `json:"reason"`
	Source string `json:"source"`
}

type officialRevision struct {
	EventID      int64            `json:"event_id"`
	Kind         string           `json:"kind"`
	RevisionFrom int              `json:"revision_from"`
	RevisionTo   int              `json:"revision_to"`
	RolledBackTo *int             `json:"rolled_back_to,omitempty"`
	Actor        string           `json:"actor"`
	Reason       string           `json:"reason"`
	RecordedAt   time.Time        `json:"recorded_at"`
	Changes      []officialChange `json:"changes"`
}

type officialWorkspace struct {
	State      officialSourceState  `json:"state"`
	Readiness  []officialReadiness  `json:"readiness"`
	Next       officialNextStep     `json:"next_action"`
	Suggest    []officialSuggestion `json:"suggestions"`
	Revisions  []officialRevision   `json:"revisions"`
	Roles      map[string]string    `json:"resource_roles"`
	Immutable  []string             `json:"immutable_fields"`
	ActiveRun  *string              `json:"active_run_id"`
	Revision   int                  `json:"revision"`
	DomainNote string               `json:"canonical_domain"`
}

func (store *PostgresProductStore) officialWorkspace(ctx context.Context, publisher, scope string, reasonCode string, inspection map[string]any) (officialWorkspace, error) {
	current, err := readOfficialCurrent(ctx, store.pool, publisher, scope, false)
	if err != nil {
		return officialWorkspace{}, err
	}
	workspace := officialWorkspace{State: current.State, Roles: officialResourceRoles, Immutable: officialImmutableFields,
		ActiveRun: current.ActiveRun, Revision: current.Revision, DomainNote: current.CanonicalDomain}
	var hasEvidence bool
	if err = store.pool.QueryRow(ctx, `SELECT cardinality(s.evidence_urls) > 0 OR cardinality(p.ownership_evidence_urls) > 0
		FROM football.official_source_scopes s JOIN football.official_source_publishers p USING (publisher_code)
		WHERE s.publisher_code=$1 AND s.scope_code=$2`, publisher, scope).Scan(&hasEvidence); err != nil {
		return workspace, err
	}
	workspace.Readiness = officialReadinessFor(current, inspection, hasEvidence)
	workspace.Next = officialNextFor(current, reasonCode, inspection)
	workspace.Suggest = officialSuggestionsFor(current, inspection)
	rows, err := store.pool.Query(ctx, `SELECT event_id, actor, reason, recorded_at, details
		FROM football.official_source_events WHERE publisher_code=$1 AND scope_code=$2 AND action='SOURCE_REVISED'
		ORDER BY event_id DESC LIMIT 50`, publisher, scope)
	if err != nil {
		return workspace, err
	}
	defer rows.Close()
	workspace.Revisions = []officialRevision{}
	for rows.Next() {
		var revision officialRevision
		var details struct {
			Kind         string           `json:"kind"`
			RevisionFrom int              `json:"revision_from"`
			RevisionTo   int              `json:"revision_to"`
			RolledBackTo *int             `json:"rolled_back_to"`
			Changes      []officialChange `json:"changes"`
		}
		var raw json.RawMessage
		if err = rows.Scan(&revision.EventID, &revision.Actor, &revision.Reason, &revision.RecordedAt, &raw); err != nil {
			return workspace, err
		}
		if json.Unmarshal(raw, &details) == nil {
			revision.Kind, revision.RevisionFrom, revision.RevisionTo = details.Kind, details.RevisionFrom, details.RevisionTo
			revision.RolledBackTo, revision.Changes = details.RolledBackTo, details.Changes
		}
		workspace.Revisions = append(workspace.Revisions, revision)
	}
	return workspace, rows.Err()
}

func officialInspectionText(inspection map[string]any, key string) string {
	value, _ := inspection[key].(string)
	return value
}

func officialReadinessFor(current officialCurrent, inspection map[string]any, hasEvidence bool) []officialReadiness {
	access := officialInspectionText(inspection, "access")
	adapter := current.Adapter != nil
	items := []officialReadiness{
		{Key: "resource", Label: "Primary resource is readable", Done: access == "OK"},
		{Key: "adapter", Label: "A supported adapter parses its fixtures", Done: adapter},
		{Key: "competition", Label: "Mapped to a MatchForge competition", Done: current.State.CompetitionID != ""},
		{Key: "score_basis", Label: "Result score basis recorded", Done: current.State.ScoreBasis != ""},
		{Key: "evidence", Label: "Official evidence recorded", Done: hasEvidence},
		{Key: "schedule", Label: "Acquired on a schedule", Done: current.Status == "ENABLED"},
	}
	switch {
	case inspection == nil:
		items[0].Detail = "Not inspected yet"
	case access != "OK":
		items[0].Detail = officialInspectionText(inspection, "message")
	default:
		items[0].Detail = officialInspectionText(inspection, "content_type")
	}
	if adapter {
		items[1].Detail = *current.Adapter
	} else if inspection != nil && access == "OK" {
		items[1].Detail = "No supported adapter parsed fixtures from the last inspection"
	}
	if current.Status == "ENABLED" && current.Interval != nil {
		items[5].Detail = "Every " + strconv.Itoa(*current.Interval) + " hours"
	}
	return items
}

// officialFixedSteps are the next steps that depend on the status alone.
var officialFixedSteps = map[string]officialNextStep{
	"MAPPING_REQUIRED": {Code: "MAP", Title: "Map to a MatchForge competition", Detail: "The adapter parses fixtures; choose the competition they belong to.", Action: "map", Tab: "configuration"},
	"ADMITTED":         {Code: "ENABLE", Title: "Enable scheduled acquisition", Detail: "The scope runs on demand until a schedule is enabled.", Action: "enable", Tab: "acquisition"},
	"PAUSED":           {Code: "RESUME", Title: "Resume scheduled acquisition", Action: "resume", Tab: "acquisition"},
	"ENABLED":          {Code: "NONE", Title: "Nothing to do", Detail: "The API acquires this scope on schedule; no browser needs to stay open.", Action: "none", Tab: "acquisition"},
	"REJECTED":         {Code: "REOPEN", Title: "Reopen to inspect again", Detail: "Correct the resource first if it was wrong; reopening queues it for inspection.", Action: "reopen", Tab: "overview"},
	"RETIRED":          {Code: "REOPEN", Title: "Reopen to inspect again", Detail: "Correct the resource first if it was wrong; reopening queues it for inspection.", Action: "reopen", Tab: "overview"},
	"BLOCKED":          {Code: "REOPEN", Title: "Reopen to inspect again", Detail: "Correct the resource first if it was wrong; reopening queues it for inspection.", Action: "reopen", Tab: "overview"},
}

func officialNextFor(current officialCurrent, reasonCode string, inspection map[string]any) officialNextStep {
	if current.Active {
		return officialNextStep{Code: "JOB_ACTIVE", Title: "Wait for the running job", Detail: "Its result updates this page.", Action: "none", Tab: "overview"}
	}
	if step, fixed := officialFixedSteps[current.Status]; fixed {
		return step
	}
	switch current.Status {
	case "DISCOVERED", "INSPECTION_REQUIRED":
		return officialInspectStep(reasonCode, inspection)
	case "ACCESS_RESTRICTED":
		return officialNextStep{Code: "FIX_ACCESS", Title: "Choose a resource the publisher serves to automated readers",
			Detail: "The publisher refused this URL (" + officialInspectionText(inspection, "access") + "). Use another official page or download.", Action: "edit", Tab: "configuration"}
	case "ADAPTER_REQUIRED":
		return officialAdapterStep(current, inspection)
	case "EXTRACTABLE":
		return officialEvidenceStep(current, reasonCode)
	}
	return officialNextStep{Code: "NONE", Title: "Nothing to do", Action: "none", Tab: "overview"}
}

func officialInspectStep(reasonCode string, inspection map[string]any) officialNextStep {
	if inspection == nil || reasonCode == "SOURCE_REVISED" || reasonCode == "REOPENED" {
		return officialNextStep{Code: "INSPECT", Title: "Inspect the resource", Detail: "Inspection checks access and format and records evidence. It is read-only.", Action: "inspect", Tab: "overview"}
	}
	return officialNextStep{Code: "FIX_ACCESS", Title: "Re-inspect or correct the resource", Detail: "The last inspection could not read the resource. Correct the URL if it moved, or re-inspect.", Action: "edit", Tab: "configuration"}
}

func officialEvidenceStep(current officialCurrent, reasonCode string) officialNextStep {
	if current.State.ScoreBasis == "" || reasonCode == "EVIDENCE_REQUIRED" {
		return officialNextStep{Code: "COMPLETE_EVIDENCE", Title: "Record the score basis and official evidence",
			Detail: "Inspection admits the scope automatically once these are recorded.", Action: "edit", Tab: "configuration"}
	}
	return officialNextStep{Code: "INSPECT", Title: "Re-inspect to admit", Detail: "Evidence looks complete; inspection admits it automatically.", Action: "inspect", Tab: "overview"}
}

func officialAdapterStep(current officialCurrent, inspection map[string]any) officialNextStep {
	tables, _ := inspection["tables"].([]any)
	resultTables := slices.ContainsFunc(tables, func(item any) bool {
		table, _ := item.(map[string]any)
		kind, _ := table["kind"].(string)
		return kind == "RESULTS"
	})
	candidates, _ := inspection["link_candidates"].([]any)
	switch {
	case resultTables && current.State.Extraction == nil:
		return officialNextStep{Code: "DECLARE_MAPPING", Title: "Declare the results-table mapping",
			Detail: "The page has a results table. Map its columns so the HTML/PDF table adapter can read it.", Action: "mapping", Tab: "extraction"}
	case len(candidates) > 0:
		return officialNextStep{Code: "TRY_CANDIDATE", Title: "Try a suggested resource",
			Detail: "The publisher links pages that look more specific to this competition. They are unverified until inspected.", Action: "edit", Tab: "configuration"}
	default:
		return officialNextStep{Code: "ADAPTER_TASK", Title: "Find a fixtures/results resource or add an adapter",
			Detail: "No supported adapter reads this resource. See the extraction tab for the specific development task.", Action: "edit", Tab: "extraction"}
	}
}

// officialSuggestionsFor lists candidate resources: pages the last inspection
// found linked from the publisher's own page, and secondary feed resources that
// could become primary. Every suggestion is unverified until inspected.
func officialSuggestionsFor(current officialCurrent, inspection map[string]any) []officialSuggestion {
	suggestions := []officialSuggestion{}
	seen := map[string]bool{}
	for _, link := range current.State.Resources {
		seen[link.URL] = true
	}
	candidates, _ := inspection["link_candidates"].([]any)
	page := officialInspectionText(inspection, "final_url")
	for _, item := range candidates {
		candidate, _ := item.(map[string]any)
		link, _ := candidate["url"].(string)
		canonical, err := officialCanonicalURL(link)
		if err != nil || seen[canonical] || len(suggestions) >= 8 {
			continue
		}
		seen[canonical] = true
		text, _ := candidate["text"].(string)
		role, _ := candidate["role"].(string)
		if officialResourceRoles[role] == "" {
			role = "UNSPECIFIED"
		}
		reason, _ := candidate["reason"].(string)
		suggestions = append(suggestions, officialSuggestion{URL: canonical, Label: text, Role: role, Reason: reason, Source: "Linked from " + page})
	}
	for _, link := range current.State.Resources {
		if !link.Primary && officialFeedRoles[link.Role] {
			suggestions = append(suggestions, officialSuggestion{URL: link.URL, Label: officialResourceRoles[link.Role], Role: link.Role,
				Reason: "Already listed as a secondary resource; make it primary to inspect it first", Source: "This scope"})
		}
	}
	return suggestions
}
