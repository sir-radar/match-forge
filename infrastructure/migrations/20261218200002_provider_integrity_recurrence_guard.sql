-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds append-only provider_integrity_recurrence_fingerprints table and guard_recurrence_history_write() trigger on product_team_match_history to refuse writes matching remediated corruption fingerprints (SQLSTATE MFP12). No existing row is modified and no fingerprint is active until registered."}
-- +goose Up

-- Provider Integrity Center, section 3 Recurrence (docs/architecture/provider-integrity-center.md, PR 14).
CREATE TABLE football.provider_integrity_recurrence_fingerprints (
    fingerprint_id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL REFERENCES football.providers (code),
    fingerprint football.sha256_hex NOT NULL,
    incident_id uuid NOT NULL REFERENCES football.provider_integrity_incidents (incident_id),
    finding_id uuid REFERENCES football.provider_integrity_findings (finding_id),
    root_cause_key text NOT NULL CHECK (root_cause_key ~ '^[A-Z][A-Z0-9_]{0,127}$'),
    field text,
    blocked_value jsonb,
    natural_key jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(natural_key) = 'object'),
    active boolean NOT NULL DEFAULT true,
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    deactivated_at timestamptz,
    deactivated_reason text,
    CHECK (
        (active AND deactivated_at IS NULL AND deactivated_reason IS NULL)
        OR (NOT active AND deactivated_at IS NOT NULL AND length(btrim(deactivated_reason)) > 0)
    )
);

CREATE UNIQUE INDEX provider_integrity_recurrence_active
    ON football.provider_integrity_recurrence_fingerprints (provider_code, fingerprint)
    WHERE active;

CREATE INDEX provider_integrity_recurrence_lookup
    ON football.provider_integrity_recurrence_fingerprints (
        provider_code,
        active,
        (natural_key->>'day'),
        (natural_key->>'home_team_id'),
        (natural_key->>'away_team_id')
    )
    WHERE active;

-- +goose StatementBegin
CREATE FUNCTION football.guard_provider_integrity_recurrence_fingerprint() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR NOT OLD.active THEN
        RAISE EXCEPTION 'provider integrity recurrence fingerprints are append-only'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    IF (NEW.fingerprint_id, NEW.provider_code, NEW.fingerprint, NEW.incident_id,
        NEW.finding_id, NEW.root_cause_key, NEW.field, NEW.blocked_value,
        NEW.natural_key, NEW.registered_at)
       IS DISTINCT FROM
       (OLD.fingerprint_id, OLD.provider_code, OLD.fingerprint, OLD.incident_id,
        OLD.finding_id, OLD.root_cause_key, OLD.field, OLD.blocked_value,
        OLD.natural_key, OLD.registered_at) THEN
        RAISE EXCEPTION 'provider integrity recurrence fingerprint identity is immutable'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    IF NEW.active THEN
        RAISE EXCEPTION 'only deactivation (active -> false) is allowed on recurrence fingerprints'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER provider_integrity_recurrence_fingerprints_guard BEFORE UPDATE OR DELETE
    ON football.provider_integrity_recurrence_fingerprints FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_integrity_recurrence_fingerprint();
CREATE TRIGGER provider_integrity_recurrence_fingerprints_no_truncate BEFORE TRUNCATE
    ON football.provider_integrity_recurrence_fingerprints FOR EACH STATEMENT
    EXECUTE FUNCTION football.guard_multi_model_immutable();

-- Refuse product_team_match_history writes matching an active remediated recurrence fingerprint.
-- +goose StatementBegin
CREATE FUNCTION football.guard_recurrence_history_write() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_fp text := NULLIF(current_setting('matchforge.recurrence_fingerprint', true), '');
    v_day text := CASE WHEN NEW.kickoff_at IS NOT NULL
                       THEN to_char(NEW.kickoff_at AT TIME ZONE 'UTC', 'YYYY-MM-DD')
                       ELSE NULL END;
    v_match uuid;
BEGIN
    SELECT r.fingerprint_id INTO v_match
    FROM football.provider_integrity_recurrence_fingerprints r
    WHERE r.provider_code = NEW.source_provider_code
      AND r.active
      AND (
          (v_fp IS NOT NULL AND r.fingerprint = v_fp)
          OR (
              v_day IS NOT NULL
              AND r.field = 'score'
              AND r.natural_key->>'day' = v_day
              AND r.natural_key->>'home_team_id' = NEW.home_team_id::text
              AND r.natural_key->>'away_team_id' = NEW.away_team_id::text
              AND r.blocked_value = jsonb_build_array(NEW.home_goals, NEW.away_goals)
          )
      )
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'recurrence of remediated provider corruption for % (fingerprint %)',
            NEW.source_provider_code, v_match
            USING ERRCODE = 'MFP12';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER product_team_match_history_recurrence_guard
    BEFORE INSERT OR UPDATE OF home_goals, away_goals, kickoff_at
    ON football.product_team_match_history FOR EACH ROW
    EXECUTE FUNCTION football.guard_recurrence_history_write();

-- +goose Down
DROP TRIGGER IF EXISTS product_team_match_history_recurrence_guard ON football.product_team_match_history;
DROP FUNCTION IF EXISTS football.guard_recurrence_history_write();
DROP TRIGGER IF EXISTS provider_integrity_recurrence_fingerprints_no_truncate ON football.provider_integrity_recurrence_fingerprints;
DROP TRIGGER IF EXISTS provider_integrity_recurrence_fingerprints_guard ON football.provider_integrity_recurrence_fingerprints;
DROP FUNCTION IF EXISTS football.guard_provider_integrity_recurrence_fingerprint();
DROP TABLE IF EXISTS football.provider_integrity_recurrence_fingerprints;
