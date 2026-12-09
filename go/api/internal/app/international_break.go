package app

import (
	"bytes"
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"strings"
	"time"
)

// The Matches page reminds the owner, on the Friday to Sunday after an official
// FIFA men's international match window, that men's club football is back and
// Goals Markets are worth reviewing first. It is advisory only: nothing here
// changes forecasts, markets or settlement. The policy is described in
// docs/operations/international-break-reminder.md.

//go:embed international_windows.json
var internationalWindowsJSON []byte

var mensInternationalCalendar, mensInternationalCalendarErr = parseInternationalCalendar(internationalWindowsJSON)

// Calendar states. EXPIRING asks for the next FIFA publication a year before the
// horizon; EXPIRED and INVALID never show a reminder.
const (
	calendarCurrent  = "CURRENT"
	calendarExpiring = "EXPIRING"
	calendarExpired  = "EXPIRED"
	calendarInvalid  = "INVALID"
)

const (
	civilDateLayout       = "2006-01-02"
	calendarRenewalNotice = 365 // days before horizon_end
	// A league must have played in the two weeks before the window, so an
	// off-season gap or missing coverage is not mistaken for a break.
	breakLookbackDays = 14
	maxWindowDays     = 31
)

var internationalWindowID = regexp.MustCompile(`^fifa-men-imw-[0-9]{4}-[0-9]{2}$`)

// mensSeniorDomesticLeagues are provider competition codes for senior men's
// domestic leagues. football-data.co.uk publishes only men's leagues under these
// codes and football-data.org lists these as men's national leagues; the codes
// reach MatchForge competitions through explicit crosswalks, never by name.
var mensSeniorDomesticLeagues = map[string][]string{
	"football_data_uk": {"E0", "E1", "E2", "E3", "EC", "SC0", "SC1", "SC2", "SC3", "D1", "D2", "I1", "I2",
		"SP1", "SP2", "F1", "F2", "N1", "B1", "P1", "T1", "G1"},
	"football_data_org": {"PL", "ELC", "BL1", "SA", "PD", "FL1", "DED", "PPL", "BSA"},
}

type internationalWindow struct {
	ID       string `json:"id"`
	StartsOn string `json:"starts_on"`
	EndsOn   string `json:"ends_on"`
	start    time.Time
	end      time.Time
}

type internationalCalendar struct {
	Version string `json:"calendar_version"`
	Scope   string `json:"scope"`
	Source  struct {
		Publisher          string `json:"publisher"`
		Title              string `json:"title"`
		URL                string `json:"url"`
		PublishedUpdatedOn string `json:"published_updated_on"`
		CheckedOn          string `json:"checked_on"`
	} `json:"source"`
	HorizonEnd string                `json:"horizon_end"`
	Windows    []internationalWindow `json:"windows"`
	horizon    time.Time
}

type InternationalBreakCalendar struct {
	Version    string `json:"version"`
	Scope      string `json:"scope"`
	SourceURL  string `json:"source_url"`
	CheckedOn  string `json:"checked_on"`
	HorizonEnd string `json:"horizon_end"`
	Status     string `json:"status"`
}

type ReturningCompetition struct {
	CompetitionID string `json:"competition_id"`
	Name          string `json:"name"`
	Country       string `json:"country"`
	Fixtures      int    `json:"fixtures"`
}

type InternationalBreakReminder struct {
	WindowID     string                 `json:"window_id"`
	WindowStart  string                 `json:"window_start"`
	WindowEnd    string                 `json:"window_end"`
	ShowFrom     string                 `json:"show_from"`
	ShowUntil    string                 `json:"show_until"`
	ExpiresAt    time.Time              `json:"expires_at"`
	Competitions []ReturningCompetition `json:"competitions"`
}

type InternationalBreakView struct {
	Calendar InternationalBreakCalendar  `json:"calendar"`
	Reminder *InternationalBreakReminder `json:"reminder"`
}

// breakEvidenceQuery holds instants for the civil days in the display timezone.
type breakEvidenceQuery struct {
	LookbackStart, WindowStart, WindowEnd, WeekendStart, WeekendEnd time.Time
}

type internationalBreakStore interface {
	MensClubReturns(context.Context, breakEvidenceQuery) ([]ReturningCompetition, error)
}

// The evidence query takes about a second on the operating database. Live
// scores change the weekend's fixtures every minute without changing the
// answer, so entries refresh in the background after 15 minutes instead of
// following fixture events; a schedule change shows within 30 minutes.
var internationalBreakPolicy = cachePolicy{
	Name: "international-break", Version: 1, MinAge: 15 * time.Minute, MaxAge: 30 * time.Minute,
	MaxBytes: 64 << 10, Timeout: 20 * time.Second,
}

func parseInternationalCalendar(data []byte) (internationalCalendar, error) {
	var calendar internationalCalendar
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&calendar); err != nil {
		return internationalCalendar{}, fmt.Errorf("international calendar: %w", err)
	}
	if err := calendar.validateSource(); err != nil {
		return internationalCalendar{}, err
	}
	if err := calendar.validateWindows(); err != nil {
		return internationalCalendar{}, err
	}
	return calendar, nil
}

func (calendar *internationalCalendar) validateSource() error {
	if calendar.Scope != "SENIOR_MEN" || calendar.Source.Publisher != "FIFA" ||
		!strings.HasPrefix(calendar.Source.URL, "https://inside.fifa.com/") || calendar.Version == "" {
		return errors.New("international calendar: must be FIFA's senior men's calendar")
	}
	for _, value := range []string{calendar.Source.PublishedUpdatedOn, calendar.Source.CheckedOn} {
		if _, err := time.Parse(civilDateLayout, value); err != nil {
			return fmt.Errorf("international calendar: invalid source date %q", value)
		}
	}
	horizon, err := time.Parse(civilDateLayout, calendar.HorizonEnd)
	if err != nil {
		return fmt.Errorf("international calendar: invalid horizon_end %q", calendar.HorizonEnd)
	}
	calendar.horizon = horizon
	return nil
}

// validateWindows requires unique IDs and chronological, non-overlapping windows
// inside the published horizon.
func (calendar *internationalCalendar) validateWindows() error {
	if len(calendar.Windows) == 0 {
		return errors.New("international calendar: no windows")
	}
	seen := map[string]bool{}
	var previous time.Time
	for index := range calendar.Windows {
		window := &calendar.Windows[index]
		if !internationalWindowID.MatchString(window.ID) || seen[window.ID] {
			return fmt.Errorf("international calendar: invalid or duplicate window id %q", window.ID)
		}
		seen[window.ID] = true
		if err := window.parseDates(calendar.horizon); err != nil {
			return err
		}
		if !previous.IsZero() && !window.start.After(previous) {
			return fmt.Errorf("international calendar: %s overlaps or is out of order", window.ID)
		}
		previous = window.end
	}
	return nil
}

func (window *internationalWindow) parseDates(horizon time.Time) error {
	start, startErr := time.Parse(civilDateLayout, window.StartsOn)
	end, endErr := time.Parse(civilDateLayout, window.EndsOn)
	if startErr != nil || endErr != nil || end.Before(start) || end.Sub(start) > maxWindowDays*24*time.Hour {
		return fmt.Errorf("international calendar: invalid dates for %s", window.ID)
	}
	if end.After(horizon) {
		return fmt.Errorf("international calendar: %s ends after horizon_end", window.ID)
	}
	window.start, window.end = start, end
	return nil
}

// civilDay is the calendar date of instant in location, as UTC midnight.
func civilDay(instant time.Time, location *time.Location) time.Time {
	year, month, day := instant.In(location).Date()
	return time.Date(year, month, day, 0, 0, 0, 0, time.UTC)
}

// localMidnight is the instant a civil day starts in location; it follows DST.
func localMidnight(day time.Time, location *time.Location) time.Time {
	return time.Date(day.Year(), day.Month(), day.Day(), 0, 0, 0, 0, location)
}

// returnFriday is the first Friday strictly after the window's last day.
func returnFriday(window internationalWindow) time.Time {
	days := (int(time.Friday) - int(window.end.Weekday()) + 7) % 7
	if days == 0 {
		days = 7
	}
	return window.end.AddDate(0, 0, days)
}

// activeWindow returns the window whose return Friday to Sunday contains today.
func (calendar internationalCalendar) activeWindow(today time.Time) (internationalWindow, bool) {
	for _, window := range calendar.Windows {
		friday := returnFriday(window)
		if !today.Before(friday) && today.Before(friday.AddDate(0, 0, 3)) {
			return window, true
		}
	}
	return internationalWindow{}, false
}

func (calendar internationalCalendar) status(today time.Time) string {
	switch {
	case today.After(calendar.horizon):
		return calendarExpired
	case today.AddDate(0, 0, calendarRenewalNotice).After(calendar.horizon):
		return calendarExpiring
	default:
		return calendarCurrent
	}
}

func (calendar internationalCalendar) view(status string) InternationalBreakCalendar {
	return InternationalBreakCalendar{
		Version: calendar.Version, Scope: calendar.Scope, SourceURL: calendar.Source.URL,
		CheckedOn: calendar.Source.CheckedOn, HorizonEnd: calendar.HorizonEnd, Status: status,
	}
}

func evidenceQuery(window internationalWindow, location *time.Location) breakEvidenceQuery {
	friday := returnFriday(window)
	return breakEvidenceQuery{
		LookbackStart: localMidnight(window.start.AddDate(0, 0, -breakLookbackDays), location),
		WindowStart:   localMidnight(window.start, location),
		WindowEnd:     localMidnight(window.end.AddDate(0, 0, 1), location),
		WeekendStart:  localMidnight(friday, location),
		WeekendEnd:    localMidnight(friday.AddDate(0, 0, 3), location),
	}
}

func (application *App) internationalBreak(response http.ResponseWriter, request *http.Request) {
	location, err := time.LoadLocation("Africa/Lagos")
	if timezone := request.URL.Query().Get("timezone"); timezone != "" {
		location, err = time.LoadLocation(timezone)
	}
	if err != nil {
		application.publicError(response, http.StatusBadRequest, "invalid timezone")
		return
	}
	view, err := application.internationalBreakAt(request.Context(), time.Now(), location)
	application.respondProduct(response, view, err)
}

// internationalBreakAt decides the reminder for now. Outside a return weekend it
// reads nothing; inside one it reads cached men's league evidence.
func (application *App) internationalBreakAt(ctx context.Context, now time.Time, location *time.Location) (InternationalBreakView, error) {
	if mensInternationalCalendarErr != nil {
		application.logger.Error("international calendar invalid", "error", mensInternationalCalendarErr)
		return InternationalBreakView{Calendar: InternationalBreakCalendar{Status: calendarInvalid}}, nil
	}
	calendar := mensInternationalCalendar
	today := civilDay(now, location)
	view := InternationalBreakView{Calendar: calendar.view(calendar.status(today))}
	window, active := calendar.activeWindow(today)
	if view.Calendar.Status == calendarExpired || !active {
		return view, nil
	}
	competitions, err := application.mensClubReturns(ctx, window, location)
	if err != nil || len(competitions) == 0 {
		return view, err
	}
	friday := returnFriday(window)
	view.Reminder = &InternationalBreakReminder{
		WindowID: window.ID, WindowStart: window.StartsOn, WindowEnd: window.EndsOn,
		ShowFrom: friday.Format(civilDateLayout), ShowUntil: friday.AddDate(0, 0, 2).Format(civilDateLayout),
		ExpiresAt: localMidnight(friday.AddDate(0, 0, 3), location), Competitions: competitions,
	}
	return view, nil
}

func (application *App) mensClubReturns(ctx context.Context, window internationalWindow, location *time.Location) ([]ReturningCompetition, error) {
	store, ok := application.product.(internationalBreakStore)
	if !ok {
		return nil, errProductUnavailable
	}
	result, err := application.cache.Read(ctx, internationalBreakPolicy, "", []string{window.ID, location.String()},
		func(ctx context.Context) (json.RawMessage, error) {
			competitions, err := store.MensClubReturns(ctx, evidenceQuery(window, location))
			if err != nil {
				return nil, err
			}
			return json.Marshal(competitions)
		})
	if err != nil {
		return nil, err
	}
	var competitions []ReturningCompetition
	return competitions, json.Unmarshal(result.Value, &competitions)
}

// mensClubReturnsSQL lists senior men's domestic leagues that played in the
// lookback, played nothing during the window and have a fixture on the return
// weekend. Competitions qualify only by an explicit classification: the code
// list above through an exact provider mapping, or an official-source scope
// recorded as MEN, SENIOR and LEAGUE for a national publisher with an Admin
// crosswalk. Women's, youth, cup, international and unclassified competitions
// never qualify, and postponed, cancelled, abandoned or awarded fixtures are not
// evidence. Serving fixtures are one row per canonical fixture.
const mensClubReturnsSQL = `
WITH classified AS (
	SELECT m.competition_id
	FROM football.competition_provider_mappings m
	JOIN football.providers p ON p.id = m.provider_id
	JOIN unnest($1::text[], $2::text[]) AS code(provider_code, provider_competition_id)
	  ON code.provider_code = p.code AND code.provider_competition_id = m.provider_competition_id
	WHERE m.valid_to IS NULL AND m.provider_competition_scope = '' AND m.mapping_confidence = 1
	  AND m.mapping_method IN ('explicit_crosswalk','deterministic','manual','provider_native')
	UNION
	SELECT s.competition_id
	FROM football.official_source_scopes s
	JOIN football.official_source_publishers publisher USING (publisher_code)
	WHERE s.competition_id IS NOT NULL AND s.gender = 'MEN' AND s.age_category = 'SENIOR'
	  AND s.competition_type = 'LEAGUE' AND publisher.country_code IS NOT NULL
), counts AS (
	SELECT pf.competition_id,
	       count(DISTINCT pf.fixture_id) FILTER (WHERE pf.kickoff_at < $4) AS before_window,
	       count(DISTINCT pf.fixture_id) FILTER (WHERE pf.kickoff_at >= $4 AND pf.kickoff_at < $5) AS during_window,
	       count(DISTINCT pf.fixture_id) FILTER (WHERE pf.kickoff_at >= $6) AS returning
	FROM football.product_serving_fixtures pf
	WHERE pf.competition_id IN (SELECT competition_id FROM classified)
	  AND ((pf.kickoff_at >= $3 AND pf.kickoff_at < $5) OR (pf.kickoff_at >= $6 AND pf.kickoff_at < $7))
	  AND pf.status NOT IN ('POSTPONED','CANCELLED','ABANDONED','AWARDED')
	GROUP BY pf.competition_id
)
SELECT pc.competition_id::text, pc.name, COALESCE(pc.geographic_scope, pc.country), c.returning::int
FROM counts c
JOIN football.product_competitions pc ON pc.competition_id = c.competition_id
WHERE pc.competition_type = 'LEAGUE' AND NULLIF(lower(btrim(pc.season_label)), '') <> 'unknown'
  AND NOT football.product_competition_retired(pc.competition_id)
  AND c.before_window > 0 AND c.during_window = 0 AND c.returning > 0
ORDER BY c.returning DESC, COALESCE(pc.geographic_scope, pc.country), pc.name, pc.competition_id`

func (store *PostgresProductStore) MensClubReturns(ctx context.Context, query breakEvidenceQuery) ([]ReturningCompetition, error) {
	providers, codes := []string{}, []string{}
	for provider, list := range mensSeniorDomesticLeagues {
		for _, code := range list {
			providers, codes = append(providers, provider), append(codes, code)
		}
	}
	rows, err := store.pool.Query(ctx, mensClubReturnsSQL, providers, codes,
		query.LookbackStart, query.WindowStart, query.WindowEnd, query.WeekendStart, query.WeekendEnd)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	competitions := []ReturningCompetition{}
	for rows.Next() {
		var item ReturningCompetition
		if err := rows.Scan(&item.CompetitionID, &item.Name, &item.Country, &item.Fixtures); err != nil {
			return nil, err
		}
		competitions = append(competitions, item)
	}
	return competitions, rows.Err()
}
