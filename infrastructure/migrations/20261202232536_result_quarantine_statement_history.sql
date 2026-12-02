-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Re-decides history once per quarantine INSERT or UPDATE statement instead of once per row. The per-row trigger re-ran record_product_history_decisions and its dependent-work triggers for every quarantined fixture, about 0.2 s each against 5,300 upcoming fixtures, so the 500-row OPERATOR_HOLD batches of openfootball-model-input-holds exceeded the worker statement timeout (57014, 2 December 2026). The statement trigger calls the same function with every changed fixture that has history, under the same admission fence, so each fixture receives the same decision. The previous build inserts and releases quarantines with the same statements, which still pass. No row changes."}
-- +goose Up
-- +goose StatementBegin
CREATE FUNCTION football.record_result_quarantine_changes() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    fixture_keys uuid[];
BEGIN
    SELECT array_agg(DISTINCT changed.fixture_id ORDER BY changed.fixture_id) INTO fixture_keys
    FROM changed_quarantines changed
    WHERE EXISTS (SELECT 1 FROM football.product_team_match_history history
                  WHERE history.fixture_id = changed.fixture_id);
    IF fixture_keys IS NOT NULL THEN
        PERFORM football.acquire_transaction_lock(20, 'product-identity-admission');
        PERFORM football.record_product_history_decisions(fixture_keys);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
-- A transition table needs one trigger per event.
DROP TRIGGER record_result_quarantine_change ON football.product_result_quarantines;
CREATE TRIGGER record_result_quarantine_inserts
    AFTER INSERT ON football.product_result_quarantines
    REFERENCING NEW TABLE AS changed_quarantines
    FOR EACH STATEMENT EXECUTE FUNCTION football.record_result_quarantine_changes();
CREATE TRIGGER record_result_quarantine_updates
    AFTER UPDATE ON football.product_result_quarantines
    REFERENCING NEW TABLE AS changed_quarantines
    FOR EACH STATEMENT EXECUTE FUNCTION football.record_result_quarantine_changes();
DROP FUNCTION football.record_result_quarantine_change();

-- +goose Down
-- +goose StatementBegin
CREATE FUNCTION football.record_result_quarantine_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM football.product_team_match_history WHERE fixture_id = NEW.fixture_id) THEN
        PERFORM football.acquire_transaction_lock(20, 'product-identity-admission');
        PERFORM football.record_product_history_decision(NEW.fixture_id);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
DROP TRIGGER record_result_quarantine_updates ON football.product_result_quarantines;
DROP TRIGGER record_result_quarantine_inserts ON football.product_result_quarantines;
CREATE TRIGGER record_result_quarantine_change
    AFTER INSERT OR UPDATE ON football.product_result_quarantines
    FOR EACH ROW EXECUTE FUNCTION football.record_result_quarantine_change();
DROP FUNCTION football.record_result_quarantine_changes();
