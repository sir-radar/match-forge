# MatchForge Model Routing

Use the lowest-cost model that can safely complete the work. Routing follows correctness risk, not task prestige.

## L1 — Luna

Use `gpt-5.6-luna` when all are true:

- requirements are already frozen;
- implementation shape is clear;
- behavior is easily verified;
- no architecture decision is required;
- no historical/statistical invariant changes;
- task is bounded to one coherent concern.

Typical MatchForge examples:

- Pydantic DTOs
- JSON schemas
- serializers
- Parquet readers/writers
- fixtures
- straightforward validation
- simple CLI plumbing
- provider capability declarations
- repository boilerplate
- repetitive unit tests
- documentation with no governance impact
- straightforward refactors and simple renames
- lint/type fixes
- deterministic mapping tables
- simple adapter methods after contracts are frozen

## L2 — Terra

Use `gpt-5.6-terra` for normal production engineering that needs judgment but does not introduce an unresolved high-risk architectural, historical, statistical, or security decision:

- multi-file features
- provider adapters
- HTTP clients
- retry logic
- rate limiting
- persistence
- repositories
- migrations whose semantics are already decided
- integration tests
- moderate refactoring
- focused performance work after profiling
- error handling
- idempotency
- observability
- CI work
- backup/recovery implementation
- implementation of already-approved architecture

Terra is the default implementation model.

## L3 — Sol

Use `gpt-5.6-sol` for:

- architecture decisions
- statistical models
- probability mathematics
- forecasting semantics
- chronological evaluation
- leakage-sensitive code
- `football_cutoff`, `knowledge_cutoff`, or `knowledge_mode` rules
- bitemporal semantics
- same-kickoff batching
- authoritative evaluation, gate policies, or thresholds
- model promotion and governance
- cross-provider resolution authority and MatchForge identity-resolution rules
- dependency invalidation architecture
- immutable artifact, model, or forecast identity
- security-sensitive design
- difficult concurrency
- difficult database transaction semantics
- final review of high-risk changes

A lower-tier model must not independently resolve these decisions.

## Escalation

Escalate `Luna → Terra → Sol` when:

- requirements conflict;
- a resolved contract is unclear;
- implementation requires changing architecture;
- the same substantive failure occurs twice;
- correctness cannot be established mechanically;
- completing the task would require weakening a test, gate, or invariant;
- an implementation path would alter a frozen decision.

Do not repeatedly retry a weaker model when the problem needs stronger reasoning.

## De-escalation

After Sol resolves architecture or ambiguity:

1. freeze the decision;
2. record it in the appropriate owner/Wayfinder/ADR/policy location;
3. return bounded implementation work to Terra or Luna where appropriate.

## Scope

Model escalation does not authorize scope expansion. If a stronger model concludes that a resolved contract should change, surface the conflict. Do not silently change the contract.

## Task routing preflight

Before substantial implementation:

1. Break the requested work into independent concerns.
2. Classify each concern as L1, L2, or L3.
3. Identify any L3 decision that blocks implementation.
4. Resolve architecture/high-risk decisions before delegating lower-risk work.
5. Use the cheapest appropriate model for bounded implementation where the environment supports model-specific delegation.
6. Never downgrade a task merely to reduce token usage.

## Wayfinder interaction

A Wayfinder ticket's type does not by itself determine the model level:

- a mechanical implementation ticket from a frozen contract may be L2;
- a research/grilling ticket that decides model mathematics is L3;
- a checksum-only evidence update may be L1 or L2;
- any ticket that can change an authoritative evaluation rule is L3.

Model choice never changes the ticket's authorization boundary.

## Reasoning effort

Model routing picks the model; the effort policy picks how hard that model reasons on each
invocation. Both follow risk, and neither lowers a quality gate, test, merge safeguard or
approval requirement. The single policy is
[`config/agent-effort-policy.json`](../../config/agent-effort-policy.json); the engine is
[`scripts/agent_effort.py`](../../scripts/agent_effort.py), tested by
[`tests/test_agent_effort.py`](../../tests/test_agent_effort.py).

| Effort | Work |
| --- | --- |
| `low` | Reading files, PR, CI and deployment status, log retrieval, status-file updates, deterministic operations. |
| `medium` | Default. Standard implementation, tests, documentation, straightforward fixes. |
| `high` | Complex debugging, code review, failed-validation investigation, multi-component changes. |
| `xhigh` | Architecture, ambiguous team or competition identity, conflicting provider data, complex merge logic, critical data integrity. |
| `max` | Systemic failures, possible data loss or corruption, or problems lower levels did not solve. |

### How it is enforced

Claude Code (project hooks in `.claude/settings.json`):

- Before every delegated subagent, the `PreToolUse` hook sets the Agent tool's `effort`.
  It starts from the caller's request, else the subagent's role, else a classification of the
  task. Critical and systemic work, and paths in the policy's `risk_floors` (identity,
  migrations, governance), are floors that even an explicit lower request cannot go below. A
  subagent without a registered role, including any future one, gets the classified level.
- Role subagents in `.claude/agents/` carry their level in frontmatter: `mf-ops-monitor`
  (`low`), `mf-implementer` (`medium`), `mf-reviewer` and `mf-debugger` (`high`),
  `mf-architect` and `mf-identity-reconciler` (`xhigh`). Every agent file must be registered
  in the policy; the tests fail otherwise.
- The main session switches its own effort for the rest of a turn with the `effort-low` …
  `effort-max` skills, and returns to the session level at the next turn.
- Escalation: the `PostToolUseFailure` hook counts substantive command failures. The same
  failure twice, or four failures, raises every later delegation by one level and tells the
  agent to stop repeating the approach.
- Infrastructure failures (network, GitHub, rate limits, pending checks, Docker daemon) never
  escalate. The hook points to `python3 scripts/agent_effort.py retry -- <command>`, which
  retries with backoff only while the failure stays infrastructural. Wait for harness or CI
  notifications rather than polling.
- De-escalation: a finished subagent (`SubagentStop`) or a new owner prompt
  (`UserPromptSubmit`) is a task boundary and resets the escalation. Harness notifications
  are not boundaries.
- Unsupported levels fall back to the highest level the model supports at or below the
  request; a model that takes no effort parameter gets none. Never set
  `CLAUDE_CODE_EFFORT_LEVEL`: it overrides every per-invocation level.

Codex: `.codex/config.toml` sets `model_reasoning_effort = "medium"` for this repository.
`make codex-task TASK="…"` (non-interactive) and `make codex-luna|codex-terra|codex-sol
TASK="…"` classify the task and launch Codex with `-c model_reasoning_effort=<level>`;
`EFFORT=<level>` overrides the classification but not a floor. Codex CLI 0.137 accepts
levels up to `xhigh`, so `max` runs as `xhigh` there.

The launchd release agent, PR delivery and operations services make no model calls and are
outside this policy.

### Evidence and measurement

Events go to `.local/logs/agent-effort/events.jsonl` in the primary checkout: requested,
applied and runtime effort per delegation, the reason for each change, escalations,
de-escalations, infrastructure failures, and each finished subagent's output tokens and wall
time. `make effort-report` summarises them; compare its token and duration means per level
against earlier periods as the baseline. Requested effort (the caller's), applied effort
(the hook's), and runtime effort (the subagent's `.meta.json` and the transcript's
`api-request-blob` records, read by `python3 scripts/agent_effort.py verify <session
dir>/subagents`) are recorded separately. Prompt guidance alone is never counted as an
effort change.
