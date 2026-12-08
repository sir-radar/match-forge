-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Builds full indexes on fixture_identity_resolutions.member_fixture_id and representative_fixture_id (#900). Both columns reference matches but had only partial indexes (WHERE active / WHERE NOT active), which a foreign-key check cannot use: deleting one matches row scanned the 750 MB resolution table for its representative reference (365 ms per row measured on 7 December 2026), so a 200-copy governed deletion batch held the identity fence for 11-16 minutes and R08 and score refreshes timed out behind it. The release agent applies migrations with writers fenced, so a plain build in the migration's transaction blocks nothing a concurrent build would spare (as 20261206150001). No row or existing object changes."}
-- +goose Up

CREATE INDEX IF NOT EXISTS fixture_identity_resolutions_representative
    ON football.fixture_identity_resolutions (representative_fixture_id);

CREATE INDEX IF NOT EXISTS fixture_identity_resolutions_member
    ON football.fixture_identity_resolutions (member_fixture_id);

-- +goose Down

DROP INDEX IF EXISTS football.fixture_identity_resolutions_member;
DROP INDEX IF EXISTS football.fixture_identity_resolutions_representative;
