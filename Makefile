SHELL := /bin/sh

UV := .tools/bin/uv
TOOL_ENV := . ./scripts/toolchain.sh
MATCHFORGE_PYTHON_COMMAND ?= $(PYTHON_COMMAND)
MATCHFORGE_RUST_COMMAND ?= $(RUST_COMMAND)
export MATCHFORGE_PYTHON_COMMAND MATCHFORGE_RUST_COMMAND
PROTOTYPE_DIR := experiments/sprint1_roundtrip
PROTOTYPE_COMPOSE := $(PROTOTYPE_DIR)/compose.yaml
MIGRATIONS_DIR := infrastructure/migrations
RECOVERY_SCRIPTS := scripts/foundation_release.py scripts/operating_services.py scripts/release_risk.py scripts/release_preflight.py scripts/release_agent.py scripts/release_backup_store.py scripts/release_schema_guard.py scripts/capture_architecture_v2_baseline.py scripts/backup_recovery.py scripts/recovery_files.py scripts/recovery_scope.py scripts/recovery_dispositions.py scripts/source_manifest_bindings.py scripts/source_manifest_path_digest_audit.py scripts/backup_destination.py scripts/manual_backup.py scripts/install_restic.py
SPRINT2_REPORT_ROOT ?= $(CURDIR)/.local/reports/sprint2
CODE_COMMIT_SHA ?= $(shell git rev-parse HEAD)
DEPENDENCY_LOCK_SHA256 ?= $(shell shasum -a 256 uv.lock | cut -d ' ' -f 1)
API_BUILD_VERSION ?= dev
API_BUILD_TIME ?= unknown
BUILD_WORKTREE_STATE = $(shell test -z "$$(git status --porcelain)" && echo clean || echo dirty)
# Linked worktrees share the primary checkout's caches, as in scripts/toolchain.sh.
GIT_COMMON_DIR := $(shell git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
SHARED_LOCAL := $(or $(wildcard $(patsubst %/.git,%,$(filter %/.git,$(GIT_COMMON_DIR)))/.local),$(CURDIR)/.local)
export UV_CACHE_DIR := $(or $(MATCHFORGE_CACHE_ROOT),$(SHARED_LOCAL))/uv-cache

.PHONY: bootstrap doctor up down clean migrate migration-new migration-safety-check migration-statusmigrations-current format format-check lint test test-coverage test-native build integration integration-check check project-status-check docs-check identity-check entity-crosswalk-review entity-crosswalk-apply canonical-history-audit pretraining-snapshot-check pretraining-check postgres-restore-test sprint2-evaluate h2h-context-evaluate full-coverage-v2-reevaluate full-coverage-v2-replacement-evaluate v2-final-readiness v2-final-evaluate model-fit model-forecast model-evaluate probability-benchmark dev dev-go dev-python dev-rust mvp-sync fotmob-sync pitchapi-sync openfootball-sync football-data-uk-sync history-backfill forecast-refresh all-data-sync external-predictions web-install web-lint web-test web-build web-e2e \
	prototype-bootstrap prototype-up prototype-down prototype-test prototype-run \
	prototype-gate-a prototype-clean codex-luna codex-terra codex-sol architecture-check \
	format-check-python format-check-rust format-check-go lint-python lint-rust lint-go \
	lint-migrations lint-shell test-go test-rust build-python build-rust build-go \
	services-stop services-start services-status \
	github-controller-start github-controller-stop github-controller-restart github-controller-status github-controller-logs

.PHONY: help
help:
	@printf '%s\n' \
	  'Owner delivery commands (docs/ci.md, "Autonomous PR delivery"):' \
	  '  make owner-approve PR=<n>        sign approval of an exact high-risk review (does not merge)' \
	  '  make owner-merge PR=<n>          merge one eligible PR now, independently of the controller' \
	  '                                   schedule and pause; same gates; owner SSH key required' \
	  '  make owner-merge-status PR=<n>   read-only: GitHub merge outcome, audit record, deployment' \
	  '  make owner-auth-status           owner gate for every open PR' \
	  '  make github-controller-status    controller health, pin and per-PR freshness' \
	  '  make services-status             API, web, release agent and controller' \
	  'If GitHub is unreachable nothing can merge: owner-merge reports GITHUB_UNREACHABLE or' \
	  'OUTCOME_UNKNOWN and never resends a write before GitHub shows its outcome.'

bootstrap:
	./scripts/bootstrap.sh

doctor:
	./scripts/doctor.sh

up:
	./scripts/compose.sh up -d --wait

down:
	./scripts/compose.sh down

# Refused for the operating project, whose volumes hold the authoritative data.
clean:
	./scripts/compose.sh down --volumes

migrate: up
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; goose -dir $(MIGRATIONS_DIR) postgres "$$DATABASE_URL" up

migration-status: up
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; goose -dir $(MIGRATIONS_DIR) postgres "$$DATABASE_URL" status

# Dev and sync targets depend on this, not on migrate: they refuse to start
# while migrations are pending instead of applying them to DATABASE_URL.
migrations-current: up
	@. ./scripts/load-env.sh; $(TOOL_ENV); ./scripts/check-migrations-current.sh $(MIGRATIONS_DIR)

format:
	@$(TOOL_ENV); uv run ruff check --fix python tests experiments scripts
	@$(TOOL_ENV); uv run ruff format python tests experiments scripts
	@$(TOOL_ENV); cargo fmt --all
	@$(TOOL_ENV); find go -type f -name '*.go' -exec gofmt -w {} +

format-check: format-check-python format-check-rust format-check-go

format-check-python:
	@$(TOOL_ENV); uv run ruff format --check python tests experiments scripts

format-check-rust:
	@$(TOOL_ENV); cargo fmt --all --check

format-check-go:
	@$(TOOL_ENV); test -z "$$(find go -type f -name '*.go' -exec gofmt -l {} +)"

lint: lint-python lint-rust lint-go lint-migrations lint-shell

lint-python:
	@$(TOOL_ENV); uv run ruff check python tests experiments scripts
	@$(TOOL_ENV); uv run mypy
	@$(TOOL_ENV); uv run mypy --strict scripts/verify_code_intelligence.py tests/test_code_intelligence.py
	@$(TOOL_ENV); uv run mypy --strict $(RECOVERY_SCRIPTS)

lint-rust:
	@$(TOOL_ENV); cargo clippy --workspace --all-targets --all-features -- -D warnings

lint-go:
	@$(TOOL_ENV); cd go/api && go vet ./...
	@$(TOOL_ENV); cd go/api && golangci-lint run ./...

lint-migrations:
	@$(TOOL_ENV); goose -dir $(MIGRATIONS_DIR) validate

# New migrations take their UTC creation time as the version. Never pick a
# version by hand: parallel branches would choose the same one.
migration-new:
	@: "$${NAME:?usage: make migration-new NAME=snake_case_name}"; $(TOOL_ENV); uv run --locked python -m scripts.new_migration "$$NAME"

# Required before opening or updating a PR that adds or changes SQL: the release
# agent's own migration rules on committed Git objects (no database or network).
# Defaults to this branch's fork point from origin/main; override with BASE/HEAD.
migration-safety-check:
	@$(TOOL_ENV); uv run --locked python -m scripts.migration_safety --base "$(BASE)" --head "$(HEAD)"

lint-shell:
	@bash -n .github/scripts/classify-changes.sh
	@set -e; for script in scripts/bootstrap.sh scripts/doctor.sh scripts/integration.sh scripts/storage-integration.sh scripts/toolchain.sh scripts/code-intelligence.sh scripts/check-migrations-current.sh scripts/compose.sh scripts/compose-project.sh scripts/load-env.sh scripts/rehearse_pitr.sh scripts/prepare_release.sh scripts/start_release.sh scripts/release_service.sh scripts/run_release_agent.sh; do sh -n "$$script"; done


test: test-coverage test-native

test-native: test-rust test-go

test-rust:
	@$(TOOL_ENV); cargo test --workspace --all-targets --all-features

test-go:
	@$(TOOL_ENV); cd go/api && go test ./...

# Runs the unit suite once and fails below the floor in pyproject.toml.
test-coverage:
	@$(TOOL_ENV); uv run coverage run -m pytest --ignore=tests/integration
	@$(TOOL_ENV); uv run coverage report --skip-covered

build: build-python build-rust build-go

build-python:
	@mkdir -p .local/dist
	@$(TOOL_ENV); UV_CACHE_DIR="$${TMPDIR:-/tmp}/football-forecasting-uv-build-cache" uv build --no-build-isolation --out-dir .local/dist

build-rust:
	@$(TOOL_ENV); cargo build --workspace --all-targets --all-features

build-go:
	@mkdir -p .local/bin
	@$(TOOL_ENV); cd go/api && go build -ldflags "-X main.version=$(API_BUILD_VERSION) -X football-forecasting/go/api/internal/app.buildCommitSHA=$(CODE_COMMIT_SHA) -X football-forecasting/go/api/internal/app.buildDependencyLockSHA256=$(DEPENDENCY_LOCK_SHA256) -X football-forecasting/go/api/internal/app.buildWorktreeState=$(BUILD_WORKTREE_STATE) -X football-forecasting/go/api/internal/app.buildTime=$(API_BUILD_TIME)" -o $(CURDIR)/.local/bin/football-api ./cmd/api
	@$(TOOL_ENV); cd go/api && go build -o $(CURDIR)/.local/bin/matchforge-storage ./cmd/storage

integration: build

# CI times build separately; local integration still builds its prerequisites.
integration integration-check:
	./scripts/compose.sh up -d --wait
	@case "$${INTEGRATION_SHARD:-all}" in \
	  all|storage|core) ./scripts/storage-integration.sh && ./scripts/integration.sh ;; \
	  identity|recovery|live) ./scripts/storage-integration.sh ;; \
	  serving) ./scripts/integration.sh serving ;; \
	  *) printf 'Invalid integration shard\n' >&2; exit 8 ;; \
	esac

postgres-restore-test: up
	./scripts/storage-integration.sh

check: format-check lint test architecture-check build project-status-check docs-check web-lint web-test web-build

architecture-check:
	@$(TOOL_ENV); uv run --locked python -m scripts.check_architecture_boundaries

docs-check:
	@python3 scripts/check_docs.py

# GitHub-hosted CI switch (docs/ci.md, "Hosted CI switch"). Local verification,
# self-review, App checks and owner approvals stay on in every mode.
CI_WINDOW_STATE ?= $(SHARED_LOCAL)/ci-window
CI_MODE := $(TOOL_ENV); uv run --locked python -m scripts.pr_ci_settings --state "$(CI_WINDOW_STATE)"
.PHONY: github-ci-status github-ci-off github-ci-on github-ci-verify ci-window local-ci ci-nonblocking-on ci-nonblocking-off
# Read-only: mode, drift, time remaining, local CI health and launchd services.
github-ci-status:
	@$(CI_MODE) status
# make github-ci-off UNTIL_UTC=2026-12-01T00:00:00Z REASON="..." [SIGNATURE=file.sig]
# make github-ci-off HOURS=24 REASON="..." SIGNATURE=file.sig  (at most 14 days)
github-ci-off:
	@$(CI_MODE) off $(if $(UNTIL_UTC),--until "$(UNTIL_UTC)") $(if $(HOURS),--hours "$(HOURS)") --reason "$(REASON)" $(if $(SIGNATURE),--signature "$(SIGNATURE)")
# Issue #410: owner-signed CI_NONBLOCKING on top of the active window, ending by
# 2026-12-01T00:00:00Z. Without SIGNATURE it writes the exact message to sign.
# make ci-nonblocking-on REASON="..." [UNTIL_UTC=...] [SIGNATURE=file.sig]
ci-nonblocking-on:
	@$(CI_MODE) nonblocking-on $(if $(UNTIL_UTC),--until "$(UNTIL_UTC)") --reason "$(REASON)" $(if $(SIGNATURE),--signature "$(SIGNATURE)")
# End CI_NONBLOCKING now and revoke its signature; signed local CI applies again.
ci-nonblocking-off:
	@$(CI_MODE) nonblocking-off
# Restore the snapshotted hosted CI requirement and workflows now.
github-ci-on:
	@$(CI_MODE) on
# Exit non-zero on drift or a fail-closed error; changes nothing.
github-ci-verify:
	@$(CI_MODE) verify
# Installation and evidence commands: snapshot, setup, launchd, restore, canary.
ci-window:
	@test -n "$(COMMAND)" || { echo 'Set COMMAND (snapshot, setup, launchd, restore, canary)'; exit 2; }
	@$(CI_MODE) $(if $(SHA),--sha "$(SHA)") $(ARGS) "$(COMMAND)"

# Verify BASE..HEAD with the sandboxed local CI runner and print the signed result.
local-ci:
	@test -n "$(BASE)" -a -n "$(HEAD)" || { echo 'Set BASE and HEAD commit SHAs'; exit 2; }
	@$(TOOL_ENV); uv run --locked python -m scripts.pr_local_ci --state "$(CI_WINDOW_STATE)" verify --source "$(GIT_COMMON_DIR)" $(if $(RERUN),--rerun) "$(BASE)" "$(HEAD)"

# Advisory review checks use the existing CI selector and a disposable offline checkout.
PR_REVIEW := $(TOOL_ENV); uv run --locked python -m scripts.pr_review_refresh --state "$(SHARED_LOCAL)/pr-review"
.PHONY: pr-review-refresh pr-review-status
pr-review-refresh pr-review-status:
	@test -n "$(PR)" || { echo 'Set PR=<number>'; exit 2; }
	@$(PR_REVIEW) $(if $(filter pr-review-status,$@),--status) "$(PR)"

# Owner authorization (Issue #413; docs/ci.md, "Owner approvals"). Approval,
# setup, activation and rollback need the owner's own interactive terminal.
OWNER_CLI := $(TOOL_ENV); uv run --locked python -m scripts.pr_owner_cli --local "$(SHARED_LOCAL)"
OWNER_SETUP := $(TOOL_ENV); uv run --locked python -m scripts.pr_owner_setup --local "$(SHARED_LOCAL)"
OWNER_ENROLL := $(TOOL_ENV); uv run --locked python -m scripts.pr_owner_enroll --local "$(SHARED_LOCAL)"
.PHONY: owner-approve owner-reject owner-auth-status owner-auth-doctor owner-auth-setup owner-auth-enroll owner-auth-passkeys owner-auth-revoke owner-auth-rollback owner-sign-enrollment
owner-approve:
	@test -n "$(PR)" || { echo 'Set PR=<number>'; exit 2; }
	@$(OWNER_CLI) approve "$(PR)"
owner-reject:
	@test -n "$(PR)" || { echo 'Set PR=<number>'; exit 2; }
	@$(OWNER_CLI) reject "$(PR)"
owner-auth-status:
	@$(OWNER_CLI) status
owner-auth-doctor:
	@$(OWNER_SETUP) doctor
# make owner-auth-setup [ACTIVATE=1]: resumable provisioning; ACTIVATE=1 requires the check.
owner-auth-setup:
	@$(OWNER_SETUP) $(if $(ACTIVATE),activate,setup)
# make owner-auth-enroll [ANOTHER=1]: local Touch ID enrollment; resumable, no GitHub needed.
owner-auth-enroll:
	@$(OWNER_ENROLL) $(if $(ANOTHER),--another,)
owner-auth-passkeys:
	@$(OWNER_ENROLL) list
# make owner-auth-revoke ID=<check code>: SSH-signed removal; works with GitHub offline.
owner-auth-revoke:
	@$(OWNER_ENROLL) revoke "$(ID)"
owner-auth-rollback:
	@$(OWNER_SETUP) rollback
owner-sign-enrollment:
	@$(OWNER_CLI) sign-enrollment

# Owner manual merge fallback (Issue #434; docs/ci.md, "Owner manual merge").
# Merges one eligible PR now, independently of the controller's schedule and
# global pause, under the same gates. Needs the owner's terminal and SSH key.
OWNER_MERGE := $(TOOL_ENV); uv run --locked python -m scripts.pr_owner_merge \
	--state "$(SHARED_LOCAL)/pr-delivery" --release-state "$(SHARED_LOCAL)/release-agent/state.json" \
	--primary "$(patsubst %/,%,$(dir $(SHARED_LOCAL)))" \
	$(if $(wildcard $(CI_WINDOW_STATE)),--ci-window "$(CI_WINDOW_STATE)") $(if $(WAIT),--wait "$(WAIT)")
.PHONY: owner-merge owner-merge-status
owner-merge owner-merge-status:
	@test -n "$(PR)" || { echo 'Set PR=<number>'; exit 2; }
	@$(OWNER_MERGE) $(if $(filter owner-merge-status,$@),status,merge) "$(PR)"

project-status-check:
	@$(TOOL_ENV); uv run python -m football.project_status docs/project-status.json

identity-check: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.identity_audit --database-url "$$DATABASE_URL"

entity-crosswalk-review: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.crosswalk_resolution --database-url "$$DATABASE_URL"

entity-crosswalk-apply: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.crosswalk_resolution --database-url "$$DATABASE_URL" --apply

canonical-history-audit: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; uv run python -m scripts.audit_canonical_history --database-url "$$DATABASE_URL"

pretraining-snapshot-check:
	@$(TOOL_ENV); uv run python scripts/verify_pretraining_snapshot.py $(if $(SNAPSHOT_ROOT),--root "$(SNAPSHOT_ROOT)",) $(if $(RESTORE_TO),--restore-to "$(RESTORE_TO)",)

pretraining-check: project-status-check identity-check pretraining-snapshot-check test-coverage

sprint2-evaluate: up
	@test -z "$$(git status --porcelain)" || { echo "Sprint 2 evaluation requires a clean worktree" >&2; exit 2; }
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; uv run football --database-url "$$DATABASE_URL" --data-root "$(CURDIR)/.local/football-data" --report-root "$(SPRINT2_REPORT_ROOT)" --code-commit-sha "$(CODE_COMMIT_SHA)" --dependency-lock-sha256 "$(DEPENDENCY_LOCK_SHA256)" --authoritative-worktree-clean evaluate sprint2

h2h-context-evaluate:
	@$(TOOL_ENV); uv run python -m scripts.run_h2h_incremental_signal_research

full-coverage-v2-reevaluate:
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; uv run python -m scripts.run_full_coverage_v2_reevaluation --database-url "$$DATABASE_URL"

full-coverage-v2-replacement-evaluate:
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; uv run python -m scripts.run_full_coverage_v2_replacement_holdout --database-url "$$DATABASE_URL"

v2-final-readiness:
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; uv run python -m scripts.run_full_coverage_v2_final --database-url "$$DATABASE_URL" --readiness

v2-final-evaluate:
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; uv run python -m scripts.run_full_coverage_v2_final --database-url "$$DATABASE_URL"

model-fit:
	@$(TOOL_ENV); uv run football models fit --model-id "$(MODEL_ID)" --training-data "$(TRAINING_DATA)" --config "$(MODEL_CONFIG)" --artifact-root "$(ARTIFACT_ROOT)"

model-forecast:
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run football models forecast --manifest "$(MODEL_MANIFEST)" --snapshot "$(FORECAST_SNAPSHOT)" $(if $(PERSIST),--persist,)

model-evaluate:
	@$(TOOL_ENV); uv run football models evaluate --observations "$(MODEL_OBSERVATIONS)"

probability-benchmark:
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run football benchmarks collect --provider "$(BENCHMARK_PROVIDER)" --provider-fixture-id "$(PROVIDER_FIXTURE_ID)"

prototype-bootstrap:
	@test -x $(UV) || { echo "missing $(UV); run make bootstrap" >&2; exit 3; }
	$(UV) python install 3.13.14
	$(UV) sync --locked

prototype-up:
	docker compose --env-file .env -f $(PROTOTYPE_COMPOSE) up -d --wait

prototype-down:
	docker compose --env-file .env -f $(PROTOTYPE_COMPOSE) down

prototype-test:
	$(UV) run pytest tests/test_gate_a_contracts.py tests/test_gate_a_core.py

prototype-run:
	$(UV) run python -m experiments.sprint1_roundtrip.cli run

prototype-gate-a: prototype-up prototype-test prototype-run

prototype-clean:
	$(UV) run python -m experiments.sprint1_roundtrip.cli clean

codex-luna:
	codex -m gpt-5.6-luna

codex-terra:
	codex -m gpt-5.6-terra

codex-sol:
	codex -m gpt-5.6-sol

web-install:
	cd web && pnpm install --frozen-lockfile

web-lint:
	cd web && pnpm lint && pnpm typecheck

web-test:
	cd web && pnpm test

web-build:
	cd web && pnpm build

web-e2e: web-build
	cd web && pnpm test:e2e

mvp-sync: migrations-current
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli sync $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(HISTORY_CONCURRENCY),--history-concurrency $(HISTORY_CONCURRENCY),)

fotmob-sync: migrations-current
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli fotmob-sync $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(COMPETITION),--competition "$(COMPETITION)",)

pitchapi-sync: migrations-current
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli pitchapi-sync $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(COMPETITION),--competition "$(COMPETITION)",)

openfootball-sync: migrations-current
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli backfill-openfootball $(if $(SEASON),--season $(SEASON),) $(if $(COMPETITION),--competition "$(COMPETITION)",) $(if $(COUNTRY),--country "$(COUNTRY)",) $(if $(REFRESH),--refresh,)

football-data-uk-sync: migrations-current
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli backfill-football-data-uk $(if $(SEASON),--season $(SEASON),) $(if $(COMPETITION),--competition "$(COMPETITION)",) $(if $(COUNTRY),--country "$(COUNTRY)",) $(if $(REFRESH),--refresh,)

history-backfill: migrations-current
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli backfill-history $(if $(SEASON),--season $(SEASON),) $(if $(COMPETITION),--competition "$(COMPETITION)",) $(if $(COUNTRY),--country "$(COUNTRY)",) $(if $(REFRESH),--refresh,)

forecast-refresh: migrations-current
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli refresh-forecasts

all-data-sync: migrations-current
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli sync-all $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(HISTORY_CONCURRENCY),--history-concurrency $(HISTORY_CONCURRENCY),)

external-predictions:
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run python -m football.product.cli external-predictions $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(SOURCE),--source $(SOURCE),)

# Turn the launchd operating services (release agent, API, web) off for good, or back on.
services-stop:
	@$(TOOL_ENV); uv run --locked python -m scripts.operating_services stop

services-start:
	@$(TOOL_ENV); uv run --locked python -m scripts.operating_services start

services-status:
	@$(TOOL_ENV); uv run --locked python -m scripts.operating_services status

github-controller-start github-controller-stop github-controller-restart github-controller-status:
	@$(TOOL_ENV); uv run --locked python -m scripts.pr_controller_ops $(@:github-controller-%=%)

github-controller-logs:
	@set --; if [ "$$GITHUB_CONTROLLER_LOG_FOLLOW" = 1 ]; then set -- --follow; fi; \
		$(TOOL_ENV); uv run --locked python -m scripts.pr_controller_ops logs --lines "$${GITHUB_CONTROLLER_LOG_LINES:-50}" "$$@"


dev: migrations-current
	./scripts/dev.sh

dev-go:
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run --locked python scripts/dev_watch.py --watch go/api --suffix .go --suffix go.mod --suffix go.sum --cwd go/api -- go run ./cmd/api

dev-python:
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run --locked python scripts/dev_watch.py --watch python/football/src --watch scripts --suffix .py --suffix pyproject.toml --suffix uv.lock --command-env MATCHFORGE_PYTHON_COMMAND

dev-rust:
	@set -a; test ! -f .env || . ./.env; set +a; $(TOOL_ENV); uv run --locked python scripts/dev_watch.py --watch rust --watch Cargo.toml --watch Cargo.lock --suffix .rs --suffix Cargo.toml --suffix Cargo.lock --command-env MATCHFORGE_RUST_COMMAND
