import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { parseContext, parseFixtureGroups, parseLiveMatch, parsePerformance, parsePerformanceList, parsePredictions, parsePredictionPage, parseSyncRun, type SyncType } from "@/lib/contracts";
import { syncTypeLabel } from "@/lib/sync-labels";

const competition = { id: "c", name: "League", country: "Country", continent: "Europe", division: 1, type: "LEAGUE", season: "2026", availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: false, xg: false, team_stats: false }, availability_status: "FIXTURES_ONLY", sources: {} };
const fixture = { id: "f", kickoff_at: "2026-01-01T12:00:00Z", status: "SCHEDULED", home: { id: "h", name: "Home", crest_url: null }, away: { id: "a", name: "Away", crest_url: null }, home_score: null, away_score: null, venue: null, round: null, forecast_availability: "UNAVAILABLE", forecast: null };
const context = { fixture_id: "f", home_form: [], away_form: [], h2h: [], h2h_summary: { meetings: 0, home_wins: 0, draws: 0, away_wins: 0, home_goals: 0, away_goals: 0 }, home_team_statistics: null, away_team_statistics: null, standings: [], data_availability: {} };

describe("API contract boundary", () => {
  it("preserves duplicate fixtures within and across competition groups", () => {
    const groups = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture, fixture] }, { competition, fixtures: [fixture] }] });
    expect(groups.map((group) => [group.competition.id, group.fixtures.map(({ id }) => id)])).toEqual([
      ["c", ["f", "f"]],
      ["c", ["f"]],
    ]);
  });

  it("preserves separate canonical matches with the same teams and kickoff", () => {
    const groups = parseFixtureGroups({ groups: [{ competition, fixtures: [fixture, { ...fixture, id: "second-leg" }] }] });
    expect(groups[0].fixtures.map(({ id }) => id)).toEqual(["f", "second-leg"]);
  });

  it.each(["SCHEDULED", "LIVE", "HALF_TIME", "FINISHED", "POSTPONED", "CANCELLED", "ABANDONED", "SUSPENDED", "INTERRUPTED", "AWARDED"])("accepts canonical fixture state %s", (status) => {
    expect(parseFixtureGroups({ groups: [{ competition, fixtures: [{ ...fixture, status }] }] })[0].fixtures[0].status).toBe(status);
  });

  it.each(["UNKNOWN", "live", "IN_PLAY"])("rejects noncanonical fixture state %s", (status) => {
    expect(() => parseFixtureGroups({ groups: [{ competition, fixtures: [{ ...fixture, status }] }] })).toThrow(/status/);
  });

  it.each(["not-a-date", "2026-01-01", "2026-01-01T12:00:00", null])("rejects invalid required fixture time %s", (kickoff_at) => {
    expect(() => parseFixtureGroups({ groups: [{ competition, fixtures: [{ ...fixture, kickoff_at }] }] })).toThrow(/kickoff_at/);
  });

  it("validates form venue before using it as a domain value", () => {
    const form = { kickoff_at: fixture.kickoff_at, opponent: "Other", venue: "NEUTRAL", goals_for: 0, goals_against: 0, result: "D" };
    const standing = { position: 1, team_id: "t", team: "Team", played: 1, won: 1, drawn: 0, lost: 0, goals_for: 2, goals_against: 0, goal_difference: 2, points: 3 };
    const calculated = { ...standing, source_provider: "matchforge_results", basis: "CALCULATED_FROM_RESULTS", rules: "DEFAULT_POINTS_UNVERIFIED_RULES" };
    expect(parseContext({ ...context, standings: [calculated] }).standings[0].rules).toBe("DEFAULT_POINTS_UNVERIFIED_RULES");
    expect(parseContext({ ...context, standings: [standing] }).standings[0].basis).toBeUndefined();
    expect(() => parseContext({ ...context, standings: [{ ...calculated, basis: "OFFICIAL" }] })).toThrow(/basis/);
    expect(() => parseContext({ ...context, home_form: [form] })).toThrow(/venue/);
    expect(parseContext({ ...context, home_form: [{ ...form, venue: "AWAY" }] }).home_form[0].venue).toBe("AWAY");
  });
  it("parses form policy metadata and keeps older reports readable", () => {
    const form = { kickoff_at: fixture.kickoff_at, opponent: "Other", venue: "AWAY", goals_for: 0, goals_against: 3, result: "L", fixture_id: "x", result_class: "AWARDED", score_basis: "UNKNOWN", competition_scope: "LEAGUE", verification: "CANONICAL_RESULT" };
    const window = { basis: "OFFICIAL", scope: "ALL_COMPETITIONS", venue: "ALL", requested: 5, actual: 1, coverage: "PARTIAL", flags: ["AWARDED_INCLUDED"], results: "L", fixture_ids: ["x"], oldest_kickoff_at: fixture.kickoff_at, fingerprint: "a".repeat(64) };
    const team = { team_id: "t", windows: { OFFICIAL_ALL_5: window }, pending_fixture_ids: [] };
    const parsed = parseContext({ ...context, home_form: [form], form: { policy_version: "form-policy-v1", order: "NEWEST_FIRST", default_window: "OFFICIAL_ALL_5", home: team, away: team } });
    expect(parsed.home_form[0].result_class).toBe("AWARDED");
    expect(parsed.form?.home.OFFICIAL_ALL_5.coverage).toBe("PARTIAL");
    expect(parseContext(context).form).toBeNull();
    const empty = { ...window, actual: 0, coverage: "EMPTY", flags: [], results: "", fixture_ids: [], oldest_kickoff_at: null };
    const emptyTeam = { team_id: "t", windows: { OFFICIAL_ALL_5: empty }, pending_fixture_ids: [] };
    expect(parseContext({ ...context, form: { policy_version: "form-policy-v1", order: "NEWEST_FIRST", default_window: "OFFICIAL_ALL_5", home: emptyTeam, away: emptyTeam } }).form?.home.OFFICIAL_ALL_5.results).toBe("");
    expect(() => parseContext({ ...context, form: { policy_version: "form-policy-v1", order: "NEWEST_FIRST", default_window: "OFFICIAL_ALL_5", home: { ...emptyTeam, windows: { OFFICIAL_ALL_5: { ...empty, results: "WX" } } }, away: emptyTeam } })).toThrow(/form results/);
    expect(() => parseContext({ ...context, form: { policy_version: "v", order: "OLDEST_FIRST", default_window: "x", home: team, away: team } })).toThrow(/order/);
    expect(() => parseContext({ ...context, home_form: [{ ...form, result_class: "FORFEIT" }] })).toThrow(/result_class/);
  });
  it("parses zero-valued live scores and statistics", () => {
    const value = parseLiveMatch({
      fixture_id: "f", status: "LIVE",
      home: { id: "h", name: "Home", crest_url: null }, away: { id: "a", name: "Away", crest_url: null },
      home_score: 0, away_score: 0, match_minute: null, added_time: null, period: null,
      events: [], statistics: [{ metric: "red_cards", label: "Red cards", period: "FULL_MATCH", home: 0, away: null, unit: "number", original_field: "red_cards", available: true }],
      score_source: null, event_source: null, statistics_source: null,
      availability: { score: true, events: false, statistics: true }, partial: true,
    });
    expect(value.home_score).toBe(0);
    expect(value.statistics[0]).toMatchObject({ home: 0, away: null });
  });
  it("validates live ordering metadata without conflating fetch time", () => {
    const source = { provider: "fotmob", provider_match_id: "native", observed_at: "2026-11-01T12:00:00Z", last_fetched_at: "2026-11-01T12:05:00Z", stale: false, ordering_basis: "MATCH_CLOCK", source_updated_at: null };
    const live = { fixture_id: "f", status: "LIVE", home: { id: "h", name: "Home", crest_url: null }, away: { id: "a", name: "Away", crest_url: null }, home_score: 0, away_score: 0, match_minute: 20, added_time: null, period: null, events: [], statistics: [], score_source: source, event_source: null, statistics_source: null, availability: {}, partial: true, score_conflict: true };
    expect(parseLiveMatch(live).score_source).toMatchObject({ ordering_basis: "MATCH_CLOCK", source_updated_at: null });
    expect(() => parseLiveMatch({ ...live, score_source: { ...source, ordering_basis: "HTTP_TIME" } })).toThrow(/ordering_basis/);
    expect(() => parseLiveMatch({ ...live, score_source: { ...source, source_updated_at: "not-a-date" } })).toThrow();
    expect(() => parseLiveMatch({ ...live, score_conflict: "false" })).toThrow(/score_conflict/);
    const { ordering_basis, source_updated_at, ...legacy } = source;
    void ordering_basis; void source_updated_at;
    expect(parseLiveMatch({ ...live, score_source: legacy }).score_source?.ordering_basis).toBe("UNKNOWN");
  });

  it("rejects invalid forecast probabilities", () => {
    expect(() => parseFixtureGroups({ groups: [{ competition: {
      id: "c", name: "League", country: "Country", continent: "Europe", division: 1, type: "LEAGUE", season: "2026",
      availability: { fixtures: true, results: true, standings: true, h2h: true, forecast: true, xg: false, team_stats: false }, availability_status: "FORECAST_AVAILABLE", sources: {},
    }, fixtures: [{ id: "f", kickoff_at: "2026-01-01T12:00:00Z", status: "SCHEDULED", home: { id: "h", name: "Home", crest_url: null }, away: { id: "a", name: "Away", crest_url: null }, home_score: null, away_score: null, venue: null, round: null, forecast_availability: "FORECAST_AVAILABLE", forecast: { id: "p", expected_home_goals: 1, expected_away_goals: 1, probabilities: { home: 1.2, draw: 0, away: 0 } } }] }] })).toThrow(/\[0,1\]/);
  });

  it("rejects invalid external-prediction agreement states", () => {
    expect(() => parsePredictions({ predictions: [{
      id: "p", source: "Source", source_page: "https://example.com", prediction_date: "2026-10-01",
      original_date_text: "2026-10-01", collected_at: "2026-10-01T00:00:00Z", fixture_id: null,
      kickoff_at: null, competition: "League", home_team: "Home", away_team: "Away", market: "RESULT_1X2",
      selection: "Home", match_status: "MATCHED", matchforge_probability: 0.5, agreement: "UNKNOWN",
    }] })).toThrow(/invalid agreement/);
  });

  it("validates performance pagination metadata", () => {
    const valid = { performance: [], pagination: { page: 1, page_size: 20, total_items: 0, total_pages: 0 } };
    expect(parsePerformanceList(valid).pagination).toEqual(valid.pagination);
    expect(() => parsePerformanceList({ ...valid, pagination: { ...valid.pagination, page_size: 25 } })).toThrow(/page_size/);
    expect(() => parsePerformanceList({ ...valid, pagination: { ...valid.pagination, page: 1.5 } })).toThrow(/integer/);
    expect(() => parsePerformanceList({ ...valid, pagination: { ...valid.pagination, total_pages: 1 } })).toThrow(/total_pages/);
  });

  it("keeps queue progress separate from top-level sync status", () => {
    const payload = {
      run_id: "run", sync_type: "MVP_SYNC", status: "RUNNING",
      requested_at: "2026-10-04T10:00:00Z", started_at: null, finished_at: null,
      requested_date: "2026-10-04", parameters: {}, summary: {},
      error_message: null, log_path: null,
      history_queue: { total: 227, pending: 184, running: 3, succeeded: 40, failed: 0 },
    };
    const run = parseSyncRun(payload);

    expect(run.status).toBe("RUNNING");
    expect(run.history_queue).toEqual({ total: 227, pending: 184, running: 3, succeeded: 40, failed: 0 });
    expect(parseSyncRun({ ...payload, sync_type: "CONTEXT_REPORTS" }).sync_type).toBe("CONTEXT_REPORTS");
  });
  it("accepts every sync type the API contract names", () => {
    const spec = readFileSync(join(__dirname, "../../docs/api/openapi.yaml"), "utf8");
    const enumText = /\n {4}SyncType: \{[^\n]*enum: \[([^\]]+)\]/.exec(spec)?.[1];
    const types = (enumText ?? "").split(",").map((type) => type.trim());
    expect(types).toContain("PROVIDER_INTEGRITY");

    const goSync = readFileSync(join(__dirname, "../../go/api/internal/app/admin_sync.go"), "utf8");
    const goTypes = Array.from(goSync.matchAll(/^\s*Sync[A-Za-z0-9_]+\s+SyncType\s*=\s*"([A-Z0-9_]+)"/gm), (m) => m[1]);
    expect(goTypes.length).toBeGreaterThanOrEqual(32);

    const payload = {
      run_id: "any", status: "QUEUED", requested_at: "2026-12-05T10:00:00Z", started_at: null, finished_at: null,
      requested_date: null, parameters: {}, summary: {}, error_message: null, log_path: null,
    };
    for (const sync_type of goTypes) {
      expect(types).toContain(sync_type);
      expect(parseSyncRun({ ...payload, sync_type }).sync_type).toBe(sync_type);
      expect(syncTypeLabel(sync_type as SyncType).trim().length).toBeGreaterThan(0);
    }
    for (const sync_type of types) expect(parseSyncRun({ ...payload, sync_type }).sync_type).toBe(sync_type);
  });
  it("checks Soccerway enrichment counts without invalidating the whole run", () => {
    const payload = {
      run_id: "rich", sync_type: "SOCCERWAY_BACKFILL", status: "SUCCEEDED",
      requested_at: "2026-11-26T10:00:00Z", started_at: null, finished_at: null,
      requested_date: null, parameters: {}, summary: {}, error_message: null, log_path: null,
    };
    const rich_details = { requests: 5, fixtures_checked: 0, resources: { events: 1 }, findings: { MF_NORM_STATISTIC_UNSUPPORTED: 3 }, errors: {} };
    expect(parseSyncRun(payload).soccerway_rich_details).toBeUndefined();
    expect(parseSyncRun({ ...payload, summary: { rich_details } }).soccerway_rich_details).toEqual(rich_details);
    expect(parseSyncRun({ ...payload, summary: { rich_details: { ...rich_details, requests: -1 } } }).soccerway_rich_details).toBeNull();
  });

  it("keeps legacy external collection summaries and validates new source counts", () => {
    const attempt = { source: "freesoccertips_eu", attempted: true, status: "PARTIAL", parsed: 3, error: "Extraction requires review" };
    const summary = { status: "COMPLETED_WITH_ERRORS", collected: 0, requested_date: "2026-11-20", failed_sources: 0, sources: [attempt] };
    const payload = {
      run_id: "collection", sync_type: "EXTERNAL_PREDICTIONS", status: "FAILED",
      requested_at: "2026-11-20T02:32:50Z", started_at: "2026-11-20T02:32:52Z", finished_at: "2026-11-20T02:33:10Z",
      requested_date: "2026-11-20", parameters: { from_date: "2026-11-19" }, summary, error_message: "exit status 1", log_path: null,
    };
    const legacy = parseSyncRun(payload);
    expect(legacy.summary).toEqual(summary);
    expect(legacy.external_collection?.sources).toMatchObject([{ requested_date: "2026-11-20", counts: { parsed: 3 }, rejected: null }]);

    const rejected = { "unsupported market or selection": 1 };
    const nested = { ...summary, sources: [{ ...attempt, requested_date: "2026-11-19", detected: 4, rejected }] };
    expect(parseSyncRun({ ...payload, sync_type: "ALL_DATA", summary: { external_predictions: nested } }).external_collection?.sources)
      .toMatchObject([{ requested_date: "2026-11-19", counts: { parsed: 3, detected: 4 }, rejected }]);
    expect(() => parseSyncRun({ ...payload, summary: { ...summary, sources: [{ ...attempt, existing: -1 }] } })).toThrow(/existing/);
  });

  it("requires versioned analytics and fixed horizon metadata", () => {
    const item = { competition_id: "c", league: "League", country: "Test", continent: "Other", rating: "UNRATED", forecasts: 0,
      analytics_policy_version: "pre-match-revisions-v2", analytics_horizon: "LATEST",
      outcome_hit_rate: null, brier: null, log_loss: null, baseline_brier: null, baseline_log_loss: null,
      exact_score_rate: null, top_three_score_rate: null, top_five_score_rate: null, total_goals_hit_rate: null, btts_hit_rate: null,
      latest_fifty_brier: null, latest_fifty_log_loss: null, latest_fifty_baseline_brier: null, latest_fifty_baseline_log_loss: null };
    expect(parsePerformance(item).analytics_horizon).toBe("LATEST");
    expect(() => parsePerformance({ ...item, analytics_policy_version: "unknown" })).toThrow(/policy/);
    expect(() => parsePerformance({ ...item, analytics_horizon: "CONFIRMED_LINEUP" })).toThrow(/horizon/);
    expect(() => parsePerformance({ ...item, rating: "unknown" })).toThrow(/rating/);
  });

  it("rejects single-source or minority consensus claims", () => {
    const pagination = { page: 1, page_size: 20, total_items: 0, total_pages: 0 };
    const consensus = { id: "f:RESULT_1X2", fixture: "Home vs Away", market: "RESULT_1X2", kickoff: "2026-01-01T12:00:00Z", selection: "HOME_WIN", count: 1, total: 1, agreement: "AGREES", conflicting_sources: 0 };
    expect(() => parsePredictionPage({ predictions: [], pagination, consensus: [consensus] })).toThrow(/count/);
    expect(() => parsePredictionPage({ predictions: [], pagination, consensus: [{ ...consensus, count: 2, total: 4 }] })).toThrow(/majority/);
    expect(parsePredictionPage({ predictions: [], pagination, consensus: [] }).consensus).toEqual([]);
    expect(() => parsePredictionPage({ predictions: [], pagination, consensus: [{ ...consensus, count: 2, total: 3, conflicting_sources: -1 }] })).toThrow(/conflicting_sources/);
    expect(parsePredictionPage({ predictions: [], pagination, consensus: [{ ...consensus, count: 2, total: 3, conflicting_sources: 2 }] }).consensus[0].conflicting_sources).toBe(2);
  });

  it("parses optional team standing metadata and rejects invalid positions or scopes", () => {
    const valid = {
      ...fixture,
      home: { id: "h", name: "Arsenal", crest_url: null, standing: { position: 2, label: "2nd in league standings", scope: "LEAGUE" } },
      away: { id: "a", name: "Inter", crest_url: null, standing: { position: 1, label: "1st in Group A standings", scope: "GROUP", group: "Group A" } },
    };
    const parsed = parseFixtureGroups({ groups: [{ competition, fixtures: [valid] }] })[0].fixtures[0];
    expect(parsed.home.standing).toEqual({ position: 2, label: "2nd in league standings", scope: "LEAGUE" });
    expect(parsed.away.standing).toEqual({ position: 1, label: "1st in Group A standings", scope: "GROUP", group: "Group A" });

    expect(() =>
      parseFixtureGroups({
        groups: [{ competition, fixtures: [{ ...fixture, home: { id: "h", name: "A", crest_url: null, standing: { position: 0, label: "0th", scope: "LEAGUE" } } }] }],
      }),
    ).toThrow(/position/);

    expect(() =>
      parseFixtureGroups({
        groups: [{ competition, fixtures: [{ ...fixture, home: { id: "h", name: "A", crest_url: null, standing: { position: 1, label: "1st", scope: "KNOCKOUT" } } }] }],
      }),
    ).toThrow(/scope/);
  });

});
