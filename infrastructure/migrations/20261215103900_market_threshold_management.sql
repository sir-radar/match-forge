-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds new market_catalogue, market_threshold_global_settings, market_threshold_overrides, and immutable market_threshold_audit_events tables and seeds the initial 80% global default and 112 canonical market catalogue rows. No existing table is modified; the previous build does not read or write these tables."}
-- +goose Up

CREATE TABLE football.market_catalogue (
    market_id text PRIMARY KEY,
    display_name text NOT NULL,
    category text NOT NULL,
    aliases jsonb NOT NULL DEFAULT '[]'::jsonb,
    prediction_enabled boolean NOT NULL DEFAULT false,
    support_status text NOT NULL CHECK (support_status IN (
        'PREDICTION_ENABLED',
        'RESEARCH_ONLY',
        'DATA_COLLECTION_REQUIRED',
        'INSUFFICIENT_PLAYER_DATA',
        'SEMANTIC_MISMATCH',
        'RECOGNIZED_ONLY',
        'DEPRECATED'
    )),
    external_normalization_supported boolean NOT NULL DEFAULT false,
    settlement_supported boolean NOT NULL DEFAULT false,
    producing_models jsonb NOT NULL DEFAULT '[]'::jsonb,
    deprecated boolean NOT NULL DEFAULT false,
    inconsistencies jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE football.market_threshold_global_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    default_threshold_pct numeric(5,2) NOT NULL DEFAULT 80.00 CHECK (default_threshold_pct >= 0 AND default_threshold_pct <= 100),
    version bigint NOT NULL DEFAULT 1 CHECK (version >= 1),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text NOT NULL DEFAULT 'system',
    change_reason text
);

CREATE TABLE football.market_threshold_overrides (
    market_id text PRIMARY KEY REFERENCES football.market_catalogue(market_id) ON DELETE RESTRICT,
    threshold_pct numeric(5,2) NOT NULL CHECK (threshold_pct >= 0 AND threshold_pct <= 100),
    version bigint NOT NULL DEFAULT 1 CHECK (version >= 1),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text NOT NULL,
    change_reason text
);

CREATE TABLE football.market_threshold_audit_events (
    event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scope text NOT NULL CHECK (scope IN ('GLOBAL_DEFAULT', 'MARKET_OVERRIDE', 'BULK_RESET')),
    market_id text REFERENCES football.market_catalogue(market_id) ON DELETE RESTRICT,
    action text NOT NULL CHECK (action IN (
        'SET_GLOBAL_DEFAULT',
        'SET_MARKET_OVERRIDE',
        'RESET_MARKET_OVERRIDE',
        'BULK_RESET_OVERRIDES',
        'RESTORE_THRESHOLD'
    )),
    previous_threshold_pct numeric(5,2) CHECK (previous_threshold_pct IS NULL OR (previous_threshold_pct >= 0 AND previous_threshold_pct <= 100)),
    new_threshold_pct numeric(5,2) CHECK (new_threshold_pct IS NULL OR (new_threshold_pct >= 0 AND new_threshold_pct <= 100)),
    previous_effective_pct numeric(5,2) NOT NULL CHECK (previous_effective_pct >= 0 AND previous_effective_pct <= 100),
    new_effective_pct numeric(5,2) NOT NULL CHECK (new_effective_pct >= 0 AND new_effective_pct <= 100),
    actor_id text NOT NULL,
    change_reason text,
    restored_from_event_id uuid REFERENCES football.market_threshold_audit_events(event_id),
    affected_markets_count integer NOT NULL DEFAULT 1 CHECK (affected_markets_count >= 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX market_threshold_audit_events_created_idx
    ON football.market_threshold_audit_events (created_at DESC, event_id DESC);

CREATE INDEX market_threshold_audit_events_market_idx
    ON football.market_threshold_audit_events (market_id, created_at DESC)
    WHERE market_id IS NOT NULL;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.market_threshold_audit_events_append_only()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'market_threshold_audit_events is append-only';
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER market_threshold_audit_events_immutable
    BEFORE UPDATE OR DELETE ON football.market_threshold_audit_events
    FOR EACH ROW
    EXECUTE FUNCTION football.market_threshold_audit_events_append_only();

INSERT INTO football.market_threshold_global_settings (singleton, default_threshold_pct, version, updated_by, change_reason)
VALUES (true, 80.00, 1, 'system', 'Initial global default threshold (80%)')
ON CONFLICT (singleton) DO NOTHING;

INSERT INTO football.market_catalogue (market_id, display_name, category, aliases, prediction_enabled, support_status, external_normalization_supported, settlement_supported, producing_models, deprecated, inconsistencies) VALUES
('RESULT_1X2', 'Match Result (1X2)', 'MATCH_RESULT', '["1X2", "Match result", "Full time result", "3-way", "Home/Draw/Away", "1", "X", "2", "home", "draw", "away", "home win", "away win"]'::jsonb, true, 'PREDICTION_ENABLED', true, true, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '["Projection uses HOME/DRAW/AWAY selection keys while external predictions use HOME_WIN/DRAW/AWAY_WIN."]'::jsonb),
('DOUBLE_CHANCE', 'Double chance', 'MATCH_RESULT', '["Double chance", "1X", "X2", "12", "home win or draw", "away win or draw", "home or away"]'::jsonb, true, 'PREDICTION_ENABLED', true, true, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '["Projection uses AWAY_OR_DRAW while external predictions use DRAW_OR_AWAY."]'::jsonb),
('DRAW_NO_BET', 'Draw no bet', 'MATCH_RESULT', '["Draw no bet", "DNB"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('CORRECT_SCORE', 'Correct score', 'CORRECT_SCORE', '["Correct score", "Exact score", "Any other score", "cs"]'::jsonb, true, 'PREDICTION_ENABLED', true, true, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '["External predictions settle CORRECT_SCORE but _selection_probability() does not compare it against score_matrix."]'::jsonb),
('TOTAL_GOALS', 'Over/Under', 'GOALS', '["OVER_UNDER", "Over/Under", "Total goals", "O/U", "Goal line", "over 1.5", "over 2.5", "ov2.5", "o2.5", "+2.5", "under 2.5", "u2.5", "-2.5", "under 3.5"]'::jsonb, true, 'PREDICTION_ENABLED', true, true, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '["External normalization & reliability only support lines 1.5, 2.5, and 3.5; projection supports 0.5-6.5 and Asian lines."]'::jsonb),
('TEAM_GOALS', 'Home/Away over/under', 'GOALS', '["TEAM_OVER_UNDER", "Home/Away over/under", "Team total"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('BTTS', 'Both Teams to Score (BTTS)', 'GOALS', '["Both teams to score", "GG/NG", "Goal/No goal", "gg", "ng", "btts", "both teams to score yes", "btts yes"]'::jsonb, true, 'PREDICTION_ENABLED', true, true, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '["Projection uses YES/NO while external normalization only maps BTTS_YES (BTTS_NO / NG is unmapped)."]'::jsonb),
('CLEAN_SHEET', 'Clean sheet', 'GOALS', '["Clean sheet"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('GOAL_RANGE', 'Total goal range (multigoals)', 'GOALS', '["MULTIGOALS", "Total goal range", "Goal range"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('WINNING_MARGIN', 'Winning margin', 'MATCH_RESULT', '["GOAL_DIFFERENCE", "Winning margin", "Goal difference", "Draw scorelines"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('ASIAN_GOAL_HANDICAP', 'Asian handicap', 'MATCH_RESULT', '["ASIAN_HANDICAP", "Asian handicap", "AH", "Goal line handicap"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('EUROPEAN_GOAL_HANDICAP', 'European handicap', 'MATCH_RESULT', '["EUROPEAN_HANDICAP", "European handicap", "3-way handicap", "Handicap"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('RESULT_BTTS', 'Result and both teams to score', 'COMBINED', '["1X2 & GG/NG", "Result and both teams to score"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('RESULT_GOALS', '1X2 & Over/Under', 'COMBINED', '["RESULT_TOTAL", "1X2 & Over/Under", "Result and total"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('HOME_NO_BET', 'Home no bet', 'MATCH_RESULT', '["Home no bet"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('AWAY_NO_BET', 'Away no bet', 'MATCH_RESULT', '["Away no bet"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('EXACT_TOTAL_GOALS', 'Exact total goals', 'GOALS', '["EXACT_GOALS", "Exact goals", "Total goals exact"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('TEAM_EXACT_GOALS', 'Home/Away exact goals', 'GOALS', '["Home/Away exact goals"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('TEAM_GOAL_RANGE', 'Home/Away multigoals', 'GOALS', '["TEAM_MULTIGOALS", "Home/Away multigoals", "Team goal range"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('ODD_EVEN_GOALS', 'Odd or even total goals', 'GOALS', '["ODD_EVEN", "Odd/Even goals"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('TEAM_TO_SCORE', 'Team to score', 'GOALS', '["Team to score", "Home to score", "Away to score"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('SCORING_TEAMS', 'Which teams score', 'GOALS', '["Only home / only away / both / neither to score"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('WIN_TO_NIL', 'Win to nil', 'GOALS', '["Win to nil", "Home win to nil", "Away win to nil"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('DOUBLE_CHANCE_GOALS', 'Double chance & Over/Under', 'COMBINED', '["DOUBLE_CHANCE_TOTAL", "Double chance & Over/Under"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('DOUBLE_CHANCE_BTTS', 'Double chance and both teams to score', 'COMBINED', '["Double chance & GG/NG"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('GOALS_BTTS', 'Over/Under & GG/NG', 'COMBINED', '["TOTAL_BTTS", "Over/Under & GG/NG"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('RESULT_OR_GOALS', 'Result or total goals 2.5', 'COMBINED', '["RESULT_OR_TOTAL", "1X2 or Over/Under"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('RESULT_OR_BTTS', 'Result or both teams to score', 'COMBINED', '["1X2 or GG/NG"]'::jsonb, true, 'PREDICTION_ENABLED', false, false, '["transferable-rolling-goals-poisson-v1"]'::jsonb, false, '[]'::jsonb),
('FIRST_HALF_RESULT', 'First-half result', 'PERIODS', '["HT_1X2", "First-half result", "Half-time 1X2"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('FIRST_HALF_TOTALS', 'First/second-half over/under', 'PERIODS', '["HT_TOTALS", "First/second-half over/under"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('FIRST_HALF_BTTS', 'First/second-half GG/NG', 'PERIODS', '["HT_BTTS", "First/second-half GG/NG"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('SECOND_HALF_RESULT', 'Second-half result', 'PERIODS', '["SH_1X2", "Second-half result"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('SECOND_HALF_TOTALS', 'Second Half Totals', 'PERIODS', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('SECOND_HALF_BTTS', 'Second Half Btts', 'PERIODS', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('HT_FT', 'Half-time/Full-time', 'PERIODS', '["Half-time/Full-time", "HT/FT"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('HIGHEST_SCORING_HALF', 'Highest scoring half', 'PERIODS', '["Highest scoring half"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('SCORING_INTERVALS', 'Goals in a time interval', 'PERIODS', '["INTERVAL_GOALS", "Goals in a time interval", "10-minute goals"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CORNERS_TOTAL', 'Total corners over/under', 'CORNERS', '["CORNERS_OU", "Total corners over/under"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CORNERS_TEAM', 'Team corners', 'CORNERS', '["TEAM_CORNERS", "Team corners"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CORNERS_HANDICAP', 'Corner handicap', 'CORNERS', '["CORNER_HANDICAP", "Corner handicap"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CORNERS_RANGE', 'Corner range / exact corners', 'CORNERS', '["CORNER_RANGE", "Corner range / exact corners"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CORNERS_FIRST_HALF', 'First/second-half corners', 'CORNERS', '["HALF_CORNERS", "First/second-half corners"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CORNERS_SECOND_HALF', 'Corners Second Half', 'CORNERS', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CARDS_TOTAL', 'Total cards / bookings', 'CARDS', '["TOTAL_CARDS", "Total cards / bookings"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CARDS_TEAM', 'Team cards', 'CARDS', '["TEAM_CARDS", "Team cards"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CARDS_HANDICAP', 'Card handicap', 'CARDS', '["CARD_HANDICAP", "Card handicap"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CARDS_RANGE', 'Cards Range', 'CARDS', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CARDS_FIRST_HALF', 'Cards First Half', 'CARDS', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CARDS_SECOND_HALF', 'Cards Second Half', 'CARDS', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CORNER_RACE', 'First/last/Nth corner and race to X', 'CORNERS', '["CORNER_ORDER", "First/last/Nth corner and race to X"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('YELLOW_CARDS', 'Yellow Cards', 'CARDS', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('RED_CARDS', 'Red card in match', 'CARDS', '["RED_CARD", "Red card in match"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CARD_POINTS', 'Booking points', 'CARDS', '["BOOKING_POINTS", "Booking points"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_SHOTS', 'Team shots', 'TEAM_STATISTICS', '["Team shots"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_SHOTS_ON_TARGET', 'Team shots on target', 'TEAM_STATISTICS', '["Team shots on target"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_FOULS', 'Team fouls', 'TEAM_STATISTICS', '["Team fouls"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_OFFSIDES', 'Team offsides', 'TEAM_STATISTICS', '["Team offsides"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_SAVES', 'Team goalkeeper saves', 'TEAM_STATISTICS', '["Team goalkeeper saves"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_TACKLES', 'Team tackles', 'TEAM_STATISTICS', '["Team tackles"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_THROW_INS', 'Team throw-ins', 'TEAM_STATISTICS', '["Team throw-ins"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_GOAL_KICKS', 'Team goal kicks', 'TEAM_STATISTICS', '["Team goal kicks"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_WOODWORK', 'Team woodwork', 'TEAM_STATISTICS', '["Team woodwork"]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PLAYER_GOALS', 'Player goals', 'PLAYERS', '["Player goals"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PLAYER_ASSISTS', 'Player assists', 'PLAYERS', '["Player assists"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PLAYER_SHOTS', 'Player shots', 'PLAYERS', '["Player shots"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PLAYER_SHOTS_ON_TARGET', 'Player shots on target', 'PLAYERS', '["Player shots on target"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PLAYER_PASSES', 'Player passes', 'PLAYERS', '["Player passes"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PLAYER_TACKLES', 'Player tackles', 'PLAYERS', '["Player tackles"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PLAYER_FOULS', 'Player fouls', 'PLAYERS', '["Player fouls"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PLAYER_CARDS', 'Player to be carded', 'PLAYERS', '["PLAYER_CARDED", "Player to be carded"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('GOALKEEPER_SAVES', 'Goalkeeper saves', 'PLAYERS', '["Goalkeeper saves"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('ANYTIME_SCORER', 'Anytime goalscorer', 'PLAYERS', '["Anytime goalscorer"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('FIRST_SCORER', 'First/last goalscorer', 'PLAYERS', '["First/last goalscorer"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('LAST_SCORER', 'Last Scorer', 'PLAYERS', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('GOALS_CORNERS', 'Goals & corners', 'JOINT', '["Goals & corners"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('GOALS_CARDS', 'Goals & cards', 'JOINT', '["Goals & cards"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('CORNERS_CARDS', 'Corners Cards', 'JOINT', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('FOULS_CARDS', 'Fouls Cards', 'JOINT', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('PARTICIPATION_PLAYER_EVENTS', 'Participation Player Events', 'JOINT', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('SHOTS_SHOTS_ON_TARGET', 'Shots Shots On Target', 'JOINT', '[]'::jsonb, false, 'RECOGNIZED_ONLY', false, false, '[]'::jsonb, false, '[]'::jsonb),
('TEAM_PLAYER', 'Result & goalscorer', 'JOINT', '["RESULT_SCORER", "Result & goalscorer"]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '[]'::jsonb),
('ONE_UP', '1UP (early payout at one-goal lead)', 'GOAL_TIMING', '["1UP"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('TWO_UP', '2UP (early payout at two-goal lead)', 'GOAL_TIMING', '["2UP"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('NEVER_DOWN', 'Never behind', 'GOAL_TIMING', '["Win from behind", "Comeback"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('TO_QUALIFY', 'To qualify / advance', 'KNOCKOUT_LIVE', '["To advance"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('FIRST_TEAM_TO_SCORE', 'First team to score', 'GOAL_TIMING', '["First goal"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('LAST_TEAM_TO_SCORE', 'Last team to score', 'GOAL_TIMING', '["Last goal"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('MULTISCORES', 'Multiscores', 'CORRECT_SCORE', '["Score groups"]'::jsonb, false, 'SEMANTIC_MISMATCH', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('RESULT_EXACT_GOALS', '1X2 & exact goals', 'COMBINED', '[]'::jsonb, false, 'SEMANTIC_MISMATCH', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('HT_DOUBLE_CHANCE', 'First/second-half double chance', 'PERIODS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('HT_TEAM_GOALS', 'First/second-half team goals', 'PERIODS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('SCORE_BOTH_HALVES', 'Team to score in both halves', 'PERIODS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('WIN_EITHER_HALF', 'Team to win either/both halves', 'PERIODS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('BOTH_HALVES_TOTALS', 'Both halves over/under', 'PERIODS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('HT_CORRECT_SCORE', 'Half-time correct score', 'PERIODS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('FIRST_GOAL', 'First goal / first team to score', 'GOAL_TIMING', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('NEXT_GOAL', 'Next goal', 'GOAL_TIMING', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('NTH_GOAL', 'Nth goal', 'GOAL_TIMING', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('GOAL_BEFORE_MINUTE', 'Goal before/after minute', 'GOAL_TIMING', '["Early goal"]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('SCORE_FIRST_AND_WIN', 'Team to score first and win', 'GOAL_TIMING', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('CORNER_1X2', 'Corner 1X2 / most corners', 'CORNERS', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('CORNER_ODD_EVEN', 'Odd/even corners', 'CORNERS', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('FIRST_CARD', 'First/last card', 'CARDS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('TEAM_PASSES', 'Team passes', 'TEAM_STATISTICS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('PENALTY_AWARDED', 'Penalty awarded', 'TEAM_STATISTICS', '[]'::jsonb, false, 'DATA_COLLECTION_REQUIRED', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('PLAYER_OFFSIDES', 'Player offsides', 'PLAYERS', '[]'::jsonb, false, 'INSUFFICIENT_PLAYER_DATA', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('EXTRA_TIME_RESULT', 'Extra-time result', 'KNOCKOUT_LIVE', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('PENALTY_SHOOTOUT', 'Penalty shootout winner', 'KNOCKOUT_LIVE', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('REMAINING_RESULT', 'Rest of match result', 'KNOCKOUT_LIVE', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('LIVE_TOTALS', 'In-play goals and handicaps', 'KNOCKOUT_LIVE', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('NEXT_CORNER_CARD', 'Next corner / next card', 'KNOCKOUT_LIVE', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb),
('BET_BUILDER', 'Bet Builder (any same-game combination)', 'JOINT', '[]'::jsonb, false, 'RESEARCH_ONLY', false, false, '[]'::jsonb, false, '["Recognized in market_coverage.py only; no statistical target in market_catalogue.py."]'::jsonb)
ON CONFLICT (market_id) DO NOTHING;

-- +goose Down

DROP TRIGGER IF EXISTS market_threshold_audit_events_immutable ON football.market_threshold_audit_events;
DROP FUNCTION IF EXISTS football.market_threshold_audit_events_append_only();
DROP TABLE IF EXISTS football.market_threshold_audit_events;
DROP TABLE IF EXISTS football.market_threshold_overrides;
DROP TABLE IF EXISTS football.market_threshold_global_settings;
DROP TABLE IF EXISTS football.market_catalogue;
