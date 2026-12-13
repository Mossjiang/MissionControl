# Dev-stage cost and retry issues

GitHub-ready issue drafts derived from the pilot dev-stage cost analysis.

**Status:** draft — not created on GitHub.
**Scope:** `app/orchestrator/runtime.py`, `app/execution/attempt.py`, `app/routing/*`, `app/evaluation/*`, Claude Code adapter configuration.

## Issues

- [00 — Epic: Bound dev-stage cost and make retries incremental](./00-epic-dev-stage-cost-and-retry.md)
- [01 — dev prompt includes plan build and acceptance content](./01-dev-prompt-scope.md)
- [02 — dev lacks turn/tool budget and commit checkpoint](./02-dev-budget-and-checkpoint.md)
- [03 — dev retry does not reuse the failed attempt diff](./03-retry-reuse-failed-diff.md)
- [04 — dev exploration tools and effort/model profile are unbounded](./04-dev-tool-and-effort-policy.md)
- [05 — Windows Git shim only applies to plan](./05-windows-git-shim.md)
- [06 — dev/test build ownership and environment contract are ambiguous](./06-build-test-contract.md)
- [07 — real agent cost is missing from spans and scorecards](./07-agent-cost-telemetry.md)

## Baseline evidence

From one small pilot dev task:

- 145 turns
- 105 Bash calls, 32 Read calls, 6 Edit calls
- 138,280 input tokens
- 12,341,248 cache-read tokens
- 44,626 output tokens (23,063 thinking)
- $8.07 actual cost
- edits completed around 100–114 tool calls; 28 post-edit model requests consumed ~36% of prompt tokens
- attempt ended with `budget_exhausted`, `missing manifest.json`, and a dirty worktree
- retry started from the base commit and repeated the same exploration

## Publishing

Each file uses a top-level title plus suggested labels and priority. When creating the GitHub issues:

1. Use the H1 text as the issue title.
2. Apply the suggested labels (create them if the repository does not have them).
3. Keep the relative links by replacing them with issue references after creation.
4. Create the Epic first, then link the child issues from it.
