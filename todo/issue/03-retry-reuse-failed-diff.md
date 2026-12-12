# dev: reuse the failed attempt diff on retry instead of restarting from base

**Suggested labels:** `retry`, `agent-execution`, `cost`
**Priority:** P1
**Epic:** [00 — Bound dev-stage cost and make retries incremental](./00-epic-dev-stage-cost-and-retry.md)

## Problem

The first dev attempt failed, but its workspace contained seven modified files. On retry, `AttemptRunner` creates a fresh clone from the base commit and does not use the previous diff.

Result:

```text
failed attempt diff discarded
→ retry starts from base commit
→ repository discovery and file reads repeat
→ edits repeat
→ budget is consumed again
```

Per-attempt isolation is correct, but the recoverable output of a failed attempt is not fed into the retry.

## Proposed solution

- Persist on failure:
  - `git diff` / `failed.patch`;
  - the changed-file list;
  - failure reason and last tool-call position.
- Support two retry modes:
  - `continue-from-patch`: apply the patch to a fresh clone and give dev a short delta prompt;
  - `restart-clean`: discard the patch and start over.
- Show the diff summary in the retry gate and let the human choose the mode; default to `continue-from-patch` for budget-type failures.
- After applying the patch, still run manifest, dirty-worktree, commit and artifact validation so unverified code cannot silently enter downstream stages.

## Acceptance criteria

- [ ] A failed dev attempt emits a `failed.patch` or equivalent diff artifact.
- [ ] The retry gate shows the diff and retry modes.
- [ ] `continue-from-patch` does not repeat full repository discovery.
- [ ] Patch application failures are explicit; there is no silent fallback to a clean restart.
- [ ] Downstream isolation semantics are unchanged.
