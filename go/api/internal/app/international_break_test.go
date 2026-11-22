package app

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type breakStore struct {
	unavailableProductStore
	returns []ReturningCompetition
	err     error
	queries []breakEvidenceQuery
}

func (store *breakStore) MensClubReturns(_ context.Context, query breakEvidenceQuery) ([]ReturningCompetition, error) {
	store.queries = append(store.queries, query)
	return store.returns, store.err
}

var premierLeagueReturn = []ReturningCompetition{{CompetitionID: "c1", Name: "Premier League", Country: "England", Fixtures: 10}}

func breakApp(store ProductStore) *App {
	return New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, store)
}

func mustLocation(t *testing.T, name string) *time.Location {
	t.Helper()
	location, err := time.LoadLocation(name)
	if err != nil {
		t.Fatal(err)
	}
	return location
}

func civil(value string) time.Time {
	day, err := time.Parse(civilDateLayout, value)
	if err != nil {
		panic(err)
	}
	return day
}

func TestReturnFridayIsStrictlyAfterTheWindow(t *testing.T) {
	cases := map[string]string{
		"2026-11-17": "2026-11-20", // Tuesday
		"2026-10-06": "2026-10-09",
		"2027-12-30": "2027-12-31", // Thursday, year end
		"2027-12-31": "2028-01-07", // a window ending on Friday waits a week
		"2028-02-28": "2028-03-03", // across a leap day
		"2026-11-21": "2026-11-27", // Saturday
	}
	for end, want := range cases {
		window := internationalWindow{end: civil(end)}
		if got := returnFriday(window).Format(civilDateLayout); got != want {
			t.Errorf("window ending %s: Friday %s, want %s", end, got, want)
		}
	}
}

func TestNovemberReminderShowsFridayToSundayInLagos(t *testing.T) {
	lagos := mustLocation(t, "Africa/Lagos")
	cases := []struct {
		at   string
		show bool
	}{
		{"2026-11-19T23:59:59+01:00", false},
		{"2026-11-20T00:00:00+01:00", true},
		{"2026-11-21T15:00:00+01:00", true},
		{"2026-11-22T23:59:59+01:00", true},
		{"2026-11-23T00:00:00+01:00", false},
	}
	for _, item := range cases {
		store := &breakStore{returns: premierLeagueReturn}
		now, _ := time.Parse(time.RFC3339, item.at)
		view, err := breakApp(store).internationalBreakAt(context.Background(), now, lagos)
		if err != nil {
			t.Fatal(err)
		}
		if (view.Reminder != nil) != item.show {
			t.Fatalf("%s: reminder shown = %v, want %v", item.at, view.Reminder != nil, item.show)
		}
		if item.show {
			assertNovemberReminder(t, view.Reminder, store, lagos)
		} else if len(store.queries) != 0 {
			t.Fatalf("%s: read league evidence outside a return weekend", item.at)
		}
	}
}

func assertNovemberReminder(t *testing.T, reminder *InternationalBreakReminder, store *breakStore, lagos *time.Location) {
	t.Helper()
	if reminder.WindowID != "fifa-men-imw-2026-11" || reminder.ShowFrom != "2026-11-20" || reminder.ShowUntil != "2026-11-22" ||
		!reminder.ExpiresAt.Equal(time.Date(2026, 11, 23, 0, 0, 0, 0, lagos)) {
		t.Fatalf("reminder %+v", reminder)
	}
	want := breakEvidenceQuery{
		LookbackStart: time.Date(2026, 10, 26, 0, 0, 0, 0, lagos),
		WindowStart:   time.Date(2026, 11, 9, 0, 0, 0, 0, lagos),
		WindowEnd:     time.Date(2026, 11, 18, 0, 0, 0, 0, lagos),
		WeekendStart:  time.Date(2026, 11, 20, 0, 0, 0, 0, lagos),
		WeekendEnd:    time.Date(2026, 11, 23, 0, 0, 0, 0, lagos),
	}
	if store.queries[0] != want {
		t.Fatalf("evidence query %+v, want %+v", store.queries[0], want)
	}
}

func TestSeptemberDoubleWindowReturnsOnOctoberNinth(t *testing.T) {
	lagos := mustLocation(t, "Africa/Lagos")
	view, err := breakApp(&breakStore{returns: premierLeagueReturn}).internationalBreakAt(
		context.Background(), time.Date(2026, 10, 10, 12, 0, 0, 0, lagos), lagos)
	if err != nil || view.Reminder == nil || view.Reminder.WindowID != "fifa-men-imw-2026-09" ||
		view.Reminder.ShowFrom != "2026-10-09" || view.Reminder.ShowUntil != "2026-10-11" {
		t.Fatalf("reminder %+v, error %v", view.Reminder, err)
	}
}

func TestNoReturningMensLeagueHidesTheReminder(t *testing.T) {
	lagos := mustLocation(t, "Africa/Lagos")
	store := &breakStore{returns: []ReturningCompetition{}}
	view, err := breakApp(store).internationalBreakAt(context.Background(), time.Date(2026, 11, 21, 12, 0, 0, 0, lagos), lagos)
	if err != nil || view.Reminder != nil || len(store.queries) != 1 {
		t.Fatalf("reminder %+v, error %v, queries %d", view.Reminder, err, len(store.queries))
	}
}

func TestEvidenceErrorsAndMissingStoreFailClosed(t *testing.T) {
	lagos := mustLocation(t, "Africa/Lagos")
	now := time.Date(2026, 11, 21, 12, 0, 0, 0, lagos)
	failing := &breakStore{err: errors.New("database down")}
	if view, err := breakApp(failing).internationalBreakAt(context.Background(), now, lagos); err == nil || view.Reminder != nil {
		t.Fatalf("store error gave %+v", view)
	}
	if _, err := breakApp(unavailableProductStore{}).internationalBreakAt(context.Background(), now, lagos); !errors.Is(err, errProductUnavailable) {
		t.Fatalf("missing store error %v", err)
	}
}

func TestEvidenceIsCachedAcrossRequests(t *testing.T) {
	lagos := mustLocation(t, "Africa/Lagos")
	store := &breakStore{returns: premierLeagueReturn}
	application := breakApp(store)
	now := time.Date(2026, 11, 21, 12, 0, 0, 0, lagos)
	for range 3 {
		if view, err := application.internationalBreakAt(context.Background(), now, lagos); err != nil || view.Reminder == nil {
			t.Fatalf("reminder %+v, error %v", view.Reminder, err)
		}
	}
	if len(store.queries) != 1 {
		t.Fatalf("evidence computed %d times, want 1", len(store.queries))
	}
}

func TestEveryPublishedWindowActivatesOnItsReturnFriday(t *testing.T) {
	lagos := mustLocation(t, "Africa/Lagos")
	if mensInternationalCalendarErr != nil {
		t.Fatal(mensInternationalCalendarErr)
	}
	for _, window := range mensInternationalCalendar.Windows {
		friday := returnFriday(window)
		if friday.Weekday() != time.Friday || !friday.After(window.end) || friday.Sub(window.end) > 7*24*time.Hour {
			t.Fatalf("%s: return Friday %s", window.ID, friday)
		}
		assertActiveThursdayToMonday(t, window, friday)
		view, err := breakApp(&breakStore{returns: premierLeagueReturn}).internationalBreakAt(
			context.Background(), time.Date(friday.Year(), friday.Month(), friday.Day(), 0, 0, 0, 0, lagos), lagos)
		if err != nil || view.Reminder == nil || view.Reminder.WindowID != window.ID {
			t.Fatalf("%s: reminder %+v, error %v", window.ID, view.Reminder, err)
		}
	}
}

// assertActiveThursdayToMonday checks the window is active Friday to Sunday only.
func assertActiveThursdayToMonday(t *testing.T, window internationalWindow, friday time.Time) {
	t.Helper()
	for offset, want := range []bool{false, true, true, true, false} {
		day := friday.AddDate(0, 0, offset-1)
		active, ok := mensInternationalCalendar.activeWindow(day)
		if ok != want || (ok && active.ID != window.ID) {
			t.Fatalf("%s on %s: active %v (%s)", window.ID, day.Format(civilDateLayout), ok, active.ID)
		}
	}
}

func TestReturnWeekendFollowsDaylightSavingTime(t *testing.T) {
	london := mustLocation(t, "Europe/London")
	window := internationalWindow{start: civil("2026-03-23"), end: civil("2026-03-31")}
	query := evidenceQuery(window, london)
	if query.WindowStart.UTC().Format(time.RFC3339) != "2026-03-23T00:00:00Z" ||
		query.WeekendStart.UTC().Format(time.RFC3339) != "2026-04-02T23:00:00Z" ||
		query.WeekendEnd.UTC().Format(time.RFC3339) != "2026-04-05T23:00:00Z" {
		t.Fatalf("DST query %+v", query)
	}
	// 23:30 on Thursday in London is already Friday in Lagos; each zone uses its own day.
	thursdayNight := time.Date(2026, 4, 2, 22, 30, 0, 0, time.UTC)
	if _, ok := mensInternationalCalendar.activeWindow(civilDay(thursdayNight, london)); ok {
		t.Fatal("London Thursday treated as the return weekend")
	}
	if _, ok := mensInternationalCalendar.activeWindow(civilDay(thursdayNight.Add(time.Hour), london)); !ok {
		t.Fatal("London Friday after the DST change not active")
	}
}

func TestCalendarHorizonExpiresClosed(t *testing.T) {
	lagos := mustLocation(t, "Africa/Lagos")
	calendar := mensInternationalCalendar
	if calendar.status(civil("2026-11-22")) != calendarCurrent || calendar.status(civil("2030-01-01")) != calendarExpiring ||
		calendar.status(civil("2031-01-01")) != calendarExpired {
		t.Fatal("calendar status thresholds")
	}
	store := &breakStore{returns: premierLeagueReturn}
	view, err := breakApp(store).internationalBreakAt(context.Background(), time.Date(2031, 1, 3, 12, 0, 0, 0, lagos), lagos)
	if err != nil || view.Reminder != nil || view.Calendar.Status != calendarExpired || len(store.queries) != 0 {
		t.Fatalf("expired calendar %+v, error %v", view, err)
	}
}

func TestCalendarValidationRejectsUnsafeDocuments(t *testing.T) {
	valid := string(internationalWindowsJSON)
	replace := func(old, new string) string {
		if !strings.Contains(valid, old) {
			t.Fatalf("fixture text %q missing", old)
		}
		return strings.Replace(valid, old, new, 1)
	}
	cases := map[string]string{
		"malformed":        valid[:len(valid)/2],
		"women's calendar": replace(`"scope": "SENIOR_MEN"`, `"scope": "SENIOR_WOMEN"`),
		"other publisher":  replace(`"publisher": "FIFA"`, `"publisher": "Example"`),
		"unknown field":    replace(`"horizon_end"`, `"extra": true, "horizon_end"`),
		"duplicate id":     replace(`"id": "fifa-men-imw-2026-06"`, `"id": "fifa-men-imw-2026-03"`),
		"overlap":          replace(`"starts_on": "2026-06-01"`, `"starts_on": "2026-03-30"`),
		"reversed dates":   replace(`"ends_on": "2026-06-09"`, `"ends_on": "2026-05-30"`),
		"past horizon":     replace(`"horizon_end": "2030-12-31"`, `"horizon_end": "2030-11-01"`),
		"invalid date":     replace(`"ends_on": "2026-11-17"`, `"ends_on": "2026-11-31"`),
		"no source date":   replace(`"checked_on": "2026-11-22"`, `"checked_on": ""`),
	}
	for name, document := range cases {
		if _, err := parseInternationalCalendar([]byte(document)); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
	if _, err := parseInternationalCalendar(internationalWindowsJSON); err != nil {
		t.Fatal(err)
	}
}

func TestInternationalBreakEndpoint(t *testing.T) {
	application := breakApp(&breakStore{returns: premierLeagueReturn})
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/international-break?timezone=Nowhere/City", nil))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("invalid timezone status %d", response.Code)
	}
	response = httptest.NewRecorder()
	application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/international-break", nil))
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"scope":"SENIOR_MEN"`) {
		t.Fatalf("status %d body %s", response.Code, response.Body)
	}
}
