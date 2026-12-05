-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds the append-only football.owner_confirmations table, provider_decision_digest() and the SECURITY DEFINER writer record_owner_confirmation() (docs/architecture/provider-integrity-center.md, Owner confirmations, PR 9), and revokes the worker runtime's EXECUTE on that writer in a DO block. No existing table, trigger, function or row changes; previous builds never read or write these objects."}
-- +goose Up
-- One row per owner confirmation of an exact change: a deletion manifest
-- (subject_sha256 is its manifest_sha256) or a reinstatement decision
-- (subject_sha256 is provider_decision_digest(decision), bound to the provider's
-- control_seq the owner saw). Later PRs make the ledger trigger and the disposition
-- validator require an unused confirmation; this PR only records them.
CREATE TABLE football.owner_confirmations (
    confirmation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subject_kind text NOT NULL CHECK (subject_kind IN ('DELETION_MANIFEST', 'REINSTATEMENT')),
    subject_sha256 text NOT NULL CHECK (subject_sha256 ~ '^[0-9a-f]{64}$'),
    provider_code text REFERENCES football.providers (code),
    control_seq bigint CHECK (control_seq >= 0),
    shown jsonb NOT NULL CHECK (jsonb_typeof(shown) = 'object'),
    session_expires_at timestamptz NOT NULL,
    confirmed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (confirmed_at < session_expires_at),
    CHECK ((subject_kind = 'REINSTATEMENT') = (provider_code IS NOT NULL AND control_seq IS NOT NULL))
);
CREATE INDEX owner_confirmations_subject_idx
    ON football.owner_confirmations (subject_kind, subject_sha256);

CREATE TRIGGER owner_confirmations_append_only BEFORE UPDATE OR DELETE
    ON football.owner_confirmations FOR EACH ROW
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER owner_confirmations_no_truncate BEFORE TRUNCATE
    ON football.owner_confirmations FOR EACH STATEMENT
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();

-- +goose StatementBegin
-- The digest a reinstatement confirmation binds: the decision as passed to
-- record_provider_decision(), without the owner_confirmation_id that cites it.
-- jsonb text is canonical (sorted keys, normalized spacing), so equal decisions
-- have equal digests however the caller formatted them.
CREATE FUNCTION football.provider_decision_digest(decision jsonb) RETURNS text
LANGUAGE sql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
    SELECT encode(sha256(convert_to((decision - 'owner_confirmation_id')::text, 'UTF8')), 'hex')
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- The only writer. The API calls it for POST /v1/admin/owner-confirmations with an
-- owner session from the Admin origin; the bearer credential is refused there.
-- p_subject is {"manifest_sha256": ...} for a deletion manifest, or the reinstatement
-- decision itself, whose digest and control_seq are derived here, not trusted.
CREATE FUNCTION football.record_owner_confirmation(
    p_subject_kind text, p_subject jsonb, p_shown jsonb, p_session_expires_at timestamptz
) RETURNS TABLE (confirmation_id uuid, subject_sha256 text, control_seq bigint, confirmed_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_now timestamptz := clock_timestamp();
    v_sha text;
    v_provider text;
    v_seq bigint;
    v_current bigint;
BEGIN
    IF p_session_expires_at IS NULL OR p_session_expires_at <= v_now
       OR p_session_expires_at > v_now + interval '15 minutes 5 seconds' THEN
        RAISE EXCEPTION 'an owner confirmation needs a current owner session' USING ERRCODE = 'MFP03';
    END IF;
    IF p_shown IS NULL OR jsonb_typeof(p_shown) <> 'object' THEN
        RAISE EXCEPTION 'an owner confirmation records what the owner was shown' USING ERRCODE = '22023';
    END IF;
    IF p_subject_kind = 'DELETION_MANIFEST' THEN
        v_sha := p_subject->>'manifest_sha256';
        IF v_sha IS NULL OR v_sha !~ '^[0-9a-f]{64}$' THEN
            RAISE EXCEPTION 'a deletion manifest confirmation needs its manifest_sha256' USING ERRCODE = '22023';
        END IF;
        IF NOT (p_shown ? 'tables' AND p_shown ? 'backup_id' AND p_shown ? 'rehearsal') THEN
            RAISE EXCEPTION 'a deletion manifest confirmation shows its tables, backup_id and rehearsal'
                USING ERRCODE = '22023';
        END IF;
    ELSIF p_subject_kind = 'REINSTATEMENT' THEN
        IF p_subject IS NULL OR jsonb_typeof(p_subject) <> 'object' OR p_subject ? 'owner_confirmation_id' THEN
            RAISE EXCEPTION 'a reinstatement confirmation names the decision it confirms' USING ERRCODE = '22023';
        END IF;
        IF NOT p_shown ? 'checklist' THEN
            RAISE EXCEPTION 'a reinstatement confirmation shows its checklist' USING ERRCODE = '22023';
        END IF;
        v_provider := p_subject->>'provider_code';
        IF (p_subject->>'expected_control_seq') !~ '^[0-9]{1,18}$' THEN
            RAISE EXCEPTION 'a reinstatement decision carries expected_control_seq' USING ERRCODE = '22023';
        END IF;
        v_seq := (p_subject->>'expected_control_seq')::bigint;
        SELECT p.control_seq INTO v_current FROM football.providers p WHERE p.code = v_provider FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'unknown provider %', v_provider USING ERRCODE = 'foreign_key_violation';
        END IF;
        IF v_current <> v_seq THEN
            RAISE EXCEPTION 'stale reinstatement for %: confirmed control_seq %, current %', v_provider, v_seq, v_current
                USING ERRCODE = 'MFP09', HINT = 'Read the current decisions and confirm again.';
        END IF;
        v_sha := football.provider_decision_digest(p_subject);
        p_shown := p_shown || jsonb_build_object('decision', p_subject);
    ELSE
        RAISE EXCEPTION 'unknown owner confirmation subject %', p_subject_kind USING ERRCODE = '22023';
    END IF;
    RETURN QUERY
    INSERT INTO football.owner_confirmations AS c
        (subject_kind, subject_sha256, provider_code, control_seq, shown, session_expires_at, confirmed_at)
    VALUES (p_subject_kind, v_sha, v_provider, v_seq, p_shown, p_session_expires_at, v_now)
    RETURNING c.confirmation_id, c.subject_sha256, c.control_seq, c.confirmed_at;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.record_owner_confirmation(text, jsonb, jsonb, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION football.provider_decision_digest(jsonb) TO PUBLIC;

-- +goose StatementBegin
-- Only the API runtime may confirm. Default privileges grant new functions to both
-- runtimes; scripts/v3_roles.py revokes the worker's grant when it re-derives them.
DO $$
DECLARE
    v_role text;
BEGIN
    FOR v_role IN SELECT rolname FROM pg_roles WHERE rolname LIKE '%matchforge\_worker' LOOP
        EXECUTE format('REVOKE EXECUTE ON FUNCTION football.record_owner_confirmation(text, jsonb, jsonb, timestamptz) FROM %I', v_role);
    END LOOP;
END;
$$;
-- +goose StatementEnd

-- +goose Down
DROP FUNCTION football.record_owner_confirmation(text, jsonb, jsonb, timestamptz);
DROP FUNCTION football.provider_decision_digest(jsonb);
DROP TABLE football.owner_confirmations;
