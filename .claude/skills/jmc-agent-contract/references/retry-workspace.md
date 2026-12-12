# Retry and Workspace Contract

## Per-attempt isolation

Each attempt gets a workspace from its base commit. A failed or retried attempt must not contaminate the next attempt or downstream stages.

## Attempt acceptance

A dev attempt is accepted only when:

- the agent process succeeded;
- a manifest exists (or the stage can synthesize one);
- required artifacts exist and are non-empty;
- the worktree is clean;
- a result commit exists and is valid.

A plan attempt additionally must not modify product code; `plan.md` is the required artifact. A dirty plan worktree is a contract failure even if the plan text is good.

## Failed attempt artifacts

On failure, preserve:

```text
failed.patch          # git diff from base commit
failed_diff.md        # short human-readable summary
failure.json          # stage, attempt_id, classes, reason
```

Do not silently discard the diff.

## Retry modes

- `continue-from-patch`: apply `failed.patch` to a fresh clone, then give dev a short delta prompt. Default for budget/turn-cap failures.
- `restart-clean`: start from base commit. Use when the patch is invalid or the approach is wrong.

The retry gate should show the diff summary and mode. After applying a patch, re-run manifest, dirty-worktree, commit and artifact validation; never bypass validation because a patch came from an earlier attempt.

## What not to do

- Do not auto-merge or auto-deploy a patch.
- Do not reuse a dirty workspace without an explicit human decision.
- Do not let a failed attempt's artifacts enter downstream test/jira stages.
- Do not use `svn commit`, push or merge as a retry side effect.
