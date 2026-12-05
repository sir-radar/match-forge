-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds the nullable column product_history_resource_imports.parser_version, the parser that ran a resource's import (docs/architecture/provider-integrity-center.md, PR 10: stale rows never re-parsed). NULL means the resource's own parser_version, which is what every existing row and every previous-build write means. No row changes at migration time."}
-- +goose Up
-- The parser that ran (or is running) this resource's import. A newer parser re-reads
-- the resource instead of treating it as cached. NULL: the resource's own parser_version.
ALTER TABLE football.product_history_resource_imports ADD COLUMN parser_version text;

-- +goose Down
ALTER TABLE football.product_history_resource_imports DROP COLUMN parser_version;
