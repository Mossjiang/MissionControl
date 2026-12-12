# Run Failure Taxonomy

Use the **primary** class that explains the terminal state; list secondary contributing factors separately.

## `budget_exhausted`

**Signals**

- `result.terminal_reason == "budget_exhausted"` or `subtype == "error_max_budget_usd"`
- `errors` contains `Reached maximum budget`
- attempt often also has `missing manifest.json` and `dirty worktree`

**Interpretation**

The harness stopped the agent at the USD limit, usually mid-task. The code may be partially edited, but the attempt is not recoverable as-is.

**Next action**

Reduce turn/tool sprawl or implement a checkpoint; increasing the budget alone is not a fix.

## `missing_manifest`

**Signals**

- `attempt_finished.reason` contains `missing manifest.json`
- `plan.md` or `diff_summary.md` may still exist

**Interpretation**

The agent did not produce the attempt contract. For plan, the runner can synthesize a manifest if `plan.md` exists; for dev, a result commit is required.

**Next action**

Fix the stage prompt/contract so commit + manifest happen before optional verification.

## `dirty_worktree`

**Signals**

- `attempt_finished.reason` contains `dirty worktree`
- event lists modified files

**Interpretation**

The agent left uncommitted changes. For plan, product-code edits violate the read-only contract. For dev, the agent edited but did not commit.

**Next action**

Do not treat this as proof that the edits are wrong. Preserve the diff; decide whether to commit or hand it to a retry.

## `stopped`

**Signals**

- no `result` event
- `attempt_finished.reason` contains `exit 143` or similar termination
- `agent.log` may be partial

**Interpretation**

The process was terminated by an operator or supervisor. This is not a model error.

**Next action**

Confirm whether the stop was intentional; do not retry automatically.

## `agent_error`

**Signals**

- `result.is_error == true` with a non-budget error
- `api_error_status`, `permission_denials`, missing executable, or model error

**Interpretation**

The agent could not run or complete because of an execution/configuration problem.

**Next action**

Fix the specific adapter/model/tool issue; do not change the task prompt first.

## `prompt_scope`

**Signals**

- many tool calls before the first edit
- reads of minified JS, vendor, packages, designer files, or the whole repository
- post-edit verification dominates spend
- dev prompt contains build/acceptance sections from the plan

**Interpretation**

The stage contract is too broad; the agent is optimizing for the wrong definition of done.

**Next action**

Separate implementation from verification; add file list, stop conditions, and explicit "do not build/test".

## `environment_mismatch`

**Signals**

- agent searches for `csc`/`msbuild`/`mono`
- tries `dotnet csc` in WSL for a Windows project
- Windows-mounted worktree plus WSL Git stalls
- missing Windows tool path

**Interpretation**

The agent is compensating for a build/runtime environment that the stage should not be using.

**Next action**

Move the build to the test runner with the configured Windows toolchain; apply the Windows Git shim to all Claude stages.

## `retry_loop`

**Signals**

- multiple attempts with the same prompt/config
- each attempt starts from base and repeats exploration
- failed-attempt diff is absent or unused

**Interpretation**

Retry is not incremental; the same failure is reproduced.

**Next action**

Persist `failed.patch`, add `continue-from-patch`, and keep per-attempt isolation.

## `cost_telemetry_gap`

**Signals**

- span has `cost_usd=0.0`
- real `total_cost_usd`/usage exists only in `agent.log`

**Interpretation**

Evaluation cannot see spend; this is an observability defect, not a model behavior.

**Next action**

Parse the stream `result` event and write cost/usage into the attempt result, span, and scorecard.
