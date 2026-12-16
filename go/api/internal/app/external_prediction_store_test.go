package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"testing"
	"time"
)

func TestExternalPredictionReadersDatabase(t *testing.T) {
	store, counter := performanceDatabaseStore(t)
	first, second := verifyExternalPages(t, store)
	verifyExternalPageIdentities(t, first, second)
	verifyExternalConsensus(t, first)
	verifyExternalDayMatchesWholeRead(t, store, first, second)
	verifyExternalConsensusTimeLimit(t, store)
	verifyExternalSourceMetrics(t, store, counter)
	verifyExternalRegistry(t, store)
	verifyExternalCollectionActivity(t, store)
	verifyExternalArchiveChunks(t, store)
	verifyExternalPerformanceCohorts(t, store)
	verifyExternalPendingCorrection(t, store)
}

func verifyExternalPages(t *testing.T, store *PostgresProductStore) (ExternalPredictionPage, ExternalPredictionPage) {
	t.Helper()
	first, err := store.ExternalPredictions(context.Background(), ExternalPredictionFilters{Page: 1, PageSize: 20})
	if err != nil {
		t.Fatal(err)
	}
	second, err := store.ExternalPredictions(context.Background(), ExternalPredictionFilters{Page: 2, PageSize: 20})
	if err != nil {
		t.Fatal(err)
	}
	if len(first.Predictions) != 20 || len(second.Predictions) != 8 || first.Pagination.TotalItems != 28 {
		t.Fatalf("incorrect bounded page counts: %+v %+v", first.Pagination, second.Pagination)
	}
	return first, second
}

func verifyExternalPageIdentities(t *testing.T, pages ...ExternalPredictionPage) {
	t.Helper()
	ids := map[string]bool{}
	for _, page := range pages {
		for _, row := range page.Predictions {
			if ids[row.ID] {
				t.Fatal("duplicate across pages")
			}
			ids[row.ID] = true
		}
	}
}

func verifyExternalConsensus(t *testing.T, page ExternalPredictionPage) {
	t.Helper()
	if len(page.Consensus) != 1 {
		t.Fatalf("invalid consensus groups: %+v", page.Consensus)
	}
	item := page.Consensus[0]
	if item.Count != 2 || item.Total != 2 || item.Market != "RESULT_1X2" || item.Conflicting != 0 {
		t.Fatalf("invalid independent-source consensus: %+v", item)
	}
}

// A dated read ranks only that day's predictions; its rows must not differ from
// the read that ranks every prediction.
func verifyExternalDayMatchesWholeRead(t *testing.T, store *PostgresProductStore, pages ...ExternalPredictionPage) {
	t.Helper()
	byDay := map[string][]ExternalPrediction{}
	for _, page := range pages {
		for _, row := range page.Predictions {
			byDay[row.PredictionDate] = append(byDay[row.PredictionDate], row)
		}
	}
	for day, want := range byDay {
		date, err := time.Parse(time.DateOnly, day)
		if err != nil {
			t.Fatal(err)
		}
		got, err := store.ExternalPredictions(context.Background(), ExternalPredictionFilters{Date: date, Page: 1, PageSize: 100})
		if err != nil {
			t.Fatal(err)
		}
		gotJSON, _ := json.Marshal(got.Predictions)
		wantJSON, _ := json.Marshal(want)
		if string(gotJSON) != string(wantJSON) {
			t.Fatalf("%s: dated read differs from the whole read:\n%s\n%s", day, gotJSON, wantJSON)
		}
	}
}

func verifyExternalConsensusTimeLimit(t *testing.T, store *PostgresProductStore) {
	t.Helper()
	ctx := context.Background()
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = tx.Rollback(ctx) }()
	rows, available, err := readOptionalConsensus(ctx, tx, ExternalPredictionFilters{}, time.Millisecond)
	if err != nil || available || rows == nil || len(rows) != 0 {
		t.Fatalf("slow consensus must be reported, not returned or failed: %v %v %v", rows, available, err)
	}
	// The prediction read continues in the same transaction without the limit.
	if _, err := tx.Exec(ctx, "SELECT pg_sleep(0.01)"); err != nil {
		t.Fatal(err)
	}
	if rows, available, err = readOptionalConsensus(ctx, tx, ExternalPredictionFilters{}, externalConsensusTimeout); err != nil || !available || len(rows) != 1 {
		t.Fatalf("consensus must recover: %v %v %v", rows, available, err)
	}
}

func verifyExternalSourceMetrics(t *testing.T, store *PostgresProductStore, counter *performanceQueryCounter) {
	t.Helper()
	counter.queries.Store(0)
	sources, err := store.ExternalPredictionSources(context.Background(), ExternalPredictionFilters{Source: "r2bet"})
	if err != nil {
		t.Fatal(err)
	}
	// One aggregate statement (cacheable) and one for the live source rows,
	// whatever the number of sources or predictions (V3 R12).
	if counter.queries.Load() != 2 {
		t.Fatalf("source aggregation uses %d queries", counter.queries.Load())
	}
	if len(sources) != 1 {
		t.Fatalf("unexpected source scope: %+v", sources)
	}
	source := sources[0]
	verifyUnobservedCollection(t, source)
	if source.TrackedSelections != 2 || source.SettledSelections != 1 || source.CorrectSelections != 1 || source.RetrospectiveSelections != 1 {
		t.Fatalf("incorrect current/prospective denominators: %+v", source)
	}
}

func verifyExternalRegistry(t *testing.T, store *PostgresProductStore) {
	t.Helper()
	ctx := context.Background()
	registry, err := store.ExternalSourceRegistry(ctx, "R2Bet.COM", ExternalPredictionFilters{Page: 50})
	if err != nil {
		t.Fatal(err)
	}
	if registry.Pagination != (Pagination{Page: 1, PageSize: 20, TotalItems: 1, TotalPages: 1}) ||
		len(registry.Sources) != 1 || registry.Sources[0].TrackedSelections != 2 ||
		!slices.Equal([]string{registry.Sources[0].Code, registry.Runtime["r2bet"].Engine}, []string{"r2bet", "CUSTOM"}) {
		t.Fatalf("unexpected filtered registry: %+v", registry)
	}
	empty, err := store.ExternalSourceRegistry(ctx, "no such source", ExternalPredictionFilters{})
	if err != nil || empty.Registered != registry.Registered || empty.Pagination.TotalItems != 0 ||
		len(empty.Sources) != 0 {
		t.Fatalf("unexpected empty registry: %+v %v", empty, err)
	}
}

func verifyExternalCollectionActivity(t *testing.T, store *PostgresProductStore) {
	t.Helper()
	ctx := context.Background()
	_, err := store.pool.Exec(ctx, `INSERT INTO football.external_prediction_collection_attempts
		(source_code,prediction_date,source_page,status,attempted,parsed,collected_at)
		SELECT 'r2bet',DATE '2026-09-30','https://r2bet.com',status,attempted,parsed,
			statement_timestamp()-age
		FROM (VALUES ('ENABLED',true,2,interval '8 days'),
		    ('NO_PREDICTIONS',true,0,interval '1 hour'),('PARTIAL',true,1,interval '2 hours'),
		    ('PARSER_BROKEN',true,0,interval '3 hours'),('NO_DATE_PAGE',false,0,interval '4 hours'))
		AS test(status,attempted,parsed,age)`)
	if err != nil {
		t.Fatal(err)
	}
	activity, err := store.ExternalCollectionActivity(ctx, "r2bet", 1, 20, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	got := []int{activity.Successful, activity.Partial, activity.Failed, activity.Skipped, activity.Pagination.TotalItems}
	if want := []int{1, 1, 1, 1, 5}; !slices.Equal(got, want) {
		t.Fatalf("activity counts %v, want %v", got, want)
	}
	if len(activity.Daily) == 0 {
		t.Fatal("recent attempts were missing from the trend")
	}
	if len(activity.Attempts) != 5 || activity.LastSuccess == nil ||
		!activity.Attempts[0].RecordedAt.Equal(*activity.LastSuccess) {
		t.Fatalf("unexpected activity ordering: %+v", activity)
	}
	verifyCollectionActivitySnapshot(t, store, activity.ReadAt)
}

// Pages read with the first page's snapshot keep their rows and total when new
// attempts are recorded between page loads; a fresh read includes them.
func verifyCollectionActivitySnapshot(t *testing.T, store *PostgresProductStore, snapshot time.Time) {
	t.Helper()
	ctx := context.Background()
	first, err := store.ExternalCollectionActivity(ctx, "r2bet", 1, 20, snapshot)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = store.pool.Exec(ctx, `INSERT INTO football.external_prediction_collection_attempts
		(source_code,prediction_date,source_page,status,attempted,parsed)
		VALUES ('r2bet',DATE '2026-09-30','https://r2bet.com','ENABLED',true,1)`); err != nil {
		t.Fatal(err)
	}
	second, err := store.ExternalCollectionActivity(ctx, "r2bet", 1, 20, snapshot)
	if err != nil {
		t.Fatal(err)
	}
	if second.Pagination.TotalItems != first.Pagination.TotalItems || second.Attempts[0].ID != first.Attempts[0].ID ||
		!second.ReadAt.Equal(snapshot) {
		t.Fatalf("snapshot page changed: %d then %d items", first.Pagination.TotalItems, second.Pagination.TotalItems)
	}
	fresh, err := store.ExternalCollectionActivity(ctx, "r2bet", 1, 20, time.Time{})
	if err != nil || fresh.Pagination.TotalItems != first.Pagination.TotalItems+1 {
		t.Fatalf("fresh read = %+v, %v", fresh.Pagination, err)
	}
}

func verifyExternalPerformanceCohorts(t *testing.T, store *PostgresProductStore) {
	t.Helper()
	value, err := store.externalSourcePerformance(context.Background(), ExternalPredictionFilters{Source: "r2bet", Market: "RESULT_1X2"})
	if err != nil {
		t.Fatal(err)
	}
	var result struct {
		Cohorts []struct {
			Market  string
			Won     int
			Lost    int
			Tracked int
		}
	}
	if err := json.Unmarshal(value, &result); err != nil {
		t.Fatal(err)
	}
	if len(result.Cohorts) != 2 {
		t.Fatalf("expected a market total and one trend bucket, got %s", value)
	}
	for _, cohort := range result.Cohorts {
		if cohort.Market != "RESULT_1X2" || cohort.Won != 1 || cohort.Lost != 0 || cohort.Tracked != 1 {
			t.Fatalf("unexpected market cohort: %+v", cohort)
		}
	}
}

func verifyUnobservedCollection(t *testing.T, source ExternalPredictionSource) {
	t.Helper()
	if source.LastCollectionAt != nil || source.LastCollectionStatus != nil {
		t.Fatalf("missing collection evidence was given a health status: %+v", source)
	}
}

func verifyExternalPendingCorrection(t *testing.T, store *PostgresProductStore) {
	t.Helper()
	ctx := context.Background()
	if _, err := store.pool.Exec(ctx, "UPDATE football.product_fixtures SET home_score=0,away_score=3"); err != nil {
		t.Fatal(err)
	}
	sources, err := store.ExternalPredictionSources(ctx, ExternalPredictionFilters{Source: "r2bet"})
	if err != nil {
		t.Fatal(err)
	}
	if len(sources) != 1 || sources[0].SettledSelections != 1 || sources[0].SettledHitRate == nil || *sources[0].SettledHitRate != 1 {
		t.Fatalf("pending correction changed accepted settlement: %+v", sources)
	}
	verifyExternalPendingReports(t, store)
	cancelled, cancel := context.WithCancel(ctx)
	cancel()
	if _, err := store.ExternalPredictions(cancelled, ExternalPredictionFilters{}); !errors.Is(err, context.Canceled) {
		t.Fatalf("cancellation lost: %v", err)
	}
}

// Seeded by test_rebinding_to_a_different_fixture_cannot_change_a_final_settlement.
func TestExternalPredictionRebindDatabase(t *testing.T) {
	store, _ := performanceDatabaseStore(t)
	ctx := context.Background()
	filters := ExternalPredictionFilters{Source: "manual_import"}
	page, err := store.ExternalPredictions(ctx, filters)
	if err != nil || len(page.Predictions) != 1 {
		t.Fatalf("rebound prediction page: %+v, %v", page, err)
	}
	row := page.Predictions[0]
	if row.MatchStatus != "MATCHED" || row.SettlementState != "WON" || row.SettlementVerificationReason == nil {
		t.Fatalf("accepted result must remain visible with verification pending: %+v", row)
	}
	sources, err := store.ExternalPredictionSources(ctx, filters)
	if err != nil || len(sources) != 1 {
		t.Fatalf("rebound prediction sources: %+v, %v", sources, err)
	}
	source := sources[0]
	if counts := [3]int{source.ProspectiveSelections, source.SettledSelections, source.CorrectSelections}; counts != [3]int{1, 0, 0} {
		t.Fatalf("replacement fixture received prior result credit: %+v", source)
	}
	verifyNoExternalResultAttribution(t, store, filters)
}

func verifyNoExternalResultAttribution(t *testing.T, store *PostgresProductStore, filters ExternalPredictionFilters) {
	t.Helper()
	report, err := store.externalSourcePerformance(context.Background(), filters)
	if err != nil {
		t.Fatal(err)
	}
	var response struct {
		Cohorts []struct {
			Tracked int `json:"tracked"`
			Settled int `json:"settled"`
			Won     int `json:"won"`
			Pending int `json:"pending"`
		} `json:"cohorts"`
	}
	if err := json.Unmarshal(report, &response); err != nil || len(response.Cohorts) == 0 {
		t.Fatalf("invalid Admin performance report: %s, %v", report, err)
	}
	for _, row := range response.Cohorts {
		if row.Tracked != 1 || row.Settled != 0 || row.Won != 0 || row.Pending != 1 {
			t.Fatalf("Admin performance counted an unrelated result: %s", report)
		}
	}
}

func TestExternalPredictionArchiveBoundDatabase(t *testing.T) {
	store, counter := performanceDatabaseStore(t)
	ctx, cancel := context.WithTimeout(context.Background(), defaultHandlerTimeout)
	defer cancel()
	counter.queries.Store(0)
	started := time.Now()
	page, err := store.ExternalPredictions(ctx, ExternalPredictionFilters{PageSize: 100})
	if err != nil {
		t.Fatal(err)
	}
	elapsed := time.Since(started)
	if len(page.Predictions) != 100 || page.Pagination.TotalItems != 5001 {
		t.Fatalf("archive page is not bounded: %+v rows=%d", page.Pagination, len(page.Predictions))
	}
	t.Logf("5001 current selections: page/aggregate latency=%s queries=%d rows=%d", elapsed, counter.queries.Load(), len(page.Predictions))
	sources, err := store.ExternalPredictionSources(ctx, ExternalPredictionFilters{Source: "manual_import"})
	if err != nil || len(sources) != 1 || sources[0].TrackedSelections != 5000 {
		t.Fatalf("archive source aggregate: %+v %v", sources, err)
	}
}

func TestExternalPredictionContinuousArchiveDatabase(t *testing.T) {
	store, counter := performanceDatabaseStore(t)
	ctx, cancel := context.WithTimeout(context.Background(), defaultHandlerTimeout)
	defer cancel()
	var day time.Time
	if err := store.pool.QueryRow(ctx, "SELECT CURRENT_DATE").Scan(&day); err != nil {
		t.Fatal(err)
	}
	counter.queries.Store(0)
	started := time.Now()
	archive, err := store.ExternalPredictions(ctx, ExternalPredictionFilters{Archive: true, Date: day})
	if err != nil || len(archive.Predictions) != 5001 {
		t.Fatalf("selected day rows=%d error=%v", len(archive.Predictions), err)
	}
	elapsed := time.Since(started)
	payload, err := json.Marshal(archive.Predictions)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("5001 daily selections: store latency=%s queries=%d records_bytes=%d", elapsed, counter.queries.Load(), len(payload))
	started = time.Now()
	filtered, err := store.ExternalPredictions(ctx, ExternalPredictionFilters{
		Archive: true, Date: day, Search: "Home 5000", Competition: "Synthetic",
		Settlement: "PENDING", Source: "manual_import",
	})
	if err != nil || len(filtered.Predictions) != 1 || filtered.Predictions[0].HomeTeam != "Home 5000" {
		t.Fatalf("filtered rows=%d error=%v", len(filtered.Predictions), err)
	}
	t.Logf("5001 daily selections: filtered store latency=%s", time.Since(started))
}

func TestReviewedExternalAccuracyDatabase(t *testing.T) {
	store, _ := performanceDatabaseStore(t)
	sources, err := store.ExternalPredictionSources(context.Background(), ExternalPredictionFilters{Source: "manual_import"})
	if err != nil {
		t.Fatal(err)
	}
	if len(sources) != 1 || sources[0].SettledSelections != 0 || sources[0].RetrospectiveSelections != 1 {
		t.Fatalf("post-kickoff identity review received prospective credit: %+v", sources)
	}
}

func verifyExternalPendingReports(t *testing.T, store *PostgresProductStore) {
	t.Helper()
	page, err := store.ExternalPredictions(context.Background(), ExternalPredictionFilters{Source: "r2bet"})
	if err != nil {
		t.Fatal(err)
	}
	if len(page.Predictions) != 2 {
		t.Fatalf("pending selections disappeared: %+v", page.Pagination)
	}
	for _, prediction := range page.Predictions {
		if prediction.ComparisonStatus != "READY" || prediction.MatchForgeProbability == nil {
			t.Fatalf("pending validation hid a published comparison: %+v", prediction)
		}
	}
	all, err := store.ExternalPredictions(context.Background(), ExternalPredictionFilters{})
	if err != nil || len(all.Consensus) != 1 {
		t.Fatalf("settlement refresh changed external consensus: %+v, %v", all.Consensus, err)
	}
}

// Seeded by tests/integration/test_external_contextual_matching.py: one pre-kickoff
// pick linked by the contextual policy, settled without an internal forecast.
func TestExternalContextualAssociationDatabase(t *testing.T) {
	store, _ := performanceDatabaseStore(t)
	ctx := context.Background()
	day := time.Date(2030, 1, 1, 0, 0, 0, 0, time.UTC)
	page, err := store.ExternalPredictions(ctx, ExternalPredictionFilters{Archive: true, Date: day})
	if err != nil || len(page.Predictions) != 1 {
		t.Fatalf("rows=%d error=%v", len(page.Predictions), err)
	}
	item := page.Predictions[0]
	association := item.Association
	got := []string{item.MatchStatus, association.Classification, association.Reason,
		fmt.Sprint(association.SettlementEligible), valueOrEmpty(association.Basis),
		valueOrEmpty(association.Evaluation), valueOrEmpty(association.FixtureHomeTeam), item.SettlementState}
	want := []string{"CONTEXTUAL", "CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY", "true", "POLICY", "PROSPECTIVE", "Home", "WON"}
	if !slices.Equal(got, want) {
		t.Fatalf("contextual association not exposed: got %v want %v", got, want)
	}
	sources, err := store.ExternalPredictionSources(ctx, ExternalPredictionFilters{Source: "manual_import"})
	if err != nil || len(sources) != 1 || sources[0].SettledSelections != 1 || sources[0].ProspectiveSelections != 1 {
		t.Fatalf("contextual prospective settlement not counted: %+v error=%v", sources, err)
	}
}

// Seeded by test_new_twin_fixture_keeps_accepted_settlement_visible.
func TestExternalDisputedContextResultDatabase(t *testing.T) {
	store, _ := performanceDatabaseStore(t)
	filters := ExternalPredictionFilters{Source: "manual_import"}
	page, err := store.ExternalPredictions(context.Background(), filters)
	if err != nil || len(page.Predictions) != 1 {
		t.Fatalf("disputed prediction page: %+v, %v", page, err)
	}
	item := page.Predictions[0]
	if item.Association.Classification != "NEEDS_REVIEW" || item.SettlementState != "WON" || item.SettlementVerificationReason == nil {
		t.Fatalf("disputed fixture lost its accepted result or verification reason: %+v", item)
	}
	fixtureIDs := make([]string, 0, len(item.Association.Candidates))
	for _, candidate := range item.Association.Candidates {
		fixtureIDs = append(fixtureIDs, candidate.FixtureID)
	}
	wantFixtures := []string{"00000000-0000-0000-0000-000000001fa8", "00000000-0000-0000-0000-000000001ffe"}
	if item.Association.CandidateCount != len(wantFixtures) || !slices.Equal(fixtureIDs, wantFixtures) {
		t.Fatalf("want two independent canonical candidates, got %+v", item.Association)
	}
	verifyNoExternalResultAttribution(t, store, filters)
}

// Reading the archive in chunks returns exactly the rows of one whole read, in
// the same order, with one total; a snapshot before every collection is empty.
func verifyExternalArchiveChunks(t *testing.T, store *PostgresProductStore) {
	t.Helper()
	ctx := context.Background()
	whole, err := store.ExternalPredictions(ctx, ExternalPredictionFilters{Archive: true})
	if err != nil || len(whole.Predictions) <= 10 {
		t.Fatalf("whole archive = %d rows, %v", len(whole.Predictions), err)
	}
	ids := readArchiveInChunks(t, store, len(whole.Predictions))
	for index, item := range whole.Predictions {
		if index >= len(ids) || ids[index] != item.ID {
			t.Fatalf("chunked rows differ at %d: %d chunked of %d", index, len(ids), len(whole.Predictions))
		}
	}
	early, err := store.ExternalPredictions(ctx, ExternalPredictionFilters{Archive: true,
		Chunk: &ExternalPredictionChunk{Size: 10, AsOf: time.Date(2000, 1, 1, 0, 0, 0, 0, time.UTC)}})
	if err != nil || early.Chunk.Total != 0 || len(early.Predictions) != 0 {
		t.Fatalf("snapshot before collection = %d rows, %v", len(early.Predictions), err)
	}
}

// readArchiveInChunks follows the cursors of chunks of 10 and returns the ids.
func readArchiveInChunks(t *testing.T, store *PostgresProductStore, total int) []string {
	t.Helper()
	chunk := &ExternalPredictionChunk{Size: 10}
	var ids []string
	for reads := 0; chunk != nil && reads < 10; reads++ {
		page, err := store.ExternalPredictions(context.Background(), ExternalPredictionFilters{Archive: true, Chunk: chunk})
		if err != nil || page.Chunk.Total != total || (reads == 0) != (page.Consensus != nil) {
			t.Fatalf("chunk %d = total %d of %d, consensus %v, %v", reads, page.Chunk.Total, total, page.Consensus != nil, err)
		}
		for _, item := range page.Predictions {
			ids = append(ids, item.ID)
		}
		chunk = nil
		if page.Chunk.Next != nil {
			after, err := decodeExternalCursor(*page.Chunk.Next)
			if err != nil {
				t.Fatal(err)
			}
			chunk = &ExternalPredictionChunk{Size: 10, After: after, AsOf: page.Chunk.AsOf}
		}
	}
	return ids
}

func TestExternalConsensusExcludesScorelineDerivedRows(t *testing.T) {
	store, _ := performanceDatabaseStore(t)
	ctx := context.Background()

	beforeSources, err := store.ExternalPredictionSources(ctx, ExternalPredictionFilters{Source: "soccervital"})
	if err != nil || len(beforeSources) != 1 {
		t.Fatalf("failed to load baseline soccervital metrics: %+v, %v", beforeSources, err)
	}
	beforePerf, err := store.externalSourcePerformance(ctx, ExternalPredictionFilters{Source: "soccervital"})
	if err != nil {
		t.Fatal(err)
	}

	// Seed one native BTTS_YES and one SCORELINE_DERIVED BTTS_YES on the same verified fixture.
	// Consensus requires >= 2 independent native sources, so the derived row must NOT create consensus,
	// and must NOT inflate source-level Tracked/Prospective/Settled/Correct or performance cohorts.
	var fixtureID, sourcePage string
	err = store.pool.QueryRow(ctx, `
		SELECT effective_fixture_id::text, source_page
		FROM football.external_prediction_current
		WHERE effective_fixture_id IS NOT NULL AND market='RESULT_1X2'
		LIMIT 1
	`).Scan(&fixtureID, &sourcePage)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := store.pool.Exec(ctx, `
		INSERT INTO football.external_predictions
		(prediction_id, revision_sha256, source_code, source_page, prediction_date,
		 original_date_text, collected_at, fixture_id, competition_text, home_team_text,
		 away_team_text, market, selection, match_status, provider_metadata)
		VALUES
		(gen_random_uuid(), encode(sha256('native-btts'::bytea), 'hex'), 'r2bet', $1, CURRENT_DATE,
		 'today', now() - interval '2 hours', $2::uuid, 'Test', 'Home', 'Away',
		 'BTTS', 'BTTS_YES', 'MATCHED', '{"provenance":"PROVIDER_NATIVE"}'::jsonb),
		(gen_random_uuid(), encode(sha256('derived-btts'::bytea), 'hex'), 'soccervital', $1, CURRENT_DATE,
		 'today', now() - interval '2 hours', $2::uuid, 'Test', 'Home', 'Away',
		 'BTTS', 'BTTS_YES', 'MATCHED', '{"provenance":"SCORELINE_DERIVED","predicted_scoreline":"2-1"}'::jsonb)
	`, sourcePage, fixtureID); err != nil {
		t.Fatal(err)
	}

	page, err := store.ExternalPredictions(ctx, ExternalPredictionFilters{Page: 1, PageSize: 50, Market: "BTTS"})
	if err != nil {
		t.Fatal(err)
	}
	for _, item := range page.Consensus {
		if item.Market == "BTTS" {
			t.Fatalf("scoreline-derived selection must not inflate independent consensus: %+v", item)
		}
	}

	afterSources, err := store.ExternalPredictionSources(ctx, ExternalPredictionFilters{Source: "soccervital"})
	if err != nil || len(afterSources) != 1 {
		t.Fatalf("failed to load post-insert soccervital metrics: %+v, %v", afterSources, err)
	}
	if afterSources[0].TrackedSelections != beforeSources[0].TrackedSelections ||
		afterSources[0].ProspectiveSelections != beforeSources[0].ProspectiveSelections ||
		afterSources[0].SettledSelections != beforeSources[0].SettledSelections ||
		afterSources[0].CorrectSelections != beforeSources[0].CorrectSelections {
		t.Fatalf("scoreline-derived row inflated source metrics: before=%+v after=%+v", beforeSources[0], afterSources[0])
	}

	afterPerf, err := store.externalSourcePerformance(ctx, ExternalPredictionFilters{Source: "soccervital"})
	if err != nil {
		t.Fatal(err)
	}
	var beforeDoc, afterDoc struct {
		Cohorts []map[string]any `json:"cohorts"`
	}
	if err := json.Unmarshal(beforePerf, &beforeDoc); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(afterPerf, &afterDoc); err != nil {
		t.Fatal(err)
	}
	if fmt.Sprint(beforeDoc.Cohorts) != fmt.Sprint(afterDoc.Cohorts) {
		t.Fatalf("scoreline-derived row inflated performance cohorts: before=%v after=%v", beforeDoc.Cohorts, afterDoc.Cohorts)
	}
}
