-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Refuses, at commit, a transaction that leaves a fixture's published forecasts, matched external predictions or final result unserved: a duplicate resolution without forecast lineage, a verified copy's predictions moved to an unverified fixture, or a final hidden behind a contradicting final (#869, #874). Covers new, reactivated and re-pointed resolutions, quarantines and deactivations that break an upstream chain, identity, kickoff, season and competition changes, and dependents written onto hidden copies. Commits serialize on one advisory lock and refresh lineage first, so concurrent writers cannot leave it stale. Production (30 days): no pathway write would have been refused. Lineage also follows same-kickoff copies across parallel season rows (27,802 production members sit in parallel season rows of one competition period); product_fixture_successors is refreshed. Adds functions and triggers."}
-- +goose Up

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_fixture_successor_chain(member_fixture uuid)
RETURNS TABLE (successor_fixture_id uuid, depth integer, resolution_versions text[])
LANGUAGE sql STABLE STRICT AS $$
    WITH RECURSIVE chain(fixture_id, depth, path, versions) AS (
        SELECT member_fixture, 0, ARRAY[member_fixture], ARRAY[]::text[]
        UNION ALL
        SELECT r.representative_fixture_id, c.depth + 1, c.path || r.representative_fixture_id,
               c.versions || r.resolution_version
        FROM chain c
        JOIN football.fixture_identity_resolutions r
          ON r.member_fixture_id = c.fixture_id AND r.active
         AND r.resolution_status = 'DUPLICATE_RESOLVED'
         AND r.representative_fixture_id <> c.fixture_id
        WHERE c.depth < 8 AND NOT r.representative_fixture_id = ANY (c.path)
    )
    SELECT c.fixture_id, c.depth, c.versions
    FROM chain c
    JOIN football.matches member_match ON member_match.id = member_fixture
    JOIN football.matches target_match ON target_match.id = c.fixture_id
    JOIN football.product_fixtures member ON member.fixture_id = member_fixture
    JOIN football.product_fixtures target ON target.fixture_id = c.fixture_id
    WHERE c.depth > 0
      -- Parallel season rows (one competition period stored under several season IDs)
      -- hold the same event at the same kickoff; another kickoff needs the same season.
      AND (member_match.season_id = target_match.season_id
           OR member.kickoff_at = target.kickoff_at)
      AND football.product_competition_root(member.competition_id)
          = football.product_competition_root(target.competition_id)
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions hidden
          WHERE hidden.member_fixture_id = c.fixture_id AND hidden.active
            AND (hidden.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                              'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
                 OR (hidden.resolution_status = 'DUPLICATE_RESOLVED'
                     AND hidden.representative_fixture_id <> hidden.member_fixture_id)))
    ORDER BY c.depth DESC
    LIMIT 1
$$;
-- +goose StatementEnd

SELECT football.refresh_fixture_successors(NULL);

-- An accepted external prediction names a kickoff. It moves only to a verified copy at
-- the same kickoff (restored by 20261206120001), or across a reschedule the owner
-- proved: every resolution on the chain is an evidence-checked Mark as Duplicate
-- (OwnerFixtureDuplicateV1, #882). A stale-schedule resolution never redirects it.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_fixture_representative(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    SELECT s.successor_fixture_id
    FROM football.product_fixture_successors s
    JOIN football.product_fixtures member ON member.fixture_id=s.member_fixture_id
    JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
    WHERE s.member_fixture_id=member_fixture AND target.identity_status='VERIFIED'
      AND (target.kickoff_at=member.kickoff_at
           OR NOT EXISTS (SELECT 1 FROM unnest(s.resolution_versions) v
                          WHERE v NOT LIKE 'OwnerFixtureDuplicateV1:%'))
$$;
-- +goose StatementEnd

-- Why a duplicate-resolved fixture's dependents are not served, or NULL when they are
-- (or it is served itself, or holds none). Forecasts and external predictions follow
-- forecast lineage (product_fixture_successor_chain) to a served fixture; evaluation,
-- settlement and external predictions need that fixture VERIFIED. A final result is
-- served when the served fixture carries the same final; without lineage the direct
-- representative is the served fixture.
-- +goose StatementBegin
CREATE FUNCTION football.fixture_dependents_unserved(member uuid)
RETURNS text LANGUAGE plpgsql STABLE STRICT AS $$
DECLARE
    representative uuid;
    served uuid;
    has_forecasts boolean;
    has_predictions boolean;
    m record;
    t record;
BEGIN
    SELECT r.representative_fixture_id INTO representative
    FROM football.fixture_identity_resolutions r
    WHERE r.member_fixture_id = member AND r.active
      AND r.resolution_status = 'DUPLICATE_RESOLVED'
      AND r.representative_fixture_id <> r.member_fixture_id
    LIMIT 1;
    IF representative IS NULL THEN
        RETURN NULL;
    END IF;
    has_forecasts := EXISTS (SELECT 1 FROM football.product_forecasts f
                             WHERE f.fixture_id = member);
    has_predictions := EXISTS (
        SELECT 1 FROM football.external_predictions p
        WHERE p.fixture_id = member AND p.match_status = 'MATCHED'
          AND NOT EXISTS (SELECT 1 FROM football.external_prediction_bindings b
                          WHERE b.prediction_id = p.prediction_id)
        UNION ALL
        SELECT 1 FROM football.external_prediction_bindings b
        WHERE b.fixture_id = member AND b.match_status = 'MATCHED'
          AND NOT EXISTS (SELECT 1 FROM football.external_prediction_bindings later
                          WHERE later.previous_binding_id = b.binding_id));
    SELECT identity_status, status, home_score, away_score INTO m
    FROM football.product_fixtures WHERE fixture_id = member;
    IF NOT (has_forecasts OR has_predictions
            OR (m.status IN ('FINISHED', 'AWARDED') AND m.home_score IS NOT NULL)) THEN
        RETURN NULL;
    END IF;
    SELECT c.successor_fixture_id INTO served
    FROM football.product_fixture_successor_chain(member) c;
    IF served IS NULL THEN
        IF has_forecasts OR has_predictions THEN
            RETURN 'NO_LINEAGE';
        END IF;
        served := representative;
    END IF;
    SELECT identity_status, status, home_score, away_score INTO t
    FROM football.product_fixtures WHERE fixture_id = served;
    IF has_predictions AND t.identity_status IS DISTINCT FROM 'VERIFIED' THEN
        RETURN 'EXTERNAL_PREDICTIONS_UNVERIFIED';
    END IF;
    IF has_forecasts AND m.identity_status = 'VERIFIED'
       AND t.identity_status IS DISTINCT FROM 'VERIFIED' THEN
        RETURN 'FORECASTS_UNVERIFIED';
    END IF;
    IF m.status IN ('FINISHED', 'AWARDED') AND m.home_score IS NOT NULL THEN
        -- The served fixture must carry this final: never strand the only one.
        IF t.status NOT IN ('FINISHED', 'AWARDED') OR t.home_score IS NULL THEN
            RETURN 'RESULT_STRANDED';
        END IF;
        IF (m.home_score, m.away_score) IS DISTINCT FROM (t.home_score, t.away_score) THEN
            RETURN 'RESULT_CONFLICT';
        END IF;
    END IF;
    RETURN NULL;
END
$$;
-- +goose StatementEnd

-- The fixtures and every member whose active duplicate chain runs into them.
-- +goose StatementBegin
CREATE FUNCTION football.fixture_upstream(fixture_ids uuid[])
RETURNS TABLE (fixture_id uuid) LANGUAGE sql STABLE AS $$
    WITH RECURSIVE upstream(fixture_id, depth) AS (
        SELECT DISTINCT x, 0 FROM unnest(fixture_ids) x WHERE x IS NOT NULL
        UNION
        SELECT r.member_fixture_id, u.depth + 1
        FROM upstream u
        JOIN football.fixture_identity_resolutions r
          ON r.representative_fixture_id = u.fixture_id AND r.active
         AND r.resolution_status = 'DUPLICATE_RESOLVED'
         AND r.member_fixture_id <> r.representative_fixture_id
        WHERE u.depth < 8
    )
    SELECT DISTINCT fixture_id FROM upstream
$$;
-- +goose StatementEnd

-- Records, before a change, whether each fixture it can affect was served, so the
-- commit check refuses only what this transaction made worse (or wrote directly).
-- The first observation in a transaction wins; a rolled-back savepoint takes its rows.
-- +goose StatementBegin
CREATE FUNCTION football.watch_fixture_dependents(
    fixture_ids uuid[], direct uuid, graph boolean)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF to_regclass('pg_temp.fixture_dependents_watch') IS NULL THEN
        EXECUTE 'CREATE TEMP TABLE fixture_dependents_watch (
                     member_fixture_id uuid PRIMARY KEY,
                     direct boolean NOT NULL,
                     served boolean NOT NULL,
                     graph boolean NOT NULL) ON COMMIT DROP';
    END IF;
    IF NOT graph THEN
        -- A forecast or prediction write serves or hides only its own fixture, which
        -- is judged at commit as written; nothing upstream changes.
        EXECUTE 'INSERT INTO pg_temp.fixture_dependents_watch
                 SELECT x, true, true, false FROM unnest($1) x WHERE x IS NOT NULL
                 ON CONFLICT (member_fixture_id) DO UPDATE SET direct = true'
            USING fixture_ids;
        RETURN;
    END IF;
    EXECUTE 'INSERT INTO pg_temp.fixture_dependents_watch
             SELECT u.fixture_id, u.fixture_id IS NOT DISTINCT FROM $2,
                    football.fixture_dependents_unserved(u.fixture_id) IS NULL, $3
             FROM football.fixture_upstream($1) u
             ON CONFLICT (member_fixture_id) DO UPDATE
                 SET direct = fixture_dependents_watch.direct OR EXCLUDED.direct,
                     graph = fixture_dependents_watch.graph OR EXCLUDED.graph'
        USING fixture_ids, direct, graph;
END
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.watch_fixture_dependents_trigger() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME = 'fixture_identity_resolutions' THEN
        IF TG_OP = 'DELETE' THEN
            PERFORM football.watch_fixture_dependents(
                ARRAY[OLD.member_fixture_id, OLD.representative_fixture_id], NULL, true);
            RETURN OLD;
        END IF;
        PERFORM football.watch_fixture_dependents(
            ARRAY[NEW.member_fixture_id, NEW.representative_fixture_id]
                || CASE WHEN TG_OP = 'UPDATE'
                        THEN ARRAY[OLD.member_fixture_id, OLD.representative_fixture_id]
                        ELSE '{}'::uuid[] END,
            -- Any write that leaves the row hiding its member is judged as new,
            -- reactivations and re-inserted pairs included.
            CASE WHEN NEW.active AND NEW.resolution_status = 'DUPLICATE_RESOLVED'
                      AND NEW.member_fixture_id <> NEW.representative_fixture_id
                 THEN NEW.member_fixture_id END,
            true);
    ELSIF TG_TABLE_NAME = 'product_fixtures' THEN
        PERFORM football.watch_fixture_dependents(ARRAY[NEW.fixture_id], NULL, true);
    ELSIF TG_TABLE_NAME = 'matches' THEN
        PERFORM football.watch_fixture_dependents(ARRAY[NEW.id], NULL, true);
    ELSE
        -- A forecast or matched external prediction written onto a hidden copy.
        PERFORM football.watch_fixture_dependents(
            ARRAY[NEW.fixture_id], NEW.fixture_id, false);
    END IF;
    RETURN NEW;
END
$$;
-- +goose StatementEnd

-- Runs at commit with owner rights (it refreshes lineage whoever wrote). Graph changes
-- serialize on one lock; forecast and prediction writes share it, so publishers never
-- wait on each other, only on an in-flight graph commit check. Each check reads what
-- concurrent transactions committed, and graph changes refresh lineage before it is
-- judged, so lineage cannot be left stale.
-- +goose StatementBegin
CREATE FUNCTION football.enforce_fixture_dependents() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
-- Bounded waiting: a commit never waits longer than this for the lock; it fails with
-- lock_not_available and the caller retries, instead of queueing without limit.
SET lock_timeout = '30s' AS $$
DECLARE pending boolean; exclusive boolean; refused record;
BEGIN
    IF to_regclass('pg_temp.fixture_dependents_watch') IS NULL THEN
        RETURN NULL;
    END IF;
    EXECUTE 'SELECT EXISTS (SELECT 1 FROM pg_temp.fixture_dependents_watch)' INTO pending;
    IF NOT pending THEN
        RETURN NULL;
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION USING ERRCODE = 'check_violation',
            MESSAGE = 'fixture identity and dependent writes must run READ COMMITTED',
            HINT = 'The commit check must read what concurrent writers committed.';
    END IF;
    -- Changes to the resolution graph, identity, season or competition take the lock
    -- exclusively and refresh lineage; dependents written alone share it.
    EXECUTE 'SELECT bool_or(graph) FROM pg_temp.fixture_dependents_watch' INTO exclusive;
    -- Taken only here, after every lock the transaction's own work takes, and outside
    -- the ordered lock ledger: it cannot reverse an application lock order.
    IF exclusive THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('football.fixture_dependents_backstop', 0));
    ELSE
        PERFORM pg_advisory_xact_lock_shared(
            hashtextextended('football.fixture_dependents_backstop', 0));
    END IF;
    -- Members whose chains concurrent commits now run through this transaction's
    -- fixtures; each passed its own commit check, so lineage then served it. A
    -- dependents-only transaction changes no chain, so it judges just what it wrote.
    IF exclusive THEN
        EXECUTE 'INSERT INTO pg_temp.fixture_dependents_watch
                 SELECT u.fixture_id, false,
                        EXISTS (SELECT 1 FROM football.product_fixture_successors s
                                WHERE s.member_fixture_id = u.fixture_id), false
                 FROM football.fixture_upstream(
                     ARRAY(SELECT member_fixture_id FROM pg_temp.fixture_dependents_watch)) u
                 ON CONFLICT (member_fixture_id) DO NOTHING';
        EXECUTE 'SELECT football.refresh_fixture_successors(
                     ARRAY(SELECT member_fixture_id FROM pg_temp.fixture_dependents_watch))';
    END IF;
    -- A final stranded as a side effect (a provider kickoff or identity correction, or a
    -- chain change upstream) never fails the writer: provider data must keep landing.
    -- consolidate_hidden_finals carries or shows it again on the next sync, and the
    -- daily census counts what remains. Writing the hiding resolution itself is refused.
    EXECUTE 'SELECT w.member_fixture_id AS member, w.reason FROM (
                 SELECT member_fixture_id, direct, served,
                        football.fixture_dependents_unserved(member_fixture_id) AS reason
                 FROM pg_temp.fixture_dependents_watch) w
             WHERE w.reason IS NOT NULL
               AND (w.direct OR (w.served AND w.reason NOT IN (''RESULT_STRANDED'',
                                                                ''RESULT_CONFLICT'')))
             ORDER BY w.member_fixture_id LIMIT 1' INTO refused;
    EXECUTE 'DELETE FROM pg_temp.fixture_dependents_watch';
    IF refused.member IS NOT NULL THEN
        RAISE EXCEPTION USING ERRCODE = 'check_violation',
            MESSAGE = format('fixture %s would be hidden with its dependents (%s)',
                             refused.member, refused.reason),
            HINT = 'Forecasts, external predictions and finals must stay served (#869).';
    END IF;
    RETURN NULL;
END
$$;
-- +goose StatementEnd

-- Writers (worker, evaluation, API) reach the watch and the lineage refresh only
-- through these owner functions.
REVOKE ALL ON FUNCTION football.watch_fixture_dependents(uuid[], uuid, boolean) FROM PUBLIC;

-- Watch before each change, while the previous state is still readable. Named to run
-- after skip_fixture_resolution_cycle, which may drop a cycle-forming row.
CREATE TRIGGER watch_fixture_dependents
    BEFORE INSERT OR DELETE ON football.fixture_identity_resolutions
    FOR EACH ROW EXECUTE FUNCTION football.watch_fixture_dependents_trigger();
CREATE TRIGGER watch_fixture_dependents_update
    BEFORE UPDATE ON football.fixture_identity_resolutions
    FOR EACH ROW
    WHEN ((OLD.active, OLD.resolution_status, OLD.member_fixture_id, OLD.representative_fixture_id)
          IS DISTINCT FROM
          (NEW.active, NEW.resolution_status, NEW.member_fixture_id, NEW.representative_fixture_id))
    EXECUTE FUNCTION football.watch_fixture_dependents_trigger();
CREATE TRIGGER watch_fixture_dependents
    BEFORE UPDATE ON football.product_fixtures
    FOR EACH ROW
    WHEN ((OLD.identity_status, OLD.competition_id, OLD.kickoff_at) IS DISTINCT FROM
          (NEW.identity_status, NEW.competition_id, NEW.kickoff_at))
    EXECUTE FUNCTION football.watch_fixture_dependents_trigger();
CREATE TRIGGER watch_fixture_dependents
    BEFORE UPDATE ON football.matches
    FOR EACH ROW
    WHEN ((OLD.season_id, OLD.competition_id) IS DISTINCT FROM
          (NEW.season_id, NEW.competition_id))
    EXECUTE FUNCTION football.watch_fixture_dependents_trigger();
CREATE TRIGGER watch_fixture_dependents
    BEFORE INSERT OR UPDATE OF fixture_id ON football.product_forecasts
    FOR EACH ROW EXECUTE FUNCTION football.watch_fixture_dependents_trigger();
CREATE TRIGGER watch_fixture_dependents
    BEFORE INSERT OR UPDATE OF fixture_id, match_status ON football.external_predictions
    FOR EACH ROW WHEN (NEW.match_status = 'MATCHED')
    EXECUTE FUNCTION football.watch_fixture_dependents_trigger();
CREATE TRIGGER watch_fixture_dependents
    BEFORE INSERT ON football.external_prediction_bindings
    FOR EACH ROW WHEN (NEW.match_status = 'MATCHED')
    EXECUTE FUNCTION football.watch_fixture_dependents_trigger();

-- One commit check per watched transaction; later firings find the watch empty.
CREATE CONSTRAINT TRIGGER enforce_fixture_dependents
    AFTER INSERT OR UPDATE OR DELETE ON football.fixture_identity_resolutions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION football.enforce_fixture_dependents();
CREATE CONSTRAINT TRIGGER enforce_fixture_dependents
    AFTER UPDATE ON football.product_fixtures
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN ((OLD.identity_status, OLD.competition_id, OLD.kickoff_at) IS DISTINCT FROM
          (NEW.identity_status, NEW.competition_id, NEW.kickoff_at))
    EXECUTE FUNCTION football.enforce_fixture_dependents();
CREATE CONSTRAINT TRIGGER enforce_fixture_dependents
    AFTER UPDATE ON football.matches
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN ((OLD.season_id, OLD.competition_id) IS DISTINCT FROM
          (NEW.season_id, NEW.competition_id))
    EXECUTE FUNCTION football.enforce_fixture_dependents();
CREATE CONSTRAINT TRIGGER enforce_fixture_dependents
    AFTER INSERT OR UPDATE OF fixture_id ON football.product_forecasts
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION football.enforce_fixture_dependents();
CREATE CONSTRAINT TRIGGER enforce_fixture_dependents
    AFTER INSERT OR UPDATE OF fixture_id, match_status ON football.external_predictions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.match_status = 'MATCHED')
    EXECUTE FUNCTION football.enforce_fixture_dependents();
CREATE CONSTRAINT TRIGGER enforce_fixture_dependents
    AFTER INSERT ON football.external_prediction_bindings
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.match_status = 'MATCHED')
    EXECUTE FUNCTION football.enforce_fixture_dependents();

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_fixture_representative(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    SELECT s.successor_fixture_id
    FROM football.product_fixture_successors s
    JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
    JOIN football.product_fixtures member ON member.fixture_id=s.member_fixture_id
    WHERE s.member_fixture_id=member_fixture AND target.identity_status='VERIFIED'
      AND target.kickoff_at=member.kickoff_at
$$;
-- +goose StatementEnd
DROP TRIGGER enforce_fixture_dependents ON football.external_prediction_bindings;
DROP TRIGGER enforce_fixture_dependents ON football.external_predictions;
DROP TRIGGER enforce_fixture_dependents ON football.product_forecasts;
DROP TRIGGER enforce_fixture_dependents ON football.matches;
DROP TRIGGER enforce_fixture_dependents ON football.product_fixtures;
DROP TRIGGER enforce_fixture_dependents ON football.fixture_identity_resolutions;
DROP TRIGGER watch_fixture_dependents ON football.external_prediction_bindings;
DROP TRIGGER watch_fixture_dependents ON football.external_predictions;
DROP TRIGGER watch_fixture_dependents ON football.product_forecasts;
DROP TRIGGER watch_fixture_dependents ON football.matches;
DROP TRIGGER watch_fixture_dependents ON football.product_fixtures;
DROP TRIGGER watch_fixture_dependents_update ON football.fixture_identity_resolutions;
DROP TRIGGER watch_fixture_dependents ON football.fixture_identity_resolutions;
DROP FUNCTION football.enforce_fixture_dependents();
DROP FUNCTION football.watch_fixture_dependents_trigger();
DROP FUNCTION football.watch_fixture_dependents(uuid[], uuid, boolean);
DROP FUNCTION football.fixture_upstream(uuid[]);
DROP FUNCTION football.fixture_dependents_unserved(uuid);
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_fixture_successor_chain(member_fixture uuid)
RETURNS TABLE (successor_fixture_id uuid, depth integer, resolution_versions text[])
LANGUAGE sql STABLE STRICT AS $$
    WITH RECURSIVE chain(fixture_id, depth, path, versions) AS (
        SELECT member_fixture, 0, ARRAY[member_fixture], ARRAY[]::text[]
        UNION ALL
        SELECT r.representative_fixture_id, c.depth + 1, c.path || r.representative_fixture_id,
               c.versions || r.resolution_version
        FROM chain c
        JOIN football.fixture_identity_resolutions r
          ON r.member_fixture_id = c.fixture_id AND r.active
         AND r.resolution_status = 'DUPLICATE_RESOLVED'
         AND r.representative_fixture_id <> c.fixture_id
        WHERE c.depth < 8 AND NOT r.representative_fixture_id = ANY (c.path)
    )
    SELECT c.fixture_id, c.depth, c.versions
    FROM chain c
    JOIN football.matches member_match ON member_match.id = member_fixture
    JOIN football.matches target_match ON target_match.id = c.fixture_id
    JOIN football.product_fixtures member ON member.fixture_id = member_fixture
    JOIN football.product_fixtures target ON target.fixture_id = c.fixture_id
    WHERE c.depth > 0
      AND member_match.season_id = target_match.season_id
      AND football.product_competition_root(member.competition_id)
          = football.product_competition_root(target.competition_id)
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions hidden
          WHERE hidden.member_fixture_id = c.fixture_id AND hidden.active
            AND (hidden.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                              'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
                 OR (hidden.resolution_status = 'DUPLICATE_RESOLVED'
                     AND hidden.representative_fixture_id <> hidden.member_fixture_id)))
    ORDER BY c.depth DESC
    LIMIT 1
$$;
-- +goose StatementEnd
SELECT football.refresh_fixture_successors(NULL);
