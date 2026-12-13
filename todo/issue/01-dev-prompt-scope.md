# dev: separate the implementation prompt from plan build/acceptance content

**Suggested labels:** `prompt`, `agent-execution`, `cost`
**Priority:** P0
**Epic:** [00 — Bound dev-stage cost and make retries incremental](./00-epic-dev-stage-cost-and-retry.md)

## Problem

`app/orchestrator/runtime.py` renders the dev prompt by appending the full plan:

```text
Implement the approved plan in the current workspace. Commit your changes.

Plan:
<full plan, roughly 16 KB>
```

The rendered dev prompt was about 17.7 KB. The plan contains not only implementation steps but also:

- a Windows MSBuild build command;
- nine functional acceptance cases;
- BOM/encoding checks;
- dictionary, permission, empty-result and large-result checks;
- manual acceptance criteria.

The dev agent works in WSL, where MSBuild is unavailable. In an attempt to satisfy the plan, it searched for `mono`/`mcs`/`csc`/`dotnet`/`msbuild`, looked for `csc.dll`, and tried to compile a controller with `dotnet csc`. Those calls did not validate the real project and consumed significant budget.

## Evidence

- First dev attempt: 105 Bash calls and only 6 Edit calls.
- Edits were completed around calls 100–114.
- The following ~30 tool calls continued build/resource/Kendo investigation.
- The post-edit phase accounted for roughly 36% of prompt tokens.

## Proposed solution

- Render a dedicated `dev_brief` from the plan containing only:
  - objective and scope;
  - files to change;
  - required change per file;
  - constraints and prohibited actions.
- Exclude the plan's build and acceptance sections from the dev prompt.
- State the dev contract explicitly:

```text
Do not build or test. The test stage owns build and verification.
Dev is complete only after:
1. all required files are edited;
2. git commit succeeds;
3. manifest.json is written with result_commit.
```

- Pass build commands only to the test runner, not to the dev agent.
- Add prompt-rendering tests asserting that dev prompts do not contain `msbuild`, the acceptance-case list, or manual verification steps.

## Acceptance criteria

- [ ] dev prompt no longer contains the plan's build and acceptance sections.
- [ ] dev prompt includes an explicit edit → commit → manifest → stop contract.
- [ ] Pilot dev logs show no `dotnet csc`, `find /`, or minified Kendo reads.
- [ ] The test stage still receives the complete build and acceptance configuration.
- [ ] A new prompt-rendering unit test covers the separation.
