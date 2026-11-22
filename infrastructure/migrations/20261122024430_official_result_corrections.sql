-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds immutable official result decisions and applications, and triggers that keep an applied official result against later non-official writes to product_fixtures and product_team_match_history. Until the official writer applies a result (gated by G1/G2), no application exists and the triggers change nothing, so previous builds behave as before."}
-- +goose Up
-- One reconciliation of an official result against MatchForge's canonical state.
-- The same official revision against the same canonical state is recorded once,
-- so replays of scheduled syncs, backfills and re-extractions add nothing.
CREATE TABLE football.official_result_decisions (
    decision_id uuid PRIMARY KEY DEFAULT uuidv7(),
    publisher_code text NOT NULL,
    scope_code text NOT NULL,
    snapshot_id uuid NOT NULL REFERENCES football.official_source_snapshots,
    extraction_id uuid NOT NULL REFERENCES football.official_source_extractions,
    -- Stable key of the official match: a native ID, else date and team names.
    official_match_key text NOT NULL CHECK (btrim(official_match_key) <> ''),
    fixture_id uuid REFERENCES football.product_fixtures,
    outcome text NOT NULL CHECK (outcome IN (
        'RECOVER','CORRECT','CONFIRMED','HELD','AMBIGUOUS','UNMATCHED','STALE',
        'BASIS_MISMATCH','NOT_APPLICABLE')),
    official_home smallint CHECK (official_home >= 0),
    official_away smallint CHECK (official_away >= 0),
    score_basis text NOT NULL CHECK (score_basis IN
        ('REGULATION_90','EXTRA_TIME','PENALTY_SHOOTOUT','UNKNOWN')),
    canonical_status text,
    canonical_home smallint,
    canonical_away smallint,
    canonical_basis text,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    evidence jsonb NOT NULL DEFAULT '{}',
    decided_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK ((official_home IS NULL) = (official_away IS NULL)),
    CHECK (outcome IN ('AMBIGUOUS','UNMATCHED') OR fixture_id IS NOT NULL),
    FOREIGN KEY (publisher_code, scope_code) REFERENCES football.official_source_scopes
);
CREATE UNIQUE INDEX official_result_decisions_replay_idx ON football.official_result_decisions (
    snapshot_id, official_match_key, coalesce(fixture_id::text, ''), outcome,
    coalesce(official_home, -1), coalesce(official_away, -1),
    coalesce(canonical_status, ''), coalesce(canonical_home, -1), coalesce(canonical_away, -1),
    coalesce(canonical_basis, ''));
CREATE INDEX official_result_decisions_fixture_idx
    ON football.official_result_decisions (fixture_id, decided_at DESC) WHERE fixture_id IS NOT NULL;
CREATE INDEX official_result_decisions_scope_idx
    ON football.official_result_decisions (publisher_code, scope_code, decided_at DESC);
CREATE TRIGGER official_result_decisions_immutable BEFORE UPDATE OR DELETE ON football.official_result_decisions
    FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER official_result_decisions_no_truncate BEFORE TRUNCATE ON football.official_result_decisions
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- A RECOVER or CORRECT decision applied to canonical data, at most once.
CREATE TABLE football.official_result_applications (
    decision_id uuid PRIMARY KEY REFERENCES football.official_result_decisions,
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures,
    home_score smallint NOT NULL CHECK (home_score >= 0),
    away_score smallint NOT NULL CHECK (away_score >= 0),
    source_snapshot_id uuid NOT NULL REFERENCES football.source_snapshots,
    official_acquired_at timestamptz NOT NULL,
    history_rows integer NOT NULL CHECK (history_rows >= 0),
    standings_rows integer NOT NULL CHECK (standings_rows >= 0),
    applied_at timestamptz NOT NULL DEFAULT statement_timestamp()
);
CREATE INDEX official_result_applications_fixture_idx
    ON football.official_result_applications (fixture_id, official_acquired_at DESC, applied_at DESC);
CREATE TRIGGER official_result_applications_immutable BEFORE UPDATE OR DELETE ON football.official_result_applications
    FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER official_result_applications_no_truncate BEFORE TRUNCATE ON football.official_result_applications
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- A non-official write that tried to replace an applied official result. Kept
-- once per attempted value so repeated secondary syncs add one row.
CREATE TABLE football.official_result_refusals (
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures,
    target text NOT NULL CHECK (target IN ('FIXTURE','HISTORY')),
    official_home smallint NOT NULL,
    official_away smallint NOT NULL,
    attempted_status text,
    attempted_home smallint,
    attempted_away smallint,
    attempted_provider text,
    first_refused_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (fixture_id, target, official_home, official_away,
                 attempted_status, attempted_home, attempted_away, attempted_provider)
);

-- The applied official result currently in force for a fixture, if any: the one
-- from the most recently acquired official revision.
-- +goose StatementBegin
CREATE FUNCTION football.official_result_in_force(target_fixture uuid)
RETURNS TABLE (home_score smallint, away_score smallint, source_snapshot_id uuid)
LANGUAGE sql STABLE AS $$
    SELECT application.home_score, application.away_score, application.source_snapshot_id
    FROM football.official_result_applications application
    WHERE application.fixture_id = target_fixture
    ORDER BY application.official_acquired_at DESC, application.applied_at DESC
    LIMIT 1
$$;
-- +goose StatementEnd

-- Keep an applied official result. Only the official writer, which sets
-- matchforge.official_result_writer for its transaction, may change it; any other
-- writer's change to the result columns is undone for that row and recorded.
-- Other columns (kickoff, venue, identity) still update normally.
-- +goose StatementBegin
CREATE FUNCTION football.keep_official_fixture_result() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    official record;
BEGIN
    IF coalesce(current_setting('matchforge.official_result_writer', true), '') = 'on'
       OR (NEW.status, NEW.home_score, NEW.away_score, NEW.result_score_basis)
          IS NOT DISTINCT FROM (OLD.status, OLD.home_score, OLD.away_score, OLD.result_score_basis) THEN
        RETURN NEW;
    END IF;
    SELECT * INTO official FROM football.official_result_in_force(OLD.fixture_id);
    IF NOT FOUND OR OLD.status <> 'FINISHED'
       OR (OLD.home_score, OLD.away_score) IS DISTINCT FROM (official.home_score, official.away_score) THEN
        RETURN NEW;
    END IF;
    INSERT INTO football.official_result_refusals (fixture_id, target, official_home, official_away,
        attempted_status, attempted_home, attempted_away, attempted_provider)
    VALUES (OLD.fixture_id, 'FIXTURE', official.home_score, official.away_score,
        coalesce(NEW.status, ''), coalesce(NEW.home_score, -1), coalesce(NEW.away_score, -1), '')
    ON CONFLICT DO NOTHING;
    NEW.status := OLD.status;
    NEW.home_score := OLD.home_score;
    NEW.away_score := OLD.away_score;
    NEW.result_score_basis := OLD.result_score_basis;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER keep_official_fixture_result
    BEFORE UPDATE OF status, home_score, away_score, result_score_basis ON football.product_fixtures
    FOR EACH ROW EXECUTE FUNCTION football.keep_official_fixture_result();

-- +goose StatementBegin
CREATE FUNCTION football.keep_official_history_result() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    official record;
BEGIN
    IF coalesce(current_setting('matchforge.official_result_writer', true), '') = 'on'
       OR (NEW.home_goals, NEW.away_goals) IS NOT DISTINCT FROM (OLD.home_goals, OLD.away_goals) THEN
        RETURN NEW;
    END IF;
    SELECT * INTO official FROM football.official_result_in_force(OLD.fixture_id);
    IF NOT FOUND
       OR (OLD.home_goals, OLD.away_goals) IS DISTINCT FROM (official.home_score, official.away_score) THEN
        RETURN NEW;
    END IF;
    INSERT INTO football.official_result_refusals (fixture_id, target, official_home, official_away,
        attempted_status, attempted_home, attempted_away, attempted_provider)
    VALUES (OLD.fixture_id, 'HISTORY', official.home_score, official.away_score, '',
        NEW.home_goals, NEW.away_goals, coalesce(NEW.source_provider_code, ''))
    ON CONFLICT DO NOTHING;
    NEW.home_goals := OLD.home_goals;
    NEW.away_goals := OLD.away_goals;
    NEW.source_provider_code := OLD.source_provider_code;
    NEW.source_snapshot_id := OLD.source_snapshot_id;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER keep_official_history_result
    BEFORE UPDATE OF home_goals, away_goals ON football.product_team_match_history
    FOR EACH ROW EXECUTE FUNCTION football.keep_official_history_result();

-- Secondary disagreement with an official result in force is not a dispute, so
-- it neither quarantines that result nor opens a review case.
CREATE OR REPLACE VIEW football.product_result_disputes AS
 SELECT fixture.fixture_id,
    fixture.home_score,
    fixture.away_score,
    jsonb_agg(jsonb_build_object('provider', latest.provider_code, 'provider_match_id', latest.provider_match_id, 'home', latest.home_score, 'away', latest.away_score, 'snapshot_id', latest.source_snapshot_id, 'observed_at', latest.observed_at) ORDER BY latest.provider_code) AS disagreeing_finals
   FROM football.product_fixtures fixture
     JOIN LATERAL ( SELECT DISTINCT ON (o.provider_code) o.provider_code,
            o.provider_match_id,
            o.home_score,
            o.away_score,
            o.source_snapshot_id,
            o.observed_at
           FROM football.product_provider_fixture_observations o
          WHERE o.canonical_fixture_id = fixture.fixture_id AND o.canonical_status = 'FINISHED'::text AND o.result_score_basis = 'REGULATION_90'::text
          ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC, o.observation_id DESC) latest ON latest.home_score IS DISTINCT FROM fixture.home_score OR latest.away_score IS DISTINCT FROM fixture.away_score
  WHERE fixture.status = 'FINISHED'::text AND fixture.result_score_basis = 'REGULATION_90'::text
    -- An applied official result in force is not disputed by secondary finals.
    AND NOT EXISTS (SELECT 1 FROM football.official_result_in_force(fixture.fixture_id) official
                    WHERE (official.home_score, official.away_score)
                          = (fixture.home_score, fixture.away_score))
  GROUP BY fixture.fixture_id, fixture.home_score, fixture.away_score;


-- +goose Down
-- +goose StatementBegin
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM football.official_result_applications) THEN
        RAISE EXCEPTION 'official results were applied; roll forward instead of removing their protection';
    END IF;
END;
$$;
-- +goose StatementEnd
CREATE OR REPLACE VIEW football.product_result_disputes AS
 SELECT fixture.fixture_id,
    fixture.home_score,
    fixture.away_score,
    jsonb_agg(jsonb_build_object('provider', latest.provider_code, 'provider_match_id', latest.provider_match_id, 'home', latest.home_score, 'away', latest.away_score, 'snapshot_id', latest.source_snapshot_id, 'observed_at', latest.observed_at) ORDER BY latest.provider_code) AS disagreeing_finals
   FROM football.product_fixtures fixture
     JOIN LATERAL ( SELECT DISTINCT ON (o.provider_code) o.provider_code,
            o.provider_match_id,
            o.home_score,
            o.away_score,
            o.source_snapshot_id,
            o.observed_at
           FROM football.product_provider_fixture_observations o
          WHERE o.canonical_fixture_id = fixture.fixture_id AND o.canonical_status = 'FINISHED'::text AND o.result_score_basis = 'REGULATION_90'::text
          ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC, o.observation_id DESC) latest ON latest.home_score IS DISTINCT FROM fixture.home_score OR latest.away_score IS DISTINCT FROM fixture.away_score
  WHERE fixture.status = 'FINISHED'::text AND fixture.result_score_basis = 'REGULATION_90'::text
  GROUP BY fixture.fixture_id, fixture.home_score, fixture.away_score;
DROP TRIGGER keep_official_history_result ON football.product_team_match_history;
DROP TRIGGER keep_official_fixture_result ON football.product_fixtures;
DROP FUNCTION football.keep_official_history_result();
DROP FUNCTION football.keep_official_fixture_result();
DROP FUNCTION football.official_result_in_force(uuid);
DROP TABLE football.official_result_refusals;
DROP TABLE football.official_result_applications;
DROP TABLE football.official_result_decisions;
