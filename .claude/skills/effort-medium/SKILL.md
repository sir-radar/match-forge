---
name: effort-medium
description: Switch this agent's reasoning effort to medium for the rest of the current turn. Invoke at a task boundary when the next stage is standard implementation, tests, documentation and straightforward fixes, or returning to normal work after an investigation is resolved. Pass the reason as the argument.
effort: medium
---

Reasoning effort is now `medium` for the rest of this turn (MatchForge effort policy,
docs/engineering/model-routing.md#reasoning-effort). It returns to the session level at the
next turn. Quality gates, tests and approval requirements are unchanged.
