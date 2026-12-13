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
# Heavy builds, tests, restores and benchmarks share host-wide, memory-aware slots
# (scripts/host_resources.py). Use after $(TOOL_ENV) so uv is on PATH.
HEAVY = uv run --no-project --quiet python -I $(CURDIR)/scripts/host_resources.py gate --label $@ --

.PHONY: bootstrap doctor up down clean migrate migration-new migration-reorder migration-safety-check migration-statusmigrations-current format format-check lint test test-coverage test-native build integration integration-check check project-status-check docs-check identity-check entity-crosswalk-review entity-crosswalk-apply canonical-history-audit v3-census pretraining-snapshot-check pretraining-check postgres-restore-test sprint2-evaluate h2h-context-evaluate full-coverage-v2-reevaluate full-coverage-v2-replacement-evaluate v2-final-readiness v2-final-evaluate model-fit model-forecast model-evaluate probability-benchmark dev dev-go dev-python dev-rust mvp-sync fotmob-sync pitchapi-sync openfootball-sync football-data-uk-sync history-backfill forecast-refresh all-data-sync external-predictions web-install web-lint web-test web-build web-e2e \
	prototype-bootstrap prototype-up prototype-down prototype-test prototype-run \
	prototype-gate-a prototype-clean architecture-check \
	format-check-python format-check-rust format-check-go lint-python lint-rust lint-go \
	lint-migrations lint-shell test-go test-rust build-python build-rust build-go \
	services-stop services-start services-status \
	github-controller-start github-controller-stop github-controller-restart github-controller-status github-controller-logs

.PHONY: help
help:
	@printf '%s\n' \
	  'Delivery (AGENTS.md, "Pull request delivery"; Issues #446, #448):' \
	  '  Agents implement, test, open and merge their validated PR (gh pr merge --merge).' \
	  '  The release agent deploys the merged commit after' \
	  '  its backup, migration, database and health checks. No approval or review refresh.' \
	  '  make migration-safety-check      classify migration changes before opening a PR' \
	  '  make services-status             API, web and release agent, and the deployed SHA'

bootstrap:
	./scripts/bootstrap.sh

doctor:
	./scripts/doctor.sh

up:
	@$(TOOL_ENV); ./scripts/compose.sh up -d --wait

down:
	./scripts/compose.sh down

# Refused for the operating project, whose volumes hold the authoritative data.
# In a worktree it drops only that worktree's database and Redis namespace.
clean:
	./scripts/compose.sh down --volumes

# The shared development servers (scripts/dev_services.py). restart applies this
# checkout's compose.dev.yaml and keeps every worktree's database; dev-reset
# recreates only this worktree's database and clears its Redis namespace.
.PHONY: dev-services-status dev-services-restart dev-reset
dev-services-status:
	@python3 scripts/dev_services.py status
dev-services-restart:
	@python3 scripts/dev_services.py restart
dev-reset:
	@$(TOOL_ENV); python3 scripts/dev_services.py reset

# Retirement of deployed and abandoned worktrees and their databases
# (scripts/worktree_cleanup.py). It
# runs by itself; ACTION is status (default), audit (changes nothing) or reconcile (now).
.PHONY: worktree-cleanup
worktree-cleanup:
	@$(TOOL_ENV); uv run --locked python -m scripts.worktree_cleanup "$(or $(ACTION),status)"

migrate: up
	@. ./scripts/load-env.sh; $(TOOL_ENV); : "$${DATABASE_URL:?Set DATABASE_URL in .env}"; \
	uv run --locked python -m scripts.cluster_identity refuse-operating && \
	uv run --locked python -m scripts.v3_roles migration-guard --operating && \
	goose -dir $(MIGRATIONS_DIR) postgres "$$DATABASE_URL" up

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
	@set -e; for script in scripts/bootstrap.sh scripts/doctor.sh scripts/integration.sh scripts/storage-integration.sh scripts/toolchain.sh scripts/code-intelligence.sh scripts/check-migrations-current.sh scripts/compose.sh scripts/dev-compose.sh scripts/compose-project.sh scripts/load-env.sh scripts/rehearse_pitr.sh scripts/prepare_release.sh scripts/release_web_build.sh scripts/start_release.sh scripts/release_service.sh scripts/run_release_agent.sh; do sh -n "$$script"; done


test: test-coverage test-native

test-native: test-rust test-go

test-rust:
	@$(TOOL_ENV); $(HEAVY) cargo test --workspace --all-targets --all-features

test-go:
	@$(TOOL_ENV); cd go/api && $(HEAVY) go test ./...

# Runs the unit suite once and fails below the floor in pyproject.toml. The suite is
# subprocess- and Git-bound: six workers took it from 1,116 s to 382 s (#949). The
# heavy-job gate lowers the worker count while memory pressure is elevated.
PYTEST_WORKERS ?= 6
test-coverage:
	@$(TOOL_ENV); uv run coverage erase
	@$(TOOL_ENV); PYTEST_XDIST_AUTO_NUM_WORKERS=$(PYTEST_WORKERS) $(HEAVY) uv run coverage run -m pytest --ignore=tests/integration -n auto
	@$(TOOL_ENV); uv run coverage combine -q
	@$(TOOL_ENV); uv run coverage report --skip-covered

build: build-python build-rust build-go

build-python:
	@mkdir -p .local/dist
	@$(TOOL_ENV); UV_CACHE_DIR="$${TMPDIR:-/tmp}/football-forecasting-uv-build-cache" uv build --no-build-isolation --out-dir .local/dist

build-rust:
	@$(TOOL_ENV); $(HEAVY) cargo build --workspace --all-targets --all-features

build-go:
	@mkdir -p .local/bin
	@$(TOOL_ENV); cd go/api && $(HEAVY) go build -trimpath -ldflags "-X main.version=$(API_BUILD_VERSION) -X football-forecasting/go/api/internal/app.buildCommitSHA=$(CODE_COMMIT_SHA) -X football-forecasting/go/api/internal/app.buildDependencyLockSHA256=$(DEPENDENCY_LOCK_SHA256) -X football-forecasting/go/api/internal/app.buildWorktreeState=$(BUILD_WORKTREE_STATE) -X football-forecasting/go/api/internal/app.buildTime=$(API_BUILD_TIME)" -o $(CURDIR)/.local/bin/football-api ./cmd/api
	@$(TOOL_ENV); cd go/api && go build -trimpath -o $(CURDIR)/.local/bin/matchforge-storage ./cmd/storage

integration: build

# CI times build separately; local integration still builds its prerequisites.
integration integration-check:
	@$(TOOL_ENV); ./scripts/compose.sh up -d --wait
	@$(TOOL_ENV); case "$${INTEGRATION_SHARD:-all}" in \
	  all|storage|core) $(HEAVY) sh -c './scripts/storage-integration.sh && { { [ "$${INTEGRATION_TESTS:-all}" != all ] && [ "$${GO_DATABASE_TESTS:-0}" != 1 ]; } || ./scripts/integration.sh; }' ;; \
	  identity|recovery|live) $(HEAVY) ./scripts/storage-integration.sh ;; \
	  serving) $(HEAVY) ./scripts/integration.sh serving ;; \
	  *) printf 'Invalid integration shard\n' >&2; exit 8 ;; \
	esac

postgres-restore-test: up
	@$(TOOL_ENV); $(HEAVY) ./scripts/storage-integration.sh

check: format-check lint test architecture-check build project-status-check docs-check web-lint web-test web-build

architecture-check:
	@$(TOOL_ENV); uv run --locked python -m scripts.check_architecture_boundaries

docs-check:
	@python3 scripts/check_docs.py

# AGENTS.md, Test governance: make test-footprint [BASE=origin/main] [BODY=<PR description>]
.PHONY: test-footprint
test-footprint:
	@python3 -m scripts.check_test_footprint --base "$(or $(BASE),origin/main)" $(if $(BODY),--body-file "$(BODY)")

# Issue #411 (docs/git-delivery.md, "Issue closure"). Read-only unless APPLY=1.
# make issue-links-check PR=<number> | BODY=<file>
# make issue-closure-reconcile [LIMIT=200] [APPLY=1]
.PHONY: issue-links-check issue-closure-reconcile
issue-links-check:
	@test -n "$(PR)$(BODY)" || { echo 'Set PR=<number> or BODY=<file>'; exit 2; }
	@$(TOOL_ENV); uv run --locked python -m scripts.issue_closure check $(if $(PR),--pr "$(PR)",--body-file "$(BODY)")
issue-closure-reconcile:
	@$(TOOL_ENV); uv run --locked python -m scripts.issue_closure reconcile $(if $(LIMIT),--limit "$(LIMIT)") $(if $(APPLY),--apply)

# GitHub-hosted CI switch (docs/ci.md, "Hosted CI switch"). Local verification,
# self-review, App checks and owner approvals stay on in every mode.
CI_WINDOW_STATE ?= $(SHARED_LOCAL)/ci-window
CI_MODE := $(TOOL_ENV); uv run --locked python -m scripts.pr_ci_settings --state "$(CI_WINDOW_STATE)"
.PHONY: github-ci-status github-ci-off github-ci-on github-ci-verify ci-window local-ci local-ci-full ci-nonblocking-on ci-nonblocking-off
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

# Verify this branch's PR delta against origin/main (docs/git-delivery.md, PR-delta
# verification): integrate main, renumber migrations after it, then verify only
# what the change affects, reusing signed results whose inputs are unchanged.
# BASE and HEAD verify explicit commits instead. FULL=1 with BASE=HEAD=<main>
# records main's baseline for pre-existing failures. DETACH=1 starts it in its own
# process session (log in .local/logs/), so it outlives an interrupted agent session.
local-ci:
	@set -e; base="$(BASE)"; head="$(HEAD)"; \
	if [ -z "$$base$$head" ]; then \
		$(TOOL_ENV); uv run --locked python -m scripts.migration_reorder; \
		base=$$(git rev-parse origin/main); head=$$(git rev-parse HEAD); \
	fi; \
	test -n "$$base" -a -n "$$head" || { echo 'Set both BASE and HEAD, or neither'; exit 2; }; \
	$(TOOL_ENV); set -- uv run --locked python -m scripts.pr_local_ci --state "$(CI_WINDOW_STATE)" verify --source "$(GIT_COMMON_DIR)" $(if $(RERUN),--rerun) $(if $(FULL),--full) $(if $(JOBS),--only "$(JOBS)") "$$base" "$$head"; \
	if [ -n "$(DETACH)" ]; then \
		mkdir -p .local/logs; log=".local/logs/local-ci-$$(printf %.12s "$$head").log"; \
		uv run --locked python -m scripts.detach "$$log" "$$@"; \
	else "$$@"; fi

# Targeted CI for make agent-merge-targeted: the classifier's selected tests and
# changed-file format, lint and type checks, signed as full_ci=NOT_RUN. A change the
# classifier cannot narrow is ineligible and runs nothing (use local-ci).
.PHONY: local-ci-targeted
local-ci-targeted:
	@set -e; base="$(BASE)"; head="$(HEAD)"; \
	if [ -z "$$base$$head" ]; then base=$$(git rev-parse origin/main); head=$$(git rev-parse HEAD); fi; \
	test -n "$$base" -a -n "$$head" || { echo 'Set both BASE and HEAD, or neither'; exit 2; }; \
	$(TOOL_ENV); uv run --locked python -m scripts.pr_local_ci --state "$(CI_WINDOW_STATE)" verify --source "$(GIT_COMMON_DIR)" --targeted $(if $(RERUN),--rerun) "$$base" "$$head"

# Canonical complete regression: every required verification stage and test suite,
# no change-based exclusions, no cross-run reuse (resumes interrupted runs of the
# exact same tree). Isolated from routine development (low heavy-job priority).
local-ci-full:
	@set -e; base="$(BASE)"; head="$(HEAD)"; \
	if [ -z "$$base$$head" ]; then \
		base=$$(git rev-parse HEAD); head="$$base"; \
	fi; \
	test -n "$$base" -a -n "$$head" || { echo 'Set both BASE and HEAD, or neither'; exit 2; }; \
	$(TOOL_ENV); set -- uv run --locked python -m scripts.pr_local_ci --state "$(CI_WINDOW_STATE)" verify --source "$(GIT_COMMON_DIR)" --full --rerun "$$base" "$$head"; \
	if [ -n "$(DETACH)" ]; then \
		mkdir -p .local/logs; log=".local/logs/local-ci-full-$$(printf %.12s "$$head").log"; \
		uv run --locked python -m scripts.detach "$$log" "$$@"; \
	else "$$@"; fi

# Merge origin/main into this branch and renumber its migrations after main's newest.
migration-reorder:
	@$(TOOL_ENV); uv run --locked python -m scripts.migration_reorder

# Retired PR approval and review commands (Issue #463). They change nothing,
# print the current policy and exit 0 so an old note never blocks anyone.
RETIRED_PR_COMMANDS := pr-review-refresh pr-review-status owner-approve owner-reject owner-merge
.PHONY: $(RETIRED_PR_COMMANDS)
$(RETIRED_PR_COMMANDS):
	@python3 -c 'import sys; sys.path.insert(0, "."); from scripts.delivery_policy import RETIRED_COMMAND; print(RETIRED_COMMAND.format(command="make $@"))'

# Concurrent agent delivery through GitHub task registrations
# (docs/git-delivery.md, "Concurrent agents").
AGENT_TASKS := python3 -m scripts.agent_tasks
# Merge and ready read signed local CI evidence (scripts.pr_local_ci, Python 3.12).
AGENT_DELIVERY := $(TOOL_ENV); CI_WINDOW_STATE="$(CI_WINDOW_STATE)" uv run --locked python -m scripts.agent_tasks
.PHONY: agent-status agent-start agent-scope agent-checkpoint agent-done agent-base agent-merge agent-ready agent-merge-targeted
# Bounded read-only query on the operating database for agents and diagnostics:
# matchforge_read, read-only, 60 s timeout, 500 rows (scripts/operating_access.py).
# Usage: echo 'SELECT ...' | make -s operating-sql
.PHONY: operating-sql
operating-sql:
	@$(TOOL_ENV); uv run python -m scripts.operating_access sql

# PostgreSQL's pinned image plus pgBackRest (inactive; docs/recovery.md, PITR activation).
PITR_IMAGE ?= matchforge-pitr:18.6-2.60.0
.PHONY: pitr-image
pitr-image:
	docker build --build-arg POSTGRES_IMAGE="$$(awk '/image: postgres:/ { print $$2 }' compose.yaml)" -t $(PITR_IMAGE) infrastructure/pitr

# Owner command: copies the operating cluster once (read-only, no restart) and rehearses
# backup, sudden loss and recovery on the isolated copy. EVIDENCE is the report's path.
.PHONY: pitr-rehearsal
pitr-rehearsal: pitr-image
	@$(TOOL_ENV); uv run --locked python -m scripts.pitr_restore clone --image $(PITR_IMAGE) --evidence "$(or $(EVIDENCE),.local/pitr-rehearsal.json)" $(ARGS)

# One listed operational task through the API (TASK=name ARGS="field=value" REASON="...").
.PHONY: operating-task
operating-task:
	@$(TOOL_ENV); uv run python -m scripts.operating_access task "$(TASK)" $(ARGS) --reason "$(REASON)" $(if $(DRY_RUN),--dry-run,)

agent-status:
	@$(AGENT_TASKS) status
agent-start:
	@test -n "$(TASK)" || { echo 'Set TASK="<short task name>"'; exit 2; }
	@$(AGENT_TASKS) start --task "$(TASK)" $(if $(INTEGRATION),--integration) $(if $(SCOPE),--scope "$(SCOPE)")
agent-scope:
	@test -n "$(SCOPE)" || { echo 'Set SCOPE=single|multi|unknown'; exit 2; }
	@$(AGENT_TASKS) scope "$(SCOPE)"
agent-checkpoint:
	@$(AGENT_TASKS) checkpoint "$(NOTE)" $(if $(STATUS),--status "$(STATUS)") $(if $(BRANCH),--branch "$(BRANCH)") $(if $(PR),--pr "$(PR)")
agent-done:
	@$(AGENT_TASKS) done
agent-base:
	@$(AGENT_TASKS) base
agent-merge:
	@test -n "$(PR)" || { echo 'Set PR=<number>'; exit 2; }
	@$(AGENT_DELIVERY) merge "$(PR)"
# Targeted-CI pathway (Issue #1252): the same gates, landing and post-merge cleanup as
# agent-merge, on signed make local-ci-targeted evidence instead of full local CI.
agent-merge-targeted:
	@test -n "$(PR)" || { echo 'Set PR=<number>'; exit 2; }
	@$(AGENT_DELIVERY) merge --targeted "$(PR)"
agent-ready:
	@test -n "$(PR)" || { echo 'Set PR=<number>'; exit 2; }
	@$(AGENT_DELIVERY) ready "$(PR)"

# Retired owner authorization tooling (Issue #413, retired by #446). Kept only
# to inspect, revoke or roll back what was installed; no merge or release needs it.
OWNER_CLI := $(TOOL_ENV); uv run --locked python -m scripts.pr_owner_cli --local "$(SHARED_LOCAL)"
OWNER_SETUP := $(TOOL_ENV); uv run --locked python -m scripts.pr_owner_setup --local "$(SHARED_LOCAL)"
OWNER_ENROLL := $(TOOL_ENV); uv run --locked python -m scripts.pr_owner_enroll --local "$(SHARED_LOCAL)"
.PHONY: owner-auth-status owner-auth-doctor owner-auth-setup owner-auth-enroll owner-auth-passkeys owner-auth-revoke owner-auth-rollback owner-sign-enrollment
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

# Read-only record of merges made by the retired owner-merge fallback (Issue #434).
OWNER_MERGE := $(TOOL_ENV); uv run --locked python -m scripts.pr_owner_merge \
	--state "$(SHARED_LOCAL)/pr-delivery" --release-state "$(SHARED_LOCAL)/release-agent/state.json" \
	--primary "$(patsubst %/,%,$(dir $(SHARED_LOCAL)))" \
	$(if $(wildcard $(CI_WINDOW_STATE)),--ci-window "$(CI_WINDOW_STATE)") $(if $(WAIT),--wait "$(WAIT)")
.PHONY: owner-merge-status
owner-merge-status:
	@test -n "$(PR)" || { echo 'Set PR=<number>'; exit 2; }
	@$(OWNER_MERGE) status "$(PR)"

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

# Read-only V3 R00/M00 census of the operating database; the receipt stays in ignored local storage.
v3-census:
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run --locked python -m scripts.v3_census --output .local/tmp/v3/census.json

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
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run football models forecast --manifest "$(MODEL_MANIFEST)" --snapshot "$(FORECAST_SNAPSHOT)" $(if $(PERSIST),--persist,)

model-evaluate:
	@$(TOOL_ENV); uv run football models evaluate --observations "$(MODEL_OBSERVATIONS)"

probability-benchmark:
	@. ./scripts/load-env.sh; $(TOOL_ENV); $(HEAVY) uv run football benchmarks collect --provider "$(BENCHMARK_PROVIDER)" --provider-fixture-id "$(PROVIDER_FIXTURE_ID)"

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

web-install:
	cd web && pnpm install --frozen-lockfile

web-lint:
	cd web && pnpm lint && pnpm typecheck

web-test:
	@$(TOOL_ENV); cd web && $(HEAVY) pnpm test

web-build:
	@$(TOOL_ENV); cd web && $(HEAVY) pnpm build

web-e2e: web-build
	cd web && pnpm test:e2e

mvp-sync: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli sync $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(HISTORY_CONCURRENCY),--history-concurrency $(HISTORY_CONCURRENCY),)

fotmob-sync: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli fotmob-sync $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(COMPETITION),--competition "$(COMPETITION)",)

pitchapi-sync: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli pitchapi-sync $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(COMPETITION),--competition "$(COMPETITION)",)

openfootball-sync: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli backfill-openfootball $(if $(SEASON),--season $(SEASON),) $(if $(COMPETITION),--competition "$(COMPETITION)",) $(if $(COUNTRY),--country "$(COUNTRY)",) $(if $(REFRESH),--refresh,)

football-data-uk-sync: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli backfill-football-data-uk $(if $(SEASON),--season $(SEASON),) $(if $(COMPETITION),--competition "$(COMPETITION)",) $(if $(COUNTRY),--country "$(COUNTRY)",) $(if $(REFRESH),--refresh,)

history-backfill: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli backfill-history $(if $(SEASON),--season $(SEASON),) $(if $(COMPETITION),--competition "$(COMPETITION)",) $(if $(COUNTRY),--country "$(COUNTRY)",) $(if $(REFRESH),--refresh,)

forecast-refresh: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli refresh-forecasts

all-data-sync: migrations-current
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli sync-all $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(HISTORY_CONCURRENCY),--history-concurrency $(HISTORY_CONCURRENCY),)

external-predictions:
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run python -m football.product.cli external-predictions $(if $(DATE),--date $(DATE),) $(if $(FROM_DATE),--from-date $(FROM_DATE),) $(if $(SOURCE),--source $(SOURCE),)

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
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run --locked python scripts/dev_watch.py --watch go/api --suffix .go --suffix go.mod --suffix go.sum --cwd go/api -- go run ./cmd/api

dev-python:
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run --locked python scripts/dev_watch.py --watch python/football/src --watch scripts --suffix .py --suffix pyproject.toml --suffix uv.lock --command-env MATCHFORGE_PYTHON_COMMAND

dev-rust:
	@. ./scripts/load-env.sh; $(TOOL_ENV); uv run --locked python scripts/dev_watch.py --watch rust --watch Cargo.toml --watch Cargo.lock --suffix .rs --suffix Cargo.toml --suffix Cargo.lock --command-env MATCHFORGE_RUST_COMMAND
