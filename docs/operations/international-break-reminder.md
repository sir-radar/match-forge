# International break reminder (senior men's football)

The Matches page (`/`) shows a dismissible **International break reminder** on the
first Friday-to-Sunday after an official FIFA **men's** international match window,
when men's club football is verifiably back. It suggests reviewing Goals Markets
(Over/Under, BTTS and Team Goals) first. It is advice about where to look, not a
claim that those markets are more accurate or profitable. It changes no forecast,
probability, market activation, model weight, settlement or bookmaker workflow.

Women's and youth football are out of scope. Women's calendars are not stored,
women's competitions cannot qualify, and adding or removing women's fixtures
cannot change whether the reminder shows or what it says.

## How it is decided

`GET /v1/international-break` ([OpenAPI](../api/openapi.yaml)) decides; the web
only renders. Both conditions must hold:

1. **An official men's window.** The calendar is the code-owned file
   [`go/api/internal/app/international_windows.json`](../../go/api/internal/app/international_windows.json),
   embedded in the API binary. It holds FIFA's men's *international match windows*
   (not final tournaments) from the
   [Men's International Match Calendar 2023-2030](https://inside.fifa.com/tournament-organisation/international-match-calendars?tab=Men%27s),
   with the source, the page's own update date, the date it was checked, a
   `horizon_end` and a stable ID per window (`fifa-men-imw-YYYY-MM`, from the
   start month). The reminder window is the first Friday strictly after the
   window's last day through Sunday, as civil dates in the request `timezone`
   (the web sends `DISPLAY_TIME_ZONE`, default `Africa/Lagos`). It ends at Monday
   00:00 in that zone. For 9–17 November 2026 that is Friday 20 to Sunday
   22 November; for 21 September–6 October 2026 it is 9–11 October. Day
   boundaries come from the time zone database, so DST changes, year ends and
   leap days need no special cases. The fixture day a user selects plays no part.
2. **A men's league actually returns.** At least one *classified* senior men's
   domestic league must have
   - a fixture in the 14 days before the window (rules out off-season gaps and
     missing coverage),
   - no fixture during the window (it really paused; leagues that play through,
     such as League One, do not count), and
   - a fixture on the return weekend.

   Postponed, cancelled, abandoned and awarded fixtures are not evidence.
   Serving fixtures are one row per canonical fixture, so duplicate provider
   records count once. Cups, international competitions, unknown-season
   competitions and anything unclassified never qualify.

A competition is classified senior men's only by explicit data, never by its
name or a missing gender field:

- provider competition codes in `mensSeniorDomesticLeagues`
  ([`international_break.go`](../../go/api/internal/app/international_break.go)):
  Football-Data.co.uk league codes and Football-Data.org national league codes,
  reached through exact active provider mappings (confidence 1, not
  probabilistic); or
- an [official-source scope](../source-acquisition.md#official-publisher-discovery)
  recorded as `MEN`, `SENIOR`, `LEAGUE` for a national publisher, with an Admin
  crosswalk to the competition.

The banner lists the returning leagues it found, so it never claims that every
league stopped.

## Cost and failure behaviour

- Outside a return weekend (about 350 days a year) the endpoint does date
  arithmetic only and reads nothing.
- On a return weekend it runs one evidence query, bounded to the lookback, window
  and weekend dates of the classified leagues (0.8–1.4 s on the operating
  database in November 2026). The result is held in the shared read cache (Redis
  plus process copy): it is served as is for 15 minutes, then served while one
  background query refreshes it, and never older than 30 minutes. A schedule
  change therefore shows within 30 minutes. It does not follow fixture events,
  because live scores change the weekend's fixtures every minute without
  changing the answer.
- The page renders the reminder in its own Suspense boundary with a 5-second
  timeout. Any API error, timeout, invalid response or missing evidence shows no
  reminder; fixtures are never delayed or blocked.
- The calendar is validated when the API starts: FIFA senior men's scope,
  dated source, unique IDs, chronological non-overlapping windows of at most
  31 days, all inside `horizon_end`. An invalid file reports
  `calendar.status = INVALID` and shows no reminder. After `horizon_end` the
  status is `EXPIRED` and no reminder shows.

## Dismissal

`Dismiss` stores the window ID in browser `localStorage`
(`matchforge.international-break-reminder.dismissed`). The reminder stays closed for
the rest of that weekend, after reloads and in other open tabs (the `storage`
event). The next window has a new ID and shows automatically. The server render
treats the reminder as dismissed, so a closed reminder never flashes during
hydration; if storage is blocked, Dismiss closes it for the current page view. A tab
left open past Sunday midnight hides the reminder at `expires_at`. Changing the
calendar file without changing a window's dates keeps its ID and its dismissal.

## Monitoring and extending the calendar

`GET /v1/international-break` reports `calendar.version`, `checked_on`,
`horizon_end` and `status`. `EXPIRING` begins a year before `horizon_end`
(1 January 2030 for the current file). FIFA publishes the calendar four to eight
years ahead, so updates are rare and versioned instead of fetched at run time
(the page is rendered by JavaScript and is not a stable data source).

To add a new FIFA publication or a revision:

1. Open the FIFA page above, choose the **Men's** tab and each year, and copy every
   *International match window* row. Ignore tournament rows and the Women's and
   Futsal tabs.
2. Add or correct windows in `international_windows.json`, keeping IDs for windows
   whose start month is unchanged, and update `calendar_version`,
   `source.published_updated_on`, `source.checked_on` and `horizon_end`.
3. Run `cd go/api && go test ./internal/app -run 'International|ReturnFriday|Calendar|EveryPublished'`.
   The tests validate the file and check that every window activates on its
   return Friday only.

To classify another league, add its Football-Data code to
`mensSeniorDomesticLeagues` only if the provider lists it as a senior men's
domestic league, or record a `MEN`/`SENIOR`/`LEAGUE` official-source scope and
crosswalk it in Admin.

## Verification

Go unit tests cover the Lagos clock boundaries for 19–23 November 2026, the
September double window, every published window, DST, year ends and leap days,
calendar validation and horizon expiry, caching and fail-closed errors. The
database test `TestServingDatabaseInternationalBreakEvidence` (run by
`make integration`) seeds women's, unclassified, playing-through, postponed-only,
off-season, international and cup competitions beside two qualifying men's
leagues and checks that only the men's leagues are returned. The web tests in
`web/components/international-break-reminder.test.tsx` cover copy, keyboard
dismissal, persistence, other tabs, expiry while open, the empty server render
and every failure path.
