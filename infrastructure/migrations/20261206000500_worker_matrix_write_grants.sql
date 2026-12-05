-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Grants matchforge_worker the INSERT, UPDATE and DELETE the V3 ownership matrix declares on six tables whose migrations omitted them; every PUBLIC_REPORTS run has failed with permission denied for provider_history_requalification since 5 Dec. Privileges only (a DO block guards on the role existing); no table or row changes. Releases after this one re-derive grants in the release agent."}
-- +goose Up
-- Runs only where the V3 runtime roles exist (operating database, role rehearsals);
-- disposable test databases have no scoped roles.
-- +goose StatementBegin
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'matchforge_worker') THEN
        GRANT INSERT, UPDATE, DELETE ON
            football.provider_history_requalification,
            football.provider_integrity_assessments,
            football.provider_integrity_findings,
            football.provider_integrity_policies,
            football.resolution_case_dispositions,
            football.resolution_disposition_rules
        TO matchforge_worker;
    END IF;
END
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'matchforge_worker') THEN
        REVOKE INSERT, UPDATE, DELETE ON
            football.provider_history_requalification,
            football.provider_integrity_assessments,
            football.provider_integrity_findings,
            football.provider_integrity_policies,
            football.resolution_case_dispositions,
            football.resolution_disposition_rules
        FROM matchforge_worker;
    END IF;
END
$$;
-- +goose StatementEnd
