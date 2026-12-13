# dev: add a turn/tool budget and a commit checkpoint before budget exhaustion

**Suggested labels:** `agent-execution`, `cost`, `reliability`
**Priority:** P0
**Epic:** [00 — Bound dev-stage cost and make retries incremental](./00-epic-dev-stage-cost-and-retry.md)

## Problem

The dev stage only has a USD cap:

```python
max_budget_usd=8.0
```

There is no turn or tool-call limit. The agent can keep exploring until the harness kills it in the middle of a task.

Observed result:

```text
145 turns
105 Bash
6 Edit
$8.07
terminal_reason: budget_exhausted
missing manifest.json
dirty worktree: 7 files modified
```

The agent had edited the files but had not committed or written the manifest, so the attempt was rejected and the retry gate opened.

## Proposed solution

- Add per-stage execution budgets, for example:

```yaml
stages:
  dev:
    max_turns: 30          # or max_tool_calls
    max_budget_usd: 8
    checkpoint_after_edits: true
```

- Count agent turns/tool calls while consuming stream events in `SubprocessAgentExecutor`/`AttemptRunner`; terminate proactively when the configured cap is reached instead of relying only on USD.
- On termination:
  - emit a `dev_tool_budget_exceeded` event;
  - preserve the worktree diff;
  - write `failed.patch` / `failed_diff.md`;
  - keep the reason distinct from code or test failures.
- Add a hard prompt checkpoint:
  - commit and write the manifest immediately after editing;
  - only do additional verification after the commit exists;
  - when hitting the tool cap, commit the current changes before stopping.
- Do not map every failure to `dirty worktree`; preserve actionable failure types.

## Acceptance criteria

- [ ] dev configuration supports `max_turns` or `max_tool_calls`.
- [ ] Hitting the cap produces a `dev_tool_budget_exceeded` reason.
- [ ] A failed attempt contains `failed.patch`.
- [ ] No attempt ends with budget exhaustion, a dirty worktree, and no manifest.
- [ ] A fake-executor test covers the budget-termination path.
