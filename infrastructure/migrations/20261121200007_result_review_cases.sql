-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds append-only result review tables, a status view and detection triggers on final observations and fixture result changes. The previous build ignores the new tables; the triggers only insert review rows."}
-- +goose Up
-- Durable Admin review cases for disputed official results (issue #392).
--
-- One case per fixture holds every result contradiction for it, so repeated
-- scans and several providers never open duplicate cases. Revisions are
-- append-only and content-addressed:
--   DETECTED   the current provider contradictions, recorded only when they change;
--   REGISTERED official or other external evidence submitted by an agent or owner,
--              recorded once per distinct evidence document.
-- Each revision stores case_sha256, the hash of the case's complete current
-- evidence. Owner decisions are ordinary resolution_review_events under
-- case_key 'result_review:<fixture_id>' and bind the case_sha256 they reviewed.
-- New evidence changes case_sha256 and reopens the case; evidence that returns
-- to an already decided state does not, so stale replays cannot revive it.
--
-- A case never changes the served result or history eligibility by itself. While
-- it is open, or approved for a value that differs from the served score, the
-- automatic same-provider history correction skips the fixture.

CREATE TABLE football.product_result_review_cases (
    case_id uuid PRIMARY KEY DEFAULT uuidv7(),
    fixture_id uuid NOT NULL UNIQUE REFERENCES football.matches (id),
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE football.product_result_review_revisions (
    revision_id uuid PRIMARY KEY DEFAULT uuidv7(),
    case_id uuid NOT NULL REFERENCES football.product_result_review_cases (case_id),
    origin text NOT NULL CHECK (origin IN ('DETECTED', 'REGISTERED')),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    evidence_sha256 football.sha256_hex NOT NULL,
    case_sha256 football.sha256_hex NOT NULL,
    submitted_by text NOT NULL CHECK (submitted_by ~ '^(system|agent|owner):[A-Za-z0-9._-]{1,64}$'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (origin <> 'REGISTERED' OR jsonb_typeof(evidence -> 'claims') = 'array')
);
CREATE INDEX product_result_review_revisions_case_idx
    ON football.product_result_review_revisions (case_id, recorded_at DESC, revision_id DESC);
CREATE UNIQUE INDEX product_result_review_registered_once
    ON football.product_result_review_revisions (case_id, evidence_sha256)
    WHERE origin = 'REGISTERED';

CREATE TRIGGER product_result_review_cases_append_only
    BEFORE UPDATE OR DELETE ON football.product_result_review_cases
    FOR EACH ROW EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER product_result_review_revisions_append_only
    BEFORE UPDATE OR DELETE ON football.product_result_review_revisions
    FOR EACH ROW EXECUTE FUNCTION football.reject_dependency_lineage_mutation();

-- +goose StatementBegin
CREATE FUNCTION football.result_review_sha256(value jsonb) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT encode(sha256(convert_to(value::text, 'UTF8')), 'hex')
$$;
-- +goose StatementEnd

-- Current provider contradictions for one fixture. Each item carries stable facts
-- (hashed) and display-only provenance (snapshot, observation time).
-- +goose StatementBegin
CREATE FUNCTION football.result_review_conflicts(fixture_key uuid) RETURNS jsonb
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
    ) conflicts
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.latest_result_review_detection(case_key uuid) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT evidence_sha256 FROM football.product_result_review_revisions
    WHERE case_id = case_key AND origin = 'DETECTED'
    ORDER BY recorded_at DESC, revision_id DESC LIMIT 1
$$;
-- +goose StatementEnd

-- Record the fixture's current provider contradictions. Opens a case on the
-- first contradiction and appends a DETECTED revision only when the facts change.
-- Returns OPENED, REVISED or UNCHANGED.
-- +goose StatementBegin
CREATE FUNCTION football.refresh_result_review(fixture_key uuid) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
    conflicts jsonb := football.result_review_conflicts(fixture_key);
    facts jsonb;
    facts_sha text;
    review uuid;
    previous text;
    served record;
BEGIN
    SELECT case_id INTO review FROM football.product_result_review_cases
     WHERE fixture_id = fixture_key;
    IF review IS NULL AND jsonb_array_length(conflicts) = 0 THEN
        RETURN 'UNCHANGED';
    END IF;
    IF review IS NULL THEN
        INSERT INTO football.product_result_review_cases (fixture_id) VALUES (fixture_key)
        ON CONFLICT (fixture_id) DO NOTHING;
    END IF;
    -- Serialize detection and registration for this case.
    SELECT case_id INTO review FROM football.product_result_review_cases
     WHERE fixture_id = fixture_key FOR UPDATE;
    SELECT status, home_score, away_score, result_score_basis INTO served
      FROM football.product_fixtures WHERE fixture_id = fixture_key;
    SELECT coalesce(jsonb_agg(item - 'snapshot_id' - 'observed_at'), '[]'::jsonb) INTO facts
      FROM jsonb_array_elements(conflicts) item;
    facts := jsonb_build_object('conflicts', facts, 'served', jsonb_build_object(
        'status', served.status, 'home', served.home_score, 'away', served.away_score,
        'score_basis', served.result_score_basis));
    facts_sha := football.result_review_sha256(facts);
    previous := football.latest_result_review_detection(review);
    IF previous IS NOT DISTINCT FROM facts_sha
       OR (previous IS NULL AND jsonb_array_length(conflicts) = 0) THEN
        RETURN 'UNCHANGED';
    END IF;
    INSERT INTO football.product_result_review_revisions
        (case_id, origin, evidence, evidence_sha256, submitted_by)
    VALUES (review, 'DETECTED',
            jsonb_build_object('conflicts', conflicts, 'served', facts->'served'),
            facts_sha, 'system:result-review-detector');
    RETURN CASE WHEN previous IS NULL THEN 'OPENED' ELSE 'REVISED' END;
END;
$$;
-- +goose StatementEnd

-- Register one external evidence document (claims, citations, missing proof).
-- Returns the new revision ID, or NULL when the same document is already recorded.
-- +goose StatementBegin
CREATE FUNCTION football.register_result_review_evidence(
    fixture_key uuid, evidence jsonb, submitter text
) RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE review uuid; document_sha text := football.result_review_sha256(evidence); added uuid;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM football.product_fixtures WHERE fixture_id = fixture_key) THEN
        RAISE EXCEPTION 'result review evidence must name a product fixture'
            USING ERRCODE = '23503';
    END IF;
    INSERT INTO football.product_result_review_cases (fixture_id) VALUES (fixture_key)
    ON CONFLICT (fixture_id) DO NOTHING;
    SELECT case_id INTO review FROM football.product_result_review_cases
     WHERE fixture_id = fixture_key FOR UPDATE;
    IF EXISTS (SELECT 1 FROM football.product_result_review_revisions
               WHERE case_id = review AND origin = 'REGISTERED'
                 AND evidence_sha256 = document_sha) THEN
        RETURN NULL;
    END IF;
    INSERT INTO football.product_result_review_revisions
        (case_id, origin, evidence, evidence_sha256, submitted_by)
    VALUES (review, 'REGISTERED', evidence, document_sha, submitter)
    RETURNING revision_id INTO added;
    RETURN added;
END;
$$;
-- +goose StatementEnd

-- Hash of the complete evidence after this revision: the latest detected facts
-- plus every registered document. Display-only provenance is excluded. Revisions
-- are append-only, so the value is fixed before insert.
-- +goose StatementBegin
CREATE FUNCTION football.stamp_result_review_case_sha() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.case_sha256 := football.result_review_sha256(jsonb_build_object(
        'detected', CASE WHEN NEW.origin = 'DETECTED' THEN NEW.evidence_sha256
                         ELSE football.latest_result_review_detection(NEW.case_id) END,
        'registered', (
            SELECT coalesce(jsonb_agg(sha ORDER BY sha), '[]'::jsonb) FROM (
                SELECT evidence_sha256 AS sha FROM football.product_result_review_revisions
                WHERE case_id = NEW.case_id AND origin = 'REGISTERED'
                UNION ALL SELECT NEW.evidence_sha256 WHERE NEW.origin = 'REGISTERED') shas)));
    NEW.recorded_at := clock_timestamp();
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stamp_result_review_case_sha
    BEFORE INSERT ON football.product_result_review_revisions
    FOR EACH ROW EXECUTE FUNCTION football.stamp_result_review_case_sha();

-- Current state of each case, derived from its latest revision and the latest
-- owner decision. A decision applies only to the evidence hash it reviewed.
CREATE VIEW football.product_result_review_status AS
WITH latest AS (
    SELECT DISTINCT ON (case_id) case_id, revision_id, case_sha256, recorded_at
    FROM football.product_result_review_revisions
    ORDER BY case_id, recorded_at DESC, revision_id DESC
), detected AS (
    SELECT DISTINCT ON (case_id) case_id, evidence
    FROM football.product_result_review_revisions WHERE origin = 'DETECTED'
    ORDER BY case_id, recorded_at DESC, revision_id DESC
), decision AS (
    SELECT DISTINCT ON (case_key) case_key, event_id, action, actor, recorded_at,
           detail->'result'->>'case_sha256' AS case_sha256,
           detail->'result'->'approved' AS approved
    FROM football.resolution_review_events WHERE case_key LIKE 'result\_review:%'
    ORDER BY case_key, recorded_at DESC, event_id DESC
)
SELECT c.case_id, c.fixture_id, 'result_review:' || c.fixture_id AS case_key, c.opened_at,
       latest.revision_id, latest.case_sha256, latest.recorded_at AS revised_at,
       d.event_id AS decision_event_id, d.action AS decision_action, d.actor AS decision_actor,
       d.recorded_at AS decided_at, d.approved,
       d.action IS NOT NULL AND d.case_sha256 IS DISTINCT FROM latest.case_sha256 AS reopened,
       status.status,
       status.status IN ('NEEDS_ADMIN_REVIEW', 'EVIDENCE_REQUESTED', 'DEFERRED', 'HELD') AS open,
       status.status IN ('NEEDS_ADMIN_REVIEW', 'EVIDENCE_REQUESTED', 'DEFERRED', 'HELD')
       OR (status.status = 'RESOLVED_VERIFIED'
           AND ((d.approved->>'home')::int, (d.approved->>'away')::int)
               IS DISTINCT FROM (f.home_score::int, f.away_score::int))
           AS holds_automatic_correction
FROM football.product_result_review_cases c
JOIN latest USING (case_id)
LEFT JOIN detected USING (case_id)
LEFT JOIN decision d ON d.case_key = 'result_review:' || c.fixture_id
LEFT JOIN football.product_fixtures f ON f.fixture_id = c.fixture_id
CROSS JOIN LATERAL (SELECT CASE
    WHEN d.case_sha256 = latest.case_sha256 THEN CASE d.action
        WHEN 'APPROVE' THEN 'RESOLVED_VERIFIED'
        WHEN 'REJECT' THEN 'EVIDENCE_REJECTED'
        WHEN 'DEFER' THEN 'DEFERRED'
        WHEN 'REQUEST_EVIDENCE' THEN 'EVIDENCE_REQUESTED'
        ELSE 'HELD' END
    -- Provider contradictions cleared and nothing new was registered since the
    -- last decision: the case closes without a decision.
    WHEN jsonb_array_length(coalesce(detected.evidence->'conflicts', '[]'::jsonb)) = 0
         AND NOT EXISTS (
             SELECT 1 FROM football.product_result_review_revisions r
             WHERE r.case_id = c.case_id AND r.origin = 'REGISTERED'
               AND r.recorded_at > coalesce(d.recorded_at, '-infinity'::timestamptz))
        THEN 'NO_LONGER_CONFLICTING'
    ELSE 'NEEDS_ADMIN_REVIEW' END AS status) status;

-- +goose StatementBegin
CREATE FUNCTION football.detect_result_review() RETURNS trigger LANGUAGE plpgsql AS $$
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
CREATE TRIGGER detect_result_review_observation
    AFTER INSERT ON football.product_provider_fixture_observations
    FOR EACH ROW WHEN (NEW.canonical_fixture_id IS NOT NULL
                       AND NEW.canonical_status IN ('FINISHED', 'AWARDED', 'ABANDONED', 'CANCELLED'))
    EXECUTE FUNCTION football.detect_result_review();
CREATE TRIGGER detect_result_review_fixture
    AFTER UPDATE OF status, home_score, away_score, result_score_basis ON football.product_fixtures
    FOR EACH ROW WHEN ((OLD.status, OLD.home_score, OLD.away_score, OLD.result_score_basis)
                       IS DISTINCT FROM (NEW.status, NEW.home_score, NEW.away_score, NEW.result_score_basis))
    EXECUTE FUNCTION football.detect_result_review();

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.product_result_review_cases) THEN
        RAISE EXCEPTION 'result review cases are retained evidence; roll forward';
    END IF;
END $$;
-- +goose StatementEnd
DROP TRIGGER detect_result_review_fixture ON football.product_fixtures;
DROP TRIGGER detect_result_review_observation ON football.product_provider_fixture_observations;
DROP FUNCTION football.detect_result_review();
DROP VIEW football.product_result_review_status;
DROP TABLE football.product_result_review_revisions;
DROP TABLE football.product_result_review_cases;
DROP FUNCTION football.stamp_result_review_case_sha();
DROP FUNCTION football.register_result_review_evidence(uuid, jsonb, text);
DROP FUNCTION football.refresh_result_review(uuid);
DROP FUNCTION football.latest_result_review_detection(uuid);
DROP FUNCTION football.result_review_conflicts(uuid);
DROP FUNCTION football.result_review_sha256(jsonb);
