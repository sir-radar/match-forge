---
name: effort-low
description: Switch this agent's reasoning effort to low for the rest of the current turn. Invoke at a task boundary when the next stage is routine, deterministic remaining work: status checks, reading files or logs, monitoring CI or a deployment, updating status files, applying an already-decided mechanical change. Pass the reason as the argument.
effort: low
---

Reasoning effort is now `low` for the rest of this turn (MatchForge effort policy,
docs/engineering/model-routing.md#reasoning-effort). It returns to the session level at the
next turn. Quality gates, tests and approval requirements are unchanged.
