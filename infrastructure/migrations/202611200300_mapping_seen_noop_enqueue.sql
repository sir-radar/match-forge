-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Trigger DDL only: adds WHEN guards to four provider-mapping re-queue triggers and splits their INSERT events into twins; no rows change. Declared DATA_MUTATION because the trigger event keywords match the release SQL inspector."}
-- +goose Up
-- Re-queue external predictions only when a provider match mapping actually changed.
--
-- Every provider observation of an already-mapped match updates the mapping's
-- last_seen_at (operational identity, canonical ingestion, rivalry linking). These
-- four AFTER UPDATE triggers had no change check, so each sighting re-queued every
-- external prediction keyed to that provider match, its reviewed bindings and any
-- R2Bet prediction pointing at it. None of them reads last_seen_at or first_seen_at,
-- the only columns a sighting changes.
--
-- PostgreSQL forbids OLD in the WHEN clause of an INSERT trigger, so each trigger
-- becomes UPDATE-only with a WHEN guard, and an `_insert` twin keeps INSERT. The
-- twins sort in the same relative order as before, so trigger and lock order on
-- INSERT are unchanged. DELETE stays on the fixture-evidence trigger.

CREATE OR REPLACE TRIGGER enqueue_external_fixture_evidence_mapping
    AFTER UPDATE ON football.match_provider_mappings FOR EACH ROW
    WHEN ((OLD.match_id,OLD.provider_id,OLD.provider_match_id,OLD.valid_from,OLD.valid_to,
           OLD.mapping_method,OLD.mapping_confidence,OLD.source_snapshot_id)
          IS DISTINCT FROM
          (NEW.match_id,NEW.provider_id,NEW.provider_match_id,NEW.valid_from,NEW.valid_to,
           NEW.mapping_method,NEW.mapping_confidence,NEW.source_snapshot_id))
    EXECUTE FUNCTION football.enqueue_external_fixture_evidence_mapping();
CREATE TRIGGER enqueue_external_fixture_evidence_mapping_insert
    AFTER INSERT OR DELETE ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_external_fixture_evidence_mapping();

CREATE OR REPLACE TRIGGER enqueue_external_mapping_change
    AFTER UPDATE ON football.match_provider_mappings FOR EACH ROW
    WHEN ((OLD.match_id,OLD.provider_id,OLD.provider_match_id,OLD.valid_from,OLD.valid_to,
           OLD.mapping_method,OLD.mapping_confidence,OLD.source_snapshot_id)
          IS DISTINCT FROM
          (NEW.match_id,NEW.provider_id,NEW.provider_match_id,NEW.valid_from,NEW.valid_to,
           NEW.mapping_method,NEW.mapping_confidence,NEW.source_snapshot_id))
    EXECUTE FUNCTION football.enqueue_external_mapping_change();
CREATE TRIGGER enqueue_external_mapping_change_insert
    AFTER INSERT ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_external_mapping_change();

CREATE OR REPLACE TRIGGER enqueue_external_r2bet_mapping
    AFTER UPDATE ON football.match_provider_mappings FOR EACH ROW
    WHEN ((OLD.match_id,OLD.provider_id,OLD.provider_match_id,OLD.valid_from,OLD.valid_to,
           OLD.mapping_method,OLD.mapping_confidence,OLD.source_snapshot_id)
          IS DISTINCT FROM
          (NEW.match_id,NEW.provider_id,NEW.provider_match_id,NEW.valid_from,NEW.valid_to,
           NEW.mapping_method,NEW.mapping_confidence,NEW.source_snapshot_id))
    EXECUTE FUNCTION football.enqueue_external_r2bet_mapping();
CREATE TRIGGER enqueue_external_r2bet_mapping_insert
    AFTER INSERT ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_external_r2bet_mapping();

CREATE OR REPLACE TRIGGER enqueue_reviewed_external_mapping_change
    AFTER UPDATE ON football.match_provider_mappings FOR EACH ROW
    WHEN ((OLD.match_id,OLD.provider_id,OLD.provider_match_id,OLD.valid_from,OLD.valid_to,
           OLD.mapping_method,OLD.mapping_confidence,OLD.source_snapshot_id)
          IS DISTINCT FROM
          (NEW.match_id,NEW.provider_id,NEW.provider_match_id,NEW.valid_from,NEW.valid_to,
           NEW.mapping_method,NEW.mapping_confidence,NEW.source_snapshot_id))
    EXECUTE FUNCTION football.enqueue_reviewed_external_mapping_change();

-- +goose Down
DROP TRIGGER enqueue_external_fixture_evidence_mapping_insert ON football.match_provider_mappings;
DROP TRIGGER enqueue_external_mapping_change_insert ON football.match_provider_mappings;
DROP TRIGGER enqueue_external_r2bet_mapping_insert ON football.match_provider_mappings;
CREATE OR REPLACE TRIGGER enqueue_external_fixture_evidence_mapping
    AFTER INSERT OR DELETE OR UPDATE ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_external_fixture_evidence_mapping();
CREATE OR REPLACE TRIGGER enqueue_external_mapping_change
    AFTER INSERT OR UPDATE ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_external_mapping_change();
CREATE OR REPLACE TRIGGER enqueue_external_r2bet_mapping
    AFTER INSERT OR UPDATE ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_external_r2bet_mapping();
CREATE OR REPLACE TRIGGER enqueue_reviewed_external_mapping_change
    AFTER UPDATE ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_reviewed_external_mapping_change();
