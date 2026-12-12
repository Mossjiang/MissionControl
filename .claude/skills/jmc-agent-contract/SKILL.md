---
name: jmc-agent-contract
description: "Use when changing Jira Mission Control stage prompts, Claude Code/dsh adapters, attempt budgets, retry behavior, or cost telemetry — enforce stage boundaries, bounded exploration, commit/manifest ordering, and regression tests."
---

# Jira Mission Control Agent Contract

## Goal

Change the agent execution path without reintroducing the known failure modes: unbounded exploration, build/test work in dev, retry loops, dirty attempts without manifests, and invisible cost.

## Before editing

1. Identify the stage and file:
   - prompt: `app/orchestrator/runtime.py` `_prompt`
   - agent selection: `_agent_spec`
   - attempt lifecycle: `app/execution/attempt.py`
   - adapter flags: `app/adapters/claude.py`, `app/adapters/dsh.py`
   - cost/usage: `_run_attempt`, `app/evaluation/tracing.py`, `app/evaluation/scorecard.py`
2. Read the relevant reference:
   - `references/stage-contract.md`
   - `references/claude-adapter-flags.md`
   - `references/retry-workspace.md`
3. Check whether the change belongs in prompt, adapter, executor, or graph. Do not fix a prompt problem by only increasing budget.

## Rules

- **Stage ownership**: plan plans; dev edits and commits; test builds/tests; jira_sync writes evidence.
- **Bounded exploration**: include a file list and a tool-call/turn limit; avoid repository-wide searches, minified JS, vendor/packages, bin/obj, designer files, and ad-hoc compiler discovery.
- **Recoverability before verification**: commit + manifest are part of dev DONE, not an afterthought.
- **Hard limits**: a USD budget is not a turn limit. Add explicit turn/tool-call limits where possible.
- **Explicit effort**: do not inherit the outer `CLAUDE_CODE_EFFORT_LEVEL`; set a stage effort.
- **Tool semantics**: `--allowedTools` is not a hard allowlist. Use `--tools`/`--disallowedTools` when the intent is restriction.
- **Artifact access**: Claude needs `--add-dir <artifact-dir>` for plan/dev artifacts outside the workspace.
- **Windows worktrees**: apply the Windows Git shim to every Claude stage on `/mnt/*`, not just plan.
- **Cost evidence**: parse the stream `result` event; do not hard-code `cost_usd=0.0`.
- **No secrets**: prompts, logs, Jira payloads, and internal paths must not enter spans, issues, or public skills.

## Verification

Run focused tests first, then the full backend suite:

```bash
uv run pytest tests/orchestrator tests/adapters tests/routing -q
uv run pytest -q
npm --prefix web run test
npm --prefix web run build
```

Add tests for any changed contract:
- prompt rendering excludes build/acceptance sections;
- model environment resolution fails closed;
- tool policy blocks broad/minified/vendor commands;
- cost/usage parsing from `claude_stream.jsonl` and `dsh_events.jsonl`;
- failed attempt produces a diff/patch and retry mode.

## Reporting

State:
- what stage contract changed;
- which failure taxonomy class it addresses;
- expected effect on turns, cache-read tokens, and cost;
- tests run and their result.
