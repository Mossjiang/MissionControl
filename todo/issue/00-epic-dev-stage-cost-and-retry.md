# Epic: Bound dev-stage cost and make retries incremental

**Suggested labels:** `epic`, `agent-execution`, `cost`, `reliability`
**Priority:** P0

## Problem

A small pilot dev task consumed:

- 145 turns
- 105 Bash calls
- only 6 Edit calls
- $8.07
- 12.5M cache-read tokens

The code was effectively edited after about 100–114 tool calls, but the attempt exhausted its $8 budget before committing or writing `manifest.json`. The attempt was rejected as a dirty worktree and moved to the retry gate. A retry starts from the clean base commit, repeats the exploration, and can hit the same budget again.

This is not a task-complexity problem. It is a combination of prompt scope, missing execution guardrails, repeated context replay, and a retry model that discards useful work.

## Root causes

- The dev prompt includes the full plan, including build commands and manual acceptance criteria.
- The dev stage has only a USD budget cap; there is no turn/tool-call cap.
- The agent is not required to commit and write the manifest immediately after editing.
- A failed attempt's diff is not passed to the retry.
- Dev inherits an unbounded effort profile and broad exploratory tool permissions.
- Real agent cost is not recorded in spans or scorecards.

## Success criteria

- [ ] A small dev change completes within a configured tool-call budget and produces a commit plus `manifest.json`.
- [ ] No attempt reaches a terminal state with `budget_exhausted`, a dirty worktree, and no manifest.
- [ ] Retry can reuse the failed attempt's diff without repeating full repository discovery.
- [ ] Evaluation/scorecard reports actual per-attempt cost and token usage.
- [ ] Existing per-attempt isolation and the human retry gate remain intact.

## Sub-issues

- [ ] [dev prompt includes plan build and acceptance content](./01-dev-prompt-scope.md)
- [ ] [dev lacks turn/tool budget and commit checkpoint](./02-dev-budget-and-checkpoint.md)
- [ ] [dev retry does not reuse the failed attempt diff](./03-retry-reuse-failed-diff.md)
- [ ] [dev exploration tools and effort/model profile are unbounded](./04-dev-tool-and-effort-policy.md)
- [ ] [Windows Git shim only applies to plan](./05-windows-git-shim.md)
- [ ] [dev/test build ownership and environment contract are ambiguous](./06-build-test-contract.md)
- [ ] [real agent cost is missing from spans and scorecards](./07-agent-cost-telemetry.md)

## Out of scope

- Automatically merging or deploying agent changes.
- Automatically approving plans.
- Changing security routing or allowing external fallback for sensitive tickets.
