-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Corrects the country of six product team records from the placeholder World to the country of every domestic competition they play in. Only rows still holding World change. No team ID, alias, mapping, fixture, merge, prediction or settlement row changes; identity comparisons treat World as no evidence, so no merge decision depends on the old value."}
-- +goose Up

-- These clubs were first recorded from a club-friendlies feed filed under World, and a
-- product team keeps the country it was created with. Each plays only in its own
-- country's domestic competitions; R08 merges other records of the same club, filed under
-- that country, into them (PR 5 reconciliation dry run, 2026-12-14).
UPDATE football.product_teams t
SET country = v.country, updated_at = statement_timestamp()
FROM (VALUES
    ('6cac623d-1546-5a91-b32c-885f377449b6'::uuid, 'France'),       -- Auxerre: Ligue 1, Ligue 2
    ('e496a937-f331-5aca-8385-5e6bc822ab3f'::uuid, 'France'),       -- Le Havre: Ligue 1, Ligue 2
    ('79891dc4-f9e2-5e41-a33d-088f1c9c0880'::uuid, 'Italy'),        -- Cremonese: Serie A, Serie B, Coppa Italia
    ('3703060c-584a-58db-bb45-aca361548c41'::uuid, 'Netherlands'),  -- Fortuna Sittard: Eredivisie, KNVB Beker
    ('bbd71fa3-4491-5702-b1f7-2f61fe13a958'::uuid, 'Germany'),      -- Eintracht Frankfurt: Bundesliga, DFB Pokal
    ('b4419e28-5b62-5384-b471-ca6ac88e304a'::uuid, 'Germany')       -- VfL Osnabrück: 2. Bundesliga, 3. Liga, DFB Pokal
) v(team_id, country)
WHERE t.team_id = v.team_id AND t.country = 'World';

-- +goose Down
UPDATE football.product_teams t
SET country = 'World', updated_at = statement_timestamp()
FROM (VALUES
    ('6cac623d-1546-5a91-b32c-885f377449b6'::uuid, 'France'),
    ('e496a937-f331-5aca-8385-5e6bc822ab3f'::uuid, 'France'),
    ('79891dc4-f9e2-5e41-a33d-088f1c9c0880'::uuid, 'Italy'),
    ('3703060c-584a-58db-bb45-aca361548c41'::uuid, 'Netherlands'),
    ('bbd71fa3-4491-5702-b1f7-2f61fe13a958'::uuid, 'Germany'),
    ('b4419e28-5b62-5384-b471-ca6ac88e304a'::uuid, 'Germany')
) v(team_id, country)
WHERE t.team_id = v.team_id AND t.country = v.country;
