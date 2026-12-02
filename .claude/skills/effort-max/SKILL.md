---
name: effort-max
description: Switch this agent's reasoning effort to max for the rest of the current turn. Invoke at a task boundary when the next stage is a systemic failure, possible data loss or corruption, or a critical investigation where high or xhigh already proved insufficient. Pass the reason as the argument.
effort: max
---

Reasoning effort is now `max` for the rest of this turn (MatchForge effort policy,
docs/engineering/model-routing.md#reasoning-effort). It returns to the session level at the
next turn. Quality gates, tests and approval requirements are unchanged.
