-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Serving hides every fixture under an active DUPLICATE_RESOLVED row, so two copies of one match that name each other as representative hide the match completely. The operating database holds 99 such cycles (198 fixtures), written when a reviewed provider mapping or a same-event decision pointed a fixture at a copy that was already resolved into it. This migration deactivates, in each cycle, the row of the copy that should represent the match: a final copy over a non-final one, then the representative named by the newest decision. Every other copy stays resolved into it, so each match is served exactly once. A new trigger skips any later DUPLICATE_RESOLVED write that would close a cycle, which leaves the existing representative serving; the previous build's writes keep working and can no longer hide a match."}
-- +goose Up
WITH RECURSIVE dup AS (
    SELECT member_fixture_id AS member, representative_fixture_id AS representative,
           created_at
    FROM football.fixture_identity_resolutions
    WHERE active AND resolution_status = 'DUPLICATE_RESOLVED'
      AND member_fixture_id <> representative_fixture_id
), walk (start, here, path) AS (
    SELECT member, representative, ARRAY[member] FROM dup
    UNION ALL
    SELECT walk.start, dup.representative, walk.path || walk.here
    FROM walk JOIN dup ON dup.member = walk.here
    WHERE walk.here <> walk.start AND NOT walk.here = ANY (walk.path)
      AND cardinality(walk.path) < 64
), cyclic AS (
    SELECT start AS fixture_id,
           (SELECT min(item::text) FROM unnest(path) AS item) AS cycle_key
    FROM walk WHERE here = start
), newest AS (
    SELECT DISTINCT ON (cyclic.cycle_key) cyclic.cycle_key, dup.representative
    FROM cyclic JOIN dup ON dup.member = cyclic.fixture_id
    ORDER BY cyclic.cycle_key, dup.created_at DESC, dup.member
), winner AS (
    SELECT DISTINCT ON (cyclic.cycle_key) cyclic.fixture_id
    FROM cyclic
    JOIN newest USING (cycle_key)
    LEFT JOIN football.product_fixtures f ON f.fixture_id = cyclic.fixture_id
    ORDER BY cyclic.cycle_key,
             COALESCE(f.status IN ('FINISHED', 'AWARDED'), false) DESC,
             cyclic.fixture_id = newest.representative DESC,
             cyclic.fixture_id
)
UPDATE football.fixture_identity_resolutions r SET active = false
FROM winner
WHERE r.member_fixture_id = winner.fixture_id AND r.active
  AND r.resolution_status = 'DUPLICATE_RESOLVED';

-- +goose StatementBegin
CREATE FUNCTION football.skip_fixture_resolution_cycle() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    here uuid := NEW.representative_fixture_id;
    seen uuid[] := ARRAY[NEW.member_fixture_id];
BEGIN
    -- Writers serialize under the fixture crosswalk lock; this guard only reads.
    LOOP
        IF here = NEW.member_fixture_id THEN
            RAISE NOTICE 'skipped % -> %: the representative is already resolved into the member',
                NEW.member_fixture_id, NEW.representative_fixture_id;
            RETURN NULL;
        END IF;
        EXIT WHEN here = ANY (seen);
        seen := seen || here;
        SELECT representative_fixture_id INTO here
        FROM football.fixture_identity_resolutions
        WHERE member_fixture_id = here AND active
          AND resolution_status = 'DUPLICATE_RESOLVED'
          AND representative_fixture_id <> member_fixture_id;
        EXIT WHEN NOT FOUND;
    END LOOP;
    RETURN NEW;
END
$$;
-- +goose StatementEnd

CREATE TRIGGER skip_fixture_resolution_cycle
BEFORE INSERT OR UPDATE ON football.fixture_identity_resolutions
FOR EACH ROW
WHEN (NEW.active AND NEW.resolution_status = 'DUPLICATE_RESOLVED'
      AND NEW.member_fixture_id <> NEW.representative_fixture_id)
EXECUTE FUNCTION football.skip_fixture_resolution_cycle();

-- +goose Down
DROP TRIGGER skip_fixture_resolution_cycle ON football.fixture_identity_resolutions;
DROP FUNCTION football.skip_fixture_resolution_cycle();
-- Deactivated cycle rows stay inactive: reactivating them would hide the matches again.
