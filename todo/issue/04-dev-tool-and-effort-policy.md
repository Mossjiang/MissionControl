# dev: constrain exploratory tool calls and set an explicit effort/model profile

**Suggested labels:** `agent-execution`, `cost`, `configuration`
**Priority:** P1
**Epic:** [00 — Bound dev-stage cost and make retries incremental](./00-epic-dev-stage-cost-and-retry.md)

## Problem

Dev currently allows `Read/Grep/Glob/Bash/Edit/Write` with `permission-mode=acceptEdits`. It also inherits the outer environment's effort setting:

```text
CLAUDE_CODE_EFFORT_LEVEL=max
```

Observed behavior:

- 105 Bash calls;
- 32 Read calls;
- repository-wide `grep -rn`;
- reads of `kendo.all.min.js` and `kendo.aspnetmvc.min.js`;
- reads of `.resx` and designer files;
- toolchain discovery and `dotnet csc` attempts.

Every exploratory result is appended to the transcript; the prompt grows each turn and later turns re-send an increasingly large context.

## Proposed solution

- Set effort explicitly per stage, for example:

```yaml
dev:
  effort: medium
```

- Stop inheriting `max` from the outer Claude Code environment.
- Add a dev tool policy:
  - deny `find /`;
  - deny repository-wide `grep -rn`;
  - deny reads of `*.min.js`, `vendor`, `packages`, `bin/obj`, and designer files;
  - prefer the files listed by the plan.
- Enforce the policy through Claude settings/permissions or a command wrapper, not only through prompt text.
- State in the prompt that the plan already contains the file list and the agent should not rediscover it.

## Acceptance criteria

- [ ] dev effort is explicit and no longer inherits `max`.
- [ ] Dev logs contain no repository-wide `find/grep`, minified JS reads, or toolchain probing.
- [ ] The tool policy has unit or integration coverage.
- [ ] Pilot dev turns and cache-read tokens are materially reduced.
