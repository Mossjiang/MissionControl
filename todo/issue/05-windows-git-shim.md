# dev: apply the Windows Git shim to all Claude stages

**Suggested labels:** `performance`, `agent-execution`, `windows`
**Priority:** P1
**Epic:** [00 — Bound dev-stage cost and make retries incremental](./00-epic-dev-stage-cost-and-retry.md)

## Problem

`OrchestratorRuntime._claude_git_env()` currently injects the Windows Git shim only for the plan stage:

```python
if stage == "plan":
    env.update(self._claude_git_env(...))
```

Claude Code performs its own `git status` during startup. On a WSL Windows-mounted worktree (`/mnt/*`), WSL Git can spend minutes on that status; Windows Git against the same checkout completes in milliseconds.

Dev does not receive the shim, so it can stall at startup and repeat the cost/latency on retries.

## Proposed solution

- Extract `_claude_git_env()` into a shared Claude execution environment and apply it to plan and dev, and to any other Claude Code stage that uses a Windows-mounted worktree.
- Keep the existing `/mnt/... → D:/...` argument conversion.
- Verify that dev's Bash `git add/commit/status` operations work with Windows Git; add an integration test if necessary.
- Enable only when the repository path is under `/mnt/*` and Windows Git exists.
- Emit a log/event attribute indicating that the Windows Git shim is active.

## Acceptance criteria

- [ ] dev Claude startup no longer stalls on WSL `git status`.
- [ ] dev `git add` and `git commit` still work.
- [ ] Linux repositories are unaffected.
- [ ] Tests cover both plan and dev stage shim injection.
