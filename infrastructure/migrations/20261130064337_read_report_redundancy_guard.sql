-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "A BEFORE INSERT trigger skips a read report whose source fingerprint and record equal the newest report of its kind, scope and horizon; the previous build's writer then finds no row under its input hash and records a retryable failure, while readers keep serving the identical existing row. The read-report and work-item delete guards admit only the bounded retirement routine, which this migration does not run; the scheduled report worker calls it after deployment. work_metrics adds rolled-up counters with the same columns and values. The migration inserts the evidence-cited retention holds and the retirement cursor row and adds three indexes for foreign-key checks; it deletes nothing."}
-- +goose Up

-- Re-projecting an unchanged source under a new code commit produced a byte-identical
-- report with a new input hash (code_commit_sha is part of the input). Readers take the
-- newest row per kind, scope and horizon (and per source fingerprint), so the copy is
-- never served: it only grew the table and its READ_MODEL_PROJECTION work item.
-- The kept row's input still records the code commit that produced those bytes.

-- +goose StatementBegin
CREATE FUNCTION football.read_report_unchanged(
    kind text,scope uuid,report_horizon text,fingerprint text,record text
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce((
        SELECT r.source_fingerprint=fingerprint AND r.record_sha256=record
        FROM football.product_read_reports r
        WHERE r.report_kind=kind AND r.scope_id=scope AND r.horizon=report_horizon
        ORDER BY r.source_observed_at DESC,r.registered_at DESC,r.input_sha256
        LIMIT 1),false)
$$;
-- +goose StatementEnd

-- Every writer is covered: an unchanged report is not stored and emits no event.
-- +goose StatementBegin
CREATE FUNCTION football.skip_unchanged_read_report() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF football.read_report_unchanged(NEW.report_kind,NEW.scope_id,NEW.horizon,
        NEW.source_fingerprint,NEW.record_sha256) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER skip_unchanged_read_report BEFORE INSERT ON football.product_read_reports
    FOR EACH ROW EXECUTE FUNCTION football.skip_unchanged_read_report();

-- Reports cited by tracked evidence are kept even when redundant.
CREATE TABLE football.read_report_retention_holds (
    input_sha256 football.sha256_hex PRIMARY KEY,
    reason text NOT NULL CHECK (btrim(reason)<>'')
);
-- docs/evidence/forecast-readiness-fr013-reports.json cites these performance report
-- inputs; they stay although an identical newer report exists.
INSERT INTO football.read_report_retention_holds (input_sha256,reason)
SELECT input,'cited by docs/evidence/forecast-readiness-fr013-reports.json'
FROM unnest(ARRAY[
    '1806026ad3cde5447366959ffab23a101a962eb4669eae26e0f05757800b3f87',
    '17025e0892934e41b2fdd01b88b7ae1a63c508c5969f40d2bad1c18d6a990140',
    '1e43ae54b009e8603fcda3f94695e06b5a99f298735adc7d5c1387e1090394c7',
    '2108c8e13f0b13320c534c2246632819bcf9c07f7340cd8af11aac9e3cb33707',
    '6650eee5ef3c840644b40e245acae64b430aea74605cee6497f990ac416316dd',
    '68c12b0e377a07f6f4890dad75cf2b921814c345a84b977b4988e7c59d91606e',
    '74b4de9681ad0579613f8ebc3a0ab1225d50683acc145e8614fae60383d1366c',
    '8e8fb9d20dde42d471c815bc15b047a511ecc097fa48f75d14a69fa1cafc3f75',
    '911e4d342cd8757efa6d71f2ca7bfe9162c0639bd00e1d70f54ea6f38a644775',
    '9713a87bd93d293e53933159d7ce57a9795f5e690e46dba2f643e52644e130dc',
    '9d2d4032890444c8b7dac7843c3c077e591eae1e21d56dc770a0252a45a403b7',
    'b170d4fdbadd773a578d174e257127d265a356cfa1dfd03c50562ff12a23cc74',
    'e863273a6e028fc1d7ec1d49bad9586bbe3aaaa44f88cd1b9865142b88c617b6',
    'fcaa4336652f9f1c8a0fcfed6487ce787e740c00c2bcb658a602346a9a9bdbd9'
]) input;

-- A report is redundant when an identical report (same kind, scope, horizon, source
-- fingerprint and record) is newer in both reader orders, so no reader can select it.
-- The first identical COMPARISON report is kept: public_comparison_source pins the
-- first-published comparison, and its qualification depends only on the source
-- manifest (hashed into the fingerprint) and the record.
-- +goose StatementBegin
CREATE FUNCTION football.read_report_redundant(
    kind text,scope uuid,report_horizon text,fingerprint text,record text,
    observed timestamptz,registered timestamptz,input text
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT NOT EXISTS (SELECT 1 FROM football.read_report_retention_holds h
                       WHERE h.input_sha256=input)
       AND EXISTS (SELECT 1 FROM football.product_read_reports r
            WHERE r.report_kind=kind AND r.scope_id=scope AND r.horizon=report_horizon
              AND r.source_fingerprint=fingerprint AND r.record_sha256=record
              AND (r.source_observed_at,r.registered_at,input)>(observed,registered,r.input_sha256)
              AND (r.registered_at,input)>(registered,r.input_sha256))
       AND (kind<>'COMPARISON' OR EXISTS (SELECT 1 FROM football.product_read_reports r
            WHERE r.report_kind=kind AND r.scope_id=scope AND r.horizon=report_horizon
              AND r.source_fingerprint=fingerprint AND r.record_sha256=record
              AND (r.registered_at,r.input_sha256)<(registered,input)))
$$;
-- +goose StatementEnd

-- Reports stay immutable. Only the retirement routine, which sets the transaction-local
-- flag, may delete, and the guard re-checks each row so no served row can go.
-- +goose StatementBegin
CREATE FUNCTION football.guard_read_report_retention() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' AND current_setting('matchforge.read_report_retention',true)='on' THEN
        IF football.read_report_redundant(OLD.report_kind,OLD.scope_id,OLD.horizon,
            OLD.source_fingerprint,OLD.record_sha256,OLD.source_observed_at,
            OLD.registered_at,OLD.input_sha256) THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION 'read reports are immutable; only redundant copies can be retired';
END;
$$;
-- +goose StatementEnd
DROP TRIGGER read_report_immutable ON football.product_read_reports;
CREATE TRIGGER read_report_immutable BEFORE UPDATE OR DELETE ON football.product_read_reports
    FOR EACH ROW EXECUTE FUNCTION football.guard_read_report_retention();

-- Work identity stays retained, except the projection work of a retired report.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_work_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' AND current_setting('matchforge.read_report_retention',true)='on' THEN
        IF OLD.work_type='READ_MODEL_PROJECTION' AND OLD.state='SUCCEEDED'
           AND OLD.semantic_key='public-report:'||OLD.input_hash
           AND NOT EXISTS (SELECT 1 FROM football.product_read_reports r WHERE r.work_id=OLD.work_id)
        THEN
            RETURN OLD;
        END IF;
    END IF;
    IF TG_OP IN ('DELETE','TRUNCATE') THEN
        RAISE EXCEPTION 'work identity and outcomes must be retained' USING ERRCODE='55000';
    END IF;
    IF (NEW.work_id,NEW.work_type,NEW.semantic_key,NEW.input_hash,NEW.priority,
        NEW.max_attempts,NEW.retry_base_seconds,NEW.retry_cap_seconds,NEW.retry_multiplier,
        NEW.parent_work_id,NEW.requested_at) IS DISTINCT FROM
       (OLD.work_id,OLD.work_type,OLD.semantic_key,OLD.input_hash,OLD.priority,
        OLD.max_attempts,OLD.retry_base_seconds,OLD.retry_cap_seconds,OLD.retry_multiplier,
        OLD.parent_work_id,OLD.requested_at) THEN
        RAISE EXCEPTION 'semantic work inputs and policy are immutable' USING ERRCODE='55000';
    END IF;
    IF OLD.dependencies_sealed AND NOT NEW.dependencies_sealed THEN
        RAISE EXCEPTION 'work dependencies cannot be reopened' USING ERRCODE='55000';
    END IF;
    IF OLD.state IN ('SUCCEEDED','FAILED','CANCELLED') AND NEW IS DISTINCT FROM OLD THEN
        RAISE EXCEPTION 'terminal work cannot change' USING ERRCODE='55000';
    END IF;
    IF NEW.generation<OLD.generation OR NEW.attempt_count<OLD.attempt_count THEN
        RAISE EXCEPTION 'work fencing epochs and attempts cannot go backwards' USING ERRCODE='55000';
    END IF;
    IF NOT football.work_transition_allowed(OLD.state,NEW.state) THEN
        RAISE EXCEPTION 'invalid work state transition' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- Deleting a work item checks every foreign key into work_items; these referencing
-- columns had no index, so each check would scan the whole table.
CREATE INDEX product_read_reports_work_idx ON football.product_read_reports (work_id);
CREATE INDEX work_items_parent_idx ON football.work_items (parent_work_id)
    WHERE parent_work_id IS NOT NULL;
CREATE INDEX resolution_recovery_results_work_idx ON football.resolution_recovery_results (work_id);

-- Attempt counters of retired work, so work_metrics totals never go backwards.
CREATE TABLE football.work_attempt_metric_rollups (
    work_type text PRIMARY KEY,
    claim_count bigint NOT NULL CHECK (claim_count>=0),
    claim_sum double precision NOT NULL CHECK (claim_sum>=0),
    execution_count bigint NOT NULL CHECK (execution_count>=0),
    execution_sum double precision NOT NULL CHECK (execution_sum>=0),
    retries bigint NOT NULL CHECK (retries>=0),
    expirations bigint NOT NULL CHECK (expirations>=0)
);

CREATE OR REPLACE VIEW football.work_metrics AS
WITH kinds AS (
    SELECT unnest(ARRAY['PROVIDER_ACQUISITION','HISTORICAL_ACQUISITION','NORMALIZATION',
        'IDENTITY_REMEDIATION','CANONICAL_RECONCILIATION','COVERAGE_REBUILD',
        'READ_MODEL_PROJECTION','FEATURE_BUILD','FORECAST_REFRESH','SIMULATION',
        'POST_MATCH_EVALUATION','EXPERIMENT_EXECUTION']) AS work_type
), states AS (
    SELECT unnest(ARRAY['PENDING','RUNNING','RETRY_WAIT','FAILED','BLOCKED']) AS state
), state_counts AS (
    SELECT work_type,state,count(*) AS n FROM football.work_items GROUP BY work_type,state
), attempts AS (
    SELECT work_type,sum(claim_count) AS claim_count,sum(claim_sum) AS claim_sum,
        sum(execution_count) AS execution_count,sum(execution_sum) AS execution_sum,
        sum(retries) AS retries,sum(expirations) AS expirations
    FROM (
        SELECT work_type,count(*) AS claim_count,sum(claim_latency_seconds) AS claim_sum,
            count(execution_seconds) AS execution_count,sum(execution_seconds) AS execution_sum,
            count(*) FILTER (WHERE attempt_count>1) AS retries,
            count(*) FILTER (WHERE lease_expired) AS expirations
            FROM football.work_attempt_metrics GROUP BY work_type
        UNION ALL
        SELECT work_type,claim_count,claim_sum,execution_count,execution_sum,retries,expirations
            FROM football.work_attempt_metric_rollups
    ) observed GROUP BY work_type
)
SELECT 'work_'||lower(states.state) AS name,kinds.work_type,
    coalesce(state_counts.n,0)::double precision AS value
FROM kinds CROSS JOIN states LEFT JOIN state_counts USING (work_type,state)
UNION ALL
SELECT metric.name,kinds.work_type,coalesce(metric.value,0)::double precision
FROM kinds LEFT JOIN attempts USING (work_type)
CROSS JOIN LATERAL (VALUES
    ('work_claim_latency_count',claim_count),('work_claim_latency_sum',claim_sum),
    ('work_execution_duration_count',execution_count),('work_execution_duration_sum',execution_sum),
    ('work_retry_count',retries),('work_lease_expirations',expirations)
) metric(name,value)
UNION ALL
SELECT 'work_fencing_rejections',NULL::text,
    CASE WHEN is_called THEN last_value+1 ELSE 0 END::double precision
    FROM football.work_fencing_rejections
UNION ALL
SELECT 'work_deadlocks',NULL::text,
    CASE WHEN is_called THEN last_value+1 ELSE 0 END::double precision
    FROM football.work_deadlocks
UNION ALL
SELECT 'work_lock_wait_duration_sum',NULL::text,coalesce(sum(duration_seconds),0)::double precision
    FROM football.work_lock_metrics
UNION ALL
SELECT 'work_lock_wait_duration_count',NULL::text,coalesce(sum(observation_count),0)::double precision
    FROM football.work_lock_metrics;

-- Bounded and idempotent: examines at most batch_limit reports after after_input in
-- input-hash order, retires the redundant ones with their projection work, rolls the
-- work's attempt counters up and returns where the next call starts. A full pass ends
-- when examined<batch_limit. Rerunning a pass retires nothing new.
-- +goose StatementBegin
CREATE FUNCTION football.retire_redundant_read_reports(after_input text,batch_limit integer)
RETURNS TABLE (examined integer,retired integer,next_input text)
LANGUAGE plpgsql AS $$
DECLARE retired_work uuid[];
BEGIN
    IF batch_limit IS NULL OR batch_limit NOT BETWEEN 1 AND 10000 THEN
        RAISE EXCEPTION 'retirement batch limit must be between 1 and 10000' USING ERRCODE='22023';
    END IF;
    SELECT count(*),max(page.input_sha256) INTO examined,next_input
    FROM (SELECT r.input_sha256 FROM football.product_read_reports r
          WHERE r.input_sha256>coalesce(after_input,'')
          ORDER BY r.input_sha256 LIMIT batch_limit) page;
    PERFORM set_config('matchforge.read_report_retention','on',true);
    WITH retired_reports AS (
        DELETE FROM football.product_read_reports r
        WHERE r.input_sha256>coalesce(after_input,'') AND r.input_sha256<=next_input
          AND football.read_report_redundant(r.report_kind,r.scope_id,r.horizon,
              r.source_fingerprint,r.record_sha256,r.source_observed_at,
              r.registered_at,r.input_sha256)
        RETURNING r.work_id
    ) SELECT coalesce(array_agg(work_id),'{}') INTO retired_work FROM retired_reports;
    WITH metrics AS (
        DELETE FROM football.work_attempt_metrics m WHERE m.work_id=ANY(retired_work) RETURNING m.*
    )
    INSERT INTO football.work_attempt_metric_rollups AS total
        (work_type,claim_count,claim_sum,execution_count,execution_sum,retries,expirations)
    SELECT m.work_type,count(*),coalesce(sum(m.claim_latency_seconds),0),count(m.execution_seconds),
        coalesce(sum(m.execution_seconds),0),count(*) FILTER (WHERE m.attempt_count>1),
        count(*) FILTER (WHERE m.lease_expired)
    FROM metrics m GROUP BY m.work_type
    ON CONFLICT (work_type) DO UPDATE SET
        claim_count=total.claim_count+excluded.claim_count,
        claim_sum=total.claim_sum+excluded.claim_sum,
        execution_count=total.execution_count+excluded.execution_count,
        execution_sum=total.execution_sum+excluded.execution_sum,
        retries=total.retries+excluded.retries,
        expirations=total.expirations+excluded.expirations;
    DELETE FROM football.work_items w WHERE w.work_id=ANY(retired_work);
    PERFORM set_config('matchforge.read_report_retention','off',true);
    retired:=cardinality(retired_work);
    RETURN NEXT;
END;
$$;
-- +goose StatementEnd

-- The scheduled report worker advances one bounded batch per run from a stored cursor,
-- so the one-time cleanup never runs inside a release. After a full pass it rests for
-- a day; the insert trigger keeps new copies from appearing in the meantime.
CREATE TABLE football.read_report_retirement_state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    next_input text NOT NULL DEFAULT '',
    retired_total bigint NOT NULL DEFAULT 0 CHECK (retired_total>=0),
    pass_completed_at timestamptz
);
INSERT INTO football.read_report_retirement_state DEFAULT VALUES;

-- +goose StatementBegin
CREATE FUNCTION football.retire_redundant_read_reports_step(batch_limit integer)
RETURNS TABLE (examined integer,retired integer,pass_complete boolean)
LANGUAGE plpgsql AS $$
DECLARE cursor_state football.read_report_retirement_state; batch record;
BEGIN
    SELECT * INTO cursor_state FROM football.read_report_retirement_state
        FOR UPDATE SKIP LOCKED;
    IF NOT FOUND OR cursor_state.pass_completed_at>clock_timestamp()-interval '1 day' THEN
        examined:=0; retired:=0; pass_complete:=FOUND;
        RETURN NEXT;
        RETURN;
    END IF;
    SELECT * INTO batch FROM football.retire_redundant_read_reports(
        cursor_state.next_input,batch_limit);
    pass_complete:=batch.examined<batch_limit;
    UPDATE football.read_report_retirement_state SET
        next_input=CASE WHEN pass_complete THEN '' ELSE batch.next_input END,
        retired_total=cursor_state.retired_total+batch.retired,
        pass_completed_at=CASE WHEN pass_complete THEN clock_timestamp()
            ELSE cursor_state.pass_completed_at END;
    examined:=batch.examined; retired:=batch.retired;
    RETURN NEXT;
END;
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    RAISE EXCEPTION 'retired read reports and rolled-up work counters cannot be restored; roll forward';
END $$;
-- +goose StatementEnd
