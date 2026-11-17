-- +goose Up
-- Re-queue settlement only when a fixture column settlement reads actually changed.
--
-- Measured on the operating database (2026-11-17, read-only): 28 open Premier
-- League contextual predictions held refresh generations of 9,677-16,573, and the
-- queue's generation total grew by 1,044 in 23 minutes (about 2,700 refreshes an
-- hour) while none of their fixtures, observations, captures, context matches,
-- result conflicts or history decisions changed. Seven of the 28 are REVIEW-basis
-- associations, which expand_external_context_pending_days never queues.
--
-- The cause is this trigger. An UPDATE OF trigger fires whenever a listed column
-- is assigned, even to the same value. API-Football's fixture upsert assigns every
-- column under `updated_at <= EXCLUDED.updated_at`, so replaying a snapshot rewrites
-- an unchanged row and re-queued every prediction on that fixture. The WHEN clause
-- keeps every real change (including updated_at, the outcome's known time) and
-- drops identical rewrites.

DROP TRIGGER enqueue_external_fixture_change ON football.product_fixtures;
CREATE TRIGGER enqueue_external_fixture_change
    AFTER UPDATE OF status,home_score,away_score,result_score_basis,identity_status,kickoff_at,updated_at
    ON football.product_fixtures FOR EACH ROW
    WHEN ((OLD.status,OLD.home_score,OLD.away_score,OLD.result_score_basis,
           OLD.identity_status,OLD.kickoff_at,OLD.updated_at)
          IS DISTINCT FROM
          (NEW.status,NEW.home_score,NEW.away_score,NEW.result_score_basis,
           NEW.identity_status,NEW.kickoff_at,NEW.updated_at))
    EXECUTE FUNCTION football.enqueue_external_fixture_change();

-- +goose Down
DROP TRIGGER enqueue_external_fixture_change ON football.product_fixtures;
CREATE TRIGGER enqueue_external_fixture_change
    AFTER UPDATE OF status,home_score,away_score,result_score_basis,identity_status,kickoff_at,updated_at
    ON football.product_fixtures FOR EACH ROW EXECUTE FUNCTION football.enqueue_external_fixture_change();
