-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "observe_work_lock records pg_stat_activity.backend_start for the current backend, but a session that assumes another role (the V3 migrate login runs with role=matchforge_owner) cannot see its own backend_start, so the NOT NULL insert failed and aborted any migration whose triggers take a transaction lock (release af2189b7 failed on 20261129155821 this way; role provisioning now also grants the owner pg_read_all_stats). The metric is now skipped when the start time is hidden; lock acquisition and every other caller are unchanged."}
-- +goose Up
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.observe_work_lock(started timestamp with time zone)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('transaction_read_only')='on' THEN RETURN; END IF;
    -- A session that assumed another role cannot read its own backend_start; the
    -- metric is observability only, so it is skipped rather than failing the caller.
    INSERT INTO football.work_lock_metrics(backend_pid,backend_start,duration_seconds,observation_count)
    SELECT pg_backend_pid(),backend_start,
        greatest(0,extract(epoch FROM (clock_timestamp()-started))),1
        FROM pg_stat_activity WHERE pid=pg_backend_pid() AND backend_start IS NOT NULL
    ON CONFLICT (backend_pid,backend_start) DO UPDATE SET
        duration_seconds=football.work_lock_metrics.duration_seconds+excluded.duration_seconds,
        observation_count=football.work_lock_metrics.observation_count+1;
END;
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.observe_work_lock(started timestamp with time zone)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('transaction_read_only')='on' THEN RETURN; END IF;
    INSERT INTO football.work_lock_metrics(backend_pid,backend_start,duration_seconds,observation_count)
    SELECT pg_backend_pid(),backend_start,
        greatest(0,extract(epoch FROM (clock_timestamp()-started))),1
        FROM pg_stat_activity WHERE pid=pg_backend_pid()
        AND current_setting('transaction_read_only')='off'
    ON CONFLICT (backend_pid,backend_start) DO UPDATE SET
        duration_seconds=football.work_lock_metrics.duration_seconds+excluded.duration_seconds,
        observation_count=football.work_lock_metrics.observation_count+1;
END;
$$;
-- +goose StatementEnd
