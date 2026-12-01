---
name: effort-xhigh
description: Switch this agent's reasoning effort to xhigh for the rest of the current turn. Invoke at a task boundary when the next stage is an architecture decision, ambiguous team or competition identity reconciliation, conflicting provider data, complex merge logic or a critical data-integrity decision. Pass the reason as the argument.
effort: xhigh
---

Reasoning effort is now `xhigh` for the rest of this turn (MatchForge effort policy,
docs/engineering/model-routing.md#reasoning-effort). It returns to the session level at the
next turn. Quality gates, tests and approval requirements are unchanged.
