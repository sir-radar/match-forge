-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Result review conflicts also list the final status of each duplicate copy resolved into a fixture, and resolution or successor changes refresh the served fixture's review case. Only append-only review rows are written: once for the served fixtures that already disagree, then by triggers. Served results, history eligibility and settlement are unchanged. The previous build ignores the extra conflict items."}
-- +goose Up

-- One canonical fixture keeps every provider's claim (#1163). A duplicate copy that is
-- resolved into a served fixture keeps its own row, score, status and source evidence;
-- only the served fixture is read. When that copy states a different final status (for
-- example football-data.co.uk FINISHED 3-0 against FotMob AWARDED 3-0), the claim is a
-- RESULT_STATUS_CONFLICT of the served fixture's result review case, next to the
-- conflicts its own provider observations already raise. The served status stays the
-- governed interpretation: a case changes no result, history eligibility or settlement
-- by itself, and an owner decision on the case is the governed correction.
--
-- Measured on 12 December 2026 (read-only): 70 active resolved copies in 62 served
-- fixtures state a different final status, 4 of them FINISHED against a served AWARDED
-- with the same score.

-- The copies a fixture serves: active duplicate resolutions into it, followed through
-- forecast lineage (product_fixture_successors) as the served-copy readers do.
-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_copies_served_by(fixture_key uuid)
RETURNS TABLE (member_fixture_id uuid) LANGUAGE sql STABLE AS $$
    SELECT r.member_fixture_id
    FROM football.fixture_identity_resolutions r
    LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id = r.member_fixture_id
    WHERE r.representative_fixture_id = fixture_key AND r.active
      AND r.resolution_status = 'DUPLICATE_RESOLVED'
      AND r.member_fixture_id <> r.representative_fixture_id
      AND (s.successor_fixture_id IS NULL OR s.successor_fixture_id = fixture_key)
    UNION
    SELECT r.member_fixture_id
    FROM football.product_fixture_successors s
    JOIN football.fixture_identity_resolutions r ON r.member_fixture_id = s.member_fixture_id
    WHERE s.successor_fixture_id = fixture_key AND r.active
      AND r.resolution_status = 'DUPLICATE_RESOLVED'
      AND r.member_fixture_id <> r.representative_fixture_id
$$;
-- +goose StatementEnd

-- The fixture that serves one copy, if the copy is resolved into another.
-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_served_copy(member_key uuid) RETURNS uuid
LANGUAGE sql STABLE AS $$
    SELECT COALESCE(s.successor_fixture_id, r.representative_fixture_id)
    FROM football.fixture_identity_resolutions r
    LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id = r.member_fixture_id
    WHERE r.member_fixture_id = member_key AND r.active
      AND r.resolution_status = 'DUPLICATE_RESOLVED'
      AND r.member_fixture_id <> r.representative_fixture_id
    ORDER BY r.created_at DESC LIMIT 1
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.result_review_conflicts(fixture_key uuid) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT coalesce(jsonb_agg(item ORDER BY item->>'kind', item->>'provider',
                              item->>'fixture_id'), '[]'::jsonb)
    FROM (
        SELECT jsonb_build_object(
                   'kind', 'PROVIDER_FINAL_DISAGREEMENT', 'provider', final->>'provider',
                   'provider_match_id', final->>'provider_match_id',
                   'status', 'FINISHED', 'score_basis', 'REGULATION_90',
                   'home', (final->>'home')::int, 'away', (final->>'away')::int,
                   'snapshot_id', final->>'snapshot_id', 'observed_at', final->>'observed_at') AS item
        FROM football.product_result_disputes dispute
        CROSS JOIN LATERAL jsonb_array_elements(dispute.disagreeing_finals) final
        WHERE dispute.fixture_id = fixture_key
        UNION ALL
        -- A provider's durable final status differs from the served one
        -- (for example FINISHED against AWARDED or ABANDONED).
        SELECT jsonb_build_object(
                   'kind', 'RESULT_STATUS_CONFLICT', 'provider', latest.provider_code,
                   'provider_match_id', latest.provider_match_id,
                   'status', latest.canonical_status, 'score_basis', latest.result_score_basis,
                   'home', latest.home_score, 'away', latest.away_score,
                   'snapshot_id', latest.source_snapshot_id, 'observed_at', latest.observed_at)
        FROM football.product_fixtures fixture
        CROSS JOIN LATERAL (
            SELECT DISTINCT ON (o.provider_code) o.provider_code, o.provider_match_id,
                   o.canonical_status, o.result_score_basis, o.home_score, o.away_score,
                   o.source_snapshot_id, o.observed_at
            FROM football.product_provider_fixture_observations o
            WHERE o.canonical_fixture_id = fixture.fixture_id
              AND o.canonical_status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
            ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC,
                     o.observation_id DESC
        ) latest
        WHERE fixture.fixture_id = fixture_key
          AND fixture.status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
          AND latest.canonical_status <> fixture.status
        UNION ALL
        -- A duplicate copy resolved into this fixture states a different final status.
        -- Its claim is attributed to the copy's own provider observation of that status,
        -- else to the source of the copy's latest history decision.
        SELECT jsonb_build_object(
                   'kind', 'RESULT_STATUS_CONFLICT',
                   'provider', coalesce(claim.provider_code, 'unattributed'),
                   'provider_match_id', claim.provider_match_id,
                   'fixture_id', member.fixture_id, 'status', member.status,
                   'score_basis', member.result_score_basis,
                   'home', member.home_score, 'away', member.away_score,
                   'snapshot_id', claim.snapshot_id, 'observed_at', claim.observed_at)
        FROM football.product_fixtures fixture
        JOIN football.product_fixture_copies_served_by(fixture_key) copy ON true
        JOIN football.product_fixtures member ON member.fixture_id = copy.member_fixture_id
        LEFT JOIN LATERAL (
            SELECT * FROM (
                SELECT 1 AS rank, o.provider_code, o.provider_match_id,
                       o.source_snapshot_id AS snapshot_id, o.observed_at
                FROM football.product_provider_fixture_observations o
                WHERE o.canonical_fixture_id = member.fixture_id
                  AND o.canonical_status = member.status
                UNION ALL
                SELECT 2, h.source_provider_code, NULL, h.source_snapshot_id, h.source_known_at
                FROM football.product_match_history_decisions h
                WHERE h.fixture_id = member.fixture_id AND h.source_snapshot_id IS NOT NULL
            ) source ORDER BY rank, observed_at DESC NULLS LAST LIMIT 1
        ) claim ON true
        WHERE fixture.fixture_id = fixture_key
          AND fixture.status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
          AND member.status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
          AND member.status <> fixture.status
    ) conflicts
$$;
-- +goose StatementEnd

-- Whether a copy's claim can change the served fixture's case: the copy states a
-- different final status, or the served fixture already has a case to keep current.
-- The guard keeps refreshes off the ordinary merge path (FINISHED copies of a FINISHED
-- match): a refresh costs about 8 ms in production, and a merge resolves up to ~250
-- copies.
-- +goose StatementBegin
CREATE FUNCTION football.result_review_claim_matters(served_key uuid, copy_key uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM football.product_result_review_cases WHERE fixture_id = served_key)
        OR EXISTS (
            SELECT 1 FROM football.product_fixtures served
            JOIN football.product_fixtures copy ON copy.fixture_id = copy_key
            WHERE served.fixture_id = served_key
              AND served.status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
              AND copy.status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
              AND copy.status <> served.status)
$$;
-- +goose StatementEnd

-- A changed copy also refreshes the case of the fixture that serves it.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.detect_result_review() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE changed uuid; served uuid;
BEGIN
    IF TG_TABLE_NAME = 'product_provider_fixture_observations' THEN
        changed := NEW.canonical_fixture_id;
    ELSE
        changed := NEW.fixture_id;
    END IF;
    PERFORM football.refresh_result_review(changed);
    served := football.product_fixture_served_copy(changed);
    IF served IS NOT NULL AND served <> changed
       AND football.result_review_claim_matters(served, changed) THEN
        PERFORM football.refresh_result_review(served);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

-- A resolution or successor that starts or stops serving a copy refreshes the served
-- fixture's case: a team merge records the copy's claim, and its reversal clears it.
-- +goose StatementBegin
CREATE FUNCTION football.detect_result_review_lineage() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    direct uuid;
    target uuid;
BEGIN
    -- NEW's fields are resolved per row type, so each table names its own column.
    IF TG_TABLE_NAME = 'fixture_identity_resolutions' THEN
        direct := NEW.representative_fixture_id;
    ELSE
        direct := NEW.successor_fixture_id;
    END IF;
    FOR target IN
        SELECT DISTINCT t FROM unnest(ARRAY[
            direct, football.product_fixture_served_copy(NEW.member_fixture_id)]) t
        WHERE t IS NOT NULL AND t <> NEW.member_fixture_id
    LOOP
        IF football.result_review_claim_matters(target, NEW.member_fixture_id) THEN
            PERFORM football.refresh_result_review(target);
        END IF;
    END LOOP;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER detect_result_review_resolution
    AFTER INSERT OR UPDATE OF active ON football.fixture_identity_resolutions
    FOR EACH ROW WHEN (NEW.resolution_status = 'DUPLICATE_RESOLVED'
                       AND NEW.member_fixture_id <> NEW.representative_fixture_id)
    EXECUTE FUNCTION football.detect_result_review_lineage();
CREATE TRIGGER detect_result_review_successor
    AFTER INSERT OR UPDATE ON football.product_fixture_successors
    FOR EACH ROW EXECUTE FUNCTION football.detect_result_review_lineage();

-- Record the claims of copies resolved before this migration. Idempotent: an unchanged
-- case gets no new revision.
SELECT count(football.refresh_result_review(served.fixture_id))
FROM (
    SELECT DISTINCT COALESCE(s.successor_fixture_id, r.representative_fixture_id) AS fixture_id
    FROM football.fixture_identity_resolutions r
    LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id = r.member_fixture_id
    JOIN football.product_fixtures member ON member.fixture_id = r.member_fixture_id
    WHERE r.active AND r.resolution_status = 'DUPLICATE_RESOLVED'
      AND r.member_fixture_id <> r.representative_fixture_id
      AND member.status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
) served;

-- +goose Down
DROP TRIGGER detect_result_review_successor ON football.product_fixture_successors;
DROP TRIGGER detect_result_review_resolution ON football.fixture_identity_resolutions;
DROP FUNCTION football.detect_result_review_lineage();
DROP FUNCTION football.result_review_claim_matters(uuid, uuid);
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.detect_result_review() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME = 'product_provider_fixture_observations' THEN
        PERFORM football.refresh_result_review(NEW.canonical_fixture_id);
    ELSE
        PERFORM football.refresh_result_review(NEW.fixture_id);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.result_review_conflicts(fixture_key uuid) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT coalesce(jsonb_agg(item ORDER BY item->>'kind', item->>'provider'), '[]'::jsonb)
    FROM (
        SELECT jsonb_build_object(
                   'kind', 'PROVIDER_FINAL_DISAGREEMENT', 'provider', final->>'provider',
                   'provider_match_id', final->>'provider_match_id',
                   'status', 'FINISHED', 'score_basis', 'REGULATION_90',
                   'home', (final->>'home')::int, 'away', (final->>'away')::int,
                   'snapshot_id', final->>'snapshot_id', 'observed_at', final->>'observed_at') AS item
        FROM football.product_result_disputes dispute
        CROSS JOIN LATERAL jsonb_array_elements(dispute.disagreeing_finals) final
        WHERE dispute.fixture_id = fixture_key
        UNION ALL
        SELECT jsonb_build_object(
                   'kind', 'RESULT_STATUS_CONFLICT', 'provider', latest.provider_code,
                   'provider_match_id', latest.provider_match_id,
                   'status', latest.canonical_status, 'score_basis', latest.result_score_basis,
                   'home', latest.home_score, 'away', latest.away_score,
                   'snapshot_id', latest.source_snapshot_id, 'observed_at', latest.observed_at)
        FROM football.product_fixtures fixture
        CROSS JOIN LATERAL (
            SELECT DISTINCT ON (o.provider_code) o.provider_code, o.provider_match_id,
                   o.canonical_status, o.result_score_basis, o.home_score, o.away_score,
                   o.source_snapshot_id, o.observed_at
            FROM football.product_provider_fixture_observations o
            WHERE o.canonical_fixture_id = fixture.fixture_id
              AND o.canonical_status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
            ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC,
                     o.observation_id DESC
        ) latest
        WHERE fixture.fixture_id = fixture_key
          AND fixture.status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED')
          AND latest.canonical_status <> fixture.status
    ) conflicts
$$;
-- +goose StatementEnd
DROP FUNCTION football.product_fixture_served_copy(uuid);
DROP FUNCTION football.product_fixture_copies_served_by(uuid);
