-- matchforge-release: {"effect":"BEHAVIOR_CHANGE","previous_build_compatible":true,"reason":"The new Soccerway discovery table constrains its own writes and uses the worker publication guard. The previous build writes fixtures, observations and mappings through their existing tables."}
-- +goose Up
CREATE TABLE football.product_soccerway_fixture_discovery (
    fixture_id uuid PRIMARY KEY REFERENCES football.matches (id),
    kickoff_at timestamptz NOT NULL,
    last_attempt_at timestamptz NOT NULL,
    next_attempt_at timestamptz,
    reason text NOT NULL CHECK (reason IN (
        'MAPPED', 'AMBIGUOUS_NATIVE_IDS', 'NO_CANDIDATE_IN_LISTING_WINDOW',
        'NO_VERIFIED_CANDIDATE', 'LISTING_UNAVAILABLE', 'LISTING_PROCESSING_FAILED',
        'CANONICAL_HISTORY_COLLISION'
    )),
    source_snapshot_id uuid REFERENCES football.source_snapshots (id),
    candidate_provider_match_ids text[] NOT NULL,
    CHECK ((next_attempt_at IS NULL) = (reason = 'MAPPED')),
    CHECK (next_attempt_at IS NULL OR next_attempt_at > last_attempt_at)
);

CREATE TRIGGER check_worker_publication
    BEFORE INSERT OR UPDATE OR DELETE ON football.product_soccerway_fixture_discovery
    FOR EACH STATEMENT EXECUTE FUNCTION football.check_worker_publication();

-- +goose Down
DROP TABLE football.product_soccerway_fixture_discovery;
