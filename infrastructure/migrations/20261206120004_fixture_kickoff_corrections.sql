-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds football.fixture_kickoff_corrections, the ledger of kickoffs corrected or left unresolved by a governed cross-kickoff duplicate decision, and a partial index on inactive resolutions by member (about 26k rows on production) so reversed duplicate decisions are found without scanning every resolution. No existing view, function or row changes; the previous build never reads or writes the ledger."}
-- +goose Up

-- One row per kickoff a governed duplicate decision corrected (APPLIED) or could not
-- settle (UNRESOLVED) on its surviving fixture. prior_kickoff_at keeps the kickoff the
-- survivor showed before; rejected_kickoffs are the kickoffs the evidence ruled out, so
-- a provider re-reporting one of them cannot move the survivor back. Rows are never
-- deleted; reversing the decision stamps reversed_at and restores prior_kickoff_at.
CREATE TABLE football.fixture_kickoff_corrections (
    correction_id uuid PRIMARY KEY DEFAULT uuidv7(),
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures (fixture_id),
    request_id uuid NOT NULL,
    resolution_version text NOT NULL CHECK (resolution_version <> ''),
    status text NOT NULL CHECK (status IN ('APPLIED', 'UNRESOLVED')),
    prior_kickoff_at timestamptz NOT NULL,
    kickoff_at timestamptz,
    rejected_kickoffs timestamptz[] NOT NULL DEFAULT '{}',
    authority text NOT NULL CHECK (authority <> ''),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    actor text NOT NULL CHECK (length(actor) BETWEEN 1 AND 128),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reversed_at timestamptz,
    reversal_request_id uuid,
    CHECK ((status = 'APPLIED') = (kickoff_at IS NOT NULL)),
    CHECK ((reversed_at IS NULL) = (reversal_request_id IS NULL)),
    UNIQUE (request_id, fixture_id)
);
CREATE INDEX fixture_kickoff_corrections_active
    ON football.fixture_kickoff_corrections (fixture_id) WHERE reversed_at IS NULL;

-- Reversed duplicate decisions are looked up by member on every reconciliation pass.
CREATE INDEX fixture_identity_inactive_member_idx
    ON football.fixture_identity_resolutions (member_fixture_id) WHERE NOT active;

-- Only the reversal stamp may change; everything else is evidence.
-- +goose StatementBegin
CREATE FUNCTION football.fixture_kickoff_corrections_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'fixture_kickoff_corrections is append-only';
    END IF;
    IF OLD.reversed_at IS NOT NULL
       OR (to_jsonb(NEW) - 'reversed_at' - 'reversal_request_id')
          IS DISTINCT FROM (to_jsonb(OLD) - 'reversed_at' - 'reversal_request_id') THEN
        RAISE EXCEPTION 'a kickoff correction can only be reversed once';
    END IF;
    RETURN NEW;
END $$;
-- +goose StatementEnd
CREATE TRIGGER fixture_kickoff_corrections_append_only
    BEFORE UPDATE OR DELETE ON football.fixture_kickoff_corrections
    FOR EACH ROW EXECUTE FUNCTION football.fixture_kickoff_corrections_guard();

-- +goose Down
DROP INDEX football.fixture_identity_inactive_member_idx;
DROP TABLE football.fixture_kickoff_corrections;
DROP FUNCTION football.fixture_kickoff_corrections_guard();
