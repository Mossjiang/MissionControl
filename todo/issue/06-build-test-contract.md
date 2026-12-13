# dev/test: define stage ownership for build and use the configured MSBuild contract

**Suggested labels:** `test-runner`, `windows`, `agent-execution`
**Priority:** P1
**Epic:** [00 — Bound dev-stage cost and make retries incremental](./00-epic-dev-stage-cost-and-retry.md)

## Problem

The approved plan's acceptance criteria require a Windows MSBuild command:

```text
msbuild <web-project>.csproj /p:Configuration=Debug
```

Dev runs in WSL, where that command is unavailable. The prompt does not explicitly forbid building, so the agent searched for `mono`/`mcs`/`csc`/`dotnet`/`msbuild`, looked for `csc.dll`, and tried `dotnet csc` on a single `.cs` file.

Those attempts do not prove the real Web project compiles and consume dev budget.

## Proposed solution

- Define the stage contract:
  - dev: edit code, commit, write manifest;
  - test: use the component test matrix and the project `toolchain.msbuild` to run the real build/test.
- Inject the Windows MSBuild path and command only into the test runner.
- Explicitly forbid build and ad-hoc compilation in the dev prompt.
- When the build tool is unavailable, return a structured test error instead of letting the agent search for an alternative compiler.
- Add Windows/WSL path conversion coverage.

## Acceptance criteria

- [ ] dev logs contain no `csc`/`msbuild` probing.
- [ ] The test stage uses the configured MSBuild path from `projects.yaml`.
- [ ] A missing build tool produces a clear, structured failure.
- [ ] Component build/test matrix tests remain green.
