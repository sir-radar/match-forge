package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"football-forecasting/go/api/internal/app"
	"football-forecasting/go/api/internal/odds"
	"football-forecasting/go/api/internal/sportybetdirect"
)

func main() {
	var (
		mode       = flag.String("mode", "discover", "Experiment mode: discover | poll | shadow | health")
		outDir     = flag.String("out-dir", ".local/tmp/sportybet-direct-evidence", "Output directory for JSON evidence exports")
		timelineH  = flag.Int("timeline", 24, "Upcoming timeline window in hours")
		maxPages   = flag.Int("max-pages", 3, "Max pcUpcomingEvents pages to fetch")
		sampleCnt  = flag.Int("samples", 5, "Number of fixture event details to fetch in discover mode")
		pollIDs    = flag.String("event-ids", "", "Comma-separated SportyBet event IDs for poll mode (auto-selects live events if empty)")
		pollLive   = flag.Bool("live", true, "Use productId=1 (live) when polling event details")
		intervalS  = flag.Int("interval", 6, "Poll interval in seconds")
		iterations = flag.Int("iterations", 10, "Number of poll iterations")
		minOdds    = flag.Float64("min-odds", 1.15, "Minimum recommended odds for shadow evaluation replay")
		stateIn    = flag.String("state-in", "", "Optional previous poll JSON state to load for restart recovery")
		hoursAhead = flag.Int("hours", 24, "Lookahead window in hours for compare mode")
	)
	flag.Parse()

	if err := os.MkdirAll(*outDir, 0o755); err != nil {
		log.Fatalf("mkdir %s: %v", *outDir, err)
	}

	client := sportybetdirect.NewClient("", "ng")
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()

	switch strings.ToLower(strings.TrimSpace(*mode)) {
	case "discover":
		runDiscover(ctx, client, *outDir, *timelineH, *maxPages, *sampleCnt)
	case "poll":
		runPoll(ctx, client, *outDir, *pollIDs, *pollLive, time.Duration(*intervalS)*time.Second, *iterations, *stateIn)
	case "health":
		runHealth(ctx, client, *outDir, *hoursAhead, *maxPages)
	case "shadow":
		runShadow(ctx, client, *outDir, *timelineH, *minOdds)
	default:
		log.Fatalf("unknown mode %q (expected discover|poll|shadow|health)", *mode)
	}
}

func runDiscover(ctx context.Context, client *sportybetdirect.Client, outDir string, timelineH, maxPages, sampleCnt int) {
	now := time.Now().UTC()
	upcoming, upMetrics, err := client.FetchUpcomingEvents(ctx, timelineH, sportybetdirect.DefaultMarketIDs, maxPages)
	if err != nil {
		log.Fatalf("FetchUpcomingEvents: %v", err)
	}

	liveEvents, liveMetrics, liveErr := client.FetchLiveEvents(ctx)
	compSet := make(map[string]struct{})
	exclTotalCount, exclHomeCount, exclAwayCount := 0, 0, 0
	for _, ev := range upcoming {
		if ev.TournamentName != "" {
			compSet[ev.TournamentName] = struct{}{}
		}
		_, rep := sportybetdirect.NormalizeEvent(ev, client.BookmakerKey, client.BookmakerName)
		if rep.HasExcludedTotal {
			exclTotalCount++
		}
		if rep.HasExcludedHome {
			exclHomeCount++
		}
		if rep.HasExcludedAway {
			exclAwayCount++
		}
	}

	type sampleDetail struct {
		EventID               string                              `json:"event_id"`
		Match                 string                              `json:"match"`
		Tournament            string                              `json:"tournament"`
		KickoffUTC            time.Time                           `json:"kickoff_utc"`
		MatchStatus           string                              `json:"match_status"`
		ListingMarketsCount   int                                 `json:"listing_markets_count"`
		DetailMarketsCount    int                                 `json:"detail_markets_count"`
		ListingCanonicalIDs   []string                            `json:"listing_canonical_ids"`
		DetailCanonicalIDs    []string                            `json:"detail_canonical_ids"`
		ExtraMarketsInDetail  []string                            `json:"extra_markets_in_detail,omitempty"`
		DetailReport          sportybetdirect.NormalizationReport `json:"detail_report"`
		DetailMetrics         sportybetdirect.RequestMetrics      `json:"detail_metrics"`
		ExcludedSampleMarkets []odds.MarketOdds              `json:"excluded_sample_markets,omitempty"`
	}

	samples := make([]sampleDetail, 0, sampleCnt)
	for i := 0; i < len(upcoming) && i < sampleCnt; i++ {
		rev := upcoming[i]
		_, listRep := sportybetdirect.NormalizeEvent(rev, client.BookmakerKey, client.BookmakerName)
		detail, dm, derr := client.FetchEventDetail(ctx, rev.EventID, false)
		if derr != nil {
			log.Printf("warning: FetchEventDetail(%s): %v", rev.EventID, derr)
			continue
		}
		evOdds, detRep := sportybetdirect.NormalizeEvent(detail, client.BookmakerKey, client.BookmakerName)
		listSet := make(map[string]struct{})
		for _, id := range listRep.CanonicalMarketIDs {
			listSet[id] = struct{}{}
		}
		var extras []string
		for _, id := range detRep.CanonicalMarketIDs {
			if _, ok := listSet[id]; !ok {
				extras = append(extras, id)
			}
		}
		var exclMarkets []odds.MarketOdds
		for _, m := range evOdds.Markets {
			if strings.HasPrefix(m.Key, "excluded_") {
				exclMarkets = append(exclMarkets, m)
			}
		}
		samples = append(samples, sampleDetail{
			EventID:               rev.EventID,
			Match:                 rev.HomeTeamName + " vs " + rev.AwayTeamName,
			Tournament:            rev.TournamentName,
			KickoffUTC:            time.UnixMilli(rev.EstimateStartTime).UTC(),
			MatchStatus:           detail.MatchStatus,
			ListingMarketsCount:   len(rev.Markets),
			DetailMarketsCount:    len(detail.Markets),
			ListingCanonicalIDs:   listRep.CanonicalMarketIDs,
			DetailCanonicalIDs:    detRep.CanonicalMarketIDs,
			ExtraMarketsInDetail:  extras,
			DetailReport:          detRep,
			DetailMetrics:         dm,
			ExcludedSampleMarkets: exclMarkets,
		})
	}

	// Sample 1 live event detail if available.
	var liveSample any
	if liveErr == nil && len(liveEvents) > 0 {
		ev := liveEvents[0]
		detail, dm, derr := client.FetchEventDetail(ctx, ev.EventID, true)
		if derr == nil {
			_, rep := sportybetdirect.NormalizeEvent(detail, client.BookmakerKey, client.BookmakerName)
			liveSample = map[string]any{
				"event_id":       detail.EventID,
				"match":          detail.HomeTeamName + " vs " + detail.AwayTeamName,
				"match_status":   detail.MatchStatus,
				"set_score":      detail.SetScore,
				"played_seconds": detail.PlayedSeconds,
				"raw_markets":    len(detail.Markets),
				"report":         rep,
				"metrics":        dm,
			}
		}
	}

	out := map[string]any{
		"generated_at_utc":      now,
		"upcoming_count":        len(upcoming),
		"competitions_count":    len(compSet),
		"upcoming_metrics":      upMetrics,
		"excluded_listing_hits": map[string]int{"total": exclTotalCount, "home": exclHomeCount, "away": exclAwayCount},
		"live_events_count":     len(liveEvents),
		"live_metrics":          liveMetrics,
		"live_error":            errString(liveErr),
		"samples":               samples,
		"live_sample":           liveSample,
	}
	path := filepath.Join(outDir, fmt.Sprintf("discover-%s.json", now.Format("20060102T150405Z")))
	writeJSON(path, out)
	fmt.Printf("DISCOVER OK: upcoming=%d competitions=%d live=%d excl_listing=(T:%d,H:%d,A:%d) saved=%s\n",
		len(upcoming), len(compSet), len(liveEvents), exclTotalCount, exclHomeCount, exclAwayCount, path)
}

func runPoll(ctx context.Context, client *sportybetdirect.Client, outDir, pollIDs string, live bool, interval time.Duration, iterations int, stateIn string) {
	var ids []string
	if strings.TrimSpace(pollIDs) != "" {
		for _, id := range strings.Split(pollIDs, ",") {
			id = strings.TrimSpace(id)
			if id != "" {
				ids = append(ids, id)
			}
		}
	} else {
		liveEvents, _, err := client.FetchLiveEvents(ctx)
		if err != nil {
			log.Fatalf("FetchLiveEvents: %v", err)
		}
		for _, ev := range liveEvents {
			if len(ids) >= 3 {
				break
			}
			// Prefer events with active markets
			if len(ev.Markets) > 0 || ev.TotalMarketSize > 5 {
				ids = append(ids, ev.EventID)
			}
		}
		if len(ids) == 0 && len(liveEvents) > 0 {
			for i := 0; i < len(liveEvents) && i < 3; i++ {
				ids = append(ids, liveEvents[i].EventID)
			}
		}
	}
	if len(ids) == 0 {
		log.Fatal("no event IDs available to poll")
	}

	poller := sportybetdirect.NewPoller(client)
	if strings.TrimSpace(stateIn) != "" {
		if err := poller.LoadState(stateIn); err != nil {
			log.Fatalf("LoadState(%s): %v", stateIn, err)
		}
	}

	report := poller.Run(ctx, ids, live, interval, iterations)
	path := filepath.Join(outDir, fmt.Sprintf("poll-%s.json", report.StartedAtUTC.Format("20060102T150405Z")))
	if err := poller.SaveState(path, report); err != nil {
		log.Fatalf("SaveState: %v", err)
	}
	fmt.Printf("POLL OK: events=%v iters=%d reqs=%d errs=%d price_changes=%d avail_changes=%d saved=%s\n",
		ids, report.IterationsCompleted, report.TotalRequests, report.TotalErrors,
		len(report.PriceChanges), len(report.AvailabilityChanges), path)
}

func runHealth(ctx context.Context, client *sportybetdirect.Client, outDir string, hoursAhead, maxPages int) {
	now := time.Now().UTC()
	windowStart := now
	windowEnd := now.Add(time.Duration(hoursAhead) * time.Hour)

	client.MaxPages = maxPages
	directSnap, directErr := client.FetchSoccerDayOdds(ctx, windowStart, windowEnd, false)
	if directErr != nil {
		log.Fatalf("sportybet_direct FetchSoccerDayOdds: %v", directErr)
	}
	_, _ = client.FetchLiveSoccerOdds(ctx)
	h := client.Health()

	marketCounts := make(map[string]int)
	for _, ev := range directSnap.Events {
		for cid := range eventCanonicalMap(ev) {
			mid := strings.SplitN(cid, "|", 2)[0]
			marketCounts[mid]++
		}
	}

	report := map[string]any{
		"generated_at_utc": now,
		"window_start_utc": windowStart,
		"window_end_utc":   windowEnd,
		"health":           h,
		"selection_counts": marketCounts,
	}
	path := filepath.Join(outDir, fmt.Sprintf("health-%s.json", now.Format("20060102T150405Z")))
	writeJSON(path, report)
	fmt.Printf("HEALTH OK: healthy=%v status=%s upcoming=%d live=%d excl_goals=%d latency_ms=%d saved=%s\n",
		h.Healthy, h.Status, h.UpcomingFixturesCovered, h.LiveFixturesCovered, h.ExcludedGoalsCovered, h.LastLatencyMS, path)
}

func runShadow(ctx context.Context, client *sportybetdirect.Client, outDir string, timelineH int, minOdds float64) {
	now := time.Now().UTC()
	upcoming, _, err := client.FetchUpcomingEvents(ctx, timelineH, sportybetdirect.DefaultMarketIDs, 1)
	if err != nil {
		log.Fatalf("FetchUpcomingEvents: %v", err)
	}
	if len(upcoming) == 0 {
		log.Fatal("no upcoming fixtures returned")
	}

	// Pick up to 3 fixtures that have Excluded Goals + core markets.
	var selected []sportybetdirect.RawEvent
	for _, ev := range upcoming {
		_, rep := sportybetdirect.NormalizeEvent(ev, client.BookmakerKey, client.BookmakerName)
		if rep.HasExcludedTotal || len(selected) < 3 {
			selected = append(selected, ev)
		}
		if len(selected) >= 3 {
			break
		}
	}

	events := make([]odds.EventOdds, 0, len(selected))
	recFixtures := make([]app.RecommendedFixtureInput, 0, len(selected))
	matchdayDate := now.Format("2006-01-02")

	for _, rev := range selected {
		evOdds, _ := sportybetdirect.NormalizeEvent(rev, client.BookmakerKey, client.BookmakerName)
		events = append(events, evOdds)

		kickoff := time.UnixMilli(rev.EstimateStartTime).UTC()
		var entries []app.QualifyingMarketEntry
		for _, m := range evOdds.Markets {
			for _, o := range m.Outcomes {
				cid, sel, ok := odds.NormalizeMarketSelection(m.Key, o)
				if !ok {
					continue
				}
				if cid == "EXCLUDED_TOTAL_GOALS" || cid == "DOUBLE_CHANCE" || cid == "BTTS" || cid == "TOTAL_GOALS_2_5" {
					entries = append(entries, app.QualifyingMarketEntry{
						MarketID:        cid,
						MarketName:      cid,
						Category:        "GOALS",
						SelectionKey:    sel,
						SelectionLabel:  sel,
						Probability:     0.82,
						ProbabilityPct:  82.0,
						ThresholdPct:    75.0,
						ThresholdSource: "GLOBAL",
						ModelID:         "shadow-test-model",
						ModelVersion:    "1.0.0",
						ForecastID:      "shadow-fc-" + rev.EventID,
						PredictedAt:     now,
						Freshness:       "FRESH",
					})
				}
			}
		}
		recFixtures = append(recFixtures, app.RecommendedFixtureInput{
			Competition: app.Competition{
				ID:      rev.TournamentID,
				Name:    rev.TournamentName,
				Country: rev.CategoryName,
			},
			Fixture: app.Fixture{
				ID:        rev.EventID,
				KickoffAt: kickoff,
				Status:    "SCHEDULED",
				Home:      app.Team{ID: rev.HomeTeamID, Name: rev.HomeTeamName},
				Away:      app.Team{ID: rev.AwayTeamID, Name: rev.AwayTeamName},
			},
			HomeAliases:               []string{rev.HomeTeamName},
			AwayAliases:               []string{rev.AwayTeamName},
			QualifyingCount:           len(entries),
			GlobalDefaultThresholdPct: 75.0,
			PolicyVersion:             1,
			Markets:                   entries,
		})
	}

	snap := odds.DayOddsSnapshot{
		Provider:    sportybetdirect.ProviderName,
		Bookmaker:   client.BookmakerKey,
		Region:      client.Region,
		FetchedAt:   now,
		ProcessedAt: now,
		Events:      events,
	}

	input := app.RecommendedDayInput{
		Date:                      matchdayDate,
		Timezone:                  "Africa/Lagos",
		WindowStartUTC:            now.Add(-1 * time.Hour),
		WindowEndUTC:              now.Add(time.Duration(timelineH) * time.Hour),
		GlobalDefaultThresholdPct: 75.0,
		MinRecommendedOdds:        minOdds,
		PolicyVersion:             1,
		TotalFixtures:             len(recFixtures),
		Fixtures:                  recFixtures,
	}
	baseResp := app.BuildRecommendedDay(input, snap, nil, now, 6*time.Hour)

	// Replay with shifted odds (+0.08 / -0.08) to verify price changes affect eligibility deterministically.
	shiftedEvents := make([]odds.EventOdds, len(events))
	for i, ev := range events {
		copyEv := ev
		copyEv.Markets = make([]odds.MarketOdds, len(ev.Markets))
		for j, m := range ev.Markets {
			copyM := m
			copyM.Outcomes = make([]odds.OutcomeOdds, len(m.Outcomes))
			for k, o := range m.Outcomes {
				copyO := o
				if copyO.Price < minOdds+0.05 {
					copyO.Price = math.Round((copyO.Price-0.08)*100) / 100
					if copyO.Price <= 1.01 {
						copyO.Price = 1.02
					}
				} else {
					copyO.Price = math.Round((copyO.Price+0.08)*100) / 100
				}
				copyM.Outcomes[k] = copyO
			}
			copyEv.Markets[j] = copyM
		}
		shiftedEvents[i] = copyEv
	}
	shiftedSnap := snap
	shiftedSnap.Events = shiftedEvents
	shiftedResp := app.BuildRecommendedDay(input, shiftedSnap, nil, now, 6*time.Hour)

	out := map[string]any{
		"generated_at_utc":      now,
		"provider":              sportybetdirect.ProviderName,
		"min_recommended_odds":  minOdds,
		"fixtures_evaluated":    len(recFixtures),
		"baseline_summary":      baseResp.Summary,
		"baseline_provider":     baseResp.OddsProvider,
		"baseline_fixtures":     baseResp.Fixtures,
		"price_shifted_summary": shiftedResp.Summary,
		"price_shifted_recs":    shiftedResp.Fixtures,
	}
	path := filepath.Join(outDir, fmt.Sprintf("shadow-%s.json", now.Format("20060102T150405Z")))
	writeJSON(path, out)
	fmt.Printf("SHADOW OK: fixtures=%d base_rec=%d base_total_picks=%d base_prob_only=%d shifted_rec=%d shifted_total_picks=%d saved=%s\n",
		len(recFixtures), baseResp.Summary.RecommendedFixtures, baseResp.Summary.TotalRecommendations, baseResp.Summary.ProbabilityOnlyFixtures,
		shiftedResp.Summary.RecommendedFixtures, shiftedResp.Summary.TotalRecommendations, path)
}

func eventCanonicalMap(ev odds.EventOdds) map[string]float64 {
	out := make(map[string]float64)
	for _, m := range ev.Markets {
		for _, o := range m.Outcomes {
			cid, sel, ok := odds.NormalizeMarketSelection(m.Key, o)
			if !ok {
				continue
			}
			out[cid+"|"+sel] = o.Price
		}
	}
	return out
}

func pairKey(h, a string) string {
	return odds.NormalizeTeamName(h) + "|" + odds.NormalizeTeamName(a)
}

func pairKeyStripped(h, a string) string {
	return odds.NormalizeTeamNameStripped(h) + "|" + odds.NormalizeTeamNameStripped(a)
}

func splitPipe(k string) (string, string) {
	p := strings.SplitN(k, "|", 2)
	if len(p) == 2 {
		return p[0], p[1]
	}
	return k, ""
}

func absDuration(d time.Duration) time.Duration {
	if d < 0 {
		return -d
	}
	return d
}

func errString(err error) string {
	if err == nil {
		return ""
	}
	return err.Error()
}

func writeJSON(path string, v any) {
	data, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		log.Fatalf("marshal json: %v", err)
	}
	if err := os.WriteFile(path, data, 0o644); err != nil {
		log.Fatalf("write %s: %v", path, err)
	}
}

func init() {
	_ = sort.Strings
}
