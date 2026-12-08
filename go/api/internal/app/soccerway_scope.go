package app

import (
	"errors"
	"time"
)

// soccerwayListingDays matches the daily listing's window (DAY_WINDOW in Python).
const soccerwayListingDays = 7

var (
	errSoccerwayScope              = errors.New("invalid Soccerway scope")
	errSoccerwayBackfillManualOnly = errors.New("automatic Soccerway historical backfill is disabled; start Soccerway backfill manually")
)

func isSoccerwaySync(kind SyncType) bool {
	return kind == SyncSoccerwayLive || kind == SyncSoccerwayBackfill
}

func validateSoccerwayScope(request SyncRequest, now time.Time) error {
	if request.Type == SyncSoccerwayFixtures {
		return validateSoccerwayFixtureDates(request, now)
	}
	if request.Type == SyncSoccerwayBackfill && !request.SoccerwayManual {
		return errSoccerwayBackfillManualOnly
	}
	if !isSoccerwaySync(request.Type) {
		return nil
	}
	if _, err := validateSyncDateRange(request.Date, request.FromDate); err != nil {
		return errors.Join(errSoccerwayScope, err)
	}
	if request.FullHistory || request.Date == "" {
		return validateSoccerwayDefaultScope(request)
	}
	if request.Type == SyncSoccerwayLive {
		return validateSoccerwayLiveDates(request.FromDate, request.Date, now)
	}
	// Days up to the daily listing's last upcoming day are acquired as fixtures;
	// the historical part of the range still ends today.
	if request.Date > now.UTC().AddDate(0, 0, soccerwayListingDays).Format(time.DateOnly) {
		return errors.Join(errSoccerwayScope, errors.New("Soccerway fixture acquisition ends within 7 days after today (UTC)"))
	}
	return nil
}

// validateSoccerwayFixtureDates accepts no dates (the daily listing's window) or a
// selected range ending within the listing's last upcoming day.
func validateSoccerwayFixtureDates(request SyncRequest, now time.Time) error {
	if _, err := validateSyncDateRange(request.Date, request.FromDate); err != nil {
		return errors.Join(errSoccerwayScope, err)
	}
	switch {
	case request.FromDate != "" && request.Date == "":
		return errors.Join(errSoccerwayScope, errors.New("date is required with from_date"))
	case request.Date > now.UTC().AddDate(0, 0, soccerwayListingDays).Format(time.DateOnly):
		return errors.Join(errSoccerwayScope, errors.New("Soccerway fixture acquisition ends within 7 days after today (UTC)"))
	}
	return nil
}

func validateSoccerwayDefaultScope(request SyncRequest) error {
	switch {
	case request.FullHistory:
		if request.Type != SyncSoccerwayBackfill || request.Date != "" || request.FromDate != "" {
			return errors.Join(errSoccerwayScope, errors.New("full_history is exclusive to historical backfill without dates"))
		}
	case request.FromDate != "":
		return errors.Join(errSoccerwayScope, errors.New("date is required with from_date"))
	case request.SoccerwayManual && request.Type == SyncSoccerwayBackfill:
		return errors.Join(errSoccerwayScope, errors.New("choose a through date or full_history"))
	}
	return nil
}

func validateSoccerwayLiveDates(first, last string, now time.Time) error {
	if first == "" {
		first = last
	}
	// These bounds match the worker's in-play maximum age and kickoff lookahead.
	if first < now.UTC().Add(-4*time.Hour).Format(time.DateOnly) ||
		last > now.UTC().Add(5*time.Minute).Format(time.DateOnly) {
		return errors.Join(errSoccerwayScope, errors.New("Dates must fall in the current live window (UTC). Use Soccerway historical backfill for older fixtures."))
	}
	return nil
}
