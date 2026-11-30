-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds football.competition_identity_redirects, an append-only ledger of duplicate competition IDs and the verified competition each one is a copy of (V3 R08_ID, COMP-01, RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1), with owner-defined routines to record and reverse a redirect and the read-only helper product_competition_root. Team identity gates compare competitions by root, so one match stored under a superseded provisional competition and its verified successor is one match, not a same-day conflict. No existing row changes; the previous build never reads the ledger."}
-- +goose Up

-- A competition stored under several IDs (superseded FotMob group-id editions,
-- season-named history copies) records each copy's root once, with the rule and
-- evidence that proved it. Only one level: a root is never itself redirected.
CREATE TABLE football.competition_identity_redirects (
    redirect_id uuid PRIMARY KEY DEFAULT uuidv7(),
    competition_id uuid NOT NULL REFERENCES football.competitions (id),
    root_competition_id uuid NOT NULL REFERENCES football.competitions (id),
    rule text NOT NULL CHECK (rule IN ('crosswalk_successor_v1',
                                       'schedule_corroborated_competition_v1')),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    evidence_sha256 football.sha256_hex NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reversed_at timestamptz,
    reversal_reason text CHECK (reversal_reason <> ''),
    CHECK (competition_id <> root_competition_id),
    CHECK ((reversed_at IS NULL) = (reversal_reason IS NULL))
);

CREATE UNIQUE INDEX competition_identity_redirects_active
    ON football.competition_identity_redirects (competition_id) WHERE reversed_at IS NULL;
CREATE INDEX competition_identity_redirects_root
    ON football.competition_identity_redirects (root_competition_id) WHERE reversed_at IS NULL;

-- +goose StatementBegin
-- No SET clause, so the planner can inline it into the team identity queries.
CREATE FUNCTION football.product_competition_root(competition uuid) RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT coalesce(
        (SELECT r.root_competition_id FROM football.competition_identity_redirects r
         WHERE r.competition_id = competition AND r.reversed_at IS NULL),
        competition)
$$;

-- Rows are never deleted; a redirect changes only once, when it is reversed.
CREATE FUNCTION football.guard_competition_identity_redirect() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, football AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'competition identity redirects are append-only';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF OLD.reversed_at IS NOT NULL OR NEW.reversed_at IS NULL
           OR (NEW.competition_id, NEW.root_competition_id, NEW.rule, NEW.evidence_sha256,
               NEW.decided_at)
              IS DISTINCT FROM
              (OLD.competition_id, OLD.root_competition_id, OLD.rule, OLD.evidence_sha256,
               OLD.decided_at) THEN
            RAISE EXCEPTION 'a competition redirect changes only by its reversal';
        END IF;
        RETURN NEW;
    END IF;
    -- One identity decision at a time, under the shared identity fence.
    PERFORM football.acquire_transaction_lock(20, 'product-identity-admission', false, true);
    IF EXISTS (SELECT 1 FROM football.competition_identity_redirects r
               WHERE r.reversed_at IS NULL
                 AND (r.competition_id = NEW.root_competition_id
                      OR r.root_competition_id = NEW.competition_id)) THEN
        RAISE EXCEPTION 'competition redirects are one level: no chains';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM football.product_competitions c
                   WHERE c.competition_id = NEW.root_competition_id
                     AND c.metadata_status = 'VERIFIED') THEN
        RAISE EXCEPTION 'a competition redirect root must be a verified product competition';
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION football.record_competition_redirect(
    competition uuid, root uuid, redirect_rule text, redirect_evidence jsonb,
    redirect_sha256 text
) RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    INSERT INTO football.competition_identity_redirects (
        competition_id, root_competition_id, rule, evidence, evidence_sha256)
    VALUES (competition, root, redirect_rule, redirect_evidence, redirect_sha256)
    RETURNING redirect_id
$$;

CREATE FUNCTION football.reverse_competition_redirect(redirect uuid, reason text) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    UPDATE football.competition_identity_redirects
    SET reversed_at = clock_timestamp(), reversal_reason = reason
    WHERE redirect_id = redirect AND reversed_at IS NULL
    RETURNING true
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.record_competition_redirect(uuid, uuid, text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.reverse_competition_redirect(uuid, text) FROM PUBLIC;

CREATE TRIGGER guard_competition_identity_redirect
    BEFORE INSERT OR UPDATE OR DELETE ON football.competition_identity_redirects
    FOR EACH ROW EXECUTE FUNCTION football.guard_competition_identity_redirect();
CREATE TRIGGER guard_competition_identity_redirect_truncate
    BEFORE TRUNCATE ON football.competition_identity_redirects
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_competition_identity_redirect();

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.competition_identity_redirects) THEN
        RAISE EXCEPTION 'competition redirects are recorded; roll forward';
    END IF;
END $$;
-- +goose StatementEnd
DROP TRIGGER guard_competition_identity_redirect_truncate ON football.competition_identity_redirects;
DROP TRIGGER guard_competition_identity_redirect ON football.competition_identity_redirects;
DROP FUNCTION football.reverse_competition_redirect(uuid, text);
DROP FUNCTION football.record_competition_redirect(uuid, uuid, text, jsonb, text);
DROP FUNCTION football.guard_competition_identity_redirect();
DROP FUNCTION football.product_competition_root(uuid);
DROP TABLE football.competition_identity_redirects;
