---
name: effort-high
description: Switch this agent's reasoning effort to high for the rest of the current turn. Invoke at a task boundary when the next stage is complex debugging, code review, a substantive validation failure, the same failure twice, or a multi-component change. Pass the reason as the argument.
effort: high
---

Reasoning effort is now `high` for the rest of this turn (MatchForge effort policy,
docs/engineering/model-routing.md#reasoning-effort). It returns to the session level at the
next turn. Quality gates, tests and approval requirements are unchanged.
