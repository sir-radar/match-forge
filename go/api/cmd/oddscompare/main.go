package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"football-forecasting/go/api/internal/app"
	"football-forecasting/go/api/internal/oddfeeds"
	"football-forecasting/go/api/internal/oddscompare"
	"football-forecasting/go/api/internal/oddsrelay"
)

func main() {
	var (
		hoursAhead = flag.Int("hours", 48, "Lookahead window in hours for upcoming pre-match canonical fixtures")
		maxUnits   = flag.Int("max-units", 0, "Override ODDFEEDS_MAX_REQUEST_UNITS (default from env or 20)")
		persist    = flag.Bool("persist", false, "Persist OddFeeds quotes to football.recommendation_odds_quotes when ODDFEEDS_ENABLED=true")
		outDir     = flag.String("out-dir", ".local/tmp/oddfeeds-comparison", "Directory for JSON and Markdown comparison reports")
	)
	flag.Parse()

	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()

	dbURL := strings.TrimSpace(os.Getenv("DATABASE_URL"))
	if dbURL == "" {
		log.Fatal("DATABASE_URL is required")
	}
	pool, err := pgxpool.New(ctx, dbURL)
	if err != nil {
		log.Fatalf("connect postgres: %v", err)
	}
	defer pool.Close()

	now := time.Now().UTC()
	windowStart := now
	windowEnd := now.Add(time.Duration(*hoursAhead) * time.Hour)

	targets, err := loadTargetFixtures(ctx, pool, windowStart, windowEnd, 200)
	if err != nil {
		log.Fatalf("load target fixtures: %v", err)
	}

	relayKey := strings.TrimSpace(os.Getenv("ODDS_RELAY_API_KEY"))
	relayBase := strings.TrimSpace(os.Getenv("ODDS_RELAY_BASE_URL"))
	relayClient := oddsrelay.NewClient(relayKey, relayBase)
	relaySnap, relayErr := relayClient.FetchSoccerDayOdds(ctx, windowStart, windowEnd, false)

	feedsEnabled := strings.EqualFold(strings.TrimSpace(os.Getenv("ODDFEEDS_ENABLED")), "true")
	feedsKey := strings.TrimSpace(os.Getenv("ODD_FEEDS_API_KEY"))
	feedsBase := strings.TrimSpace(os.Getenv("ODDFEEDS_BASE_URL"))
	budget := positiveEnvInt("ODDFEEDS_MAX_REQUEST_UNITS", oddfeeds.DefaultMaxRequestUnits)
	if *maxUnits > 0 {
		budget = *maxUnits
	}
	rateLim := positiveEnvInt("ODDFEEDS_RATE_LIMIT_PER_MIN", oddfeeds.DefaultRateLimitPerMin)

	feedsClient := oddfeeds.NewClient(feedsEnabled, feedsKey, feedsBase, budget, rateLim, nil)
	var feedsCol oddfeeds.DayCollection
	var feedsErr error
	if feedsEnabled {
		countries := uniqueCountries(targets)
		targetTeamSet := buildTargetTeamSet(targets)
		feedsCol, feedsErr = feedsClient.FetchDayCollection(ctx, windowStart, windowEnd, oddfeeds.CollectionOptions{
			TargetCountries: countries,
			MatchFilter: func(m oddfeeds.Match) bool {
				h := oddsrelay.NormalizeTeamName(m.Teams.Home)
				a := oddsrelay.NormalizeTeamName(m.Teams.Away)
				hs := oddsrelay.NormalizeTeamNameStripped(m.Teams.Home)
				as := oddsrelay.NormalizeTeamNameStripped(m.Teams.Away)
				return (targetTeamSet[h] || targetTeamSet[hs]) && (targetTeamSet[a] || targetTeamSet[as])
			},
			IncludeOddsSeen:   true,
			MaxOddsSeenSample: 50,
			OddTypeIDs:        oddfeeds.SupportedOddTypeIDs(),
		})
	} else {
		feedsErr = &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnconfigured,
			Code:    "oddfeeds_disabled",
			Message: "ODDFEEDS_ENABLED is false; zero OddFeeds requests sent",
		}
	}

	report := oddscompare.BuildReport(targets, windowStart, windowEnd, now, relaySnap, relayErr, feedsCol, feedsErr)

	if *persist && feedsEnabled && feedsErr == nil && len(feedsCol.Snapshot.Events) > 0 {
		store := app.NewPostgresProductStore(pool)
		appTargets := make([]app.TargetPreKickoffFixture, 0, len(targets))
		for _, t := range targets {
			appTargets = append(appTargets, app.TargetPreKickoffFixture{
				FixtureID:       t.FixtureID,
				MatchdayDate:    t.MatchdayDate,
				CompetitionID:   t.CompetitionID,
				CompetitionName: t.CompetitionName,
				CountryName:     t.CountryName,
				KickoffAtUTC:    t.KickoffAtUTC,
				HomeTeamID:      t.HomeTeamID,
				HomeTeamName:    t.HomeTeamName,
				HomeAliases:     t.HomeAliases,
				AwayTeamID:      t.AwayTeamID,
				AwayTeamName:    t.AwayTeamName,
				AwayAliases:     t.AwayAliases,
			})
		}
		quotes := app.BuildOddFeedsQuotesFromCollection(appTargets, feedsCol, now, 6*time.Hour)
		inserted, perr := store.RecordRecommendationOddsQuotes(ctx, quotes)
		if perr != nil {
			log.Printf("warning: failed to persist OddFeeds quotes: %v", perr)
		} else {
			fmt.Printf("Persisted %d/%d OddFeeds quotes to football.recommendation_odds_quotes\n", inserted, len(quotes))
		}
		if uerr := store.RecordOddsProviderUsage(ctx, oddfeeds.ProviderName, now, "oddscompare", feedsCol.UnitsUsed, feedsCol.RequestsSent, "OK"); uerr != nil {
			log.Printf("warning: failed to record OddFeeds usage: %v", uerr)
		}
	}

	if err := os.MkdirAll(*outDir, 0o755); err != nil {
		log.Fatalf("mkdir %s: %v", *outDir, err)
	}
	stamp := now.Format("20060102T150405Z")
	jsonPath := filepath.Join(*outDir, fmt.Sprintf("oddfeeds-comparison-%s.json", stamp))
	mdPath := filepath.Join(*outDir, fmt.Sprintf("oddfeeds-comparison-%s.md", stamp))

	jsonBytes, err := json.MarshalIndent(report, "", "  ")
	if err != nil {
		log.Fatalf("marshal report: %v", err)
	}
	if err := os.WriteFile(jsonPath, jsonBytes, 0o644); err != nil {
		log.Fatalf("write json: %v", err)
	}
	if err := os.WriteFile(mdPath, []byte(oddscompare.RenderMarkdown(report)), 0o644); err != nil {
		log.Fatalf("write markdown: %v", err)
	}

	fmt.Printf("Comparison complete: targets=%d, oddsrelay_matched=%d, oddfeeds_matched=%d, oddfeeds_units=%d\n",
		report.TargetFixturesCount, report.Coverage.OddsRelayFound, report.Coverage.OddFeedsFound, report.OddFeedsUnitsUsed)
	fmt.Printf("Reports written: %s and %s\n", jsonPath, mdPath)
}

func loadTargetFixtures(
	ctx context.Context,
	pool *pgxpool.Pool,
	startUTC, endUTC time.Time,
	limit int,
) ([]oddscompare.TargetFixture, error) {
	rows, err := pool.Query(ctx, `
		SELECT
			pf.fixture_id::text,
			(pf.kickoff_at AT TIME ZONE 'Africa/Lagos')::date::text AS matchday_date,
			pf.competition_id::text,
			COALESCE(pc.name, '') AS competition_name,
			COALESCE(pc.geographic_scope, pc.country, '') AS country_name,
			pf.kickoff_at,
			ht.team_id::text,
			ht.name,
			at.team_id::text,
			at.name
		FROM football.product_fixtures pf
		LEFT JOIN football.product_competitions pc
		  ON pc.competition_id = pf.competition_id
		JOIN football.product_teams ht
		  ON ht.team_id = pf.home_team_id
		JOIN football.product_teams at
		  ON at.team_id = pf.away_team_id
		WHERE pf.identity_status = 'VERIFIED'
		  AND pf.status NOT IN ('FINISHED', 'POSTPONED', 'CANCELLED', 'ABANDONED', 'AWARDED')
		  AND pf.kickoff_at >= $1
		  AND pf.kickoff_at <= $2
		ORDER BY pf.kickoff_at ASC, pf.fixture_id ASC
		LIMIT $3
	`, startUTC.UTC(), endUTC.UTC(), limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	var targets []oddscompare.TargetFixture
	teamIDSet := make(map[string]struct{})
	for rows.Next() {
		var tf oddscompare.TargetFixture
		if err := rows.Scan(
			&tf.FixtureID, &tf.MatchdayDate, &tf.CompetitionID, &tf.CompetitionName, &tf.CountryName,
			&tf.KickoffAtUTC, &tf.HomeTeamID, &tf.HomeTeamName, &tf.AwayTeamID, &tf.AwayTeamName,
		); err != nil {
			return nil, err
		}
		tf.KickoffAtUTC = tf.KickoffAtUTC.UTC()
		tf.HomeAliases = []string{tf.HomeTeamName}
		tf.AwayAliases = []string{tf.AwayTeamName}
		targets = append(targets, tf)
		if tf.HomeTeamID != "" {
			teamIDSet[tf.HomeTeamID] = struct{}{}
		}
		if tf.AwayTeamID != "" {
			teamIDSet[tf.AwayTeamID] = struct{}{}
		}
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(targets) == 0 {
		return targets, nil
	}

	teamIDs := make([]string, 0, len(teamIDSet))
	for id := range teamIDSet {
		teamIDs = append(teamIDs, id)
	}
	aliasRows, err := pool.Query(ctx, `
		SELECT team_id::text, alias_name
		FROM (
			SELECT team_id, normalized_name AS alias_name
			FROM football.product_team_aliases
			WHERE team_id = ANY($1::uuid[])
			  AND btrim(normalized_name) <> ''
			UNION
			SELECT team_id, alias_name
			FROM football.canonical_team_aliases
			WHERE team_id = ANY($1::uuid[])
			  AND active
			  AND btrim(alias_name) <> ''
		) combined
	`, teamIDs)
	if err == nil {
		defer aliasRows.Close()
		byTeam := make(map[string][]string)
		for aliasRows.Next() {
			var tid, alias string
			if scanErr := aliasRows.Scan(&tid, &alias); scanErr == nil {
				byTeam[tid] = append(byTeam[tid], alias)
			}
		}
		for i := range targets {
			targets[i].HomeAliases = append([]string{targets[i].HomeTeamName}, byTeam[targets[i].HomeTeamID]...)
			targets[i].AwayAliases = append([]string{targets[i].AwayTeamName}, byTeam[targets[i].AwayTeamID]...)
		}
	}
	return targets, nil
}

func buildTargetTeamSet(targets []oddscompare.TargetFixture) map[string]bool {
	set := make(map[string]bool, len(targets)*4)
	for _, t := range targets {
		names := make([]string, 0, 2+len(t.HomeAliases)+len(t.AwayAliases))
		names = append(names, t.HomeTeamName, t.AwayTeamName)
		names = append(names, t.HomeAliases...)
		names = append(names, t.AwayAliases...)
		for _, name := range names {
			if n := oddsrelay.NormalizeTeamName(name); n != "" {
				set[n] = true
			}
			if s := oddsrelay.NormalizeTeamNameStripped(name); s != "" {
				set[s] = true
			}
		}
	}
	return set
}

func uniqueCountries(targets []oddscompare.TargetFixture) []string {
	set := make(map[string]struct{})
	for _, t := range targets {
		c := strings.TrimSpace(t.CountryName)
		if c != "" {
			set[c] = struct{}{}
		}
	}
	out := make([]string, 0, len(set))
	for c := range set {
		out = append(out, c)
	}
	sort.Strings(out)
	return out
}

func positiveEnvInt(name string, fallback int) int {
	raw := strings.TrimSpace(os.Getenv(name))
	if raw == "" {
		return fallback
	}
	n, err := strconv.Atoi(raw)
	if err != nil || n <= 0 {
		return fallback
	}
	return n
}
